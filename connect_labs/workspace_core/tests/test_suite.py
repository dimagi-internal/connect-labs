"""The steps before a form opens (`suite`): choosing one case or several, computed values, case search and
claim, and assertions, in the shapes HQ's app builder writes."""

import xml.etree.ElementTree as ET

import pytest

from .. import direct, suite
from .oracle.forms import ask, form

URL = "https://hq.example/a/demo/phone"
OPEN = "instance('casedb')/casedb/case[@case_type='{}'][@status='open']"
INSTANCES = {
    "casedb": "jr://instance/casedb", "commcaresession": "jr://instance/session",
    "results": "jr://instance/remote/results", "results:inline": "jr://instance/remote/results:inline",
    "search-input:results": "jr://instance/search-input/results", "selected_cases": "jr://instance/selected-entities/selected_cases",
    "item-list:town": "jr://fixture/item-list:town",
}  # fmt: skip
CASEDB = "instance('casedb')/casedb/case"
DATA = "instance('commcaresession')/session/data"
CLAIM = f"""<post url="{URL}/claim-case/" relevant="count({CASEDB}[@case_id={DATA}/{{0}}]) = 0">
    <data key="case_id" ref="{DATA}/{{0}}"/></post>"""
SEARCH = f"""<query url="{URL}/search/app1/" storage-instance="{{}}" template="case" default_search="false">
    <data key="case_type" ref="'patient'"/><data key="project" ref="{DATA.replace('/data', '/user/data')}/commcare_project"/>
    <prompt key="name"><display><text><locale id="p"/></text></display>
      <required test="true()"><text><locale id="need.name"/></text></required>
      <validation test="string-length(.) &gt; 1"><text><locale id="short.name"/></text></validation></prompt>
    <prompt key="town" default="'t1'"><itemset nodeset="instance('item-list:town')/town_list/town"><label ref="name"/>
      <value ref="id"/></itemset></prompt>
    <prompt key="seen" input="daterange"/><prompt key="secret" default="'s'" hidden="true" exclude="true()"/></query>"""


def entry(session, more="", request=""):
    instances = "".join(f'<instance id="{k}" src="{v}"/>' for k, v in INSTANCES.items())
    return f"""<suite><xform><resource id="f"><location authority="remote">./modules-0/forms-0.xml</location></resource></xform>
        {request and f'<remote-request>{request}{instances}</remote-request>'}
        <entry><form>http://t/f</form>{more}<command id="m0-f0"><text/></command>{instances}<session>{session}</session></entry></suite>"""


def case(case_id, case_type="patient", closed=False, parent=None, **props):
    return {"case_id": case_id, "case_type": case_type, "case_name": f"Name {case_id}", "owner_id": "me", "closed": closed,
            "properties": props, "index": {"parent": {"case_id": parent, "case_type": "house"}} if parent else {}}  # fmt: skip


class Source:
    """An app with one form, a few cases, and one more case a search can find."""

    build_key = None

    def __init__(self, suite_xml, seen):
        body = "".join(f"<{k}/>" for k in ("ok", "seen"))
        self.entry = direct.parse_suite(suite_xml.encode())["http://t/f"]
        self.form = form(
            body,
            f'/data/seen | | calculate="{seen}"',
            ask("/data/ok"),
            instances="".join(f'<instance id="{k}" src="{v}"/>' for k, v in INSTANCES.items()),
        )
        self.text, self.searched, self.claimed, self.saved = suite_xml, [], [], []
        self.build_key = f"{hash(suite_xml)}:{hash(self.form)}"
        self._cases = direct.Restore("me", "worker", [
            case("h1", "house"), case("h2", "house"), case("p1", parent="h1", town="t1"), case("p2", parent="h1", town="t2"),
            case("p3", parent="h2"), case("gone", closed=True), case("u1", "commcare-user", hq_user_id="me")])  # fmt: skip

    def suite_xml(self):
        return self.text.encode()

    def xform(self, location):
        return self.form.encode()

    def cases(self):  # read again for each request
        return direct.Restore("me", "worker", list(self._cases.cases))

    def fetch(self, address, params):
        return None

    def user_data(self):
        return {}

    def outside(self, address):
        if address == INSTANCES["item-list:town"]:
            return ET.fromstring(
                "<town_list><town><id>t1</id><name>One</name></town><town><id>t2</id><name>Two</name></town></town_list>"
            )

    def strings(self, language):
        return {"need.name": "Give a name.", "short.name": "Longer, please.", "one.user": "You have no user case."}

    def form_search(self, project, route, app, params):
        self.searched.append((project, route, app, params))
        return ET.fromstring("""<results id="case"><case case_id="far" case_type="patient" owner_id="x" status="open">
            <case_name>Far</case_name><town>t1</town><index><parent case_type="house">hx</parent></index></case>
            <case case_id="hx" case_type="house" owner_id="x" status="open"><case_name>House</case_name>
            <commcare_is_related_case>true</commcare_is_related_case></case></results>""")

    def claim(self, ids):
        self.claimed.append(ids)
        self._cases.lend([case(i, town="t1") for i in ids])

    def submit(self, xml, attachments):
        self.saved.append(ET.fromstring(xml))
        return direct.Submitted(True, "")


def save(src, **given):
    out = direct.submit(src, "http://t/f", {"ok": "yes"}, **given)
    assert out["submitted"], out
    return src.saved[-1].findtext("{*}seen")


def refused(src, code=None, **given):
    with pytest.raises(direct.InvalidInput) as exc:
        direct.submit(src, "http://t/f", {"ok": "yes"}, **given)
    assert not src.saved and not src.claimed
    if code:
        assert exc.value.code == code
    return exc.value.message


HOUSE = f'<datum id="case_id_house" nodeset="{OPEN.format("house")}" value="./@case_id" detail-select="d"/>'
PATIENT = (f'<datum id="case_id_patient" nodeset="{OPEN.format("patient")}[index/parent={DATA}/case_id_house]" '
           'value="./@case_id" detail-select="d"/>')  # fmt: skip


def test_a_case_and_one_of_its_children_are_both_chosen():
    src = Source(entry(HOUSE + PATIENT), f"concat({DATA}/case_id_house, ' ', {DATA}/case_id_patient)")
    assert save(src, session={"case_id_house": "h1", "case_id_patient": "p2"}) == "h1 p2"
    assert save(src, case_id="p1", session={"case_id_house": "h1"}) == "h1 p1"
    src.saved.clear()
    for given, message in [
        ({"case_id_house": "h1", "case_id_patient": "p3"}, "isn't one of your open patient"),  # another house's
        ({"case_id_house": "p1", "case_id_patient": "p1"}, "isn't one of your open house"),
        ({"case_id_house": "h1"}, "needs a case"), ({"case_id_patient": "p1"}, "needs a choice of case_id_house"),
        ({"case_id_house": "h1", "case_id_patient": "far"}, "isn't one of your"),
        ({"case_id_house": "h1", "case_id_patient": "p1", "userid": "x"}, "doesn't open with 'userid'"),
        ({"case_id_house": ["h1"], "case_id_patient": "p1"}, "isn't valid"), ("h1", "isn't valid"), (None, "needs a choice"),
    ]:  # fmt: skip
        assert message in refused(src, session=given)
    assert "isn't valid" in refused(src, case_id="p1", session={"case_id_house": "h1", "case_id_patient": "p2"})


def test_a_case_whose_parent_case_list_leaves_out_extensions():
    child = PATIENT.replace("[index/parent=", "[index/*[not(@relationship='extension')]=")
    src = Source(entry(HOUSE + child), f"{DATA}/case_id_patient")
    assert save(src, session={"case_id_house": "h1", "case_id_patient": "p2"}) == "p2"
    src.saved.clear()
    refused(src, direct.CASE_NOT_YOURS, session={"case_id_house": "h2", "case_id_patient": "p2"})


def test_a_filtered_case_list_a_closed_case_and_a_list_that_asks_nothing():
    one = f"<datum id=\"case_id\" nodeset=\"{OPEN.format('patient')}[town = 't2']\" value=\"./@case_id\" autoselect=\"true\"/>"
    src = Source(entry(one), f"{DATA}/case_id")
    assert save(src) == save(src, case_id="p2") == "p2"  # the only one there is
    src.saved.clear()
    refused(src, direct.CASE_NOT_YOURS, case_id="p1")
    refused(src, direct.CASE_NOT_YOURS, case_id="gone")
    assert "needs a case" in refused(Source(entry(one.replace("t2", "none")), "1"))


def test_a_choice_from_a_lookup_table():
    town = """<datum id="town" nodeset="instance('item-list:town')/town_list/town[name != 'Two']" value="id"/>"""
    src = Source(entry(town), f"{DATA}/town")
    assert save(src, session={"town": "t1"}) == "t1"
    src.saved.clear()
    assert "isn't in the form's list" in refused(src, session={"town": "t2"})


SEVERAL = (f'<instance-datum id="selected_cases" nodeset="{OPEN.format("patient")}" value="./@case_id" '
           'detail-select="d" max-select-value="2"/>')  # fmt: skip


def test_several_cases_chosen_at_once():
    src = Source(
        entry(SEVERAL),
        "concat(join(' ', instance('selected_cases')/results/value), ' ', "
        f"count({CASEDB}[selected(join(' ', instance('selected_cases')/results/value), @case_id)]))",
    )
    assert save(src, session={"selected_cases": ["p3", "p1"]}) == "p3 p1 2"
    src.saved.clear()
    for given, message in [(["p1", "p2", "p3"], "at most 2"), (["p1", "p1"], "twice"), ([], "needs a choice"),
                           (["p1", "far"], "isn't one of your"), ("p1", "isn't valid"), ([1], "isn't valid")]:  # fmt: skip
        assert message in refused(src, session={"selected_cases": given})
    assert "doesn't open on a case" in refused(src, case_id="p1")
    assert direct.describe(src, "http://t/f")["session"] == [
        {
            "id": "selected_cases",
            "kind": "choose",
            "case_type": "patient",
            "several": True,
            "max": 2,
            "automatic": False,
        }
    ]


USERCASE = f"{CASEDB}[@case_type='commcare-user'][hq_user_id=instance('commcaresession')/session/context/userid]"


def test_computed_values_and_an_assertion():
    steps = (
        f'<datum id="usercase_id" function="{USERCASE}/@case_id"/><datum id="case_id_new_visit_0" function="uuid()"/>'
    )
    check = (
        f'<assertions><assert test="count({USERCASE}) = 1"><text><locale id="one.user"/></text></assert></assertions>'
    )
    src = Source(entry(steps, check), f"concat({DATA}/usercase_id, ' ', string-length({DATA}/case_id_new_visit_0))")
    assert save(src) == "u1 36"
    assert direct.describe(src, "http://t/f")["session"] == []
    src = Source(entry(steps, check), "1")
    src._cases.cases = [c for c in src._cases.cases if c["case_id"] != "u1"]
    assert refused(src) == "You have no user case."


def test_a_search_in_the_way_to_the_form_then_a_claim():
    found = """<datum id="case_id" nodeset="instance('results')/results/case[@case_type='patient'][@status='open']"""
    found += """[not(commcare_is_related_case=true())]" value="./@case_id" detail-select="d"/>"""
    src = Source(entry(SEARCH.format("results") + found, CLAIM.format("case_id")),
                 f"concat({CASEDB}[@case_id = {DATA}/case_id]/case_name, ' ', instance('results')/results/case[@case_id = "
                 f"{DATA}/case_id]/case_name, ' ', instance('search-input:results')/input/field[@name='name'])")  # fmt: skip
    given = {"results": {"name": "Fa", "seen": "2026-01-01 to 2026-02-01"}, "case_id": "far"}
    listed = direct.form_search(src, "http://t/f", {"results": given["results"]}, "results")
    assert [c["case_id"] for c in listed["cases"]] == ["far"] and [c["case_id"] for c in listed["related"]] == ["hx"]
    assert listed["cases"][0]["index"] == {"parent": {"case_id": "hx", "case_type": "house"}}
    assert src.searched == [("demo", "search", "app1", {
        "case_type": ["patient"], "project": [""], "name": ["Fa"], "town": ["t1"], "seen": ["__range__2026-01-01__2026-02-01"]})]  # fmt: skip
    checked = direct.check(src, "http://t/f", {"ok": "yes"}, session=given)
    assert not checked["errors"] and not checked["message"] and not src.claimed
    assert save(src, session=given) == "Far Far Fa"  # the case as the search gave it
    assert src.claimed == [["far"]]
    src.saved.clear(), src.claimed.clear()
    src._cases.cases = [c for c in src._cases.cases if c["case_id"] != "far"]
    for more, message in [
        ({"case_id": "hx"}, "isn't in the form's list"), ({"case_id": "p1"}, "isn't in the form's list"),
        ({"results": {}}, "Give a name."), ({"results": {"name": "F"}}, "Longer, please."),
        ({"results": {"name": "Fa", "town": "t9"}}, "town isn't one of the choices"),
        ({"results": {"name": "Fa", "secret": "x"}}, "no field 'secret'"), ({"results": {"name": "Fa", "case_type": "x"}}, "no field"),
        ({"results": {"name": "Fa", "seen": "yesterday"}}, "takes two dates"), ({"results": "Fa"}, "isn't valid"),
    ]:  # fmt: skip
        assert message in refused(src, session={**given, **more})


def test_a_property_no_result_has_is_empty():
    """As HQ writes a case list: ``[not(commcare_is_related_case=true())]``, with no related case found."""
    found = """<datum id="case_id" value="./@case_id" nodeset="instance('results')/results/case[not(commcare_is_related_case=true())]"/>"""
    src = Source(entry(SEARCH.format("results") + found, CLAIM.format("case_id")), "1")
    for xml, ids in (('<case case_id="far" case_type="patient" owner_id="x" status="open"/>', ["far"]), ("", [])):
        src.form_search = lambda *a: ET.fromstring(f"<results>{xml}</results>")
        got = direct.form_search(src, "http://t/f", {"results": {"name": "Fa"}}, "results")
        assert [c["case_id"] for c in got["cases"]] == ids


REQUEST = f"""{CLAIM.format("search_case_id")}<command id="search_command.m0"/><session>{SEARCH.format("results")}
    <datum id="search_case_id" nodeset="instance('results')/results/case[@case_type='patient']" value="./@case_id"/></session>"""


def test_a_case_found_by_the_case_lists_search_is_claimed():
    own = f'<datum id="case_id" nodeset="{OPEN.format("patient")}" value="./@case_id" detail-select="d"/>'
    src = Source(entry(own, request=REQUEST), f"{CASEDB}[@case_id = {DATA}/case_id]/case_name")
    assert [(s["id"], s.get("optional")) for s in direct.describe(src, "http://t/f")["session"]] == [
        ("results", True),
        ("case_id", None),
    ]
    refused(src, direct.CASE_NOT_YOURS, case_id="far")  # not the user's, and not searched for
    assert not src.searched
    assert save(src, case_id="p1") == "Name p1"
    assert not src.claimed
    assert save(src, case_id="far", session={"results": {"name": "Fa"}}) == "Far"
    assert src.claimed == [["far"]]
    src.saved.clear(), src.claimed.clear()
    refused(src, direct.CASE_NOT_YOURS, case_id="p1", session={"results": {"name": "Fa"}})  # not among what it found


def test_steps_that_cannot_be_taken_are_named():
    def why(session, more=""):
        return direct.parse_suite(entry(session, more).encode())["http://t/f"].unsupported

    assert why('<form function="1"/>') == ("a form step",)
    assert why('<datum id="x" value="1"/>') == ("session value x",)
    assert why(f'<datum id="x" value="{DATA}/x"/>') == ()  # says again what an earlier list chose
    assert "Can't read" in why('<datum id="x" function="a b"/>')[0]
    assert why('<query url="https://other.example/find" storage-instance="r"/>') == (
        "a search of https://other.example/find",
    )
    assert why("", '<post url="https://other.example/x"/>') == (
        "data sent to https://other.example/x before the form opens",
    )


def test_a_multi_select_claim_leaves_out_the_cases_already_there():
    post = (f"""<post url="{URL}/claim-case/" relevant="$case_id != ''"><data key="case_id" nodeset="instance('selected_cases')/"""
            f"""results/value" ref="." exclude="count({CASEDB}[@case_id=current()/.]) = 1"/></post>""")  # fmt: skip
    steps = SEARCH.format("results") + """<instance-datum id="selected_cases" value="./@case_id"
        nodeset="instance('results')/results/case[@case_type='patient']"/>"""
    src = Source(entry(steps, post), f"count({CASEDB}[@case_type = 'patient'][@status = 'open'])")
    given = {"results": {"name": "Fa"}, "selected_cases": ["far"]}
    assert save(src, session=given) == "4"
    assert src.claimed == [["far"]]
    assert save(src, session=given) == "4"  # theirs now
    assert src.claimed == [["far"]]


def test_the_entry_names_the_file_and_the_search_of_its_own_menu():
    e = direct.parse_suite(entry(HOUSE, request=REQUEST).encode())["http://t/f"]
    assert (e.location, e.command, e.case_type, e.main.id) == (
        "./modules-0/forms-0.xml",
        "m0-f0",
        "house",
        "case_id_house",
    )
    assert isinstance(e.search, suite.Steps)


# -- when the app shows the form ----------------------------------------------------------------------


def shown(menus, steps="", links="", actions=""):
    return Source(
        entry(steps).replace("</entry>", f"{links}</entry>").replace("</suite>", f"{actions}{menus}</suite>"),
        "/data/ok",
    )


TOWN = f"{CASEDB}[@case_id={DATA}/case_id_patient]/town"
ONE = "<command id='m0-f0'/>"


@pytest.mark.parametrize("menus,open_", [
    (f"<menu id='m0'>{ONE}</menu>", True),
    (f"<menu id='m0' relevant='true()'>{ONE}</menu>", True),
    (f"<menu id='m0' relevant='1 = 2'>{ONE}</menu>", False),
    ("<menu id='m0'><command id='m0-f0' relevant='false()'/></menu>", False),
    # A menu inside another: both have to be there.
    (f"<menu id='m1' relevant='false()'/><menu id='m0' root='m1'>{ONE}</menu>", False),
    (f"<menu id='m1' relevant='true()'/><menu id='m0' root='m1'>{ONE}</menu>", True),
    # Two menus with one id are one screen; either can lead there. So can a second menu that lists the form.
    (f"<menu id='m1' relevant='false()'/><menu id='m1'/><menu id='m0' root='m1'>{ONE}</menu>", True),
    (f"<menu id='m0' relevant='false()'>{ONE}</menu><menu id='root'>{ONE}</menu>", True),
    ("", True),  # no menu lists it: nothing says when
])  # fmt: skip
def test_a_form_opens_only_when_its_menus_show_it(menus, open_):
    src = shown(menus)
    if open_:
        save(src)
        return
    assert refused(src, "FORM_HIDDEN") == "The app doesn't show this form now."
    with pytest.raises(direct.InvalidInput, match="doesn't show"):  # nor can it be filled in
        direct.check(src, "http://t/f", {"ok": "yes"})


def test_a_condition_can_be_about_the_case_chosen():
    menus = f"""<menu id="m0"><command id="m0-f0" relevant="{TOWN} = 't1'"/></menu>"""
    given = {"case_id_house": "h1"}
    save(shown(menus, HOUSE + PATIENT), session={**given, "case_id_patient": "p1"})
    refused(shown(menus, HOUSE + PATIENT), "FORM_HIDDEN", session={**given, "case_id_patient": "p2"})


def test_a_menus_own_assertion_says_why():
    menus = f"""<menu id="m0"><assertions><assert test="count({CASEDB}[@case_type='none']) = 1"><text>
        <locale id="one.user"/></text></assert></assertions>{ONE}</menu>"""
    assert refused(shown(menus), "FORM_HIDDEN") == "You have no user case."


def test_a_form_other_screens_lead_to_opens_whatever_its_menu_says():
    hidden = f"<menu id='m0' relevant='false()'>{ONE}</menu>"
    to = """<stack><{} {}><command value="'m0-f0'"/></{}></stack>"""
    save(shown(hidden, links=to.format("create", 'if="true()"', "create")))
    button = "<detail id='d'><action {}>" + to.format("push", "", "push") + "</action></detail>"
    save(shown(hidden, actions=button.format("")))
    refused(shown(hidden, actions=button.format("relevant='false()'")), "FORM_HIDDEN")


def test_a_condition_this_server_cannot_read_closes_the_form():
    assert "when the app shows it" in refused(
        shown(f"<menu id='m0' relevant='nothing(('>{ONE}</menu>"), "FORM_NOT_DIRECT"
    )
