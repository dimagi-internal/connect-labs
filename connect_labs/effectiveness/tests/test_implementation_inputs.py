"""Implementations under a scenario's stances and baseline method (owner, 2026-12-02): the same judgement calls as
Market size and the Workspace, applied per area of a delivered opportunity."""

from __future__ import annotations

import pytest
from django.urls import reverse

from connect_labs.effectiveness import choices
from connect_labs.effectiveness import implementation as cea
from connect_labs.effectiveness import place_risk, places, sources
from connect_labs.effectiveness.tests.test_engine_places_and_delivery import _opp, _visit, _work


def _row(oid, link=None):
    """One opportunity's row under the scenario a link describes, as the page reads it."""
    return next(r for r in cea.ranking(scenario=cea.scenario_of(link or {}))["rows"] if r["id"] == oid)


def _campaign(oid, service="chc"):
    _opp(oid, service=service)
    for i in range(10):
        _visit(oid, 0.5, 0.5)
        _work(oid, 1.0, f"p-{oid}-{i}")
    places.refresh({oid: "NGA"})


@pytest.mark.django_db
@pytest.mark.usefixtures("un_default")
class TestStancesOnImplementations:
    def test_no_settings_is_the_models_as_published(self, nigeria):
        _campaign(1)
        assert _row(1) == _row(1, {})
        assert cea.ranking()["choices"]["used"] == []

    def test_delivery_confidence_scales_the_multiple_and_the_deaths(self, nigeria):
        _campaign(1)
        base, low = _row(1), _row(1, {"confidence": "0.8"})
        assert low["x"] == pytest.approx(base["x"] * 0.8)
        assert low["deaths_averted"] == pytest.approx(base["deaths_averted"] * 0.8)

    def test_another_source_moves_the_mortality_inputs_and_says_so(self, nigeria):
        if len({f["family"] for f in sources.held("chc", "NGA")}) < 2:
            pytest.skip("the vendored sources hold one family for Nigeria")
        _campaign(1)
        gbd = {"sources": "gbd"}
        assert cea.scenario_of(gbd).values()  # not the default
        moved = _row(1, gbd)
        assert moved["model_x"] != pytest.approx(_row(1)["model_x"])
        assert cea.ranking(scenario=cea.scenario_of(gbd))["choices"]["used"]

    def test_the_detail_lists_the_multiple_on_each_source_and_follows_the_link(
        self, nigeria, client, django_user_model
    ):
        _campaign(1)
        client.force_login(django_user_model.objects.create_user(username="s", email="s@x.org", password="x"))
        url = reverse("cea:implementation_opp", args=[1])
        data = client.get(url + "?format=json").json()
        fams = {f["family"] for f in sources.held("chc", "NGA")}
        if len(fams) >= 2:
            assert {s["source"] for s in data["by_source"]} == fams
            igme = next(s for s in data["by_source"] if s["source"] == "igme")
            assert igme["x"] == pytest.approx(data["row"]["x"])  # the UN estimate is the default
        conf = client.get(url + "?format=json&confidence=0.8").json()
        assert conf["row"]["x"] == pytest.approx(data["row"]["x"] * 0.8)

    def test_the_page_and_its_view_carry_the_settings(self, nigeria, client, django_user_model):
        _campaign(1)
        client.force_login(django_user_model.objects.create_user(username="p", email="p@x.org", password="x"))
        page = client.get(reverse("cea:implementation") + "?confidence=0.8")
        assert page.status_code == 200
        assert b'data-testid="settings-rail"' in page.content  # the shared rail holds the stances
        view = client.get(reverse("cea:implementation_view") + "?confidence=0.8").json()
        assert view["choices"]["used"]
        row = next(r for r in view["rows"] if r["id"] == 1)
        assert row["x"] == pytest.approx(_row(1)["x"] * 0.8)

    def test_the_agent_tool_takes_the_same_settings(self, nigeria):
        from connect_labs.mcp.tools import cea as tool

        _campaign(1)
        plain = tool.cea_opportunities(None, opportunity_ids=[1])
        low = tool.cea_opportunities(None, opportunity_ids=[1], effectiveness={"confidence": "0.8"})
        assert low["rows"][0]["x"] == pytest.approx(plain["rows"][0]["x"] * 0.8)
        assert low["choices"]["used"] and not plain["choices"]["used"]

    def test_kangaroo_care_takes_the_chosen_familys_newborn_mortality(self, nigeria):
        if "gbd" not in {f["family"] for f in sources.held("kc", "NGA")}:
            pytest.skip("no GBD newborn mortality vendored for Nigeria")
        _campaign(2, service="kmc")
        gbd = {"sources": "gbd"}
        # Kano is a state GBD estimates in its own right: its risk is GBD's own Kano newborn mortality over GBD's
        # reference, in place of the fixture's 40 per 1,000 over Nigeria's UN reference (sources.kc_risk with the area)
        k = sources.kc_risk(choices.baseline(cea.scenario_of(gbd).values()), "NGA", place_name="Kano", local_nmr=40.0)
        assert k["area"] is True
        expected = _row(2)["model_x"] * k["factor"] * place_risk.reference("kc", "NGA") / k["reference"]
        assert _row(2, gbd)["model_x"] == pytest.approx(expected, rel=1e-6)


@pytest.mark.django_db
class TestServiceSetByHand:
    """A delivery type a person corrected (``PulseServiceOverride``) wins over Connect's on every refresh."""

    def test_a_non_managed_campaign_set_to_chc_is_valued(self, nigeria):
        from io import StringIO

        from django.core.management import CommandError, call_command

        from connect_labs.pulse import ingest
        from connect_labs.pulse.models import PulseOpportunity, PulseProgram

        PulseProgram.objects.create(
            program_id=187, name="Legacy Real Program", delivery_type="non-managed-opportunity"
        )
        _opp(9, service="non-managed-opportunity")
        _opp(10, service="chc")  # so "chc" is a type Labs uses
        PulseOpportunity.objects.filter(opportunity_id=9).update(program_id=187)
        for i in range(10):
            _work(9, 1.0, f"c-{i}")
        assert _row(9)["status"] == "no_model"
        with pytest.raises(CommandError):
            call_command("pulse_set_service", "9", "chc")  # no evidence
        call_command("pulse_set_service", "9", "chc", note="a campaign recorded as non-managed", stdout=StringIO())
        ingest.reclassify_opportunities()  # the next refresh keeps it: the programme's type does not win back
        assert PulseOpportunity.objects.get(opportunity_id=9).service_slug == "chc"
        assert _row(9)["status"] == "modelled"
        call_command("pulse_set_service", "9", clear=True, stdout=StringIO())
        assert PulseOpportunity.objects.get(opportunity_id=9).service_slug == "non-managed-opportunity"


@pytest.mark.django_db
@pytest.mark.usefixtures("un_default")
class TestTheSameControlsAsTheScenarioPages:
    """Implementations takes every input a scenario link carries, through the same settings rail (2026-12-03)."""

    def test_a_model_input_moves_the_ranking_as_it_moves_a_market(self, nigeria):
        _campaign(1)
        plain = next(r for r in cea.view(cea.scenario_of({}), {})["rows"] if r["id"] == 1)
        link = {"i.chc.ors_red": "0.05"}
        moved = next(r for r in cea.view(cea.scenario_of(link), link)["rows"] if r["id"] == 1)
        assert moved["model_x"] < plain["model_x"]

    def test_a_typed_input_wins_over_the_places_own_figure_as_on_a_market(self, nigeria):
        """Market size puts the person's inputs over a place's figures (``market.size``); so does a delivery."""
        _campaign(1)
        low, high = _row(1, {"i.chc.deaths": "10"}), _row(1, {"i.chc.deaths": "1000"})
        assert low["model_x"] < high["model_x"]

    def test_the_counted_dial_is_a_deliverys_and_kangaroo_care_starts_at_everyone(self, nigeria):
        _campaign(1)
        sc = cea.scenario_of({})
        assert sc.dials_for("kc")["counted"] == 100.0
        half = cea.view(cea.scenario_of({"chc_counted": "50"}), {})
        row = next(r for r in half["rows"] if r["id"] == 1)
        assert row["reached"] == pytest.approx(_row(1)["reached"] * 0.5)

    def test_an_input_that_is_not_the_models_is_refused_in_words(self, nigeria, client, django_user_model):
        client.force_login(django_user_model.objects.create_user(username="e", email="e@x.org", password="x"))
        got = client.get(reverse("cea:implementation_view") + "?i.chc.moon=1")
        assert got.status_code == 400 and "moon" in got.json()["error"]

    def test_the_rail_leaves_out_places_the_plan_and_what_a_delivery_does_not_use(self):
        from connect_labs.effectiveness import describe

        rail = describe.rail(describe.IMPLEMENTATION)
        keys = {s["key"] for s in rail}
        assert "places" not in keys and "plan" not in keys
        assert {"programmes", "baseline", "effectiveness", "cost"} <= keys
        held = {k for s in rail for k in s["settings"]}
        assert not held & {"trust", "place_risk", "cost_basis", "dial.reach"}
        assert {"dial.effect", "dial.extra", "dial.counted", "bar", "baseline_method"} <= held

    def test_the_page_starts_every_programme_and_every_dial_at_the_models_own(
        self, nigeria, client, django_user_model
    ):
        _campaign(1)
        client.force_login(django_user_model.objects.create_user(username="r", email="r@x.org", password="x"))
        page = client.get(reverse("cea:implementation"))
        assert b'data-testid="settings-rail"' in page.content
        data = page.context["page"]
        assert sorted(data["state"]["models"]) == ["chc", "kc", "mbw"]
        # a delivery's people are counted: its dial is "people counted", every programme starting at everyone
        assert data["state"]["dials"]["kc"]["counted"] == 100.0
        assert [d["key"] for d in data["dials"]] == ["extra", "effect", "counted"]
        assert data["api_url"] == reverse("cea:implementation_view")

    def test_the_counted_dial_is_described_in_its_own_words(self):
        from connect_labs.effectiveness import describe

        d = describe.describe(cea.scenario_of({"models": "mbw", "mbw_counted": "50"}), page=describe.IMPLEMENTATION)
        (item,) = (i for a in d["areas"] for i in a["changes"])
        assert item["value"] == "50% of the people a delivery counted" and "place" not in item["value"]
