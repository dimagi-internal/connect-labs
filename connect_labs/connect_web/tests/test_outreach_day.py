"""The Outreach day page's own code against its form: a day, its people and a photo in one submission."""

import base64
import csv
import xml.etree.ElementTree as ET
from pathlib import Path

import httpx
import pytest

from connect_labs.commcare_screens import http
from connect_labs.workflow.templates import outreach_day
from connect_labs.workspace_core import direct as core

from .test_direct import acting  # noqa: F401
from .test_screen_routes import screen  # noqa: F401

pytestmark = pytest.mark.django_db
FORM = "http://openrosa.org/formdesigner/form-features-outreach"
#: The form and lookup table to put in a project for this page (docs/CUSTOM_SCREENS.md).
APP = Path(outreach_day.__file__).parent / "outreach_day_app"
CLINICS = list(csv.DictReader((APP / "clinic.csv").open()))
SUITE = f"""<suite version="1"><xform><resource id="f" version="1"><location authority="local">
  ./modules-0/forms-0.xml</location></resource></xform>
  <entry><form>{FORM}</form><command id="m0-f0"><text>r</text></command>
  <instance id="commcaresession" src="jr://instance/session"/>
  <session><datum id="case_id_new_outreach_day_0" function="uuid()"/></session></entry></suite>"""
#: HQ adds the meta block as it builds an app.
XFORM = (
    (APP / "record_outreach_day.xml")
    .read_text()
    .replace("</data>", "<meta><userID/><timeEnd/></meta></data>", 1)
    .replace(
        "</model>",
        '<setvalue event="xforms-ready" ref="/data/meta/userID"'
        " value=\"instance('commcaresession')/session/context/userid\"/>"
        '<setvalue event="xforms-revalidate" ref="/data/meta/timeEnd" value="now()"/></model>',
    )
)
JPEG = base64.b64encode(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"\x00" * 64 + b"\xff\xd9").decode()


@pytest.fixture
def outreach(screen, servers, monkeypatch):  # noqa: F811
    """The page's requests, with the outreach app on HQ. ``outreach.sent``: the raw submissions."""
    screen.kept["code"] = outreach_day.TEMPLATE["render_code"]
    screen.sent = []
    for kept in ("_SUITES", "_CONTRACTS"):  # the same build number holds another app in other tests
        monkeypatch.setattr(core, kept, {})
    clinics = "".join("<clinic>" + "".join(f"<{k}>{v}</{k}>" for k, v in c.items()) + "</clinic>" for c in CLINICS)
    table = f'<fixture id="item-list:clinic" user_id="u"><clinic_list xmlns="">{clinics}</clinic_list></fixture>'

    servers.restore_xml = servers.restore_xml.replace("</Registration>", f"</Registration>{table}")

    def hq(request):
        path = request.url.path
        if path.endswith("suite.xml") and "media" not in path:
            return httpx.Response(200, content=SUITE.encode())
        if path.endswith("/modules-0/forms-0.xml"):
            return httpx.Response(200, content=XFORM.encode())
        if "/receiver/" in path:
            screen.sent.append(request.read())
            return httpx.Response(201, content=b"")
        return servers.handle(request)

    monkeypatch.setattr(http, "TRANSPORT", httpx.MockTransport(hq))
    return screen


def answers(*people) -> dict:
    return {"clinic": CLINICS[0]["id"], "day": "2026-12-04", "person": list(people)}


def test_the_project_has_what_the_page_names(outreach):
    assert outreach("project").json()["ready"] is True


def test_a_day_its_people_and_a_photo_are_one_submission(outreach):
    people = [
        {"name": "Ada", "age": 11, "vaccines": ["hpv"], "photo": {"file": "p.jpg"}},
        {"name": "Ben", "age": 0, "vaccines": ["bcg", "opv"]},
    ]
    got = outreach("submit", form=FORM, answers=answers(*people), files={"p.jpg": JPEG}).json()
    assert got["submitted"] is True, got
    (sent,) = outreach.sent
    start = sent.index(b"<?xml")
    form = ET.fromstring(sent[start : sent.index(b"\r\n--", start)])
    assert b"Content-Type: image/jpeg" in sent and base64.b64decode(JPEG) in sent
    cases = [el for el in form.iter() if el.tag.endswith("}case")]
    text = [{el.tag.split("}")[-1]: el.text for el in case.iter()} for case in cases]
    assert sorted(t["case_type"] for t in text) == ["outreach_day", "outreach_person", "outreach_person"]
    day = next(c for c, t in zip(cases, text) if t["case_type"] == "outreach_day")
    assert {t["parent"] for t in text if "parent" in t} == {day.get("case_id")}
    assert next(t for t in text if t["case_type"] == "outreach_day")["doses"] == "3"
    (deliver,) = (el for el in form.iter() if el.tag.endswith("}deliver"))
    assert deliver.findtext("{*}entity_id") == day.get("case_id")
    assert all(c.get("date_modified") and c.get("user_id") for c in cases)


def test_the_forms_own_rule_refuses_a_day(outreach):
    given = answers({"name": "Ada", "age": 4, "vaccines": ["hpv"]})
    assert "person[0].vaccines" in outreach("check", form=FORM, answers=given).json()["errors"]
    got = outreach("submit", form=FORM, answers=given).json()
    assert got["submitted"] is False and "HPV" in got["errors"]["person[0].vaccines"]
    assert outreach.sent == []
