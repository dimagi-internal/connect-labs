"""The worker journey, driven on the server through the same code the UI uses: a regression check.

    result = journey.run()                       # pool worker "ACE Test 4", nothing submitted
    print(journey.format_table(result))

Each step goes through `service` and the form-engine bridge (`engine`, `formplayer`) exactly as a
page or the player's API would -- no browser, so no page or bundle is exercised beyond checking
the player's bundle is there. In order:

1. **checkout** the pool worker (configurable; default ``CONNECT_WEB_JOURNEY_WORKER``, "ACE Test 4")
   as the check's own labs user. A worker someone else holds is left alone (the run is *skipped*)
   unless ``take_over`` -- and then their checkout is put back afterwards.
2. **sign_in** (PersonalID, as `service.ensure_signed_in`), **opportunities** (Connect's list),
   **opportunity** (detail: learn and delivery progress).
3. **player_bundle**: the form player's JavaScript bundle is in the deployed static files.
4. For a **learn** and (once claimed) a **deliver** app: **open** the player
   (``navigate_menu_start``, resyncing the worker first as the player does), **walk** menus and
   case lists to a form (first item each time), and **answer** a question (its current answer
   again where it has one, so nothing changes) -- the HQ token, restore, install and form entry.
5. Only with ``submit=True`` and only on the configured canary opportunity
   (``CONNECT_WEB_JOURNEY_CANARY_OPPORTUNITY``), as the canary's own pool worker
   (``CONNECT_WEB_JOURNEY_CANARY_WORKER``, else the check's): walk to the canary's form
   (``CONNECT_WEB_JOURNEY_CANARY_PATH``, menu selections to start from; else first items),
   **submit** it (required questions filled with plain test values), then **progress**: wait for
   Connect's numbers to move. The daily `tasks.journey_canary` does this once the opportunity is set.
6. **release**: end the check's checkout (and restore a holder it took over from).

Every step is timed and recorded as ``{step, ok, ms, detail}``; ``detail`` is text labs writes
(an error's plain-language message and code), never a token or a response body.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any

from django.conf import settings
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from . import engine, screens, service
from .errors import ConnectWebError, user_message
from .models import JourneyCheck, PoolWorker, WorkerSession

logger = logging.getLogger(__name__)

DEFAULT_WORKER = "ACE Test 4"
#: The labs user the check acts as (created on first use; it can't sign in to labs).
CHECK_USERNAME = "connect-web-journey-check"
CHECK_NAME = "Connect Web journey check"
#: The player's bundle (templates/connect_web/form_entry.html).
PLAYER_BUNDLE = "bundles/js/connect-web-bundle.js"
#: Menus and case lists walked through before giving up on reaching a form.
MAX_WALK = 8
#: How long the canary waits for Connect to count a submitted form, and how often it looks.
PROGRESS_WAIT_SECONDS = 180
PROGRESS_POLL_SECONDS = 5

#: Widgets the check knows a harmless test answer for.
_TEST_ANSWERS: dict[str, Callable[[dict], Any]] = {
    "text": lambda q: "Journey check",
    "phone": lambda q: "0000000000",
    "int": lambda q: 1,
    "longint": lambda q: 1,
    "decimal": lambda q: 1,
    "date": lambda q: date.today().isoformat(),
    "time": lambda q: "09:00",
    "select": lambda q: 1,
    "dropdown": lambda q: 1,
    "combobox": lambda q: 1,
    "multiselect": lambda q: [1],
    "geo": lambda q: [0.0, 0.0, 0, 10],
}


class Skipped(Exception):
    """The run can't go ahead for a reason that is not a regression (the worker is in use)."""


@dataclass
class Step:
    step: str
    ok: bool
    ms: int
    detail: str = ""


@dataclass
class JourneyResult:
    status: str = JourneyCheck.OK  # ok | failed | skipped
    worker: str = ""
    submitted: bool = False
    started_at: str = ""
    steps: list[Step] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status == JourneyCheck.OK

    @property
    def failed_step(self) -> str:
        return next((s.step for s in self.steps if not s.ok), "")

    @property
    def summary(self) -> str:
        if self.status == JourneyCheck.OK:
            total = sum(s.ms for s in self.steps)
            return f"{len(self.steps)} steps passed in {total / 1000:.1f} s"
        failed = next((s for s in self.steps if not s.ok), None)
        if failed is None:
            return self.status
        return f"{failed.step}: {failed.detail}"[:500]

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "ok": self.ok,
            "worker": self.worker,
            "submitted": self.submitted,
            "started_at": self.started_at,
            "summary": self.summary,
            "steps": [asdict(s) for s in self.steps],
        }


def _describe(exc: Exception) -> str:
    """A failure as labs shows it: plain language plus the error code, never a body or a token."""
    if isinstance(exc, ConnectWebError):
        code = exc.error_code or type(exc).__name__
        status = getattr(exc, "status", None)
        return f"{user_message(exc)} [{code}{f', HTTP {status}' if status else ''}]"
    return f"{type(exc).__name__} (see the logs)"


class _Run:
    def __init__(self, result: JourneyResult):
        self.result = result

    def step(self, name: str, fn: Callable[[], str | None], *, required: bool = True) -> bool:
        """Time `fn` as one step; its return value is the detail. A failed required step stops the run."""
        began = time.perf_counter()
        try:
            detail = fn() or ""
            ok = True
        except Skipped:
            raise
        except Exception as exc:  # noqa: BLE001 -- every failure is a step's result
            if not isinstance(exc, ConnectWebError):
                logger.exception("connect_web journey: step %s raised", name)
            detail, ok = _describe(exc), False
        self.result.steps.append(Step(name, ok, int((time.perf_counter() - began) * 1000), detail[:500]))
        if not ok:
            self.result.status = JourneyCheck.FAILED
            if required:
                raise _Stop()
        return ok

    def skip(self, name: str, detail: str) -> None:
        self.result.steps.append(Step(name, True, 0, f"skipped: {detail}"))


class _Stop(Exception):
    pass


def check_user():
    """The labs user the check acts as: a plain account that can't sign in."""
    from connect_labs.users.models import User

    user, created = User.objects.get_or_create(
        username=CHECK_USERNAME,
        defaults={"email": "", "name": CHECK_NAME, "is_active": True},
    )
    if created:
        user.set_unusable_password()
        user.save(update_fields=["password"])
    return user


def find_worker(worker: str | int | None) -> PoolWorker:
    """A pool worker by id or display name (case-insensitive)."""
    name = worker if worker not in (None, "") else getattr(settings, "CONNECT_WEB_JOURNEY_WORKER", DEFAULT_WORKER)
    found = None
    if isinstance(name, int) or str(name).isdigit():
        found = PoolWorker.objects.filter(pk=int(name)).first()
    if found is None:
        found = PoolWorker.objects.filter(display_name__iexact=str(name).strip()).first()
    if found is None:
        raise ConnectWebError(f"No pool worker named {name!r}.", error_code="NO_SUCH_WORKER")
    return found


def bundle_present() -> str:
    """The player's bundle is in the deployed static files: its served name and size."""
    from django.contrib.staticfiles import finders
    from django.contrib.staticfiles.storage import staticfiles_storage

    try:
        url = staticfiles_storage.url(PLAYER_BUNDLE)  # a manifest storage raises if it's missing
    except ValueError:
        raise ConnectWebError("The form player's bundle is missing from the static manifest.") from None
    size = None
    if staticfiles_storage.exists(PLAYER_BUNDLE):
        size = staticfiles_storage.size(PLAYER_BUNDLE)
    else:
        path = finders.find(PLAYER_BUNDLE)
        if path:
            import os

            size = os.path.getsize(path)
    if not size:
        raise ConnectWebError("The form player's bundle is missing or empty.")
    return f"{url.rsplit('/', 1)[-1]} ({size // 1024} KB)"


# ---------------------------------------------------------------------------
# Choosing what to drive
# ---------------------------------------------------------------------------


def _pick_opportunity(items: list[dict], wanted: str | None) -> dict:
    """The configured opportunity, else the worker's first claimed one, else one with learning started."""
    opps = [i["opp"] for i in items]
    if wanted:
        for opp in opps:
            if str(wanted) in (str(opp.get("opportunity_id")), str(opp.get("id"))):
                return opp
        raise ConnectWebError(f"The worker has no opportunity {wanted}.", error_code="NO_OPPORTUNITY_ACCESS")
    usable = [o for o in opps if (o.get("learn_app") or {}).get("cc_domain") and not o.get("is_user_suspended")]
    if not usable:
        raise ConnectWebError("The worker has no opportunity with a learn app.", error_code="NO_OPPORTUNITY")
    claimed = [o for o in usable if o.get("claim")]
    started = [o for o in usable if int((o.get("learn_progress") or {}).get("completed_modules") or 0) > 0]
    return (claimed or started or usable)[0]


def canary_path() -> list[str]:
    """The menu selections the canary starts its walk from (``CONNECT_WEB_JOURNEY_CANARY_PATH``,
    comma-separated, e.g. "1" for a deliver app's second menu); empty: from the root."""
    raw = getattr(settings, "CONNECT_WEB_JOURNEY_CANARY_PATH", "") or ""
    return [part.strip() for part in str(raw).split(",") if part.strip()]


def _walk_to_form(
    ws: WorkerSession, opp_id: str, kind: str, first: dict, start: list[str] | None = None
) -> tuple[dict, list[str]]:
    """From the root screen (or `start`'s), take the first item of each menu and case list until a
    form opens."""
    if start:
        result, _ = engine.navigate(ws, opp_id, kind, list(start))
        screen = screens.render_navigation(result, list(start))
    else:
        screen = screens.render_navigation(first, [])
    for _ in range(MAX_WALK):
        if screen["screen"] == "form":
            return screen, screen["path"]
        if screen["screen"] == "menu" and screen["items"]:
            choice = screen["items"][0]["select"]
        elif screen["screen"] == "case_list" and screen["rows"]:
            choice = screen["rows"][0]["select"]
        elif screen["screen"] == "case_list" and screen["actions"]:
            choice = screen["actions"][0]["select"]
        else:
            raise ConnectWebError(
                f"Stopped at a {screen['screen']} screen ({screen.get('title') or 'untitled'}) with nothing to pick."
            )
        result, _ = engine.navigate(ws, opp_id, kind, [*screen["path"], choice])
        screen = screens.render_navigation(result, [*screen["path"], choice])
    raise ConnectWebError(f"No form within {MAX_WALK} screens.")


def _answerable(q: dict) -> bool:
    return q["type"] in _TEST_ANSWERS and not q.get("unsupported")


def _answer_one(ws: WorkerSession, form: dict) -> str:
    """Answer the form's first answerable question: its current answer again, else a test value."""
    raw_questions = {q.get("ix"): q for q in screens.questions(_tree_of(ws, form["session_id"]))}
    for q in form["questions"]:
        if not _answerable(q):
            continue
        value = q.get("answer")
        if screens.is_empty(value):
            value = _TEST_ANSWERS[q["type"]](raw_questions.get(q["ix"]) or {})
        result, _tree = engine.answer(ws, form["session_id"], q["ix"], value)
        status = result.get("status") if isinstance(result, dict) else None
        if status not in ("accepted", "validation-error"):
            raise ConnectWebError(f"The engine answered question {q['ix']} with status {status!r}.")
        note = f" (refused: {screens._text(result.get('reason'), 120)})" if status == "validation-error" else ""
        return f"answered {q['ix']} ({q['type']}): {status}{note}"
    return f"no question on {form['title'] or 'the form'} can be answered without a person (labels only)"


def _tree_of(ws: WorkerSession, session_id: str) -> list | None:
    return engine.form_session(ws, session_id).get_tree()


def _fill_required(ws: WorkerSession, session_id: str) -> int:
    """Give every required unanswered question a test answer (the canary's submit). Returns how many."""
    filled = 0
    for _ in range(3):  # an answer can make new required questions relevant
        tree = _tree_of(ws, session_id) or []
        rendered, _ = screens.render_tree(tree)
        todo = [q for q in rendered if q["required"] and q["type"] != "label" and screens.is_empty(q.get("answer"))]
        if not todo:
            return filled
        for q in todo:
            if not _answerable(q):
                raise ConnectWebError(f"Required question {q['ix']} ({q['type']}) can't be answered by the check.")
            engine.answer(ws, session_id, q["ix"], _TEST_ANSWERS[q["type"]](screens.find(tree, q["ix"]) or {}))
            filled += 1
    return filled


def _progress_count(ws: WorkerSession, opp_id: str, kind: str) -> int:
    data = service.progress(ws, opp_id, kind)
    if kind == "learn":
        learn = data["learn"] or {}
        return int(learn.get("modules_done") or 0) + len(learn.get("assessments") or [])
    return len((data["delivery"] or {}).get("deliveries") or [])


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------


def run(
    *,
    worker: str | int | None = None,
    opportunity: str | None = None,
    submit: bool = False,
    take_over: bool = False,
    user=None,
    check_bundle: bool = True,
    progress_wait_seconds: int | None = None,
) -> JourneyResult:
    """Drive the journey once; never raises for a failed step (it is in the result)."""
    result = JourneyResult(started_at=timezone.now().isoformat(timespec="seconds"))
    if progress_wait_seconds is None:
        progress_wait_seconds = PROGRESS_WAIT_SECONDS
    steps = _Run(result)
    canary = (getattr(settings, "CONNECT_WEB_JOURNEY_CANARY_OPPORTUNITY", "") or "").strip()
    if submit:
        if not canary:
            raise ConnectWebError("Submitting needs CONNECT_WEB_JOURNEY_CANARY_OPPORTUNITY (a canary opportunity).")
        if opportunity and str(opportunity) != canary:
            raise ConnectWebError("The check submits only on the configured canary opportunity.")
        opportunity = canary
        worker = worker or (getattr(settings, "CONNECT_WEB_JOURNEY_CANARY_WORKER", "") or "").strip() or None
    else:
        opportunity = opportunity or (getattr(settings, "CONNECT_WEB_JOURNEY_OPPORTUNITY", "") or "").strip() or None

    state: dict[str, Any] = {}
    try:
        pool_worker = find_worker(worker)
        result.worker = pool_worker.display_name
        actor = user or check_user()

        def checkout():
            held = pool_worker.active_session()
            if held and held.user_id != actor.pk:
                if not take_over:
                    raise Skipped(f"{pool_worker.display_name} is checked out by {service.display_user(held.user)}")
                state["previous"] = held
            state["session"] = service.check_out(actor, pool_worker, take_over=take_over)
            state["ours"] = True
            return "took over (restored after)" if held and held.user_id != actor.pk else ""

        steps.step("checkout", checkout)
        ws: WorkerSession = state["session"]
        steps.step("sign_in", lambda: (service.ensure_signed_in(ws), "")[1])

        def opportunities():
            state["items"] = service.list_opportunities(ws)
            state["opp"] = _pick_opportunity(state["items"], opportunity)
            chosen = state["opp"]
            return f"{len(state['items'])} opportunities; using {chosen.get('name')!r} ({chosen.get('id')})"

        steps.step("opportunities", opportunities)
        opp = state["opp"]
        opp_id = str(opp["opportunity_id"])

        def detail():
            d = service.opportunity_detail(ws, opp_id)
            state["detail"] = d
            learn = d["learn"]
            text = f"learn {learn['modules_done']}/{learn['modules_total']} modules, passed={learn['passed']}"
            if d["claimed"]:
                text += f"; {len(d['deliveries'])} deliveries, {len(d['payments'])} payments"
            return text

        steps.step("opportunity", detail)
        if check_bundle:
            steps.step("player_bundle", bundle_present, required=False)

        kinds = ["learn"] + (["deliver"] if state["detail"]["claimed"] and opp.get("deliver_app") else [])
        submit_kind = kinds[-1]
        if "deliver" not in kinds:
            steps.skip("deliver_open", "the opportunity isn't claimed")
        forms: dict[str, dict] = {}
        for kind in kinds:

            def open_player(kind=kind):
                first, _ = engine.navigate(ws, opp_id, kind, [], start=True)
                state[f"{kind}_first"] = first
                screen = screens.render_navigation(first, [])
                return f"{screen['screen']}: {screen.get('title') or ''}".strip()

            if not steps.step(f"{kind}_open", open_player, required=False):
                continue

            def walk(kind=kind):
                start = canary_path() if submit and kind == submit_kind else None
                form, path = _walk_to_form(ws, opp_id, kind, state[f"{kind}_first"], start)
                forms[kind] = form
                return f"{form['title']!r} via {path}, {len(form['questions'])} questions"

            if not steps.step(f"{kind}_form", walk, required=False):
                continue
            steps.step(f"{kind}_answer", lambda kind=kind: _answer_one(ws, forms[kind]), required=False)

        if submit:
            kind = submit_kind
            if kind not in forms:
                raise _Stop()
            form = forms[kind]

            def do_submit():
                state["baseline"] = _progress_count(ws, opp_id, kind)
                filled = _fill_required(ws, form["session_id"])
                response, _row = engine.submit(ws, form["session_id"])
                rendered = screens.render_submit(response, None)
                if not rendered["submitted"]:
                    raise ConnectWebError(f"{rendered['message']} {rendered.get('errors') or ''}".strip())
                result.submitted = True
                return f"{kind} form submitted ({filled} answers filled): {rendered['message']}"

            steps.step("submit", do_submit)

            def moved():
                deadline = time.monotonic() + progress_wait_seconds
                baseline = state["baseline"]
                while True:
                    now = _progress_count(ws, opp_id, kind)
                    if now > baseline:
                        return f"{kind} progress {baseline} → {now}"
                    if time.monotonic() >= deadline:
                        raise ConnectWebError(
                            f"Connect's {kind} progress stayed at {baseline} for {progress_wait_seconds} s."
                        )
                    time.sleep(PROGRESS_POLL_SECONDS)

            steps.step("progress", moved)
    except Skipped as exc:
        result.status = JourneyCheck.SKIPPED
        result.steps.append(Step("checkout", False, 0, f"skipped: {exc}"))
    except _Stop:
        pass
    except ConnectWebError as exc:
        result.status = JourneyCheck.FAILED
        result.steps.append(Step("setup", False, 0, _describe(exc)))
    finally:
        if state.get("ours"):
            steps.step("release", lambda: _release(state), required=False)
    return result


def _release(state: dict) -> str:
    """End the check's checkout; put back a checkout it took over (if its holder has no other)."""
    ws: WorkerSession = state["session"]
    service.release(ws)
    previous: WorkerSession | None = state.get("previous")
    if previous is None:
        return ""
    if WorkerSession.objects.filter(user_id=previous.user_id, ended_at__isnull=True).exists():
        return f"not restored: {service.display_user(previous.user)} has another worker checked out"
    WorkerSession.objects.create(
        user_id=previous.user_id,
        pool_worker_id=previous.pool_worker_id,
        started_at=previous.started_at,
        last_used_at=previous.last_used_at,
    )
    return f"restored {service.display_user(previous.user)}'s checkout"


# ---------------------------------------------------------------------------
# Recording, alerting and showing it
# ---------------------------------------------------------------------------


def record(result: JourneyResult, *, trigger: str) -> JourneyCheck:
    return JourneyCheck.objects.create(
        started_at=parse_datetime(result.started_at or "") or timezone.now(),
        finished_at=timezone.now(),
        status=result.status,
        trigger=trigger,
        worker_name=result.worker,
        submitted=result.submitted,
        failed_step=result.failed_step,
        summary=result.summary,
        steps=[asdict(s) for s in result.steps],
    )


def alert(result: JourneyResult) -> None:
    """A failure is an ERROR log line, which Sentry reports (labs' alert path); a skip is a warning."""
    if result.status == JourneyCheck.FAILED:
        logger.error(
            "[connect_web] journey check FAILED for %s at %s: %s", result.worker, result.failed_step, result.summary
        )
    elif result.status == JourneyCheck.SKIPPED:
        logger.warning("[connect_web] journey check skipped: %s", result.summary)
    else:
        logger.info("[connect_web] journey check ok for %s: %s", result.worker, result.summary)


def latest() -> JourneyCheck | None:
    return JourneyCheck.objects.order_by("-started_at").first()


def format_table(result: JourneyResult | dict) -> str:
    data = result.to_dict() if isinstance(result, JourneyResult) else result
    rows = [("step", "ok", "ms", "detail")] + [
        (s["step"], "ok" if s["ok"] else "FAIL", str(s["ms"]), s["detail"]) for s in data["steps"]
    ]
    widths = [max(len(r[i]) for r in rows) for i in range(3)]
    lines = [f"{r[0]:<{widths[0]}}  {r[1]:<{widths[1]}}  {r[2]:>{widths[2]}}  {r[3]}" for r in rows]
    lines.insert(1, "-" * min(120, max(len(line) for line in lines)))
    header = f"Connect Web journey: {data['status'].upper()} -- worker {data['worker'] or '?'}"
    if data.get("submitted"):
        header += " (submitted a form)"
    return "\n".join([header, *lines])
