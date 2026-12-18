"""The country page: one country's input register under a scenario, or under each scenario of a group.

``countries/<ISO3>/`` takes the scenario as every scenario page does (``?scenario=<id>`` or a link's keys), or
``?group=<id>`` for each of a group's scenarios in turn. ``?format=json`` is the same answer for an agent (the
``cea_country_inputs`` tool returns it too). Everything shown is ``register.country``'s; this only formats it.
"""

from __future__ import annotations

import json
import re

from django.http import Http404, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views import View

from connect_labs.effectiveness import explore, groups, place_set, register, saved, scenario_groups, valuation
from connect_labs.effectiveness.views import results
from connect_labs.effectiveness.views.scenario_page import ScenarioPageGate, scenario_or_default
from connect_labs.labs.chrome import NOT_USED, page_chrome

CONTEXT_NOT_USED = method_decorator(page_chrome(labs_context=NOT_USED), name="dispatch")
ISO3 = re.compile(r"^[A-Za-z]{3}$")


def fmt(value, format: str | None) -> str:
    """A model input as its spec formats it ("0.0%", "#,##0.0", "0.0000")."""
    if value is None:
        return "–"
    if not isinstance(value, (int, float)):
        return str(value)
    f = format or ""
    decimals = len(f.split(".")[1].rstrip("%")) if "." in f else 0
    if f.endswith("%"):
        return f"{value * 100:,.{decimals}f}%"
    if f:
        return f"{value:,.{decimals}f}"
    return f"{value:,.4g}"


def registers_for(request, iso3: str) -> list[dict]:
    """The register under the scenario the link names, or under each scenario of ``?group=``."""
    gid = request.GET.get("group")
    if gid:
        try:
            group = scenario_groups.get(request.user, int(gid))
        except (ValueError, saved.SavedError) as exc:
            raise Http404(getattr(exc, "message", "That group is not available to you.")) from None
        out = []
        for record in scenario_groups.members(request.user, group):
            try:
                member = saved.scenario_of(record)
                reg = register.country(member, iso3, label=record.name)
            except explore.ExploreError as exc:
                out.append({"iso3": iso3, "scenario": record.name, "error": exc.message})
                continue
            out.append(
                {
                    **reg,
                    "places": place_set.places_summary(member.narrowed_to(iso3)),
                    "scenario_id": record.pk,
                    "open_path": f"{reverse('cea:market')}?scenario={record.pk}",
                }
            )
        return out
    scenario, loaded, error = scenario_or_default(request)
    label = (loaded or {}).get("name")
    try:
        reg = register.country(scenario, iso3, label=label)
    except explore.ExploreError as exc:
        return [{"iso3": iso3, "scenario": label, "error": exc.message}]
    query = "&".join(f"{k}={v}" for k, v in scenario.to_params().items())
    return [
        {
            **reg,
            # the places this country's figures are for: the country whole, or the regions chosen in it
            "places": place_set.places_summary(scenario.narrowed_to(iso3)),
            "error": error,
            "open_path": f"{reverse('cea:market')}?{query}",
        }
    ]


def _shown(reg: dict) -> dict:
    """A register with every input's figures as text, the inputs in the order a reader wants them: the place's own,
    then the four groups that decide an answer, then the rest."""
    if reg.get("error") and not reg.get("programmes"):
        return reg
    for p in reg["programmes"]:
        for i in p["inputs"]:
            i["model_shown"] = fmt(i["model_value"], i["format"])
            i["ran_shown"] = (
                fmt(i["ran_at"], i["format"])
                if i["ran_at"] is not None
                else f"{fmt(i['ran_low'], i['format'])} to {fmt(i['ran_high'], i['format'])}"
            )
        place = [i for i in p["inputs"] if i["block"] == "location" or i["key"] == "post_ref"]
        rest = [i for i in p["inputs"] if i not in place]
        p["sections"] = [{"title": "This country's own figures", "inputs": place, "open": True}] if place else []
        for g in groups.KEY_GROUPS:
            got = [i for i in rest if i["group"] == g]
            if got:
                p["sections"].append({"title": groups.TITLES[g], "inputs": got, "open": True})
        other = [i for i in rest if i["group"] not in groups.KEY_GROUPS]
        if other:
            p["sections"].append({"title": groups.TITLES[groups.OTHER], "inputs": other, "open": False})
    return reg


@CONTEXT_NOT_USED
class CountryView(ScenarioPageGate, View):
    def get(self, request, iso3):
        if not ISO3.match(iso3 or ""):
            raise Http404("A country is its three-letter ISO code, such as PAK.")
        iso3 = iso3.upper()
        registers = registers_for(request, iso3)
        if request.GET.get("format") == "json":
            return JsonResponse({"iso3": iso3, "registers": registers})
        name = next((r.get("country") for r in registers if r.get("country")), iso3)
        for r in registers:
            if r.get("places"):
                r["places_json"] = json.dumps(r["places"])
        # each programme's published result here on every data source, beside the scenario's own
        spread = {}
        for r in registers:
            for p in r.get("programmes") or []:
                if p.get("model") not in spread:
                    spread[p.get("model")] = results.every_source(p["model"]).get(iso3) if p.get("model") else None
                p["sources"] = results.source_summary(spread[p.get("model")], valuation.bar())
        return render(
            request,
            "effectiveness/country.html",
            {
                "iso3": iso3,
                "country": name,
                "registers": [_shown(r) for r in registers],
                "group_id": request.GET.get("group"),
                "area_picker": {"countries": place_set.scope_countries()},
            },
        )
