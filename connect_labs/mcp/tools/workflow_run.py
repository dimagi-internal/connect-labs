"""A workflow run, for an agent: read its grading, run its actions.

For any agent on the labs MCP — a person's own (PAT or MCP sign-in), or canopy
acting as the visitor on a run page that shares its run (``config.agent.share``,
``workflow/agent_sharing.py``). The run page hands canopy its SELECTION (the run,
its scope, the worker keys on screen); these read the substance live, as the caller:

* ``workflow_run_context``      — what the run is, the indicators it is graded on,
                                   and the actions the workflow offers;
* ``workflow_run_indicators``   — the graded cells, filterable by band ("red");
* ``workflow_indicator_explain``— how an indicator is computed, from the run's registry;
* ``workflow_run_cases``        — the run's cases by case state, per worker (case_briefing.py);
* ``workflow_run_reviews``      — an audit-review workflow's reviews: who each is about, why, what
                                   staff recorded (audit_reviews/agent_view.py); read-only;
* ``workflow_run_action``       — run one of the workflow's OWN actions (the same one
                                   its button runs): a preview first, then the call
                                   that acts, carrying the preview's confirm token;
* ``workflow_action_status``    — how an action run is going;
* ``workflow_action_preview_view`` — app-only (MCP Apps): the preview the coaching View
                                   shows, as the VIEWER, with its picture inline and
                                   the viewer's own confirm token.

A coaching action is sent by a person's click, never by the agent. Its preview, as
the agent gets it, carries no confirm token; the token goes only to the View canopy
renders for ``workflow_run_action`` (``ui://labs/workflow-action-preview``), which
previews again as whoever is looking at it, or to the Labs run page's own button.

Through canopy (a delegated call, the agent acting with the person's page grant) EVERY
action is that way: each one writes as the person (a follow-up task filed in their name,
a coaching conversation sent from their Open Chat Studio), so none is the agent's to
confirm. The agent previews; the person confirms on the card (the View, whose calls carry
canopy's ``Canopy-View``) or with the workflow's own button on the Labs run page. A
person's own agent (their PAT or OAuth sign-in -- credentials they set up themselves)
still confirms a non-coaching action in chat, on the person's yes.

A canopy (delegated) call is held to the workflow's opt-in to sharing; a person's
own agent is not, since it already reaches every tool.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from ..tool_registry import MCPToolError, register
from ..ui import WORKFLOW_ACTION_PREVIEW_URI, tool_meta

logger = logging.getLogger(__name__)

#: Action types a person sends by clicking -- the View's Send, or the run page's
#: button -- and never the agent, whoever the agent is: its preview carries no ``confirm``.
CLICK_TO_SEND_TYPES = frozenset({"start_ocs_outreach"})


def click_only(kind: str, delegated: bool) -> bool:
    """Whether an action of type ``kind`` is confirmed only by the person's click.

    Coaching always is. Through canopy (``delegated``: the agent holds the person's page
    grant) every action is: each writes as the person, and an agent never acts with the
    person's delegated authority on its own say-so. Only a person's own agent (their PAT
    or OAuth sign-in) confirms the rest in chat, on their yes."""
    return kind in CLICK_TO_SEND_TYPES or delegated


#: The pictures a View preview draws inline, at most: one per worker, for the first
#: few workers, each well under what a postMessage to a sandboxed frame copes with.
VIEW_IMAGE_WORKERS = 3
VIEW_IMAGE_MAX_BYTES = 512 * 1024

#: Where the person sends a coaching preview from, as the agent is told it.
CLICK_TO_SEND = (
    "The person sends this themselves, by clicking: in canopy, Send on the card shown "
    "with this preview (it shows the picture, the briefing and the opening message, and "
    "offers Send to the worker, Send to me (QA test) for Dimagi staff, and Not yet); on "
    "the Labs run page (`page_url`), the Start coaching button. You cannot send it: there "
    "is no `confirm` for you."
)

#: What the agent says after previewing a click-to-send action. The card carries the
#: content; a chat that restates it buries the card (owner, 2026-10-09: "extremely
#: minimal beyond the card").
CHAT_AFTER_PREVIEW = (
    "Say nothing before the preview (no narration of who the worker is, what you are "
    "looking up or which picture you chose). Decide the picture first and preview ONCE: every "
    "preview puts another card in the chat. In canopy the card shows everything -- picture, "
    "topics, opening, coach, the synthetic note and the Send buttons -- so after previewing "
    "reply in ONE short line (e.g. 'Here's the "
    "coaching card for Ibrahim.') and do not restate anything the card shows. Only outside "
    "canopy, where there is no card, give the topics briefly and point to Start coaching on "
    "the Labs page (`page_url`)."
)

#: How an agent runs each kind of action, given beside the action in workflow_run_context --
#: the tool an agent reads first. (A tool's own description is not enough: clients that
#: load tool schemas on demand never show it until the agent has already chosen the tool.
#: Seen live 2026-10-09: asked to start coaching, the agent read the context, never opened
#: workflow_run_action, and sent the person to the page's button instead of previewing.)
HOW_TO_RUN_CLICK_TO_SEND = (
    "Sent only by the person's click, never by you. As soon as they want to coach someone -- "
    "including when they ask for a summary of a worker's data to start coaching -- PREVIEW it "
    "in that same reply, beside any summary: workflow_run_action with this action's key, "
    "`arguments.workers: [{key}]`, and no `confirm`. Never end on 'say so and I'll start it'. "
    "In canopy that preview appears to them as a card with the worker's picture, "
    "the briefing and the opening message, and the buttons Send to <worker>, Send to me (QA "
    "test) and Not yet. " + CHAT_AFTER_PREVIEW + " Don't ask for a yes in chat and "
    "don't offer to send it. Labs writes the briefing and always sends it to this workflow's "
    "coach; to change what the coach is told, add text in a worker's `prompt` (or the "
    "top-level `prompt` for all) -- it stays inside the briefing as a note. To choose what "
    "the picture shows, see `picture` and `picture_types` beside this."
)
HOW_TO_RUN_CONFIRMED = (
    "Preview with workflow_run_action (no `confirm`), show the person exactly what it will do, "
    "and on their explicit yes call again with the preview's `arguments` and `confirm`."
)
#: Any other action through canopy: the person confirms it on the card, never the agent.
CLICK_TO_CONFIRM = (
    "The person does this themselves, by clicking: in canopy, the button on the card shown with "
    "this preview; on the Labs run page (`page_url`), the workflow's own button. You cannot do it: "
    "there is no `confirm` for you, and a yes in chat does not change that."
)
HOW_TO_RUN_CLICK_TO_CONFIRM = (
    "Done only by the person's click, never by you. When they want it, PREVIEW it with "
    "workflow_run_action (this action's key, its `arguments`, no `confirm`): in canopy the preview "
    "appears to them as a card with the button that does it. Say in one line what it will do and "
    "that the button on the card does it; don't ask for a yes in chat and don't offer to do it."
)


#: What the agent is told about the coaching picture: it chooses WHAT the chart shows,
#: Labs supplies every number and Connect's look (workflow/coach_charts/).
PICTURE_GUIDE = (
    "THE PICTURE is a chart Labs draws for the card and the worker; you choose what it shows "
    "with `arguments.picture` (top-level, or on one worker's item), default {type: 'topic_bars'}. "
    "Use a named type (`picture_types`): topic_bars -- the worker's own figures per topic; "
    "peer_comparison -- beside each other worker on this run; trend -- week by week "
    "(`params.weeks`; `params.peers: true` adds peers' lines). `params.topics` (indicator ids from "
    "`indicators`) picks or adds topics, e.g. 'add the unreadable-tests topic'. Only when no type "
    "fits, use {type: 'custom', spec: <Vega-Lite>} reading Labs' datasets by name -- "
    "{data: {name: 'worker_topics' | 'peers' | 'history'}} -- with NO numbers of your own (inline "
    "data is stripped) and NO styling (Connect's theme is always applied; colours outside it are "
    "dropped). Peers are ALWAYS anonymous -- Peer A, Peer B, ... -- so never name another worker "
    "in a chart title or a note: Labs refuses it. To change the picture, preview again with a "
    "new `picture`; the card then shows exactly what will be sent."
)


def _picture_types() -> dict:
    """The picture catalog an agent reads in workflow_run_context: each named type's
    description and params, the custom path, and the datasets a custom spec may read."""
    from connect_labs.workflow.coach_charts import types
    from connect_labs.workflow.coach_charts.chart import _CUSTOM_PARAMS

    return {
        "types": {t.name: {"description": t.description, "params": t.params} for t in types.TYPES.values()},
        "custom": {
            "use_when": "no named type fits",
            "shape": {"type": "custom", "spec": "<Vega-Lite reading Labs' datasets by name>", "params": "see below"},
            "params": _CUSTOM_PARAMS,
            "datasets": {
                "worker_topics": "the worker's own figures, one row per topic: i, key, label, unit, band, value "
                "(a fraction for unit '%'), n, numerator, denominator, pct, figure_text, who ('You')",
                "peers": "other workers on this run, one row per peer and topic: i, key, label, unit, who "
                "('Peer A', ...), value, n, band",
                "history": "week by week up to this run: week (date), t, i, key, label, unit, who, value, n "
                "(peers' rows only with params.peers)",
            },
        },
    }


def _with_how_to_run(actions: list[dict], delegated: bool = False) -> list[dict]:
    for action in actions:
        kind = action.get("type")
        if kind in CLICK_TO_SEND_TYPES:
            action["how_to_run"] = HOW_TO_RUN_CLICK_TO_SEND
        elif click_only(kind, delegated):
            action["how_to_run"] = HOW_TO_RUN_CLICK_TO_CONFIRM
        else:
            action["how_to_run"] = HOW_TO_RUN_CONFIRMED
        if action.get("type") == "start_ocs_outreach":
            action["picture"] = PICTURE_GUIDE
            action["picture_types"] = _picture_types()
    return actions


_SCOPE = {
    "run_id": {"type": "integer", "description": "The workflow run (on a run page: the page state's filters.run_id)."},
    "opportunity_id": {
        "type": "integer",
        "description": "The run's scope when it is opportunity-owned. Give exactly one of this or program_id.",
    },
    "program_id": {
        "type": "integer",
        "description": "The run's scope when it is program-owned. Give exactly one of this or opportunity_id.",
    },
}


# ---------------------------------------------------------------------------
# Shared plumbing
# ---------------------------------------------------------------------------


def _wda_for_user(user, opportunity_id: int | None = None, program_id: int | None = None):
    from connect_labs.workflow.data_access import WorkflowDataAccess

    from ..connect_token import require_connect_token

    return WorkflowDataAccess(
        opportunity_id=opportunity_id, program_id=program_id, access_token=require_connect_token(user)
    )


def _delegated_token():
    """The delegated (canopy-for-a-visitor) access token of this call, or None."""
    try:
        from fastmcp.server.dependencies import get_access_token

        token = get_access_token()
    except Exception:  # noqa: BLE001 -- no MCP request context (direct calls, tests)
        return None
    # Recognised by what the verifier stamped, not by whether the call is limited:
    # a restricted ("no user visit data") call is limited too, and is not canopy.
    claims = getattr(token, "claims", None) or {}
    return token if claims.get("auth_method") == "delegated" else None


def _caller_actor() -> str:
    try:
        from fastmcp.server.dependencies import get_http_headers

        return (get_http_headers().get("canopy-actor") or "")[:100]
    except Exception:  # noqa: BLE001
        return ""


class _Run:
    """A run and its definition, read as the caller, in the run's own scope."""

    def __init__(self, user, run_id: int, opportunity_id: int | None, program_id: int | None):
        from connect_labs.workflow.agent_sharing import definition_shares_with_agent

        if (opportunity_id is None) == (program_id is None):
            raise MCPToolError("INVALID_SCHEMA", "Provide exactly one of opportunity_id / program_id.")
        self.user = user
        self.opportunity_id = opportunity_id
        self.program_id = program_id
        self.delegated = _delegated_token() is not None
        self.wda = _wda_for_user(user, opportunity_id=opportunity_id, program_id=program_id)
        try:
            self.run = self.wda.get_run(run_id)
            if self.run is None:
                raise MCPToolError("NOT_FOUND", f"workflow run {run_id} not found in this scope")
            definition_id = (self.run.data or {}).get("definition_id")
            self.definition = self.wda.get_definition(definition_id) if definition_id else None
            if self.definition is None:
                raise MCPToolError("NOT_FOUND", f"the workflow behind run {run_id} could not be read")
            if self.delegated and not definition_shares_with_agent(self.definition):
                raise MCPToolError(
                    "PERMISSION_DENIED",
                    "This workflow does not share its runs with the embedded agent "
                    "(its definition's config.agent.share is off).",
                )
        except BaseException:
            self.wda.close()
            raise

    def close(self):
        self.wda.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    @property
    def page_url(self) -> str:
        scope = f"opportunity_id={self.opportunity_id}" if self.opportunity_id else f"program_id={self.program_id}"
        return f"/labs/workflow/{self.definition.id}/run/?run_id={self.run.id}&{scope}"

    def graded(self) -> dict:
        """The run's grading, trimmed to what an agent reads, with its provenance
        (``workflow/run_grading.py``: stored for a completed run, else live and
        briefly cached per person)."""
        from connect_labs.workflow.run_grading import GradingUnavailable, NotGraded, graded_for_run

        from ..visit_access import caller_restricted

        try:
            return graded_for_run(
                self.user,
                self.wda,
                self.run,
                opportunity_id=self.opportunity_id,
                program_id=self.program_id,
                restricted=caller_restricted(),
            )
        except NotGraded as e:
            raise _not_semantic(self.run.id) from e
        except GradingUnavailable as e:
            raise MCPToolError("UPSTREAM_ERROR", e.message) from e


def _not_semantic(run_id) -> MCPToolError:
    return MCPToolError(
        "INVALID_SCHEMA",
        f"run {run_id} is not graded by the semantic layer (its snapshot has no per-worker "
        "indicator grading), so there is nothing to read by band.",
    )


def _action_error(e) -> MCPToolError:
    code = "VERSION_CONFLICT" if e.code.startswith("confirm") else "INVALID_SCHEMA"
    if e.code in ("not_offered", "forbidden"):
        code = "PERMISSION_DENIED"
    return MCPToolError(code, str(e), {"reason": e.code})


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------


def _page_scope(r, named: bool = False) -> dict:
    """The run's scope. ``named`` adds ``opportunities``: each id with the name and
    organisation the caller's own Labs org tree shows, and whether it is synthetic."""
    from connect_labs.labsdata.guidance import RUN_PAGE_SCOPE
    from connect_labs.workflow.visit_cache import workflow_opportunity_ids

    try:
        ids = workflow_opportunity_ids(r.definition, getattr(r.run, "opportunity_id", None))
    except Exception:  # noqa: BLE001 -- a note, never a failed read
        ids = []
    out = {
        "workflow_id": r.definition.id,
        "opportunity_ids": sorted({int(i) for i in ids or []}),
        "rule": RUN_PAGE_SCOPE,
    }
    if named:
        out["opportunities"] = _opportunities(r, out["opportunity_ids"])
    return out


def _opportunities(r, ids) -> list[dict]:
    from connect_labs.workflow.opportunity_names import run_opportunities

    return run_opportunities(r.user, ids, access_token=getattr(r.wda, "access_token", None))


@register(
    name="workflow_run_context",
    description=(
        "Start here for a workflow run. What the run is, `headline` -- the run-wide totals the page's header "
        "shows the person (cases, visits, workers, organisations, opportunities, as-of date; quote these for "
        "'what does this report say') -- the indicators it is graded on "
        "(label, plain meaning, direction, thresholds, target, unit -- the thresholds these "
        "bands were computed with), what each band means, and the ACTIONS the workflow offers "
        "(the same ones its buttons run) with their argument schemas and defaults. "
        "`page_scope.opportunities` names each of the run's opportunities: {id, name, organization, "
        "synthetic} -- use it to say which partner an opportunity id is. On a run "
        "page, read the run and scope from the page state's filters (run_id and "
        "opportunity_id or program_id)."
    ),
    input_schema={"type": "object", "properties": dict(_SCOPE), "required": ["run_id"], "additionalProperties": False},
)
def workflow_run_context(user, *, run_id: int, opportunity_id=None, program_id=None) -> dict[str, Any]:
    from connect_labs.workflow.actions import definition_actions
    from connect_labs.workflow.agent_sharing import BAND_MEANING, indicator_catalog

    with _Run(user, run_id, opportunity_id, program_id) as r:
        run = r.run
        try:
            graded = r.graded()
            indicators = indicator_catalog(graded)
            display = graded.get("display") or {}
            headline = graded.get("headline") or {}
            grading = {
                "source": graded["source"],
                "generated_at": graded.get("generated_at"),
                "cache": graded["cache"],
            }
        except MCPToolError as e:
            indicators, display, grading, headline = None, {}, {"unavailable": e.message}, {}
        return {
            "workflow": {
                "id": r.definition.id,
                "name": r.definition.name,
                "template_type": r.definition.template_type,
            },
            "run": {
                "id": run.id,
                "name": run.name,
                "status": run.status,
                "period_start": run.period_start,
                "period_end": run.period_end,
                "completed_at": run.completed_at,
            },
            "page_url": r.page_url,
            "headline": headline,
            # What this run reads, and that the agent on its page keeps to it. Labs enforces it
            # for the page's grant (labsdata/page_holds.py); an agent on its own credentials is
            # told here, in the tool every run-page conversation starts with.
            "page_scope": _page_scope(r, named=True),
            "nouns": {k: display.get(k) for k in ("entity", "worker", "organisation") if display.get(k)},
            "indicators": indicators,
            "bands": BAND_MEANING,
            "grading": grading,
            "actions": _with_how_to_run(definition_actions(r.definition), r.delegated),
        }


@register(
    name="workflow_run_indicators",
    description=(
        "The run's graded indicators -- the same cells the report colours. scope='worker' "
        "(default) lists workers with their worker `key` (what workflow_run_action takes), "
        "organisation, case count, red/yellow counts and a cell per indicator {band, value, n}. "
        "`band='red'` keeps only workers with at least one red indicator (among `indicators` "
        "if given) and names them in `matched`, most-matched first. Bands come from the "
        "server's grading; never infer them from values. scope='organisation' | 'opportunity' "
        "| 'programme' returns those rows instead. `cache.cold` true means the live figures "
        "are all zero because no visits are loaded -- say so rather than reporting zeros. `headline` is the "
        "run-wide totals the page's header shows (cases, visits, workers, ...): answer from it, never from an "
        "estimate."
    ),
    input_schema={
        "type": "object",
        "properties": {
            **_SCOPE,
            "scope": {"type": "string", "enum": ["worker", "organisation", "opportunity", "programme"]},
            "band": {
                "type": "string",
                "enum": [
                    "red",
                    "yellow",
                    "green",
                    "insufficient",
                    "notcredible",
                    "notinapp",
                    "unrecorded",
                    "unbanded",
                    "nodata",
                ],
            },
            "indicators": {"type": "array", "items": {"type": "string"}},
            "worker_keys": {"type": "array", "items": {"type": "string"}},
            "limit": {"type": "integer", "minimum": 1, "maximum": 500},
            "keep_result": {
                "type": "boolean",
                "default": False,
                "description": (
                    "Also keep the rows for a day at a labs-result:// link you will read back with "
                    "resources/read. Only when you will; you get every row inline either way. (Through "
                    "canopy they are always kept.)"
                ),
            },
        },
        "required": ["run_id"],
        "additionalProperties": False,
    },
)
def workflow_run_indicators(
    user,
    *,
    run_id: int,
    opportunity_id=None,
    program_id=None,
    scope: str = "worker",
    band: str | None = None,
    indicators: list[str] | None = None,
    worker_keys: list[str] | None = None,
    limit: int = 200,
    keep_result: bool = False,
) -> dict[str, Any]:
    from connect_labs.workflow.agent_sharing import BAND_MEANING, GradingError, scope_rows, select_workers

    with _Run(user, run_id, opportunity_id, program_id) as r:
        graded = r.graded()
        known = {m.get("indicator") or m.get("id") for m in graded.get("cMeasures") or []}
        unknown = sorted(set(indicators or []) - known)
        if unknown:
            raise MCPToolError("NOT_FOUND", f"not indicators of this run: {unknown}; known: {sorted(known)}")
        head = {
            "run_id": r.run.id,
            "source": graded["source"],
            "generated_at": graded.get("generated_at"),
            "cache": graded["cache"],
            "headline": graded.get("headline") or {},
            # As workflow_run_context: an agent may start here, so it hears the page's scope here too.
            "page_scope": _page_scope(r),
            "legend": BAND_MEANING,
        }
        try:
            if scope == "worker":
                selected = select_workers(
                    graded, band=band, indicators=indicators, worker_keys=worker_keys, limit=limit
                )
                result = {**head, **selected}
                records, lead = selected["workers"], _WORKER_COLUMNS
            else:
                rows = scope_rows(graded, scope, indicators)
                result = {**head, "rows": rows, "opportunity_labels": graded.get("opportunity_labels")}
                records, lead = rows, _SCOPE_COLUMNS
        except GradingError as e:
            raise MCPToolError("INVALID_SCHEMA", str(e)) from e
        return _kept_indicators(r, result, records, lead, scope=scope, band=band, keep=keep_result)


#: The leading columns of a kept indicators table, before one column per indicator.
_WORKER_COLUMNS = ("key", "name", "username", "organisation", "opportunity_id", "cases", "reds", "yellows", "matched")
_SCOPE_COLUMNS = ("scope", "key", "name", "llo", "opp", "n", "reds", "yellows")


def _indicator_table(records: list[dict], lead: tuple[str, ...]) -> tuple[list[str], list[list]]:
    """``(columns, rows)``: each record's own fields, then one column per indicator
    holding its cell (``{band, value, n}``) -- the same cells, as a table to page through."""
    present = [c for c in lead if any(c in rec for rec in records)]
    indicator_ids = list(dict.fromkeys(i for rec in records for i in (rec.get("indicators") or {})))
    rows = [
        [rec.get(c) for c in present] + [(rec.get("indicators") or {}).get(i) for i in indicator_ids]
        for rec in records
    ]
    return present + indicator_ids, rows


def _kept_indicators(
    r: _Run, result: dict, records: list[dict], lead, *, scope: str, band: str | None, keep: bool = False
) -> dict:
    """The run's indicator rows kept as a ``labs-result://`` table, and what the caller gets.

    Kept only for a caller that reads them back, as ``data_query``'s rows are: canopy
    (delegated), whose agent gets the facts (``summarize_rows`` over the table: how many
    rows, the columns, the first ``kept_results.INLINE_ROWS``) with what it asked for and
    the link and reads the rest with ``site_read``, or a client that passed ``keep_result``
    (the result as before, with the link beside it). Every other caller (Claude Code, ACE)
    gets every row inline and labs keeps no copy of them."""
    if not (r.delegated or keep):
        return result

    from connect_labs.workflow.visit_cache import workflow_opportunity_ids

    from .. import kept_results

    columns, rows = _indicator_table(records, lead)
    opps = [int(o) for o in workflow_opportunity_ids(r.definition, getattr(r.run, "opportunity_id", None)) or []]
    link = kept_results.save(
        r.user,
        kept_results.KIND_INDICATORS,
        {"columns": columns, "rows": rows, **{k: v for k, v in result.items() if k not in ("workers", "rows")}},
        access={
            "run_id": r.run.id,
            "opportunity_id": r.opportunity_id,
            "program_id": r.program_id,
            "opportunity_ids": opps,
            "sensitive": kept_results.sensitive(opps),
        },
        name=f"{r.definition.name} -- run {r.run.id}, {scope} indicators"[:200],
        description=f"{len(rows)} {scope} rows" + (f" with a {band} indicator" if band else ""),
    )
    if not r.delegated:
        return kept_results.with_link(result, link)
    facts = {k: v for k, v in result.items() if k not in ("workers", "rows")}
    facts.update(kept_results.facts(columns, rows))
    facts["asked"] = {"scope": scope, "band": band}
    # No card draws these rows beside the reply (the run page itself shows them).
    facts["notes"] = [
        "No card shows these rows to the person: the run page they are on does. Answer with the headline figure "
        "and the two or three rows that matter; never paste a breakdown of more than five rows as a markdown "
        "table -- point at the page's table, or draw it with data_query for a card."
    ]
    if scope == "worker":
        # select_workers' own cut: workers past `limit` are in neither the table nor here.
        facts["workers_over_limit"] = result.get("truncated", False)
    return kept_results.with_link(facts, link)


@register(
    name="workflow_indicator_explain",
    description=(
        "How this run's indicators are computed, from the semantic registry the workflow is "
        "bound to. With no `indicators`: an index -- id, title, unit, category, the authored "
        "plain meaning and a definition rendered from the SQL. With ids: the full chain "
        "(measure, components, properties, filters) and the compiled statement once."
    ),
    input_schema={
        "type": "object",
        "properties": {
            **_SCOPE,
            "indicators": {"type": "array", "items": {"type": "string"}},
            "scope": {"type": "string", "enum": ["programme", "llo", "opportunity", "flw"]},
        },
        "required": ["run_id"],
        "additionalProperties": False,
    },
)
def workflow_indicator_explain(
    user,
    *,
    run_id: int,
    opportunity_id=None,
    program_id=None,
    indicators: list[str] | None = None,
    scope: str = "programme",
) -> dict[str, Any]:
    from connect_labs.semantic.explain import UnknownIndicator, english, explain
    from connect_labs.semantic.runtime import SemanticRuntimeError
    from connect_labs.semantic.workflow_binding import resolve_registry_for
    from connect_labs.workflow.data_access import SemanticRegistryDataAccess

    with _Run(user, run_id, opportunity_id, program_id) as r:
        # Read by the workflow's OWNER scope, which is the scope the run was opened
        # with (see snapshot_builders.semantic_snapshot).
        try:
            props_doc, full_registry, llo_map, reg_settings, _deployment, source = resolve_registry_for(
                r.definition,
                registry_access_factory=lambda: SemanticRegistryDataAccess(
                    access_token=r.wda.access_token, opportunity_id=opportunity_id, program_id=program_id
                ),
            )
        except SemanticRuntimeError as e:
            raise MCPToolError("INVALID_SCHEMA", str(e)) from e

        if not indicators:
            index = []
            for measure in full_registry.get("measures") or []:
                meta = measure.get("meta") or {}
                if not meta.get("indicator"):
                    continue
                index.append(
                    {
                        "indicator": meta["indicator"],
                        "title": measure.get("title"),
                        "unit": meta.get("unit"),
                        "category": meta.get("category"),
                        "plain": meta.get("plain"),
                        "definition": (english(full_registry, props_doc, measure["name"]) or {}).get("definition"),
                    }
                )
            return {"registry": source, "indicators": index}

        out = []
        for ind in indicators:
            try:
                out.append(
                    explain(
                        props_doc,
                        full_registry,
                        ind,
                        scope=scope,
                        llo_map=llo_map or None,
                        settings=reg_settings or None,
                    )
                )
            except UnknownIndicator:
                raise MCPToolError("NOT_FOUND", f"No indicator or measure named {ind!r} in this run's registry")
        compiled_sql = out[0].pop("compiled_sql", None) if out else None
        for explanation in out:
            explanation.pop("compiled_sql", None)
            explanation.pop("layer1", None)
        return {"registry": source, "scope": scope, "indicators": out, "compiled_sql": compiled_sql}


@register(
    name="workflow_run_cases",
    description=(
        "The run's CASES by CASE STATE -- the case-level sibling of workflow_run_indicators. A case "
        "state is the registry's: a bool property of one case, as of the run's report date. "
        "DEFAULT (no worker_keys): a SUMMARY -- per opportunity, the case-state counts and its most "
        "urgent workers, each with their counts and ONE most urgent case (entity id, name, "
        "case_state, date, facts). On a partner drill-down pass that opportunity: "
        "`opportunity_ids: [<filters.drilled.opportunity_id>]` (a subset of the run's own "
        "opportunities -- it narrows the read inside the page's scope; it lists all that "
        "opportunity's workers). `worker_keys` (or `detail: 'cases'`) gives the full per-worker "
        "case lists with each case state's coaching guidance (`case_states`). `case_state` keeps "
        "one state. A completed run answers from its saved case index (`source: stored`); "
        "otherwise the cases are evaluated as of the run (`live`), and kept briefly. Use it to "
        "PLAN case coaching: one conversation per worker, one case and one case state; then preview "
        "it with workflow_run_action, worker item `case: {id, case_state, learn}`. `learn` is the "
        "checklist on the worker's case card, written by you from what the opportunity's Learn app "
        "teaches for that case state: read it with learn_content (search for the topic, e.g. "
        "'weigh'), keep to its words, cite the module. Earlier weeks: workflow_history_runs (with "
        "snapshots) carries each saved week's case index and caseStateCatalog; a case send records "
        "`case_coaching: {case_id, case_state}` on its task. Through canopy it runs only on "
        "synthetic opportunities."
    ),
    input_schema={
        "type": "object",
        "properties": {
            **_SCOPE,
            "opportunity_ids": {
                "type": "array",
                "items": {"type": "integer"},
                "minItems": 1,
                "maxItems": 50,
                "description": (
                    "Only these of the run's own opportunities (a drill-down inside the run's scope, "
                    "e.g. [filters.drilled.opportunity_id]). An id outside the run is refused."
                ),
            },
            "case_state": {"type": "string", "description": "Keep one case state (its property name)."},
            "worker_keys": {
                "type": "array",
                "items": {"type": "string"},
                "maxItems": 50,
                "description": "Only these workers ('<opportunity_id>::<username>'); full case lists.",
            },
            "detail": {
                "type": "string",
                "enum": ["summary", "cases"],
                "description": "summary (default without worker_keys) or cases (default with them).",
            },
            "per_worker": {
                "type": "integer",
                "minimum": 1,
                "maximum": 50,
                "description": "Cases per worker with detail 'cases' (default 5).",
            },
        },
        "required": ["run_id"],
        "additionalProperties": False,
    },
)
def workflow_run_cases(
    user,
    *,
    run_id: int,
    opportunity_id=None,
    program_id=None,
    opportunity_ids: list[int] | None = None,
    case_state: str | None = None,
    worker_keys: list[str] | None = None,
    detail: str | None = None,
    per_worker: int = 5,
) -> dict[str, Any]:
    from connect_labs.labs.synthetic.provenance import all_generated
    from connect_labs.workflow import case_briefing
    from connect_labs.workflow.visit_cache import workflow_opportunity_ids

    if detail not in (None, "summary", "cases"):
        raise MCPToolError("INVALID_SCHEMA", "detail is 'summary' or 'cases'.")
    if isinstance(opportunity_ids, str):
        # An MCP client whose cached schema predates this argument sends the array as
        # JSON text ("[10131]"); read it as the list it is.
        try:
            opportunity_ids = json.loads(opportunity_ids)
        except ValueError:
            opportunity_ids = [opportunity_ids]
    if isinstance(opportunity_ids, int):
        opportunity_ids = [opportunity_ids]
    try:
        asked = [int(o) for o in (opportunity_ids or [])]
    except (TypeError, ValueError) as e:
        raise MCPToolError("INVALID_SCHEMA", "opportunity_ids are opportunity ids (integers).") from e
    detail = detail or ("cases" if worker_keys else "summary")
    with _Run(user, run_id, opportunity_id, program_id) as r:
        opps = workflow_opportunity_ids(r.definition, getattr(r.run, "opportunity_id", None))
        outside = sorted(set(asked) - {int(o) for o in opps})
        if outside:
            # A drill-down stays inside the run: never a way to read another opportunity.
            raise MCPToolError(
                "PERMISSION_DENIED",
                f"Opportunit{'y' if len(outside) == 1 else 'ies'} {', '.join(map(str, outside))} "
                f"{'is' if len(outside) == 1 else 'are'} not part of run {run_id}.",
                {"reason": "outside_run", "outside": outside},
            )
        if r.delegated and not all_generated(opps):
            # Case-level rows (a case's name, its visits) never go back through canopy
            # on production (sensitive) data -- the explorer's rule (explorer/service.py, `for_agent`).
            raise MCPToolError(
                "PERMISSION_DENIED", "Through canopy, case states are read only on synthetic opportunities."
            )
        try:
            view = case_briefing.run_cases(
                user,
                r.wda,
                r.run,
                r.definition,
                worker_keys=worker_keys,
                case_state=case_state,
                per_worker=per_worker,
                opportunity_ids=asked or None,
                detail=detail,
            )
        except case_briefing.CaseBriefingError as e:
            raise MCPToolError("INVALID_SCHEMA", e.public_message, {"reason": e.code}) from e
        except Exception as e:  # noqa: BLE001 -- the evaluation's own failure, as a person reads it
            logger.warning("workflow_run_cases failed for run %s", run_id, exc_info=True)
            raise MCPToolError("UPSTREAM_ERROR", f"Could not read this run's cases: {type(e).__name__}") from e
        if view.get("detail") == "summary":
            _name_opportunities(r, view.get("opportunities") or [])
        else:
            _name_workers(r, view.get("workers") or [])
        return {"run_id": r.run.id, "page_url": r.page_url, **view}


def _name_opportunities(r, opportunities: list[dict]) -> None:
    """Each opportunity entry gains its ``name`` and ``organization``."""
    ids = {o["opportunity_id"] for o in opportunities}
    named = {o["id"]: o for o in _opportunities(r, ids)} if ids else {}
    for o in opportunities:
        n = named.get(o["opportunity_id"]) or {}
        o["name"] = n.get("name")
        o["organization"] = n.get("organization")


def _name_workers(r, workers: list[dict]) -> None:
    """Each worker entry gains its opportunity's ``opportunity_name`` and ``organization``."""
    from connect_labs.workflow.agent_sharing import split_worker_key

    def opp_of(w):
        try:
            return int(split_worker_key(w.get("key") or "")[0])
        except (TypeError, ValueError, IndexError):
            return None

    ids = {o for o in (opp_of(w) for w in workers) if o is not None}
    named = {o["id"]: o for o in _opportunities(r, ids)} if ids else {}
    for w in workers:
        o = named.get(opp_of(w)) or {}
        w["opportunity_name"] = o.get("name")
        w["organization"] = o.get("organization")


@register(
    name="workflow_run_reviews",
    description=(
        "The AUDIT REVIEWS of an audit-review workflow's run (e.g. the KC Audit Review Portal): who each "
        "review is about, why it was opened, where it stands and what staff recorded on it. Each review: "
        "`id` (the page's ?review=<id>), `subject` {level: program | llo | opportunity | flw, key, label, "
        "opportunity_ids} -- for an FLW `key` is the worker key '<opportunity_id>::<username>' that "
        "workflow_run_cases and workflow_run_action take, plus `username` and `worker_keys` (one per "
        "opportunity) --, `status` (open, closed_improved, closed_suspended, closed_other), `opened_at` / "
        "`closed_at`, `metrics` (the indicators that triggered it: band and change when it opened, "
        "`source_run_id` = the followed report's run it came from, and `latest`), and `record` (actions and "
        "comments: author, at, text). On a run page with a review open, pass `review_ids: [<review>]` from the "
        "page address. Read-only: it never opens, edits or closes a review. Dimagi staff only."
    ),
    input_schema={
        "type": "object",
        "properties": {
            **_SCOPE,
            "review_ids": {
                "type": "array",
                "items": {"type": "integer"},
                "minItems": 1,
                "maxItems": 100,
                "description": "Only these reviews (the page's ?review=<id>). One outside the run is refused.",
            },
            "status": {
                "type": "string",
                "description": (
                    "Keep reviews with this status: open, closed (any closed_*), or an exact status "
                    "(closed_improved, closed_suspended, closed_other)."
                ),
            },
        },
        "required": ["run_id"],
        "additionalProperties": False,
    },
)
def workflow_run_reviews(
    user,
    *,
    run_id: int,
    opportunity_id=None,
    program_id=None,
    review_ids: list[int] | None = None,
    status: str | None = None,
) -> dict[str, Any]:
    from connect_labs.audit_reviews import agent_view
    from connect_labs.audit_reviews import service as audit_service
    from connect_labs.audit_reviews.models import AuditSource
    from connect_labs.utils.dimagi_user import is_dimagi_staff
    from connect_labs.workers.access import accessible_opportunity_ids
    from connect_labs.workflow import declared_reads
    from connect_labs.workflow.visit_cache import workflow_opportunity_ids

    if isinstance(review_ids, str):  # a client with a stale schema sends "[1007]"
        try:
            review_ids = json.loads(review_ids)
        except ValueError:
            review_ids = [review_ids]
    if isinstance(review_ids, int):
        review_ids = [review_ids]
    try:
        asked = [int(i) for i in (review_ids or [])]
    except (TypeError, ValueError) as e:
        raise MCPToolError("INVALID_SCHEMA", "review_ids are review numbers (integers).") from e
    if not is_dimagi_staff(user):
        # The audit reviews API's own rule (audit_reviews/api_views.py): reviews are for Dimagi staff.
        raise MCPToolError("PERMISSION_DENIED", "Audit reviews are for Dimagi staff.")
    with _Run(user, run_id, opportunity_id, program_id) as r:
        cfg = audit_service._config(r.definition)
        if not cfg.get("audit_source_workflow_id"):
            raise MCPToolError(
                "INVALID_SCHEMA",
                f"Workflow {r.definition.id} keeps no audit reviews (no config.audit_source_workflow_id).",
            )
        if int(cfg["audit_source_workflow_id"]) not in declared_reads.readable_definition_ids(r.definition):
            raise MCPToolError("PERMISSION_DENIED", "The workflow does not declare the report it follows.")
        source = AuditSource.objects.filter(workflow_id=int(r.definition.id)).first()
        run_opps = sorted(
            {int(o) for o in workflow_opportunity_ids(r.definition, getattr(r.run, "opportunity_id", None)) or []}
        )
        base = {"run_id": r.run.id, "workflow_id": r.definition.id, "page_url": r.page_url}
        if source is None:
            # Never opened: nothing stored yet. Reading does not create it (that is the page's first load).
            return {**base, "reviews": [], "note": "No reviews yet: the review page has not been opened."}
        payload = audit_service.world(source, auto_apply=False)  # never records a decision
        in_run = agent_view.reviews_in_run(payload, run_opps)
        by_id = {rv.get("id"): (rv, opps) for rv, opps in in_run}
        if asked:
            outside = sorted(i for i in asked if i not in by_id)
            if outside:
                raise MCPToolError(
                    "PERMISSION_DENIED",
                    f"Review{'' if len(outside) == 1 else 's'} {', '.join(map(str, outside))} "
                    f"{'is' if len(outside) == 1 else 'are'} not part of run {run_id}.",
                    {"reason": "outside_run", "outside": outside},
                )
            chosen = [by_id[i] for i in asked]
        else:
            chosen = in_run
        chosen = [(rv, opps) for rv, opps in chosen if agent_view.status_matches(rv.get("status") or "", status)]
        needed = sorted({o for _, opps in chosen for o in opps})
        allowed, known = accessible_opportunity_ids(user, needed, access_token=getattr(r.wda, "access_token", None))
        if not known:
            raise MCPToolError("UPSTREAM_ERROR", "Could not ask Connect which opportunities you may access.")
        missing = sorted(set(needed) - set(allowed))
        if missing:
            # A refusal, never a quietly shorter list: the caller must know something was withheld.
            raise MCPToolError(
                "PERMISSION_DENIED",
                f"You do not have access to opportunit{'y' if len(missing) == 1 else 'ies'} "
                f"{', '.join(map(str, missing))}, which "
                f"{'this review is' if len(chosen) == 1 else 'these reviews are'} about.",
                {"reason": "no_opportunity_access", "opportunity_ids": missing},
            )
        reviews = [agent_view.for_agent(rv, payload, opps) for rv, opps in chosen]
        _audit_review_read(user, r, [rv["id"] for rv in reviews], needed)
        return {
            **base,
            "page_scope": {"opportunity_ids": run_opps},
            "program_name": (payload.get("source") or {}).get("program_name"),
            "preview": bool(payload.get("preview")),
            "computed_at": payload.get("computed_at"),
            "reviews": reviews,
        }


def _audit_review_read(user, r: _Run, review_ids: list, opportunity_ids: list[int]) -> None:
    """One audit event per opportunity read, as data_query records its reads (labsdata/service.py)."""
    from connect_labs.audit_trail.models import Action
    from connect_labs.audit_trail.service import record

    meta = {
        "workflow_id": r.definition.id,
        "run_id": r.run.id,
        "review_ids": review_ids,
        "tool": "workflow_run_reviews",
    }
    for o in opportunity_ids or [None]:
        record(
            Action.LIST,
            resource_type="audit_review",
            resource_id=r.definition.id,
            opportunity_id=o,
            program_id=r.program_id,
            record_count=len(review_ids),
            metadata=meta,
            user=user,
        )


def _for_the_agent(out: dict, r: _Run) -> dict:
    """A click-only preview as the agent may see it: everything it shows, minus the token
    that would let the agent do it."""
    out.pop("confirm", None)
    out.pop("confirm_expires_in", None)
    out["sent_by"] = "click"
    out["page_url"] = r.page_url
    if out["needs"]:
        out["next"] = "Nothing has been done. Settle `needs`, then preview again."
    elif out["type"] in CLICK_TO_SEND_TYPES:
        out["next"] = "Nothing has been done. " + CHAT_AFTER_PREVIEW + " " + CLICK_TO_SEND + _picture_next(out)
    else:
        out["next"] = (
            "Nothing has been done. Reply in one short line saying what it will do; the card shows the "
            "rest. " + CLICK_TO_CONFIRM
        )
    return out


def _connect_ocs_url(page_url: str | None) -> str:
    """Labs' Open Chat Studio OAuth start, returning the person to the run page when it
    is done (the callback accepts only a relative ``next``) rather than to the overview."""
    from urllib.parse import urlencode

    path = "/labs/ocs/initiate/"
    if page_url and page_url.startswith("/"):
        path += "?" + urlencode({"next": page_url})
    return _absolute(path) or path


def _picture_next(out: dict) -> str:
    """One line on the picture the preview made: which chart, what Labs stripped, and
    how to change it -- for the agent, not to repeat in chat."""
    charts = [
        w["image"]["chart"]
        for w in out.get("workers") or []
        if isinstance(w.get("image"), dict) and w["image"].get("chart")
    ]
    if not charts:
        return ""
    kinds = sorted({c.get("type") for c in charts if c.get("type")})
    line = f" Picture: {', '.join(kinds)} (Labs' figures, Connect's theme, peers anonymous)."
    notes = [n for c in charts for n in c.get("notes") or []]
    if notes:
        line += " " + notes[0] + "."
    return (
        line
        + " To show something else, preview again with `arguments.picture` (workflow_run_context -> picture_types)."
    )


def _absolute(path: str | None) -> str | None:
    """A Labs path as a link a View can open (``ui/open-link`` takes https only)."""
    from django.conf import settings

    base = (getattr(settings, "LABS_PUBLIC_URL", "") or "").rstrip("/")
    if not path or not base or not path.startswith("/"):
        return None
    return base + path


def _inline_image(prompt: str | None, image: dict | None = None) -> dict | None:
    """The worker's picture as a ``data:`` URI, for a View: ``{"data_uri", "caption",
    "bytes"}`` (plus the chart's ``chart`` info, and its Labs ``url``), or None when there
    is none. The frozen chart the preview built (``image["chart"]["id"]``) -- the same one
    the worker's conversation links to; else the briefing's own figures."""
    import base64

    from connect_labs.workflow import coach_image

    chart_info = (image or {}).get("chart") if isinstance(image, dict) else None
    if chart_info and chart_info.get("id"):
        from connect_labs.workflow.coach_charts import chart as charts
        from connect_labs.workflow.coach_charts import store

        record = store.get(chart_info["id"])
        if record is None:
            return None
        png, caption = charts.png(record.chart), record.chart.get("caption") or ""
        card = record.chart.get("card")
        if isinstance(card, dict):
            # A case conversation opens with a CARD (card-html), not this picture: the
            # View shows that card, the same index.html the worker's phone draws.
            from connect_labs.workflow.coach_charts import case_card

            html = case_card.render_html(card)
            if len(html.encode()) <= VIEW_IMAGE_MAX_BYTES:
                card_html = html
            else:
                card_html = None
        else:
            card_html = None
    else:
        card_html = None
        payload = coach_image.payload_from_briefing(prompt or "")
        if payload is None:
            return None
        png, caption = coach_image.render_png(payload), coach_image.caption(payload)
    extra = {"chart": chart_info} if chart_info else {}
    if card_html:
        extra["card_html"] = card_html
    # The opaque-origin View cannot LOAD the Labs link (hence the data: URI), but it can
    # ask the host to open it in a new tab (ui/open-link) -- full size, where a signed-in
    # Labs user sees it. A narrow chat panel shrinks the inline copy too far to read.
    url = (image or {}).get("url") if isinstance(image, dict) else None
    if isinstance(url, str) and url.startswith("https://"):
        extra["url"] = url
    if len(png) > VIEW_IMAGE_MAX_BYTES:
        return {"omitted": f"too large to show inline ({len(png)} bytes)", "caption": caption, **extra}
    return {
        "data_uri": "data:image/png;base64," + base64.b64encode(png).decode("ascii"),
        "caption": caption,
        "bytes": len(png),
        **extra,
    }


def _view_text(out: dict) -> str:
    """The text content of a View preview: what it says, without the inline pictures
    (they are for the View) and without the viewer's confirm token."""
    import json

    def strip(worker):
        image = worker.get("image")
        if isinstance(image, dict) and image.get("data_uri"):
            shown = {"caption": image.get("caption"), "inline_png_bytes": image.get("bytes")}
            if image.get("card_html"):
                shown["card"] = "a case card (card-html), shown in the View"
            worker = {**worker, "image": {**shown, **({"chart": image["chart"]} if image.get("chart") else {})}}
        return worker

    shown = {k: v for k, v in out.items() if k not in ("confirm", "confirm_expires_in")}
    shown["workers"] = [strip(w) for w in out.get("workers") or []]
    return json.dumps(shown, default=str)


@register(
    name="workflow_run_action",
    description=(
        "Run one of the workflow's own actions (workflow_run_context -> actions), e.g. "
        "'Initiate AI coach' -- the same action its button runs, as the person you act for.\n\n"
        "PREVIEW FIRST. Without `confirm` you get a PREVIEW of exactly what would happen -- "
        "which workers, which bot, which text; nothing is done. If it lists `needs`, settle "
        "them and preview again: `bot` -- ask which of `bot_choices` to use, then preview with "
        "`bot`; `connect_ocs` -- the person must connect Open Chat Studio at `connect_url`.\n\n"
        "COACHING ('Initiate AI coach', type start_ocs_outreach) IS SENT BY THE PERSON'S CLICK, "
        "NEVER BY YOU. Its preview has no `confirm` (`sent_by: click`). In canopy the preview "
        "is shown to the person as a card with the picture, the briefing and the opening message, "
        "and the buttons Send to <worker>, Send to me (QA test) -- Dimagi staff, who type their "
        "own PersonalID username -- and Not yet. On the Labs run page the same send is its Start "
        "coaching button. So when the person wants to coach or start coaching someone, PREVIEW "
        "STRAIGHT AWAY -- the preview is what puts the card in front of them. "
        + CHAT_AFTER_PREVIEW
        + " Never ask them to confirm in "
        "chat, and never offer to send it yourself. Once they have sent it, "
        "workflow_action_status shows how it is going.\n"
        "Labs writes each worker's briefing from this run's grading (topics: the worker's "
        "off-target indicators, worst first) and always sends it to the workflow's own coach, "
        "with the fixed opening to the worker. To change what the coach is told, give text: a "
        "worker's own `prompt` for one worker, the top-level `prompt` for all. Labs keeps it "
        "inside the briefing as the programme team's note -- the coach, the picture and the "
        "opening stay -- so edit freely. `bot` cannot name another coach. "
        + PICTURE_GUIDE
        + " On a synthetic opportunity the "
        "preview's `arguments.bot` is Labs' sample stand-in (no message goes out) while `bot` "
        "names the coach a real run uses: that is expected, not a mismatch. A synthetic preview "
        "also has no `opening`, because no message goes to the worker; a QA send (Send to me) "
        "opens with Labs' fixed opening, which the card shows. The card explains all this: don't.\n\n"
        "OTHER ACTIONS (e.g. create_task) THROUGH CANOPY are the same: done by the person's click "
        "on the card (or the workflow's button on the Labs run page), never by you -- the preview "
        "has no `confirm` (`sent_by: click`); say in one line what it will do and that the card's "
        "button does it. Only on the person's OWN connection (their token or sign-in, not canopy) "
        "does the preview carry a single-use `confirm`: show the preview, get their explicit yes, "
        "then call again with the preview's `arguments` and its `confirm`; the action is queued and "
        "an execution id returned. Changing anything between the two calls invalidates the token.\n\n"
        "`arguments.workers[].key` are worker keys from workflow_run_indicators; an item's own "
        "`prompt` is how to address that worker's own red indicators.\n\n"
        "CASE COACHING (one case, one case state): give the worker's item `case: {id, case_state}` from "
        "workflow_run_cases -- no `prompt`; Labs writes the case briefing from the registry's case state "
        "and draws its picture. For a follow-up on a case coached before, add `case.earlier: {date, label, "
        "agreed}` as you read it from earlier runs. One worker per preview. On a synthetic opportunity the "
        "card offers only Send to me (QA test)."
    ),
    input_schema={
        "type": "object",
        "properties": {
            **_SCOPE,
            "action": {"type": "string", "description": "An action key the workflow offers."},
            "arguments": {"type": "object"},
            "confirm": {"type": "string", "description": "The token from this action's preview. Omit to preview."},
        },
        "required": ["run_id", "action", "arguments"],
        "additionalProperties": False,
    },
    is_write=True,
    # Rendered as the coaching View; callable by the View too, which is how its Send
    # commits (with the confirm only the View's own preview gets).
    meta=tool_meta(WORKFLOW_ACTION_PREVIEW_URI, "model", "app"),
)
def workflow_run_action(
    user,
    *,
    run_id: int,
    action: str,
    arguments: dict,
    opportunity_id=None,
    program_id=None,
    confirm: str | None = None,
) -> dict[str, Any]:
    from connect_labs.workflow.actions import ActionError, briefing_source, commit, preview

    from ..visit_access import caller_restricted

    with _Run(user, run_id, opportunity_id, program_id) as r:
        from connect_labs.labs import canopy_panel
        from connect_labs.workflow.agent_sharing import agent_config

        # A workflow that offers an agent that works with sensitive data (handles sensitive data
        # in canopy, or allowed sensitive data in labs) takes no agent actions, from any agent: its run page grants no
        # ``workflow:act``, and no other page's token may act on it either. A choice
        # that is not available now is treated the same way: fail closed.
        choice = agent_config(r.definition).agent
        chosen = canopy_panel.availability(choice, canopy_panel.NO_VISIT_DATA)
        if r.delegated and (not chosen.ok or chosen.read_only):
            why = (
                f"offers an agent that works with sensitive data ({chosen.slug})"
                if chosen.ok
                else f"offers an agent that is not available ({'; '.join(chosen.reasons)})"
            )
            raise MCPToolError(
                "PERMISSION_DENIED",
                f"This workflow {why}: its runs take no actions from an embedded agent. Its own buttons still work.",
            )
        # A coaching action briefs each worker from the run's grading, read in the
        # caller's own scope and restriction -- the same cells workflow_run_indicators returns.
        briefing = briefing_source(
            user,
            r.wda,
            r.run,
            r.definition,
            opportunity_id=opportunity_id,
            program_id=program_id,
            restricted=caller_restricted(),
        )
        try:
            from connect_labs.workflow.actions import find_action

            kind = find_action(r.definition, action)["type"]
            if confirm and r.delegated:
                from .. import execution

                # Through canopy every action is the person's click: the commit is the
                # card's (the View's) own call, on canopy's signed word that it is their
                # View -- never the agent's, whatever token it holds.
                if not execution.is_persons_view():
                    raise MCPToolError(
                        "PERMISSION_DENIED",
                        "Through canopy, a workflow action is done only by the person's click on the "
                        "card (or the workflow's button on the Labs run page). " + CLICK_TO_CONFIRM,
                        {"reason": "click_only"},
                    )
            if not confirm:
                from connect_labs.workflow.actions import INCLUDE_IMAGE

                if kind in CLICK_TO_SEND_TYPES and isinstance(arguments, dict):
                    # The card always sends a picture (workflow_action_preview_view): the
                    # agent's preview pictures the same, so it can say what is shown.
                    arguments = {**arguments, INCLUDE_IMAGE: True}
                out = preview(
                    user,
                    wda=r.wda,
                    run=r.run,
                    definition=r.definition,
                    key=action,
                    arguments=arguments,
                    briefing=briefing,
                    restricted=caller_restricted(),
                )
                if click_only(out["type"], r.delegated):
                    return _for_the_agent(out, r)
                out["next"] = (
                    "Nothing has been done. Settle `needs`, then preview again."
                    if out["needs"]
                    else "Nothing has been done. Show this to the person; on their yes, call again with "
                    "these `arguments` and `confirm`."
                )
                return out
            execution = commit(
                user,
                wda=r.wda,
                run=r.run,
                definition=r.definition,
                key=action,
                arguments=arguments,
                confirm=confirm,
                via="canopy" if r.delegated else "mcp",
                actor=_caller_actor(),
                briefing=briefing,
                restricted=caller_restricted(),
            )
        except ActionError as e:
            raise _action_error(e) from e
        return {
            "execution": execution.as_dict(),
            "page_url": r.page_url,
            "next": "Queued. Follow it with workflow_action_status.",
        }


@register(
    name="workflow_action_preview_view",
    description=(
        "For the coaching View only (MCP Apps, app-only): the preview of a workflow action as "
        "the person LOOKING AT the View, with each worker's picture inline as a data: URI and "
        "that person's own single-use `confirm`, which the View's Send hands to "
        "workflow_run_action. `deliver_to` (Dimagi staff only, one worker) previews a QA send "
        "to that PersonalID username instead of the worker. Hosts hide this tool from the agent; "
        "through canopy labs runs it only with canopy's Canopy-View statement that the call is "
        "the person's own View."
    ),
    input_schema={
        "type": "object",
        "properties": {
            **_SCOPE,
            "action": {"type": "string", "description": "An action key the workflow offers."},
            "arguments": {"type": "object"},
            "deliver_to": {
                "type": "string",
                "maxLength": 150,
                "description": "QA only, Dimagi staff only: a PersonalID username to send to "
                "instead of the worker, or \"me\" for the viewer's own as Labs keeps it (the preview's "
                "`my_personalid`). Empty clears it.",
            },
        },
        "required": ["run_id", "action", "arguments"],
        "additionalProperties": False,
    },
    meta=tool_meta(WORKFLOW_ACTION_PREVIEW_URI, "app"),
    text=_view_text,
)
def workflow_action_preview_view(
    user,
    *,
    run_id: int,
    action: str,
    arguments: dict,
    opportunity_id=None,
    program_id=None,
    deliver_to: str | None = None,
) -> dict[str, Any]:
    from connect_labs.workflow.actions import DELIVER_TO, INCLUDE_IMAGE, ActionError, briefing_source, preview
    from connect_labs.workflow.models import WorkflowActionExecution

    from ..visit_access import caller_restricted

    if not isinstance(arguments, dict):
        raise MCPToolError("INVALID_SCHEMA", "`arguments` must be an object.")
    args = dict(arguments)
    if deliver_to is not None:
        if deliver_to.strip():
            args[DELIVER_TO] = deliver_to.strip()
        else:
            args.pop(DELIVER_TO, None)
    with _Run(user, run_id, opportunity_id, program_id) as r:
        briefing = briefing_source(
            user,
            r.wda,
            r.run,
            r.definition,
            opportunity_id=opportunity_id,
            program_id=program_id,
            restricted=caller_restricted(),
        )
        try:
            from connect_labs.workflow.actions import find_action

            kind = find_action(r.definition, action)["type"]
            if kind in CLICK_TO_SEND_TYPES and not r.delegated and not args.get(DELIVER_TO):
                # Hosts hide this tool from the agent, but a client on a person's own token
                # (an agent's direct MCP connection) can name it anyway. Off canopy it may only
                # preview a QA send: reaching a WORKER takes a click, on canopy's card or the
                # Labs page's own button.
                raise MCPToolError(
                    "PERMISSION_DENIED",
                    "A coaching conversation reaches a worker only by a person's click: the Send "
                    "button on canopy's card, or Start coaching on the Labs page. Off canopy, this "
                    "tool previews a QA send only (`deliver_to`).",
                )
            if kind in CLICK_TO_SEND_TYPES:
                # What the View shows is what is sent: the picture goes with the conversation.
                args[INCLUDE_IMAGE] = True
            out = preview(
                user,
                wda=r.wda,
                run=r.run,
                definition=r.definition,
                key=action,
                arguments=args,
                briefing=briefing,
                restricted=caller_restricted(),
            )
        except ActionError as e:
            raise _action_error(e) from e
        clicked = click_only(out["type"], r.delegated)
        if not clicked:
            # On a person's own connection the agent confirms a non-coaching action with
            # them in chat, so the View gets no token for it. Through canopy every action
            # is the person's click, and this View is where they make it.
            out.pop("confirm", None)
            out.pop("confirm_expires_in", None)
        out["sent_by"] = "click" if clicked else "agent"
        for i, worker in enumerate(out["workers"]):
            linked = worker.pop("image", None)  # the Labs link: the View can only open it, not load it
            if out["type"] in CLICK_TO_SEND_TYPES and i < VIEW_IMAGE_WORKERS:
                image = _inline_image(worker.get("prompt"), linked)
                if image is not None:
                    worker["image"] = image
        out["page_url"] = _absolute(r.page_url) or r.page_url
        if out["type"] in CLICK_TO_SEND_TYPES:
            # Every coaching send runs on the sender's own OCS connection -- on synthetic
            # data too, for a test send -- so the View checks it FIRST and asks for it
            # before showing anything else.
            from connect_labs.workflow.actions import ocs_connected

            out["ocs"] = {
                "connected": ocs_connected(user),
                "connect_url": _connect_ocs_url(r.page_url),
            }
        if out.get("connect_url"):
            out["connect_url"] = _connect_ocs_url(r.page_url)
        out["executions"] = [
            e.as_dict()
            for e in WorkflowActionExecution.objects.filter(user=user, run_id=r.run.id, action_key=action)[:5]
        ]
        return out


@register(
    name="workflow_action_status",
    description=(
        "How an action run is going: status (queued, running, completed, "
        "completed_with_errors, failed), progress, and per-worker results (task_id, "
        "session_id, or error). Give execution_id, or none for your recent runs on this run. "
        "Dimagi staff see every person's runs on this run, each with `by` (who ran it), so a "
        "send someone else made can be debugged."
    ),
    input_schema={
        "type": "object",
        "properties": {**_SCOPE, "execution_id": {"type": "integer"}},
        "required": ["run_id"],
        "additionalProperties": False,
    },
)
def workflow_action_status(
    user, *, run_id: int, opportunity_id=None, program_id=None, execution_id: int | None = None
) -> dict[str, Any]:
    from connect_labs.workflow.models import WorkflowActionExecution

    with _Run(user, run_id, opportunity_id, program_id) as r:
        from connect_labs.utils.dimagi_user import is_dimagi_user

        from ..visit_access import caller_restricted

        # Dimagi staff (people, and ACE as the support agent) see everyone's runs on a run
        # they can open, to debug a send another person made (2026-10-09: ACE could not
        # see the owner's execution 13). Everyone else sees only their own.
        staff = is_dimagi_user(user)
        qs = WorkflowActionExecution.objects.filter(run_id=r.run.id)
        if not staff:
            qs = qs.filter(user=user)
        if caller_restricted():
            # Labs-local and production run ids are separate sequences and overlap, so
            # without visit access an execution must also match the run's own
            # opportunity/program (what actions.py records), or a real run's
            # executions -- worker keys, statuses, errors -- could come back.
            qs = qs.filter(opportunity_id=r.run.opportunity_id, program_id=getattr(r.run, "program_id", None))
        if execution_id is not None:
            qs = qs.filter(pk=execution_id)
        executions = []
        for e in qs.select_related("user")[:20]:
            row = e.as_dict()
            if staff:
                row["by"] = getattr(e.user, "email", "") or getattr(e.user, "username", "")
            executions.append(row)
        return {"run_id": r.run.id, "executions": executions}
