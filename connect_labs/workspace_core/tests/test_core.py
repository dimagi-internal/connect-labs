"""The shared workspace core on its own: no Django, no database, no labs imports.

A fake `direct.Source` over labs' captured Sprouts fixtures (the same build the differential
tests use), so these tests describe the core every consumer vendors, not labs' plumbing.
"""

import ast
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from connect_labs.workspace_core import bindings, contract, direct

CORE = Path(__file__).resolve().parents[1]
FIX = CORE.parent / "connect_web" / "tests" / "fixtures" / "direct"
LOG_CONTACT = "http://openrosa.org/formdesigner/80A5AFD5-80E2-48A3-B907-F23FA3D0AD1A"
FOLLOW_UP = "93f2b666-fcd1-484b-843a-2abab257b85c"
BABY = "39070151-5907-43c0-a412-8109a047a6e8"
GOOD = {
    "contacted": "yes",
    "direction": "we_contacted",
    "contact_with": "parent",
    "contact_method": "phone",
    "contact_date": "2026-12-18",
    "reached": "yes",
}


class FakeSource:
    build_key = "test:sprouts:fixture"

    def __init__(self, accept=True):
        self.accept = accept
        self.submitted: list[bytes] = []

    def suite_xml(self):
        return (FIX / "suite.xml").read_bytes()

    def xform(self, location):
        return (FIX / (location.lstrip("./").replace("/", "-"))).read_bytes()

    def restore(self):
        return direct.parse_restore((FIX / "restore.xml").read_bytes())

    def submit(self, xml):
        self.submitted.append(xml)
        return direct.Submitted(accepted=self.accept, message="" if self.accept else "refused by receiver")

    def form_names(self):
        return {("Follow-Up", "Log Contact"): LOG_CONTACT}


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch):
    monkeypatch.setattr(direct, "now", lambda: datetime(2026, 12, 18, 19, 10, tzinfo=UTC))


def test_the_core_imports_nothing_but_the_standard_library_and_itself():
    for path in CORE.glob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 0:
                names = [node.module or ""]
            elif isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            else:
                continue
            for name in names:
                top = name.split(".")[0]
                assert top in _STDLIB, f"{path.name} imports {name}: the core is stdlib-only"


_STDLIB = {
    "__future__",
    "collections",
    "dataclasses",
    "datetime",
    "hashlib",
    "json",
    "math",
    "pathlib",
    "re",
    "typing",
    "uuid",
    "xml",
}


def test_submit_checks_the_contract_and_hands_the_form_to_the_source():
    src = FakeSource()
    out = direct.submit(src, LOG_CONTACT, GOOD, case_id=FOLLOW_UP)
    assert out["submitted"] is True and out["form_id"]
    (xml,) = src.submitted
    assert b"followup_contact" in xml and FOLLOW_UP.encode() in xml


def test_a_bad_payload_never_reaches_the_source():
    src = FakeSource()
    out = direct.submit(src, LOG_CONTACT, {**GOOD, "contact_date": "2099-01-01"}, case_id=FOLLOW_UP)
    assert out["submitted"] is False and "contact_date" in out["errors"]
    assert src.submitted == []


@pytest.mark.parametrize("case_id", ["not-in-my-restore", BABY])
def test_the_case_must_be_the_users_open_case_of_the_forms_type(case_id):
    with pytest.raises(direct.InvalidInput) as exc:
        direct.submit(FakeSource(), LOG_CONTACT, GOOD, case_id=case_id)
    assert exc.value.code == direct.CASE_NOT_YOURS


def test_a_stale_contract_and_an_unknown_form_are_refused():
    with pytest.raises(direct.InvalidInput) as exc:
        direct.submit(FakeSource(), LOG_CONTACT, GOOD, case_id=FOLLOW_UP, contract_id="0" * 16)
    assert exc.value.code == direct.CONTRACT_CHANGED
    with pytest.raises(direct.InvalidInput) as exc:
        direct.submit(FakeSource(), "http://openrosa.org/formdesigner/NOPE", GOOD, case_id=FOLLOW_UP)
    assert exc.value.code == direct.FORM_UNKNOWN


def test_the_receiver_refusing_is_reported():
    out = direct.submit(FakeSource(accept=False), LOG_CONTACT, GOOD, case_id=FOLLOW_UP)
    assert out == {"submitted": False, "errors": {}, "message": "refused by receiver"}


def test_max_answers_is_the_hosts_to_set():
    many = {f"q{i}": "x" for i in range(600)}
    with pytest.raises(direct.InvalidInput):
        direct.submit(FakeSource(), LOG_CONTACT, many, case_id=FOLLOW_UP)
    # A host that allows more gets past the size check to the contract, which refuses the questions.
    out = direct.submit(FakeSource(), LOG_CONTACT, many, case_id=FOLLOW_UP, max_answers=5000)
    assert out["submitted"] is False


@pytest.mark.parametrize("value", ["91 0", "0 181", "-90.5 10", "abc"])
def test_a_meta_location_out_of_range_is_refused(value):
    with pytest.raises(direct.InvalidInput):
        direct.clean_meta_location(value)
    assert direct.clean_meta_location("12.5 -3.25 100 5") == "12.5 -3.25 100 5"


def test_forms_cases_and_family():
    src = FakeSource()
    forms = direct.forms(src)
    assert len(forms) == 7 and all(f["direct"] for f in forms)
    assert [c["case_id"] for c in direct.cases(src, ["hearing_followup"])["cases"]] == [FOLLOW_UP]
    family = direct.case_with_family(src, FOLLOW_UP)
    assert family["parents"][0]["case_id"] == BABY


def test_bindings_check_a_screen_against_the_forms_contracts(tmp_path):
    src = FakeSource()
    entry = direct.suite(src)[LOG_CONTACT]
    desc = direct.form_contract(src, entry).describe()
    forms = {LOG_CONTACT: (desc, entry.case_type)}
    required = [q["id"] for q in desc["questions"] if q.get("required") not in (False, None)]
    binding = {
        "case_type": "hearing_followup",
        "forms": {"log": LOG_CONTACT},
        "sections": [{"id": "contact", "form": "log", "fields": required}],
        "actions": [],
    }
    definition = tmp_path / "definition.json"
    definition.write_text(json.dumps({"bindings": {"followup": binding}}))
    assert bindings.check(bindings.load(definition, "followup"), forms) == []
    broken = {**binding, "sections": [{"id": "contact", "form": "log", "fields": ["no_such_question"]}]}
    problems = bindings.check(broken, forms)
    assert any("no_such_question" in p for p in problems)
    assert any("can be required but isn't on the screen" in p for p in problems)
    assert isinstance(contract.Contract, type)
