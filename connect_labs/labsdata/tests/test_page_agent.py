"""The Data page offers the agent for data work (one that handles sensitive data, labsdata) read-only on
sensitive-data
runners; with none, no agent at all. Every other page is unchanged."""

from unittest import mock

import pytest

from connect_labs.labs import canopy_panel
from connect_labs.labsdata import scope
from connect_labs.labsdata.scope import Opportunity

OPP = Opportunity(id=951, name="Opp P", llo="LLO P")


def test_with_no_agent_for_data_work_the_data_pages_offer_no_agent(canopy_agents):
    canopy_agents("ace")
    here = canopy_panel.data_page_agent()
    assert not here.ok and "no agent for data work" in here.reasons[0]


def test_an_agent_handling_sensitive_data_labs_shows_is_offered_on_the_data_pages_on_sensitive_data_runners(
    canopy_agents, fake_canopy
):
    canopy_agents("ace", offered=["labsdata"])  # shown, and canopy declares it handles sensitive data
    fake_canopy.declare_sensitive("labsdata")
    here = canopy_panel.data_page_agent()
    assert here.ok and here.read_only
    assert here.page_agent.agent == "labsdata"
    assert here.page_agent.runner_requirements == ("sensitive_data",)
    assert here.page_agent.panel == {"mode": "docked", "width": 560, "expandable": True}


def test_sensitive_data_ticked_counts_toward_clearance_but_canopy_must_still_vouch(canopy_agents):
    # The site does not require sensitive-data runners; a read-only page does, always.
    canopy_agents("ace", sensitive_data=["labsdata"])
    with mock.patch.object(canopy_panel, "CANOPY_EXECUTION_STATEMENTS", False):  # an SDK that cannot verify
        refused = canopy_panel.sensitive_data_clearance("labsdata")
    assert not refused.granted and "vouch" in refused.reason
    with mock.patch.object(canopy_panel, "CANOPY_EXECUTION_STATEMENTS", True):
        assert canopy_panel.sensitive_data_clearance("labsdata").granted
        # The default agent is not cleared just because the data agent is.
        assert not canopy_panel.sensitive_data_clearance("ace").granted
        # An agent with "Sensitive data" is only ever offered on sensitive-data runners.
        assert canopy_panel.availability("labsdata", canopy_panel.NO_VISIT_DATA).page_agent.runner_requirements == (
            "sensitive_data",
        )


def test_panel_signs_the_pages_agent_and_requirements_into_the_page(canopy_agents):
    canopy_agents("ace")
    captured = {}

    def fake_panel_context(request, **kwargs):
        captured.update(kwargs)
        return {"ready": True}

    page = canopy_panel.PageAgent(agent="labsdata", runner_requirements=("sensitive_data",), panel={"mode": "docked"})
    available = canopy_panel.Availability(True, "labsdata", True, (), page)
    with mock.patch("canopy_sdk.django.pages.panel_context", fake_panel_context):
        canopy_panel.panel(None, reads=canopy_panel.NO_VISIT_DATA, available=available, resource="labs-data://")
    assert captured["agent"] == "labsdata"
    assert captured["runner_requirements"] == ["sensitive_data"]
    assert captured["panel"] == {"mode": "docked"}

    captured.clear()
    with mock.patch("canopy_sdk.django.pages.panel_context", fake_panel_context):
        canopy_panel.panel(None, reads=canopy_panel.NO_VISIT_DATA, resource="labs-data://")
    assert "agent" not in captured and "runner_requirements" not in captured and "panel" not in captured


def test_no_panel_at_all_when_canopy_has_said_nothing(fake_canopy):
    fake_canopy.set(None)
    with mock.patch("canopy_sdk.django.pages.panel_context") as sdk:
        assert canopy_panel.panel(None, reads=canopy_panel.NO_VISIT_DATA, resource="labs-data://") is None
    sdk.assert_not_called()


@pytest.mark.django_db
def test_the_data_page_asks_for_labsdata_when_configured(client, django_user_model, canopy_agents, fake_canopy):
    canopy_agents("ace", offered=["labsdata"])
    fake_canopy.declare_sensitive("labsdata")
    user = django_user_model.objects.create_user(username="labsdata-page-agent", password="x")
    client.force_login(user)
    seen = {}

    def fake_panel(request, *, reads, available=None, **kwargs):
        seen["available"] = available
        return None

    with (
        mock.patch.object(scope, "directory", return_value={OPP.id: OPP}),
        mock.patch.object(canopy_panel, "panel", fake_panel),
    ):
        assert client.get(f"/labs/data/?opps={OPP.id}").status_code == 200
    assert seen["available"].page_agent.agent == "labsdata"
    assert seen["available"].page_agent.runner_requirements == ("sensitive_data",)


# -- generated synthetic data only: labsdata-nozdr on an ordinary runner ----------------------


def _generated(ids):
    return mock.patch(
        "connect_labs.labs.synthetic.provenance.generated_opportunity_ids", lambda wanted: set(wanted) & set(ids)
    )


def test_on_generated_data_only_the_synthetic_data_agent_is_offered_on_ordinary_runners(canopy_agents, settings):
    settings.LABS_SYNTHETIC_DATA_AGENT = "labsdata-nozdr"
    canopy_agents("ace", offered=["labsdata-nozdr"])  # labsdata itself has no ready sensitive-data runner
    with _generated({10131}):
        here = canopy_panel.data_page_agent(opportunity_ids=[10131])
    assert here.ok and here.slug == "labsdata-nozdr"
    assert here.page_agent.agent == "labsdata-nozdr"
    assert "sensitive_data" not in here.page_agent.runner_requirements
    assert here.page_agent.panel == canopy_panel.DATA_PANEL


def test_a_page_with_any_production_opportunity_never_gets_the_synthetic_data_agent(canopy_agents, settings):
    settings.LABS_SYNTHETIC_DATA_AGENT = "labsdata-nozdr"
    canopy_agents("ace", offered=["labsdata-nozdr"])
    with _generated({10131}):
        assert not canopy_panel.data_page_agent(opportunity_ids=[10131, 951]).ok
        assert not canopy_panel.data_page_agent(opportunity_ids=[]).ok
        assert not canopy_panel.data_page_agent().ok


def test_the_synthetic_data_agent_must_be_shown_in_labs_and_can_be_turned_off(canopy_agents, settings):
    canopy_agents("ace")  # not shown
    settings.LABS_SYNTHETIC_DATA_AGENT = "labsdata-nozdr"
    with _generated({10131}):
        assert not canopy_panel.data_page_agent(opportunity_ids=[10131]).ok
        canopy_agents("ace", offered=["labsdata-nozdr"])
        settings.LABS_SYNTHETIC_DATA_AGENT = ""
        assert not canopy_panel.data_page_agent(opportunity_ids=[10131]).ok


def test_a_ready_sensitive_data_agent_still_wins_on_generated_data(canopy_agents, fake_canopy, settings):
    settings.LABS_SYNTHETIC_DATA_AGENT = "labsdata-nozdr"
    canopy_agents("ace", offered=["labsdata", "labsdata-nozdr"])
    fake_canopy.declare_sensitive("labsdata")
    with _generated({10131}):
        here = canopy_panel.data_page_agent(opportunity_ids=[10131])
    assert here.ok and here.page_agent.agent == "labsdata"
    assert here.page_agent.runner_requirements == ("sensitive_data",)


def test_the_synthetic_data_agent_can_be_asked_for_but_never_beside_production_data(
    canopy_agents, fake_canopy, settings
):
    settings.LABS_SYNTHETIC_DATA_AGENT = "labsdata-nozdr"
    canopy_agents("ace", offered=["labsdata", "labsdata-nozdr"])
    fake_canopy.declare_sensitive("labsdata")

    def asked(ids):
        return canopy_panel.data_page_agent(opportunity_ids=ids, prefer_synthetic=True).page_agent.agent

    with _generated({10131}):
        assert asked([10131]) == "labsdata-nozdr"
        assert asked([10131, 951]) == "labsdata"
        assert asked([]) == "labsdata"


@pytest.mark.django_db
@pytest.mark.parametrize(
    "query, preferred", [("&assistant=synthetic", True), ("&assistant=other", False), ("", False)]
)
def test_the_page_passes_on_what_it_opened_on_and_whether_it_was_asked(client, django_user_model, query, preferred):
    client.force_login(django_user_model.objects.create_user(username="synthetic-asker", password="x"))
    opp = Opportunity(id=OPP.id, name=OPP.name, llo=OPP.llo, program_id=77)
    with (
        mock.patch.object(scope, "directory", return_value={opp.id: opp}),
        mock.patch.object(canopy_panel, "data_page_agent") as chosen,
        mock.patch.object(canopy_panel, "panel", return_value=None),
    ):
        assert client.get(f"/labs/data/?programs=77{query}").status_code == 200
    # A program is its opportunities: the choice is made on every one of them.
    assert list(chosen.call_args.kwargs["opportunity_ids"]) == [opp.id]
    assert chosen.call_args.kwargs["prefer_synthetic"] is preferred
