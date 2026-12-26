"""connect_web_* MCP tools: drive Connect Web -- the worker app on the web -- as an agent.

An agent checks a pool worker out (`connect_web_checkout`), then does what the worker's Android
app does: lists opportunities, reads progress, starts learning, claims, confirms payments, and
fills in Learn and Deliver forms on Formplayer -- so ACE can test an app without an emulator.

The rules are Connect Web's own, unchanged:

* **Who:** the same people as its pages (`access.can_use`: Dimagi staff, plus
  ``CONNECT_WEB_ALLOWED_EMAILS``). Not reachable by a restricted ("no user visit data") call.
* **As whom:** the worker of the caller's checkout. An agent passes ``holder`` to
  `connect_web_checkout` and gets a ``checkout`` handle it passes to every later call, so concurrent
  sessions of ONE labs user (every ACE session is ACE's labs user) each hold their own worker; a
  call on an ended handle fails ``CHECKOUT_LOST`` naming the new holder (ace#3631). Without a handle
  a call uses the user's default checkout -- the same `WorkerSession` the pages use, so a checkout
  made here shows on the worker picker and the other way round.
* **What:** every call goes through `service` and the form-engine bridge (`engine`, `formplayer`),
  so the opportunity must be the worker's own, a deliver app needs a claim, and a form session id
  is accepted only if a navigation in this checkout opened it (`FormSession`).
* **Never** a PersonalID or HQ token, a domain or a build id in a result, nor an HQ username except
  inside a form's own instance XML (`connect_web_form_instance`).

Screens are rendered compactly (`screens.py`): a menu's items and a case list's rows carry the
``select`` value to pass to `connect_web_form_select` with the screen's ``path``; a form's questions
carry ``ix``, label, type, choices (1-based), required, the current answer and any error.
"""

from __future__ import annotations

from typing import Any

from connect_labs.mcp.tool_registry import MCPToolError, register

from . import api, canopy_lease, engine, messaging, screens, service, surfaces, work_areas
from .access import can_use
from .errors import (
    ConnectWebError,
    GuardRefused,
    InvalidInput,
    NotConfigured,
    ServiceError,
    WorkerUnavailable,
    user_message,
)
from .models import PoolWorker, WorkerSession

DENIED = "Connect Web is open to Dimagi staff and people it has been opened to."
NO_WORKER = "Check a worker out first (connect_web_checkout); connect_web_workers lists the pool."
NO_DEFAULT_WORKER = (
    "You have no default checkout, but you hold handled ones: pass `checkout` (the handle "
    "connect_web_checkout returned) to act as that worker."
)

_OPP = {"type": "string", "description": "The opportunity's Connect uuid (opportunity_id) or numeric id."}
_KIND = {"type": "string", "enum": ["learn", "deliver"], "description": "Which app: learn or deliver."}
_SESSION = {"type": "string", "description": "The form's session_id, from the form screen."}
_CHECKOUT = {
    "type": "string",
    "description": (
        "Your checkout handle, from connect_web_checkout(holder=...). Pass it on every call so you act as "
        "YOUR worker even when other sessions of your labs user check workers out; if that checkout has "
        "ended the call fails CHECKOUT_LOST (naming who holds the worker now) instead of acting as another "
        "worker. Omit it to use your default checkout (the Connect Web pages')."
    ),
}
#: Cases per case-list page (the player's CASES_PER_PAGE, static/connect_web/state.ts).
CASES_PER_PAGE = 10


def _allowed(user) -> None:
    if not can_use(user):
        raise MCPToolError("PERMISSION_DENIED", DENIED)


def _session(user, checkout=None) -> WorkerSession:
    """The checkout a call acts as: the handle's (`checkout`), else the user's default one."""
    _allowed(user)
    if checkout not in (None, ""):
        session = _call(service.handled_session, user, checkout)
    else:
        session = service.current_session(user)
        if session is None:
            handled = WorkerSession.objects.filter(user=user, ended_at__isnull=True, handle__isnull=False).exists()
            raise MCPToolError("NO_WORKER", NO_DEFAULT_WORKER if handled else NO_WORKER)
    _call(service.touch, session)  # in use: keeps the checkout (and its canopy lease) from looking idle
    return session


def _error(exc: ConnectWebError) -> MCPToolError:
    """A Connect Web failure as an MCP error: its plain-language message, code and retryable."""
    _status, retryable = api._status_for(exc)
    if isinstance(exc, InvalidInput):
        kind = "BAD_REQUEST"
    elif isinstance(exc, NotConfigured):
        kind = "NOT_CONFIGURED"
    elif isinstance(exc, GuardRefused | WorkerUnavailable):
        kind = "CONFLICT"
    elif exc.error_code in ("NO_OPPORTUNITY_ACCESS", "NO_CHANNEL"):
        kind = "NOT_FOUND"
    elif isinstance(exc, ServiceError):
        kind = "UPSTREAM_ERROR"
    else:
        kind = "BAD_REQUEST"
    return MCPToolError(
        kind, user_message(exc), {"error_code": exc.error_code or type(exc).__name__, "retryable": retryable}
    )


def _call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except ConnectWebError as exc:
        raise _error(exc) from None


# ---------------------------------------------------------------------------
# The pool
# ---------------------------------------------------------------------------


def _worker_row(worker: PoolWorker, held: WorkerSession | None, user, canopy: dict | None = None) -> dict[str, Any]:
    row: dict[str, Any] = {"worker_id": worker.pk, "name": worker.display_name}
    # canopy-web's word on the same account (one lock with device sessions): null when the worker
    # has no slot in the pool or canopy is off / unreachable.
    view = canopy_lease.worker_view(worker, canopy)
    row["canopy"] = (
        {
            "slot": view["slot"],
            "reservation": view["reservation"],
            "held_by": view["held_by"] or None,
            "held_elsewhere": view["held_elsewhere"],
        }
        if view
        else None
    )
    if held is None:
        row["state"] = "in_use_elsewhere" if view and view["held_elsewhere"] else "available"
    elif held.user_id == user.pk and held.is_default:
        row["state"] = "checked_out_by_you"
    else:
        # Someone else's checkout, or one of your own handled ones (another agent session of your
        # labs user): either way not yours to act through without its handle.
        row.update(
            {
                "state": "in_use",
                "held_by": service.display_user(held.user),
                "last_used_at": held.last_used_at.isoformat(timespec="seconds"),
                "can_take_over": service.can_take_over(held),
            }
        )
        if held.holder:
            row["holder"] = held.holder
        if held.user_id == user.pk:
            row["your_labs_user"] = True
    if worker.sign_in_blocked_reason:
        row["sign_in_paused"] = worker.sign_in_blocked_reason
    return row


@register(
    name="connect_web_workers",
    description=(
        "Connect Web's pool of Connect test workers, and who has each checked out (held_by, and the "
        "agent `holder` of a handled checkout). Pick one for connect_web_checkout. A worker in use by "
        "anyone else -- including another session of your own labs user -- can be taken over only "
        "once idle (can_take_over). Each worker's `canopy` is canopy-web's test-worker pool, the one "
        "lock device sessions share: {slot, reservation: {name, reason, expires_at, holders} | null, "
        "held_by, held_elsewhere}; held_elsewhere (state in_use_elsewhere) means a device session or "
        "another canopy holder has the account -- don't check it out. A reserved worker is checked "
        "out with connect_web_checkout(reservation=<its name>). `canopy` is null for a worker not in "
        "the pool or when canopy can't be reached."
    ),
    input_schema={"type": "object", "properties": {}, "additionalProperties": False},
)
def connect_web_workers(user) -> dict[str, Any]:
    _allowed(user)
    held = {s.pool_worker_id: s for s in WorkerSession.objects.filter(ended_at__isnull=True).select_related("user")}
    canopy = canopy_lease.listing()
    workers = [_worker_row(w, held.get(w.pk), user, canopy) for w in PoolWorker.objects.filter(active=True)]
    mine = service.current_session(user)
    return {"workers": workers, "checked_out": mine.pool_worker.display_name if mine else None}


@register(
    name="connect_web_checkout",
    description=(
        "Act as a pool worker (by worker_id or name). AGENTS: pass `holder` (who you are, e.g. 'ace "
        "edesia-demo reset') and you get a `checkout` handle of your own -- pass it to every other "
        "connect_web_* call. Several sessions of one labs user then each hold their own worker, and "
        "a call whose checkout has ended fails CHECKOUT_LOST instead of acting as someone else's "
        "worker. Without `holder` this is your default checkout, shared with the Connect Web pages, "
        "and it ends the default worker you had. Passing `checkout` moves that handled checkout to "
        "this worker. A worker held by anyone else (another of your own sessions included) is "
        "refused, naming the holder, unless take_over=true and their checkout is idle. The checkout "
        "also takes canopy-web's test-worker lease on the worker (one lock with device sessions): a "
        "worker canopy says is held elsewhere or reserved is refused WORKER_HELD naming the holder "
        "or the reservation; pass `reservation` to act for a reservation you belong to. Everything "
        "you do lands in the worker's REAL Connect opportunities."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "worker": {"type": ["string", "integer"], "description": "worker_id or name from connect_web_workers."},
            "take_over": {"type": "boolean", "default": False},
            "holder": {
                "type": "string",
                "maxLength": 120,
                "description": "Who this checkout is for (shown in connect_web_workers). Gives you a handle.",
            },
            "checkout": _CHECKOUT,
            "reservation": {
                "type": "string",
                "maxLength": 60,
                "description": (
                    "Act for this canopy-web reservation (its name, from connect_web_workers canopy.reservation). "
                    "Needed to check out a reserved worker; you must be one of its holders."
                ),
            },
        },
        "required": ["worker"],
        "additionalProperties": False,
    },
    is_write=True,
)
def connect_web_checkout(
    user, worker, take_over=False, holder=None, checkout=None, reservation=None
) -> dict[str, Any]:
    _allowed(user)
    found = None
    if isinstance(worker, int) or str(worker).strip().isdigit():
        found = PoolWorker.objects.filter(pk=int(worker), active=True).first()
    if found is None:
        found = PoolWorker.objects.filter(display_name__iexact=str(worker).strip(), active=True).first()
    if found is None:
        raise MCPToolError("NOT_FOUND", f"No active pool worker {worker!r}; connect_web_workers lists them.")
    session = _call(
        service.check_out,
        user,
        found,
        take_over=bool(take_over),
        holder=holder or None,
        checkout=checkout or None,
        reservation=reservation or None,
    )
    out: dict[str, Any] = {
        "checked_out": found.display_name,
        "worker_id": found.pk,
        "since": session.started_at.isoformat(),
    }
    if session.handle is not None:
        out["checkout"] = str(session.handle)
        out["holder"] = session.holder
    out["canopy"] = (
        {
            "slot": session.canopy_slot,
            "lease_id": session.canopy_lease_id,
            "reservation": session.canopy_reservation or None,
        }
        if session.canopy_lease_id
        else None
    )
    return out


@register(
    name="connect_web_release",
    description=(
        "Stop acting as a worker: the handled checkout `checkout`, else your default one (the "
        "worker's sign-in stays on the worker for next time). Releasing a handle that has already "
        "ended reports released=null and what became of it."
    ),
    input_schema={"type": "object", "properties": {"checkout": _CHECKOUT}, "additionalProperties": False},
    is_write=True,
)
def connect_web_release(user, checkout=None) -> dict[str, Any]:
    _allowed(user)
    if checkout not in (None, ""):
        try:
            session = service.handled_session(user, checkout)
        except ConnectWebError as exc:
            return {"released": None, "note": user_message(exc)}
    else:
        session = service.current_session(user)
    if session is None:
        return {"released": None}
    service.release(session)
    return {"released": session.pool_worker.display_name}


# ---------------------------------------------------------------------------
# Opportunities
# ---------------------------------------------------------------------------


def _opportunity_card(item: dict) -> dict[str, Any]:
    opp = item["opp"]
    card = {
        "id": opp.get("id"),
        "opportunity_id": opp.get("opportunity_id"),
        "name": opp.get("name"),
        "organization": opp.get("organization"),
        "stage": item["stage"],
        "progress": f"{item['progress_done']}/{item['progress_total'] or '?'} {item['progress_unit']}",
        "claimed": bool(opp.get("claim")),
        "end_date": opp.get("end_date"),
        "learn_app": (opp.get("learn_app") or {}).get("name"),
        "deliver_app": (opp.get("deliver_app") or {}).get("name"),
    }
    if item["suspended"]:
        card["suspended"] = True
    return card


@register(
    name="connect_web_opportunities",
    description="Your checked-out worker's Connect opportunities: stage (learn / claimed / deliver) and progress.",
    input_schema={"type": "object", "properties": {"checkout": _CHECKOUT}, "additionalProperties": False},
)
def connect_web_opportunities(user, checkout=None) -> dict[str, Any]:
    session = _session(user, checkout)
    items = _call(service.list_opportunities, session)
    return {"worker": session.pool_worker.display_name, "opportunities": [_opportunity_card(i) for i in items]}


@register(
    name="connect_web_opportunity",
    description=(
        "One opportunity as the worker sees it: learn modules (done or not), assessments, whether it "
        "can be claimed, and once claimed its deliveries and payments (payment_id for "
        "connect_web_confirm_payment). Read it again after a submit to see Connect's progress move."
    ),
    input_schema={
        "type": "object",
        "properties": {"checkout": _CHECKOUT, "opportunity_id": _OPP},
        "required": ["opportunity_id"],
    },
)
def connect_web_opportunity(user, opportunity_id, checkout=None) -> dict[str, Any]:
    session = _session(user, checkout)
    detail = _call(service.opportunity_detail, session, str(opportunity_id))
    opp, learn = detail["opp"], detail["learn"]
    latest = learn.get("latest_assessment") or {}
    out: dict[str, Any] = {
        **_opportunity_card({**detail, "opp": opp}),
        "description": screens._text(opp.get("short_description") or opp.get("description"), 500),
        "learn": {
            "modules": [{"name": m["name"], "done": m["done"]} for m in learn["modules"]],
            "modules_done": learn["modules_done"],
            "modules_total": learn["modules_total"],
            "assessments": len(learn["assessments"]),
            "latest_score": latest.get("score"),
            "passed": learn["passed"],
            "complete": learn["complete"],
        },
        "can_claim": detail["can_claim"],
    }
    seats = _worker_seats(opp)
    if seats is not None and not detail["claimed"]:
        # Connect refuses a claim once the claims made so far leave less than one worker's budget
        # (OPPORTUNITY_FULL), and tells a worker nothing about them: check this before the learning.
        out["claim_budget"] = (
            f"the budget covers {seats} worker{'s' if seats != 1 else ''} in all; "
            "a claim is refused once that many have claimed"
        )
    if detail["claimed"]:
        statuses: dict[str, int] = {}
        for d in detail["deliveries"]:
            key = str(d.get("status") or "pending")
            statuses[key] = statuses.get(key, 0) + 1
        out["delivery"] = {
            "visits": len(detail["deliveries"]),
            "statuses": statuses,
            "accrued": (detail["delivery"] or {}).get("payment_accrued"),
            "max_payments": (detail["delivery"] or {}).get("max_payments"),
            "recent": [
                {
                    "visit_date": d.get("visit_date"),
                    "unit": d.get("deliver_unit_name"),
                    "entity": d.get("entity_name"),
                    "status": d.get("status"),
                    "flags": list((d.get("flags") or {}).values()),
                }
                for d in detail["deliveries"][-10:]
            ],
        }
        out["payments"] = [
            {
                "payment_id": p["confirm_id"],
                "amount": p["amount"],
                "date_paid": p["date_paid"],
                "state": p["state"],
            }
            for p in detail["payments"]
        ]
    return out


#: Vertices of a work area's outline in a result (the shape, not every surveyed point).
WORK_AREA_OUTLINE = 24


@register(
    name="connect_web_work_areas",
    description=(
        "The worker's Connect work areas (microplanning) in a claimed opportunity, as the worker's "
        "phone has them: each `work-area` case's name, status (NOT_VISITED, VISITED, "
        "EXPECTED_VISIT_REACHED, REQUEST_FOR_INACCESSIBLE, INACCESSIBLE, EXCLUDED, UNASSIGNED), "
        "centroid [lat, lon], a simplified outline, expected visits, buildings and ward/LGA/state; "
        "plus counts by status. Empty when the opportunity doesn't use work areas. Open one in the "
        "deliver app with connect_web_form_select (its `case_id` is the case-list row's `select`)."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "checkout": _CHECKOUT,
            "opportunity_id": _OPP,
            "fresh": {"type": "boolean", "default": False, "description": "Re-read HQ, not labs' 5-minute cache."},
        },
        "required": ["opportunity_id"],
        "additionalProperties": False,
    },
)
def connect_web_work_areas(user, opportunity_id, fresh=False, checkout=None) -> dict[str, Any]:
    session = _session(user, checkout)
    areas = _call(work_areas.for_opportunity, session, str(opportunity_id), fresh=bool(fresh))
    rows = []
    for a in areas:
        row = {k: a[k] for k in ("case_id", "name", "status", "status_label", "centroid") if a.get(k) is not None}
        for k in ("expected_visit_count", "building_count", "ward", "lga", "state", "group"):
            if a.get(k) not in (None, ""):
                row[k] = a[k]
        if a["polygons"]:
            outer = [tuple(p) for p in a["polygons"][0][0]]
            row["outline"] = [screens._round(p) for p in screens.geo.simplify(outer, WORK_AREA_OUTLINE)]
            row["vertices"] = len(outer) - 1
        rows.append(row)
    return {"work_areas": rows, "counts": work_areas.summary(areas), "total": len(rows)}


def _worker_seats(opp: dict) -> int | None:
    """How many workers the opportunity's budget covers (total budget / one worker's), if Connect says."""
    try:
        total, per_worker = float(opp.get("total_budget")), float(opp.get("budget_per_user"))
    except (TypeError, ValueError):
        return None
    return int(total // per_worker) if per_worker > 0 and total >= 0 else None


@register(
    name="connect_web_start_learning",
    description=(
        "Accept the opportunity's invite and set up the learn app for the worker (Connect's "
        "start_learn_app). Then open it with connect_web_form_open(app_kind='learn')."
    ),
    input_schema={
        "type": "object",
        "properties": {"checkout": _CHECKOUT, "opportunity_id": _OPP},
        "required": ["opportunity_id"],
    },
    is_write=True,
)
def connect_web_start_learning(user, opportunity_id, checkout=None) -> dict[str, Any]:
    session = _session(user, checkout)
    _call(service.start_learning, session, str(opportunity_id))
    return {"started": True, "next": "connect_web_form_open(opportunity_id, 'learn')"}


@register(
    name="connect_web_claim",
    description=(
        "Claim the opportunity, as the app does once learning is complete (every module done and an "
        "assessment passed; refused otherwise). Then deliver with connect_web_form_open(app_kind='deliver')."
    ),
    input_schema={
        "type": "object",
        "properties": {"checkout": _CHECKOUT, "opportunity_id": _OPP},
        "required": ["opportunity_id"],
    },
    is_write=True,
)
def connect_web_claim(user, opportunity_id, checkout=None) -> dict[str, Any]:
    session = _session(user, checkout)
    created = _call(service.claim, session, str(opportunity_id))
    return {"claimed": True, "newly_claimed": bool(created)}


@register(
    name="connect_web_confirm_payment",
    description=(
        "Confirm (confirmed=true) or dispute (confirmed=false) that the worker received a payment "
        "(payment_id from connect_web_opportunity)."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "checkout": _CHECKOUT,
            "opportunity_id": _OPP,
            "payment_id": {"type": ["string", "integer"]},
            "confirmed": {"type": "boolean", "default": True},
        },
        "required": ["opportunity_id", "payment_id"],
        "additionalProperties": False,
    },
    is_write=True,
)
def connect_web_confirm_payment(user, opportunity_id, payment_id, confirmed=True, checkout=None) -> dict[str, Any]:
    session = _session(user, checkout)
    payment = str(payment_id).strip()
    if not payment:
        raise MCPToolError("BAD_REQUEST", "Give the payment_id from connect_web_opportunity.")
    _call(service.confirm_payment, session, payment, bool(confirmed), opportunity_id=str(opportunity_id))
    return {"payment_id": payment, "confirmed": bool(confirmed)}


# ---------------------------------------------------------------------------
# Forms
# ---------------------------------------------------------------------------


@register(
    name="connect_web_form_open",
    description=(
        "Open the opportunity's learn or deliver app on Formplayer, as the worker, and return the first "
        "screen: a menu (items), a case list (rows, actions) or a form (questions). Pick with "
        "connect_web_form_select, passing the screen's path and an item's/row's `select`. Deliver "
        "needs a claim. The first open per worker can take ~10-60 s (Formplayer installs the app)."
    ),
    input_schema={
        "type": "object",
        "properties": {"checkout": _CHECKOUT, "opportunity_id": _OPP, "app_kind": _KIND},
        "required": ["opportunity_id", "app_kind"],
        "additionalProperties": False,
    },
)
def connect_web_form_open(user, opportunity_id, app_kind, checkout=None) -> dict[str, Any]:
    session = _session(user, checkout)
    result, _ = _call(engine.navigate, session, str(opportunity_id), app_kind, [], start=True)
    return screens.render_navigation(result, [])


@register(
    name="connect_web_form_select",
    description=(
        "Pick a menu item, a case (its row's `select`, the case id) or a case-list action (`action 0`) "
        "on the screen you are on: give that screen's `path` and the `select` value. Returns the next "
        "screen; a form once one opens. Without selection, reloads `path` (with page/search for a case list)."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "checkout": _CHECKOUT,
            "opportunity_id": _OPP,
            "app_kind": _KIND,
            "selection": {"type": "string", "description": "An item's / row's / action's `select` value."},
            "path": {
                "type": "array",
                "items": {"type": "string"},
                "description": "The current screen's `path` (omit or [] at the app's root menu).",
            },
            "page": {"type": "integer", "minimum": 0, "description": "Case list page (0-based)."},
            "search": {"type": "string", "description": "Case list search text."},
        },
        "required": ["opportunity_id", "app_kind"],
        "additionalProperties": False,
    },
)
def connect_web_form_select(
    user, opportunity_id, app_kind, selection=None, path=None, page=None, search=None, checkout=None
) -> dict[str, Any]:
    session = _session(user, checkout)
    if path is not None and not isinstance(path, list):
        raise MCPToolError("BAD_REQUEST", "path is the screen's `path`: a list of strings.")
    selections = [str(s) for s in (path or [])]
    if selection not in (None, ""):
        selections.append(str(selection))
    if not selections and page is None and not search:
        result, _ = _call(engine.navigate, session, str(opportunity_id), app_kind, [])
        return screens.render_navigation(result, [])
    offset = None
    if page is not None:
        try:
            offset = int(page) * CASES_PER_PAGE  # Formplayer's offset counts cases, as the player sends it
        except (TypeError, ValueError):
            raise MCPToolError("BAD_REQUEST", "page is a number.") from None
    result, _ = _call(
        engine.navigate,
        session,
        str(opportunity_id),
        app_kind,
        selections,
        offset=offset,
        search_text=search,
        cases_per_page=CASES_PER_PAGE if offset is not None or search else None,
    )
    return screens.render_navigation(result, selections)


def _form_screen(session_id: str, tree: list | None, *, errors: dict[str, str] | None = None) -> dict:
    return screens.render_form({"session_id": session_id, "tree": tree or []}, errors=errors)


def _form_changes(session_id: str, before: list | None, after: list | None, ix: str, errors: dict[str, str]) -> dict:
    """What an answer changed, not the whole form: the answered question, the questions that appeared
    or changed (a relevance, a computed label such as a score), the ones that went, and what is still
    required. A 30-question assessment re-sent in full on every answer is ~20k tokens a time."""
    old = {q["ix"]: q for q in _form_screen(session_id, before)["questions"]}
    screen = _form_screen(session_id, after, errors=errors)
    now = {q["ix"]: q for q in screen["questions"]}
    out: dict[str, Any] = {}
    if ix in now:
        out["question"] = now[ix]
    appeared = [q for k, q in now.items() if k not in old and k != ix]
    changed = [q for k, q in now.items() if k in old and k != ix and q != old[k]]
    gone = [k for k in old if k not in now]
    if appeared:
        out["appeared"] = appeared
    if changed:
        out["changed"] = changed
    if gone:
        out["gone"] = gone
    out["required_unanswered"] = screen["required_unanswered"]
    if screen.get("note"):
        out["note"] = screen["note"]
    return out


#: Each answer is a call to Formplayer, and one tool call has a time limit.
MAX_ANSWERS = 25


def _same_question(meant: dict | None, there: dict | None) -> bool:
    """Is it the question the caller was shown at this ix? Its caption counts only when the form gives no id: a
    caption can hold an earlier answer ("How old is Amina?")."""

    def key(q):
        ids = (q.get("binding"), q.get("question_id"))
        return ids if any(ids) else q.get("caption")

    return meant is not None and there is not None and key(meant) == key(there)


def _answer_in_order(session, session_id: str, answers: list[dict], full_form: bool) -> dict[str, Any]:
    """Answer several questions, stopping at the first that isn't taken: a refused answer, or an ix that now
    names another question because an earlier answer added or removed one."""
    first = tree = _call(engine.form_session, session, session_id).get_tree()
    applied: list[str] = []
    errors: dict[str, str] = {}
    stopped, moved = None, False
    for item in answers:
        ix = str(item["ix"])
        moved = not _same_question(screens.find(first, ix), screens.find(tree, ix))
        if moved:
            stopped = {"ix": ix, "error": "This is not the question that had this ix. Read the ix values in `form`."}
            break
        try:
            result, tree = _call(engine.answer, session, session_id, ix, item["answer"])
        except MCPToolError as exc:
            if not applied:
                raise
            stopped = {"ix": ix, "error": exc.message}
            break
        result = result if isinstance(result, dict) else {}
        if result.get("status") == "validation-error":
            errors = {ix: screens._text(result.get("reason") or "That answer isn't allowed here.", 300)}
            stopped = {"ix": ix, "error": errors[ix]}
            break
        applied.append(ix)
    out: dict[str, Any] = {"accepted": stopped is None, "applied": applied}
    if stopped:
        out["stopped_at"] = stopped
    if full_form or moved:
        return {**out, "form": _form_screen(session_id, tree, errors=errors)}
    return {**out, **_form_changes(session_id, first, tree, stopped["ix"] if stopped else applied[-1], errors)}


@register(
    name="connect_web_form_answer",
    description=(
        "Answer one question of an open form (its ix). Answers: text; numbers; a select's 1-based "
        "choice number or its label; a multi-select's list of them; dates 'YYYY-MM-DD'; null clears. "
        "Returns accepted, the answered question, what the answer changed (questions that appeared, "
        "changed -- e.g. a computed score -- or went) and required_unanswered; full_form=true returns "
        "the whole form instead. A refused answer (a constraint) comes back with its reason. "
        "To answer several, send `answers` instead of ix and answer: they are applied in order, stopping at the "
        "first refused one or when an earlier answer moved the questions; `applied` says which are in."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "checkout": _CHECKOUT,
            "session_id": _SESSION,
            "ix": {"type": "string", "description": "The question's ix from the form screen."},
            "answer": {"description": "The answer (string, number, list, or null)."},
            "answers": {
                "type": "array",
                "minItems": 1,
                "maxItems": MAX_ANSWERS,
                "description": "Several answers, in the form's order, each with its ix from the same form screen.",
                "items": {
                    "type": "object",
                    "properties": {"ix": {"type": "string"}, "answer": {}},
                    "required": ["ix", "answer"],
                    "additionalProperties": False,
                },
            },
            "full_form": {
                "type": "boolean",
                "default": False,
                "description": "Return the whole form, not just what changed.",
            },
        },
        "required": ["session_id"],
        "additionalProperties": False,
    },
)
def connect_web_form_answer(
    user, session_id, ix=None, answer=None, full_form=False, checkout=None, answers=None
) -> dict[str, Any]:
    if (answers is None) == (ix is None):
        raise MCPToolError("INVALID_SCHEMA", "Send either ix with answer, or answers.")
    session = _session(user, checkout)
    if answers is not None:
        return _answer_in_order(session, session_id, answers, full_form)
    before = None if full_form else _call(engine.form_session, session, session_id).get_tree()
    result, tree = _call(engine.answer, session, session_id, ix, answer)
    ix = str(ix)
    status = result.get("status") if isinstance(result, dict) else None
    if status == "validation-error":
        reason = screens._text(result.get("reason") or "That answer isn't allowed here.", 300)
        out: dict[str, Any] = {"accepted": False, "ix": ix, "error": reason}
        if full_form:
            out["form"] = _form_screen(session_id, tree, errors={ix: reason})
        else:
            out.update(_form_changes(session_id, before, tree, ix, {ix: reason}))
        return out
    errors = {}
    for err_ix, err in (result.get("errors") or {}).items() if isinstance(result, dict) else []:
        errors[err_ix] = screens._text((err or {}).get("reason") if isinstance(err, dict) else err, 300)
    if full_form:
        return {"accepted": True, "form": _form_screen(session_id, tree, errors=errors)}
    return {"accepted": True, **_form_changes(session_id, before, tree, ix, errors)}


@register(
    name="connect_web_form_repeat",
    description=(
        "Add a repeat instance (action 'add', at the repeat's ix listed under the form's `repeats`) or "
        "remove one (action 'delete', at the instance's ix). Returns the form as it is now."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "checkout": _CHECKOUT,
            "session_id": _SESSION,
            "ix": {"type": "string"},
            "action": {"type": "string", "enum": ["add", "delete"]},
        },
        "required": ["session_id", "ix", "action"],
        "additionalProperties": False,
    },
)
def connect_web_form_repeat(user, session_id, ix, action, checkout=None) -> dict[str, Any]:
    session = _session(user, checkout)
    _result, tree = _call(engine.repeat, session, session_id, ix, action)
    return {"form": _form_screen(session_id, tree)}


@register(
    name="connect_web_form_submit",
    description=(
        "Submit the open form with every answer it holds, as the worker's phone would: it goes to "
        "CommCare HQ and on to Connect (REAL data). location is the form's GPS 'lat lon [altitude "
        "[accuracy]]' (a deliver form without one may be flagged 'GPS missing'). Returns submitted, "
        "HQ's message, or the questions that need attention. Connect's progress follows within a "
        "minute or so (connect_web_opportunity)."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "checkout": _CHECKOUT,
            "session_id": _SESSION,
            "location": {"type": "string", "description": "'lat lon [altitude [accuracy]]', optional."},
        },
        "required": ["session_id"],
        "additionalProperties": False,
    },
    is_write=True,
)
def connect_web_form_submit(user, session_id, location=None, checkout=None) -> dict[str, Any]:
    session = _session(user, checkout)
    row = _call(engine.form_session, session, session_id)
    tree = row.get_tree()
    result, row = _call(engine.submit, session, session_id, location)
    rendered = screens.render_submit(result if isinstance(result, dict) else {}, tree)
    rendered["opportunity_id"] = row.opportunity_id
    rendered["app_kind"] = row.app_kind
    return rendered


@register(
    name="connect_web_form_instance",
    description=(
        "Read the open form's instance XML as Formplayer holds it now (answers, case blocks and "
        "meta: instanceID, timeStart, userID, username), as a submit would send it before "
        "finalising (timeEnd is filled only at submit; a photo answer is its file name). Read-only: "
        "it never submits and the form stays open. Returns session_id, opportunity_id, app_kind, "
        "xmlns and instance_xml."
    ),
    input_schema={
        "type": "object",
        "properties": {"checkout": _CHECKOUT, "session_id": _SESSION},
        "required": ["session_id"],
        "additionalProperties": False,
    },
)
def connect_web_form_instance(user, session_id, checkout=None) -> dict[str, Any]:
    session = _session(user, checkout)
    result, row = _call(engine.instance, session, session_id)
    xml = result.get("output") if isinstance(result, dict) else None
    if not isinstance(xml, str) or not xml.strip():
        raise MCPToolError("UPSTREAM_ERROR", "The form engine returned no instance for this form.")
    xmlns = result.get("xmlns")
    return {
        "session_id": row.session_id,
        "opportunity_id": row.opportunity_id,
        "app_kind": row.app_kind,
        "xmlns": xmlns if isinstance(xmlns, str) else None,
        "instance_xml": xml,
    }


@register(
    name="connect_web_form_discard",
    description=(
        "Close an open form without submitting it: labs forgets the session, so nothing more can be "
        "answered or submitted on it (open the form again to start over). Nothing goes to HQ or "
        "Connect; only connect_web_form_submit sends a form."
    ),
    input_schema={
        "type": "object",
        "properties": {"checkout": _CHECKOUT, "session_id": _SESSION},
        "required": ["session_id"],
        "additionalProperties": False,
    },
    is_write=True,
)
def connect_web_form_discard(user, session_id, checkout=None) -> dict[str, Any]:
    session = _session(user, checkout)
    row = _call(engine.discard, session, session_id)
    return {
        "discarded": True,
        "session_id": row.session_id,
        "opportunity_id": row.opportunity_id,
        "app_kind": row.app_kind,
    }


# ---------------------------------------------------------------------------
# Messaging (PersonalID channels), as the worker's phone does it
# ---------------------------------------------------------------------------

_CHANNEL = {
    "type": "string",
    "description": "The channel's channel_id (or its exact name) from connect_web_messages_channels.",
}


def _synced(session: WorkerSession) -> str | None:
    """Sync with PersonalID now; a failure is reported, never fatal (the stored inbox is still read)."""
    try:
        messaging.sync(session, force=True)
    except ConnectWebError as exc:
        return user_message(exc)
    return None


@register(
    name="connect_web_messages_channels",
    description=(
        "Your checked-out worker's PersonalID messaging channels (labs, Open Chat Studio, Connect...): "
        "channel_id, name, consent, unread count and the last message, plus unread notification count. "
        "Syncs with PersonalID first, as the phone does. Read one with connect_web_messages_read."
    ),
    input_schema={"type": "object", "properties": {"checkout": _CHECKOUT}, "additionalProperties": False},
)
def connect_web_messages_channels(user, checkout=None) -> dict[str, Any]:
    session = _session(user, checkout)
    sync_error = _synced(session)
    out = {
        "worker": session.pool_worker.display_name,
        "channels": _call(messaging.list_channels, session),
        "unread": messaging.unread_counts(session),
    }
    if sync_error:
        out["sync_error"] = sync_error
    return out


@register(
    name="connect_web_messages_read",
    description=(
        "One channel's conversation as the worker sees it (decrypted by labs; newest 200, oldest "
        "first): direction in (to the worker) / out (from the worker), text, time, status, "
        "attachments. Marks the channel read. A channel that needs consent shows consent=false."
    ),
    input_schema={
        "type": "object",
        "properties": {"checkout": _CHECKOUT, "channel": _CHANNEL},
        "required": ["channel"],
        "additionalProperties": False,
    },
)
def connect_web_messages_read(user, channel, checkout=None) -> dict[str, Any]:
    session = _session(user, checkout)
    sync_error = _synced(session)
    out = _call(messaging.conversation, session, str(channel))
    if sync_error:
        out["sync_error"] = sync_error
    return out


@register(
    name="connect_web_messages_send",
    description=(
        "Send a text message as the worker on one of their channels: labs encrypts it with the "
        "channel's key and sends it through PersonalID to the channel's message server, exactly as "
        "the phone does. It reaches a REAL program's inbox (and may be answered by an agent)."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "checkout": _CHECKOUT,
            "channel": _CHANNEL,
            "text": {"type": "string", "minLength": 1, "maxLength": messaging.MAX_TEXT},
        },
        "required": ["channel", "text"],
        "additionalProperties": False,
    },
    is_write=True,
)
def connect_web_messages_send(user, channel, text, checkout=None) -> dict[str, Any]:
    session = _session(user, checkout)
    return {"message": _call(messaging.send, session, str(channel), str(text))}


@register(
    name="connect_web_messages_consent",
    description=(
        "Turn one of the worker's messaging channels on (consent=true) or off (false), as the phone's "
        "channel settings do. connect-id tells the channel's message server."
    ),
    input_schema={
        "type": "object",
        "properties": {"checkout": _CHECKOUT, "channel": _CHANNEL, "consent": {"type": "boolean"}},
        "required": ["channel", "consent"],
        "additionalProperties": False,
    },
    is_write=True,
)
def connect_web_messages_consent(user, channel, consent, checkout=None) -> dict[str, Any]:
    session = _session(user, checkout)
    return {"channel": _call(messaging.set_consent, session, str(channel), bool(consent))}


# ---------------------------------------------------------------------------
# Which surface draws an opportunity's or a person's pages (surfaces.py)
# ---------------------------------------------------------------------------


def _refresh_org_data(user) -> None:
    """Re-read the caller's Connect org tree into labs' cache (it is otherwise kept for an hour)."""
    from connect_labs.labs.integrations.connect.oauth import fetch_user_organization_data
    from connect_labs.mcp.connect_token import require_connect_token

    fetch_user_organization_data(require_connect_token(user), force_refresh=True, owner=user.username)


@register(
    name="connect_web_surface_set",
    description=(
        "Choose the surface Connect Web draws an opportunity's pages with (opportunity_id: its numeric Connect "
        "id) or one labs user's (username: overrides the opportunity's, for that person only). surface: "
        "'connect-default' (the Android app's screens) or 'aiki' (the worker-day design); '' clears "
        "it (inherit; the default is connect-default). Dimagi staff only. Stored in labs Settings (namespace "
        "connect_web), attributed and undoable with labs_config_undo; ?surface= in a URL still overrides it "
        "for one browser session. Returns the layer now in effect."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "surface": {"type": "string", "enum": ["", *surfaces.SURFACES]},
            "opportunity_id": {"type": "integer", "minimum": 1},
            "username": {"type": "string", "minLength": 1, "maxLength": 150},
        },
        "required": ["surface"],
        "additionalProperties": False,
    },
    is_write=True,
)
def connect_web_surface_set(user, surface, opportunity_id=None, username=None) -> dict[str, Any]:
    from connect_labs.mcp.tools.scope_config import _caller, _run
    from connect_labs.scope_config import service as config
    from connect_labs.scope_config.scopes import Scope

    _allowed(user)
    if (opportunity_id is None) == (username is None):
        raise MCPToolError("INVALID_SCHEMA", "Pass exactly one of opportunity_id and username.")
    scope = Scope.of("opportunity", opportunity_id) if opportunity_id is not None else Scope.of("user", username)

    def update():
        return _run(
            config.update,
            surfaces.NAMESPACE_KEY,
            scope,
            {"surface": surface or None},
            _caller(user),
            via="mcp:connect_web_surface_set",
        )

    try:
        got = update()
    except MCPToolError as exc:
        # labs keeps a person's Connect org tree for an hour, so an opportunity created a minute ago
        # (the Edesia demo reset makes a fresh one each time) reads as "not accessible". Ask Connect
        # again once and retry; a real refusal is refused again.
        if exc.code != "PERMISSION_DENIED" or opportunity_id is None:
            raise
        _refresh_org_data(user)
        got = update()
    return {
        "scope": got["scope"],
        "surface": (got["value"] or {}).get("surface") or surfaces.DEFAULT_SURFACE,
        "own": got["data"],
        "version": got["version"],
    }
