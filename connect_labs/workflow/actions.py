"""Workflow actions: things a workflow lets you DO, defined once, run from anywhere.

A workflow declares its actions on its definition — per instance with
``workflow_update_definition``; a template may declare a default its instances
inherit on read, like every config key:

    "config": {
        "actions": [
            {
                "key": "initiate_ai_coach",          # the workflow's name for it
                "type": "start_ocs_outreach",        # which framework action it is
                "label": "Initiate AI coach",        # what its button says
                "defaults": {"bot": "<OCS bot id>", "prompt": "..."},
            }
        ]
    }

Every door runs the same code path, as the person it runs for, recorded the same way
(``WorkflowActionExecution``):

* a BUTTON on the report — render code calls ``actions.runAction(key, {workers})``;
  the runner shows the preview and the person confirms it;
* the labs MCP — ``workflow_run_action``, for a person's own agent, or for canopy
  acting as the visitor on a page that shares its run (``agent_sharing.py``).

**Preview, then commit.** Running an action is two calls. The first returns exactly
what would happen — which workers, which bot, which text — and a single-use
``confirm`` token bound to the person, the run, the action and those resolved
arguments. The second must carry that token. A caller therefore cannot act without
first producing the preview, and anything that changes between the two (a worker
added, a different prompt) invalidates it. An agent is told to show the preview to
the person and get their yes in between; the page does that with its own dialog.

**A page's actions** (a page is a workflow with no runs, ``page_mode.py``) run the
same way, within the page's SCOPE instead of a run (``PageScope``): the workers they
may name are those of the opportunities the page covers (its own, and those under
its owner the viewer can see), the confirm token is bound to the page and scope, the
execution records ``page_scope`` with no ``run_id``, and the tasks it files are
attached to no run. What only a run has is refused rather than faked: a coaching
briefing, picture or case conversation is read from a run's grading.

**Execution is in the background** (``tasks.execute_workflow_action``), so neither
a page request nor an MCP call holds on to thirty OCS round trips. That works
because the person's Connect token (``UserConnectToken``) and OCS token
(``UserOCSToken``) are both stored server-side; nothing needs their browser.

Action TYPES are framework code (``ACTION_TYPES``), not render code: a type is a
server-side executor with an argument schema. A new one is a class here.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import re
import secrets
from dataclasses import dataclass, field
from typing import Any

from django.core import signing
from django.core.cache import cache

logger = logging.getLogger(__name__)

#: How long a preview's confirm token is good for. Long enough for a person to read
#: a list and answer; short enough that "yes" still refers to what they saw.
CONFIRM_MAX_AGE_SECONDS = 15 * 60
_CONFIRM_SALT = "connect_labs.workflow.actions.confirm"

#: The widest selection one action run may name. A preview is confirmed as one
#: decision, and a person cannot meaningfully review a longer list.
MAX_WORKERS = 200


@dataclass(frozen=True)
class PageScope:
    """What a page's action acts within, in place of a run (a page has none).

    Duck-typed against the run the rest of this module reads (``id``,
    ``opportunity_id``, ``program_id``, ``period_end``, ``is_completed``), so preview,
    commit and execution are one code path. ``opportunity_ids`` are the opportunities
    the page's actions may reach, decided by the server (``action_views``), never by
    the caller.
    """

    definition_id: int
    scope_type: str
    scope_key: str
    opportunity_ids: tuple = ()
    opportunity_id: int | None = None
    program_id: int | None = None

    #: A page has no run.
    id = None
    period_end = None
    is_completed = False
    snapshot = None

    @property
    def label(self) -> str:
        return f"{self.scope_type}:{self.scope_key}"

    @property
    def subject(self) -> str:
        """What a confirm token is bound to, in place of a run id."""
        return f"page:{self.definition_id}:{self.label}"


def is_page_scope(subject) -> bool:
    return isinstance(subject, PageScope)


class ActionError(ValueError):
    """An action that cannot run as asked. ``code`` is stable; the message is for a person."""

    def __init__(self, code: str, message: str):
        self.code = code
        #: Written for the person or agent that asked; safe to show them.
        self.public_message = message
        super().__init__(message)


# ---------------------------------------------------------------------------
# Action types
# ---------------------------------------------------------------------------


def _workers_schema(item_properties: dict) -> dict:
    return {
        "type": "array",
        "minItems": 1,
        "maxItems": MAX_WORKERS,
        "description": "Workers by key ('<opportunity_id>::<username>'); an item may carry its own text.",
        "items": {
            "type": "object",
            "properties": {"key": {"type": "string"}, **item_properties},
            "required": ["key"],
            "additionalProperties": False,
        },
    }


_PRIORITY = {"type": "string", "enum": ["low", "medium", "high"]}

#: What a coaching preview on synthetic data says happens instead of a conversation.
SYNTHETIC_NOTE = (
    "Synthetic data: no message is sent; the task gets a sample conversation. "
    "To send a real test conversation to yourself, use Send to me: your PersonalID username, which Labs remembers."
)

#: What a preview calls the coach when it cannot name the bot without asking OCS.
UNNAMED_BOT = "the programme's coach"

#: Bot names seen on a real preview, so a synthetic one (which never asks OCS) can
#: name the same bot rather than show its id.
_BOT_NAME_CACHE_KEY = "workflow_action_bot_name:{}"
_BOT_NAME_TTL = 7 * 24 * 3600

#: The QA-redirect argument of ``start_ocs_outreach``: a staff member's own ConnectID
#: username, to receive a worker's conversation instead of the worker.
DELIVER_TO = "deliver_to"

#: The opt-in argument of ``start_ocs_outreach``: give each briefed worker's session a
#: picture of their own figures (``coach_image.py``) as ``coach_image_url`` and
#: ``coach_image_caption``.
INCLUDE_IMAGE = "include_image"

#: What that picture shows (``coach_charts``): ``{type, params}`` or ``{type: custom,
#: spec}``, top-level for every worker or on one worker's item. Implies ``include_image``.
PICTURE = "picture"

#: A worker item's CASE (``case_briefing.py``): coach the worker about one case --
#: ``{id, case_state?, earlier?}`` -- instead of their indicators. Labs reads the case's
#: CASE STATE as of the run (registry data, ``semantic/case_states.py``), writes the case
#: briefing and draws the case state's picture.
CASE = "case"

#: Who a case card names when the case carries no number of its own: ``{label,
#: number}``, usually set as the coaching action's default in the workflow's config
#: (``coach_charts/case_card.py``). Only a case conversation reads it.
SUPERVISOR = "supervisor_contact"

#: ``start_ocs_outreach``: a worker's OPEN Connect tasks of a kind (relearn) as a briefing
#: topic, read from Connect when the briefing is written. Declared on the workflow's action
#: (``defaults``): ``{name_contains, label?, order?}``.
OPEN_TASKS_TOPIC = "open_tasks_topic"

#: Server-owned: the frozen chart each worker's preview showed, ``{worker key: chart
#: id}`` (``coach_charts/store.py``). Labs writes it; a caller's own is only ever a
#: reference back to a chart this person previewed, re-checked before it is used.
CHARTS = "charts"


@dataclass(frozen=True)
class WorkerContext:
    """What one worker's execution has to work with."""

    execution: Any  # WorkflowActionExecution
    item: dict  # this worker's entry in the arguments: {"key", ...its own text}
    prior: dict  # what an earlier attempt recorded for this worker, if any
    opportunity_id: int
    username: str
    tasks: Any  # TaskDataAccess scoped to the worker's opportunity, as the person
    ocs: Any  # OCSDataAccess as the person, or None when the type needs none
    #: What to record for this worker. An executor writes into it as it goes, so a
    #: worker that fails part-way still records what was done (a task it made).
    record: dict = field(default_factory=dict)

    @property
    def arguments(self) -> dict:
        return self.execution.arguments


@dataclass(frozen=True)
class ActionType:
    """A kind of action the framework can run: what it takes and what it does.

    ``execute`` does ONE worker, writing what to record for them into
    ``ctx.record`` (``task_id``, ``session_id``, ...); raising marks that worker
    failed -- keeping what it had recorded -- and the rest carry on.
    Resolved from a workflow's declaration by ``type`` -- ``ACTION_TYPES[type]`` --
    in ``declared_actions`` (to describe it) and ``execute`` (to run it).
    """

    type: str
    default_label: str
    description: str
    parameters: dict
    execute: Any  # Callable[[WorkerContext], None]
    uses_ocs: bool = False


def _follow_up_task(ctx: WorkerContext):
    """The worker's follow-up task on this run -- the one an earlier attempt made,
    if it made one, so a retry never files a second."""
    args = ctx.arguments
    task = ctx.tasks.get_task(ctx.prior["task_id"]) if ctx.prior.get("task_id") else None
    if task is None:
        task = ctx.tasks.create_task(
            username=ctx.username,
            opportunity_id=ctx.opportunity_id,
            priority=args.get("priority") or "medium",
            title=ctx.item.get("title") or args.get("title") or "Follow-up",
            description=ctx.item.get("description")
            or args.get("description")
            or ctx.item.get("prompt")
            or args.get("prompt")
            or "",
            creator_name=ctx.execution.user.get_display_name(),
            workflow_run_id=ctx.execution.run_id,
        )
    ctx.record["task_id"] = task.id
    return task


def _execute_create_task(ctx: WorkerContext) -> None:
    _follow_up_task(ctx)


#: What a ``create_audit`` preview says when nothing will be created (``dry_run``: an audit
#: review page still in test mode, for one).
AUDIT_TEST_NOTE = (
    "Test mode: nothing will be created. This shows the audit that would be made; it is made for real "
    "once the page leaves test mode."
)


def _execute_create_audit(ctx: WorkerContext) -> None:
    """One worker's image audit, made from a saved audit setup (``connect_labs/audit/setups.py``):
    one session per opportunity, created as the person, linked to this run. A retry that already
    made the audit, or recorded a dry run, makes nothing more."""
    from connect_labs.audit import setups as audit_setups
    from connect_labs.audit.tasks import run_audit_creation
    from connect_labs.labs.connect_tokens import get_valid_access_token

    if ctx.prior.get("sessions") is not None or ctx.prior.get("dry_run"):
        ctx.record.update(ctx.prior)
        return
    args = ctx.arguments
    setup = audit_setups.get(args.get("setup"))
    if setup is None:
        raise ValueError("the audit setup no longer exists")
    opps = [int(o) for o in (ctx.item.get("opportunities") or [ctx.opportunity_id])]
    ctx.record.update({"setup": setup.pk, "setup_name": setup.name, "opportunities": opps})
    if args.get("dry_run"):
        ctx.record["dry_run"] = True
        return
    user = ctx.execution.user
    kwargs = audit_setups.run_kwargs(
        setup,
        access_token=get_valid_access_token(user),
        creator_username=user.username,
        worker_username=ctx.username,
        opportunity_ids=opps,
        title=ctx.item.get("title") or args.get("title") or f"{setup.name}: {ctx.username}",
        workflow_run_id=ctx.execution.run_id,
    )
    eager = run_audit_creation.apply(kwargs=kwargs)
    if isinstance(eager.result, Exception):
        raise RuntimeError(f"the audit could not be created ({type(eager.result).__name__})")
    result = eager.result if isinstance(eager.result, dict) else {}
    if not result.get("success"):
        raise RuntimeError(result.get("error") or "the audit could not be created")
    ctx.record["sessions"] = [
        {k: sess.get(k) for k in ("id", "title", "visits", "images", "opportunity_id") if sess.get(k) is not None}
        for sess in result.get("sessions") or []
    ]


def _execute_ocs_outreach(ctx: WorkerContext) -> None:
    from connect_labs.tasks.ai_sessions import start_ai_session

    is_new = not ctx.prior.get("task_id")
    task = _follow_up_task(ctx)
    indicators = ctx.item.get("indicators")
    deliver_to = ctx.arguments.get(DELIVER_TO)
    case_record = _case_record(ctx.item, deliver_to)
    if is_new and (indicators or case_record):
        # The coaching-progress DENOMINATOR (workflow/views.py `_coaching_indicators`):
        # written once, at creation, and never by the chatbot. A case conversation
        # also records WHICH case and case state it was about -- what an agent reads to
        # plan the next one (Labs keeps no coaching history of its own).
        extra = {"coaching_indicators": list(indicators)} if indicators else {}
        if case_record:
            extra["case_coaching"] = case_record
        task.data = {**(task.data or {}), **extra}
        ctx.tasks.save_task(task)
    prompt_text = ctx.item.get("prompt") or ctx.arguments.get("prompt") or ""
    started = start_ai_session(
        ctx.execution.user,
        ctx.tasks,
        task,
        ocs=ctx.ocs,
        # A QA redirect (`deliver_to`): the task is still the worker's, but the
        # conversation goes to a staff member's own Connect app.
        identifier=deliver_to or ctx.username,
        on_behalf_of=ctx.username if deliver_to else None,
        experiment=ctx.arguments["bot"],
        prompt_text=prompt_text,
        start_new_session=True,
        coach_image=_image_for(ctx.arguments, prompt_text, ctx.opportunity_id, ctx.item["key"]),
    )
    ctx.record["session_id"] = started.get("session_id")


def _execute_start_playbook(ctx: WorkerContext) -> None:
    """Open a Messaging thread with this worker under the program's playbook (``connect_labs/messaging``).

    The person's confirm of this action's preview is the approval the thread records.
    """
    from connect_labs.labs.access.scopes import Caller
    from connect_labs.labs.connect_tokens import get_valid_access_token
    from connect_labs.messaging import router

    if ctx.prior.get("thread_id"):
        # An earlier attempt opened it: a retry never starts a second conversation.
        ctx.record["thread_id"] = ctx.prior["thread_id"]
        return
    user = ctx.execution.user
    thread = router.start_confirmed(
        Caller(user=user, access_token=get_valid_access_token(user)),
        program_id=ctx.arguments["program_id"],
        playbook_key=ctx.arguments["playbook"],
        username=ctx.username,
        opportunity_id=ctx.opportunity_id,
        context=ctx.arguments.get("context") or {},
        via=f"workflow_action:{ctx.execution.pk}",
    )
    ctx.record["thread_id"] = thread.pk


def _execute_connect_task(ctx: WorkerContext) -> None:
    """Assign one Connect task (relearn, OCS) to the worker, in Connect, as the person
    (``connect_tasks.assign_task``). A retry that already assigned it assigns nothing
    more; a task Connect says is already assigned counts as done."""
    from connect_labs.labs.connect_tokens import get_valid_access_token
    from connect_labs.workflow import connect_tasks

    if ctx.prior.get("connect_task_id") or ctx.prior.get("already_assigned"):
        ctx.record.update(ctx.prior)
        return
    args = ctx.arguments
    ctx.record.update({"task_type_id": args["task_type_id"], "due_date": args["due_date"]})
    try:
        task = connect_tasks.assign_task(
            get_valid_access_token(ctx.execution.user),
            ctx.opportunity_id,
            username=ctx.username,
            task_type_id=args["task_type_id"],
            due_date=args["due_date"],
        )
    except connect_tasks.ConnectTaskError as e:
        if e.status_code == 409:
            ctx.record["already_assigned"] = True
            return
        raise
    ctx.record["connect_task_id"] = task.get("assigned_task_id") or task.get("id")


#: ``send_push_notification``: Connect's UUID for each opportunity it may message,
#: ``{"<opportunity id>": "<uuid>"}``. Set on the workflow's declaration only: Connect's
#: API names an opportunity by UUID, and Labs knows it by its number.
OPPORTUNITY_UUIDS = "opportunity_uuids"

#: What a push preview says when every worker is on synthetic data.
SYNTHETIC_PUSH_NOTE = "Synthetic data: no notification is sent."

#: How long one worker's send in one execution stays claimed: well past any redelivery.
PUSH_CLAIM_SECONDS = 7 * 24 * 60 * 60


def _execute_push_notification(ctx: WorkerContext) -> None:
    """Send one Connect push notification to the worker, as the person
    (``connect_messages.send_push_notification``). A retry sends nothing to a worker whose
    earlier attempt was sent, or may have been: a second copy cannot be taken back."""
    from django.core.cache import cache

    from connect_labs.labs.connect_tokens import get_valid_access_token
    from connect_labs.labs.synthetic.registry import get_synthetic_opp
    from connect_labs.workflow import connect_messages

    if ctx.prior.get("sent") or ctx.prior.get("synthetic"):
        ctx.record.update({k: v for k, v in ctx.prior.items() if k not in ("status", "error", "at")})
        return
    if ctx.prior.get("maybe_sent"):
        ctx.record["maybe_sent"] = True
        raise connect_messages.ConnectMessageError(connect_messages.MAYBE_SENT, maybe_sent=True)
    args = ctx.arguments
    ctx.record.update({"message_title": args["message_title"], "message": args["message"]})
    if get_synthetic_opp(ctx.opportunity_id) is not None:
        ctx.record["synthetic"] = True
        return
    token = get_valid_access_token(ctx.execution.user)
    # Two deliveries of one execution can overlap, each with its own copy of the results, so
    # the right to send is claimed atomically. None means the cache is down: without a claim
    # a second copy could go out, so nothing is sent and the person can try again.
    claim = f"workflow-push:{ctx.execution.pk}:{ctx.item['key']}"
    claimed = cache.add(claim, "sending", PUSH_CLAIM_SECONDS)
    if claimed is None:
        raise connect_messages.ConnectMessageError("Labs could not start the send, so nothing was sent. Try again.")
    if not claimed:
        if cache.get(claim) == "sent":
            ctx.record["sent"] = True
            return
        ctx.record["maybe_sent"] = True
        raise connect_messages.ConnectMessageError(connect_messages.MAYBE_SENT, maybe_sent=True)
    # Saved BEFORE the request: if this process dies before the result is saved, a redelivered
    # task finds the marker and does not send a second copy. The real result replaces it.
    execution = ctx.execution
    execution.results = {
        **(execution.results or {}),
        ctx.item["key"]: {**ctx.record, "maybe_sent": True, "status": "sending"},
    }
    execution.save(update_fields=["results"])
    try:
        connect_messages.send_push_notification(
            token,
            args[OPPORTUNITY_UUIDS][str(ctx.opportunity_id)],
            usernames=[ctx.username],
            title=args["message_title"],
            body=args["message"],
        )
    except connect_messages.ConnectMessageError as e:
        if e.maybe_sent:
            ctx.record["maybe_sent"] = True
        else:
            cache.delete(claim)  # nothing was sent, so a retry may send
        raise
    cache.set(claim, "sent", PUSH_CLAIM_SECONDS)
    ctx.record["sent"] = True


def _case_record(item: dict, deliver_to: str | None) -> dict | None:
    """What a case conversation's task records about its case, or None for a worker one."""
    import datetime as dt

    from connect_labs.workflow import case_briefing

    case = item.get(CASE)
    if not isinstance(case, dict) or not case.get("id"):
        return None
    summary = case_briefing.case_briefing_summary(item.get("prompt") or "")
    return {
        "case_id": case["id"],
        "case_name": summary.get("case") or case["id"],
        "case_state": summary.get("case_state") or case.get("case_state"),
        "coached_on": dt.date.today().isoformat(),
        # A QA send is a test of the bot, not coaching the worker had.
        "qa_test": bool(deliver_to),
    }


def _image_for(arguments: dict, prompt: str | None, opportunity_id: int | None = None, worker_key=None) -> dict | None:
    """The picture to attach to one worker's conversation: ``{"url", "caption"}`` when
    the action asked for pictures and the worker's text is a Labs briefing, else None.

    The frozen chart the preview showed for this worker (``arguments["charts"]``) when
    there is one -- what the person approved, not drawn again from the run. An
    execution queued before charts existed has none, and gets the briefing's own
    figures as before. A worker given their own prompt gets no picture."""
    from connect_labs.workflow import coach_image

    if not arguments.get(INCLUDE_IMAGE):
        return None
    chart_id = (arguments.get(CHARTS) or {}).get(worker_key) if worker_key else None
    if chart_id:
        from connect_labs.workflow.coach_charts import store

        record = store.get(chart_id)
        return coach_image.chart_attachment(record, opportunity_id) if record is not None else None
    return coach_image.attachment(prompt or "", opportunity_id)


def _case_schema() -> dict:
    return {
        "type": "object",
        "description": (
            "Coach this worker about ONE case instead of their indicators: `id` is the case's entity id "
            "(workflow_run_cases). Labs reads the case's CASE STATE as of the run (the registry's case-state "
            "properties), writes the case briefing and draws the case state's picture. `case_state` (a case "
            "state property name) must be one the case is in; omit it for its most urgent. `earlier` -- a "
            "follow-up on a case coached before, as you read it from earlier runs: {date (YYYY-MM-DD), label "
            "(or case state name), agreed}. `learn` -- the checklist on the case CARD the worker ticks, written "
            "by you from the opportunity's Learn app (read it with learn_content, searching for the case "
            "state's topic): what the Learn app teaches for this, in its own words, plain and short, nothing "
            "it does not say; where the Learn app is silent on this case state, keep to the case state's own "
            "coach next_steps. {source (optional: the Learn form it comes from, "
            "when it all does), title, items: [{text, detail}], up to 8}. Without it the card shows the "
            "registry's checklist."
        ),
        "properties": {
            "id": {"type": "string", "minLength": 1, "maxLength": 100},
            "case_state": {"type": "string", "pattern": "^[A-Za-z_][A-Za-z0-9_]{0,99}$"},
            "earlier": {
                "type": "object",
                "properties": {
                    "date": {"type": "string", "pattern": "^\\d{4}-\\d{2}-\\d{2}"},
                    "label": {"type": "string", "maxLength": 200},
                    "agreed": {"type": "string", "maxLength": 300},
                },
                "required": ["date", "label"],
                "additionalProperties": False,
            },
            "learn": {
                "type": "object",
                "properties": {
                    "source": {"type": "string", "minLength": 1, "maxLength": 120},
                    "title": {"type": "string", "maxLength": 60},
                    "items": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 8,
                        "items": {
                            "type": "object",
                            "properties": {
                                "text": {"type": "string", "minLength": 1, "maxLength": 80},
                                "detail": {"type": "string", "maxLength": 200},
                            },
                            "required": ["text"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["items"],
                "additionalProperties": False,
            },
        },
        "required": ["id"],
        "additionalProperties": False,
    }


def _picture_schema() -> dict:
    from connect_labs.workflow.coach_charts.chart import PICTURE_SCHEMA

    return PICTURE_SCHEMA


ACTION_TYPES: dict[str, ActionType] = {
    t.type: t
    for t in (
        ActionType(
            type="create_task",
            default_label="Create follow-up task",
            description=(
                "One follow-up task per worker, attached to this run, created as the person the "
                "action runs for. `title`/`description` apply to every worker unless an item has its own."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "workers": _workers_schema(
                        {"title": {"type": "string", "maxLength": 200}, "description": {"type": "string"}}
                    ),
                    "title": {"type": "string", "maxLength": 200},
                    "description": {"type": "string"},
                    "priority": _PRIORITY,
                },
                "required": ["workers"],
                "additionalProperties": False,
            },
            execute=_execute_create_task,
        ),
        ActionType(
            type="start_ocs_outreach",
            default_label="Initiate AI coach",
            description=(
                "For each worker, a follow-up task attached to this run and an Open Chat Studio "
                "conversation with them, `prompt` being the bot's instructions (an item's own `prompt` "
                "wins -- use it to name that worker's own red indicators; its `indicators` lists the "
                "indicator keys the conversation covers, recorded on the task as the coaching-progress "
                "denominator). `bot` is an OCS bot id; without one, the preview lists the bots the "
                "person can use. On synthetic opportunities no message is sent: each task gets a "
                "sample coaching conversation. `deliver_to` (Dimagi staff only, one worker at a time) "
                "is a QA redirect: the conversation goes to that ConnectID username instead of the "
                "worker -- on a synthetic opportunity too, where it is then a real OCS conversation. "
                "`include_image` (default false) also gives each worker whose briefing Labs writes a "
                "picture of their own figures, linked from the session state; `picture` says what it "
                "shows -- a chart type and params, or a custom Vega-Lite spec reading Labs' datasets "
                "(see coach_charts) -- and implies `include_image`. Labs supplies every number. An item's "
                "`case` coaches that worker about one case instead (case_briefing.py): Labs writes the case "
                "briefing from the case's case state as of the run and draws its picture."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "workers": _workers_schema(
                        {
                            "prompt": {"type": "string", "maxLength": 4000},
                            "title": {"type": "string", "maxLength": 200},
                            "indicators": {
                                "type": "array",
                                "maxItems": 50,
                                "items": {"type": "string", "minLength": 1, "maxLength": 100},
                                "description": (
                                    "Indicator keys (e.g. 'SF_P1') this worker is coached on, worst first. On an "
                                    "indicator report, when Labs writes the briefing, it covers exactly these "
                                    "(whatever their band) instead of everything red or yellow."
                                ),
                            },
                            PICTURE: _picture_schema(),
                            CASE: _case_schema(),
                        }
                    ),
                    "prompt": {"type": "string", "maxLength": 4000},
                    "title": {"type": "string", "maxLength": 200},
                    "bot": {"type": "string"},
                    "priority": _PRIORITY,
                    INCLUDE_IMAGE: {
                        "type": "boolean",
                        "description": (
                            "Attach a picture of each briefed worker's own figures to their conversation "
                            "(`picture`, default topic_bars). Only workers whose briefing Labs writes get one."
                        ),
                    },
                    PICTURE: _picture_schema(),
                    OPEN_TASKS_TOPIC: {
                        "type": "object",
                        "description": (
                            "Raise each worker's OPEN Connect tasks whose type name contains `name_contains` "
                            "(e.g. 'relearn') as one briefing topic, read from Connect as the briefing is "
                            "written: `label` names the topic, `order` places it among the registry's coach "
                            "topics (meta.coach.order; default last). A worker with an open one is always "
                            "briefed, and the topic is never dropped to fit. Declare it on the workflow's action."
                        ),
                        "properties": {
                            "name_contains": {"type": "string", "minLength": 1, "maxLength": 100},
                            "label": {"type": "string", "minLength": 1, "maxLength": 100},
                            "order": {"type": "number"},
                        },
                        "required": ["name_contains"],
                        "additionalProperties": False,
                    },
                    SUPERVISOR: {
                        "type": "object",
                        "description": (
                            "Who a case card says to call when the case has no number of its own "
                            "(the registry's case_call): {label, number}, e.g. the worker's supervisor."
                        ),
                        "properties": {
                            "label": {"type": "string", "minLength": 1, "maxLength": 60},
                            "number": {"type": "string", "pattern": "^\\+?[0-9][0-9 ()\\-]{5,22}$"},
                        },
                        "required": ["number"],
                        "additionalProperties": False,
                    },
                    DELIVER_TO: {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 150,
                        "description": (
                            "QA only, Dimagi staff only: a ConnectID username to deliver the conversation "
                            'to instead of the worker, or "me" for the sender\'s own PersonalID username as '
                            "Labs keeps it (remembered from their last test send). One worker at a time."
                        ),
                    },
                },
                "required": ["workers"],
                "additionalProperties": False,
            },
            execute=_execute_ocs_outreach,
            uses_ocs=True,
        ),
        ActionType(
            type="start_playbook",
            default_label="Message in the Connect app",
            description=(
                "For each worker, a conversation in their Connect app (labs Messaging, PersonalID) under one of "
                "the program's messaging playbooks: `playbook` is its key, `program_id` the program (default: "
                "the run's), `context` the facts a flow fills in (e.g. {item, days_left} for stock_low). The "
                "preview shows each worker's exact opening, or why they are left out (eligibility, caps, consent). "
                "A playbook approved per send starts one worker at a time. Nothing is sent while messaging is "
                "off on the server or for the program."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "workers": _workers_schema({}),
                    "playbook": {"type": "string", "pattern": "^[a-z0-9][a-z0-9_-]{0,63}$"},
                    "program_id": {"type": "integer", "minimum": 1},
                    "context": {"type": "object"},
                    "title": {"type": "string", "maxLength": 200},
                    "priority": _PRIORITY,
                },
                "required": ["workers"],
                "additionalProperties": False,
            },
            execute=_execute_start_playbook,
        ),
        ActionType(
            type="create_audit",
            default_label="Create AI image audit",
            description=(
                "For each worker, an image audit made from a saved audit setup (`setup`, an id from "
                "/audit/api/setups/; made with the audit creation wizard's 'Save as setup'): one session per "
                "opportunity, created as the person and linked to this run. An item's `opportunities` "
                "audits the worker on each of those (all must be the workflow's); by default, the "
                "worker's own. `dry_run` previews and records what would be made, and creates nothing."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "workers": _workers_schema(
                        {
                            "opportunities": {
                                "type": "array",
                                "items": {"type": "integer", "minimum": 1},
                                "minItems": 1,
                                "maxItems": 20,
                            },
                            "title": {"type": "string", "maxLength": 200},
                        }
                    ),
                    "setup": {"type": "integer", "minimum": 1},
                    "title": {"type": "string", "maxLength": 200},
                    "dry_run": {"type": "boolean"},
                },
                "required": ["workers"],
                "additionalProperties": False,
            },
            execute=_execute_create_audit,
        ),
        ActionType(
            type="create_connect_task",
            default_label="Assign Connect task",
            description=(
                "For each worker, a task assigned in CONNECT (not a Labs task): a relearn or OCS task of the "
                "opportunity's task type, named by `task_type_name` (its name in Connect, e.g. 'Document Photo "
                "Relearn'; the preview looks up its id) or `task_type_id` (its uuid), due `due_date` "
                "(YYYY-MM-DD; default today + `due_in_days`, 7). It shows in the worker's Connect app and on "
                "Connect's task list, and a relearn type sets its case property in CommCare HQ. Assigned as the "
                "person, who must be a program manager of the worker's opportunity and signed in to Labs with "
                "Connect's write permission. A type already assigned to a worker is left as it is."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "workers": _workers_schema({"title": {"type": "string", "maxLength": 200}}),
                    "task_type_id": {
                        "type": "string",
                        "pattern": "^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$",
                    },
                    "task_type_name": {"type": "string", "minLength": 1, "maxLength": 255},
                    "due_in_days": {"type": "integer", "minimum": 1, "maximum": 90},
                    "due_date": {"type": "string", "pattern": "^\\d{4}-\\d{2}-\\d{2}$"},
                    "title": {"type": "string", "maxLength": 200},
                    "priority": _PRIORITY,
                },
                "required": ["workers"],
                "additionalProperties": False,
            },
            execute=_execute_connect_task,
        ),
        ActionType(
            type="send_push_notification",
            default_label="Send push notification",
            description=(
                "For each worker, a one-way push notification in their Connect app, the same one Connect's Send "
                "Message page sends: `message` (required to send) and an optional `message_title` (blank reads "
                "'Notification from Connect'). Every worker gets the same text. Sent as the person, who must be an "
                "admin of an organization that manages the opportunity in Connect. Connect queues it: 'done' means "
                "Connect accepted it, not that the phone showed it. It cannot be taken back. `opportunity_uuids` is "
                "set on the workflow's declaration, never by the caller."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "workers": _workers_schema({}),
                    "message_title": {"type": "string", "maxLength": 100},
                    "message": {"type": "string", "maxLength": 1000},
                    OPPORTUNITY_UUIDS: {
                        "type": "object",
                        "minProperties": 1,
                        "propertyNames": {"pattern": "^[1-9][0-9]*$"},
                        "additionalProperties": {
                            "type": "string",
                            "pattern": "^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$",
                        },
                    },
                },
                "required": ["workers"],
                "additionalProperties": False,
            },
            execute=_execute_push_notification,
        ),
    )
}


# ---------------------------------------------------------------------------
# What a workflow declares
# ---------------------------------------------------------------------------


ACTION_KEY = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def is_action_key(key) -> bool:
    return isinstance(key, str) and bool(ACTION_KEY.match(key))


def declared_actions(definition_data: dict | None, template_type: str | None = None) -> list[dict]:
    """The actions a workflow offers, resolved: each with its type's description and
    argument schema. Entries with no known ``type``, or a duplicate ``key``, are not
    offered — a catalog entry that documents a render-code button is not an action
    this framework can run."""
    from connect_labs.workflow.templates import with_inherited_config_flags

    data = with_inherited_config_flags(definition_data or {}, template_type)
    raw = (data.get("config") or {}).get("actions")
    out: list[dict] = []
    seen: set[str] = set()
    for entry in raw if isinstance(raw, list) else []:
        if not isinstance(entry, dict):
            continue
        key, kind = entry.get("key"), entry.get("type")
        # A slug, checked on READ as well as on save: the key becomes part of the
        # address the runner's dialog posts to, and a definition can be written by
        # paths that never validate it.
        if not is_action_key(key) or key in seen or kind not in ACTION_TYPES:
            continue
        seen.add(key)
        action_type = ACTION_TYPES[kind]
        defaults = entry.get("defaults") if isinstance(entry.get("defaults"), dict) else {}
        out.append(
            {
                "key": key,
                "type": kind,
                "label": entry.get("label") or action_type.default_label,
                "description": entry.get("description") or action_type.description,
                "defaults": copy.deepcopy(defaults),
                "parameters": action_type.parameters,
            }
        )
    return out


def declaration_problems(raw: Any) -> list[str]:
    """What is wrong with a ``config.actions`` value, for whoever is saving it.

    ``declared_actions`` quietly skips what it cannot run, so a page never breaks
    on a bad entry; this is the loud half, called where a definition is written
    (``workflow_update_definition``) so an author learns at save time rather than
    from a button that never appears.
    """
    import jsonschema

    if raw is None:
        return []
    if not isinstance(raw, list):
        return ["config.actions must be a list"]
    problems, seen = [], set()
    for n, entry in enumerate(raw):
        where = f"config.actions[{n}]"
        if not isinstance(entry, dict):
            problems.append(f"{where} must be an object")
            continue
        key, kind = entry.get("key"), entry.get("type")
        if not isinstance(key, str) or not key.replace("_", "").replace("-", "").isalnum():
            problems.append(f"{where}.key must be a slug (letters, digits, _ and -)")
        elif key in seen:
            problems.append(f"{where}.key {key!r} is used twice")
        seen.add(key)
        if kind not in ACTION_TYPES:
            problems.append(f"{where}.type {kind!r} is not an action type; known: {sorted(ACTION_TYPES)}")
            continue
        defaults = entry.get("defaults", {})
        if not isinstance(defaults, dict):
            problems.append(f"{where}.defaults must be an object")
            continue
        # Defaults are arguments minus the workers: check them against the schema.
        schema = dict(ACTION_TYPES[kind].parameters)
        schema = {**schema, "required": [r for r in schema.get("required", []) if r != "workers"]}
        try:
            jsonschema.validate(defaults, schema)
        except jsonschema.ValidationError as e:
            problems.append(f"{where}.defaults: {e.message}")
        if "workers" in defaults:
            problems.append(f"{where}.defaults cannot name workers; the button or caller does")
        if DELIVER_TO in defaults:
            problems.append(f"{where}.defaults cannot set {DELIVER_TO}; it is a QA choice made per run")
        if CHARTS in defaults:
            problems.append(f"{where}.defaults cannot set {CHARTS}; Labs writes it")
    return problems


def definition_actions(definition) -> list[dict]:
    return declared_actions(getattr(definition, "data", None) or {}, getattr(definition, "template_type", None))


def find_action(definition, key: str) -> dict:
    for action in definition_actions(definition):
        if action["key"] == key:
            return action
    offered = [a["key"] for a in definition_actions(definition)]
    raise ActionError("not_offered", f"This workflow has no action {key!r}. It offers: {offered or 'none'}.")


# ---------------------------------------------------------------------------
# Resolving arguments
# ---------------------------------------------------------------------------


def run_roster(wda, run, definition, opportunity_ids=None) -> dict[str, dict]:
    """Every worker this run can act on, by worker key: the workers of each
    opportunity the workflow spans, read as the caller. ``opportunity_ids`` keeps
    some of them (one Connect export call per opportunity read)."""
    from connect_labs.workflow.agent_sharing import worker_key

    if is_page_scope(run):
        opp_ids = list(run.opportunity_ids)
    else:
        opp_ids = list(definition.opportunity_ids or []) or ([run.opportunity_id] if run.opportunity_id else [])
    if opportunity_ids is not None:
        keep = {int(o) for o in opportunity_ids}
        opp_ids = [o for o in opp_ids if int(o) in keep]
    roster: dict[str, dict] = {}
    for oid in opp_ids:
        try:
            workers = wda.get_workers(oid)
        except Exception:  # noqa: BLE001 -- an opportunity this person cannot enumerate
            logger.warning("roster: could not read workers of opp %s", oid, exc_info=True)
            continue
        for w in workers:
            if w.get("username"):
                roster[worker_key(oid, w["username"])] = {
                    "username": w["username"],
                    "name": w.get("name") or w["username"],
                    "opportunity_id": oid,
                }
    return roster


def resolve_arguments(
    action: dict, arguments: Any, roster: dict[str, dict], *, user=None, briefing=None, pictures=None, cases=None
) -> dict:
    """The action's defaults under the caller's arguments, validated against the
    type's schema and the run's roster, in canonical form. ``user`` is the person
    the action runs for; ``deliver_to`` is refused unless they are Dimagi staff.
    ``briefing`` (see ``briefing_source``) lets a coaching action brief each worker
    from the run's grading; ``pictures`` (see ``picture_source``) draws each briefed
    worker's chart."""
    return _resolve(action, arguments, roster, user=user, briefing=briefing, pictures=pictures, cases=cases)[0]


def _resolve(
    action: dict, arguments: Any, roster: dict[str, dict], *, user=None, briefing=None, pictures=None, cases=None
) -> tuple[dict, list]:
    """``resolve_arguments``, plus the workers it left out: ``[{key, name, reason}]``."""
    import jsonschema

    from connect_labs.workflow.agent_sharing import split_worker_key

    if not isinstance(arguments, dict):
        raise ActionError("invalid", "arguments must be an object")
    merged = {**copy.deepcopy(action["defaults"]), **copy.deepcopy(arguments)}
    # Labs' own record of the charts a preview showed: never validated as an argument,
    # only ever re-checked as a reference to a chart this person previewed.
    prior_charts = merged.pop(CHARTS, None)
    prior_charts = prior_charts if isinstance(prior_charts, dict) else {}
    try:
        jsonschema.validate(merged, action["parameters"])
    except jsonschema.ValidationError as e:
        where = "/".join(str(p) for p in e.absolute_path) or "arguments"
        raise ActionError("invalid", f"{where}: {e.message}") from e

    seen: set[str] = set()
    for item in merged["workers"]:
        try:
            split_worker_key(item["key"])
        except ValueError as e:
            raise ActionError("invalid", str(e)) from e
        if item["key"] in seen:
            raise ActionError("invalid", f"worker {item['key']!r} is named twice")
        seen.add(item["key"])
    unknown = sorted(k for k in seen if k not in roster)
    if unknown:
        raise ActionError("invalid", f"not workers on this run or page: {unknown[:10]}")

    if action["type"] == "send_push_notification":
        # No Labs task is made, so none of a task's title and priority: what the worker
        # reads is only what the person typed.
        _push_args(action, merged)
        return merged, []

    merged.setdefault("priority", "medium")
    merged.setdefault("title", action["label"])
    skipped: list[dict] = []
    if action["type"] == "create_connect_task":
        _connect_task_args(merged)
    if action["type"] == "start_ocs_outreach":
        _check_declared_bot(action, arguments)
        _brief_cases(merged, roster, cases)
        skipped = _brief_workers(merged, roster, briefing)
        missing = sorted(i["key"] for i in merged["workers"] if not (i.get("prompt") or merged.get("prompt")))
        if missing:
            raise ActionError("invalid", f"no prompt for {missing[:10]}: give `prompt`, or one on each item")
        _check_notes(merged, roster)
        _picture_workers(merged, roster, pictures, prior_charts)
        if merged.get(DELIVER_TO):
            from connect_labs.workflow import qa_recipient

            try:
                # "me": the sender's own PersonalID username, as Labs keeps it.
                merged[DELIVER_TO] = qa_recipient.resolve(user, merged[DELIVER_TO])
            except ValueError as e:
                raise ActionError("invalid", str(e)) from e
            _check_deliver_to(user, merged)
        elif _all_synthetic(merged):
            # A synthetic opportunity never reaches OCS: each task gets a sample
            # coaching conversation instead (tasks/ai_sessions.py). Decided HERE so a
            # preview and its commit resolve to the same arguments.
            from connect_labs.tasks.ai_sessions import SYNTHETIC_BOT

            merged["bot"] = SYNTHETIC_BOT
    return merged, skipped


def _push_args(action: dict, merged: dict) -> None:
    """``send_push_notification``: the text trimmed, and each worker's opportunity matched to
    the UUID the workflow declares for it, so a message never goes out on another one."""
    merged["message_title"] = (merged.get("message_title") or "").strip()
    merged["message"] = (merged.get("message") or "").strip()
    if not merged["message"]:
        raise ActionError("invalid", "message: write the message to send")
    declared = action["defaults"].get(OPPORTUNITY_UUIDS) or {}
    if (merged.get(OPPORTUNITY_UUIDS) or {}) != declared:
        raise ActionError("invalid", f"{OPPORTUNITY_UUIDS} is set on the workflow, not by the caller")
    unknown = sorted({i["key"].split("::", 1)[0] for i in merged["workers"]} - set(declared))
    if unknown:
        raise ActionError(
            "invalid",
            f"This action is not set up for opportunity {', '.join(unknown[:10])}: add its Connect UUID to the "
            f"action's {OPPORTUNITY_UUIDS} on the workflow.",
        )


#: How long a Connect task is given when neither the call nor the declaration says.
CONNECT_TASK_DUE_DAYS = 7


def _connect_task_args(merged: dict) -> None:
    """``create_connect_task``: a task type is required, and the due date is fixed here
    (today + ``due_in_days`` unless given), so a preview and its commit name the same day."""
    import datetime as dt

    if not merged.get("task_type_id") and not merged.get("task_type_name"):
        raise ActionError("invalid", "task_type_name: name the Connect task type to assign (or give task_type_id)")
    if not merged.get("due_date"):
        days = merged.get("due_in_days") or CONNECT_TASK_DUE_DAYS
        merged["due_date"] = (dt.date.today() + dt.timedelta(days=int(days))).isoformat()
    try:
        due = dt.date.fromisoformat(merged["due_date"])
    except ValueError as e:
        raise ActionError("invalid", f"due_date: {merged['due_date']!r} is not a date") from e
    if due < dt.date.today():
        raise ActionError("invalid", "due_date: the due date cannot be in the past")


def _brief_cases(merged: dict, roster: dict[str, dict], cases) -> None:
    """Give each worker item with a ``case`` its case briefing (``case_briefing.py``):
    the case's row as of the run -- its CASE STATES, registry data -- its visits, and the
    case state's guidance. The case state asked for must be one the case is in (none
    asked: its most urgent), and becomes the item's ``indicators``. An item already
    carrying a case briefing (a preview's own arguments, at commit) is kept as it is,
    so a commit never re-reads the case."""
    from connect_labs.semantic import case_states
    from connect_labs.workflow import case_briefing as cb
    from connect_labs.workflow.agent_sharing import split_worker_key

    for item in merged["workers"]:
        case = item.get(CASE)
        if not case:
            continue
        own = item.get("prompt")
        if cb.is_case_briefing(own):
            item.setdefault("indicators", [cb.case_briefing_summary(own).get("case_state")])
            continue
        if own:
            raise ActionError(
                "invalid", "a case conversation is briefed by Labs from the case's state; drop the item's `prompt`"
            )
        if cases is None:
            raise ActionError("invalid", "this workflow reads no case states (no semantic registry)")
        who = roster[item["key"]]
        opp, username = split_worker_key(item["key"])
        try:
            row = cases.case(opp, case["id"])
            catalog = cases.catalog(opp)
        except ActionError:
            raise
        except Exception as e:  # noqa: BLE001 -- a person-readable refusal, not a 500
            logger.warning("case %s: could not read its state", case["id"], exc_info=True)
            raise ActionError("case_unreadable", f"Could not read case {case['id']}: {type(e).__name__}") from e
        # The case must be THIS worker's: a conversation about another worker's case
        # would put a stranger's case in front of them.
        if row is None or str(row.get("username") or "") != username:
            raise ActionError("invalid", f"no case {case['id']!r} among {who['name']}'s cases")
        if not catalog:
            raise ActionError("invalid", "this workflow's registry declares no case states")
        state = case_states.case_state(row, catalog, case.get("case_state"))
        if state is None:
            held = [s["name"] for s in case_states.true_case_states(row, catalog)]
            raise ActionError(
                "invalid",
                f"case {case['id']} is not in case state {case.get('case_state') or '(any)'} as of this run"
                + (f" (it is in: {', '.join(held)})" if held else ""),
            )
        missing = cb.guidance_problems(state)
        if missing:
            raise ActionError(
                "invalid",
                f"case state {state['name']} has no {', '.join(missing)} in the registry; the coach cannot be briefed",
            )
        series = cases.series(opp)
        visits = cases.visits(opp, case["id"])
        case["case_state"] = state["name"]
        item["prompt"] = cb.render_case_briefing(
            programme=cases.programme(opp),
            worker=who["name"] or who["username"],
            case_name=cases.case_name(opp, row, str(case["id"])),
            about=case_states.about(cases.props_doc(opp), row),
            state=state,
            facts=case_states.facts(state, row),
            visit_lines=[case_states.visit_line(series, v) for v in visits],
            earlier=cb.earlier_line(case.get("earlier"), catalog),
        )
        item["indicators"] = [state["name"]]


def case_source(user, wda, run, definition, *, request=None):
    """The run's cases for ``_brief_cases`` and the case pictures (``case_briefing.CaseSource``)."""
    from connect_labs.workflow.case_briefing import CaseSource

    return CaseSource(user, wda, run, definition, request=request)


def _check_declared_bot(action: dict, arguments: dict) -> None:
    """A workflow that declares its coach (``defaults.bot``) coaches through THAT bot:
    a call naming another is refused, so which coach a worker meets is the workflow's
    decision, never the caller's. (The synthetic stand-in is Labs' own substitution
    for a run that sends nothing, and passes.)"""
    from connect_labs.tasks.ai_sessions import SYNTHETIC_BOT

    declared = action["defaults"].get("bot")
    given = arguments.get("bot")
    if declared and given and given not in (declared, SYNTHETIC_BOT):
        raise ActionError(
            "invalid",
            f"this workflow coaches through its own bot ({declared}); `bot` cannot name another",
        )


#: The longest text one worker's conversation may open with (the item ``prompt`` schema).
_PROMPT_MAX = 4000


def _brief_workers(merged: dict, roster: dict[str, dict], briefing) -> list[dict]:
    """Give each worker a briefing from the run's grading (``coach_briefing.py``), the
    action's own ``prompt`` appended as the programme team's note. Workers with nothing
    red or yellow to raise are taken out of the run and returned, with the reason, for
    the preview to show.

    A worker's OWN text (a person or an agent editing what the coach is told) is kept,
    but always INSIDE a briefing: it becomes that worker's programme-team note under the
    run's own header and topics. So a coaching conversation always reaches the
    workflow's coach as a briefing -- the worker gets the fixed opening verbatim, the
    coach reads the text as instructions in its session state, and the picture and
    topics come from the grading -- and never through OCS's generic ``prompt_text``
    path, whatever the text looks like. (Seen 2026-10-09: an agent's own text went to
    ``prompt_text`` and the worker got "Here is a message for Ibrahim: ---".)

    Does nothing when every worker's text is already a briefing (so a commit of a
    preview's own arguments never re-grades), or when the workflow is not an indicator
    report (a plain outreach action, whose bot may want free instructions).
    """
    from connect_labs.workflow import coach_briefing

    if briefing is None or all(coach_briefing.is_briefing(i.get("prompt")) for i in merged["workers"]):
        return []
    source = briefing()
    if source is None:
        return []
    graded, programme = source
    by_key = {f.get("key"): f for f in graded.get("byFLW") or []}
    note = merged.get("prompt")
    kept, skipped = [], []
    for item in merged["workers"]:
        own = item.get("prompt")
        if coach_briefing.is_briefing(own):
            kept.append(item)
            continue
        who = roster[item["key"]]
        row = by_key.get(item["key"])
        # The person chose this worker's metrics (the audit picker's ticked ones): brief
        # on exactly those, whatever their band. Otherwise, everything red or yellow.
        # When the registry says what the coach may discuss (``meta.coach``), the rest
        # of the worker's figures ride along as context the coach never raises.
        chosen = item.get("indicators")
        topics, context = (
            coach_briefing.briefing_plan(graded, row.get("ind") or {}, chosen if chosen else None) if row else ([], [])
        )
        topics = coach_briefing.with_tasks_topic(topics, _open_tasks_topic(merged, item["key"], briefing))
        declared = coach_briefing.coach_plan(graded.get("cMeasures") or []) is not None
        if not topics and (declared or not own):
            # A worker with nothing left to discuss gets no check-in. Where the registry
            # declares the topics, their own text does not change that: a note cannot
            # make background into a topic.
            if not row:
                reason = coach_briefing.SKIP_NOT_GRADED
            elif declared:
                reason = coach_briefing.SKIP_NOTHING_TO_DISCUSS
            elif chosen:
                reason = coach_briefing.SKIP_NONE_CHOSEN
            else:
                reason = coach_briefing.SKIP_NOTHING_OFF_TARGET
            skipped.append({"key": item["key"], "name": who["name"], "reason": reason})
            continue
        text, used = coach_briefing.fit_briefing(
            programme=programme,
            worker=((row or {}).get("name") or who["name"] or who["username"]),
            topics=topics,
            context=context,
            note="\n\n".join(t.strip() for t in (own, note) if t and t.strip()) or None,
            limit=_PROMPT_MAX,
        )
        item["prompt"] = text
        # The coaching-progress denominator is indicators only: open tasks are not one.
        covered = [t["key"] for t in used if t["key"] != coach_briefing.TASKS_TOPIC_KEY]
        if chosen and row:
            # What the briefing actually covers: a chosen key with no figure is dropped.
            item["indicators"] = covered
        else:
            item.setdefault("indicators", covered)
        kept.append(item)
    merged["workers"] = kept
    return skipped


def _open_tasks_topic(merged: dict, worker_key: str, briefing) -> dict | None:
    """The worker's open Connect tasks as a briefing topic, when the action declares
    ``open_tasks_topic`` (``coach_briefing.tasks_topic``). Read from Connect through the
    briefing source (``briefing.open_tasks``); a read that fails refuses the preview
    rather than briefing the coach without a task it must raise. A labs-only
    (synthetic) opportunity has no Connect tasks."""
    from connect_labs.labs.synthetic.local_records_backend import is_labs_only_opportunity_id
    from connect_labs.workflow import coach_briefing, connect_tasks
    from connect_labs.workflow.agent_sharing import split_worker_key

    spec = merged.get(OPEN_TASKS_TOPIC)
    reader = getattr(briefing, "open_tasks", None)
    if not spec or reader is None:
        return None
    opp, username = split_worker_key(worker_key)
    if not opp or is_labs_only_opportunity_id(int(opp)):
        return None
    try:
        rows = reader(int(opp))
    except connect_tasks.ConnectTaskError as e:
        raise ActionError(
            "connect_tasks_unavailable",
            f"Could not read open tasks from Connect to brief the coach: {e.public_message} Try again shortly.",
        ) from e
    found = connect_tasks.open_tasks(rows, username, spec["name_contains"])
    return coach_briefing.tasks_topic(found, label=spec.get("label"), order=spec.get("order"))


def _check_notes(merged: dict, roster: dict[str, dict]) -> None:
    """No worker-facing text may name another worker. A briefing's programme-team note
    goes to the coach, which talks to the worker, so a note naming a colleague is
    refused -- peers are only ever anonymous (``coach_charts/datasets.py``)."""
    from connect_labs.labs.deid.leaks import identity_leaks, identity_terms
    from connect_labs.workflow import coach_briefing

    for item in merged["workers"]:
        prompt = item.get("prompt") or merged.get("prompt")
        if not coach_briefing.is_briefing(prompt):
            continue
        note = coach_briefing.briefing_summary(prompt).get("note")
        if not note:
            continue
        me = roster.get(item["key"]) or {}
        others = [(w["name"], w["username"]) for k, w in roster.items() if k != item["key"]]
        if identity_leaks(note, identity_terms(others, me.get("name") or "")):
            raise ActionError(
                "peer_identity",
                f"the note for {me.get('name') or item['key']} names another worker; a worker may only "
                "ever see peers anonymously (Peer A, Peer B, ...). Reword the note without their name.",
            )


def _picture_workers(merged: dict, roster: dict[str, dict], pictures, prior_charts: dict) -> None:
    """Give each briefed worker the chart their ``picture`` asks for (default
    ``topic_bars``), frozen and stored, as ``merged["charts"][key]``: the id is what the
    preview shows, the confirm token covers and the conversation links to.

    A chart id the caller hands back (a preview's own arguments, at commit) is reused
    only if it is this person's chart for this run, worker and request; otherwise the
    chart is built afresh -- which, at commit, makes a different id and so a refused
    confirm. Nothing happens without ``include_image`` or a ``picture``."""
    from connect_labs.workflow import coach_briefing

    wants = (
        merged.get(INCLUDE_IMAGE)
        or merged.get(PICTURE)
        or any(i.get(PICTURE) or i.get(CASE) for i in merged["workers"])
    )
    if not wants:
        return
    merged[INCLUDE_IMAGE] = True
    if pictures is None:
        return
    charts = {}
    for item in merged["workers"]:
        prompt = item.get("prompt") or merged.get("prompt")
        if not coach_briefing.is_briefing(prompt):
            continue
        if item.get(CASE):
            # The case state's own picture (coach_charts/case_types.py), not the worker's.
            charts[item["key"]] = pictures.case(item, prior_charts.get(item["key"]), merged.get(SUPERVISOR))
            continue
        who = roster[item["key"]]
        default_topics = [
            t["key"]
            for t in coach_briefing.topics_from_briefing(prompt)
            if t["key"] != coach_briefing.TASKS_TOPIC_KEY  # not an indicator: nothing to chart
        ]
        request = item.get(PICTURE) or merged.get(PICTURE)
        if not default_topics and not ((request or {}).get("params") or {}).get("topics"):
            continue  # a briefing with no topics (only a note): nothing to picture
        name = coach_briefing.briefing_worker(prompt) or who["name"]
        charts[item["key"]] = pictures(item["key"], name, request, default_topics, prior_charts.get(item["key"]))
    if charts:
        merged[CHARTS] = charts


def picture_source(user, wda, run, definition, roster: dict[str, dict], briefing, *, restricted=False, cases=None):
    """``pictures(worker_key, worker_name, request, default_topics, prior_id) -> chart
    id`` for ``_picture_workers``: builds the chart from the run's grading (read once,
    through ``briefing``) and its saved runs, as the person, and stores it. Saved runs
    are not read for a restricted caller (their stored snapshots are not vouched for
    as provenance is now), so a trend is refused there."""
    from connect_labs.workflow.coach_charts import chart as charts
    from connect_labs.workflow.coach_charts import datasets, store

    def history_loader(keys, weeks):
        return datasets.load_history(wda, run, definition, keys, weeks=weeks, user_id=user.pk)

    def pictures(worker_key, worker_name, request, default_topics, prior_id):
        try:
            req = charts.normalise_request(request)
        except datasets.ChartError as e:
            raise ActionError("invalid", f"{worker_name}: {e.public_message}") from e
        prior = store.load_bound(prior_id, user=user, run=run, worker_key=worker_key, request=req)
        if prior is not None:
            return prior.pk
        source = briefing() if briefing is not None else None
        if source is None:
            raise ActionError("invalid", "a picture is drawn from an indicator report's grading; this run has none")
        graded = source[0]
        others = [(w["name"], w["username"]) for k, w in roster.items() if k != worker_key]
        try:
            built = charts.build_chart(
                req,
                graded=graded,
                worker_key=worker_key,
                worker_name=worker_name,
                default_topics=default_topics,
                others=others,
                salt=str(run.id),
                history_loader=None if restricted else history_loader,
            )
        except datasets.ChartError as e:
            raise ActionError("invalid", f"picture for {worker_name}: {e.public_message}") from e
        return store.save(built, user=user, run=run, worker_key=worker_key, request=req).pk

    def case_picture(item: dict, prior_id, supervisor: dict | None = None):
        """The frozen picture of a worker item's case, for its case state, with its card
        (``coach_charts/case_card.py``) frozen beside it."""
        from connect_labs.semantic import case_states
        from connect_labs.workflow import case_briefing as cb
        from connect_labs.workflow.agent_sharing import split_worker_key
        from connect_labs.workflow.coach_charts import case_chart

        state_name = item[CASE].get("case_state") or cb.case_briefing_summary(item.get("prompt") or "").get(
            "case_state"
        )
        req = {"type": "case_state", "params": {"case": item[CASE]["id"], "case_state": state_name}}
        if item[CASE].get("learn"):
            # Part of what was approved: a different checklist is a different card.
            req["params"]["learn"] = item[CASE]["learn"]
        if supervisor:
            req["params"]["supervisor"] = dict(supervisor)
        prior = store.load_bound(prior_id, user=user, run=run, worker_key=item["key"], request=req)
        if prior is not None:
            return prior.pk
        if cases is None:
            raise ActionError("invalid", "this workflow reads no case states")
        opp, _username = split_worker_key(item["key"])
        row = cases.case(opp, item[CASE]["id"])
        state = case_states.case_state(row or {}, cases.catalog(opp), state_name)
        if state is None:
            raise ActionError("invalid", f"case {item[CASE]['id']} is no longer in {state_name}; preview again")
        others = [(w["name"], w["username"]) for k, w in roster.items() if k != item["key"]]
        try:
            built = case_chart.build_case_chart(
                state,
                row,
                visits=cases.visits(opp, item[CASE]["id"]),
                series=cases.series(opp),
                case_name=cases.case_name(opp, row),
                others=others,
                as_of=getattr(cases, "as_of", None),
            )
        except datasets.ChartError as e:
            raise ActionError("invalid", f"picture of case {item[CASE]['id']}: {e.public_message}") from e
        if (state.get("picture") or {}).get("type") == "case_summary":
            from connect_labs.workflow.coach_charts import case_card, case_photos

            visits = cases.visits(opp, item[CASE]["id"])
            question = case_photos.photo_question(state)
            photos = (
                case_photos.visit_photos(
                    [v.get("visit_id") for v in visits],
                    question,
                    opportunity_id=opp,
                    access_token=getattr(getattr(cases, "wda", None), "access_token", None),
                    request=getattr(cases, "request", None),
                )
                if question
                else {}
            )
            built["card"] = case_card.card_data(
                state,
                row,
                visits,
                cases.series(opp),
                cases.case_name(opp, row),
                as_of=getattr(cases, "as_of", None),
                call=case_states.case_call(cases.props_doc(opp)) or None,
                fallback_contact=supervisor,
                photos=photos,
                learn=item[CASE].get("learn"),
            )
        return store.save(built, user=user, run=run, worker_key=item["key"], request=req).pk

    pictures.case = case_picture
    return pictures


def briefing_source(user, wda, run, definition, *, opportunity_id=None, program_id=None, restricted=False, kept=None):
    """A lazy reader of the run's grading for ``_brief_workers``: ``(graded, programme
    name)``, or None when the workflow is not an indicator report. Read only when a
    worker needs a briefing; the scope defaults to the run's own.

    ``kept``, when given, is tried first for a live run: a callable answering the grading of
    the preview the page already keeps (``run_grading.graded_from_kept``), or None when the
    report keeps none, which falls back to building it here. Building it here re-ran the
    whole report inside the click, the same build the worker runs (a refresh took ~16 min on
    MBW, opp 765, live 15 Dec 2026), past the request's limit, so the audit bot could not be previewed on an open week.
    """
    from connect_labs.workflow import coach_briefing, run_grading

    if opportunity_id is None and program_id is None:
        opportunity_id = getattr(run, "opportunity_id", None) or None
        program_id = None if opportunity_id else getattr(run, "program_id", None)

    memo: list = []

    def load():
        if not memo:
            memo.append(_load())
        return memo[0]

    def _load():
        if not run_grading.is_semantic_report(definition):
            return None
        if kept is not None and not getattr(run, "is_completed", False) and not restricted:
            try:
                graded = kept()
            except run_grading.NotGraded:
                return None
            except run_grading.GradingUnavailable as e:
                raise ActionError(
                    "grading_unavailable",
                    f"Could not read this run's indicators to brief the coach: {e.message}",
                ) from e
            if graded is not None:
                return graded, coach_briefing.programme_name(graded, definition)
        try:
            graded = run_grading.graded_for_run(
                user, wda, run, opportunity_id=opportunity_id, program_id=program_id, restricted=restricted
            )
        except run_grading.NotGraded:
            return None
        except run_grading.GradingUnavailable as e:
            raise ActionError(
                "grading_unavailable",
                f"Could not read this run's indicators to brief the coach: {e.message}. Try again shortly.",
            ) from e
        if graded.get("source") == "stored":
            graded = _with_live_coaching(graded, definition, wda, opportunity_id, program_id)
        return graded, coach_briefing.programme_name(graded, definition)

    tasks_memo: dict[int, list] = {}

    def open_tasks(opp: int) -> list[dict]:
        """Every task assigned on ``opp``, read from Connect once per preview, as the person."""
        from connect_labs.workflow import connect_tasks

        if opp not in tasks_memo:
            tasks_memo[opp] = connect_tasks.list_assigned_tasks(wda.access_token, opp)
        return tasks_memo[opp]

    load.open_tasks = open_tasks
    return load


def _with_live_coaching(graded: dict, definition, wda, opportunity_id, program_id) -> dict:
    """A saved run's grading, coached by TODAY's rules.

    A saved run froze its indicator catalog when it was saved, so a later change to
    what the coach may discuss (``meta.coach``) or a band added to a figure that had
    none would not reach a conversation started from last week's run -- which is
    where supervisors start most of them. So ``coach`` comes from the registry as it
    is now, and a figure the saved catalog left unbanded is banded by today's
    thresholds, for the briefing only: the report still shows the run as saved.
    Figures are never re-computed. If the registry cannot be read, the saved run is
    used as it is."""
    from connect_labs.semantic.runtime import measure_catalog
    from connect_labs.semantic.snapshot import band_of
    from connect_labs.semantic.workflow_binding import resolve_registry_for
    from connect_labs.workflow.data_access import SemanticRegistryDataAccess

    try:
        _props, full, *_rest = resolve_registry_for(
            definition,
            registry_access_factory=lambda: SemanticRegistryDataAccess(
                access_token=wda.access_token, opportunity_id=opportunity_id, program_id=program_id
            ),
        )
        live = {(m.get("indicator") or m.get("id")): m for m in measure_catalog(full)}
    except Exception:  # noqa: BLE001 -- the saved run still briefs, by its own catalog
        logger.warning("coach briefing: could not read the live registry; using the saved catalog", exc_info=True)
        return graded

    measures, rebanded = [], {}
    for m in graded.get("cMeasures") or []:
        ind = m.get("indicator") or m.get("id")
        now = live.get(ind) or {}
        m = {**m, "coach": now.get("coach")}
        if not m.get("bands") and now.get("bands"):
            m["bands"], m["direction"] = now["bands"], now.get("direction")
            rebanded[ind] = m
        measures.append(m)
    # An indicator added to the registry since the run was saved has no figure here, but
    # its declaration still says what the coach may discuss: without it, a catalog whose
    # saved indicators are all background would read as declaring nothing (the old rule).
    saved_ids = {m.get("indicator") or m.get("id") for m in measures}
    for ind, now in live.items():
        if ind not in saved_ids and now.get("coach"):
            measures.append(
                {k: now.get(k) for k in ("id", "indicator", "title", "category", "unit", "flw_applicable", "coach")}
            )

    def reband(cells: dict) -> dict:
        out = dict(cells or {})
        for ind, m in rebanded.items():
            cell = out.get(ind)
            value = (cell or {}).get("value")
            if not cell or cell.get("band") not in (None, "unbanded", "none") or not isinstance(value, (int, float)):
                continue
            raw = value * 100 if m.get("unit") == "%" else value  # grade() bands the 0-100 figure
            out[ind] = {**cell, "band": band_of(m.get("direction"), m["bands"], raw)}
        return out

    by_flw = [{**f, "ind": reband(f.get("ind"))} for f in graded.get("byFLW") or []] if rebanded else None
    return {**graded, "cMeasures": measures, **({"byFLW": by_flw} if by_flw is not None else {})}


def _check_deliver_to(user, arguments: dict) -> None:
    """A QA redirect is a Dimagi-staff tool, for one worker at a time, to a real bot."""
    from connect_labs.tasks.ai_sessions import SYNTHETIC_BOT
    from connect_labs.utils.dimagi_user import is_dimagi_user

    if user is None or not is_dimagi_user(user):
        raise ActionError(
            "forbidden", f"`{DELIVER_TO}` (a QA redirect of the conversation) is only available to Dimagi staff."
        )
    if len(arguments["workers"]) > 1:
        # One QA recipient is one OCS participant per bot: several workers' conversations
        # would land in, and overwrite, the same one.
        raise ActionError(
            "invalid",
            f"`{DELIVER_TO}` supports one worker at a time: several workers redirected to the same "
            "person would share one Open Chat Studio participant. Run it once per worker.",
        )
    if arguments.get("bot") == SYNTHETIC_BOT:
        # The sample conversation is not a bot anyone can receive: ask for a real one.
        arguments.pop("bot")


def _all_synthetic(arguments: dict) -> bool:
    from connect_labs.labs.synthetic.registry import get_synthetic_opp
    from connect_labs.workflow.agent_sharing import split_worker_key

    opps = {split_worker_key(i["key"])[0] for i in arguments.get("workers") or []}
    return bool(opps) and all(get_synthetic_opp(o) is not None for o in opps)


def _digest(user_id: int, run_id, key: str, arguments: dict) -> str:
    """``run_id`` is the run's id, or a page scope's ``subject`` (a page has no run)."""
    body = json.dumps(
        {"u": user_id, "r": run_id, "k": key, "a": arguments}, sort_keys=True, separators=(",", ":"), default=str
    )
    return hashlib.sha256(body.encode()).hexdigest()


# ---------------------------------------------------------------------------
# Preview and commit
# ---------------------------------------------------------------------------


def _subject(run):
    """What a confirm token is bound to: the run's id, or a page scope's subject."""
    return run.subject if is_page_scope(run) else run.id


def _readers(user, wda, run, definition, roster, briefing, request, restricted):
    """The run's grading, cases and pictures for a coaching action -- none for a page,
    which has no run to read them from."""
    if is_page_scope(run):
        return None, None, None
    if briefing is None:
        briefing = briefing_source(user, wda, run, definition)
    cases = case_source(user, wda, run, definition, request=request)
    pictures = picture_source(user, wda, run, definition, roster, briefing, restricted=restricted, cases=cases)
    return briefing, cases, pictures


def _check_page_prompts(run, args: dict, roster: dict[str, dict]) -> None:
    """On a page every prompt is the author's own text (there is no grading to brief
    from), so the rule a briefing's note is held to applies to all of it: it may not
    name another worker."""
    if not is_page_scope(run):
        return
    from connect_labs.labs.deid.leaks import identity_leaks, identity_terms

    for item in args.get("workers") or []:
        prompt = item.get("prompt") or args.get("prompt")
        if not prompt:
            continue
        me = roster.get(item["key"]) or {}
        others = [(w["name"], w["username"]) for k, w in roster.items() if k != item["key"]]
        if identity_leaks(prompt, identity_terms(others, me.get("name") or "")):
            raise ActionError(
                "peer_identity",
                f"the text for {me.get('name') or item['key']} names another worker; a worker may only "
                "ever see peers anonymously. Reword it without their name.",
            )


#: What a page's action cannot ask for: each is read from a run's grading.
RUN_ONLY_ARGUMENTS = (INCLUDE_IMAGE, PICTURE, CASE)


def _refuse_run_only(run, action: dict, arguments: Any) -> None:
    """A page has no run, so no grading to brief a coach from, picture or case."""
    if not is_page_scope(run):
        return
    merged = {**(action.get("defaults") or {}), **(arguments if isinstance(arguments, dict) else {})}
    items = merged.get("workers") if isinstance(merged.get("workers"), list) else []
    asked = [k for k in RUN_ONLY_ARGUMENTS if merged.get(k)] + [
        k for k in (PICTURE, CASE) for i in items if isinstance(i, dict) and i.get(k)
    ]
    if asked:
        raise ActionError(
            "needs_a_run",
            f"{', '.join(sorted(set(asked)))}: read from a run's grading, and a page has no run.",
        )


def _playbook_args(run, args: dict) -> None:
    """``start_playbook``: settle the program (the run's, unless named) and check the playbook can start.

    Run on preview AND commit, so both resolve to the same arguments (the confirm digest)."""
    if not args.get("playbook"):
        raise ActionError("invalid", "Name the messaging playbook to start (`playbook`, usually a default).")
    if not args.get("program_id"):
        program_id = getattr(run, "program_id", None)
        if not program_id:
            raise ActionError("invalid", "Name the program_id whose messaging playbook to start.")
        args["program_id"] = int(program_id)


def _playbook_rows(args: dict, roster: dict[str, dict]) -> dict[str, dict]:
    """``start_playbook``: what each worker would be sent, or why they are left out, by worker key."""
    from connect_labs.messaging import router
    from connect_labs.messaging.service import MessagingError

    named = [
        {"username": roster[i["key"]]["username"], "opportunity_id": roster[i["key"]]["opportunity_id"]}
        for i in args["workers"]
    ]
    try:
        described = router.describe_start(args["program_id"], args["playbook"], named, args.get("context") or {})
    except MessagingError as e:
        raise ActionError(e.code, e.public_message) from e
    by_name = {row["username"].lower(): row for row in described["workers"]}
    return {i["key"]: by_name.get(roster[i["key"]]["username"].lower(), {}) for i in args["workers"]}


def _preview_image(args: dict, prompt: str, opportunity_id, worker_key: str) -> dict | None:
    """What the preview says of a worker's picture: the link and Labs' caption, and for
    a chart its id, type and what was stripped from its request (``notes``)."""
    chart_id = (args.get(CHARTS) or {}).get(worker_key)
    if not chart_id:
        return _image_for(args, prompt, opportunity_id)
    from connect_labs.workflow import coach_image
    from connect_labs.workflow.coach_charts import store

    record = store.get(chart_id)
    if record is None:
        return None
    image = coach_image.chart_attachment(record, opportunity_id) or {"caption": record.chart.get("caption") or ""}
    image["chart"] = {"id": record.pk, "type": record.chart.get("type")}
    if record.chart.get("notes"):
        image["chart"]["notes"] = record.chart["notes"]
    return image


def preview(
    user, *, wda, run, definition, key: str, arguments: Any, request=None, briefing=None, restricted=False
) -> dict:
    """What running ``key`` with ``arguments`` would do, and the token to confirm it.

    ``needs`` names what must be settled first — ``bot`` (choose one of
    ``bot_choices``) or ``connect_ocs`` (the person must connect Open Chat Studio at
    ``connect_url``) — and while anything is needed there is no ``confirm``.
    """
    from connect_labs.tasks.ai_sessions import SYNTHETIC_BOT
    from connect_labs.workflow import coach_briefing

    action = find_action(definition, key)
    roster = run_roster(wda, run, definition)
    briefing, cases, pictures = _readers(user, wda, run, definition, roster, briefing, request, restricted)
    _refuse_run_only(run, action, arguments)
    args, skipped = _resolve(action, arguments, roster, user=user, briefing=briefing, pictures=pictures, cases=cases)
    _check_page_prompts(run, args, roster)
    playbook_rows = {}
    if action["type"] == "start_playbook":
        _playbook_args(run, args)
        playbook_rows = _playbook_rows(args, roster)

    needs: list[str] = []
    out: dict[str, Any] = {}
    if ACTION_TYPES[action["type"]].uses_ocs:
        if args.get("bot") == SYNTHETIC_BOT:
            # Synthetic data never reaches OCS. Name the bot the workflow DECLARES --
            # the one a real run would use -- never the sample stand-in, and say plainly
            # what happens instead.
            out["synthetic"] = True
            out["synthetic_note"] = SYNTHETIC_NOTE
            declared = (arguments.get("bot") if isinstance(arguments, dict) else None) or action["defaults"].get("bot")
            # A synthetic preview never asks OCS anything: the name is the one a real
            # preview last saw for this bot, else a plain description -- never the id.
            if declared and declared != SYNTHETIC_BOT:
                out["bot"] = {"id": declared, "name": _cached_bot_name(declared) or UNNAMED_BOT}
        else:
            bots = _ocs_bots(user, request)
            if bots is None:
                needs.append("connect_ocs")
                out["connect_url"] = "/labs/ocs/initiate/"
            else:
                chosen = next((b for b in bots if b["id"] == args.get("bot")), None)
                if chosen is None:
                    if args.get("bot"):
                        out["unknown_bot"] = args.pop("bot")
                    needs.append("bot")
                    # A workflow that declares its coach offers no other: the person must
                    # get access to that bot, not pick a different one.
                    out["bot_choices"] = [] if action["defaults"].get("bot") else bots
                else:
                    out["bot"] = chosen

    audit_setup = None
    if action["type"] == "create_audit":
        from connect_labs.audit import setups as audit_setups

        audit_setup = audit_setups.get(args.get("setup"))
        if audit_setup is None:
            needs.append("setup")
            out["unknown_setup"] = args.get("setup")
        else:
            out["setup"] = audit_setups.as_dict(audit_setup)
        if args.get("dry_run"):
            # Shown in the dialog's note banner: the preview is real, nothing will be made.
            out["synthetic"] = True
            out["synthetic_note"] = AUDIT_TEST_NOTE
        workflow_opps = {w["opportunity_id"] for w in roster.values()}
        for item in args["workers"]:
            stray = [o for o in item.get("opportunities") or [] if o not in workflow_opps]
            if stray:
                raise ActionError("invalid", f"{item['key']}: opportunities {stray} are not this workflow's")

    connect_task_type = None
    if action["type"] == "create_connect_task":
        connect_task_type = _preview_connect_task_type(user, run, args, needs, out)

    if action["type"] == "send_push_notification" and _all_synthetic(args):
        out["synthetic"] = True
        out["synthetic_note"] = SYNTHETIC_PUSH_NOTE

    workers = []
    for item in args["workers"]:
        who = roster[item["key"]]
        row = {"key": item["key"], "name": who["name"], "opportunity_id": who["opportunity_id"]}
        if action["type"] == "create_audit" and audit_setup is not None:
            opps = item.get("opportunities") or [who["opportunity_id"]]
            # The dialog shows `prompt` as a line under the worker: what their audit covers.
            row["prompt"] = (
                f"From the setup “{audit_setup.name}”: {audit_setups.summary(audit_setup)}. "
                f"Opportunit{'y' if len(opps) == 1 else 'ies'}: {', '.join(str(o) for o in opps)}."
            )
        if action["type"] == "create_connect_task":
            name = (connect_task_type or {}).get("name") or "Connect task"
            row["prompt"] = f"{name}, assigned in Connect, due {args['due_date']}."
        if action["type"] == "send_push_notification":
            # The exact text the phone shows, for the person confirming to read.
            row["prompt"] = (
                SYNTHETIC_PUSH_NOTE
                if _all_synthetic({"workers": [item]})
                else f"{args['message_title'] or 'Notification from Connect'}\n{args['message']}"
            )
        if action["type"] == "start_ocs_outreach":
            row["prompt"] = item.get("prompt") or args.get("prompt")
            if coach_briefing.is_briefing(row["prompt"]):
                # Shown to the person confirming in plain words; ``prompt`` stays the
                # exact text the bot receives.
                row["briefing"] = coach_briefing.briefing_summary(row["prompt"])
                if item.get(CASE):
                    from connect_labs.workflow import case_briefing

                    row["case"] = {"id": item[CASE]["id"], **case_briefing.case_briefing_summary(row["prompt"])}
                if args.get("bot") != SYNTHETIC_BOT:
                    # What the worker actually receives first (the briefing itself goes
                    # into the session state, never to the worker -- tasks/ai_sessions.py).
                    row["opening"] = coach_briefing.opening_message(row["prompt"])
                image = _preview_image(args, row["prompt"], who["opportunity_id"], item["key"])
                if image is not None:
                    # Shown before confirming, so the person knows a picture goes too.
                    row["image"] = image
            if item.get("indicators"):
                row["indicators"] = item["indicators"]
            if args.get(DELIVER_TO):
                row["sending_to"] = f"sending to {args[DELIVER_TO]} — a test, on behalf of {who['name']}"
        if action["type"] == "start_playbook":
            described = playbook_rows.get(item["key"]) or {}
            if described.get("eligible"):
                row["opening"] = described["opening"]
                if described.get("held_until"):
                    row["held_until"] = described["held_until"]
            else:
                row["left_out"] = described.get("blocked") or "not eligible"
        row["title"] = item.get("title") or args.get("title")
        workers.append(row)

    n = len(workers)
    summary = f"{action['label']} for {n} worker{'s' if n != 1 else ''}"
    if skipped:
        summary += f" ({len(skipped)} left out: nothing to coach)"
    if action["type"] == "start_playbook" and workers and all(w.get("left_out") for w in workers):
        needs.append("workers")
        summary = f"{action['label']}: none of these Connect Workers can be messaged now"
    if not workers:
        # Every worker asked for had nothing red or yellow: there is nothing to run.
        needs.append("workers")
        summary = f"{action['label']}: nothing to coach -- no indicator is off target or on watch"
    if action["type"] == "start_ocs_outreach" and len(workers) == 1:
        from connect_labs.utils.dimagi_user import is_dimagi_user

        # Whether the page may offer "send to me instead": the QA redirect is for
        # Dimagi staff, one worker at a time (``_check_deliver_to``).
        out["qa_redirect"] = is_dimagi_user(user)
        if out["qa_redirect"]:
            from connect_labs.workflow import qa_recipient

            # "Send to me" without typing: the PersonalID username this person keeps in Labs.
            out["my_personalid"] = qa_recipient.saved(user) or None
    if args.get(DELIVER_TO):
        # Said once, in the dialog's banner -- not repeated in the title.
        out[DELIVER_TO] = args[DELIVER_TO]
    result = {
        "action": key,
        "type": action["type"],
        "label": action["label"],
        "summary": summary,
        "workers": workers,
        "arguments": args,
        "needs": needs,
        **({"skipped": skipped} if skipped else {}),
        **out,
    }
    if not needs:
        # `n` makes each token its own: spending one never blocks a later preview of the
        # same send (a deliberate resend), which a digest-keyed spend did for 15 minutes
        # and the View read as "stale" in a loop (2026-10-09).
        result["confirm"] = signing.dumps(
            {"d": _digest(user.pk, _subject(run), key, args), "n": secrets.token_urlsafe(9)},
            salt=_CONFIRM_SALT,
            compress=True,
        )
        result["confirm_expires_in"] = CONFIRM_MAX_AGE_SECONDS
    return result


def _preview_connect_task_type(user, run, args: dict, needs: list, out: dict) -> dict | None:
    """The Connect task type a ``create_connect_task`` preview names, read as the person.
    One the opportunity does not have (or that is inactive) leaves the preview with
    ``needs: task_type`` and no confirm, so nothing is assigned to a type nobody saw."""
    from connect_labs.labs.connect_tokens import ConnectTokenError, get_valid_access_token
    from connect_labs.workflow import connect_tasks

    opp_ids = sorted({int(item["key"].split("::", 1)[0]) for item in args["workers"]})
    wanted = args.get("task_type_id") or args.get("task_type_name")
    try:
        token = get_valid_access_token(user)
        found = [
            connect_tasks.find_task_type(
                token, opp, task_type_id=args.get("task_type_id"), name=args.get("task_type_name")
            )
            for opp in opp_ids
        ]
    except (ConnectTokenError, connect_tasks.ConnectTaskError) as e:
        needs.append("task_type")
        out["task_type_error"] = getattr(e, "public_message", None) or "Could not read Connect's task types."
        return None
    if not all(found):
        needs.append("task_type")
        out["unknown_task_type"] = wanted
        return None
    if len({str(t.get("task_type_id")) for t in found}) > 1:
        # One uuid is sent for every worker: workers on opportunities whose same-named types
        # differ are assigned one opportunity at a time.
        needs.append("task_type")
        out["task_type_error"] = (
            "These workers' opportunities each have their own task type; assign one opportunity at a time."
        )
        return None
    task_type = found[0]
    # What is assigned is the id the person saw named here; the commit is bound to it.
    args["task_type_id"] = str(task_type.get("task_type_id"))
    out["connect_task_type"] = {
        "task_type_id": str(task_type.get("task_type_id")),
        "name": task_type.get("name") or "",
        "mode": task_type.get("mode") or "",
    }
    out["due_date"] = args["due_date"]
    return task_type


def commit(
    user,
    *,
    wda,
    run,
    definition,
    key: str,
    arguments: Any,
    confirm: str,
    via: str,
    actor: str = "",
    request=None,
    briefing=None,
    restricted=False,
):
    """Record and queue the action a preview described. ``arguments`` must be what
    that preview returned as ``arguments`` (or resolve to it); ``confirm`` is its
    token, and is spent."""
    from django.db import transaction

    from connect_labs.workflow.models import WorkflowActionExecution
    from connect_labs.workflow.tasks import execute_workflow_action

    action = find_action(definition, key)
    roster = run_roster(wda, run, definition)
    briefing, cases, pictures = _readers(user, wda, run, definition, roster, briefing, request, restricted)
    _refuse_run_only(run, action, arguments)
    args = resolve_arguments(action, arguments, roster, user=user, briefing=briefing, pictures=pictures, cases=cases)
    _check_page_prompts(run, args, roster)
    if action["type"] == "start_playbook":
        _playbook_args(run, args)
    if not args["workers"]:
        raise ActionError("nothing_to_do", "None of these workers has an indicator off target or on watch.")
    try:
        signed = signing.loads(confirm or "", salt=_CONFIRM_SALT, max_age=CONFIRM_MAX_AGE_SECONDS)
    except signing.SignatureExpired as e:
        raise ActionError("confirm_expired", "That preview has expired. Preview again and confirm the new one.") from e
    except signing.BadSignature as e:
        raise ActionError("confirm_invalid", "`confirm` is not a token from a preview of this action.") from e
    if signed.get("d") != _digest(user.pk, _subject(run), key, args):
        raise ActionError(
            "confirm_mismatch",
            "These arguments are not the ones that were previewed. Preview again and confirm what is shown.",
        )
    # Single use: a confirmed preview runs once, however many times it is sent. Keyed on the
    # token's own nonce (a token minted before nonces were added falls back to its digest).
    if not cache.add(f"wf-action-confirm:{signed.get('n') or signed['d']}", 1, CONFIRM_MAX_AGE_SECONDS):
        raise ActionError("confirm_used", "That preview was already confirmed and run.")

    execution = WorkflowActionExecution.objects.create(
        user=user,
        via=via,
        actor=(actor or "")[:100],
        definition_id=definition.id,
        run_id=run.id,
        page_scope=run.label if is_page_scope(run) else "",
        opportunity_id=run.opportunity_id,
        program_id=getattr(run, "program_id", None),
        action_key=key,
        action_type=action["type"],
        arguments=args,
    )
    transaction.on_commit(lambda: execute_workflow_action.delay(execution.pk))
    if args.get(DELIVER_TO):
        from connect_labs.workflow import qa_recipient

        # The username a person sent a test to is theirs: remember it for "Send to me".
        qa_recipient.save(user, args[DELIVER_TO], request=request)
    return execution


def ocs_connected(user) -> bool:
    """Whether this person's Labs account holds a working Open Chat Studio connection --
    what every coaching send needs (Labs starts the conversation with it). Checked up
    front by the coaching View, so a person is asked to connect before anything else."""
    from connect_labs.labs.integrations.ocs.api_client import OCSDataAccess

    client = OCSDataAccess(user=user)
    try:
        return bool(client.check_token_valid())
    except Exception:  # noqa: BLE001 -- an unreachable OCS reads as "connect again"
        logger.warning("Could not check the OCS connection for user %s", user.pk, exc_info=True)
        return False
    finally:
        client.close()


def _ocs_bots(user, request) -> list[dict] | None:
    """The OCS bots this person can use, or None when they have not connected OCS."""
    from connect_labs.labs.integrations.ocs.api_client import OCSDataAccess

    client = OCSDataAccess(request, user=user) if request is not None else OCSDataAccess(user=user)
    try:
        if not client.check_token_valid():
            return None
        bots = [
            {"id": e.get("public_id") or str(e.get("id")), "name": e.get("name") or ""}
            for e in client.list_experiments()
        ]
    except Exception:  # noqa: BLE001 -- an unreachable OCS reads as "connect again"
        logger.warning("Could not list OCS bots for user %s", user.pk, exc_info=True)
        return None
    finally:
        client.close()
    _remember_bot_names(bots)
    return bots


def _remember_bot_names(bots: list[dict]) -> None:
    from django.core.cache import cache

    try:
        cache.set_many({_BOT_NAME_CACHE_KEY.format(b["id"]): b["name"] for b in bots if b["name"]}, _BOT_NAME_TTL)
    except Exception:  # noqa: BLE001 -- a name for display only
        logger.warning("Could not cache OCS bot names", exc_info=True)


def _cached_bot_name(bot_id: str) -> str | None:
    from django.core.cache import cache

    try:
        return cache.get(_BOT_NAME_CACHE_KEY.format(bot_id))
    except Exception:  # noqa: BLE001 -- a name for display only
        return None


# ---------------------------------------------------------------------------
# Execution (background)
# ---------------------------------------------------------------------------


def execute(execution_id: int) -> None:
    """Carry out a queued action, worker by worker, recording each as it goes.

    Safe to re-run (a redelivered task): a worker already done is skipped, and a
    worker whose task was made but whose conversation failed keeps its task.
    """
    from django.utils import timezone

    from connect_labs.labs.connect_tokens import ConnectTokenError, get_valid_access_token
    from connect_labs.workflow.models import WorkflowActionExecution

    Status = WorkflowActionExecution.Status
    execution = WorkflowActionExecution.objects.select_related("user").get(pk=execution_id)
    if execution.status in (Status.COMPLETED, Status.COMPLETED_WITH_ERRORS, Status.FAILED):
        return
    execution.status = Status.RUNNING
    execution.save(update_fields=["status"])

    try:
        connect_token = get_valid_access_token(execution.user)
    except ConnectTokenError as e:
        execution.status = Status.FAILED
        execution.error = f"No usable Connect login for {execution.user.username}: {e}"
        execution.finished_at = timezone.now()
        execution.save(update_fields=["status", "error", "finished_at"])
        return

    from connect_labs.tasks.ai_sessions import SYNTHETIC_BOT

    ocs = None
    if ACTION_TYPES[execution.action_type].uses_ocs and execution.arguments.get("bot") != SYNTHETIC_BOT:
        from connect_labs.labs.integrations.ocs.api_client import OCSDataAccess

        ocs = OCSDataAccess(user=execution.user)
    try:
        for item in execution.arguments.get("workers") or []:
            prior = (execution.results or {}).get(item["key"]) or {}
            if prior.get("status") == "ok":
                continue
            result = _execute_item(execution, item, prior, connect_token, ocs)
            execution.results = {
                **(execution.results or {}),
                item["key"]: {**result, "at": timezone.now().isoformat()},
            }
            execution.save(update_fields=["results"])
    finally:
        if ocs is not None:
            ocs.close()

    if execution.action_type == "create_connect_task":
        # Before the status says done: a page that re-reads its tasks once the action
        # finishes must find the assigned_tasks cache already cold, not the stale one.
        from connect_labs.workflow.connect_task_freshness import refresh_after_new_tasks

        refresh_after_new_tasks(execution, connect_token)

    failed = any((execution.results.get(k) or {}).get("status") != "ok" for k in execution.worker_keys())
    execution.status = Status.COMPLETED_WITH_ERRORS if failed else Status.COMPLETED
    execution.finished_at = timezone.now()
    execution.save(update_fields=["status", "finished_at"])


def _execute_item(execution, item: dict, prior: dict, connect_token: str, ocs) -> dict:
    """One worker, by the action's TYPE (``ACTION_TYPES[type].execute``). Never raises."""
    from connect_labs.labs.synthetic.access import labs_only_scope_denied_reason
    from connect_labs.tasks.data_access import TaskDataAccess
    from connect_labs.workflow.agent_sharing import split_worker_key

    user = execution.user
    opportunity_id, username = split_worker_key(item["key"])
    denied = labs_only_scope_denied_reason(user, opportunity_id=opportunity_id)
    if denied:
        return {"status": "failed", "error": denied}

    tda = None
    record: dict = {}
    try:
        # Scoped to the WORKER's opportunity: a program report spans several, and a
        # task belongs to the one its worker delivers in.
        tda = TaskDataAccess(user=user, access_token=connect_token, opportunity_id=opportunity_id)
        ACTION_TYPES[execution.action_type].execute(
            WorkerContext(
                execution=execution,
                item=item,
                prior=prior,
                opportunity_id=opportunity_id,
                username=username,
                tasks=tda,
                ocs=ocs,
                record=record,
            )
        )
        return {**record, "status": "ok"}
    except Exception as e:  # noqa: BLE001 -- reported per worker; the rest carry on
        logger.warning("action %s: %s failed for %s", execution.pk, execution.action_type, item["key"], exc_info=True)
        return {**record, "status": "failed", "error": _plain_error(e)}
    finally:
        if tda is not None:
            tda.close()


def _plain_error(e: Exception) -> str:
    from connect_labs.labs.integrations.ocs.api_client import OCSAPIError

    if isinstance(e, OCSAPIError):
        # OCS's own reason, written to be shown (e.g. "Failed to create channel: Participant
        # not found in CommCare Connect") -- the person and the agent need it to act; the
        # generic line alone hid it (2026-10-09, execution 13).
        detail = (getattr(e, "detail", "") or "").strip()
        return (
            f"Open Chat Studio refused the request: {detail[:200]}"
            if detail
            else "Open Chat Studio refused the request"
        )
    if getattr(e, "status_code", None) == 404:
        return "Not found, or no access to this opportunity"
    if getattr(e, "public_message", None):
        # Written to be shown (labs Messaging: why a worker was left out, or messaging is off).
        return str(e.public_message)[:300]
    return type(e).__name__
