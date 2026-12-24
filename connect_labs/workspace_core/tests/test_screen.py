"""What a screen's own code says it uses, and holding it to that."""

import json

import pytest

from connect_labs.workspace_core import screen, search
from connect_labs.workspace_core.errors import InvalidInput

from .test_core import FOLLOW_UP, LOG_CONTACT, FakeSource, fixed_clock  # noqa: F401

QUERY = {"name": "due", "endpoint_id": 12, "case_type": "baby", "owners_param": "owners", "params": ["village"]}
USES = {
    "forms": {"log": LOG_CONTACT},
    "case_types": ["hearing_followup", "contact_log"],
    "reads": ["restore", "search"],
    "queries": [QUERY],
}


def code(uses) -> str:
    text = uses if isinstance(uses, str) else json.dumps(uses, indent=2)
    return f"/* labs-screen\n{text}\n*/\nfunction WorkflowUI() {{ return null; }}\n"


class Source(FakeSource):
    """The worker's project, with a search that gives `answer` (or raises it)."""

    def __init__(self, answer=b"<results/>"):
        super().__init__()
        self.answer, self.asked = answer, []

    def owners(self):
        return search.Owners("me", ("me", "team"))

    def search(self, params):
        self.asked.append(params)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def test_the_block_says_what_the_screen_uses():
    s = screen.parse("\n" + code(USES))
    assert (s.forms, s.case_types, s.reads) == (
        {"log": LOG_CONTACT},
        ("hearing_followup", "contact_log"),
        ("restore", "search"),
    )
    assert s.queries == (search.SavedQuery("due", 12, "baby", owners_param="owners", params=("village",)),)
    assert screen.parse(code({})).reads == ("restore",)


def test_code_with_no_block_at_its_top_names_nothing():
    assert screen.parse("function WorkflowUI() { return null; }") is None
    assert screen.parse("const x = 1;\n" + code(USES)) is None
    assert screen.parse(None) is None
    assert screen.parse("/* labs-screens {} */") is None
    assert screen.parse("/* labs-screen {}") is None


def test_the_block_can_be_on_one_line():
    assert screen.parse('/* labs-screen {"case_types": ["baby"]} */ x').case_types == ("baby",)


@pytest.mark.parametrize(
    "uses,why",
    [
        ("{nope", "JSON"),
        ([], "JSON object"),
        ({"user": "someone"}, "can't say user"),
        ({"forms": {"log": "not a form"}}, "forms"),
        ({"forms": [LOG_CONTACT]}, "forms"),
        ({"case_types": ["a b"]}, "case_types"),
        ({"case_types": ["baby", "baby"]}, "case_types"),
        ({"reads": ["restore", "sql"]}, "reads"),
        ({"reads": ["restoreX"]}, "reads"),
        ({"queries": [{**QUERY, "sql": "select 1"}]}, "takes only"),
        ({"queries": [{**QUERY, "endpoint_id": "12"}]}, "endpoint_id"),
        ({"queries": [{**QUERY, "owners_param": ""}]}, "limited to the user's cases"),
        ({"queries": [{**QUERY, "params": ["owner_id"]}]}, "parameter name"),
        ({"queries": [QUERY, QUERY]}, "same name"),
    ],
)
def test_a_block_that_is_not_right_is_an_error(uses, why):
    with pytest.raises(screen.BlockError, match=why):
        screen.parse(code(uses))


def refused(call, *args, **kwargs) -> str:
    with pytest.raises(InvalidInput) as exc:
        call(*args, **kwargs)
    return exc.value.code


def test_only_the_cases_it_names():
    s, src = screen.parse(code(USES)), Source()
    assert {c["case_type"] for c in screen.cases(src, s)["cases"]} <= {"hearing_followup", "contact_log"}
    assert refused(screen.cases, src, s, ["baby"]) == "NOT_DECLARED"
    assert refused(screen.cases, src, s, [["baby"]]) == "NOT_DECLARED"
    assert refused(screen.find, src, s, "baby") == "NOT_DECLARED"
    assert src.asked == []

    family = screen.case_with_family(src, s, FOLLOW_UP)
    assert family["case"]["case_type"] == "hearing_followup"
    assert {c["case_type"] for c in family["parents"] + family["children"]} <= {"hearing_followup", "contact_log"}
    assert refused(screen.case_with_family, src, s, family["case"]["index"]["parent"]["case_id"]) == "NOT_DECLARED"


def test_only_the_ways_of_reading_and_the_forms_and_queries_it_names():
    s, src = screen.parse(code({"case_types": ["baby"], "reads": ["search"]})), Source()
    assert screen.find(src, s, "baby") == {"cases": [], "more": False}
    assert refused(screen.cases, src, s) == "NOT_DECLARED"
    assert refused(s.form, LOG_CONTACT) == "NOT_DECLARED"
    assert refused(screen.run_query, src, s, "due") == "QUERY_NOT_ALLOWED"
    assert refused(screen.find, src, screen.parse(code({"case_types": ["baby"]})), "baby") == "NOT_DECLARED"


def test_a_project_that_has_everything_is_ready():
    got = screen.project(src := Source(), screen.parse(code(USES)))
    fine = {"ok": True, "problem": ""}
    assert got == {
        "ready": True,
        "forms": {"log": fine},
        "reads": {"restore": fine, "search": fine},
        "queries": {"due": fine},
    }
    assert ("case_name", screen.NOBODY) in src.asked[0]  # nobody's name is searched for


def test_what_a_project_lacks_is_said_for_each_thing():
    off = InvalidInput("This project doesn't have case search turned on.", error_code="SEARCH_NOT_AVAILABLE")
    uses = {**USES, "forms": {"log": LOG_CONTACT, "gone": "http://openrosa.org/formdesigner/gone"}}
    got = screen.project(Source(off), screen.parse(code(uses)))
    assert got["ready"] is False
    assert got["forms"] == {
        "log": {"ok": True, "problem": ""},
        "gone": {"ok": False, "problem": "The app has no such form."},
    }
    assert got["reads"]["restore"]["ok"] and got["reads"]["search"] == {"ok": False, "problem": off.message}
    assert got["queries"]["due"] == {"ok": False, "problem": off.message}
