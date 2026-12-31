"""Data spaces: the one thing every read of visit data goes through.

A space is a fixed set of sources (``models.DataSpace``) -- opportunities, programs frozen
to the opportunities they had, or one workflow -- resolved as the caller. Every read on the
Data page and through the ``data_*`` tools takes one (``service`` refuses anything else),
and there are exactly two ways to get one:

* ``generate`` -- an UNSAVED space from a selection, made for this call: each source
  resolved as the caller now, a program to the opportunities of it they hold now. Nothing
  is written. This is what the Data page reads when no space is open, and what a person's
  own saved query reads when it is opened.
* ``open`` -- a SAVED space by id, if the caller holds every one of its sources now.

``from_request`` is the door both surfaces use (a ``space_id`` opens, a selection
generates), and ``save`` writes a generated space's sources as a new saved space. Either
way the sources are resolved here, through ``_resolve``, and nowhere else
(``tests/test_spaces_gate.py``). The design is
docs/superpowers/specs/2026-10-24-data-spaces-design.md (and, for one path,
docs/superpowers/specs/2026-10-24-one-path-through-data-spaces.md); its rules, as this
module keeps them:

1. **You may open a saved space only while you hold every one of its sources, now.**
   ``open`` resolves the space's frozen opportunities as the caller -- refusing anything
   they do not hold -- on every call. Nothing is stored as a grant: there is no sharing
   step and no membership table. A teammate who holds the same sources sees the space;
   someone who loses one opportunity loses all of it.
2. **Programs are frozen to their opportunities.** A program source records the
   opportunities it had when it was added. Opening needs the program held AND every one of
   those opportunities held. Both checks, because holding a program does not mean holding
   all of it: ``scopes.program_ids`` is the programs whose organisation the person belongs
   to (Connect's ``opp_org_program_list``: a program manager, who holds every opportunity of
   it), but a labs-only program counts as held as soon as ONE of its opportunities is
   visible (``scopes.labs_only_program_ids``). Checking every frozen opportunity makes "no
   partial view" true whichever way a program is held. A generated space freezes too, at
   the moment it is made: what one call reads never moves under it.
3. **A space you may not open is ``not_found``** -- the same answer as one that does not
   exist, so its name does not leak. Only "we could not find out what you hold"
   (``scopes_unavailable``) is said as itself: that is a fact about Connect, not the space.

4. **The audience can only narrow** (the ACL section of the design). After the data rule
   passes, ``open`` asks the space's audience (``AUDIENCES``: ``holders`` lets everyone who
   passed in, ``private`` only the space's managers). Refused by the audience is the same
   ``not_found``. A new audience is one function in ``AUDIENCES``, asked only after the data
   rule, so adding one can never let anyone see data they do not hold.

**Roles.** Managers (the creator, and anyone a manager adds) change the sources, the audience
and the managers, archive the space and delete any item; members (anyone else who can open
it) run, save, and delete items they saved. Each of those writes takes an already-opened
space and checks the role here (``NotManager``), so no door can skip it. None of them is
reachable by an agent: no ``data_*`` tool and no page action names one
(``tests/test_spaces_gate.py``).
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field, replace

from django.contrib.auth import get_user_model
from django.utils import timezone

from connect_labs.labs.access import scopes
from connect_labs.labs.access.scopes import Caller

from . import limits, scope
from .models import DataSpace, KeptTable, SavedQuery, SpaceArtifact, SpaceConversation

#: The ScopeError codes that mean "not yours" (or not a well-formed space): all not_found.
_NOT_YOURS = {"not_held", "no_opportunities", "bad_opportunity_ids", "bad_program_ids", "bad_scope"}


class SpaceNotFound(Exception):
    """No such space, or one the caller may not open -- deliberately the same answer."""

    code = "not_found"
    message = "There is no such data space, or you do not hold every one of its sources."


class NotManager(Exception):
    """The caller may open the space but is not one of its managers (or, deleting an item,
    did not save it). Said as itself: they can see the space, so nothing leaks."""

    code = "not_manager"
    message = "Only this space's managers can do that."


class LastManager(Exception):
    code = "last_manager"
    message = "A space needs at least one manager. Add another before removing this one."


class NotEligible(Exception):
    """The person named cannot be made a manager. Deliberately one answer whatever the reason
    (no such person, does not hold every source, cannot be asked, is you): why would say what
    someone else holds."""

    code = "not_eligible"
    message = "That person cannot be made a manager of this space."


class BadAudience(Exception):
    code = "bad_audience"

    def __init__(self):
        super().__init__(self.message)

    @property
    def message(self) -> str:
        return "The audience must be one of: " + ", ".join(sorted(AUDIENCES)) + "."


class BadTimeout(Exception):
    code = "bad_timeout"

    def __init__(self):
        super().__init__(self.message)

    @property
    def message(self) -> str:
        low = limits.MIN_STATEMENT_TIMEOUT_MS // 1000
        high = limits.MAX_STATEMENT_TIMEOUT_MS // 1000
        return (
            f"The query time limit must be a whole number of seconds from {low} to {high}, or empty for the default."
        )


class NotThisSpace(Exception):
    """A conversation that was not started on this space's page. Only one begun here may
    be saved here, so a space's list is its own conversations."""

    code = "not_this_space"
    message = "Only a conversation started on this space's page can be saved to it."


class BadConversation(Exception):
    code = "bad_conversation"
    message = "That is not a canopy conversation id."


class AlreadySaved(Exception):
    code = "already_saved"
    message = "This conversation is already saved in this space."


class OutsideSpace(Exception):
    """A call named a saved space AND a selection that is not the space's own sources.
    A space brings its own sources: one held to a space cannot widen or swap what it reads."""

    code = "outside_space"

    def __init__(self, space_id: int):
        self.space_id = space_id
        super().__init__(self.message)

    @property
    def message(self) -> str:
        if self.space_id is None:
            return "This reads the page's selection and nothing else: it cannot name other sources."
        return (
            f"This call is held to data space {self.space_id}: it reads only the space's sources. "
            "Pass space_id alone, or with a workflow that reads only the space's opportunities "
            "({id, opportunity_id} or {id, program_id})."
        )


class SpaceChanged(Exception):
    """The caller holds everything the space froze, but its workflow now reads other
    opportunities. Running it would answer over a different set than its name says, so it
    is refused until someone updates the space's sources."""

    code = "sources_changed"

    def __init__(self, added: list[int], removed: list[int]):
        self.added, self.removed = added, removed
        super().__init__(self.message)

    @property
    def message(self) -> str:
        return (
            "This space's workflow now reads different opportunities than when the space was made "
            f"(added {self.added or 'none'}, removed {self.removed or 'none'}). Update the space's sources."
        )


@dataclass
class Selection:
    """What a space reads, resolved as the caller: opportunities (each held), the programs
    they came from, and -- for a workflow -- the workflow and its pipelines' relations."""

    opportunities: list
    programs: list[dict] = field(default_factory=list)
    workflow: dict | None = None
    relations: list = field(default_factory=list)
    not_offered: list[dict] = field(default_factory=list)
    #: The workflow's semantic registry as ``sem_*`` relations (``semantic_relations``), or None.
    semantic: object | None = None

    @property
    def ids(self) -> list[int]:
        return [o.id for o in self.opportunities]

    def as_dict(self) -> dict:
        return {
            "opportunities": [{"id": o.id, "name": o.name, "llo": o.llo} for o in self.opportunities],
            "programs": self.programs,
            "workflow": self.workflow,
            "pipelines": [
                {
                    "relation": r.name,
                    "alias": r.alias,
                    "pipeline_id": r.pipeline_id,
                    "name": r.pipeline_name,
                    "stage": r.stage,
                }
                for r in self.relations
            ],
            "pipelines_not_offered": self.not_offered,
            **({"semantic_relations": list(self.semantic.names)} if self.semantic is not None else {}),
        }


def _resolve(caller: Caller, opportunity_ids=None, *, program_ids=None, workflow: dict | None = None) -> Selection:
    """Resolve sources as the caller, refusing anything they do not hold. Here and only here.

    Either programs and/or opportunities (a program is the opportunities of it the
    caller holds), or one workflow -- whose opportunities are the ones it reads,
    every one held, plus its pipelines as relations. Not both: a workflow's pipeline
    relations cover only its own opportunities, and ``visits`` beside them over a
    different set would answer a different question without saying so.
    """
    if workflow:
        if opportunity_ids or program_ids:
            raise scope.ScopeError(
                "bad_scope", "choose a workflow, or programs and opportunities -- a workflow brings its own"
            )
        from connect_labs.labs.integrations.connect.api_client import LabsAPIError

        from .pipelines import workflow_selection
        from .workflow_context import WorkflowNotFound

        try:
            chosen = workflow_selection(
                caller,
                int(workflow["id"]),
                opportunity_id=workflow.get("opportunity_id"),
                program_id=workflow.get("program_id"),
                registry=_registry_ref(workflow.get("registry")),
                pipelines=_pipeline_refs(workflow.get("pipelines")),
            )
        except (KeyError, TypeError, ValueError) as e:
            raise scope.ScopeError("bad_scope", "workflow needs an id and its opportunity_id or program_id") from e
        except LabsAPIError as e:
            if e.status_code in (403, 404):  # Connect's own "not yours" or "no such record"
                raise WorkflowNotFound(f"No workflow {workflow['id']} readable in that scope.") from e
            # Connect could not say, which is no answer about the person or the workflow.
            raise scope.ScopeError(
                "scopes_unavailable", "Connect could not be asked for this workflow just now. Try again shortly."
            ) from e
        return Selection(
            opportunities=chosen.opportunities,
            workflow=chosen.workflow,
            relations=chosen.relations,
            not_offered=chosen.not_offered,
            semantic=chosen.semantic,
        )
    opps, programs = scope.expand(caller, opportunity_ids or [], program_ids or [])
    return Selection(opportunities=opps, programs=programs)


@dataclass
class OpenSpace:
    """A space the caller may read, saved or generated, with its sources resolved as them, now.

    The only thing ``service`` reads visit data over. Made by ``open`` (saved: ``space`` is
    the stored row) or ``generate`` (unsaved: ``space`` is an unsaved row holding the frozen
    sources, and ``requested`` is the selection it was made from)."""

    space: DataSpace
    selection: Selection
    #: Per program source: opportunities the caller holds in it that the space did not
    #: freeze (the program gained them). Only ones the caller holds, so nothing new leaks.
    new_in_programs: list[dict] = field(default_factory=list)
    #: Only from ``open(..., allow_changed=True)``: how a workflow space's workflow moved
    #: (``{added, removed, message}``). Such a space is shown and its sources may be
    #: updated, but nothing runs over it.
    changed: dict | None = None
    #: A generated space's selection as asked for -- programs as programs, so a link back
    #: to the page (or a personal saved query) asks again rather than for today's freeze.
    requested: dict = field(default_factory=dict)
    #: Whether the person who opened it is one of its managers (``open`` sets it).
    is_manager: bool = False
    #: Who opened it: the id of the user whose rules it passed.
    viewer_id: int | None = None
    #: The workflow a call reads this saved space THROUGH (``through``), when it is not the
    #: space's own source: ``selection`` is then that workflow's, inside the space.
    through: dict | None = None

    @property
    def saved(self) -> bool:
        return self.space.pk is not None

    @property
    def statement_timeout_ms(self) -> int:
        """How long each statement over this space may run: the stored value clamped to
        ``limits.MAX_STATEMENT_TIMEOUT_MS`` here, on every open, never trusted raw."""
        return limits.applied_statement_timeout_ms(self.space.statement_timeout_ms)

    @property
    def id(self) -> int | None:
        return self.space.pk

    def as_dict(self) -> dict:
        s = self.space
        programs = _program_names(self.selection.opportunities, s.program_ids)
        return {
            "id": s.pk,
            "saved": self.saved,
            "name": s.name,
            "description": s.description,
            "sources": {
                "programs": [
                    {
                        "id": pid,
                        "name": programs.get(pid) or f"Program {pid}",
                        "opportunity_ids": _of_program(self, pid),
                    }
                    for pid in s.program_ids
                ],
                "opportunities": [
                    {"id": o.id, "name": o.name, "llo": o.llo, "program_id": o.program_id}
                    for o in self.selection.opportunities
                ],
                "workflow": (
                    {**s.workflow, "name": (self.selection.workflow or {}).get("name")} if s.workflow else None
                ),
            },
            "opportunity_ids": list(s.opportunity_ids),
            "program_ids": list(s.program_ids),
            "workflow": dict(s.workflow) or None,
            "new_in_programs": self.new_in_programs,
            "changed": self.changed,
            "audience": s.audience,
            # The limit that applies (clamped), and whether the space set its own.
            "statement_timeout_s": self.statement_timeout_ms // 1000,
            "statement_timeout_custom": s.statement_timeout_ms is not None,
            "statement_timeout_max_s": limits.MAX_STATEMENT_TIMEOUT_MS // 1000,
            "managers": _managers(s) if self.saved else [],
            "is_manager": self.is_manager,
            "created_by": getattr(s.created_by, "username", None),
            "created_at": s.created_at.isoformat() if s.created_at else None,
            "updated_at": s.updated_at.isoformat() if s.updated_at else None,
        }


def _of_program(opened: OpenSpace, program_id: int) -> list[int]:
    return sorted(o.id for o in opened.selection.opportunities if o.program_id == program_id)


def _program_names(opps, program_ids) -> dict[int, str]:
    names = {o.program_id: o.program_name for o in opps if o.program_id is not None and o.program_name}
    return {pid: names.get(pid, "") for pid in program_ids or []}


def _managers(space: DataSpace) -> list[dict]:
    return sorted(
        ({"id": u.pk, "username": u.username} for u in space.managers.all()), key=lambda m: m["username"].lower()
    )


def _manager_ids(space: DataSpace) -> set[int]:
    return {u.pk for u in space.managers.all()}


def _user(caller: Caller):
    return caller.user if caller.user is not None else getattr(caller.request, "user", None)


def _is_manager(space: DataSpace, user) -> bool:
    return bool(user is not None and getattr(user, "pk", None) is not None and user.pk in _manager_ids(space))


#: Who, among the people who pass the data rule, may open a space: audience -> (space, user)
#: -> bool. Asked by ``open`` and ``openable`` ONLY after the data rule passes, so an audience
#: can only narrow. An audience missing here admits nobody.
AUDIENCES = {
    DataSpace.HOLDERS: lambda space, user: True,
    DataSpace.PRIVATE: _is_manager,
}


def _admits(space: DataSpace, user) -> bool:
    audience = AUDIENCES.get(space.audience)
    return bool(audience and audience(space, user))


def _holds(space: DataSpace, held: scopes.Holdings) -> bool:
    """Rules 1 and 2 over what the caller holds: every program and every frozen opportunity."""
    return all(int(p) in held.program_ids for p in space.program_ids or []) and all(
        int(o) in held.opportunity_ids for o in space.opportunity_ids or []
    )


def _data_rule(caller: Caller, space: DataSpace):
    """Rules 1 and 2 for this caller: ``(frozen, selection, held)``, else ``SpaceNotFound`` --
    also when its workflow was deleted or is one they cannot read.

    Raises ``scope.ScopeError("scopes_unavailable")`` when what the caller holds, or the
    workflow, cannot be established (never read as "they hold nothing")."""
    from .workflow_context import WorkflowNotFound

    if not space.opportunity_ids:
        raise SpaceNotFound()
    try:
        held = scopes.holdings(caller)
    except scopes.ScopesUnavailable as e:
        raise scope.ScopeError("scopes_unavailable", scopes.UNKNOWABLE) from e
    if not _holds(space, held):
        raise SpaceNotFound()
    try:
        # Every frozen opportunity, through the same resolution every query uses: it
        # refuses one not held (and caps the count), so the space opens only whole.
        frozen = _resolve(caller, list(space.opportunity_ids))
        selection = frozen
        if space.workflow:
            selection = _resolve(caller, workflow=dict(space.workflow))
    except WorkflowNotFound as e:
        raise SpaceNotFound() from e
    except scope.ScopeError as e:
        if e.code in _NOT_YOURS:
            raise SpaceNotFound() from e
        raise
    return frozen, selection, held


def _row(space_id) -> DataSpace:
    try:
        pk = int(space_id)
    except (TypeError, ValueError) as e:
        raise SpaceNotFound() from e
    space = (
        DataSpace.objects.select_related("created_by")
        .prefetch_related("managers")
        .filter(pk=pk, archived_at__isnull=True)
        .first()
    )
    if space is None:
        raise SpaceNotFound()
    return space


def open(caller: Caller, space_id, *, allow_changed: bool = False) -> OpenSpace:  # noqa: A001 -- the one gate
    """The saved space, if the caller passes both rules now; else ``SpaceNotFound``.

    The data rule first (every source held now), then -- only if it passed -- the space's
    audience (``AUDIENCES``), which can only narrow it. Raises
    ``scope.ScopeError("scopes_unavailable")`` when what the caller holds cannot be
    established, and ``SpaceChanged`` when they may open it but the space's workflow has
    moved under it -- unless ``allow_changed`` (showing the space and updating its sources,
    never running a query), which returns it with ``changed`` set.
    """
    space = _row(space_id)
    frozen, selection, held = _data_rule(caller, space)
    user = _user(caller)
    if not _admits(space, user):
        raise SpaceNotFound()
    role = {"is_manager": _is_manager(space, user), "viewer_id": getattr(user, "pk", None)}
    if space.workflow:
        now, then = set(selection.ids), {int(o) for o in space.opportunity_ids}
        if now != then:
            moved = SpaceChanged(sorted(now - then), sorted(then - now))
            if not allow_changed:
                raise moved
            changed = {"added": moved.added, "removed": moved.removed, "message": moved.message}
            return OpenSpace(space=space, selection=frozen, changed=changed, **role)
    return OpenSpace(space=space, selection=selection, new_in_programs=_new_in_programs(caller, space, held), **role)


def _ints(values) -> list[int]:
    try:
        return sorted({int(v) for v in values or []})
    except (TypeError, ValueError) as e:
        raise scope.ScopeError("bad_opportunity_ids", "opportunity and program ids must be integers") from e


def _workflow_ref(workflow) -> dict:
    """``{id, opportunity_id | program_id}`` -- the scope a workflow is read in."""
    if not isinstance(workflow, dict):
        raise scope.ScopeError("bad_scope", "workflow needs an id and its opportunity_id or program_id")
    try:
        out = {"id": int(workflow["id"])}
        for key in ("opportunity_id", "program_id"):
            if workflow.get(key):
                out[key] = int(workflow[key])
    except (KeyError, TypeError, ValueError) as e:
        raise scope.ScopeError("bad_scope", "workflow needs an id and its opportunity_id or program_id") from e
    registry = _registry_ref(workflow.get("registry"))
    if registry:
        out["registry"] = registry
    added = _pipeline_refs(workflow.get("pipelines"))
    if added:
        out["pipelines"] = added
    return out


#: Pipelines a space may add to its workflow's own.
MAX_ADDED_PIPELINES = 10
_ALIAS = re.compile(r"^[a-z][a-z0-9_]{0,59}$")


def _pipeline_refs(pipelines) -> list[dict]:
    """Pipelines a space adds to its workflow's own, normalised: ``[{pipeline_id, alias,
    home_scope?, name?}]``.

    A semantic registry names its pipelines by alias, and a workflow may not carry the one a
    registry reads (a working copy made for another workflow). Adding the pipeline here, under
    that alias, lets the space read the registry without editing a workflow its readers share.
    Each is read exactly as the workflow's own pipelines are -- as the person, where it lives,
    over the workflow's opportunities, only if computed from Connect visits
    (``pipelines.workflow_selection``) -- so it reaches nothing ``visits`` does not.
    ``home_scope`` is ``{public: true}`` or one scope key; ``name`` only labels the page."""
    if not pipelines:
        return []
    if not isinstance(pipelines, list) or len(pipelines) > MAX_ADDED_PIPELINES:
        raise scope.ScopeError("bad_scope", f"a space adds at most {MAX_ADDED_PIPELINES} pipelines, as a list")
    out: list[dict] = []
    for p in pipelines:
        try:
            ref: dict = {"pipeline_id": int(p["pipeline_id"]), "alias": str(p["alias"]).strip().lower()}
            raw = p.get("home_scope") or {}
            if raw.get("public") is True:
                ref["home_scope"] = {"public": True}
            else:
                home = {k: int(raw[k]) for k in _REGISTRY_SCOPE_KEYS if raw.get(k) not in (None, "")}
                if len(home) > 1:
                    raise ValueError("one home scope")
                if home:
                    ref["home_scope"] = home
        except (KeyError, TypeError, ValueError, AttributeError) as e:
            raise scope.ScopeError(
                "bad_scope", "an added pipeline is {pipeline_id, alias, home_scope: public | one scope}"
            ) from e
        if not _ALIAS.match(ref["alias"]):
            raise scope.ScopeError(
                "bad_scope",
                f"pipeline alias {ref['alias']!r}: start with a letter; lower-case letters, digits and _ only",
            )
        if any(o["alias"] == ref["alias"] for o in out):
            raise scope.ScopeError("bad_scope", f"two added pipelines share the alias {ref['alias']!r}")
        if isinstance(p.get("name"), str) and p["name"].strip():
            ref["name"] = p["name"].strip()[:200]
        out.append(ref)
    return out


def workflow_held(caller: Caller, workflow, *, limit: int):
    """A workflow read as the caller, and its first ``limit`` opportunities, every one held
    (or ScopeError): ``(definition, token, owner, opportunity_ids, held)``. For listing what
    could be added to it; the space itself is still resolved by ``_resolve``."""
    from .workflow_context import read_workflow

    ref = _workflow_ref(workflow)
    definition, token, owner, opp_ids = read_workflow(
        caller, ref["id"], opportunity_id=ref.get("opportunity_id"), program_id=ref.get("program_id")
    )
    held = scope.resolve(caller, opp_ids[:limit]) if opp_ids else []
    return definition, token, owner, opp_ids, held


def _pipeline_refusal(selection: Selection, added: list[dict]) -> scope.ScopeError | None:
    """Why a pipeline a space added gives it nothing (unreadable, not from visits), or None."""
    aliases = {p["alias"] for p in added}
    for n in selection.not_offered:
        if not n.get("semantic_registry") and n.get("alias") in aliases:
            return scope.ScopeError(
                "bad_scope", f"Pipeline #{n.get('pipeline_id')} cannot be added as {n['alias']!r}: {n['reason']}"
            )
    return None


#: Keys a space's registry may carry: the ``registry_source`` a workflow binds, plus its name.
_REGISTRY_SCOPE_KEYS = ("organization_id", "program_id", "opportunity_id")


def _registry_ref(registry) -> dict | None:
    """A semantic registry a workflow source is read with, normalised, or None.

    ``{registry_id, public: true}`` for a shared registry, else ``{registry_id}`` with at most
    one home scope key; ``name`` is a label for the page, never used to read. The registry
    names its pipelines by alias, so it rides on a workflow -- whose pipelines those are --
    and reaches nothing the workflow's own pipelines do not (``semantic_relations.bind``)."""
    if not registry:
        return None
    if not isinstance(registry, dict):
        raise scope.ScopeError("bad_scope", "a registry is {registry_id, public | its home scope}")
    try:
        out: dict = {"registry_id": int(registry["registry_id"])}
        if registry.get("public") is True:
            out["public"] = True
        else:
            home = {k: int(registry[k]) for k in _REGISTRY_SCOPE_KEYS if registry.get(k) not in (None, "")}
            if len(home) > 1:
                raise ValueError("one home scope")
            out.update(home)
    except (KeyError, TypeError, ValueError) as e:
        raise scope.ScopeError("bad_scope", "a registry is {registry_id, public | one home scope}") from e
    if isinstance(registry.get("name"), str) and registry["name"].strip():
        out["name"] = registry["name"].strip()[:200]
    return out


def _registry_refusal(selection: Selection, registry: dict) -> scope.ScopeError | None:
    """Why a registry a space asked for did not bind to its workflow, or None if it did."""
    if selection.semantic is not None:
        return None
    why = next((n["reason"] for n in selection.not_offered if n.get("semantic_registry")), None)
    return scope.ScopeError(
        "bad_scope",
        f"Registry {registry['registry_id']} cannot be read with this workflow: "
        + (why or "its workflow could not be bound to it"),
    )


def generate(caller: Caller, opportunity_ids=None, *, program_ids=None, workflow=None) -> OpenSpace:
    """An unsaved space over a selection, for this call: each source resolved as the caller
    now (refusing anything not held), a program frozen to the opportunities of it they hold
    now, a workflow to the opportunities it reads now. Nothing is written."""
    selection = _resolve(caller, opportunity_ids, program_ids=program_ids, workflow=workflow)
    if selection.workflow:
        ref = _workflow_ref(workflow)
        # A pipeline or registry the person chose must be served, or the space would be
        # saved naming tables it cannot give; say why instead. Pipelines first: a registry
        # that reads an added pipeline fails because of it.
        if ref.get("pipelines"):
            refused = _pipeline_refusal(selection, ref["pipelines"])
            if refused is not None:
                raise refused
        if ref.get("registry"):
            refused = _registry_refusal(selection, ref["registry"])
            if refused is not None:
                raise refused
        sources = {"opportunity_ids": sorted(selection.ids), "program_ids": [], "workflow": ref}
        requested = {"opportunity_ids": [], "program_ids": [], "workflow": ref}
    else:
        sources = {
            "opportunity_ids": sorted(selection.ids),
            "program_ids": sorted(int(p["id"]) for p in selection.programs),
            "workflow": {},
        }
        requested = {"opportunity_ids": _ints(opportunity_ids), "program_ids": _ints(program_ids), "workflow": {}}
    return OpenSpace(space=DataSpace(name="", **sources), selection=selection, requested=requested)


def _names_other_sources(space: DataSpace, opportunity_ids, program_ids, workflow) -> bool:
    """Whether a call naming a saved space also names a selection that is not its own."""
    try:
        return bool(
            (opportunity_ids and set(_ints(opportunity_ids)) != {int(o) for o in space.opportunity_ids})
            or (program_ids and set(_ints(program_ids)) != {int(p) for p in space.program_ids})
            or (
                workflow
                and (
                    not isinstance(workflow, dict) or _ints([workflow.get("id")]) != _ints([space.workflow.get("id")])
                )
            )
        )
    except scope.ScopeError:
        return True


def from_request(caller: Caller, *, space_id=None, opportunity_ids=None, program_ids=None, workflow=None) -> OpenSpace:
    """The space a call reads -- the one door the Data page and the ``data_*`` tools use.

    With ``space_id``: that saved space, through ``open`` -- read through a workflow, when the
    call names one that reads only the space's opportunities (``read_through``). Anything else it names
    must be the space's own sources (``OutsideSpace`` otherwise), so a call held to a space
    cannot widen or swap what it reads. Without one: a space generated from the selection."""
    if space_id not in (None, ""):
        opened = open(caller, space_id)
        if (
            workflow
            and not opportunity_ids
            and not program_ids
            and _names_other_sources(opened.space, None, None, workflow)
        ):
            return read_through(caller, opened, workflow)
        held_to(opened, opportunity_ids=opportunity_ids, program_ids=program_ids, workflow=workflow)
        return opened
    return generate(caller, opportunity_ids, program_ids=program_ids, workflow=workflow)


def read_through(caller: Caller, opened: OpenSpace, workflow) -> OpenSpace:
    """The open space read through a workflow it does not name, for this call: its indicators and
    pipelines, over opportunities the space already holds. ``OutsideSpace`` when the workflow reads
    any other (or the caller cannot read it): a space's sources are never widened (``access``)."""
    from .workflow_context import WorkflowNotFound

    try:
        generated = generate(caller, workflow=workflow)
    except (WorkflowNotFound, scope.ScopeError) as e:
        if getattr(e, "code", "") == "scopes_unavailable":
            raise
        raise OutsideSpace(opened.id) from e
    if not set(generated.selection.ids) <= {int(o) for o in opened.space.opportunity_ids}:
        raise OutsideSpace(opened.id)
    return replace(opened, selection=generated.selection, through=generated.requested["workflow"])


def held_to(opened: OpenSpace, *, space_id=None, opportunity_ids=None, program_ids=None, workflow=None) -> None:
    """Refuse (``OutsideSpace``) a selection that is not the open space's own sources.

    What ``from_request`` asks of a call naming a saved space, asked of anything else that
    reads over an already-opened space and carries ids of its own: each of an artifact's
    named queries, at save and at every run (``service.artifact_queries``). A space brings
    its own sources; nothing read over it can widen or swap them."""
    other_space = space_id not in (None, "") and _ints([space_id]) != _ints([opened.id] if opened.saved else [])
    if other_space or _names_other_sources(opened.space, opportunity_ids, program_ids, workflow):
        raise OutsideSpace(opened.id)


def _new_in_programs(caller: Caller, space: DataSpace, held: scopes.Holdings) -> list[dict]:
    if not space.program_ids:
        return []
    frozen = {int(o) for o in space.opportunity_ids}
    seen = scope.directory(caller)
    out = []
    for pid in space.program_ids:
        added = sorted(
            o.id for o in seen.values() if o.program_id == pid and o.id in held.opportunity_ids and o.id not in frozen
        )
        if added:
            out.append({"program_id": pid, "opportunity_ids": added})
    return out


def openable(caller: Caller) -> list[dict]:
    """Every saved space the caller may open, grouped by program or opportunity, for the switcher.

    Rules 1 and 2 over one resolution of what the caller holds (``_holds``, which ``open``
    applies too), then the space's audience. A workflow space is listed on its frozen sources; opening it also checks
    the workflow, so one whose workflow moved says so when opened."""
    try:
        held = scopes.holdings(caller)
    except scopes.ScopesUnavailable as e:
        raise scope.ScopeError("scopes_unavailable", scopes.UNKNOWABLE) from e
    user = _user(caller)
    rows = DataSpace.objects.filter(archived_at__isnull=True).prefetch_related("managers").order_by("name")
    # Both rules, the data rule first: the audience is asked only of spaces that passed it.
    spaces = [s for s in rows if _holds(s, held) and _admits(s, user)]
    if not spaces:
        return []
    names = scope.directory(caller)
    groups: dict[str, dict] = {}
    for s in spaces:
        if s.program_ids:
            pid = int(s.program_ids[0])
            pname = next((o.program_name for o in names.values() if o.program_id == pid and o.program_name), "")
            key, label = f"program:{pid}", f"Program: {pname or pid}"
        elif len(s.opportunity_ids) == 1:
            oid = int(s.opportunity_ids[0])
            opp = names.get(oid)
            key, label = f"opportunity:{oid}", f"Opportunity: {opp.name if opp else oid}"
        else:
            key, label = "several", "Several opportunities"
        groups.setdefault(key, {"key": key, "label": label, "spaces": []})["spaces"].append(
            {
                "id": s.pk,
                "name": s.name,
                "description": s.description,
                "opportunity_ids": list(s.opportunity_ids),
                "program_ids": list(s.program_ids),
                "workflow": dict(s.workflow) or None,
            }
        )
    return sorted(groups.values(), key=lambda g: (g["key"] == "several", g["label"].lower()))


def _sources(generated: OpenSpace) -> dict:
    if generated.saved:
        raise ValueError("a saved space's sources come from a generated space")
    s = generated.space
    return {
        "opportunity_ids": list(s.opportunity_ids),
        "program_ids": list(s.program_ids),
        "workflow": dict(s.workflow),
    }


def save(caller: Caller, generated: OpenSpace, name: str, description: str = "") -> DataSpace:
    """Keep a generated space: its frozen sources, under a name, for everyone who holds them.
    Its creator is its first manager."""
    space = DataSpace.objects.create(name=name, description=description, created_by=caller.user, **_sources(generated))
    if caller.user is not None:
        space.managers.add(caller.user)
    return space


def require_manager(opened: OpenSpace) -> None:
    """Refuse unless the person who opened this saved space is one of its managers. ``open``
    has already held them to both rules, so a manager who lost a source never gets here."""
    if not (opened.saved and opened.is_manager):
        raise NotManager()


def _source_dict(space: DataSpace) -> dict:
    return {
        "opportunity_ids": list(space.opportunity_ids),
        "program_ids": list(space.program_ids),
        "workflow": dict(space.workflow),
    }


def update_sources(opened: OpenSpace, generated: OpenSpace) -> tuple[dict, dict]:
    """Re-freeze an OPEN saved space to a generated space's sources; ``(before, after)``.
    Managers only, from their own session after a confirm -- adding a source locks out
    everyone who does not hold it, and who that is cannot be known here."""
    require_manager(opened)
    space = opened.space
    before = _source_dict(space)
    for key, value in _sources(generated).items():
        setattr(space, key, value)
    space.save(update_fields=["opportunity_ids", "program_ids", "workflow", "updated_at"])
    return before, _source_dict(space)


def set_audience(opened: OpenSpace, audience) -> tuple[str, str]:
    """Managers only: who, among the people who hold every source, may open it; ``(before, after)``."""
    require_manager(opened)
    if audience not in AUDIENCES:
        raise BadAudience()
    space = opened.space
    before = space.audience
    space.audience = audience
    space.save(update_fields=["audience", "updated_at"])
    return before, audience


def set_statement_timeout(opened: OpenSpace, seconds) -> tuple[int | None, int | None]:
    """Managers only: how long each query in the space may run, in whole seconds, from the
    default to the cap (``limits``); empty or None goes back to the default. Stored in ms;
    ``(before, after)`` in ms (None: the default). No agent tool or page action reaches this
    (``tests/test_spaces_gate.py``): a longer limit costs the shared database."""
    require_manager(opened)
    if seconds in (None, ""):
        value = None
    else:
        whole_number = (isinstance(seconds, int) and not isinstance(seconds, bool)) or (
            isinstance(seconds, str) and seconds.strip().isascii() and seconds.strip().isdigit()
        )
        if not whole_number:
            raise BadTimeout()
        value = int(seconds) * 1000
        if not limits.MIN_STATEMENT_TIMEOUT_MS <= value <= limits.MAX_STATEMENT_TIMEOUT_MS:
            raise BadTimeout()
        if value == limits.DEFAULT_STATEMENT_TIMEOUT_MS:
            value = None
    space = opened.space
    before = space.statement_timeout_ms
    space.statement_timeout_ms = value
    space.save(update_fields=["statement_timeout_ms", "updated_at"])
    return before, value


def _names(space: DataSpace) -> list[str]:
    return [m["username"] for m in _managers(space)]


def find_person(handle) -> object | None:
    """A labs user by username or email, for "add a manager". None when there is no one
    (or more than one) -- the caller answers ``NotEligible`` either way."""
    handle = str(handle or "").strip()
    if not handle:
        return None
    User = get_user_model()
    found = list(User.objects.filter(username__iexact=handle)[:2]) or list(
        User.objects.filter(email__iexact=handle)[:2]
    )
    return found[0] if len(found) == 1 else None


def _passes_data_rule(space: DataSpace, user) -> bool:
    """Whether ``user`` holds every source of ``space`` now, asked as them (their own Connect
    token). False when it cannot be established: nobody is made a manager on a guess."""
    if user is None or not getattr(user, "is_active", False):
        return False
    caller = Caller(user=user, access_token=scopes._token_for(user))
    try:
        _data_rule(caller, space)
    except (SpaceNotFound, scope.ScopeError):
        return False
    return True


def add_manager(opened: OpenSpace, person) -> tuple[list[str], list[str]]:
    """Managers only: make ``person`` a manager too; ``(before, after)`` usernames.

    They must hold every source of the space now (the data rule, asked as them), and
    nobody can make themselves a manager. Any refusal is ``NotEligible``, whatever the
    reason, so it says nothing about what someone else holds."""
    require_manager(opened)
    space = opened.space
    if person is None or person.pk == opened.viewer_id or not _passes_data_rule(space, person):
        raise NotEligible()
    before = _names(space)
    space.managers.add(person)
    space = _refresh(space)
    opened.space = space
    return before, _names(space)


def remove_manager(opened: OpenSpace, user_id) -> tuple[list[str], list[str]]:
    """Managers only: stop ``user_id`` being a manager (yourself included), never the last one."""
    require_manager(opened)
    space = opened.space
    try:
        uid = int(user_id)
    except (TypeError, ValueError) as e:
        raise NotEligible() from e
    ids = _manager_ids(space)
    if uid not in ids:
        raise NotEligible()
    if ids == {uid}:
        raise LastManager()
    before = _names(space)
    space.managers.remove(uid)
    space = _refresh(space)
    opened.space = space
    return before, _names(space)


def _refresh(space: DataSpace) -> DataSpace:
    return DataSpace.objects.select_related("created_by").prefetch_related("managers").get(pk=space.pk)


def admin_add_manager(admin, space_id, person) -> tuple[list[int], list[str], list[str]]:
    """A labs admin (Dimagi staff, as Labs Admin) makes ``person`` a manager of a space they can
    open -- for a space none of whose managers can open it any more. ``(opportunity_ids,
    before, after)``.

    The admin need not hold the space: this reads nothing of it and shows nothing of it. The
    person must pass BOTH rules now, asked as them, through ``open`` (so a ``private``
    space with no manager who can open it stays closed). Nobody, an admin included, can make
    themselves a manager. ``PermissionError`` for a non-admin; ``NotEligible`` for every
    refusal about the person or the space, whatever the reason."""
    from connect_labs.utils.dimagi_user import is_dimagi_staff

    if not (admin is not None and admin.is_authenticated and is_dimagi_staff(admin)):
        raise PermissionError("Only a labs admin can do this.")
    if person is None or not getattr(person, "is_active", False) or person.pk == admin.pk:
        raise NotEligible()
    try:
        opened = open(Caller(user=person, access_token=scopes._token_for(person)), space_id, allow_changed=True)
    except (SpaceNotFound, scope.ScopeError) as e:
        raise NotEligible() from e
    space = opened.space
    before = _names(space)
    space.managers.add(person)
    return list(space.opportunity_ids), before, _names(_refresh(space))


def archive(opened: OpenSpace) -> DataSpace:
    """Managers only. Its kept tables -- the only rows a space stores -- are deleted with it."""
    require_manager(opened)
    space = opened.space
    space.archived_at = timezone.now()
    space.save(update_fields=["archived_at", "updated_at"])
    KeptTable.objects.filter(space=space).delete()
    return space


def queries(opened: OpenSpace):
    """The saved space's saved queries (every version)."""
    return SavedQuery.objects.select_related("owner").filter(space=opened.space)


def query_item(opened: OpenSpace, pk) -> SavedQuery | None:
    try:
        return queries(opened).filter(pk=int(pk)).first()
    except (TypeError, ValueError):
        return None


def may_delete(opened: OpenSpace, item: SavedQuery) -> bool:
    """A manager may delete any item; a member only one every version of which they saved."""
    if opened.is_manager:
        return True
    if opened.viewer_id is None:
        return False
    owners = set(queries(opened).filter(name=item.name).values_list("owner_id", flat=True))
    return owners == {opened.viewer_id}


def delete_item(opened: OpenSpace, item: SavedQuery) -> int:
    """Delete an item of the space, every version of its name: a manager, or a member who
    saved every version of it (``NotManager`` otherwise)."""
    if not may_delete(opened, item):
        raise NotManager()
    deleted, _ = queries(opened).filter(name=item.name).delete()
    return deleted


# --- artifacts: small labs pages kept in a space (models.SpaceArtifact) ---------------------
# Render code and the named queries it reads, never rows. Each function takes an
# already-opened space (both rules passed), so an artifact is listed, opened, saved and
# deleted only by someone who may open the space now. Running its queries is service's
# (``service.artifact_queries`` / ``run_artifact``): this module runs nothing.


def artifacts(opened: OpenSpace):
    """The saved space's artifacts (every version)."""
    return SpaceArtifact.objects.select_related("saved_by").filter(space=opened.space)


def artifact_item(opened: OpenSpace, pk) -> SpaceArtifact | None:
    try:
        return artifacts(opened).filter(pk=int(pk)).first()
    except (TypeError, ValueError):
        return None


def may_delete_artifact(opened: OpenSpace, item: SpaceArtifact) -> bool:
    """As ``may_delete`` for a saved query: a manager any; a member only one every version
    of which they saved."""
    if opened.is_manager:
        return True
    if opened.viewer_id is None:
        return False
    savers = set(artifacts(opened).filter(name=item.name).values_list("saved_by_id", flat=True))
    return savers == {opened.viewer_id}


def delete_artifact(opened: OpenSpace, item: SpaceArtifact) -> int:
    """Delete an artifact of the space, every version of its name: a manager, or a member who
    saved every version of it (``NotManager`` otherwise)."""
    if not may_delete_artifact(opened, item):
        raise NotManager()
    deleted, _ = artifacts(opened).filter(name=item.name).delete()
    return deleted


# --- saved conversations: pointers to canopy chat sessions (models.SpaceConversation) -----
# A pointer, never a transcript: canopy's session id, a label the saver typed, who and when.
# It grants nothing -- opening it asks canopy, as the person, and canopy's session ACL
# decides. Each function takes an already-opened space (both rules passed), so a
# conversation is listed, saved and deleted only by someone who may open the space now.

#: What canopy reports as the page a conversation was started on, for a space's page
#: (``views.DataView``'s ``resource``).
SPACE_RESOURCE = "labs-data-space://{id}"
#: The label when the saver types none: never canopy's title, never the conversation's words.
DEFAULT_LABEL = "Conversation, {date}"


def conversations(opened: OpenSpace):
    """The saved space's conversation pointers, newest first."""
    return SpaceConversation.objects.select_related("saved_by").filter(space=opened.space)


def conversation_item(opened: OpenSpace, pk) -> SpaceConversation | None:
    try:
        return conversations(opened).filter(pk=int(pk)).first()
    except (TypeError, ValueError):
        return None


def save_conversation(opened: OpenSpace, user, session_id, label, resource) -> SpaceConversation:
    """Keep a pointer to a canopy conversation in an open saved space: any member may.

    ``resource`` is where canopy says the conversation was started (the widget's report,
    relayed by the person's own browser): it must be THIS space's page (``NotThisSpace``).
    ``label`` is the saver's own words, or "Conversation, <date>". Nothing of the
    conversation itself is taken or kept."""
    import uuid

    from django.db import IntegrityError, transaction

    if not opened.saved:
        raise SpaceNotFound()
    try:
        sid = uuid.UUID(str(session_id or ""))
    except ValueError as e:
        raise BadConversation() from e
    if str(resource or "") != SPACE_RESOURCE.format(id=opened.id):
        raise NotThisSpace()
    text = " ".join(str(label or "").split())[:200] or DEFAULT_LABEL.format(
        date=timezone.localdate().strftime("%d %b %Y").lstrip("0")
    )
    try:
        with transaction.atomic():
            return SpaceConversation.objects.create(space=opened.space, session_id=sid, label=text, saved_by=user)
    except IntegrityError as e:
        raise AlreadySaved() from e


def may_delete_conversation(opened: OpenSpace, item: SpaceConversation) -> bool:
    """A manager may delete any pointer; a member, one they saved."""
    if opened.is_manager:
        return True
    return opened.viewer_id is not None and item.saved_by_id == opened.viewer_id


def delete_conversation(opened: OpenSpace, item: SpaceConversation) -> None:
    """Delete a pointer (never the conversation, which is canopy's): a manager, or the
    member who saved it (``NotManager`` otherwise)."""
    if not may_delete_conversation(opened, item):
        raise NotManager()
    item.delete()


def reads(space_id) -> list[int] | None:
    """The opportunities a space reads, for the "no user visit data" provenance gate only
    (``mcp/visit_access.py``): it checks every one is generated before a restricted call
    runs. Grants nothing and returns nothing to a caller -- the tool still opens the space
    through ``open``. None for no such space."""
    try:
        pk = int(space_id)
    except (TypeError, ValueError):
        return None
    ids = DataSpace.objects.filter(pk=pk, archived_at__isnull=True).values_list("opportunity_ids", flat=True).first()
    return sorted(int(i) for i in ids) if ids else None


# --- kept tables: query results stored in a space (models.KeptTable) -------------------------
# The one thing a space keeps that is rows. Each function takes an already-opened space (both
# rules passed), so a table is listed, saved, rebuilt and deleted only by someone who may open
# the space now. Building one (running its SQL) is ``kept``'s, which opens the space again as
# the person, on the worker; this module runs nothing.


def kept_tables(opened: OpenSpace):
    """The saved space's kept tables (none for a generated space: it has nowhere to keep them)."""
    if not opened.saved:
        return KeptTable.objects.none()
    return KeptTable.objects.select_related("saved_by", "built_by").filter(space=opened.space)


def kept_table_item(opened: OpenSpace, key) -> KeptTable | None:
    """A kept table of the space by id or by name."""
    rows = kept_tables(opened)
    if isinstance(key, int) or (isinstance(key, str) and key.isdigit()):
        return rows.filter(pk=int(key)).first()
    return rows.filter(name=str(key or "")).first()


def may_change_kept_table(opened: OpenSpace, item: KeptTable) -> bool:
    """A manager may replace or delete any table; a member one they saved."""
    if opened.is_manager:
        return True
    return opened.viewer_id is not None and item.saved_by_id == opened.viewer_id


def save_kept_table(opened: OpenSpace, user, name: str, sql: str, reads: list[str]) -> KeptTable:
    """Keep (or redefine) a table in an open saved space and mark it for building as ``user``.
    Redefining someone else's table needs a manager (``NotManager``). The caller has checked
    the name, the SQL and the caps (``kept.request_save``)."""
    if not opened.saved:
        raise SpaceNotFound()
    item = kept_tables(opened).filter(name=name).first()
    now = timezone.now()
    if item is None:
        return KeptTable.objects.create(
            space=opened.space,
            name=name,
            sql=sql,
            reads=reads,
            saved_by=user,
            status=KeptTable.QUEUED,
            requested_by=user,
            requested_at=now,
        )
    if not may_change_kept_table(opened, item):
        raise NotManager()
    item.sql, item.reads, item.saved_by = sql, reads, user
    item.status, item.error, item.requested_by, item.requested_at = KeptTable.QUEUED, "", user, now
    item.save(
        update_fields=["sql", "reads", "saved_by", "status", "error", "requested_by", "requested_at", "updated_at"]
    )
    return item


def request_kept_rebuild(opened: OpenSpace, user, item: KeptTable) -> KeptTable:
    """Mark a table of the space for building again, as ``user``: any member may (it changes
    no definition, and runs as them)."""
    if item.space_id != opened.id:
        raise SpaceNotFound()
    item.status, item.requested_by, item.requested_at = KeptTable.QUEUED, user, timezone.now()
    item.save(update_fields=["status", "requested_by", "requested_at", "updated_at"])
    return item


def delete_kept_table(opened: OpenSpace, item: KeptTable) -> None:
    """Delete a table and its rows (the database cascades them): a manager, or the member who
    saved it (``NotManager`` otherwise)."""
    if not may_change_kept_table(opened, item):
        raise NotManager()
    item.delete()


# --- held spaces: someone is working in it (labsdata/upkeep.py) ---------------------------

#: How long a read keeps a space held: a working day.
HOLD = dt.timedelta(hours=12)
#: A read re-marks a space at most this often (one UPDATE an hour, not one per query).
HOLD_REMARK = dt.timedelta(hours=1)


def mark_held(opened: OpenSpace, user) -> bool:
    """Someone read the space: keep its visits, pipelines and kept tables up in the background
    until ``HOLD`` from now, as ``user`` (``upkeep``). Writes only when the stored mark is
    more than ``HOLD_REMARK`` old. True when it wrote."""
    from django.db.models import Q

    if not opened.saved or getattr(user, "pk", None) is None or not getattr(user, "is_active", False):
        return False
    until = timezone.now() + HOLD
    return bool(
        DataSpace.objects.filter(pk=opened.id, archived_at__isnull=True)
        .filter(Q(held_until__isnull=True) | Q(held_until__lt=until - HOLD_REMARK))
        .update(held_until=until, held_by=user)
    )


def held_space_ids() -> list[int]:
    """The saved spaces someone is working in now (``mark_held``)."""
    return list(
        DataSpace.objects.filter(held_until__gt=timezone.now(), archived_at__isnull=True)
        .order_by("held_until")
        .values_list("pk", flat=True)
    )


def holder(space_id: int):
    """``(person, held_until)`` for a held space, else None."""
    space = (
        DataSpace.objects.filter(pk=space_id, held_until__gt=timezone.now(), archived_at__isnull=True)
        .select_related("held_by")
        .first()
    )
    if space is None or space.held_by is None:
        return None
    return space.held_by, space.held_until
