"""The demo forms (`oracle/features.py`), filled in here with the answers a screen sends."""

import xml.etree.ElementTree as ET
from datetime import datetime, timezone

import pytest

from .. import casedb, contract, direct, files, form
from .oracle.features import CLINICS, FETCHED, FILES, FORMS, LABELS, PROJECT, files_in

RUNS = [(k, answers) for k, f in FORMS.items() for answers, _ in f["runs"]]
BAD = [(k, answers, question) for k, f in FORMS.items() for answers, question in f["bad"]]


def _clinics():
    table = ET.Element("clinic_list")
    for row in CLINICS:
        clinic = ET.SubElement(table, "clinic")
        for name, value in row.items():
            ET.SubElement(clinic, name).text = value
    return table


def _outside():
    out = {f"jr://{'instance' if k == 'ledgerdb' else 'fixture'}/{k}": ET.fromstring(x) for k, x in PROJECT.items()}
    return {**out, "jr://fixture/item-list:clinic": _clinics()}


def _store(case_id):
    return {"case_id": case_id, "case_type": "store", "case_name": LABELS[case_id], "owner_id": "u1", "closed": False,
            "properties": {}, "index": {}}  # fmt: skip


def _fill(key, answers):
    # HQ adds the meta block as it builds an app
    xml = FORMS[key]["xml"].replace(
        "</data></instance>", "<meta><userID>u1</userID><timeEnd/></meta></data></instance>", 1).replace(
        "</model>", '<setvalue event="xforms-revalidate" ref="/data/meta/timeEnd" value="now()"/></model>')  # fmt: skip
    c = contract.compile_xform(xml)
    assert not c.unsupported
    f = form.Form(c, form.Session(
        user_id="u1", username="worker", device_id="d", app_version="v", data={"case_id": "h1"},
        casedb=casedb.casedb(direct.Restore("u1", "worker", [_store("store-a"), _store("store-b")])), now=datetime.now(timezone.utc),
        files={n: files.File(n, len(FILES[n]), FILES[n][:1024], FILES[n]) for n in files_in(answers)},
        outside=_outside().get, user_data={"commcare_project": "p", "commcare_location_id": "l1"},
        fetch=lambda address, params: FETCHED[address]))  # fmt: skip
    f.answer(answers)
    f.validate()
    f.finalize()
    return f


@pytest.mark.parametrize("key,answers", RUNS)
def test_a_demo_form_takes_its_answers(key, answers):
    _fill(key, answers).case_transactions()


def test_a_form_reads_the_projects_own_data():
    got = _fill("project", {"store": "store-b", "product": "zinc"}).root
    assert [got.child(n).text for n in ("here", "villages", "groups", "program", "level", "out", "stores")] == [
        "North",
        "Oakham, Pinewood",
        "Outreach team",
        "Vitamins",
        "40",
        "1",
        "Store A, Store B",
    ]


@pytest.mark.parametrize("key,answers,question", BAD)
def test_a_demo_form_refuses_what_its_design_does_not_allow(key, answers, question):
    with pytest.raises(contract.ContractError) as refused:
        _fill(key, answers)
    assert question in refused.value.errors
