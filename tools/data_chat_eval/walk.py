"""The page tier: a real browser clicks through the Data page and a data space on synthetic data.

``fast`` proves the API answers; this proves a person can use it: sources, estimate, a run, the
CSV, drilling to a visit, saved queries, then a space's whole life (made, queried, a table kept, an
artifact drawn, read on a phone, archived). What it makes, it removes. No agent turns.

Two browsers walk at once. A step that fails ends its walk, since the next ones build on it. The
result has the fast tier's shape, so ``--compare`` and the printed report are the same.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

from .suite import LABS

INDICATORS = "SELECT indicator, value FROM sem_indicators WHERE grain = 'programme' ORDER BY 1"
PER_OPPORTUNITY = "SELECT opportunity_id, COUNT(*) AS n FROM visits GROUP BY 1 ORDER BY 1"
ARTIFACT = "function WorkflowUI({ pipelines }) { return <h2>Rows: {pipelines.q.rows.length}</h2>; }"
PHONE = {"width": 390, "height": 844}
#: Cards on a phone that do not fill the column they share.
NARROW_CARDS = """() => {
  const cards = [...document.querySelectorAll('#ex-page .ex-grid .ex-card')].filter((c) => c.offsetWidth);
  const widest = Math.max(...cards.map((c) => c.offsetWidth));
  return cards.filter((c) => c.offsetWidth < widest - 2).map((c) => c.id || c.innerText.slice(0, 20));
}"""


class Stopped(Exception):
    """A step failed, so the steps after it have nothing to stand on."""


class Walk:
    def __init__(self, page, name: str, shots: Path):
        self.page, self.name, self.shots = page, name, shots
        self.steps: list[dict] = []
        self.errors: list[str] = []
        self._since = time.monotonic()
        page.on("pageerror", lambda e: self.errors.append(str(e)))

    def text(self, selector: str) -> str:
        found = self.page.locator(selector)
        return found.first.inner_text() if found.count() else ""

    def rows(self) -> int:
        return self.page.locator("#ex-result tbody tr").count()

    def run(self, sql: str) -> None:
        self.page.fill("#ex-sql", sql)
        self.page.click("#ex-run")

    def until(self, true: Callable[[], bool], seconds: float = 45) -> bool:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                if true():
                    return True
            except Exception:  # noqa: BLE001 -- the page is mid-redraw; look again
                pass
            self.page.wait_for_timeout(200)
        return False

    def step(self, about: str, ok, detail: str = "") -> None:
        now = time.monotonic()
        ms, self._since = round((now - self._since) * 1000), now
        detail = " ".join(str(detail).split())[:160]
        self.steps.append({"id": f"{self.name}: {about}", "ok": bool(ok), "ms": ms, "detail": detail})
        if not ok:
            self.page.screenshot(path=str(self.shots / f"{self.name}-failed.png"))
            raise Stopped(about)

    def shot(self, name: str) -> None:
        self.page.screenshot(path=str(self.shots / f"{self.name}-{name}.png"), full_page=True)


def explore(w: Walk, url: str, expect: dict) -> None:
    """The Data page: from choosing a program to a saved query."""
    p = w.page
    p.goto(url, wait_until="load", timeout=90_000)
    w.step("the program is chosen", w.until(lambda: w.text("#ex-chips")), w.text("#ex-chips"))
    offer = p.locator("#ex-indicator-offer button")
    w.step("its indicators are offered", w.until(lambda: offer.count() > 0), w.text("#ex-indicator-offer"))
    offer.first.click()
    w.step("taking them lists their tables", w.until(lambda: "sem_indicators" in w.text("#ex-tables")))
    w.step("says where the data comes from", w.until(lambda: len(w.text("#ex-origin")) > 40), w.text("#ex-origin"))

    p.fill("#ex-sql", INDICATORS)
    p.click("#ex-explain")
    w.step("estimates a query", w.until(lambda: "About" in w.text("#ex-result")), w.text("#ex-result"))
    p.click("#ex-run")
    w.step("runs every indicator", w.until(lambda: w.rows() == expect["indicators"]), f"{w.rows()} rows")
    with p.expect_download() as download:
        p.click("#ex-csv")
    csv = Path(download.value.path()).read_text("utf-8-sig")
    w.step("downloads the result", csv.startswith("indicator,value") and csv.count("\n") >= expect["indicators"])

    w.run(PER_OPPORTUNITY)
    w.step("counts visits", w.until(lambda: w.rows() == expect["opportunities"]), f"{w.rows()} rows")
    p.locator("#ex-result tbody tr").first.locator("td.ex-drill button").last.click()
    drilled = w.until(lambda: p.locator(".ex-trail").count() and w.rows() > expect["opportunities"])
    w.step("opens the visits behind a count", drilled, w.text(".ex-trail"))
    p.locator("#ex-result tbody tr").first.locator("button.ex-link").first.click()
    w.step("opens one visit in a tab", w.until(lambda: p.locator(".ex-tab").count() > 1), w.text("#ex-tabs"))
    w.shot("visit")
    p.locator(".ex-tab").first.click()
    p.locator(".ex-trail button").first.click()
    w.step("goes back to the counts", w.until(lambda: w.rows() == expect["opportunities"]))
    w.run("SELECT not_a_column FROM visits")
    w.step("explains a wrong column", w.until(lambda: "not_a_column" in w.text("#ex-result")), w.text("#ex-result"))

    name = f"Page walk {time.strftime('%H%M%S')}"
    saved = p.locator("#ex-saved > *", has_text=name)
    p.fill("#ex-sql", "SELECT COUNT(*) AS n FROM visits")
    p.click("#ex-save")
    p.fill("#ex-save-name", name)
    targets = p.locator("#ex-save-target option").all_inner_texts()
    p.select_option("#ex-save-target", index=next(i for i, t in enumerate(targets) if "My quer" in t))
    p.click("#ex-save-confirm")
    w.step("saves a query", w.until(lambda: saved.count() == 1))
    try:
        p.fill("#ex-sql", "")
        saved.first.locator("button").first.click()
        w.step("opens it again", w.until(lambda: "COUNT(*) AS n" in p.input_value("#ex-sql")))
    finally:
        saved.first.locator("button.del").click()
    w.step("deletes it", w.until(lambda: saved.count() == 0))


def space(w: Walk, url: str, expect: dict) -> None:
    """A data space's whole life, archived at the end whatever happens."""
    p = w.page
    act = "([name, given]) => window.LABSDATA_ACTIONS[name](given)"
    p.goto(url, wait_until="load", timeout=90_000)
    w.until(lambda: w.text("#ex-chips"))
    p.click("#ex-space-new")
    made = w.until(lambda: re.search(r"/space/\d+/", p.url), 60)
    try:
        w.step("makes a space", made, p.url)
        p.wait_for_load_state("load")
        opened = w.until(lambda: w.text("#ex-space-name") and p.locator("#ex-audience option").count())
        w.step("shows its name and who can open it", opened, w.text("#ex-space-name"))

        p.evaluate(act, ["showQuery", {"sql": "SELECT COUNT(*) AS n FROM visits", "title": "Visits"}])
        w.step("the assistant shows a query", w.until(lambda: "Visits" in w.text("#ex-tabs")), w.text("#ex-tabs"))
        proposed = p.evaluate(act, ["proposeSave", {"name": "Per opportunity", "sql": PER_OPPORTUNITY}])
        unsaved = proposed.get("saved") is False and "Per opportunity" not in w.text("#ex-space-items")
        w.step("the assistant only proposes a save", unsaved)
        p.click("#ex-save-confirm")
        w.step("the person's click saves it", w.until(lambda: "Per opportunity" in w.text("#ex-space-items")))

        p.locator(".ex-tab button", has_text="Editor").first.click()
        p.fill("#ex-sql", PER_OPPORTUNITY)
        p.click("#ex-save")
        p.fill("#ex-save-name", "t_counts")
        p.check("#ex-save-as-table")
        p.click("#ex-save-confirm")
        kept = w.until(lambda: "rows" in w.text("#ex-kept-tables"), 75)
        w.step("keeps a result as a table", kept, w.text("#ex-kept-tables") or w.text("#ex-save-error"))
        draft = {"name": "Draft", "code": ARTIFACT, "queries": [{"name": "q", "sql": PER_OPPORTUNITY}]}
        drawn = p.evaluate(act, ["showArtifactDraft", draft])
        w.step("draws an artifact", drawn.get("ok") and drawn.get("shown"), drawn)
        w.shot("space")

        phone = p.context.new_page()
        phone.set_viewport_size(PHONE)
        phone.goto(p.url, wait_until="load")
        phone.wait_for_timeout(3000)
        phone.screenshot(path=str(w.shots / f"{w.name}-phone.png"), full_page=True)
        width, narrow = phone.evaluate("document.documentElement.scrollWidth"), phone.evaluate(NARROW_CARDS)
        phone.close()
        w.step("fits a phone", width <= PHONE["width"] + 2 and not narrow, f"{width}px wide, narrow cards: {narrow}")
    finally:
        if made:
            archive(w)
    w.step("archives it", "/space/" not in p.url, p.url)


def archive(w: Walk) -> None:
    p = w.page
    if p.locator("#ex-save-dialog").is_visible():
        p.click("#ex-save-cancel")
    if not p.locator("#ex-space-archive").is_visible():
        p.locator("#ex-space-more, .ex-more summary").first.click()
    p.click("#ex-space-archive")
    w.until(lambda: "/space/" not in p.url)


WALKS = {"page": explore, "space": space}


def one(name: str, program: int, expect: dict, session: Path, shots: Path, scripts: Path | None) -> list[dict]:
    """One walk in a browser of its own (Playwright's objects stay on the thread that made them)."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context(storage_state=str(session), viewport={"width": 1280, "height": 900})
        if scripts:
            context.route(re.compile(r"/static/labsdata/\w+(\.\w+)?\.js"), lambda route: local(route, scripts))
        page = context.new_page()
        page.on("dialog", lambda d: d.accept(f"Page walk {time.strftime('%H%M%S')}" if d.type == "prompt" else ""))
        walk = Walk(page, name, shots)
        try:
            WALKS[name](walk, f"{LABS}/labs/data/?programs={program}&assistant=synthetic", expect)
        except Stopped:
            pass
        except Exception as e:  # noqa: BLE001 -- a step that could not be taken is a failed step
            last = walk.steps[-1]["id"] if walk.steps else "the start"
            failed = {"id": f"{name}: the step after '{last}'", "ok": False, "ms": 0}
            walk.steps.append({**failed, "detail": f"{type(e).__name__}: {e}"[:300]})
        walk.steps.append(
            {"id": f"{name}: no script errors", "ok": not walk.errors, "ms": 0, "detail": "; ".join(walk.errors)[:300]}
        )
        browser.close()
    return walk.steps


def local(route, scripts: Path) -> None:
    """A script of the page from this checkout, in place of the deployed one of the same name."""
    name = route.request.url.split("?")[0].rsplit("/", 1)[1].split(".")[0]
    file = scripts / f"{name}.js"
    if file.exists():
        route.fulfill(body=file.read_text(), content_type="text/javascript")
    else:
        route.continue_()


def expected(page, workflow: dict) -> dict:
    """What the walk should find, from the page's own API."""
    described = page.call("data_describe", workflow)
    return {
        "opportunities": len(described["opportunities"]),
        "indicators": len((described.get("semantic") or {}).get("indicators") or []),
    }


def run(page, suite: dict, session: Path, shots: Path, scripts: Path | None = None) -> dict:
    """Both walks over the suite's synthetic program (``fast.load`` refuses any other)."""
    started = time.monotonic()
    shots.mkdir(parents=True, exist_ok=True)
    expect = expected(page, suite["selections"]["workflow"])
    program = suite["selections"]["program"]["program_ids"][0]
    with ThreadPoolExecutor(len(WALKS)) as pool:
        walks = list(pool.map(lambda name: one(name, program, expect, session, shots, scripts), WALKS))
    steps = [s for walk in walks for s in walk]
    return {
        "tier": "page",
        "when": datetime.now(UTC).isoformat(timespec="seconds"),
        "seconds": round(time.monotonic() - started),
        "passed": sum(s["ok"] for s in steps),
        "total": len(steps),
        "checks": steps,
    }
