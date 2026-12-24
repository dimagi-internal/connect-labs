"""The Outreach day page (``workflow/templates/outreach_day.py``) against its form: what every caller's version does.

A test module subclasses `OutreachDay` and gives it an ``outreach``: ``ask(operation, **body)`` posts as the page's
frame does and returns the response, ``sent()`` gives the raw forms HQ received. The caller must hold the request to
`RENDER_CODE`, the page's own code, unchanged.
"""

import base64
import csv
import xml.etree.ElementTree as ET
from pathlib import Path

from connect_labs.workflow.templates import outreach_day

RENDER_CODE = outreach_day.TEMPLATE["render_code"]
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
_ROWS = "".join("<clinic>" + "".join(f"<{k}>{v}</{k}>" for k, v in c.items()) + "</clinic>" for c in CLINICS)
LOOKUPS = f'<fixture id="item-list:clinic" user_id="u"><clinic_list xmlns="">{_ROWS}</clinic_list></fixture>'
#: The released app's files, as `stub_hq.StubHQ.files` takes them.
FILES = {"suite.xml": SUITE.encode(), "modules-0/forms-0.xml": XFORM.encode()}
JPEG = base64.b64encode(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"\x00" * 64 + b"\xff\xd9").decode()


def answers(*people) -> dict:
    return {"clinic": CLINICS[0]["id"], "day": "2026-12-04", "person": list(people)}


class OutreachDay:
    def test_the_project_has_what_the_page_names(self, outreach):
        got = outreach.ask("project")
        assert got.status_code == 200 and got.json()["ready"] is True, got.content

    def test_a_day_its_people_and_a_photo_are_one_submission(self, outreach):
        people = [
            {"name": "Ada", "age": 11, "vaccines": ["hpv"], "photo": {"file": "p.jpg"}},
            {"name": "Ben", "age": 0, "vaccines": ["bcg", "opv"]},
        ]
        got = outreach.ask("submit", form=FORM, answers=answers(*people), files={"p.jpg": JPEG}).json()
        assert got["submitted"] is True, got
        (sent,) = outreach.sent()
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

    def test_the_forms_own_rule_refuses_a_day(self, outreach):
        given = answers({"name": "Ada", "age": 4, "vaccines": ["hpv"]})
        assert "person[0].vaccines" in outreach.ask("check", form=FORM, answers=given).json()["errors"]
        got = outreach.ask("submit", form=FORM, answers=given).json()
        assert got["submitted"] is False and "HPV" in got["errors"]["person[0].vaccines"]
        assert outreach.sent() == []
