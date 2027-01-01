"""The page tier's own bookkeeping (no browser, no network)."""

from types import SimpleNamespace

import pytest

from tools.data_chat_eval import fast, walk


class Tab:
    """As much of a Playwright page as a step touches."""

    def __init__(self):
        self.shots = []

    def on(self, *_):
        pass

    def screenshot(self, path, **_):
        self.shots.append(path)

    def wait_for_timeout(self, _):
        pass


def test_a_failed_step_ends_its_walk_with_a_picture(tmp_path):
    tab = Tab()
    w = walk.Walk(tab, "page", tmp_path)
    w.step("opens", True)
    with pytest.raises(walk.Stopped):
        w.step("runs", False, "nothing\n came back")
    assert [(s["id"], s["ok"]) for s in w.steps] == [("page: opens", True), ("page: runs", False)]
    assert w.steps[1]["detail"] == "nothing came back"
    assert tab.shots == [str(tmp_path / "page-failed.png")]


def test_looking_again_survives_a_redraw(tmp_path):
    answers = iter([RuntimeError("redrawn"), False, True])

    def look():
        got = next(answers)
        if isinstance(got, Exception):
            raise got
        return got

    w = walk.Walk(Tab(), "page", tmp_path)
    assert w.until(look, 5)
    assert not w.until(lambda: False, 0)


def test_both_walks_report_as_one_result_that_compares_like_the_fast_tier(monkeypatch, tmp_path):
    ok = {"space": True}
    monkeypatch.setattr(walk, "expected", lambda page, workflow: {"opportunities": 2, "indicators": 3})
    monkeypatch.setattr(
        walk, "one", lambda name, *_: [{"id": f"{name}: opens", "ok": ok.get(name, True), "ms": 1, "detail": ""}]
    )
    suite = {"selections": {"workflow": {}, "program": {"program_ids": [10121]}}}
    before = walk.run(None, suite, tmp_path, tmp_path / "shots")
    ok["space"] = False
    after = walk.run(None, suite, tmp_path, tmp_path / "shots")
    assert (before["passed"], after["passed"], after["total"]) == (2, 1, 2)
    assert fast.compare(after, before) == ["BROKE: space: opens ()"]


def test_scripts_from_the_checkout_replace_the_deployed_ones_by_name(tmp_path):
    (tmp_path / "data_save.js").write_text("mine")
    did = []

    def route(name):
        url = f"https://labs.example/static/labsdata/{name}"
        return SimpleNamespace(
            request=SimpleNamespace(url=url),
            fulfill=lambda body, content_type: did.append(body),
            continue_=lambda: did.append("deployed"),
        )

    walk.local(route("data_save.0a1b2c.js"), tmp_path)
    walk.local(route("visit_view.0a1b2c.js"), tmp_path)
    assert did == ["mine", "deployed"]
