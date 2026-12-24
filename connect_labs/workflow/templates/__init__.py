"""
Workflow Templates Registry.

This module automatically discovers and registers workflow templates from
individual template files in this directory.

Each template file should export a TEMPLATE dict with:
- key: Unique identifier
- name: Human-readable name
- description: Brief description
- icon: Font Awesome icon class
- color: Tailwind color name
- definition: Workflow definition dict
- render_code: JSX render code string
- pipeline_schema: Optional pipeline schema dict
- pipeline_schemas: Optional list of pipeline schema dicts (for multi-source templates)
- multi_opp: Optional bool (default False). When True, the template opts in to
  multi-opportunity support: the create flow shows an opp picker, the run page
  shows an opp editor, and pipeline rows/workers are tagged with opportunity_id.

Usage:
    from connect_labs.workflow.templates import (
        TEMPLATES,
        get_template,
        list_templates,
        create_workflow_from_template,
    )
"""

from __future__ import annotations

import copy
import importlib
import logging
import pkgutil
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from connect_labs.workflow.data_access import WorkflowDataAccess

logger = logging.getLogger(__name__)

# =============================================================================
# Template Registry
# =============================================================================

# Discovered templates will be stored here
TEMPLATES: dict[str, dict] = {}


#: Templates checked in the sandboxed frame (workflow/sandbox.py, "Phase 2" of
#: docs/superpowers/specs/2026-10-12-page-sandbox-design.md): each drawn sandboxed and
#: unsandboxed against the same data with the same text and no refused route. A checked
#: template is marked `TEMPLATE["sandboxed"]`, so a workflow that FOLLOWS it runs in the
#: frame, and its DEFINITION carries `config.sandbox: true`, so every NEW instance does
#: too, even once it stops following. A copy made before (its own render code) is not
#: vouched for by this list and stays out until it opts in or the rollout is `all`.
#: Add a template here only after checking it the same way (WORKFLOW_REFERENCE.md §17).
#:
#: `kmc_image_audit` joined once it audited only its own `opportunity_ids` (its
#: `config.opp_meta` describes them and cannot add one; the frame binds reads to the
#: former). Left out on purpose: `page_blank` and other pages are always sandboxed.
SANDBOX_CHECKED = frozenset(
    {
        "audit_par",
        "audit_with_ai_review",
        "bulk_image_audit",
        "chc_audit_history",
        "chc_nutrition_analysis",
        "flw_audit_trend_dashboard",
        # Reads only its props (pipelines, definition.config): no fetch, no actions, no links.
        "flw_nps_survey",
        "flw_daily_indicator_report",
        "flw_daily_indicator_table",
        "flw_daily_summary_report",
        "flw_daily_summary_report_rutf",
        "flw_weekly_audit_report",
        "indicator_opp_report",
        "indicator_programme_report",
        "indicator_worker_review",
        "interviews_reporting_v2",
        "iptsc_dashboard",
        "jakusko_chlorine_dispenser",
        "kmc_flw_flags",
        "kmc_flw_review",
        "kmc_image_audit",
        "kmc_longitudinal",
        "kmc_opp_report",
        "kmc_programme_metrics",
        "kmc_project_metrics",
        "llo_weekly_review",
        "mbw_auditing_v5",
        "mbw_auditing_v6",
        "mbw_visit_verification",
        "muac_picture_audit",
        "muac_plausibility",
        "ocs_outreach",
        "performance_review",
        "photo_audit_report",
        "program_admin_report",
        "program_audit_creator",
        "r2_revisit_analysis",
        "rutf_ciff_kpis",
        "followup_monitor",
        "sam_followup",
        "supply_stock_forecast",
        "supply_stock_review",
        "verified_monitoring",
        "weekly_dual_track_audit",
    }
)


def _mark_sandbox_checked(key: str, template: dict) -> None:
    if key not in SANDBOX_CHECKED:
        return
    template["sandboxed"] = True
    definition = template.get("definition")
    if isinstance(definition, dict):
        config = definition.setdefault("config", {})
        if isinstance(config, dict):
            config.setdefault("sandbox", True)


def _discover_templates() -> None:
    """
    Discover and register all templates from modules in this package.

    Each module should export a TEMPLATE dict. Modules starting with '_' or
    named 'base' are skipped.

    Saved-runs opt-in (see WORKFLOW_REFERENCE.md §"Saved-runs templates"):
    - `TEMPLATE["supports_saved_runs"] = True` enables the in_progress→completed
      lifecycle for this template's runs.
    - Optional `TEMPLATE["snapshot_inputs"]` declares what the framework's
      default hook should capture: `{"pipelines": [aliases], "workers": bool,
      "state_keys": [keys]}`. Anything not listed is not captured.
    - Optional `TEMPLATE["snapshot_schema"]` documents the shape render code
      can read from `instance.snapshot` (consumed by the FE `useRunView`
      helper and the completion confirmation copy).
    - Optional module-level `build_snapshot(*, pipelines, state, opportunity_id,
      **context) -> dict` overrides the default hook entirely — use when the
      snapshot shape differs from the inputs (computed summaries, KPIs, etc.).
    """
    import connect_labs.workflow.templates as templates_package

    for _, module_name, _ in pkgutil.iter_modules(templates_package.__path__):
        # Skip private modules and base
        if module_name.startswith("_") or module_name == "base":
            continue

        try:
            module = importlib.import_module(f".{module_name}", package=__name__)
            if hasattr(module, "TEMPLATE"):
                template = module.TEMPLATE
                key = template.get("key")
                if key:
                    if hasattr(module, "build_snapshot") and callable(module.build_snapshot):
                        template["build_snapshot"] = module.build_snapshot
                    if hasattr(module, "run_default") and callable(module.run_default):
                        template["run_default"] = module.run_default
                    _mark_sandbox_checked(key, template)
                    TEMPLATES[key] = template
                    logger.debug(f"Registered workflow template: {key}")
                else:
                    logger.warning(f"Template in {module_name} missing 'key' field")
        except Exception as e:
            logger.error(f"Failed to load template from {module_name}: {e}")


# Discover templates on module load
_discover_templates()


# =============================================================================
# Public API
# =============================================================================


def get_template(template_key: str) -> dict | None:
    """
    Get a workflow template by key.

    Args:
        template_key: Template identifier (e.g., 'performance_review')

    Returns:
        Template dict with 'name', 'description', 'definition', 'render_code'
        or None if not found
    """
    return TEMPLATES.get(template_key)


def _definition_template_key(definition) -> str | None:
    return getattr(definition, "template_type", None) or (
        (getattr(definition, "data", None) or {}).get("config") or {}
    ).get("templateType")


def run_default_for_definition(definition, *, access_token, request=None, **kwargs) -> dict:
    """Run a workflow with its default settings (no UI). Raises ValueError if the
    workflow has no default run.

    A template's own ``run_default`` wins. Otherwise a workflow whose snapshot contract
    is periodic gets the framework's: save the latest complete period(s), see
    ``history_rebuild.save_latest_period``. That second path is what makes a periodic
    report schedulable from its DATA -- no template code, so no deploy.
    """
    key = _definition_template_key(definition)
    template = TEMPLATES.get(key) if key else None
    if template and template.get("supports_default_run") and callable(template.get("run_default")):
        return template["run_default"](definition=definition, access_token=access_token, request=request, **kwargs)
    if definition_saves_periods(definition):
        from connect_labs.workflow.history_rebuild import save_latest_period

        return save_latest_period(
            definition,
            access_token=access_token,
            period=scheduled_period(definition),
            cadence=kwargs.get("cadence"),
            opportunity_id=kwargs.get("opportunity_id"),
            program_id=kwargs.get("program_id"),
            # A provider when the caller has one (a schedule): each HQ pipeline of the fill
            # then asks for a token current when it runs (visit_cache.current_cchq_token).
            cchq_access_token=kwargs.get("cchq_token_provider") or kwargs.get("cchq_access_token"),
        )
    raise ValueError(f"Workflow {getattr(definition, 'id', '?')} (template {key!r}) does not support default-run.")


def template_supports_default_run(template_key: str | None) -> bool:
    """True iff the named template supports headless default-run (schedulable)."""
    if not template_key:
        return False
    template = TEMPLATES.get(template_key)
    return bool(template and template.get("supports_default_run") and callable(template.get("run_default")))


def definition_supports_default_run(definition) -> bool:
    """True iff THIS workflow can actually be default-run, not merely its template.

    A generic template with many live instances can offer a default run that only
    some of them should get -- `performance_review`'s cache warm is the first.
    Such a template names a config key in ``default_run_config_gate``; a
    definition is schedulable only when its own config sets that key truthy.

    Without this, every instance of a gated template shows a Schedule button and
    an enabled schedule, then fails with ValueError the first time it fires --
    a broken schedule that looks healthy until its first run.
    """
    key = _definition_template_key(definition)
    if not template_supports_default_run(key):
        # No template hook: schedulable iff the framework can save its periods.
        return definition_saves_periods(definition)
    gate = (TEMPLATES.get(key) or {}).get("default_run_config_gate")
    if not gate:
        return True
    config = (getattr(definition, "data", None) or {}).get("config") or {}
    return bool(config.get(gate))


def definition_saves_periods(definition) -> bool:
    """True iff THIS workflow's default run is the framework's periodic save.

    That is: its template declares no ``run_default`` of its own, and its snapshot
    contract is periodic (``history_rebuild.eligibility``) -- the same test that decides
    whether its history can be rebuilt. One rule for both, read from the definition's
    data, so a report authored over MCP with a periodic ``snapshot_inputs`` gets a
    Schedule button without anyone writing template code.
    """
    if definition is None or template_supports_default_run(_definition_template_key(definition)):
        return False
    from connect_labs.workflow.history_rebuild import eligibility

    try:
        ok, _reason = eligibility(definition)
    except Exception:  # noqa: BLE001 -- runs while building the list page; never take it down
        logger.warning("could not resolve periodic eligibility for %s", getattr(definition, "id", "?"), exc_info=True)
        return False
    return ok


# The one schedule option the framework's periodic save offers: the grain of each saved
# point. A `choice` -- one value from a fixed list -- because the grain must be exactly one
# of the periods history_rebuild can build. How OFTEN the schedule fires is its cadence; a
# fire saves every complete period of this grain that the cadence could have skipped.
PERIOD_OPTION_KEY = "period"
PERIODIC_SAVE_OPTIONS = [
    {
        "key": PERIOD_OPTION_KEY,
        "type": "choice",
        "label": "Each saved point covers",
        "help": (
            "The trend gets one point per period. Each run saves every complete period "
            "since the previous run that is not saved yet, so no cadence leaves gaps. "
            "Changing this changes the grain of new points only; existing points stay."
        ),
        "choices": [{"value": "weekly", "label": "A week (Mon–Sun)"}, {"value": "daily", "label": "A day"}],
        "default": "weekly",
    }
]


def scheduled_period(definition) -> str:
    """The saved-period grain this workflow's schedule runs with (default weekly)."""
    config = ((getattr(definition, "data", None) or {}).get("config")) or {}
    config = config if isinstance(config, dict) else {}
    defaults = config.get(SCHEDULE_DEFAULTS_CONFIG_KEY)
    value = defaults.get(PERIOD_OPTION_KEY) if isinstance(defaults, dict) else None
    allowed = [c["value"] for c in PERIODIC_SAVE_OPTIONS[0]["choices"]]
    return value if value in allowed else PERIODIC_SAVE_OPTIONS[0]["default"]


# The multi-select option types, mapped to the coercion their stored values get. Both
# behave identically -- a set chosen from choices_from_config -- and differ ONLY in the
# type of the value, so every place that handles one handles the other through this map
# rather than through a second copy of the same branch that could drift from the first.
MULTI_OPTION_COERCERS = {"multi_int": int, "multi_str": str}

SCHEDULE_OPTION_TYPES = ("int", "bool", "choice", *MULTI_OPTION_COERCERS)

# The config key every schedulable template keeps its headless-run settings under. Named
# here rather than per template so the scheduling UI and the endpoint that saves it agree
# with run_default without importing the template module.
SCHEDULE_DEFAULTS_CONFIG_KEY = "schedule_defaults"


def template_schedule_options(template_key: str | None) -> list[dict]:
    """Settings a template lets the scheduling UI write to ``config.schedule_defaults``.

    A template's ``run_default`` reads its settings from ``config.schedule_defaults``,
    which had no editing surface at all: render code can only write RUN state, and no API
    endpoint updates a definition's config. So a cap typed into a dashboard applied to
    that one run while a schedule silently ran without it, and changing which
    opportunities a schedule covered meant an out-of-band API call. Declaring an option
    here is what puts it in the schedule dialog and makes it persist.

    Two deliberate types rather than a general config editor - that is what keeps every
    value cheap to validate and safe to merge:

    ``int``
        One bounded whole number: ``{key, label, help, min, max}``. Blank clears it.
    ``multi_int``
        A non-empty set of whole numbers chosen from a fixed list, e.g. which
        opportunities a schedule covers. ``choices_from_config`` names the config key
        holding ``{value: label}``, so the choices come from the workflow's OWN config
        and stay correct per definition instead of being frozen at import.
    ``bool``
        An on/off flag, e.g. a dry run that reports what it would do and creates
        nothing.
    ``choice``
        Exactly one value from a fixed ``choices`` list of ``{value, label}``, with a
        ``default`` -- e.g. the grain of a periodic save (``PERIODIC_SAVE_OPTIONS``).

    Returns [] for templates that declare none, which is every template but one.
    """
    if not template_supports_default_run(template_key):
        return []
    template = TEMPLATES.get(template_key) or {}
    return _resolve_options(template.get("schedule_options") or [], template_key)


def _resolve_options(declared: list, owner: str | None = None) -> list[dict]:
    """Normalise declared schedule options; a template's, or the framework's own."""
    options = []
    for opt in declared:
        key = (opt or {}).get("key")
        opt_type = (opt or {}).get("type") or "int"
        if not key or opt_type not in SCHEDULE_OPTION_TYPES:
            # Skip rather than raise: a malformed declaration must not take down the
            # whole workflow list page for every other template.
            logger.warning("Ignoring schedule option %r on template %r", opt, owner)
            continue
        resolved = {
            "key": key,
            "type": opt_type,
            "label": opt.get("label") or key,
            "help": opt.get("help") or "",
        }
        if opt_type == "int":
            resolved["min"] = int(opt.get("min", 1))
            resolved["max"] = int(opt.get("max", 1000000))
        elif opt_type == "choice":
            resolved["choices"] = [
                {"value": str(c["value"]), "label": str(c.get("label") or c["value"])}
                for c in opt.get("choices") or []
                if isinstance(c, dict) and c.get("value") is not None
            ]
            resolved["default"] = opt.get("default")
        elif opt_type in MULTI_OPTION_COERCERS:
            resolved["choices_from_config"] = opt.get("choices_from_config") or ""
            # What to tick when the config has no saved selection yet. The dialog posts
            # EVERY option it renders, so a multi-select with nothing ticked posts an
            # empty list, fails the "select at least one" rule, and blocks the whole
            # schedule from saving - on a setting the user never touched. A declared
            # default means adding a new required multi-select to a template cannot
            # break saving for schedules that predate it.
            default = opt.get("default")
            resolved["default"] = list(default) if isinstance(default, list) else []
        options.append(resolved)
    return options


def schedule_options_for_definition(definition) -> list[dict]:
    """``template_schedule_options`` with each option's choices and current value filled in.

    Both the schedule dialog and the endpoint that saves it read options through here, so
    what the UI offers and what the API accepts cannot drift apart - the endpoint
    validates against exactly the list the dialog was built from.
    """
    if definition is None:
        return []
    # Every read below treats config as UNTRUSTED. It is operator-editable JSON that this
    # template's own docs tell people to hand-patch, and this function runs while building
    # the workflow LIST page - so a scalar where a dict was expected would raise inside a
    # comprehension, get swallowed by the page's blanket handler, and render zero
    # workflows for everyone in the opportunity, including the page needed to fix it.
    data = getattr(definition, "data", None) or {}
    config = data.get("config")
    config = config if isinstance(config, dict) else {}
    defaults = config.get(SCHEDULE_DEFAULTS_CONFIG_KEY)
    defaults = defaults if isinstance(defaults, dict) else {}

    declared = template_schedule_options(getattr(definition, "template_type", None))
    if not declared and definition_saves_periods(definition):
        declared = _resolve_options(PERIODIC_SAVE_OPTIONS)
    options = []
    for opt in declared:
        filled = dict(opt)
        filled["value"] = defaults.get(opt["key"])
        if opt["type"] == "choice":
            offered = [c["value"] for c in opt["choices"]]
            if filled["value"] not in offered:
                filled["value"] = opt.get("default") if opt.get("default") in offered else (offered or [None])[0]
        coerce = MULTI_OPTION_COERCERS.get(opt["type"])
        if coerce is not None:
            raw = config.get(opt.get("choices_from_config") or "")
            raw = raw if isinstance(raw, dict) else {}
            choices = []
            for value, label in raw.items():
                try:
                    choices.append({"value": coerce(value), "label": str(label)})
                except (TypeError, ValueError):
                    continue
            filled["choices"] = sorted(choices, key=lambda c: c["value"])
            # Selected set, already coerced, so the template can test membership
            # directly. A non-list value (a bare int, a string) is treated as nothing
            # selected rather than iterated - iterating a string would silently select
            # its characters. Values that will not coerce are dropped; values that
            # coerce but are not among the choices are deliberately KEPT, so a saved id
            # whose choice has since disappeared shows up still ticked and is refused by
            # _clean_schedule_defaults with a message naming it. Dropping it here
            # instead would quietly narrow a live schedule on the next save, with
            # nothing on screen to say the coverage had changed.
            saved = filled["value"] if isinstance(filled["value"], list) else []
            if not saved:
                # Nothing chosen yet -- fall back to the declared default, narrowed to
                # choices this workflow actually offers.
                offered = {c["value"] for c in filled["choices"]}
                saved = [d for d in opt.get("default") or [] if d in offered]
            selected = []
            for v in saved:
                try:
                    coerced = coerce(v)
                except (TypeError, ValueError):
                    continue
                if coerced not in selected:
                    selected.append(coerced)
            filled["selected"] = selected
            # No choices means the config key this option reads is missing or unusable.
            # Left unflagged that renders a labelled control with nothing in it, which
            # posts an empty set, fails validation, and blocks the whole schedule from
            # being saved - a dead end with no explanation. Flagged, the dialog can say
            # why and omit the key so the REST of the schedule still saves.
            filled["unavailable"] = not filled["choices"]
        options.append(filled)
    return options


# =============================================================================
# Groups — how the template picker is organised
# =============================================================================
#
# The picker used to be one flat list in module-load order, three lines per
# card, 27 cards: a long scroll to find the thing you came for. Templates are
# grouped by what they PRODUCE — the question a person has when they open the
# picker — not by the programme they were written for; a programme's name is
# still in the description where it matters (176, 217), and the filter box finds
# it. Order is by how often each family is opened: reports first, demos last.
#
# One map, one file, so reorganising the picker is an edit here and nowhere
# else: the map's ORDER is the picker's order within each group. Every registered
# template must appear (enforced by test_template_groups.py), so a new template
# cannot silently fall into "other".
TEMPLATE_GROUPS: list[dict] = [
    {"key": "reports", "label": "Programme reports", "blurb": "cross-opportunity, drillable, read-only"},
    {"key": "automatic", "label": "Automatic reports", "blurb": "computed on a schedule, nothing to decide"},
    {
        "key": "reviews",
        "label": "Worker reviews",
        "blurb": "one worker at a time: their scorecard, and usually a decision",
    },
    {"key": "audits", "label": "Audits", "blurb": "decide on photos and records, or create the audits"},
    {"key": "tracking", "label": "Beneficiary tracking", "blurb": "one child across follow-up visits"},
    {"key": "other", "label": "Outreach & demos", "blurb": "talk to workers, or show the platform"},
    {
        "key": "pages",
        "label": "Pages",
        "blurb": "a screen of your own, with no runs: an organisation's or programme's home",
    },
]

TEMPLATE_GROUP_OF: dict[str, str] = {
    # Programme reports: read across opportunities and drill down.
    "kmc_programme_metrics": "reports",
    # The KMC cascade, generic: any programme's registry, no page code.
    "indicator_programme_report": "reports",
    "indicator_opp_report": "reports",
    "program_admin_report": "reports",
    "audit_par": "reports",
    "chc_audit_history": "reports",
    "flw_audit_trend_dashboard": "reports",
    "flw_daily_indicator_table": "reports",
    "kmc_project_metrics": "reports",
    "rutf_ciff_kpis": "reports",
    "iptsc_dashboard": "reports",
    # One opportunity's own report — its figures, its workers, its anonymous
    # peers. A report rather than a review: it is read by whoever runs the
    # opportunity, not by someone reviewing one worker.
    "kmc_opp_report": "reports",
    "verified_monitoring": "reports",
    # Photo audit success rate, per opportunity and pooled per programme,
    # scoped by the context picker and drillable to one opportunity.
    "photo_audit_report": "reports",
    # Stock in field workers' hands across opportunities (supply sources).
    "supply_stock_review": "reports",
    # Where that stock is heading: children in treatment and to come, against it.
    "supply_stock_forecast": "reports",
    # Which work areas a second revisit round should cover, per ward, with a map.
    "r2_revisit_analysis": "reports",
    # The FLW NPS & feedback survey bots' results, per program and round (OCS sessions).
    "flw_nps_survey": "reports",
    # Automatic reports: run themselves on a schedule, no statuses.
    "flw_weekly_audit_report": "automatic",
    "flw_daily_indicator_report": "automatic",
    "flw_daily_summary_report": "automatic",
    "flw_daily_summary_report_rutf": "automatic",
    "muac_plausibility": "automatic",
    # Worker reviews: one worker at a time.
    # The KMC review is the programme report's drill page — created WITH the
    # report as its companion, and creatable on its own (opened alone it reads
    # the newest saved report). It has no statuses; it is still a worker review.
    "kmc_flw_review": "reviews",
    "indicator_worker_review": "reviews",
    "performance_review": "reviews",
    "llo_weekly_review": "reviews",
    "chc_nutrition_analysis": "reviews",
    "mbw_auditing_v5": "reviews",
    "mbw_auditing_v6": "reviews",
    # Audits: a photo or record gets a verdict, plus the creators that spawn them.
    "bulk_image_audit": "audits",
    "muac_picture_audit": "audits",
    "kmc_image_audit": "audits",
    "weekly_dual_track_audit": "audits",
    "audit_with_ai_review": "audits",
    "program_audit_creator": "audits",
    "kmc_flw_flags": "audits",
    "mbw_visit_verification": "audits",
    # Beneficiary tracking: keyed on a child, not a worker.
    "kmc_longitudinal": "tracking",
    "sam_followup": "tracking",
    # A follow-up study's monitor; its saved runs keep the study as it stood.
    "followup_monitor": "tracking",
    # Outreach & demos.
    "ocs_outreach": "other",
    "interviews_reporting_v2": "other",
    "jakusko_chlorine_dispenser": "other",
    # Pages: workflows with no runs (workflow/page_mode.py).
    "page_blank": "pages",
    "outreach_day": "pages",
    # A program's supply home: its headline figures and the way into each Supply tab.
    "supply_program_home": "pages",
}


def template_groups() -> list[dict]:
    """The picker's groups, in display order — copies, so a caller cannot
    reorder the registry's constant by accident."""
    return [dict(g) for g in TEMPLATE_GROUPS]


def _companion_of(key: str) -> list[str]:
    """The templates that create ``key`` as a companion. Such a template keeps
    its own row in the picker — it is designed to work alone too — and the row
    says which template also creates it."""
    return [
        k
        for k, t in TEMPLATES.items()
        if not t.get("deprecated")
        and any(isinstance(c, dict) and c.get("template_key") == key for c in t.get("companions") or [])
    ]


def list_templates() -> list[dict]:
    """
    List available templates for creation/listing surfaces.

    Excludes templates flagged ``deprecated`` — those stay in the registry
    (so existing instances resolve via ``get_template``) but must not be
    presented as creatable starters or reference patterns.

    Returns:
        List of dicts with 'key', 'name', 'description', 'icon', 'color',
        'multi_opp', 'supports_saved_runs', 'companions' (template keys),
        'group' (a TEMPLATE_GROUPS key) and 'companion_of' (template keys).
    """
    # Picker order: the map's order, then anything unplaced (a test forbids it).
    position = {key: i for i, key in enumerate(TEMPLATE_GROUP_OF)}
    return [
        {
            "key": key,
            "name": t["name"],
            "description": t["description"],
            "icon": t.get("icon", "fa-cog"),
            "color": t.get("color", "gray"),
            "multi_opp": bool(t.get("multi_opp", False)),
            "supports_saved_runs": bool(t.get("supports_saved_runs", False)),
            # Templates created alongside this one (see "Companions" below), so a
            # creation surface can say "also creates X" instead of surprising you.
            "companions": [c["template_key"] for c in t.get("companions") or [] if isinstance(c, dict)],
            # The picker's section for this template (TEMPLATE_GROUP_OF), and
            # the templates that create it alongside themselves, if any.
            "group": TEMPLATE_GROUP_OF.get(key, "other"),
            "companion_of": _companion_of(key),
        }
        for key, t in sorted(TEMPLATES.items(), key=lambda kv: position.get(kv[0], len(position)))
        if not t.get("deprecated")
    ]


# Size guards on snapshot blobs, measured as the snapshot is STORED (JSON of
# its columnar encoding -- see workflow/run_codec.py). Warn at 1 MB; reject at 5 MB.
# The hard cap really rejects (SnapshotTooLargeError): a 112 MB snapshot
# built from a 102k-visit opp's verbatim pipeline capture OOM-killed a web
# worker before the log-only version of this guard could help anyone.
_SNAPSHOT_SIZE_WARN_BYTES = 1 * 1024 * 1024
_SNAPSHOT_SIZE_HARD_BYTES = 5 * 1024 * 1024


class SnapshotStateNotStagedError(Exception):
    """A declarative snapshot would capture NONE of the REQUIRED state its manifest names.

    Only raised for templates that set `snapshot_inputs.require_state_keys`.

    `snapshot_inputs.state_keys` is a promise that the run's state carries those
    keys by completion time. When a template computes them in its RENDER (the
    browser stages them via onUpdateState, then completes), an API/MCP caller that
    completes the run without ever opening the page satisfies every other part of
    the contract and captures `{}` — producing a completed run whose snapshot is
    empty, which cannot be re-opened and reads as a real published artifact.

    That is silent, permanent and exactly the shape a caller cannot debug: the
    call returns 200. So refuse instead, and name the fix in the message.
    """

    def __init__(self, template_key: str, missing: list[str]):
        self.template_key = template_key
        self.missing = list(missing)
        super().__init__(
            f"snapshot for {template_key!r} declares state_keys {self.missing} but the run's "
            "state carries none of them, so completing now would freeze an EMPTY snapshot "
            "onto a run that cannot be re-opened. This template computes its snapshot in the "
            "render: stage it first via POST /labs/workflow/api/run/<run_id>/state/ with those "
            "keys, or give the template a server-side `build_snapshot` hook so an API caller "
            "can complete a run without opening the page."
        )


class SnapshotTooLargeError(Exception):
    """The built snapshot exceeds the hard size cap and must not be persisted."""

    def __init__(self, template_key: str, size_bytes: int):
        self.template_key = template_key
        self.size_bytes = size_bytes
        super().__init__(
            f"Snapshot for {template_key!r} is {size_bytes / 1024 / 1024:.1f} MB as stored "
            f"(cap {_SNAPSHOT_SIZE_HARD_BYTES / 1024 / 1024:.0f} MB). Trim the workflow's "
            "snapshot_inputs manifest — capture derived aggregates in state keys instead "
            "of raw pipeline rows."
        )


def _default_snapshot_from_inputs(
    *,
    snapshot_inputs: dict,
    pipelines: dict,
    state: dict,
    context: dict,
    opportunity_id: int,
    template_key: str = "instance",
) -> dict:
    """Build the default snapshot honoring a template's declarative manifest.

    `snapshot_inputs` keys (all optional):
      - `builder`: name of a framework snapshot builder (see
        workflow/snapshot_builders.py). When set, that builder OWNS the payload and
        every key below is ignored — the manifest becomes the builder's spec. This
        is how a computed snapshot stays declarative instead of needing a hook.
      - `pipelines`: list of alias strings to capture verbatim. None/missing
        means "all"; an empty list means "none."
      - `workers`: bool (default True) — capture worker list if present.
      - `state_keys`: list of state keys to capture. None/missing means "all
        of state"; an empty list means "no state."
      - `require_state_keys`: bool (default False) — when True, completing with
        NONE of the declared `state_keys` populated raises
        `SnapshotStateNotStagedError` instead of freezing an empty snapshot.
        Opt in for templates whose snapshot is computed by their RENDER and
        staged into run state, where an empty capture is meaningless rather than
        merely early. Default False, so no existing template changes behaviour.
    Anything not listed is not captured.
    """
    # A DECLARED BUILDER, before anything is copied. Everything below this point can
    # only copy — pipeline rows, state keys, workers, verbatim — so a template whose
    # snapshot is a COMPUTATION had no declarative route and had to ship a Python
    # hook, which is a deploy for every change. `builder` names a framework builder
    # and the rest of this manifest is its spec, so the computation becomes editable
    # through `workflow_update_definition`. See workflow/snapshot_builders.py.
    builder_name = snapshot_inputs.get("builder")
    if builder_name:
        from connect_labs.workflow.snapshot_builders import BUILDERS, SnapshotBuilderError

        builder = BUILDERS.get(str(builder_name))
        if builder is None:
            raise SnapshotBuilderError(
                f"{template_key}: snapshot_inputs.builder is {builder_name!r}, which is not a "
                f"registered builder. Known: {sorted(BUILDERS)}"
            )
        return builder(
            spec=snapshot_inputs,
            pipelines=pipelines,
            opportunity_id=opportunity_id,
            context=context,
        )

    out: dict = {"schema_version": 1}

    pipelines_filter = snapshot_inputs.get("pipelines")
    if pipelines_filter is None:
        out["pipelines"] = pipelines
    else:
        # A declared alias missing from the live result is contract drift.
        missing = [alias for alias in pipelines_filter if alias not in pipelines]
        if missing:
            logger.warning("snapshot_inputs declared pipeline aliases not present at completion: %s", missing)
        out["pipelines"] = {alias: pipelines[alias] for alias in pipelines_filter if alias in pipelines}

    if snapshot_inputs.get("workers", True):
        out["workers"] = context.get("workers", [])

    # Supply sources (workflow/supply_sources.py) the manifest names, frozen as loaded.
    supply_aliases = snapshot_inputs.get("supply") or []
    if supply_aliases:
        supply = context.get("supply") or {}
        out["supply"] = {alias: supply[alias] for alias in supply_aliases if alias in supply}

    state_keys = snapshot_inputs.get("state_keys")
    if state_keys is None:
        out["state"] = state
    else:
        captured = {k: state.get(k) for k in state_keys if k in state}
        # Refuse ONLY when the template says these keys are load-bearing.
        #
        # An empty capture is legitimate for most templates and is covered by
        # tests that predate this guard: performance_review completes a run with
        # no decisions recorded yet ("A run with no decisions yet still produces
        # a valid snapshot"), and an instance manifest declaring `decisions`
        # completes at 200 with `state == {}`. Refusing those broke real,
        # intended behaviour.
        #
        # The distinction is per-template intent, not a property the framework
        # can infer: empty `worker_states` means "nobody decided anything yet",
        # while empty `frozen` means "this dashboard has no numbers in it". So
        # the template declares which it is, and the default preserves today's
        # behaviour exactly.
        if snapshot_inputs.get("require_state_keys") and state_keys and not any(captured.get(k) for k in state_keys):
            raise SnapshotStateNotStagedError(template_key, list(state_keys))
        out["state"] = captured

    out["opportunity_ids"] = context.get("opportunity_ids", [opportunity_id])
    return out


def _check_snapshot_size(template_key: str, snapshot: dict) -> None:
    """Warn above the soft cap; raise SnapshotTooLargeError at the hard cap.

    Measures the snapshot as it will be STORED -- columnar-encoded, see
    `workflow/run_codec.py` -- because storage and transfer are what the cap
    protects. A snapshot whose plain JSON is over the cap but whose stored form is
    not is exactly the case the encoding exists to let through.
    """
    import json as _json

    from connect_labs.workflow.run_codec import encode_snapshot

    try:
        size = len(_json.dumps(encode_snapshot(snapshot), default=str).encode("utf-8"))
    except Exception:
        logger.exception("Could not measure snapshot size for %s", template_key)
        return
    if size >= _SNAPSHOT_SIZE_HARD_BYTES:
        logger.error(
            "Snapshot for template %r is %.1f MB (>= %.0f MB hard cap) — rejecting.",
            template_key,
            size / 1024 / 1024,
            _SNAPSHOT_SIZE_HARD_BYTES / 1024 / 1024,
        )
        raise SnapshotTooLargeError(template_key, size)
    elif size >= _SNAPSHOT_SIZE_WARN_BYTES:
        logger.warning(
            "Snapshot for template %r is %.1f MB (>= %.0f MB soft cap).",
            template_key,
            size / 1024 / 1024,
            _SNAPSHOT_SIZE_WARN_BYTES / 1024 / 1024,
        )


def detect_template_key_from_name(definition_name: str) -> str | None:
    """Strict name→template-key match: key equals the snake_cased name, or the
    template's display name equals the definition name (case-insensitive).
    Workflows created outside the from-template flow (blank MCP create,
    wholesale definition overwrites) can lack config.templateType; this is the
    shared recovery used by template sync and run completion."""
    if not definition_name:
        return None
    name_lower = definition_name.lower().replace(" ", "_")
    for key, template in TEMPLATES.items():
        if key == name_lower or template.get("name", "").lower() == definition_name.lower():
            return key
    return None


def resolve_snapshot_opp_scope(run, definition, requested_opportunity_id=None):
    """Work out which opportunity a snapshot is being taken *for*, and over which.

    Returns ``(primary_opp_id, effective_opp_ids)``.

    Both callers used to resolve this as ``run.opportunity_id or
    definition.opportunity_id`` and give up if that was falsy. For a
    program-owned multi-opp definition both are null by design — the opps live
    in ``definition.opportunity_ids`` — so such a run could be created and never
    concluded, from the runner page or the MCP (#1182). The list is the fallback,
    and its first entry is the primary-opp convention the rest of the multi-opp
    contract already uses (WORKFLOW_REFERENCE §8).

    ``requested_opportunity_id`` wins when a caller names one explicitly, so an
    opp-scoped save is unaffected.
    """
    effective = [oid for oid in (getattr(definition, "opportunity_ids", None) or []) if oid]
    primary = (
        requested_opportunity_id
        or getattr(run, "opportunity_id", None)
        or getattr(definition, "opportunity_id", None)
        or (effective[0] if effective else None)
    )
    if not effective and primary:
        effective = [primary]
    return primary, effective


# Instance manifests are stamped at create-from-template time and never migrate, so
# a template that gains a field later cannot reach the workflows already created
# from it. That is correct for WHAT to capture — `state_keys`, `pipelines`,
# `workers` describe what this workflow is doing and the instance owns them.
#
# It is wrong for `require_state_keys`, which is not a choice about content: it
# records that the template computes its snapshot in the RENDER, so an unstaged
# completion is empty rather than early. That is a property of the template's
# code, and no instance record can make it untrue.
#
# Measured: shipping the flag on kmc_programme_metrics protected nothing, because
# live workflow 5456 resolves `source: "definition"` from a manifest stamped
# before the flag existed. The guard was deployed and inert on the one workflow it
# was written for.
_INHERITED_SAFETY_FLAGS = ("require_state_keys",)


def _with_inherited_safety_flags(instance_inputs: dict, template_key: str | None) -> dict:
    """Let an instance manifest own its content, but not drop a template safety flag."""
    template = TEMPLATES.get(template_key) if template_key else None
    template_inputs = (template or {}).get("snapshot_inputs") or {}
    missing = {
        flag: template_inputs[flag]
        for flag in _INHERITED_SAFETY_FLAGS
        if flag in template_inputs and flag not in instance_inputs
    }
    if not missing:
        return instance_inputs
    return {**instance_inputs, **missing}


# The same argument as _INHERITED_SAFETY_FLAGS, one level up, and generalised: a
# definition's `config` is stamped at create-from-template time and never
# migrates, so ANY config key a template gains later is inert on every workflow
# already created from it. The template owns its config; an instance owns only
# the keys it actually sets.
#
# `noPipelineStream` is the case that proved it. It is not a preference an
# instance holds -- it records that the template's RENDER fetches the few rows it
# needs itself (the `pipeline-rows` endpoint), so the framework must not also
# stream every pipeline for every opportunity the workflow spans. That is a
# property of the template's code, and no instance record can make it untrue.
#
# Measured on live workflow 19780 (JJ - KMC Worker Review, 12 opportunities):
# stamped before the flag, so it streamed all twelve serially on every load --
# minutes of recompute the page discards, and long enough to collide with the
# programme report it shares pipelines 19776/19777 with, aborting the stream on
# a ComputedEntityCache unique-constraint violation (opp 1487). The flag was
# deployed and inert on the one workflow it was written for.
#
# Widened from a named allow-list (`_INHERITED_CONFIG_FLAGS = ("noPipelineStream",)`)
# to every key, because the allow-list was a list of the flags someone had
# already been bitten by: `renderWhileLoading` shipped two days after
# `noPipelineStream`, to the same template, for the same reason, and was NOT on
# it. The twelve-instance fan-out (`benchmarks_create_opp_reports`) makes the
# same failure twelve times over, so the rule has to be the general one.
#
# What was checked before widening, since this now touches every template rather
# than one (relaxing a gate makes previously-impossible states reachable):
#
#   * The only caller is the runner page's `workflow_data["definition"]` payload
#     (workflow/views.py), so nothing SERVER-side changes shape -- this is what
#     the browser reads, and only that.
#   * Every config key declared by every registered template was compared
#     against the commit that created its template file: all but nine were
#     present from creation, so no instance can be missing them.
#   * Of those nine, the render reads six through a fallback equal to the
#     template's own value (`weight_image_path`, `weight_value_path`,
#     `audit_count_per_flw`) or through `!== false` semantics where absent and
#     `true` are the same thing (`showFilters`, `showSummaryCards`,
#     `audit_enabled`) -- inheriting them is inert.
#   * The remaining three are observable, and inheriting each restores the
#     contract the template's own render was written against:
#     `renderWhileLoading` / `noPipelineStream` (the flags this exists for),
#     `scale_agent_by_llo` + `scale_unverified_llos` (read as `|| {}` / `|| []`,
#     so a pre-2026-09-05 programme-report instance currently picks no audit
#     agent per LLO at all), `image_types` (a picker that currently falls back to
#     the weight photo alone), and `auth_requires` on mbw_auditing_v5 instances
#     created before 2026-04-29, which gain the CommCare HQ leg of the runner's
#     auth gate. That last one is the only NEW state a user can meet: it fails
#     closed, is one click to satisfy, and is exactly what the template declares
#     its render needs.
#
# `auth_requires` IS inherited. The denylist below does not name it -- nothing
# filters it out -- and that is deliberate, not an oversight. The observable effect is already live: `mbw_auditing_v5` instances
# created between 2026-02-24 and 2026-04-29 now show the CommCare HQ leg of the
# runner's auth gate, which costs one extra authorise click. It fails closed, and
# it is exactly what the template declares its render needs, so those instances
# were arguably missing an auth requirement rather than being burdened with a new
# one.
#
# If it ever turns out to be unwanted, the escape hatch is a DENYLIST of keys that
# are gates rather than render settings -- a `_NOT_INHERITED = ("auth_requires",)`
# filtered out of `missing` below -- not a return to the allow-list, which is what
# let two flags ship inert in one week. It now exists, holding one gate: `sandbox`
# (`_NOT_INHERITED`, below).


#: Config keys that are GATES, not render settings, and so are never inherited onto an
#: instance that lacks them: `sandbox` says a workflow's render was checked in the
#: sandboxed frame, which is true of a template's code and not of an older instance's
#: own copy. (Inheriting it into the payload would also write it back on the next
#: edit-mode save, silently opting a copy in.)
_NOT_INHERITED = ("sandbox",)


def with_inherited_config_flags(definition_data: dict, template_key: str | None) -> dict:
    """Definition data with every config key its template declares and it lacks.

    Read-time only: nothing is written back, so a stale instance is corrected on
    every load without a migration. An instance that sets a key explicitly --
    to any value, `False` and `None` included -- keeps its own, so a deliberate
    opt-out still works; presence is the test, never truthiness.

    Returns the SAME object when there is nothing to add, which is the normal
    case (an instance created from the current template already carries every
    key). This runs on every run-page load for every template, so the common
    path must not copy.
    """
    template = TEMPLATES.get(template_key) if template_key else None
    template_config = ((template or {}).get("definition") or {}).get("config") or {}
    if not template_config:
        return definition_data
    config = definition_data.get("config")
    config = config if isinstance(config, dict) else {}
    missing = {key: value for key, value in template_config.items() if key not in config and key not in _NOT_INHERITED}
    if not missing:
        return definition_data
    # Deep-copied: a template's DEFINITION is module state shared by every
    # instance and every request, and the inherited values are no longer only
    # scalars (`opp_meta`, `image_types`, `audit_batch` are nested structures).
    # Handing the live object to a payload the caller may edit would let one
    # page's edit reach every other workflow in the process.
    return {**definition_data, "config": {**config, **copy.deepcopy(missing)}}


def resolve_snapshot_contract(definition) -> dict:
    """Resolve which snapshot contract governs run completion for a workflow.

    The workflow definition is the source of truth: an instance-owned
    `data["snapshot_inputs"]` manifest (stamped at create-from-template time,
    editable per-instance) wins over the template registry — the snapshot
    captures what the workflow *is doing*, not what its template originally
    declared. The registry is consulted only as a fallback for definitions
    that predate instance manifests, or for templates whose snapshot is
    computed by a Python `build_snapshot` hook (code can't live on the
    record, so hooks stay registry-resolved unless the instance overrides
    them with its own manifest).

    Returns a dict. On success:
        {"ok": True,
         "source": "definition" | "template_hook" | "template_inputs",
         "template_key": str | None,
         "snapshot_inputs": dict | None,        # None for template_hook
         "recovered_template_key": bool}        # key came from a name match
    On failure:
        {"ok": False,
         "error": "no_contract" | "unknown_template" | "template_not_saved_runs",
         "template_key": str | None}
    """
    data = definition.data or {}
    instance_inputs = data.get("snapshot_inputs")
    if isinstance(instance_inputs, dict):
        return {
            "ok": True,
            "source": "definition",
            "template_key": definition.template_type or None,
            "snapshot_inputs": _with_inherited_safety_flags(instance_inputs, definition.template_type),
            "recovered_template_key": False,
        }

    template_key = definition.template_type
    recovered = False
    if not template_key:
        template_key = detect_template_key_from_name(data.get("name", ""))
        recovered = template_key is not None
        if not template_key:
            return {"ok": False, "error": "no_contract", "template_key": None}

    template = TEMPLATES.get(template_key)
    if not template:
        return {"ok": False, "error": "unknown_template", "template_key": template_key}
    if not template.get("supports_saved_runs"):
        return {"ok": False, "error": "template_not_saved_runs", "template_key": template_key}

    if callable(template.get("build_snapshot")):
        return {
            "ok": True,
            "source": "template_hook",
            "template_key": template_key,
            "snapshot_inputs": None,
            "recovered_template_key": recovered,
        }

    snapshot_inputs = template.get("snapshot_inputs")
    return {
        "ok": True,
        "source": "template_inputs",
        "template_key": template_key,
        "snapshot_inputs": dict(snapshot_inputs) if isinstance(snapshot_inputs, dict) else {},
        "recovered_template_key": recovered,
    }


def build_snapshot_for_contract(
    contract: dict,
    *,
    pipelines: dict,
    state: dict,
    opportunity_id: int,
    **context,
) -> dict | None:
    """Build the completion snapshot for a resolved contract.

    `contract` is the success shape from `resolve_snapshot_contract`. The
    declarative sources ("definition", "template_inputs") run through the
    framework's default manifest builder; "template_hook" calls the
    template's Python hook with the same context contract as
    `build_snapshot_for_template`.
    """
    label = contract.get("template_key") or "instance"
    if contract["source"] == "template_hook":
        template = TEMPLATES.get(contract["template_key"]) if contract.get("template_key") else None
        builder = template.get("build_snapshot") if template else None
        if not callable(builder):
            return None
        snapshot = builder(pipelines=pipelines, state=state, opportunity_id=opportunity_id, **context)
    else:
        snapshot = _default_snapshot_from_inputs(
            snapshot_inputs=contract.get("snapshot_inputs") or {},
            pipelines=pipelines,
            state=state,
            context=context,
            opportunity_id=opportunity_id,
            template_key=label,
        )
    if isinstance(snapshot, dict):
        _check_snapshot_size(label, snapshot)
    return snapshot


def build_snapshot_for_template(
    template_key: str,
    *,
    pipelines: dict,
    state: dict,
    opportunity_id: int,
    **context,
) -> dict | None:
    """Build the snapshot for a saved-runs template.

    Resolution order:
      1. If the template isn't registered or doesn't declare
         `supports_saved_runs: True`, return `None`.
      2. If the template defines a module-level `build_snapshot` hook, call
         it. The hook owns the shape entirely; use this when the snapshot
         shape differs from the raw inputs (computed summaries, KPIs).
      3. Otherwise, use the framework's default hook, which respects the
         template's `snapshot_inputs` manifest. Templates that just need
         "capture these inputs verbatim" can opt in with one line plus the
         manifest and never write Python.

    Hook contract: `build_snapshot(*, pipelines, state, opportunity_id,
    **context) -> dict`. Context keys may grow over time (currently
    `workers`, `opportunity_ids`); hooks should accept `**context` to stay
    forward-compatible.

    Hooks run server-side at completion time, so they have full Python access.
    """
    template = TEMPLATES.get(template_key)
    if not template:
        return None
    if not template.get("supports_saved_runs"):
        return None

    builder = template.get("build_snapshot")
    if callable(builder):
        snapshot = builder(pipelines=pipelines, state=state, opportunity_id=opportunity_id, **context)
    else:
        snapshot_inputs = template.get("snapshot_inputs")
        if snapshot_inputs is None:
            # Permissive fallback: dump everything. Logged because templates
            # should declare what they capture for clarity and size discipline.
            logger.warning(
                "Template %r declares supports_saved_runs but no build_snapshot hook "
                "and no snapshot_inputs manifest — falling back to dump-everything. "
                "Add a `snapshot_inputs` block to the template to make the contract explicit.",
                template_key,
            )
            snapshot_inputs = {}
        snapshot = _default_snapshot_from_inputs(
            snapshot_inputs=snapshot_inputs,
            pipelines=pipelines,
            state=state,
            context=context,
            opportunity_id=opportunity_id,
            template_key=template_key,
        )

    if isinstance(snapshot, dict):
        _check_snapshot_size(template_key, snapshot)
    return snapshot


def create_workflow_from_template(
    data_access: WorkflowDataAccess,
    template_key: str,
    request=None,
    opportunity_ids: list[int] | None = None,
    program_id: int | None = None,
    registry_source: dict | None = None,
    pipeline_sources_override: list[dict] | None = None,
    render_source: dict | None = None,
    config_overrides: dict | None = None,
) -> tuple:
    """
    Create a workflow from a template using the data access layer.

    A template that computes semantic indicators (it declares ``semantic_registry``)
    always produces a workflow BOUND to a live registry record: the one named by
    ``registry_source``, or else a new record seeded from the template's on-disk
    registry in the workflow's own scope. See ``_bind_registry``.

    If the template includes a pipeline_schema, a pipeline will also be created
    and linked to the workflow.

    Record ownership is exactly one of opportunity or program:

    - **Opportunity-owned** (default): the passed ``data_access`` is opp-scoped
      and the created definition carries that opportunity's FK. This is the
      per-opp case and is unchanged.
    - **Program-owned** (``program_id`` given): the created definition carries
      the program FK and no owning opportunity — used for a program's Creator /
      Report workflows. If the passed ``data_access`` is not already scoped to
      that program, a program-scoped one is constructed (reusing its token) and
      used for the writes.

    ``opportunity_ids`` is orthogonal to ownership: it is the DATA field listing
    the opportunities the workflow spans (e.g. a program's member opps), stored
    on the definition regardless of who owns the record.

    Args:
        data_access: WorkflowDataAccess instance with valid OAuth
        template_key: Template key (e.g., 'performance_review')
        request: Optional HttpRequest for creating pipelines (needed for PipelineDataAccess)
        opportunity_ids: Optional list of opp IDs this workflow should pull data from
            (multi-opp templates only; ignored for single-opp templates).
        program_id: When given, the workflow is program-owned (no owning opp).
        pipeline_sources_override: Reference these pipeline records instead of
            creating the template's own. Each entry is a ``pipeline_sources``
            dict, normally carrying ``home_scope`` so the record is read where
            it lives. This is how a fan-out creates twelve instances over ONE
            pair of pipeline records rather than twelve copies that then drift.
        render_source: ``{"template": "<key>"}`` makes the new workflow FOLLOW
            the deployed template's render code rather than its own stored copy,
            so one deploy updates every instance. See workflow/render_source.py.
            A template declaring ``follow_template: True`` is followed by default.
        config_overrides: config keys stamped on the new definition at create
            time (e.g. an opportunity report's ``source_workflow_id``).

    Returns:
        Tuple of (definition_record, render_code_record, pipeline_record or None)

    Raises:
        ValueError: If template not found, or ownership scope is ambiguous
            (neither or both of opportunity / program).
    """
    template = get_template(template_key)
    if not template:
        raise ValueError(f"Unknown template: {template_key}")
    if template.get("deprecated"):
        raise ValueError(f"Template '{template_key}' is deprecated and can no longer be instantiated.")

    # Resolve record ownership scope: exactly one of opportunity / program.
    dao_opp_id = getattr(data_access, "opportunity_id", None)
    dao_program_id = getattr(data_access, "program_id", None)
    effective_program_id = program_id if program_id is not None else dao_program_id
    effective_opp_id = None if effective_program_id is not None else dao_opp_id
    if (
        effective_program_id is None
        and effective_opp_id is None
        and isinstance(getattr(data_access, "organization_id", None), int)
        and template.get("kind") == "page"
    ):
        # A page an organisation owns (workflow/page_mode.py): no programme or
        # opportunity, so no pipelines and no runs -- only the definition and render.
        return _create_workflow_from_template_scoped(
            data_access=data_access,
            template=template,
            template_key=template_key,
            request=request,
            opportunity_ids=opportunity_ids,
            config_overrides=config_overrides,
            render_source=render_source,
        )
    if (effective_program_id is None) == (effective_opp_id is None):
        raise ValueError(
            "create_workflow_from_template requires exactly one of opportunity_id / program_id ownership."
        )

    # If program ownership was requested but the DAO isn't already program-scoped,
    # re-scope so the created definition carries the program FK (no owning opp).
    owns_data_access = False
    if effective_program_id is not None and dao_program_id != effective_program_id:
        from connect_labs.workflow.data_access import WorkflowDataAccess as _WDA

        data_access = _WDA(
            access_token=getattr(data_access, "access_token", None),
            program_id=effective_program_id,
        )
        owns_data_access = True
    try:
        return _create_workflow_from_template_scoped(
            data_access=data_access,
            template=template,
            template_key=template_key,
            request=request,
            opportunity_ids=opportunity_ids,
            registry_source=registry_source,
            pipeline_sources_override=pipeline_sources_override,
            render_source=render_source,
            config_overrides=config_overrides,
        )
    finally:
        if owns_data_access:
            data_access.close()


def _bind_registry(data_access, registry_name: str, workflow_name: str, registry_source: dict | None) -> dict:
    """The registry binding a new semantic workflow is born with -- always a RECORD.

    An unbound workflow computes from the on-disk registry, whose definitions change
    only on a deploy; an edit to any registry record never reaches it. Every template
    creation used to produce exactly that, so a report created from the KMC template
    ignored every indicator change until someone found it and bound it by hand
    (connect-labs, 2026-09-11: the real and synthetic reports were both bound
    manually). So creation binds, one of two ways:

      * ``registry_source`` names a record (``{registry_id, <home scope>?}``) -- bind
        it. This is how several reports share one set of indicator definitions.
      * nothing named -- seed a NEW record from the template's on-disk registry, in
        the workflow's own scope, and bind that. Still live: edit it with
        ``semantic_registry_update``.

    A disk binding (``{}`` or ``{"name": ...}``) is refused here rather than
    persisted: it is precisely the static state this exists to prevent.
    """
    if registry_source:
        if registry_source.get("registry_id") is None:
            raise ValueError(
                "registry_source must name a registry record ({'registry_id': <int>}); a workflow "
                "created from a template computes from a live record, never the on-disk copy."
            )
        return dict(registry_source)

    from connect_labs.semantic.seed import registry_payload
    from connect_labs.workflow.data_access import SemanticRegistryDataAccess

    payload = registry_payload(registry_name)
    access = SemanticRegistryDataAccess(
        access_token=getattr(data_access, "access_token", None),
        opportunity_id=getattr(data_access, "opportunity_id", None),
        program_id=getattr(data_access, "program_id", None),
    )
    try:
        record = access.create_registry(
            name=f"{workflow_name} indicators",
            description=(
                f"Seeded from the on-disk '{registry_name}' registry when '{workflow_name}' was created "
                "from its template. The workflow computes from THIS record: edit it to change indicators "
                "without a deploy."
            ),
            properties=payload["properties"],
            indicators=payload["indicators"],
            deployment=payload["deployment"],
        )
    finally:
        if hasattr(access, "close"):
            access.close()
    # Created in the workflow's own scope, so the workflow's own read finds it: no
    # home-scope key is needed.
    return {"registry_id": int(record.id)}


def _create_workflow_from_template_scoped(
    data_access: WorkflowDataAccess,
    template: dict,
    template_key: str,
    request=None,
    opportunity_ids: list[int] | None = None,
    pipeline_sources_override: list[dict] | None = None,
    config_overrides: dict | None = None,
    registry_source: dict | None = None,
    render_source: dict | None = None,
    _ancestry: tuple[str, ...] = (),
) -> tuple:
    """Inner body of ``create_workflow_from_template`` — runs against an
    already-ownership-scoped ``data_access``. Kept separate so the public
    function can own/close a re-scoped DAO in a ``finally``.

    ``pipeline_sources_override`` and ``config_overrides`` exist for
    companions (see ``_create_companions``): a companion that shares its
    primary's pipelines is handed the primary's ``pipeline_sources`` verbatim
    and creates none of its own, and its config is stamped with the back
    reference to the primary at create time rather than by a second write.
    """

    _validate_companions(template, template_key, _ancestry)
    registry_name = template.get("semantic_registry")
    if registry_source and not registry_name:
        raise ValueError(
            f"Template '{template_key}' computes no semantic indicators, so registry_source does not apply."
        )

    template_def = template["definition"]
    pipeline_schema = template.get("pipeline_schema")
    pipeline_record = None
    pipeline_sources = []

    # PipelineDataAccess can be constructed from either an HttpRequest (web
    # view path) or a direct access_token (MCP/CLI path). We reuse whatever
    # token ``data_access`` already has so the MCP can create pipelines too.
    # We also forward the scope IDs so the new pipeline record is scoped to
    # the same opp/program/org as the workflow — otherwise the record is
    # created unscoped and subsequent scoped reads (`pipeline_get`, list views)
    # can't see it. The web path gets this for free via
    # ``request.labs_context``; the MCP path has to pass them explicitly.
    #
    # Pipelines are ALWAYS opportunity-owned in this codebase — every reader
    # (pipeline_get, pipeline_preview, and the runtime PipelineDataAccess
    # constructed by WorkflowDataAccess.get_pipeline_data) looks a pipeline up
    # by opportunity_id, never by program_id. A program-owned workflow's
    # ``data_access`` has no opportunity_id of its own (opportunity_id=None,
    # program_id=<X>) — copying that scope straight onto a newly-created
    # pipeline produces a program-scoped-only record that every one of those
    # readers then reports as "not found", including at real run time. Fall
    # back to the first spanned opportunity (the same anchor opportunity the
    # manual pipeline-bootstrap pattern elsewhere in this codebase already
    # uses for program-owned workflows) so the pipeline lands somewhere every
    # reader can actually find it.
    dao_opportunity_id = getattr(data_access, "opportunity_id", None)
    dao_program_id = getattr(data_access, "program_id", None)
    pipeline_opportunity_id = dao_opportunity_id or (opportunity_ids[0] if opportunity_ids else None)
    pipeline_access_token = getattr(data_access, "access_token", None)
    pipeline_scope_kwargs = {
        "opportunity_id": pipeline_opportunity_id,
        "program_id": None if pipeline_opportunity_id else dao_program_id,
        "organization_id": getattr(data_access, "organization_id", None),
    }
    # A PROGRAM-owned workflow's pipelines land on an anchor opportunity (above),
    # which is not the scope any reader of the workflow is in: the builder happens
    # to read through that same anchor, but a drill that asks for another
    # opportunity's rows (the worker review's `pipeline-rows`, scoped to the case's
    # opportunity) looked the record up THERE and got "pipeline not found". Saying
    # where the record lives (`home_scope`) makes every reader find it.
    anchor_home = (
        {"opportunity_id": pipeline_opportunity_id} if (not dao_opportunity_id and pipeline_opportunity_id) else None
    )
    can_create_pipelines = bool(request) or bool(pipeline_access_token)
    if pipeline_sources_override is not None:
        # A companion sharing its primary's pipelines: the same two records,
        # so the two workflows share one cache. Nothing is created here.
        can_create_pipelines = False
        pipeline_sources = [dict(src) for src in pipeline_sources_override]

    # Create pipeline if template has one (singular schema)
    if pipeline_schema and can_create_pipelines:
        from connect_labs.workflow.data_access import PipelineDataAccess

        pipeline_data_access = PipelineDataAccess(
            request=request,
            access_token=pipeline_access_token,
            **pipeline_scope_kwargs,
        )
        pipeline_record = pipeline_data_access.create_definition(
            name=pipeline_schema["name"],
            description=pipeline_schema["description"],
            schema=pipeline_schema,
        )
        pipeline_data_access.close()

        # Determine the source alias for this pipeline. A template may declare
        # its own ``pipeline_alias`` — this is the contract its render code
        # (``view.pipelines.<alias>``) and ``snapshot_inputs.pipelines`` both
        # reference, so it lives with the template, not in this far-away map.
        # Fall back to the legacy per-key map, then to ``"data"``.
        #
        # Mismatch is silent and nasty (see #464): if the source alias doesn't
        # match what the render reads, live KPI cells render as dashes AND the
        # completion snapshot filters to an empty pipelines dict.
        alias_map = {
            "performance_review": "performance_data",
        }
        pipeline_alias = template.get("pipeline_alias") or alias_map.get(template_key, "data")

        # Add pipeline as a source with a default alias
        pipeline_sources = [
            {
                "pipeline_id": pipeline_record.id,
                "alias": pipeline_alias,
                **({"home_scope": dict(anchor_home)} if anchor_home else {}),
            }
        ]

    # Handle multiple pipeline schemas (e.g., MBW with 3 sources)
    pipeline_schemas = template.get("pipeline_schemas", [])
    if pipeline_schemas and can_create_pipelines:
        from connect_labs.workflow.data_access import PipelineDataAccess

        pipeline_data_access = PipelineDataAccess(
            request=request,
            access_token=pipeline_access_token,
            **pipeline_scope_kwargs,
        )
        for ps in pipeline_schemas:
            record = pipeline_data_access.create_definition(
                name=ps["name"],
                description=ps.get("description", ""),
                schema=ps["schema"],
            )
            source = {"pipeline_id": record.id, "alias": ps["alias"]}
            if anchor_home:
                source["home_scope"] = dict(anchor_home)
            pipeline_sources.append(source)
        pipeline_data_access.close()

    # Create the workflow definition with pipeline source if created. A COPY:
    # the template's DEFINITION is module state shared by every create, and a
    # companion's back reference must not leak into the next instance.
    config = dict(template_def.get("config", {}))
    config["templateType"] = template_key  # Store template type for filtering
    config["multi_opp"] = bool(template.get("multi_opp", False))
    config.update(config_overrides or {})
    extra_definition_kwargs = {}
    if template.get("supports_saved_runs") and not callable(template.get("build_snapshot")):
        # Stamp the snapshot manifest onto the instance: the definition — not
        # the registry — owns the completion contract from here on, so edits
        # to the workflow (new pipelines, new state keys) can be captured by
        # editing the instance manifest. Hook templates stay registry-resolved
        # (their snapshot is computed Python, which can't live on the record).
        extra_definition_kwargs["snapshot_inputs"] = dict(template.get("snapshot_inputs") or {})
    if not render_source and template.get("follow_template"):
        # A template that says its instances FOLLOW it (the generic indicator
        # reports) is followed from birth: its render, and its config on read,
        # come from the deployed template, so one deploy updates every instance
        # and nothing is copied to drift. A caller may still fork later.
        render_source = {"template": template_key}
    if render_source:
        extra_definition_kwargs["render_source"] = dict(render_source)
    if template_def.get("supply_sources"):
        extra_definition_kwargs["supply_sources"] = [dict(s) for s in template_def["supply_sources"]]
    # A page (workflow/page_mode.py): a workflow with no runs, and the sources only a
    # page-or-workflow reads -- other workflows' runs, and the scope's settings.
    for key in ("kind", "page", "workflow_sources", "config_reads"):
        if template_def.get(key) is not None:
            extra_definition_kwargs[key] = copy.deepcopy(template_def[key])
    if registry_name:
        extra_definition_kwargs["registry_source"] = _bind_registry(
            data_access, registry_name, template_def["name"], registry_source
        )
    definition = data_access.create_definition(
        name=template_def["name"],
        description=template_def["description"],
        statuses=template_def.get("statuses", []),
        config=config,
        pipeline_sources=pipeline_sources,
        opportunity_ids=list(opportunity_ids or []),
        **extra_definition_kwargs,
    )

    # Create the render code
    render_code = data_access.save_render_code(
        definition_id=definition.id,
        component_code=template["render_code"],
        version=1,
    )

    definition = _create_companions(
        data_access=data_access,
        template=template,
        template_key=template_key,
        definition=definition,
        pipeline_sources=pipeline_sources,
        request=request,
        opportunity_ids=opportunity_ids,
        _ancestry=_ancestry,
    )

    return definition, render_code, pipeline_record


# =============================================================================
# Companions — a template that is only useful alongside another one
# =============================================================================
#
# A drill has two pages. The KMC programme report drills programme -> LLO ->
# opportunity -> worker, and a worker row opens the KMC Worker Review — a second
# workflow, linked by configuration: the report's ``config.flw_review`` names the
# review workflow and its long-lived run; the review's ``config.source_workflow_id``
# names the report. Two templates, one feature.
#
# Until this existed, creating the report from its template gave you HALF the
# feature: the review had to be created separately, its run minted, both configs
# patched — four API calls that the "Create" button could not make, so a workflow
# created by hand had worker rows that were not links. The link was a runbook.
#
# ``TEMPLATE["companions"]`` moves that runbook into the registry. Each entry is
# created right after the primary, in the same ownership scope and over the same
# ``opportunity_ids``, and the two are cross-linked before ``create`` returns:
#
#     {
#         "template_key": "kmc_flw_review",     # the companion's registered template
#         "config_key": "flw_review",           # primary.config[key] = {workflow_id, run_id?}
#         "share_pipelines": True,              # companion reuses the primary's pipeline records
#         "mint_run": True,                     # create one long-lived run; its id joins the link
#         "back_reference": "source_workflow_id",  # companion.config[key] = primary's id
#     }
#
# The MCP tool and the web view both go through ``create_workflow_from_template``,
# so both get the whole feature from one call.

_COMPANION_KEYS = {"template_key", "config_key", "share_pipelines", "mint_run", "back_reference"}


def _validate_companions(template: dict, template_key: str, ancestry: tuple[str, ...]) -> None:
    """Refuse a malformed or cyclic companion chain BEFORE anything is created —
    a failure halfway through leaves a primary with no link and a companion with
    no owner, which is exactly the half-built state companions exist to end."""
    if template_key in ancestry:
        chain = " -> ".join((*ancestry, template_key))
        raise ValueError(f"Template companions form a cycle: {chain}")
    for spec in template.get("companions") or []:
        if not isinstance(spec, dict):
            raise ValueError(f"Template '{template_key}': each companion must be a dict, got {spec!r}")
        unknown = set(spec) - _COMPANION_KEYS
        if unknown:
            raise ValueError(f"Template '{template_key}': unknown companion keys {sorted(unknown)}")
        if not spec.get("template_key") or not spec.get("config_key"):
            raise ValueError(f"Template '{template_key}': a companion needs template_key and config_key")
        companion = get_template(spec["template_key"])
        if not companion:
            raise ValueError(f"Template '{template_key}': unknown companion template '{spec['template_key']}'")
        if companion.get("deprecated"):
            raise ValueError(f"Template '{template_key}': companion '{spec['template_key']}' is deprecated")
        _validate_companions(companion, spec["template_key"], (*ancestry, template_key))


def _create_companions(
    *,
    data_access: WorkflowDataAccess,
    template: dict,
    template_key: str,
    definition,
    pipeline_sources: list[dict],
    request,
    opportunity_ids: list[int] | None,
    _ancestry: tuple[str, ...],
):
    """Create each declared companion and write the links. Returns the primary
    definition — re-read after the link write when there was one, so a caller
    that inspects ``definition.config`` sees the links."""
    specs = template.get("companions") or []
    if not specs:
        return definition

    from datetime import date

    dao_opportunity_id = getattr(data_access, "opportunity_id", None)
    dao_program_id = getattr(data_access, "program_id", None)
    links: dict[str, dict] = {}
    for spec in specs:
        companion_key = spec["template_key"]
        companion_template = get_template(companion_key)
        overrides = {}
        if spec.get("back_reference"):
            overrides[spec["back_reference"]] = definition.id
        # A companion that computes indicators too reads the SAME registry record
        # as its primary: seeding it a second record would let the two pages of
        # one drill grade against different definitions after the first edit.
        shared_registry = None
        if companion_template.get("semantic_registry"):
            data = getattr(definition, "data", None)
            binding = dict((data if isinstance(data, dict) else {}).get("registry_source") or {})
            shared_registry = binding if binding.get("registry_id") is not None else None
        companion_def, _companion_render, _ = _create_workflow_from_template_scoped(
            data_access=data_access,
            template=companion_template,
            template_key=companion_key,
            request=request,
            opportunity_ids=opportunity_ids,
            pipeline_sources_override=pipeline_sources if spec.get("share_pipelines") else None,
            config_overrides=overrides,
            registry_source=shared_registry,
            _ancestry=(*_ancestry, template_key),
        )
        link = {"workflow_id": companion_def.id}
        if spec.get("mint_run"):
            # One long-lived run: the drill opens it with ?run_id=, carrying the
            # worker and the source report as query parameters. No run per click.
            today = date.today().isoformat()
            run = data_access.create_run(
                companion_def.id,
                opportunity_id=dao_opportunity_id,
                program_id=None if dao_opportunity_id else dao_program_id,
                period_start=today,
                period_end=today,
                initial_state={},
            )
            link["run_id"] = run.id
        links[spec["config_key"]] = link

    # ``update_definition`` replaces the whole data blob, so the payload is the
    # record as created plus the links — never a partial config.
    new_data = dict(getattr(definition, "data", None) or {})
    config = dict(new_data.get("config") or {})
    config.update(links)
    new_data["config"] = config
    updated = data_access.update_definition(definition_id=definition.id, data=new_data)
    return updated or definition


def companion_links(definition) -> dict[str, dict]:
    """The companion links a created definition carries, keyed by config key —
    for callers that report what ``create`` produced (the MCP tool, the view)."""
    data = getattr(definition, "data", None)
    if not isinstance(data, dict):
        return {}
    template = get_template((data.get("config") or {}).get("templateType") or "") or {}
    config = data.get("config") or {}
    return {
        spec["config_key"]: config[spec["config_key"]]
        for spec in template.get("companions") or []
        if isinstance(config.get(spec["config_key"]), dict)
    }


# =============================================================================
# Re-export for backwards compatibility
# =============================================================================

# Re-export individual template modules for direct access if needed
from . import (  # noqa: E402
    audit_with_ai_review,
    kmc_flw_flags,
    kmc_longitudinal,
    kmc_project_metrics,
    llo_weekly_review,
    ocs_outreach,
    performance_review,
    program_admin_report,
)

__all__ = [
    "TEMPLATES",
    "get_template",
    "list_templates",
    "create_workflow_from_template",
    "companion_links",
    "template_groups",
    "run_default_for_definition",
    "resolve_snapshot_contract",
    "resolve_snapshot_opp_scope",
    "build_snapshot_for_contract",
    "SnapshotStateNotStagedError",
    "SnapshotTooLargeError",
    # Individual template modules
    "performance_review",
    "ocs_outreach",
    "audit_with_ai_review",
    "bulk_image_audit",
    "kmc_longitudinal",
    "kmc_flw_flags",
    "kmc_project_metrics",
    "llo_weekly_review",
    "program_admin_report",
]
