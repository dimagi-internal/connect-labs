"""Search and saved queries only ever ask for the user's own cases, and never pass a cut-off list as whole."""

import pytest

from connect_labs.workspace_core import search as s
from connect_labs.workspace_core.direct import InvalidInput, SourceError

ME, TEAM = "worker-1", "team-1"


class FakeHQ:
    def __init__(self, rows=None, owners=(ME, TEAM)):
        self.rows, self.ids, self.asked = rows or {}, owners, []

    def owners(self):
        return s.Owners(ME, tuple(self.ids))

    def search(self, params):
        self.asked.append(params)
        return f'<results id="case">{self.rows.get(dict(params).get("owner_id"), "")}</results>'.encode()


def case(case_id, owner=ME, status="open", **props):
    fields = "".join(f"<{k}>{v}</{k}>" for k, v in props.items())
    return (
        f'<case case_id="{case_id}" case_type="baby" owner_id="{owner}" status="{status}"><case_name>N</case_name>'
        f'{fields}<index><parent case_type="home" relationship="child">h1</parent></index></case>'
    )


def refused(code, fn, *args):
    with pytest.raises(InvalidInput) as err:
        fn(*args)
    assert err.value.code == code


# -- whose cases -----------------------------------------------------------------------------------

USER = "<Registration xmlns='u'><username>w</username><uuid>worker-1</uuid></Registration>"
GROUPS = "<fixture id='user-groups'><groups><group id='team-1'><name>T</name></group></groups></fixture>"


def restore(*parts):
    return ("<OpenRosaResponse xmlns='r'>" + "".join(parts)).encode()


def test_owners_are_the_user_and_their_groups_and_the_cases_are_not_read():
    def chunks():
        yield restore(USER)
        yield GROUPS.encode()
        raise AssertionError("read past the groups")

    assert s.read_owners(chunks()) == s.Owners(ME, (ME, TEAM))


def test_a_user_with_no_groups():
    other = "<fixture id='item-list:x'><group id='not-one'/></fixture>"
    assert s.read_owners([restore(USER, other, "<case case_id='1'>")]).owner_ids == (ME,)
    assert s.read_owners([restore(USER, "</OpenRosaResponse>")]).owner_ids == (ME,)


@pytest.mark.parametrize(
    "content",
    [restore(USER), restore(GROUPS, "</OpenRosaResponse>"), b"<!DOCTYPE x><x/>", b"not xml", b""],
    ids=["cut short", "no user", "dtd", "not xml", "empty"],
)
def test_owners_are_never_guessed(content):
    with pytest.raises(SourceError):
        s.read_owners([content])


# -- remote search ---------------------------------------------------------------------------------


def test_search_asks_once_for_each_owner_and_joins_the_answers():
    hq = FakeHQ({ME: case("1", village="Abc"), TEAM: case("2", TEAM) + case("3", TEAM, "closed")})
    out = s.search(hq, "baby", {"village": ["Abc", "Def"], "dob": {"from": "2026-01-01", "to": "2026-02-01"}})
    assert [c["case_id"] for c in out["cases"]] == ["1", "2"] and out["more"] is False
    assert out["cases"][0]["properties"] == {"village": "Abc"}
    assert out["cases"][0]["index"] == {"parent": {"case_id": "h1", "case_type": "home"}}
    assert [dict(p)["owner_id"] for p in hq.asked] == [ME, TEAM]
    assert hq.asked[0][2:] == [
        ("village", "Abc"),
        ("village", "Def"),
        ("dob", "__range__2026-01-01__2026-02-01"),
    ]


@pytest.mark.parametrize("count,more", [(499, False), (500, True), (1500, True)])
def test_an_answer_at_hqs_limit_is_not_the_whole_list(count, more):
    hq = FakeHQ({TEAM: "".join(case(str(i), TEAM) for i in range(count))})
    out = s.search(hq, "baby")
    assert (len(out["cases"]), out["more"]) == (count, more)


@pytest.mark.parametrize("row", [case("1", "someone-else"), case("", ME), case("1").replace("baby", "adult")])
def test_a_case_that_was_not_asked_for_is_an_error(row):
    with pytest.raises(SourceError):
        s.search(FakeHQ({ME: row}), "baby")


@pytest.mark.parametrize(
    "filters",
    [
        *({name: "x"} for name in ("owner_id", "case_id", "_xpath_query", "commcare_blacklisted_owner_ids")),
        *({name: "x"} for name in ("x_commcare_endpoint_id", "x_commcare_data_registry", "commcare_project")),
        *({name: "x"} for name in ("case_type", "include_closed", "parent/name", "indices.parent", "")),
        {"dob": "__range__2026-01-01__2026-02-01"},
        {"dob": {"from": "2026-01-01"}},
        {"dob": {"from": "x", "to": "2026-01-01"}},
        {"a": []},
        {"a": 1},
        {"a": ["x"] * (s.MAX_VALUES + 1)},
        {"a": "x" * (s.MAX_VALUE_LENGTH + 1)},
        {f"a{i}": "x" for i in range(s.MAX_FILTERS + 1)},
        [],
    ],
)
def test_the_browser_can_only_filter_on_case_properties(filters):
    hq = FakeHQ()
    refused("", s.search, hq, "baby", filters)
    assert hq.asked == []


@pytest.mark.parametrize("case_type", [None, "", ["baby", "adult"], "a b"])
def test_search_needs_one_case_type(case_type):
    refused("", s.search, FakeHQ(), case_type)


def test_too_many_groups_is_refused_not_cut_short():
    hq = FakeHQ(owners=[str(i) for i in range(s.MAX_OWNERS + 1)])
    refused(s.SEARCH_NOT_AVAILABLE, s.search, hq, "baby")
    assert hq.asked == []


# -- saved queries ---------------------------------------------------------------------------------

VISITS = s.SavedQuery("visits", 7, "baby", user_param="worker", owners_param="owners", params=("village",))


def test_a_saved_query_gets_the_users_ids_from_the_server():
    hq = FakeHQ({None: '<case case_id="1"><case_id>1</case_id><visits>3</visits><last/></case>'})
    out = s.run_query(hq, [VISITS], "visits", {"village": "Abc"})
    assert out == {"rows": [{"case_id": "1", "visits": "3", "last": ""}], "more": False}
    assert hq.asked == [
        [
            ("case_type", "baby"),
            ("x_commcare_endpoint_id", "7"),
            ("worker", ME),
            ("owners", ME),
            ("owners", TEAM),
            ("village", "Abc"),
        ]
    ]


def test_rows_may_repeat_a_case_and_the_limit_still_shows():
    row = '<case case_id="1"><case_id>1</case_id></case>'
    out = s.run_query(FakeHQ({None: row * s.ROW_LIMIT}), [VISITS], "visits")
    assert len(out["rows"]) == s.ROW_LIMIT and out["more"] is True


def test_only_a_listed_query_and_its_listed_parameters():
    hq = FakeHQ()
    refused(s.QUERY_NOT_ALLOWED, s.run_query, hq, [VISITS], "payments")
    refused(s.QUERY_NOT_ALLOWED, s.run_query, hq, [], "visits")
    for name in ("worker", "owners", "owner_id", "other"):
        refused("", s.run_query, hq, [VISITS], "visits", {name: "someone-else"})
    assert hq.asked == []


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"params": ("village",)},
        {"user_param": "worker", "params": ("worker",)},
        {"user_param": "owner_id"},
        {"user_param": "worker", "params": ("x_commcare_data_registry",)},
    ],
)
def test_a_query_that_is_not_limited_to_the_user_cannot_be_listed(fields):
    with pytest.raises(ValueError):
        s.SavedQuery("q", 1, "baby", **fields)


def test_an_answer_that_is_not_results_is_an_error():
    hq = FakeHQ()
    hq.search = lambda params: b"<html/>"
    with pytest.raises(SourceError):
        s.search(hq, "baby")
