"""Rewind a program's supply records to a past instant, inside a transaction
the caller rolls back (design doc §3.5).

Every revision this program recorded after `as_of` is undone, newest first
(in batches: see `_Batch`), as a plain ORM write with capture suspended:

- `update` puts back the old value of each changed field;
- `create` deletes the row -- rows created later go first, so a child (or an
  award that PROTECTs its quote) leaves before its parent. A row that one
  staying behind still names stays too: whatever named it by `as_of` shows it
  was there, however late its own record is dated (on a synthetic program the
  two can be dated by different evidence, see `_when`);
- `delete` re-inserts the row from its flat snapshot, with the same pk. The
  snapshot leaves out `created_at`/`updated_at` (capture ignores them), so
  they are rebuilt from the row's own revisions: created when its first
  revision says, last updated when its last one before the delete says.

Nothing here is ever kept: the caller renders the page inside the same
`transaction.atomic()` block and then calls `set_rollback(True)`. That is why
`rewind` refuses to run outside an atomic block -- in autocommit each undo
would commit on its own and rewrite live data.
"""

import datetime
import json
from functools import cache

from django.contrib.contenttypes.models import ContentType
from django.core.serializers.json import DjangoJSONEncoder
from django.db import connection, transaction
from django.db.models import (
    PROTECT,
    RESTRICT,
    Case,
    CheckConstraint,
    DateTimeField,
    ExpressionWrapper,
    F,
    JSONField,
    ProtectedError,
    Q,
    RestrictedError,
    UniqueConstraint,
    Value,
    When,
)
from django.db.models.functions import Cast, Coalesce, Least

from connect_labs.supply_chain.history.context import capture_suspended
from connect_labs.supply_chain.history.models import Revision


@cache
def _fields(model):
    """{attname: concrete field} for `model`, built once per model."""
    return {f.attname: f for f in model._meta.concrete_fields}


def _coerce(model, attname, value):
    """A stored JSON value back to the Python type its field expects.

    `changes` went through DjangoJSONEncoder, so a Decimal is a string and a
    date an ISO string. `to_python` restores them; a ForeignKey delegates to
    its target's pk field, and a JSONField hands its value back unchanged.
    """
    return None if value is None else _fields(model)[attname].to_python(value)


def _known(model, values):
    """Only the attnames `model` still has, coerced.

    A revision can outlive a field: one recorded before a field was removed
    or renamed still names it. Skipping it keeps every as-of page before
    that change readable, rather than failing all of them.
    """
    fields = _fields(model)
    return {k: _coerce(model, k, v) for k, v in values.items() if k in fields}


def _timestamps(model, rev, values):
    """Fill the auto_now / auto_now_add fields a delete snapshot does not carry.

    A raw insert skips `pre_save`, so without this they would be NULL and the
    insert would fail. The row's own earlier revisions -- earlier in the
    order rewind itself uses, recorded_at then id, since a seeder can
    backdate `recorded_at` out of id order -- say when it was made and last
    changed; the delete itself is the fallback for a row whose history starts
    at its deletion.
    """
    missing = [
        f
        for f in model._meta.concrete_fields
        if f.attname not in values and (getattr(f, "auto_now", False) or getattr(f, "auto_now_add", False))
    ]
    if not missing:
        return values
    earlier = Revision.objects.filter(content_type_id=rev.content_type_id, object_id=rev.object_id).filter(
        Q(recorded_at__lt=rev.recorded_at) | Q(recorded_at=rev.recorded_at, id__lt=rev.id)
    )
    first = earlier.order_by("recorded_at", "id").values_list("recorded_at", flat=True).first()
    last = earlier.order_by("-recorded_at", "-id").values_list("recorded_at", flat=True).first()
    for field in missing:
        stamp = last if field.auto_now else first
        values[field.attname] = stamp or rev.recorded_at
    return values


def _when(program_id):
    """When each revision counts as having happened, for ordering and cutting off a rewind.

    On a real program: when it was recorded, always. On a registered synthetic
    (labs-only) program: the day its evidence was sent (`source.sent_on`, noon)
    when that is earlier than the day it was recorded. A simulated history is
    written in one sitting and dated by its evidence -- a quote "received 4
    Nov", a shipment "overdue from 25 Nov" -- so a rewind by recording time
    alone would hide all of it from every past day. Only ever earlier, never
    later, and never on a real program: there a record means what it says
    about when we learned it.
    """
    from connect_labs.supply_chain.scopes import is_synthetic

    if not is_synthetic(program_id):
        return F("recorded_at")
    evidence = ExpressionWrapper(
        Cast(F("call__source_sent_on"), DateTimeField()) + datetime.timedelta(hours=12),
        output_field=DateTimeField(),
    )
    return Least(F("recorded_at"), Coalesce(evidence, F("recorded_at")))


@cache
def _unique(model):
    """(attnames that are unique on their own or together, whether a constraint needs row-by-row care).

    The second is True for a constraint this module does not reason about: one
    with a condition or an expression, one where nulls collide, an exclusion.
    """
    attname = {f.name: f.attname for f in model._meta.concrete_fields}
    names = {f.attname for f in model._meta.concrete_fields if f.unique and not f.primary_key}
    for together in model._meta.unique_together:
        names.update(attname[n] for n in together)
    special = False
    for constraint in model._meta.constraints:
        if isinstance(constraint, CheckConstraint):
            continue
        if (
            not isinstance(constraint, UniqueConstraint)
            or constraint.condition is not None
            or constraint.expressions
            or constraint.nulls_distinct is False
        ):
            special = True
        else:
            names.update(attname[n] for n in constraint.fields)
    return names, special


class _Batch:
    """A stretch of updates and creates, undone together in a few statements.

    A simulated campaign records thousands of stock issues, and undoing each
    row on its own (with its own cascade lookups) ran for minutes while holding
    the locks that answer every other past view "busy".

    Undoing all the updates before all the creates gives the same rows as
    undoing them newest first: a value an update puts back was there before any
    row created later, so it cannot point at one. The one way the order shows is
    a unique value a later row is still holding, so `add_update` refuses an
    update that could collide and the caller undoes it in its place.

    A create that a row still there names is carried into the next batch, which
    may undo the row naming it. One still named after the last batch is kept.
    """

    def __init__(self):
        self.updates = {}  # {(model, pk): {attname: old value, as stored}}
        self.creates = {}  # {model: [pk]}, models in the order their newest row was made
        self.new_creates = False  # whether any were added since the last undo

    def add_update(self, model, pk, old):
        names, special = _unique(model)
        if special or any(k in names and v is not None for k, v in old.items()):
            return False
        # Revisions come newest first, so an older one's value is the one to keep.
        self.updates.setdefault((model, pk), {}).update(old)
        return True

    def add_create(self, model, pk):
        self.creates.setdefault(model, []).append(pk)
        self.new_creates = True

    def undo(self, last=False):
        same = {}  # rows that go back to the same values share one statement
        for (model, pk), old in self.updates.items():
            key = (model, json.dumps(old, sort_keys=True, cls=DjangoJSONEncoder))
            same.setdefault(key, (model, old, []))[2].append(pk)
        for model, old, pks in same.values():
            _put_back(model, pks, old)
        self.updates = {}
        # Rows carried over wait for new ones to go with, or for the end.
        if self.new_creates or last:
            self._delete_creates()
            self.new_creates = False

    def _delete_creates(self):
        """Delete every created row that nothing staying behind names; the others stay in `creates`."""
        # Newest-made model first, but one whose rows another still names waits for it.
        while self.creates:
            waiting = list(self.creates)
            named = {m: any(m in _protects(other) for other in waiting if other is not m) for m in waiting}
            waiting.sort(key=named.get)
            if not (
                any(self._delete(model, self.creates[model]) for model in waiting)
                or any([self._delete_unnamed(model) for model in waiting])
            ):
                return

    def _delete(self, model, pks):
        """Delete these rows of `model` and forget them, or change nothing and return False."""
        try:
            with transaction.atomic():
                _delete_together(model, pks)
        except (ProtectedError, RestrictedError):
            return False
        gone = set(pks)
        left = [pk for pk in self.creates[model] if pk not in gone]
        if left:
            self.creates[model] = left
        else:
            del self.creates[model]
        return True

    def _delete_unnamed(self, model):
        """Delete the rows of `model` that no other row names. True if any went."""
        named = _named(model, self.creates[model])
        free = [pk for pk in self.creates[model] if pk not in named]
        if not free:
            return False
        # A delete that cascades can be refused for what one of the rows takes with it.
        return self._delete(model, free) or any([self._delete(model, [pk]) for pk in free])


@cache
def _protects(model):
    """The models whose rows a row of `model` keeps from being deleted."""
    return {
        f.related_model
        for f in model._meta.concrete_fields
        if f.is_relation and f.remote_field.on_delete in (PROTECT, RESTRICT)
    }


@cache
def _named_by(model):
    """(foreign keys that name a row of `model`, whether deleting one has to go through the ORM).

    It has to when the delete reaches further than the row: a foreign key that
    cascades or is set to null, or a many-to-many table.
    """
    rels = [f for f in model._meta.get_fields(include_hidden=True) if f.auto_created and not f.concrete]
    keys = [r.field for r in rels if r.one_to_many or r.one_to_one]
    plain = (
        len(keys) == len(rels)
        and not model._meta.many_to_many
        and not model._meta.private_fields
        and not model._meta.parents
        and all(k.remote_field.on_delete in (PROTECT, RESTRICT) for k in keys)
    )
    return keys, not plain


def _named(model, pks):
    """Which of these rows a row that is not going with them keeps from being deleted.

    A row of the same model counts once it is itself kept: its parent then is too.
    """
    keys = [k for k in _named_by(model)[0] if k.remote_field.on_delete in (PROTECT, RESTRICT)]
    named, parents = set(), []
    for key in keys:
        naming = key.model._base_manager.filter(**{f"{key.name}__in": pks})
        if key.model is model:
            parents += naming.filter(pk__in=pks).values_list("pk", key.attname)
            naming = naming.exclude(pk__in=pks)
        named.update(naming.values_list(key.attname, flat=True).distinct())
    grew = True
    while grew:
        more = {parent for pk, parent in parents if pk in named} - named
        named |= more
        grew = bool(more)
    return named


def _delete_together(model, pks):
    """Delete rows of one model, all of which are going.

    The ORM refuses a row that another row of the same delete names (a movement
    and the reversal that cancels it), and reads every row in full first. So
    where deleting a row reaches nothing else, check that no row staying behind
    names one and delete them directly; otherwise delete the rows nothing names
    first, then the rows they named.
    """
    keys, through_orm = _named_by(model)
    rows = model._base_manager
    if not through_orm:
        for key in keys:
            naming = key.model._base_manager.filter(**{f"{key.name}__in": pks})
            if key.model is model:
                naming = naming.exclude(pk__in=pks)
            if naming.exists():
                raise ProtectedError(f"{key.model.__name__}.{key.name} names a row being undone", set())
        rows.filter(pk__in=pks)._raw_delete(connection.alias)
        return
    own = [k.attname for k in keys if k.model is model]
    names = {pk: set(others) - {None, pk} for pk, *others in rows.filter(pk__in=pks).values_list("pk", *own)}
    while names:
        named = set().union(*names.values())
        free = [pk for pk in names if pk not in named] or list(names)
        rows.filter(pk__in=free).delete()
        for pk in free:
            del names[pk]


def _put_back(model, pks, old):
    # `updated_at` is left at its live value: QuerySet.update() does not touch
    # auto_now, and nothing rewinds it here.
    old = _known(model, old)
    if old:
        model._base_manager.filter(pk__in=pks).update(**old)


def rewind(program_id, as_of):
    """Undo this program's revisions after `as_of`. The caller must roll back.

    The result is what undoing them one at a time, newest first, would leave;
    `_Batch` says why they need not be undone one at a time.

    A synthetic program's revisions count from their evidence day (`_when`).
    Returns the number of revisions undone.
    """
    # This proves only that a transaction is open, not that the caller will
    # roll it back -- the as-of view wrapper (Task 6) is what enforces that.
    if not connection.in_atomic_block:
        raise RuntimeError("rewind() must run inside a transaction the caller rolls back")
    later = (
        Revision.objects.filter(program_id=program_id)
        .annotate(happened_at=_when(program_id))
        .filter(happened_at__gt=as_of)
        # A create is undone by its pk alone, and there are thousands: leave its snapshot in the database.
        .annotate(
            before=Case(When(action="create", then=Value(None, JSONField())), default=F("changes")),
        )
        .order_by("-happened_at", "-id")
        .values_list("id", "recorded_at", "content_type_id", "object_id", "action", "before", named=True)
    )
    undone = 0
    batch = _Batch()
    with capture_suspended():
        for rev in later.iterator():
            model = ContentType.objects.get_for_id(rev.content_type_id).model_class()
            if model is None:  # the model has since been removed
                continue
            undone += 1
            if rev.action == "create":
                batch.add_create(model, rev.object_id)
            elif rev.action == "update":
                old = {k: old for k, (old, _new) in rev.before.items()}
                if not batch.add_update(model, rev.object_id, old):
                    batch.undo()
                    _put_back(model, [rev.object_id], old)
            elif rev.action == "delete":
                batch.undo()
                values = _timestamps(model, rev, _known(model, rev.before))
                model(**values).save_base(raw=True, force_insert=True)
        batch.undo(last=True)
    return undone
