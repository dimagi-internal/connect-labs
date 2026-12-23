"""The words of a visit's own form: what they are taken from, and who may read them.

The app is invented: this repo is public.
"""

import json

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client

from connect_labs.labs.access import scopes
from connect_labs.labsdata import question_labels, scope
from connect_labs.labsdata.scope import Opportunity
from connect_labs.mcp.tool_registry import MCPToolError
from connect_labs.mcp.tools import apps

HELD, NOT_HELD = 951, 952
URL = "/labs/data/api/question-labels/"


def _q(path, label, qtype="Text", **extra):
    return {"value": f"/data/{path}", "label": label, "type": qtype, **extra}


VISIT_FORM = {
    "xmlns": "x/visit",
    "questions": [
        _q("child", "About the child", "FieldList", is_group=True),
        _q(
            "child/signs",
            "**Which signs** do you see?",
            "MSelect",
            options=[{"value": "hot_skin", "label": "Hot skin"}, {"value": "cough", "label": None}],
        ),
        _q("child/age", "How old is ____?", "Int"),
        _q("child/tape", {"en": "MUAC < 115 <output value='/data/x'/> mm", "fr": "Autre"}),
        _q("child/story", "word " * 60),
        _q("child/shown", "Tell the mother", "Trigger"),
        _q("child/unlabelled", "child-unlabelled-label", label_ref="child-unlabelled-label"),
        _q("child/blank", "____"),
        _q("child/age_band", "#form/child/age_band", "DataBindOnly", tag="hidden", calculate="1"),
    ],
}
OTHER_FORM = {
    "xmlns": "x/other",
    "questions": [_q("child/age", "Age in weeks", "Int"), _q("place", "Where are you?")],
}
APPS = {"deliver_app": {"modules": [{"forms": [VISIT_FORM]}, {"forms": [OTHER_FORM]}]}}


def test_labels_are_clean_and_short_and_say_what_kind_of_node_each_is():
    got = question_labels.form_labels(VISIT_FORM)
    assert list(got)[:3] == ["form.child", "form.child.signs", "form.child.age"]  # form order
    assert got["form.child"] == {"label": "About the child", "group": True}
    assert got["form.child.signs"] == {
        "label": "Which signs do you see?",
        "multiple": True,
        "options": {"hot_skin": "Hot skin"},
    }
    assert got["form.child.age"] == {"label": "How old is …?"}
    assert got["form.child.tape"] == {"label": "MUAC < 115 … mm"}
    story = got["form.child.story"]
    assert len(story["label"]) <= question_labels.MAX_LABEL + 1 and story["label"].endswith("word…")
    assert len(story["full"]) == 299
    assert got["form.child.shown"]["unasked"] is True
    assert got["form.child.unlabelled"] == {"label": ""}
    assert got["form.child.blank"] == {"label": ""}
    assert got["form.child.age_band"] == {"label": "", "unasked": True}


def test_a_visit_reads_its_own_form_and_an_unknown_form_only_what_the_forms_agree_on():
    by_form = question_labels.app_labels(APPS)
    assert question_labels.for_visit(by_form, "x/other")["form.child.age"]["label"] == "Age in weeks"
    unknown = question_labels.for_visit(by_form, "x/none")
    assert "form.child.age" not in unknown  # two forms word it differently
    assert unknown["form.place"]["label"] == "Where are you?"


@pytest.mark.parametrize("none", [{}, None, {"deliver_app": None}, {"deliver_app": {"modules": None}}])
def test_no_app_is_no_labels(none):
    assert question_labels.app_labels(none) == {}


@pytest.fixture
def client(db, monkeypatch):
    cache.clear()
    monkeypatch.setattr(
        scopes,
        "holdings",
        lambda caller: scopes.Holdings(
            org_slugs=frozenset(), opportunity_ids=frozenset({HELD}), program_ids=frozenset()
        ),
    )
    monkeypatch.setattr(scope, "directory", lambda caller: {HELD: Opportunity(id=HELD, name="Opp", llo="LLO")})
    c = Client()
    c.force_login(get_user_model().objects.create_user(username="labels-reader", password="x"))
    yield c
    cache.clear()


def _post(client, asked=HELD, read=HELD):
    body = {"opportunity_ids": [read], "opportunity_id": asked, "xmlns": "x/visit"}
    return client.post(URL, json.dumps(body), content_type="application/json")


def test_the_endpoint_reads_the_app_once_per_person(client, monkeypatch):
    reads = []
    monkeypatch.setattr(apps, "app_structure", lambda user, opp, side, **k: reads.append((opp, side)) or APPS)
    first, second = _post(client), _post(client)
    assert first.status_code == 200, first.content
    assert first.json()["available"] is True
    assert first.json()["questions"]["form.child"]["label"] == "About the child"
    assert second.json() == first.json()
    assert reads == [(HELD, "deliver")]


def test_an_opportunity_the_person_does_not_hold_is_refused(client, monkeypatch):
    monkeypatch.setattr(apps, "app_structure", lambda *a, **k: pytest.fail("read an app nobody checked"))
    assert _post(client, asked=NOT_HELD, read=NOT_HELD).status_code == 403
    beside = _post(client, asked=NOT_HELD)  # a held selection does not carry another opportunity
    assert beside.status_code == 403 and beside.json()["error"] == "not_held"
    assert _post(client, asked=str(HELD)).status_code == 403
    assert _post(Client()).status_code == 302


def test_an_app_that_cannot_be_read_is_said_not_raised(client, monkeypatch):
    def refuse(*a, **k):
        raise MCPToolError("NOT_FOUND", "no HQ key")

    monkeypatch.setattr(apps, "app_structure", refuse)
    res = _post(client)
    assert res.status_code == 200 and res.json() == {"available": False, "questions": {}}
