"""What a data space gives whoever is working in it: one answer, on the space itself.

A space's sources are opportunities. Its ACCESS is everything that can be read without going
beyond them, for the person who opened it: those opportunities, and each workflow that reads
only them -- with the indicators it defines, the pipelines those are built from, and the
registry that defines them. So a workflow need not be CHOSEN to be used; it must only read
nothing the space does not already hold.

``data_describe`` returns it as ``access``, and the page's agent is held to it
(``page_holds``): what the agent is told it may use and what it is allowed to use are the same
object. The rule itself is ``Access.allows`` -- opportunities, never names -- so a workflow this
does not list (not an indicator report, or past the few ``indicator_offer`` finds) is judged the
same way when a call names it.

Definitions and ids only, never rows. Everything is read as the caller.
"""

from __future__ import annotations

from dataclasses import dataclass

from connect_labs.labs.access.scopes import Caller

from . import indicator_offer

_SCOPE_KEYS = ("opportunity_id", "program_id", "organization_id")

RULE = (
    "Everything here can be read now: `opportunities`, and each of `workflows`, which reads only those. A workflow "
    "with `chosen: false` was not picked by the person and needs no asking: pass its `workflow` to data_describe / "
    "data_query (with space_id in a data space) and say in your answer which workflow the figure comes from. "
    "`needs_choosing` lists workflows that also read opportunities outside this selection."
)


def scope_pairs(mapping) -> set:
    """``{(key, id)}`` for the scopes a mapping names."""
    out = set()
    for key in _SCOPE_KEYS:
        try:
            out.add((key, int((mapping or {})[key])))
        except (KeyError, TypeError, ValueError):
            continue
    return out


@dataclass(frozen=True)
class Access:
    opportunity_ids: tuple[int, ...] = ()
    #: ``indicator_offer.brings`` entries, each with ``chosen``.
    workflows: tuple[dict, ...] = ()
    #: Offers that also read opportunities the space does not hold.
    needs_choosing: tuple[dict, ...] = ()

    def allows(self, opportunity_ids) -> bool:
        """THE rule: reading these opportunities stays inside the space."""
        ids = {int(o) for o in opportunity_ids or ()}
        return bool(ids) and ids <= set(self.opportunity_ids)

    @property
    def pipeline_ids(self) -> frozenset:
        return frozenset(int(p["pipeline_id"]) for w in self.workflows for p in w["pipelines"])

    @property
    def registry_ids(self) -> frozenset:
        return frozenset(int(w["registry_id"]) for w in self.workflows if w.get("registry_id") is not None)

    @property
    def scopes(self) -> frozenset:
        """Where those definitions live. Naming one gives nothing by itself: every definition
        read also checks the id it asks for."""
        out = {("opportunity_id", int(o)) for o in self.opportunity_ids}
        for w in self.workflows:
            out |= scope_pairs(w["workflow"])
            for p in w["pipelines"]:
                out |= scope_pairs(p.get("home_scope"))
        return frozenset(out)

    def as_dict(self) -> dict:
        return {
            "opportunities": list(self.opportunity_ids),
            "workflows": [dict(w) for w in self.workflows],
            "needs_choosing": indicator_offer.for_agent(list(self.needs_choosing)),
            "rule": RULE,
        }


def of(caller: Caller, opened) -> Access:
    """The access of an open space (``spaces.open`` / ``generate``), as the caller, now."""
    selection = opened.selection
    ids = tuple(sorted(int(o) for o in opened.space.opportunity_ids))
    if selection.workflow:
        entry = {**indicator_offer.selected(selection), "chosen": opened.through is None}
        return Access(opportunity_ids=ids, workflows=(entry,))
    offers = indicator_offer.find(caller, selection)
    inside = tuple({**o["definitions"], "chosen": False} for o in offers if not o["also_reads"])
    return Access(opportunity_ids=ids, workflows=inside, needs_choosing=tuple(o for o in offers if o["also_reads"]))
