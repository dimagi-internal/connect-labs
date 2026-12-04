"""The CEA investigation tracker: its registry, live ranges, linked models and the public page."""

import pytest
from django.urls import reverse

from connect_labs.effectiveness import engine, explore, investigations

TIERS = ["above_bar", "pipeline", "exploratory", "linked", "not_modelling"]


@pytest.fixture
def signed_in(client, django_user_model):
    client.force_login(django_user_model.objects.create_user(username="cea-tracker", password="x"))
    return client


def test_the_registry_holds_the_tiers_in_order_and_every_entry_sits_in_one():
    assert [t["key"] for t in investigations.tiers()] == TIERS
    keys = [e["key"] for e in investigations.entries()]
    assert len(keys) == len(set(keys))
    for e in investigations.entries():
        assert e["tier"] in TIERS, e["key"]
        assert e["intervention"] and e["description"] and e["dimagi_status"], e["key"]
        assert e["source_note"]["date"] and e["source_note"]["text"], e["key"]


def test_the_three_labs_models_are_set_apart_above_the_bar():
    above = [e for e in investigations.entries() if e["tier"] == "above_bar"]
    assert sorted(e["labs_model"] for e in above) == sorted(engine.MODELS)
    # Nothing else claims to be computed by Labs.
    assert all(not e["labs_model"] for e in investigations.entries() if e["tier"] != "above_bar")


def test_every_external_link_records_how_it_was_checked_and_every_figure_quotes_its_page():
    for e in investigations.entries():
        ext = e.get("external")
        if ext:
            assert ext["url"].startswith("https://"), e["key"]
            assert ext["publisher"] and ext["title"], e["key"]
            assert ext["checked"]["on"] and ext["checked"]["how"], e["key"]
        if e.get("published"):
            assert ext, f"{e['key']}: a published figure needs the page it came from"
            assert e["published"]["quote"] and e["published"]["units"] and e["published"]["citation"], e["key"]


@pytest.mark.parametrize("model", engine.MODELS)
def test_a_labs_models_range_is_worked_out_from_the_model_not_typed(model):
    got = investigations.labs_range(model)
    base = explore.run(model)["headline"]["multiple"]
    xs = [s["multiple"] for s in explore.scenarios(model)]
    assert got["base"] == pytest.approx(base)
    assert got["low"] == pytest.approx(min([base, *xs]))
    assert got["high"] == pytest.approx(max([base, *xs]))
    assert got["low"] <= got["base"] <= got["high"]
    # The registry itself carries no number for a Labs model.
    e = next(e for e in investigations.entries() if e["labs_model"] == model)
    assert "range" not in e


def test_the_chc_range_is_the_specs_own_scenarios():
    got = investigations.labs_range("chc")
    assert got["base"] == pytest.approx(6.095357753901075)
    assert got["low"] == pytest.approx(3.81, abs=0.01)  # the spec's low-burden scenario (Uganda)
    assert got["high"] == pytest.approx(29.81, abs=0.01)  # North West Nigeria at $1.44 a visit


def test_a_linked_model_cannot_be_run_with_labs_dials():
    assert investigations.is_linked("pmc")
    with pytest.raises(investigations.LinkedModelError) as exc:
        investigations.refuse_run("pmc")
    assert "GiveWell's model, linked; Labs does not compute it" in exc.value.message
    investigations.refuse_run("chc")  # a Labs model runs


def test_linked_figures_are_read_only_quotes_with_their_label():
    figures = investigations.linked_figures()
    assert set(figures) == {"pmc", "smc"}  # chlorine is linked but its page states no multiple
    assert figures["smc"]["published"]["low"] == 10 and figures["smc"]["published"]["high"] == 28
    assert figures["pmc"]["label"] == "GiveWell's model, linked; Labs does not compute it"


def test_the_public_view_drops_owners():
    public = investigations.tracker(public=True)
    staff = investigations.tracker(public=False)
    for t in public["tiers"]:
        for e in t["entries"]:
            assert "owner" not in e and "internal_note" not in e
    owners = {e["key"]: e.get("owner") for t in staff["tiers"] for e in t["entries"]}
    assert owners["rutf"] == "Matt Lee"


@pytest.mark.django_db
def test_the_tracker_page_is_public_and_shows_no_owners(client):
    resp = client.get(reverse("cea:investigations"))
    assert resp.status_code == 200
    html = resp.content.decode()
    for label in ("Above the bar: Dimagi models", "Pipeline", "Exploratory", "Linked external models"):
        assert label in html
    assert "Computed live by Labs" in html
    assert "Link to add." in html  # SQ-LNS: no confirmed link yet
    assert "Matt Lee" not in html and "Shayoni" not in html and "Richmond" not in html
    assert "docs.google.com" not in html
    assert "Prysm" not in html and "proposal" not in html  # funder and deal notes are internal
    assert 'data-testid="cea-tabs"' not in html  # the other tabs need a login


@pytest.mark.django_db
def test_a_signed_in_person_sees_owners_tabs_and_links_into_the_models(signed_in):
    html = signed_in.get(reverse("cea:investigations")).content.decode()
    assert "Matt Lee" in html
    assert "Internal: Needed for the Prysm family planning opportunities." in html
    assert 'data-testid="cea-tabs"' in html and "Investigation tracker" in html
    assert reverse("cea:models") + "?models=mbw" in html


@pytest.mark.django_db
def test_the_models_page_lists_linked_models_labelled(signed_in):
    html = signed_in.get(reverse("cea:models")).content.decode()
    assert 'data-testid="linked-models"' in html
    assert "model, linked; Labs does not compute it" in html  # the apostrophe is HTML-escaped
    assert "Seasonal malaria chemoprevention" in html


@pytest.mark.django_db
def test_asking_the_explorer_to_run_a_linked_model_says_why_it_cannot(signed_in):
    resp = signed_in.get(reverse("cea:models_run") + "?model=smc")
    assert resp.status_code == 400
    assert "Labs does not compute it" in resp.json()["error"]
    page = signed_in.get(reverse("cea:models") + "?model=pmc").content.decode()
    assert "cannot be run with Labs" in page
