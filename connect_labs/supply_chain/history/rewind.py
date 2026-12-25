"""Rewind a program's supply records to a past instant, inside a transaction
the caller rolls back (design doc §3.5).

Every revision this program recorded after `as_of` is undone, newest first
(in batches: see `_Batch`), as a plain ORM write with capture suspended:

- `update` puts back the old value of each changed field;
- `create` deletes the row -- rows created later go first, so a child (or an
  award that PROTECTs its quote) leaves before its parent;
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
    RestrictedError,
    UniqueConstraint,
    Value,
    When,
)
from django.db.models.functions import Cast, Coalesce, Least

from connect_labs.supply_chain.history.context import capture_suspended
from connect_labs.supply_chain.history.models import Revision

# Rows written by one statement, when each has its own values.
BATCH_ROWS = 500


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


def _stamp(model, rows):
    """Fill the auto_now / auto_now_add fields a delete snapshot does not carry.

    `rows` is [(delete revision, values)] of one model. A raw insert skips
    `pre_save`, so without this they would be NULL and the insert would fail.
    Each row's own earlier revisions -- earlier in the order rewind itself
    uses, recorded_at then id, since a seeder can backdate `recorded_at` out of
    id order -- say when it was made and last changed; the delete itself is the
    fallback for a row whose history starts at its deletion.
    """
    stamps = [
        f for f in model._meta.concrete_fields if getattr(f, "auto_now", False) or getattr(f, "auto_now_add", False)
    ]
    rows = [(rev, values) for rev, values in rows if any(f.attname not in values for f in stamps)]
    if not rows:
        return
    recorded = {}  # {object_id: [(recorded_at, id)]}
    history = Revision.objects.filter(
        content_type_id=rows[0][0].content_type_id, object_id__in=[rev.object_id for rev, _ in rows]
    )
    for object_id, *when in history.values_list("object_id", "recorded_at", "id"):
        recorded.setdefault(object_id, []).append(tuple(when))
    for rev, values in rows:
        earlier = [when for when in recorded.get(rev.object_id, ()) if when < (rev.recorded_at, rev.id)]
        for field in stamps:
            if field.attname not in values:
                pick = max if field.auto_now else min
                values[field.attname] = pick(earlier)[0] if earlier else rev.recorded_at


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
    """A stretch of revisions, undone together in a few statements.

    A simulated campaign records thousands of stock issues, and correcting a
    dispensing rule deletes and posts them all again. Undoing each row on its
    own ran for minutes while holding the locks that answer every other past
    view "busy".

    Undoing all the updates, then all the creates, then all the deletes gives
    the same rows as undoing them newest first: a value an update puts back was
    there before any row created later, so it cannot point at one, and a row
    put back may need a unique value a later row still holds. The one way the
    order shows is a unique value an update puts back while a later row is
    still holding it, so `add_update` refuses an update that could collide and
    the caller undoes it in its place.

    A row deleted and, further back, changed or created is settled here before
    it is written: the older value goes into the row to put back, and a row
    whose creation is undone too is never put back at all.

    A created row that a row still there names is left in place and carried into
    the next batch, which may undo what names it. After the last one it is kept.
    A row waiting to be put back counts as there.
    """

    def __init__(self):
        self.updates = {}  # {(model, pk): {attname: old value, as stored}}
        self.creates = {}  # {model: [pk]}, models in the order their newest row was made
        self.rows = []  # [(model, pk)] of the creates, newest first
        self.restored = {}  # {(model, pk): (delete revision, {attname: value, as stored})}
        self.named = {}  # {(model, pk): {(model, pk) of an update or restored row that names it}}
        self.kept = []  # [(model, pk)] of the creates this undo left in place
        self.new_creates = False  # whether any were added, beyond those carried over

    def _note_names(self, model, pk, values):
        for attname, target in _points_at(model).items():
            if values.get(attname) is not None:
                self.named.setdefault((target, str(values[attname])), set()).add((model, pk))

    def _is_named(self, key):
        """Whether a row this batch changes or puts back may name `key`'s row."""
        return any(
            other != key and (other in self.restored or other in self.updates) for other in self.named.get(key, ())
        )

    def add_update(self, model, pk, old):
        if (model, pk) in self.restored:
            self.restored[model, pk][1].update(old)
            self._note_names(model, pk, old)
            return True
        names, special = _unique(model)
        if special or any(k in names and v is not None for k, v in old.items()):
            return False
        # Revisions come newest first, so an older one's value is the one to keep.
        self.updates.setdefault((model, pk), {}).update(old)
        self._note_names(model, pk, old)
        return True

    def add_delete(self, model, rev):
        self.restored[model, rev.object_id] = (rev, dict(rev.before))
        self._note_names(model, rev.object_id, rev.before)

    def add_create(self, model, pk):
        if (model, pk) in self.restored:
            if not self._is_named((model, pk)):
                del self.restored[model, pk]
                return
            # What names it may keep it: put it back, and let the undo below decide.
            self.undo()
        self.creates.setdefault(model, []).append(pk)
        self.rows.append((model, pk))
        self.new_creates = True

    def undo(self, last=False):
        _put_back_all(self.updates)
        if not (self.new_creates or last):
            # Only carried rows are left: they wait for more creates, or the end.
            _insert_all(self.restored)
            self.updates, self.restored, self.named = {}, {}, {}
            return
        # A row about to be put back names these, so they stay for now.
        self.kept = [key for key in self.rows if any(o != key and o in self.restored for o in self.named.get(key, ()))]
        if self.kept:
            held = set(self.kept)
            self.rows = [key for key in self.rows if key not in held]
            self.creates = {m: [pk for pk in pks if (m, pk) not in held] for m, pks in self.creates.items()}
        again = last and bool(self.kept)
        # Newest-made model first, but one whose rows another still names waits for it.
        waiting = [m for m in self.creates if self.creates[m]]
        while waiting:
            named = {m: any(m in _protects(other) for other in waiting if other is not m) for m in waiting}
            for model in sorted(waiting, key=named.get):
                try:
                    with transaction.atomic():
                        _delete_together(model, self.creates[model])
                except (ProtectedError, RestrictedError):
                    continue
                waiting.remove(model)
                break
            else:
                if self._keep_named(waiting):
                    waiting = [m for m in waiting if self.creates[m]]
                    continue
                # What is left protects each other's rows: undo it in recorded order.
                for model, pk in self.rows:
                    if model in waiting:
                        model._base_manager.filter(pk=pk).delete()
                break
        _insert_all(self.restored)
        kept = self.kept
        self.__init__()
        for model, pk in kept:
            self.add_create(model, pk)
        self.new_creates = False
        if again:  # what names them is in place now, so this decides whether they stay
            self.undo(last=True)

    def _keep_named(self, waiting):
        """Leave in place the rows a row that stays still names; True if there were any.

        On a synthetic program a row counts from its evidence day (`_when`), so
        a delivery dated the 4th can name a store that was only written down on
        the 22nd. The delivery had happened by the 4th, so its store existed by
        then too: keep it, rather than fail the whole page on the PROTECT.
        """
        kept = False
        for model in waiting:
            going = self.creates[model]
            named = set()
            for key in _named_by(model)[0]:
                if key.remote_field.on_delete not in (PROTECT, RESTRICT):
                    continue
                naming = key.model._base_manager.filter(**{f"{key.name}__in": going})
                if key.model in waiting:
                    naming = naming.exclude(pk__in=self.creates[key.model])
                named.update(str(pk) for pk in naming.values_list(key.attname, flat=True))
            if named:
                kept = True
                self.kept += [(m, pk) for m, pk in self.rows if m is model and str(pk) in named]
                self.creates[model] = [pk for pk in going if str(pk) not in named]
                self.rows = [(m, pk) for m, pk in self.rows if m is not model or str(pk) not in named]
        return kept


@cache
def _points_at(model):
    """{attname: model it points at} for the foreign keys of `model`."""
    return {f.attname: f.related_model for f in model._meta.concrete_fields if f.is_relation}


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


def _put_back_all(updates):
    """Undo updates, {(model, pk): {attname: old value, as stored}}, in as few statements as they allow."""
    alike = {}  # {(model, attnames): {values as text: (old, [pk])}}
    for (model, pk), old in updates.items():
        old = {k: v for k, v in old.items() if k in _fields(model)}
        text = json.dumps(old, sort_keys=True, cls=DjangoJSONEncoder)
        alike.setdefault((model, frozenset(old)), {}).setdefault(text, (old, []))[1].append(pk)
    for (model, attnames), groups in alike.items():
        apart = []
        for old, pks in groups.values():
            # bulk_update() writes a JSON null where update() writes a NULL.
            null_json = any(v is None and isinstance(_fields(model)[k], JSONField) for k, v in old.items())
            if null_json or len(groups) == 1:
                _put_back(model, pks, old)
            else:
                known = _known(model, old)
                apart += [model(pk=_coerce(model, model._meta.pk.attname, pk), **known) for pk in pks]
        if apart and attnames:
            names = [_fields(model)[k].name for k in attnames]
            model._base_manager.bulk_update(apart, names, batch_size=BATCH_ROWS)


def _insert_all(restored):
    """Put deleted rows back, {(model, pk): (delete revision, {attname: value, as stored})}."""
    by_model = {}
    for (model, _pk), (rev, before) in restored.items():
        by_model.setdefault(model, []).append((rev, _known(model, before)))
    for model, rows in by_model.items():
        for start in range(0, len(rows), BATCH_ROWS):
            some = rows[start : start + BATCH_ROWS]
            _stamp(model, some)
            # As `save_base(raw=True)` inserts a row: no signal, and no `pre_save` to restamp it.
            model._base_manager.all()._insert(
                [model(**values) for _rev, values in some],
                fields=[f for f in model._meta.local_concrete_fields if not f.generated],
                using=connection.alias,
                raw=True,
            )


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
                batch.add_delete(model, rev)
        batch.undo(last=True)
    return undone
