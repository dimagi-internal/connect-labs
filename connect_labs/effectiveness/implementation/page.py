"""The Implementations page's view: the cached ranking under the scenario, re-priced by its dials, filtered,
ordered and rolled up, with the scenario described for the settings rail."""

from __future__ import annotations

from urllib.parse import urlencode

from connect_labs.effectiveness import describe
from connect_labs.effectiveness.implementation.build import cached_ranking
from connect_labs.effectiveness.implementation.catalog import models
from connect_labs.effectiveness.implementation.pageview import passes, rank_rows, reprice_rows, view_from
from connect_labs.effectiveness.implementation.totals import no_model, programmes, rollup
from connect_labs.effectiveness.scenario import Scenario


def scenario_of(params) -> Scenario:
    """The scenario a link describes, as Implementations reads it: ``Scenario.from_params``, every programme unless
    the link names some. Raises ``explore.ExploreError`` for an input that is not one of its model's."""
    params = dict(params.items())
    params.setdefault("models", ",".join(models()["models"]))
    return Scenario.from_params(params)


def view(scenario: Scenario, params, data: dict | None = None) -> dict:
    """The page's view: the ranking under ``scenario`` (``cached_ranking``), each row re-priced by its dials, then the
    page's own view (``pageview.view_from(params)``: price, rank, filters) applied, with its roll-up, programme split,
    footnotes and the scenario described in the CEA's areas (``describe``, for the settings rail's badges)."""
    data = data if data is not None else cached_ranking(scenario)
    shown = view_from(params)
    bar = scenario.resolved_bar(data["bar_x"])
    rows = [r for r in reprice_rows(data["rows"], scenario, shown["price"], bar) if passes(r, shown, scenario.models)]
    rows = rank_rows(rows, shown["rank"])
    notes = footnote(rows, scenario.values(), bar)
    return {
        "rows": rows,
        "notes": notes,
        "totals": rollup(rows),
        "programmes": programmes(rows),
        # spend with no model yet, by service (the page's chart draws it as given)
        "no_model": no_model(rows),
        "view": shown,
        "bar_x": bar,
        # the chosen inputs and baseline method the figures rest on, for the rail's chosen inputs
        "choices": data.get("choices"),
        "description": describe.describe(scenario, page=describe.IMPLEMENTATION),
    }


def footnote(rows: list[dict], settings: dict, bar: float) -> list[dict]:
    """Mark each row's multiple with the notes that apply to a delivered opportunity, numbered once under the table
    (``footnotes.Book``, the vocabulary Market size, the Workspace, a group and the country page use), and link its
    country to the country page under the same chosen inputs and baseline method (``country_path``). Rows are copies'
    fields set in place: ``iso3``, ``country_path`` and ``notes`` (the markers). Returns the numbered notes.

    What applies to a delivery: below the bar (at the page's bar), a model input of its country that rests on a
    fallback (``register.fallbacks``), published estimates of its country's input that differ by more than 2x, and
    the chosen inputs its programme runs under. What does not: the counts' notes (sized at country level, regional
    low-birthweight rate, births far from the UN's, partial counts), since a delivery's people are counted, not
    estimated from a population; and KC's single risk figure, since a delivery's KC risk is always scaled to its
    place."""
    from django.urls import reverse

    from connect_labs.effectiveness import choices as choice_mod
    from connect_labs.effectiveness import footnotes, register, sizing_hooks, sources
    from connect_labs.effectiveness.footnotes import Book, Note
    from connect_labs.effectiveness.implementation.catalog import STATUS_MODELLED, iso3_for

    book = Book()
    link = choice_mod.to_params(settings)
    # the chosen inputs a programme runs under: KC's risk by place is always on here (``build._choices``)
    used = {m: choice_mod.phrases(settings, True, [m]) for m in ("chc", "mbw", "kc")}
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
                        footnotes.disagree_text(footnotes.programme_code(model), sizing_hooks.disagreement([], figs)),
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
            got.extend(footnotes.for_column(r["model"], used.get(r["model"]) or [], "the inputs set on this page"))
        r["notes"] = book.add(got)
    return book.entries()
