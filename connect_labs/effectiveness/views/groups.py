"""Scenario groups over HTTP: a page that sets a group's scenarios side by side, and the JSON behind it.

``GET groups/`` lists the groups, ``GET groups/<id>/`` is the comparison page (``?format=json`` is the same answer
for an agent, ``?ref=<scenario id>`` changes what the others are compared against), and a group is made, edited and
deleted with ``POST`` / ``PATCH`` / ``DELETE`` (a re-baseline is a ``POST`` to ``groups/<id>/baseline/``). All the
rules are
``effectiveness.scenario_groups``; this only carries them and lays the numbers out.
"""

from __future__ import annotations

import json

from django.http import JsonResponse
from django.shortcuts import render
from django.utils.dateparse import parse_datetime
from django.utils.decorators import method_decorator
from django.views import View

from connect_labs.effectiveness import compare, describe, groups, saved, scenario_groups
from connect_labs.effectiveness.views import scenario_page
from connect_labs.effectiveness.views.scenario_page import ScenarioPageGate
from connect_labs.labs.chrome import NOT_USED, page_chrome

CONTEXT_NOT_USED = method_decorator(page_chrome(labs_context=NOT_USED), name="dispatch")


def _fail(exc: saved.SavedError) -> JsonResponse:
    return JsonResponse({"error": exc.message, **exc.extra}, status=exc.status)


def _body(request) -> dict:
    try:
        got = json.loads(request.body or b"{}")
    except ValueError:
        raise saved.SavedError("That request was not JSON.") from None
    if not isinstance(got, dict):
        raise saved.SavedError("That request was not a JSON object.")
    return got


# ------------------------------------------------------------------------------------------------- laying it out


def when(iso: str | None):
    """A stored ISO time as a datetime for the template's ``date`` filter (None stays None)."""
    return parse_datetime(iso) if iso else None


#: What a card says in place of a comparison when its programme is not the reference's.
NOT_COMPARED = "Different programme from the reference, so not compared"


def show(unit: str, v) -> str:
    """A result as a person reads it."""
    if v is None:
        return "–"
    if unit == "usd":
        return f"${v / 1e6:,.1f}M" if abs(v) >= 1e6 else f"${v:,.0f}"
    if unit == "multiple":
        return f"{v:.1f}x"
    if unit == "share":
        return f"{v * 100:.0f}%"
    return f"{v / 1e6:,.2f}M" if abs(v) >= 1e6 else f"{v:,.0f}"


def table(data: dict) -> dict:
    """The comparison as rows of cells: what each scenario sets, then what it gave, the reference first."""
    scenarios = data["scenarios"]
    setting_keys = list(dict.fromkeys(k for s in scenarios for k in s["settings"]))
    setting_rows = []
    for k in setting_keys:
        values = [s["settings"].get(k, "–") for s in scenarios]
        setting_rows.append({"label": k, "cells": [{"text": v} for v in values], "varies": len(set(values)) > 1})
    result_rows = []
    for r in data["attributes"]:
        cells = []
        for s in scenarios:
            v = (s.get("headline") or {}).get(r["key"])
            d = s["delta"].get(r["key"]) if s.get("comparable", True) else None
            drift = (s.get("drift") or {}).get(r["key"])
            cells.append(
                {
                    "text": show(r["unit"], v),
                    "best": r["key"] in s["best"],
                    "delta": None if d is None else f"{d:+.1f}%",
                    "was": show(r["unit"], drift[0]) if drift else None,
                }
            )
        if any(c["text"] != "–" for c in cells):
            result_rows.append({**r, "label": r["label"], "cells": cells})
    return {"settings": setting_rows, "results": result_rows}


def first_sentence(text: str, limit: int = 160) -> str:
    """The first sentence of a note, for a card: the rest is one click away."""
    text = " ".join((text or "").split())
    cut = text.find(". ")
    head = text if cut < 0 else text[: cut + 1]
    return head if len(head) <= limit else head[: limit - 1].rsplit(" ", 1)[0] + "…"


def sections(summary: str) -> list[dict]:
    """A group's summary as sections a person can open one at a time: ``## Heading`` starts one, ``- `` lines are a
    list,
    ``1. `` lines a numbered one, anything else a paragraph. A summary with no headings is one section."""
    out: list[dict] = []
    for raw in (summary or "").splitlines():
        line = raw.rstrip()
        if line.startswith("## "):
            out.append({"title": line[3:].strip(), "blocks": []})
            continue
        if not line.strip():
            continue
        if not out:
            out.append({"title": "", "blocks": []})  # the card is headed "Notes" already
        blocks = out[-1]["blocks"]
        stripped = line.strip()
        kind = (
            "ul"
            if stripped.startswith("- ")
            else "ol" if stripped[:2].rstrip(".").isdigit() and ". " in stripped[:4] else "p"
        )
        text = stripped[2:].strip() if kind == "ul" else stripped.split(". ", 1)[1] if kind == "ol" else stripped
        if kind != "p" and blocks and blocks[-1]["kind"] == kind:
            blocks[-1]["items"].append(text)
        else:
            blocks.append({"kind": kind, "items": [text]})
    return out


#: How much of a bar's track the longest bar (or range) fills; the rest holds its value label.
BAR_SPACE = 0.78

#: The comparison's charts: one result each, which way is better, and whether it has a range to draw.
CHARTS = (
    (
        "deaths",
        "Deaths averted a year",
        "More is better. The line is the 90% range as mortality varies within its published intervals.",
        True,
    ),
    ("cost_per_death", "Cost per death averted", "Less is better.", False),
    ("multiple", "Multiple of GiveWell's benchmark", "More is better; the bar is 6x.", False),
)


def charts(data: dict) -> list[dict]:
    """The scenarios as horizontal bars on one scale per result, best marked, with the range where there is one."""
    by_key = {r["key"]: r for r in data["attributes"]}
    short = compare.shortened([s["name"] for s in data["scenarios"]], [s["id"] for s in data["scenarios"]])
    out = []
    for key, title, hint, ranged in CHARTS:
        unit = by_key[key]["unit"]
        vals = [(s, (s.get("headline") or {}).get(key)) for s in data["scenarios"]]
        shown = [v for _, v in vals if v is not None]
        if not shown:
            continue
        top = (
            max([*shown, *[(s["headline"].get("deaths_p95") or 0) for s, _ in vals if ranged and s.get("headline")]])
            or 1
        ) / BAR_SPACE  # the longest bar stops short of the edge, leaving room for its value
        rows = []
        for s, v in vals:
            h = s.get("headline") or {}
            lo, hi = (h.get("deaths_p05"), h.get("deaths_p95")) if ranged else (None, None)
            rows.append(
                {
                    "id": s["id"],
                    "name": s["name"],
                    "short": short[s["id"]],
                    "programmes": s.get("programmes"),
                    "text": show(unit, v),
                    "width": 0 if v is None else v / top * 100,
                    "lo": None if lo is None else lo / top * 100,
                    "hi": None if hi is None else hi / top * 100,
                    "span": None if lo is None or hi is None else (hi - lo) / top * 100,
                    "range": None if lo is None or hi is None else f"{show(unit, lo)} to {show(unit, hi)}",
                    "label_at": max(0 if v is None else v, hi or 0) / top * 100 + 1.5,
                    "best": key in s["best"],
                    "reference": s["id"] == data["reference"],
                }
            )
        out.append({"key": key, "title": title, "hint": hint, "rows": rows})
    return out


def badge_text(desc: dict | None) -> str:
    """What a scenario is and what it changes, in one line, by CEA area: "Mother Baby Wellness · 12 countries · whole
    countries · changes: Baseline, Effectiveness ×3" (``describe``)."""
    if not desc:
        return ""
    badges = desc["summary"]["badges"]
    changed = ", ".join(b["title"] + (f" ×{b['count']}" if b["count"] > 1 else "") for b in badges)
    return desc["summary"]["text"] + " · " + (f"changes: {changed}" if changed else "the models as published")


def landing(group: dict) -> dict:
    """A group as its landing card: what it is, who made it and when, the programmes in it, and each scenario with
    what it gave (from what is stored)."""
    rows = []
    for s in group["scenarios"]:
        h = s.get("headline") or {}
        rows.append(
            {
                "id": s["id"],
                "number": len(rows) + 1,
                "name": s["name"],
                "why": first_sentence(s["note"]),
                "open_path": s["open_path"],
                "deaths": show("count", h.get("deaths")) if h else None,
                "multiple": show("multiple", h.get("multiple")) if h else None,
                "programmes": " + ".join(compare.programme(m) for m in s.get("models") or []),
                "what": badge_text(s.get("description")),
            }
        )
    best = max((s["headline"]["deaths"] for s in group["scenarios"] if s.get("headline")), default=None)
    worst = min((s["headline"]["deaths"] for s in group["scenarios"] if s.get("headline")), default=None)
    return {
        **group,
        "created": when(group.get("created_at")),
        "updated": when(group.get("updated_at")),
        "rows": rows,
        "span": None if best is None else f"{show('count', worst)} to {show('count', best)} deaths averted a year",
    }


#: What a row says in place of a change when its programme is not the reference's.
OTHER_PROGRAMME = "other programme"

#: The group table's columns a person can show or hide: (key, heading, shown by default). The tick, the reference and
#: the scenario's name are always shown. ``?cols=`` (and the browser's memory, ``group.js``) says which are shown.
COLUMNS: tuple[tuple[str, str, bool], ...] = (
    ("changes", "Changes from the model", True),
    ("multiple", "Multiple", True),
    ("deaths", "Deaths averted a year", True),
    ("per_death", "Cost per death", True),
    ("vs", "Change vs the reference", True),
    ("cost", "Cost a year", False),
    ("people", "People reached", False),
    ("places", "Places", False),
    ("a_baseline", "Area: Baseline", False),
    ("a_counterfactual", "Area: Counterfactual", False),
    ("a_effectiveness", "Area: Effectiveness", False),
    ("a_cost", "Area: Cost", False),
    ("made", "Made by / when", False),
    ("figures", "Figures from", False),
)
COLUMN_KEYS = tuple(k for k, _, _ in COLUMNS)
DEFAULT_COLUMNS = tuple(k for k, _, on in COLUMNS if on)


def columns(raw: str | None) -> list[dict]:
    """The table's columns with whether each is shown: those named in ``?cols=`` (in any order; unknown keys are
    ignored), else the defaults. ``cols=`` naming nothing known is the defaults too."""
    asked = [w for w in (raw or "").split(",") if w in COLUMN_KEYS]
    shown = set(asked) if asked else set(DEFAULT_COLUMNS)
    return [{"key": k, "label": label, "default": on, "shown": k in shown} for k, label, on in COLUMNS]


def _first_few(names: list[str], n: int = 4) -> str:
    """A few country names and how many more, for a cell (every name is on hover)."""
    return ", ".join(names[:n]) + (f" and {len(names) - n} more" if len(names) > n else "")


def _area_cells(desc: dict | None) -> dict[str, dict]:
    """Each CEA area's values for a row: its headline and what this scenario changes there."""
    if not desc:
        return {}
    return {a["key"]: {"reads": a["reads"]} for a in desc["areas"]}


def _change_vs_reference(s: dict, reference: int | None) -> dict:
    """A row's change from the reference: its deaths and its cost per death, as a % change. Only between scenarios
    of the same programme(s); the reference itself says so."""
    if s["id"] == reference:
        return {"kind": "reference", "text": "Reference"}
    if not s.get("comparable", True):
        return {"kind": "other", "text": OTHER_PROGRAMME}
    d = s.get("delta") or {}
    parts = []
    if d.get("deaths") is not None:
        parts.append(f"{d['deaths']:+.1f}% deaths")
    if d.get("cost_per_death") is not None:
        parts.append(f"{d['cost_per_death']:+.1f}% cost per death")
    return {"kind": "delta", "text": parts[0] if parts else "–", "more": parts[1:]}


def rows(data: dict) -> list[dict]:
    """One row a scenario for the page's table of all of them (``data["everyone"]``, every scenario measured from
    the reference): what it is (programmes, places), what it changes from the models as published (``describe``, by
    CEA area), its headline with its range, its change from the reference (same programme only), who made it and where
    its figures come from. ``selected`` marks the ones ticked for comparison."""
    picked = set(data.get("selected") or [])
    everyone = data.get("everyone", data["scenarios"])
    out = []
    for n, s in enumerate(everyone):
        h = s.get("headline") or {}
        desc = s.get("description")
        pl = (desc or {}).get("places") or {}
        countries = h.get("countries") or pl.get("count")
        territories = h.get("places") if s.get("grain") == "territory" else None
        where = (
            (f"{countries} countr{'y' if countries == 1 else 'ies'}" if countries else "countries not yet known")
            + " · "
            + (f"{territories} territories" if territories else pl.get("grain_text") or "whole countries")
        )
        created, updated, baselined = when(s.get("created_at")), when(s.get("updated_at")), when(s.get("baselined_at"))
        out.append(
            {
                "id": s["id"],
                "name": s["name"],
                "first": n == 0,
                "last": n == len(everyone) - 1,
                "open_path": s["open_path"],
                "programmes": s.get("programmes") or "Programme unknown",
                "where": where,
                "country_names": ", ".join(pl.get("countries") or []) or "Every country with data",
                "country_short": _first_few(pl.get("countries") or []),
                "how": pl.get("how") or "",
                "badges": (desc or {}).get("summary", {}).get("badges", []),
                "change_items": [
                    {**i, "area_title": groups.TITLES.get(i["area"], "Plan")}
                    for i in (describe.changes(desc) if desc else [])
                ],
                "areas": _area_cells(desc),
                "reference": s["id"] == data["reference"],
                "selected": s["id"] in picked,
                "deaths": show("count", h.get("deaths")),
                "range": (
                    None
                    if h.get("deaths_p05") is None
                    else f"{show('count', h['deaths_p05'])} to {show('count', h['deaths_p95'])}"
                ),
                "multiple": show("multiple", h.get("multiple")),
                "cost": show("usd", h.get("cost")),
                "people": show("people", h.get("people")),
                "per_death": show("usd", h.get("cost_per_death")),
                "change": _change_vs_reference(s, data["reference"]),
                "owner": s.get("owner"),
                "created": created,
                "updated": updated,
                "source": s.get("source"),
                "baselined": baselined,
                "moved": bool(s.get("drift")),
                "error": s.get("error"),
                "models_changed": s.get("models_changed"),
                "why": first_sentence(s.get("note")),
            }
        )
    return out


def address(request, **changes) -> str:
    """The page's query string with ``changes`` made (a value of None drops the key), keeping the rest (``live``, the
    by-country ``bc``): how the page's own links keep what is compared, its reference and its figures together."""
    q = request.GET.copy()
    q.pop("format", None)
    for k, v in changes.items():
        if v is None or v == "" or v == []:
            q.pop(k, None)
        else:
            q[k] = ",".join(map(str, v)) if isinstance(v, (list, tuple)) else str(v)
    return q.urlencode(safe=",")


@CONTEXT_NOT_USED
class GroupView(ScenarioPageGate, View):
    def get(self, request, pk):
        try:
            group = scenario_groups.get(request.user, pk)
            ref = request.GET.get("ref")
            sel = ",".join(request.GET.getlist("sel"))  # ?sel=22,23 or ?sel=22&sel=23 (the form without script)
            as_json = request.GET.get("format") == "json"
            live = request.GET.get("live") == "1" or as_json
            data = scenario_groups.compare_group(
                request.user,
                group,
                reference=int(ref) if ref else None,
                live=live,
                selected=sel,
                everyone=not as_json,
            )
        except (saved.SavedError, ValueError) as exc:
            if request.GET.get("format") == "json":
                return (
                    _fail(exc) if isinstance(exc, saved.SavedError) else JsonResponse({"error": str(exc)}, status=400)
                )
            return render(
                request, "effectiveness/group.html", {"error": getattr(exc, "message", str(exc))}, status=404
            )
        if as_json:
            return JsonResponse(_jsonable(data))
        data["order"] = [s["id"] for s in data["everyone"]]
        sources = {s.get("source") for s in data["everyone"]}
        selected = data["selected"]
        table_rows = rows(data)
        cols = columns(request.GET.get("cols"))
        shown = {c["key"]: c["shown"] for c in cols}
        area_heads = [
            {"key": k, "title": groups.TITLES[k], "hint": groups.HINTS[k], "shown": shown[f"a_{k}"]}
            for k in groups.KEY_GROUPS
        ]
        for r in table_rows:
            r["area_list"] = [{**h, **r["areas"].get(h["key"], {"reads": []})} for h in area_heads]
        for r in table_rows:
            # "Make reference" keeps what is ticked, adding this one to it when something is ticked
            sel = selected and [i for i in data["order"] if i in selected or i == r["id"]]
            r["ref_query"] = address(request, sel=sel or None, ref=r["id"])
        return render(
            request,
            "effectiveness/group.html",
            {
                "group": data["group"],
                "data": data,
                "table": table(data),
                "scenarios": data["scenarios"],
                "rows": table_rows,
                "columns": cols,
                "shown": shown,
                "area_heads": area_heads,
                "selected": selected,
                "compared": len(selected) if selected else len(data["everyone"]),
                "live_query": address(request, sel=selected, ref=data["reference"], live=1),
                "all_query": address(request, sel=None, ref=data["reference"]),
                "by_country_query": "sel=" + ",".join(map(str, selected)) if selected else "",
                "charts": charts(data),
                "sections": sections(data["group"]["summary"]),
                "group_dates": {
                    "created": when(data["group"].get("created_at")),
                    "updated": when(data["group"].get("updated_at")),
                    "baselined": when(data["group"].get("last_baselined")),
                },
                "model_version": data["model_version"],
                "live": live,
                "page_facts": {
                    **scenario_page.api_data(request),
                    "group_id": pk,
                    "group_name": data["group"]["name"],
                    "order": data["order"],
                    "selected": selected,
                    "reference": data["reference"],
                    "columns": {"defaults": list(DEFAULT_COLUMNS), "all": list(COLUMN_KEYS)},
                },
                "baselined": "baseline" in sources or None in sources,
                "canopy_panel": scenario_page.agent_panel(
                    request,
                    f"labs-cea://group/{pk}",
                    "cea_scenario_groups",
                    {
                        "id": str(pk),
                        **({"ref": ref} if ref else {}),
                        **({"scenario_ids": ",".join(map(str, selected))} if selected else {}),
                    },
                ),
            },
        )

    def patch(self, request, pk):
        try:
            body = _body(request)
            group = scenario_groups.update(
                request.user,
                pk,
                name=body.get("name"),
                question=body.get("question"),
                summary=body.get("summary"),
                shared=body.get("shared"),
                scenario_ids=body.get("scenario_ids"),
            )
        except saved.SavedError as exc:
            return _fail(exc)
        return JsonResponse(scenario_groups.as_dict(group, request.user))

    def delete(self, request, pk):
        try:
            scenario_groups.delete(request.user, pk)
        except saved.SavedError as exc:
            return _fail(exc)
        return JsonResponse({"deleted": pk})


def with_paths(table: dict, query: str) -> dict:
    """Each row with the path of its country page (``query`` says which scenario or group it opens under)."""
    from django.urls import reverse

    for r in table["rows"]:
        r["path"] = f"{reverse('cea:country', args=[r['iso3']])}?{query}"
    return table


class GroupByCountryView(ScenarioPageGate, View):
    """The group's scenarios one row per country, a column group per scenario and programme, with every footnote
    (``scenario_groups.by_country``): what the group page's "By country across these scenarios" draws."""

    def get(self, request, pk):
        try:
            group = scenario_groups.get(request.user, pk)
            table = scenario_groups.by_country(request.user, group, ",".join(request.GET.getlist("sel")))
            return JsonResponse(with_paths(table, f"group={pk}"))
        except saved.SavedError as exc:
            return _fail(exc)


class GroupByCountryCsvView(ScenarioPageGate, View):
    """The same table as a spreadsheet, the footnotes at the end."""

    def get(self, request, pk):
        from connect_labs.effectiveness import bycountry
        from connect_labs.effectiveness.views.market import write_csv

        try:
            group = scenario_groups.get(request.user, pk)
            table = scenario_groups.by_country(request.user, group, ",".join(request.GET.getlist("sel")))
        except saved.SavedError as exc:
            return _fail(exc)
        title = f"{group.name}: by country across these scenarios"
        from django.urls import reverse

        link = request.build_absolute_uri(reverse("cea:group", args=[pk]))
        return write_csv(bycountry.csv_rows(table, title, link), f"group-{pk}-by-country.csv")


class GroupBaselineView(ScenarioPageGate, View):
    """Make what each scenario gives now the number later runs are compared with (the group's owner)."""

    def post(self, request, pk):
        try:
            group = scenario_groups.get(request.user, pk)
            data = scenario_groups.compare_group(request.user, group, rebaseline=True)
        except saved.SavedError as exc:
            return _fail(exc)
        return JsonResponse({"baselined": [s["id"] for s in data["scenarios"] if s.get("headline")]})


@CONTEXT_NOT_USED
class GroupListView(ScenarioPageGate, View):
    def get(self, request):
        groups = scenario_groups.listing(request.user)
        if request.GET.get("format") == "json":
            return JsonResponse({"groups": groups})
        shown = scenario_groups.listing(request.user, headlines=True)
        return render(request, "effectiveness/groups.html", {"groups": [landing(g) for g in shown]})

    def post(self, request):
        try:
            body = _body(request)
            group, created = scenario_groups.save(
                request.user,
                body.get("name"),
                question=body.get("question"),
                summary=body.get("summary"),
                shared=body.get("shared"),
                overwrite=body.get("overwrite", False),
                scenario_ids=body.get("scenario_ids"),
            )
        except saved.SavedError as exc:
            return _fail(exc)
        return JsonResponse(
            {**scenario_groups.as_dict(group, request.user), "created": created}, status=201 if created else 200
        )


def _jsonable(data: dict) -> dict:
    """The comparison without the live ``Scenario`` objects (the table of settings stands for them)."""
    return {
        **{k: v for k, v in data.items() if k != "everyone"},
        "scenarios": [{k: v for k, v in s.items() if k != "scenario"} for s in data["scenarios"]],
    }
