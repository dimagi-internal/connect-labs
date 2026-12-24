"""The direct submission path (labs' `direct.py` over `direct.py`, `contract.py`, `form.py` and `xpath.py` in
connect_labs/workspace_core): a form submitted to HQ's receiver without Formplayer.

Three kinds of test:

* **Differential** -- the same answers, through Formplayer (captured live on labs, 2026-12-18,
  ACE Test 4, the Sprouts app's build 12461e2b, `connect_web_form_instance`) and through
  `form.Form`, give the same instance: every element, attribute and value, apart from what
  differs between any two runs (timeStart, instanceID, deviceID, appVersion, a new case's id).
* **The contract refuses** what Formplayer would refuse (required, constraint, choices, a question
  that isn't asked) and what isn't a question at all (a calculated value, a case block).
* **The route** keeps the server's identity: the worker's own opportunity, case, HQ user and token.
"""

import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

from connect_labs.commcare_screens import operations, store
from connect_labs.commcare_screens.client import HQClient
from connect_labs.commcare_screens.errors import HQError
from connect_labs.connect_web import direct, formplayer, service
from connect_labs.utils import encrypted_fields
from connect_labs.workspace_core import caseload, contract
from connect_labs.workspace_core import direct as core
from connect_labs.workspace_core import form, xpath
from connect_labs.workspace_core.casedb import casedb
from connect_labs.workspace_core.files import File
from connect_labs.workspace_core.screen import Screen
from connect_labs.workspace_core.search import SavedQuery

from . import fakes

User = get_user_model()
FIX = Path(__file__).parent / "fixtures" / "direct"
OPP = fakes.OPP_UUID
USER = "8f5c0cfc11474076a0ce2156644bbd83"
BABY = "39070151-5907-43c0-a412-8109a047a6e8"
FOLLOW_UP = "93f2b666-fcd1-484b-843a-2abab257b85c"
LOG_CONTACT = "http://openrosa.org/formdesigner/80A5AFD5-80E2-48A3-B907-F23FA3D0AD1A"
CLOSE = "http://openrosa.org/formdesigner/155A9BDF-98DC-4723-B64A-E406248A0A98"
NOW = datetime(2026, 12, 18, 19, 10, tzinfo=timezone.utc)


def _contract(name: str) -> contract.Contract:
    return contract.compile_xform((FIX / f"{name}.xml").read_bytes())


def _restore() -> core.Restore:
    return core.parse_restore((FIX / "restore.xml").read_bytes())


def _entries() -> dict[str, core.FormEntry]:
    return core.parse_suite((FIX / "suite.xml").read_bytes())


# -- xpath: JavaRosa's semantics ---------------------------------------------------------------


def _ctx(**nodes):
    root = xpath.Node("data")
    for name, (text, dtype) in nodes.items():
        root.add(xpath.Node(name, text=text, dtype=dtype))
    return xpath.Context(main=xpath.document(root), instances={}, now=NOW)


def test_xpath_compares_a_date_node_with_today_as_days():
    ctx = _ctx(d=("2026-12-18", "xsd:date"), e=("2026-12-19", "xsd:date"))
    ctx.node = ctx.main.children[0].children[0]
    assert xpath.evaluate(". <= today()", ctx) is True
    ctx.node = ctx.main.children[0].children[1]
    assert xpath.evaluate(". <= today()", ctx) is False


def test_xpath_strings_numbers_and_functions():
    ctx = _ctx(a=("yes", ""), n=("3", "xsd:int"), empty=("", ""))
    assert xpath.evaluate("/data/a = 'yes' and /data/n > 2", ctx) is True
    assert xpath.evaluate("concat('Contact ', /data/n)", ctx) == "Contact 3"
    assert xpath.evaluate("/data/n + 1", ctx) == 4.0
    assert xpath.to_string(xpath.evaluate("/data/n * 2", ctx)) == "6"
    assert xpath.evaluate("count(/data/empty) > 0", ctx) is True
    assert xpath.evaluate("if(string-length(/data/empty) > 0, 'x', 'none')", ctx) == "none"
    assert xpath.evaluate("selected('a b c', 'b')", ctx) is True
    assert xpath.evaluate("replace('  pad  ', '^[\\x00-\\x20]+|[\\x00-\\x20]+$', '')", ctx) == "pad"


def test_xpath_skips_a_non_relevant_node_in_the_main_instance():
    ctx = _ctx(q=("v", ""))
    ctx.main.children[0].children[0].relevant = False
    assert xpath.evaluate("count(/data/q)", ctx) == 0.0


@pytest.mark.parametrize(
    "expr",
    [
        "normalize-space(/data/a)",  # XPath's, but not a function CommCare has
        "/data//q",  # descendant axis
        "/data/a | /data/b",  # union
        "ancestor::data",  # axes
    ],
)
def test_xpath_refuses_what_it_does_not_implement_exactly(expr):
    with pytest.raises(xpath.Unsupported):
        xpath.parse(expr)


# -- compiling the app's forms -----------------------------------------------------------------


def test_every_sprouts_form_compiles_to_a_contract():
    for f in sorted(FIX.glob("modules-*.xml")):
        c = contract.compile_xform(f.read_bytes())
        assert c.eligible, (f.name, c.unsupported)


def test_the_log_contact_contract_describes_questions_cases_and_the_deliver_unit():
    d = _contract("modules-2-forms-0").describe()
    by_id = {q["id"]: q for q in d["questions"]}
    assert by_id["contacted"]["options"] == [{"value": "yes", "label": "Yes"}, {"value": "no", "label": "No"}]
    assert by_id["direction"]["relevant"] == {"question": "contacted", "equals": "yes"}
    assert by_id["contact_date"]["type"] == "date"
    assert by_id["contact_date"]["constraint_message"] == "The contact date can't be in the future."
    assert "last_contact_date" not in by_id  # computed: not a question
    ops = {o["path"]: o for o in d["case_operations"]}
    assert ops["/data/nova_operations/contact_log/case"]["operations"] == ["create", "update", "index"]
    assert ops["/data/nova_operations/contact_log/case"]["conditional"] is True
    assert d["deliver_units"] == [{"id": "followup_contact", "name": "Follow-up contact"}]


def test_a_form_using_anything_unsupported_is_not_eligible():
    xml = (FIX / "modules-2-forms-1.xml").read_text()
    xml = xml.replace("calculate=\"'closed'\"", "calculate=\"normalize-space('closed')\"")
    xml = xml.replace(
        '<instance src="jr://instance/casedb" id="casedb"/>',
        '<instance src="jr://instance/casedb" id="casedb"/><instance src="jr://instance/unknown" id="x"/>',
    )
    c = contract.compile_xform(xml)
    assert not c.eligible
    assert any("normalize-space" in u for u in c.unsupported)
    assert any("secondary instance 'x'" in u for u in c.unsupported)
    with pytest.raises(contract.ContractError):
        form.Form(c, _session({"case_id": FOLLOW_UP}))


def test_the_suite_says_which_case_each_form_needs_and_which_ids_are_new():
    entries = _entries()
    assert entries[LOG_CONTACT].case_type == "hearing_followup"
    assert entries[LOG_CONTACT].location == "./modules-2/forms-0.xml"
    assert entries[LOG_CONTACT].unsupported == ()
    open_fu = entries["http://openrosa.org/formdesigner/E71971C5-0AC5-4E75-8B06-FC83C5C90868"]
    assert (open_fu.case_type, open_fu.new_ids) == ("baby", ("case_id_new_hearing_followup_0",))
    register = entries["http://openrosa.org/formdesigner/7547D3F7-4657-475F-BE5B-56F05877064E"]
    assert (register.case_type, register.new_ids) == (None, ("case_id_new_baby_0",))


# -- differential: Formplayer and the direct path give the same submission ---------------------


def _session(data: dict) -> form.Session:
    r = _restore()
    return form.Session(
        user_id=r.user_id,
        username=r.username,
        device_id="test",
        app_version="test",
        data=data,
        casedb=casedb(r),
        now=NOW,
    )


DIFFERENTIAL = [
    (
        "open_hearing_followup",
        "modules-0-forms-2",
        {"case_id_new_hearing_followup_0": "11111111-1111-4111-8111-111111111111"},
    ),
    ("log_contact_yes", "modules-2-forms-0", {}),
    ("log_contact_no", "modules-2-forms-0", {}),
    ("close_followup", "modules-2-forms-1", {}),
]


@pytest.mark.parametrize("name,source,extra", DIFFERENTIAL)
def test_the_direct_instance_equals_formplayers(name, source, extra):
    fixture = json.loads((FIX / f"{name}.answers.json").read_text())
    f = form.Form(_contract(source), _session({"case_id": fixture["case_id"], **extra}))
    f.answer(fixture["answers"])
    f.validate()
    known = {USER, BABY} | ({FOLLOW_UP} if name != "open_hearing_followup" else set())
    ours = contract.canonical(f.xml(), known_ids=known)
    theirs = contract.canonical((FIX / f"{name}.formplayer.xml").read_bytes(), known_ids=known)
    assert ours == theirs


def test_finalize_fills_time_end_and_date_modified_as_a_submit_does():
    f = form.Form(_contract("modules-2-forms-1"), _session({"case_id": FOLLOW_UP}))
    f.answer({"close_reason": "moved", "close_date": "2026-12-17"})
    f.validate()
    f.finalize("39.7 -86.1 220 10")
    xml = f.xml().decode()
    assert "2026-12-18T19:10:00.000Z</ns" in xml or ">2026-12-18T19:10:00.000Z<" in xml
    assert 'date_modified="2026-12-18T19:10:00.000Z"' in xml
    assert ">39.7 -86.1 220 10<" in xml
    (tx,) = f.case_transactions()
    assert tx == {
        "case_id": FOLLOW_UP,
        "update": {"close_date": "2026-12-17", "close_note": "", "close_reason": "moved", "file_status": "closed"},
        "close": True,
        "index": {},
    }


# -- the contract refuses bad payloads ---------------------------------------------------------

GOOD = {
    "contacted": "yes",
    "direction": "we_contacted",
    "contact_with": "parent",
    "contact_method": "phone",
    "contact_date": "2026-12-18",
    "reached": "yes",
}


def _check(answers):
    f = form.Form(_contract("modules-2-forms-0"), _session({"case_id": FOLLOW_UP}))
    f.answer(answers)
    f.validate()
    return f


@pytest.mark.parametrize(
    "answers,question,why",
    [
        ({**GOOD, "contact_date": "2026-12-25"}, "contact_date", "can't be in the future"),
        ({k: v for k, v in GOOD.items() if k != "reached"}, "reached", "required"),
        ({**GOOD, "direction": "telepathy"}, "direction", "isn't one of this question's choices"),
        ({"contacted": "no", "direction": "we_contacted"}, "direction", "isn't asked"),
        ({**GOOD, "last_contact_date": "2020-01-01"}, "last_contact_date", "no such question"),
        ({**GOOD, "case_type": "baby"}, "case_type", "no such question"),
        ({**GOOD, "contact_date": "18/12/2026"}, "contact_date", "YYYY-MM-DD"),
        ({**GOOD, "file_status": ""}, "file_status", "required"),
        ({**GOOD, "note": ["a", "list"]}, "note", "right kind of value"),
    ],
)
def test_the_contract_rejects_a_bad_payload(answers, question, why):
    with pytest.raises(contract.ContractError) as err:
        _check(answers)
    assert why in err.value.errors[question]


def test_the_contract_accepts_a_good_payload_and_makes_the_contact_log():
    f = _check(GOOD)
    txs = f.case_transactions()
    created = [t for t in txs if "create" in t]
    assert len(created) == 1 and created[0]["create"]["case_type"] == "contact_log"
    assert created[0]["index"]["parent"]["case_id"] == FOLLOW_UP
    assert created[0]["create"]["owner_id"] == USER


# -- the route ---------------------------------------------------------------------------------


@pytest.fixture
def acting(client, staff, pool_worker, servers):
    client.force_login(staff)
    service.check_out(staff, pool_worker)
    servers.opportunities = [fakes.opportunity(claim={"max_payments": 20, "date_claimed": "2026-11-05"})]
    servers.restore_xml = (FIX / "restore.xml").read_text()
    return client


def _post(client, route, kind="deliver", **body):
    return client.post(
        reverse(f"connect_web:api_direct_{route}", args=[OPP, kind]), body, content_type="application/json"
    )


@pytest.mark.django_db
def test_submit_posts_the_checked_form_to_hqs_secure_receiver_as_the_worker(acting, servers):
    response = _post(acting, "submit", form=LOG_CONTACT, case_id=FOLLOW_UP, answers=GOOD)
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["submitted"] is True and body["form_id"]
    (call,) = (r for r in servers.requests if "/receiver/" in r.url.path)
    assert call.url.path == f"/a/nets-deliver/receiver/secure/{fakes.BUILD_IDS['deliverapp456']}/"
    assert call.headers["Authorization"].startswith("Bearer hq-")
    (xml,) = servers.submissions
    assert f"<n0:userID>{USER}</n0:userID>".encode() in xml or USER.encode() in xml
    assert b"followup_contact" in xml and FOLLOW_UP.encode() in xml
    assert "hq-" not in response.content.decode()  # the token never reaches the browser
    assert not [r for r in servers.requests if r.url.host == fakes.fake_formplayer.FORMPLAYER.split("//")[1]]


@pytest.mark.django_db
def test_a_bad_payload_is_refused_and_nothing_reaches_hq(acting, servers):
    response = _post(
        acting, "submit", form=LOG_CONTACT, case_id=FOLLOW_UP, answers={**GOOD, "contact_date": "2099-01-01"}
    )
    assert response.status_code == 200
    assert response.json()["submitted"] is False
    assert "future" in response.json()["errors"]["contact_date"]
    assert servers.submissions == []


@pytest.mark.django_db
def test_the_case_must_be_the_workers_open_case_of_the_forms_type(acting, servers):
    for case_id in ("not-in-my-restore", BABY, "c0ffee00-0000-4000-8000-00000000c105"):
        response = _post(acting, "submit", form=LOG_CONTACT, case_id=case_id, answers=GOOD)
        assert response.status_code == 400, case_id
        assert response.json()["error"]["code"] == "CASE_NOT_YOURS"
    assert servers.submissions == []


@pytest.mark.django_db
def test_a_stale_contract_and_an_unknown_form_are_refused(acting, servers):
    r = _post(acting, "submit", form=LOG_CONTACT, case_id=FOLLOW_UP, answers=GOOD, contract="0" * 16)
    assert r.json()["error"]["code"] == "CONTRACT_CHANGED"
    r = _post(acting, "submit", form="http://openrosa.org/formdesigner/NOPE", case_id=FOLLOW_UP, answers=GOOD)
    assert r.json()["error"]["code"] == "FORM_UNKNOWN"
    assert _post(acting, "submit", kind="learn", form=LOG_CONTACT, answers=GOOD).status_code == 404
    assert servers.submissions == []


@pytest.mark.django_db
def test_hq_refusing_the_form_is_reported_not_hidden(acting, servers):
    servers.receiver_status = 422
    body = _post(
        acting, "submit", form=CLOSE, case_id=FOLLOW_UP, answers={"close_reason": "moved", "close_date": "2026-12-17"}
    ).json()
    assert body["submitted"] is False and "InvalidCaseIndex" in body["message"]


@pytest.mark.django_db
def test_a_form_hq_did_not_confirm_is_not_called_unsaved(acting, servers):
    servers.receiver_status = 504
    answers = {"close_reason": "moved", "close_date": "2026-12-17"}
    error = _post(acting, "submit", form=CLOSE, case_id=FOLLOW_UP, answers=answers).json()["error"]
    assert error["code"] == "SAVE_NOT_CONFIRMED" and "may already be saved" in error["message"]


@pytest.mark.django_db
def test_contract_forms_and_cases_routes(acting, servers):
    d = _post(acting, "contract", form=LOG_CONTACT).json()
    assert d["eligible"] and d["case_type"] == "hearing_followup"
    forms = _post(acting, "forms").json()["forms"]
    assert len(forms) == 7 and all(f["direct"] for f in forms)
    family = _post(acting, "case", case_id=FOLLOW_UP).json()
    assert family["parents"][0]["case_id"] == BABY
    assert [c["case_type"] for c in family["children"]] == ["contact_log"]
    cases = _post(acting, "cases", case_types=["hearing_followup"]).json()["cases"]
    assert [c["case_id"] for c in cases] == [FOLLOW_UP]  # the closed one is left out
    assert _post(acting, "case", case_id="someone-elses").json()["error"]["code"] == "CASE_NOT_YOURS"


# -- a large caseload is kept and synced ----------------------------------------------------------


@pytest.fixture
def large(monkeypatch):
    monkeypatch.setattr(caseload, "SYNC_ABOVE", 1)


def _restores(servers):
    return [dict(r.url.params) for r in servers.requests if r.url.path.endswith("/phone/restore/")]


def _case_ids(client):
    return {c["case_id"] for c in _post(client, "cases").json()["cases"]}


@pytest.mark.django_db
def test_a_large_caseload_is_synced_on_the_next_request(acting, servers, large):
    everything = _case_ids(acting)
    head, _, rest = servers.restore_xml.partition("<case ")
    servers.restore_xml = head + "</OpenRosaResponse>"  # nothing changed since
    assert _case_ids(acting) == everything
    first, changes, check = _restores(servers)
    assert "since" not in first
    assert changes["since"] == "0a1b2c3d4e5f" and changes["state"].startswith("ccsh:")
    assert check["state"] == changes["state"]


@pytest.mark.django_db
def test_when_hq_disagrees_everything_is_read_again(acting, servers, large, monkeypatch):
    _case_ids(acting)
    asked = []

    def fetch(self, since="", state=""):
        asked.append(since)
        if since:
            raise HQError(status=412)
        return servers.restore_xml.encode()

    monkeypatch.setattr(HQClient, "restore", fetch)
    assert FOLLOW_UP in _case_ids(acting)
    assert asked == ["0a1b2c3d4e5f", ""]


@pytest.mark.django_db
def test_the_kept_caseload_is_ciphertext_and_needs_a_key(acting, servers, large, monkeypatch, settings):
    stored = {}
    real = store.put
    monkeypatch.setattr(
        store,
        "put",
        lambda k, v, ttl: (stored.update({k: v}) if k.endswith(":caseload") else None, real(k, v, ttl)),
    )
    _case_ids(acting)
    (value,) = stored.values()
    assert value.startswith(encrypted_fields.PREFIX) and "Mateo" not in value

    stored.clear()
    monkeypatch.setattr(encrypted_fields, "can_encrypt", lambda: False)
    _case_ids(acting)
    assert stored == {}


@pytest.mark.django_db
def test_a_small_caseload_is_neither_kept_nor_synced(acting, servers):
    _case_ids(acting)
    _case_ids(acting)
    assert [("since" in q) for q in _restores(servers)] == [False, False]


# -- searching on HQ, for a caseload too large to download -----------------------------------------


def _searches(servers):
    return [r for r in servers.requests if r.url.path.endswith("/phone/search/")]


@pytest.mark.django_db
def test_search_asks_hq_as_the_worker_for_the_workers_cases(acting, servers):
    servers.search_answer = (
        200,
        f'<results id="case"><case case_id="c1" case_type="baby" owner_id="{USER}" status="open">'
        "<case_name>Mateo</case_name><village>Abc</village></case></results>",
    )
    body = _post(acting, "search", case_type="baby", filters={"village": "Abc"}).json()
    assert [c["case_name"] for c in body["cases"]] == ["Mateo"] and body["more"] is False
    (call,) = _searches(servers)
    assert call.url.path == "/a/nets-deliver/phone/search/" and call.method == "POST"
    assert not call.url.query  # what was searched for stays out of HQ's access log
    assert call.headers["Authorization"].startswith("Bearer hq-")
    assert parse_qs(call.content.decode()) == {"case_type": ["baby"], "owner_id": [USER], "village": ["Abc"]}

    _post(acting, "search", case_type="baby")
    assert len(_restores(servers)) == 1  # who the worker is, is kept


@pytest.mark.django_db
@pytest.mark.parametrize(
    "answer,code",
    [((404, "Not found"), "SEARCH_NOT_AVAILABLE"), ((400, "No such name: Mateo"), "SEARCH_REFUSED")],
)
def test_hq_refusing_a_search_is_said_plainly_and_nothing_else_is_tried(acting, servers, caplog, answer, code):
    servers.search_answer = answer
    caplog.set_level("INFO")
    response = _post(acting, "search", case_type="baby", filters={"name": "Mateo"})
    assert (response.status_code, response.json()["error"]["code"]) == (400, code)
    assert "Mateo" not in caplog.text
    assert len(_searches(servers)) == 1


@pytest.mark.django_db
def test_a_workers_group_cases_are_searched_too(acting, servers):
    groups = '<fixture id="user-groups" user_id="u"><groups><group id="team-1"/></groups></fixture>'
    head, tag, rest = servers.restore_xml.partition("</Registration>")
    assert tag
    servers.restore_xml = head + tag + groups + rest
    _post(acting, "search", case_type="baby")
    assert [parse_qs(r.content.decode())["owner_id"] for r in _searches(servers)] == [[USER], ["team-1"]]


@pytest.mark.django_db
def test_the_browser_cannot_name_an_owner_or_a_saved_query(acting, servers):
    for name in ("owner_id", "x_commcare_endpoint_id"):
        assert _post(acting, "search", case_type="baby", filters={name: "1"}).status_code == 400
    assert _searches(servers) == []


@pytest.mark.django_db
def test_a_saved_query_runs_as_the_worker(acting, servers):
    servers.search_answer = (
        200,
        '<results id="case"><case case_id="v1"><case_id>v1</case_id><n>3</n></case></results>',
    )
    screen = Screen({}, (), (), (SavedQuery("visits", 7, "baby", user_param="worker"),))
    session = service.current_session(User.objects.get(pk=acting.session["_auth_user_id"]))
    caller = direct.caller(session, formplayer.target_for(session, OPP, "deliver"), screen)
    assert operations.query(caller, {"query": "visits"}) == {"rows": [{"case_id": "v1", "n": "3"}], "more": False}
    (call,) = _searches(servers)
    assert parse_qs(call.content.decode())["worker"] == [USER]


# -- what else a form reads or needs from HQ -------------------------------------------------------

LOOKUPS = (
    '<fixture id="user-groups" user_id="u"><groups><group id="team-1"/></groups></fixture>'
    '<fixture id="item-list:town" user_id="u"><town_list><town><name>Abc</name></town></town_list></fixture>'
)


@pytest.fixture
def source(acting, servers):
    head, tag, rest = servers.restore_xml.partition("</Registration>")
    servers.restore_xml = head + tag + LOOKUPS + rest
    session = service.current_session(User.objects.get(pk=acting.session["_auth_user_id"]))
    return lambda: direct.hq_client(session, formplayer.target_for(session, OPP, "deliver"))


@pytest.mark.django_db
def test_a_lookup_table_comes_from_the_workers_restore_and_is_kept_encrypted(source, servers, monkeypatch):
    stored = {}
    real = store.put
    monkeypatch.setattr(store, "put", lambda k, v, ttl: (stored.update({k: v}), real(k, v, ttl)))
    assert source().outside("jr://fixture/item-list:town").findtext("{*}town/{*}name") == "Abc"
    assert source().outside("jr://fixture/item-list:elsewhere") is None
    (asked,) = _restores(servers)  # once, for both
    assert "skip_fixtures" not in asked
    (value,) = (v for k, v in stored.items() if k.endswith(":lookups"))
    assert value.startswith(encrypted_fields.PREFIX) and "Abc" not in value


@pytest.mark.django_db
def test_what_labs_does_not_read_for_a_form_is_refused(source):
    for ask in (lambda s: s.outside("jr://instance/ledgerdb"), lambda s: s.fetch("https://example.org/", [])):
        with pytest.raises(core.InvalidInput) as refused:
            ask(source())
        assert refused.value.code == core.FORM_NOT_DIRECT


@pytest.mark.django_db
def test_a_forms_own_search_and_claim_go_to_hq_as_the_worker(source, servers):
    servers.search_answer = (200, '<results id="case"><case case_id="far" case_type="baby"/></results>')
    app = source().app_id
    found = source().form_search("nets-deliver", "search", app, {"case_type": ["baby"], "name": ["Mateo", "Ana"]})
    assert [c.get("case_id") for c in found] == ["far"]
    source().claim(["far", "far"])
    search, claim = (r for r in servers.requests if "/phone/" in r.url.path and "restore" not in r.url.path)
    assert search.url.path == f"/a/nets-deliver/phone/search/{app}/" and not search.url.query
    assert parse_qs(search.content.decode()) == {"case_type": ["baby"], "name": ["Mateo", "Ana"]}
    assert claim.url.path == "/a/nets-deliver/phone/claim-case/"
    assert parse_qs(claim.content.decode()) == {"case_id": ["far"]}
    for project, other in (("someone-elses", app), ("nets-deliver", "another-app")):
        with pytest.raises(core.InvalidInput):
            source().form_search(project, "search", other, {})


@pytest.mark.django_db
def test_a_claim_hq_has_no_such_case_for_is_refused(source, servers):
    servers.claim_status = 410
    with pytest.raises(core.InvalidInput) as refused:
        source().claim(["gone"])
    assert refused.value.code == core.CASE_NOT_YOURS


@pytest.mark.django_db
def test_a_file_goes_with_the_form_under_the_type_labs_gives_it(source, servers):
    page = File("notes.html", 5, b"<p>hi", b"<p>hi")
    assert source().submit(b"<?xml version='1.0'?><data></data>", {"a1.html": page}).accepted
    (call,) = (r for r in servers.requests if "/receiver/" in r.url.path)
    body = call.read()
    assert b'name="a1.html"; filename="a1.html"' in body and b"<p>hi" in body
    assert b"Content-Type: text/plain" in body and b"text/html" not in body  # HQ would run it as a page
