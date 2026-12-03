"""The Implementations page's view: the cached ranking with the what-if applied, filtered, ordered and rolled up."""

from __future__ import annotations

from urllib.parse import urlencode

from connect_labs.effectiveness.implementation.build import cached_ranking
from connect_labs.effectiveness.implementation.catalog import models
from connect_labs.effectiveness.implementation.totals import programmes, rollup
from connect_labs.effectiveness.implementation.whatif import (
    apply_what_if,
    filters_from,
    passes,
    rank_rows,
    what_if_from,
)

#: What the Implementations page's settings rail leaves out (``describe.rail``): deliveries happened where they
#: happened, so there are no places to choose and no plan; a delivery's people are counted, so how far to trust a
#: place's estimate (``trust``) and the model-or-observed price for people not yet reached (``cost_basis``) do not
#: apply; Kangaroo Care's risk is always scaled to the place a delivery reached (``build._stances``).
RAIL_LEAVES_OUT = ("places", "plan", "trust", "place_risk", "cost_basis", "st.kc_place_risk")


def scenario_of(params):
    """The scenario a link describes, as Implementations reads it: every programme unless the link names some.
    Raises ``explore.ExploreError`` for an input that is not one of its model's."""
    from connect_labs.effectiveness.scenario import Scenario

    params = dict(params.items())
    params.setdefault("models", ",".join(models()["models"]))
    return Scenario.from_params(params)


def settings_from(params) -> dict:
    """What the ranking is worked out under: the stances and baseline method (``stances.from_params``) and the
    person's own model inputs (``i.<model>.<input>``, as a scenario link carries them; ``stances.model_overrides``
    applies them). The dials (``<model>_<dial>``) re-price rows after (``apply_what_if``), so they are not here."""
    from connect_labs.effectiveness import stances

    sc = scenario_of(params)
    out = dict(stances.from_params(params))
    for m, inputs in sorted(sc.overrides.items()):
        for k, v in sorted(inputs.items()):
            out[f"i.{m}.{k}"] = v
    return out


def view(params, data: dict | None = None) -> dict:
    """The page's view under ``params``: what-if applied, filtered, ranked, with its roll-up and programme split,
    and the scenario described in the CEA's areas (``describe``) for the settings rail's badges."""
    from connect_labs.effectiveness import describe

    settings = settings_from(params)
    data = data if data is not None else cached_ranking(settings)
    what_if = what_if_from(params, data["bar_x"])
    flt = filters_from(params)
    rows = [r for r in apply_what_if(data["rows"], what_if) if passes(r, flt)]
    rows = rank_rows(rows, what_if["rank"])
    notes = footnote(rows, settings, what_if["bar"])
    return {
        "rows": rows,
        "notes": notes,
        "totals": rollup(rows),
        "programmes": programmes(rows),
        "what_if": what_if,
        "filters": flt,
        "bar_x": what_if["bar"],
        # the stances and baseline method the figures rest on, for the page's Stances panel
        "stances": data.get("stances"),
        "description": describe.describe(scenario_of(params)),
    }


def footnote(rows: list[dict], settings: dict, bar: float) -> list[dict]:
    """Mark each row's multiple with the notes that apply to a delivered opportunity, numbered once under the table
    (``footnotes.Book``, the vocabulary Market size, the Workspace, a group and the country page use), and link its
    country to the country page under the same stances and baseline method (``country_path``). Rows are copies'
    fields set in place: ``iso3``, ``country_path`` and ``notes`` (the markers). Returns the numbered notes.

    What applies to a delivery: below the bar (at the page's bar), a model input of its country that rests on a
    fallback (``register.fallbacks``), published estimates of its country's input that differ by more than 2x, and
    the stances its programme runs under. What does not: the counts' notes (sized at country level, regional
    low-birthweight rate, births far from the UN's, partial counts), since a delivery's people are counted, not
    estimated from a population; and KC's single risk figure, since a delivery's KC risk is always scaled to its
    place."""
    from django.urls import reverse

    from connect_labs.effectiveness import footnotes, judgement, register, sources
    from connect_labs.effectiveness import stances as stance_mod
    from connect_labs.effectiveness.footnotes import Book, Note
    from connect_labs.effectiveness.implementation.catalog import STATUS_MODELLED, iso3_for

    book = Book()
    link = stance_mod.to_params(settings)
    # the stances a programme runs under: KC's risk by place is always on here (``build._stances``)
    used = {m: stance_mod.phrases(settings, True, [m]) for m in ("chc", "mbw", "kc")}
    of_country: dict[tuple[str, str], list[Note]] = {}

    def country_notes(model: str, iso3: str, name: str) -> list[Note]:
        """A country's input notes, named with the country: one list under a table of many countries."""
        if (model, iso3) not in of_country:
            got = footnotes.for_inputs(model, register.fallbacks(model, iso3))
            figs = sources.spread(model, iso3)
            if sources.disagree(figs):
                got.append(
                    Note(
                        "sources_disagree",
                        footnotes.disagree_text(footnotes.programme_code(model), judgement.disagreement([], figs)),
                    )
                )
            of_country[(model, iso3)] = [Note(n.key, f"{name}: {n.text}", n.scope) for n in got]
        return of_country[(model, iso3)]

    for r in rows:
        iso3 = iso3_for(r.get("country") or "")
        r["iso3"] = iso3
        r["country_path"] = (
            f"{reverse('cea:country', args=[iso3])}?{urlencode({'models': r['model'], 'iso': iso3, **link})}"
            if iso3 and r.get("model")
            else None
        )
        got: list[Note] = []
        if r.get("status") == STATUS_MODELLED and r.get("model") and iso3:
            if r.get("x") is not None and not r.get("clears_bar"):
                got.append(footnotes.below_bar(bar))
            got.extend(country_notes(r["model"], iso3, r.get("country_name") or iso3))
            got.extend(footnotes.for_column(r["model"], used.get(r["model"]) or [], "the stances set on this page"))
        r["notes"] = book.add(got)
    return book.entries()
