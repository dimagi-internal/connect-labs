"""Evidence cards, live and draft model versions, and frozen scenarios.

The draft here is made by the test: the live specs with MBW's cost per mother-baby pair doubled (10 -> 20), so the
compare view must say that MBW's cost doubles and its multiple halves, and nothing else about the specs moved.
"""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.urls import reverse

from connect_labs.effectiveness import engine, evidence, explore, frozen, saved, scenario_groups, versions
from connect_labs.mcp.tests.test_cea_tools import fake_people  # noqa: F401  (a fixture)
from connect_labs.mcp.tool_registry import MCPToolError
from connect_labs.mcp.tools import cea

DRAFT = "mbw-double-cost"
MBW = {"models": "mbw", "iso": "NGA,NER"}


@pytest.fixture
def drafts(tmp_path, monkeypatch):
    """An empty drafts directory, so a test's draft never touches the repo's ``data/drafts``."""
    monkeypatch.setattr(engine, "DRAFTS", tmp_path / "drafts")
    engine.spec.cache_clear()
    evidence.clear()
    yield tmp_path / "drafts"
    engine.spec.cache_clear()
    evidence.clear()


@pytest.fixture
def draft(drafts):
    """A draft whose ONE change is MBW's input ``cost`` (the model's 10 dollars a pair) at 20."""
    d = drafts / DRAFT
    d.mkdir(parents=True)
    for m in engine.MODELS:
        shutil.copyfile(engine.DATA / f"{m}.json", d / f"{m}.json")
    shutil.copytree(engine.DATA / "evidence", d / "evidence")
    spec = json.loads((d / "mbw.json").read_text())
    for i in spec["inputs"]:
        if i["key"] == "cost":
            assert i["value"] == 10.0
            i["value"] = 20.0
    (d / "mbw.json").write_text(json.dumps(spec))
    (d / "SOURCE.json").write_text(
        json.dumps({"repo": "dimagi-internal/connect-cea-models", "commit": "d" * 40, "ref": "test/double-cost"})
    )
    engine.spec.cache_clear()
    return DRAFT


@pytest.fixture
def ann(django_user_model):
    return django_user_model.objects.create_user(username="ann", password="x")


# ------------------------------------------------------------------------------------------------- evidence


class TestEvidence:
    def test_every_input_of_every_model_has_its_card(self):
        for m in engine.MODELS:
            ins = explore.inputs(m)
            assert ins and all(i["evidence"] for i in ins), m

    def test_a_card_carries_what_the_builders_wrote(self):
        c = evidence.card("mbw", "cost")
        assert c["holds"] == "Program choice" and "$10 a pair" in c["holds_why"]
        assert c["checked"] and c["not_checked"] == "" and not c["shared"]

    def test_a_claim_nobody_has_checked_is_marked_not_yet_checked(self):
        c = evidence.card("mbw", "iv")
        assert not c["checked"] and c["to_confirm"] == ["GiveWell's stated reasons for 0.7"]
        assert c["not_checked"].startswith("Not yet checked: GiveWell's stated reasons")

    def test_the_inputs_every_model_shares_come_from_the_common_cards(self):
        c = evidence.card("chc", "lv_p_gov")
        assert c and c["shared"]

    def test_the_vendored_specs_name_one_connect_cea_models_commit(self):
        # No commit is pinned here: the daily re-vendor (scripts/cea_models_sync.sh) moves it, and a pinned hash made
        # every sync PR fail. What must hold is that live names a full commit of connect-cea-models and its files.
        src = engine.source()
        assert src["repo"].endswith("connect-cea-models") and src["model_version"] == engine.LIVE
        assert len(src["commit"]) == 40 and all(ch in "0123456789abcdef" for ch in src["commit"])
        assert {f"evidence/{n}.json" for n in evidence.FILES} <= set(src["files"])

    def test_the_tool_that_describes_inputs_hands_over_the_card(self):
        got = cea.cea_model_run(None, model="mbw", include=["inputs"])
        card = next(i for i in got["inputs"] if i["key"] == "iv")["evidence"]
        assert card["checked"] is False and card["to_confirm"]

    @pytest.mark.django_db
    def test_the_models_page_carries_the_cards(self, client, ann):
        client.force_login(ann)
        got = client.get(reverse("cea:models") + "?model=mbw")
        assert got.status_code == 200
        body = got.content.decode()
        assert "GiveWell's stated reasons for 0.7" in body
        assert "evidence_status" in body


# ------------------------------------------------------------------------------------------------- versions


class TestVersions:
    def test_live_is_the_default_and_a_draft_is_read_only_inside_using(self, draft):
        assert engine.versions() == [engine.LIVE, DRAFT]
        assert engine.defaults("mbw")["cost"] == 10.0
        with engine.using(DRAFT):
            assert engine.defaults("mbw")["cost"] == 20.0 and engine.version() == DRAFT
            assert engine.source()["commit"] == "d" * 40
        assert engine.defaults("mbw")["cost"] == 10.0 and engine.version() == engine.LIVE

    @pytest.mark.parametrize("name", ["nope", "../data", "Live", "a/b"])
    def test_an_unknown_or_unsafe_name_is_refused_in_words(self, drafts, name):
        with pytest.raises(engine.UnknownVersion) as e:
            with engine.using(name):
                pass
        assert "versions are: live" in e.value.message

    def test_the_spec_changes_name_the_one_input_that_moved(self, draft):
        got = versions.spec_changes(draft)
        assert list(got) == ["mbw"]
        assert got["mbw"]["inputs_moved"] == [
            {"key": "cost", "label": got["mbw"]["inputs_moved"][0]["label"], "live": 10.0, "draft": 20.0}
        ]
        assert not got["mbw"]["rows_changed"] and not got["mbw"]["inputs_added"]

    @pytest.mark.django_db
    def test_compare_reports_the_move_for_every_saved_scenario(self, draft, ann, fake_people):  # noqa: F811
        record, _ = saved.save(ann, "MBW in Nigeria and Niger", MBW)
        got = versions.compare_scenarios([record], draft)
        assert got["draft"]["name"] == DRAFT and got["moved"] == 1 and got["count"] == 1
        row = got["scenarios"][0]
        assert row["error"] is None
        moves = {m["key"]: m for m in row["moves"]}
        # the draft doubles the price per pair: cost doubles, cost per death doubles, the multiple halves
        assert moves["cost"]["change_pct"] == pytest.approx(100.0)
        assert moves["cost_per_death"]["change_pct"] == pytest.approx(100.0)
        assert moves["multiple"]["change_pct"] == pytest.approx(-50.0)
        # deaths averted and people reached do not depend on the price
        assert "deaths" not in moves and "people" not in moves
        assert row["live"]["cost"] * 2 == pytest.approx(row["draft"]["cost"])

    @pytest.mark.django_db
    def test_a_draft_headline_is_never_served_as_lives(self, draft, ann, fake_people):  # noqa: F811
        record, _ = saved.save(ann, "MBW", MBW)
        with engine.using(DRAFT):
            d = scenario_groups.headline_for(record)
        live = scenario_groups.headline_for(record)
        assert d["cost"] == pytest.approx(2 * live["cost"])

    @pytest.mark.django_db
    def test_a_group_cannot_be_rebaselined_under_a_draft(self, draft, ann, fake_people):  # noqa: F811
        record, _ = saved.save(ann, "MBW", MBW)
        group, _ = scenario_groups.save(ann, "G", scenario_ids=[record.pk])
        with engine.using(DRAFT):
            with pytest.raises(saved.SavedError):
                scenario_groups.compare_group(ann, group, rebaseline=True)
            got = scenario_groups.compare_group(ann, group)
        assert got["model_version"]["name"] == DRAFT and got["scenarios"][0]["source"] == "today"

    @pytest.mark.django_db
    def test_the_versions_page_shows_what_moves(self, draft, ann, client, fake_people):  # noqa: F811
        saved.save(ann, "MBW", MBW)
        client.force_login(ann)
        page = client.get(reverse("cea:versions") + f"?draft={DRAFT}")
        assert page.status_code == 200
        body = page.content.decode()
        assert "Cost a year" in body and "+100.0%" in body and "-50.0%" in body and "10.0 → 20.0" in body
        data = client.get(reverse("cea:versions") + f"?draft={DRAFT}&format=json").json()
        assert data["compare"]["moved"] == 1
        assert client.get(reverse("cea:versions") + "?draft=nope&format=json").status_code == 400

    @pytest.mark.django_db
    def test_every_page_that_runs_a_model_takes_the_version_and_says_which(self, draft, ann, client):
        client.force_login(ann)
        live = client.get(reverse("cea:models_run") + "?model=mbw").json()
        d = client.get(reverse("cea:models_run") + f"?model=mbw&model_version={DRAFT}").json()
        assert d["run"]["headline"]["multiple"] == pytest.approx(live["run"]["headline"]["multiple"] / 2)
        page = client.get(reverse("cea:models") + f"?model=mbw&model_version={DRAFT}")
        assert page.status_code == 200 and b"These are NOT the numbers Labs publishes" in page.content
        assert b"Draft models: mbw-double-cost" in page.content
        assert client.get(reverse("cea:models") + "?model_version=nope").status_code == 400
        assert client.get(reverse("cea:models_run") + "?model_version=nope").json()["error"].startswith("There is no")
        market = client.get(reverse("cea:market") + f"?models=mbw&model_version={DRAFT}")
        assert market.status_code == 200 and b"These are NOT the numbers" in market.content
        # live pages say there is a draft to review
        assert b"Draft versions to review" in client.get(reverse("cea:models")).content


class TestVendoring:
    @pytest.fixture
    def checkout(self, tmp_path):
        """A connect-cea-models checkout with two commits: the live specs, then MBW at cost 20."""
        root = tmp_path / "connect-cea-models"
        for m in engine.MODELS:
            (root / "models" / m).mkdir(parents=True)
            shutil.copyfile(engine.DATA / f"{m}.json", root / "models" / m / "spec.json")
        shutil.copytree(engine.DATA / "evidence", root / "evidence")
        # the workforce files belong to another track and are never vendored
        (root / "app" / "engine" / "programs").mkdir(parents=True)
        (root / "app" / "engine" / "programs" / "workforce.json").write_text("{}")

        def git(*a):
            subprocess.run(["git", "-C", str(root), *a], check=True, capture_output=True)

        git("init", "-q", "-b", "main")
        git("-c", "user.email=t@t", "-c", "user.name=t", "add", ".")
        git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "live")
        spec = json.loads((root / "models/mbw/spec.json").read_text())
        next(i for i in spec["inputs"] if i["key"] == "cost")["value"] = 20.0
        (root / "models/mbw/spec.json").write_text(json.dumps(spec))
        git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qam", "draft")
        git("checkout", "-q", "HEAD~1")  # the working tree is the live commit; the draft is only a ref
        return root

    def test_a_draft_is_vendored_from_a_ref_without_touching_live(self, drafts, checkout):
        before = (engine.DATA / "mbw.json").read_bytes()
        call_command("effectiveness_vendor", draft="t1", src=str(checkout), ref="main")
        assert (engine.DATA / "mbw.json").read_bytes() == before
        src = json.loads((drafts / "t1" / "SOURCE.json").read_text())
        assert src["ref"] == "main" and "evidence/mbw.json" in src["files"]
        assert not any("workforce" in f for f in src["files"])
        assert not (drafts / "t1" / "workforce.json").exists()
        with engine.using("t1"):
            assert engine.defaults("mbw")["cost"] == 20.0
            assert evidence.card("mbw", "cost")["holds"] == "Program choice"
        call_command("effectiveness_vendor", draft="t1", remove=True)
        assert engine.versions() == [engine.LIVE]

    def test_a_bad_draft_name_or_a_missing_checkout_is_refused(self, drafts, checkout):
        with pytest.raises(CommandError):
            call_command("effectiveness_vendor", draft="../x", src=str(checkout))
        with pytest.raises(CommandError):
            call_command("effectiveness_vendor", draft="t2")
        with pytest.raises(CommandError):
            call_command("effectiveness_vendor", draft="t2", src=str(checkout), ref="no-such-ref")


# ------------------------------------------------------------------------------------------------- frozen


@pytest.mark.django_db
class TestFrozen:
    def test_freezing_keeps_the_numbers_as_submitted(self, ann, fake_people):  # noqa: F811
        record, _ = saved.save(ann, "Liberia", MBW)
        with pytest.raises(saved.SavedError):
            frozen.freeze(ann, record.pk, note="")  # a note says what it went to
        frozen.freeze(ann, record.pk, note="GiveWell proposal, Dec 2026", link="https://example.org/proposal")
        record.refresh_from_db()
        view = saved.as_dict(record, ann)["frozen"]
        assert view["note"] == "GiveWell proposal, Dec 2026" and view["link"] == "https://example.org/proposal"
        assert view["model_version"] == engine.LIVE and view["commit"] == engine.source()["commit"]
        assert view["headline"]["cost"] > 0 and view["models_moved"] == [] and view["now"] is None

    def test_a_frozen_link_cannot_be_replaced_but_its_note_can_change(self, ann, fake_people):  # noqa: F811
        record, _ = saved.save(ann, "Liberia", MBW)
        frozen.freeze(ann, record.pk, note="Sent")
        with pytest.raises(saved.SavedError) as e:
            saved.save(ann, "Liberia", {"models": "kc"}, overwrite=True)
        assert e.value.status == 409 and "frozen" in e.value.message
        again, _ = saved.save(ann, "Liberia", MBW, overwrite=True, note="same link")
        assert frozen.is_frozen(again)  # re-saving the same link keeps the record
        saved.update(ann, record.pk, note="renamed note")
        assert frozen.is_frozen(SavedScenario_get(record.pk))

    def test_when_the_models_move_todays_numbers_sit_beside_the_frozen_ones(self, ann, fake_people):  # noqa: F811
        record, _ = saved.save(ann, "Liberia", MBW)
        frozen.freeze(ann, record.pk, note="Sent")
        record.refresh_from_db()
        # as if it had been frozen against an older MBW at half today's cost
        f = record.saved_against["frozen"]
        f.update(commit="0" * 40, versions={"mbw": "0.9"})
        f["headline"] = {**f["headline"], "cost": f["headline"]["cost"] / 2}
        record.save()
        view = frozen.view(record, current=True)
        assert view["models_moved"] == ["mbw"]
        moves = {m["key"]: m for m in view["moves"]}
        assert moves["cost"]["change_pct"] == pytest.approx(100.0)
        assert moves["cost"]["frozen"] == f["headline"]["cost"] and view["now"]["cost"] == moves["cost"]["now"]

    def test_unfreezing_and_only_the_owner(self, ann, django_user_model, fake_people):  # noqa: F811
        bob = django_user_model.objects.create_user(username="bob", password="x")
        record, _ = saved.save(ann, "Liberia", MBW, shared=True)
        with pytest.raises(saved.SavedError) as e:
            frozen.freeze(bob, record.pk, note="mine now")
        assert e.value.status == 403
        frozen.freeze(ann, record.pk, note="Sent")
        frozen.unfreeze(ann, record.pk)
        assert not frozen.is_frozen(SavedScenario_get(record.pk))

    def test_over_http(self, ann, client, fake_people):  # noqa: F811
        record, _ = saved.save(ann, "Liberia", MBW)
        client.force_login(ann)
        url = reverse("cea:scenario_freeze", args=[record.pk])
        got = client.post(url, {"note": "Sent", "link": "https://example.org/p"}, content_type="application/json")
        assert got.status_code == 200 and got.json()["frozen"]["note"] == "Sent"
        assert (
            client.get(reverse("cea:scenario", args=[record.pk])).json()["frozen"]["link"] == "https://example.org/p"
        )
        page = client.get(reverse("cea:market") + f"?scenario={record.pk}")
        assert b"Frozen: submitted" in page.content and b"The models have not moved since" in page.content
        assert client.delete(url).json()["frozen"] is None


def test_the_drift_note_says_the_sheet_differs_from_what_labs_runs():
    from datetime import datetime, timezone

    from connect_labs.effectiveness import sheet_drift
    from connect_labs.effectiveness.tests.test_sheet_drift import report

    sheet_drift.record([report("mbw", False)], now=datetime(2026, 12, 1, tzinfo=timezone.utc))
    note = sheet_drift.drift_note()
    from django.core.cache import cache

    cache.delete(sheet_drift.STATUS_KEY)
    short = engine.source()["commit"][:7]
    assert f"differs from what Labs runs (connect-cea-models @ {short})" in note and "re-vendor" in note


def SavedScenario_get(pk):
    from connect_labs.effectiveness.models import SavedScenario

    return SavedScenario.objects.get(pk=pk)


# ------------------------------------------------------------------------------------------------- the tools


@pytest.mark.django_db
class TestTools:
    def test_model_run_takes_a_version_and_says_which(self, draft):
        live = cea.cea_model_run(None, model="mbw")
        d = cea.cea_model_run(None, model="mbw", model_version=DRAFT)
        assert d["model_version"]["name"] == DRAFT and live["model_version"]["live"]
        assert d["run"]["headline"]["multiple"] == pytest.approx(live["run"]["headline"]["multiple"] / 2)
        assert f"model_version={DRAFT}" in d["explorer_path"]
        with pytest.raises(MCPToolError):
            cea.cea_model_run(None, model="mbw", model_version="nope")

    def test_market_size_takes_a_version(self, draft, fake_people):  # noqa: F811
        live = cea.cea_market_size(None, indicator="u5mr", model="mbw")
        d = cea.cea_market_size(None, indicator="u5mr", model="mbw", model_version=DRAFT)
        assert d["model_version"]["name"] == DRAFT and f"model_version={DRAFT}" in d["explorer_path"]
        assert d["market"]["totals"]["market_usd"] == pytest.approx(2 * live["market"]["totals"]["market_usd"])

    def test_versions_tool_lists_and_compares(self, draft, ann, fake_people):  # noqa: F811
        assert [v["name"] for v in cea.cea_model_versions(ann)["versions"]] == [engine.LIVE, DRAFT]
        saved.save(ann, "MBW", MBW)
        got = cea.cea_model_versions(ann, draft=DRAFT)["compare"]
        assert got["moved"] == 1 and "mbw" in got["spec_changes"]
        with pytest.raises(MCPToolError):
            cea.cea_model_versions(ann, draft="nope")

    def test_freeze_tool_and_scenarios_show_it(self, ann, fake_people):  # noqa: F811
        rec = cea.cea_scenario_save(ann, name="Liberia", models=["mbw"], iso_codes=["NGA"])
        got = cea.cea_scenario_freeze(ann, id=rec["id"], note="Sent to funder", link="https://example.org/p")
        assert got["frozen"]["note"] == "Sent to funder" and got["frozen"]["headline"]
        listed = cea.cea_scenarios(ann)["mine"][0]
        assert listed["frozen"]["link"] == "https://example.org/p"
        assert cea.cea_scenarios(ann, id=rec["id"])["frozen"]["models_moved"] == []
        with pytest.raises(MCPToolError):
            cea.cea_scenario_freeze(ann, id=rec["id"], note="again")  # already frozen
        assert cea.cea_scenario_freeze(ann, id=rec["id"], unfreeze=True)["frozen"] is None
