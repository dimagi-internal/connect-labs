"""What every scenario page hands its script: the choices as a link wrote them, and what the controls offer.

Market size and the workspace are two layouts of one scenario, so they read the link and describe the controls
here, once.
"""

from __future__ import annotations

from django.middleware.csrf import get_token
from django.urls import reverse

from connect_labs.effectiveness import engine, explore, groups, market, people, saved, valuation
from connect_labs.effectiveness.scenario import DIALS, GRAINS, Scenario, caps_for_page, dial_defaults
from connect_labs.effectiveness.versions import ModelVersionMixin
from connect_labs.labs.indicators.access import OpenLocallyMixin


class ScenarioPageGate(OpenLocallyMixin, ModelVersionMixin):
    """Who may open a scenario page: the baseline's own gate (open on a laptop, signed in elsewhere), read in one
    place; then the model version the link names (``?model_version=``, blank for live; ``effectiveness.versions``)."""


def agent_panel(request, resource: str, backing_tool: str, filters: dict | None = None):
    """The canopy agent panel for a scenario page, or None (no panel) when nobody is signed in or no agent may be
    offered.

    What the page shows is open data and the signed-in person's own and shared scenarios, read by the agent as that
    person through ``scenarios:read`` and ``targeting:read``; the page state carries only which scenario or group is
    open. Signed-in visitors only: the panel mints a token about ``request.user``."""
    if not getattr(request.user, "is_authenticated", False):
        return None
    from connect_labs.labs import canopy_panel

    return canopy_panel.panel(
        request,
        reads=canopy_panel.NO_VISIT_DATA,
        resource=resource,
        backing_tool=backing_tool,
        filters={k: v for k, v in (filters or {}).items() if v},
        path=request.path,
    )


def scenario_or_default(request, default_grain: str | None = None) -> tuple[Scenario, dict | None, str | None]:
    """The scenario in the link, the saved scenario it opened (if any), and why it could not be run (if so).

    ``?scenario=<id>`` opens a saved scenario; any other key in the link changes it, so a saved scenario with one dial
    moved is a link. A link that cannot be run still opens the page, at the default, and says why. ``default_grain`` is
    a page's own starting grain, used only for a link that names neither a grain nor a saved scenario."""
    params = dict(request.GET.items())
    sid = params.pop("scenario", None)
    if default_grain and not sid and "grain" not in params:
        params["grain"] = default_grain
    record, error = None, None
    if sid:
        try:
            record = saved.get(request.user, int(sid))
            params = {**record.params, **params}
        except (ValueError, saved.SavedError):
            error = "That saved scenario is not available to you."
    try:
        scenario = Scenario.from_params(params)
        loaded = saved.as_dict(record, request.user) if record and not error else None
        if loaded and (loaded.get("frozen") or {}).get("models_moved"):
            from connect_labs.effectiveness import frozen

            # submitted to a funder and the models have moved since: today's numbers beside the ones submitted
            loaded["frozen"] = frozen.view(record, current=True)
        return scenario, loaded, error
    except explore.ExploreError as exc:
        return Scenario(), None, exc.message


def api_data(request) -> dict:
    """What ``EffApi`` (static/effectiveness/api.js) needs on every scenario page: where saved scenarios and groups
    live, and the token that lets the person's own tab change them."""
    return {
        "scenarios_url": reverse("cea:scenarios"),
        "groups_url": reverse("cea:groups"),
        "csrf": get_token(request),
    }


def counts_sources() -> dict:
    """Where the counts of people a scenario sizes come from, in words, for the "Where these numbers come from" panel.
    The years are the source modules' own, so the words follow a re-load."""
    from connect_labs.labs.indicators import measures
    from connect_labs.labs.indicators.sources import worldpop_agesex, worldpop_raster

    years = sorted({worldpop_raster.YEAR, worldpop_agesex.YEAR})
    span = f"{years[0]}–{str(years[-1])[2:]}" if len(years) > 1 else str(years[0])
    return {
        "short": f"WorldPop {span}",
        "people": (
            f"People: WorldPop's {worldpop_raster.YEAR} total population and its {worldpop_agesex.YEAR} age bands "
            "(1 km grids, adjusted to the UN's national totals), added up inside each place's boundaries."
        ),
        "births": (
            "Births: worked out from WorldPop's under-1 population and the infant mortality rate "
            "(births = under-1 ÷ (1 − IMR/1,000)), and checked against the UN World Population Prospects' births for "
            "the country."
        ),
        "lbw": (
            "Low-birthweight births: births × the country's UNICEF-WHO low-birthweight rate. Where a country "
            "publishes none, its UN subregion's rate stands in, and the place is marked as using a regional rate."
        ),
        "by_model": {
            k: {"measure": u.measure, "label": measures.get(u.measure).label, "noun": u.noun}
            for k, u in market.UNITS.items()
        },
    }


def page_data(request, scenario: Scenario, loaded: dict | None = None, error: str | None = None) -> dict:
    """The JSON a scenario page embeds: the starting state and everything its controls need to draw themselves."""
    meta = explore.models()
    bar = valuation.bar()
    return {
        "state": scenario.to_state(bar),
        "error": error,
        "models": {
            k: {
                **meta[k],
                "key": k,
                "noun": market.UNITS[k].noun,
                "inputs": market.key_inputs(k, explore.inputs(k)),
            }
            for k in engine.MODELS
        },
        "indicators": people.indicator_choices(),
        "blocks": [{"key": g, "title": groups.TITLES[g]} for g in groups.KEY_GROUPS],
        "dials": list(DIALS),
        "dial_defaults": dial_defaults(),
        "caps": caps_for_page(),
        "place_risk": {
            k: {
                "input": r.input,
                "measure": r.measure,
                "reference": r.reference,
                "label": r.label,
                "input_label": next((i["label"] for i in explore.inputs(k) if i["key"] == r.input), r.input),
            }
            for k, r in market.PLACE_RISK.items()
        },
        "grains": list(GRAINS),
        "bar": bar,
        "loaded": loaded,
        "signed_in": saved.signed_in(request.user),
        **api_data(request),
        "my_groups": saved.my_groups(request.user),
        "api_url": reverse("cea:market_data"),
        "plan_csv_url": reverse("cea:market_plan_csv"),
        "models_url": reverse("cea:models"),
        # Which model version the numbers are read at; scenario.js sends it with every call (blank: live).
        "model_version": engine.describe(),
        "model_versions": engine.versions(),
        "counts": counts_sources(),
    }
