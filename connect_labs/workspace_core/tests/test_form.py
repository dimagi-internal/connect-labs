"""Whole forms, run here and in commcare-core. `fixtures/forms_core.json` is what commcare-core made of each
form in `oracle/forms.py`; `oracle/README.md` says how to make it again."""

import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from .. import casedb, contract, direct, form
from .oracle import forms as oracle
from .oracle.forms import BROKEN

CORE = json.loads((Path(__file__).parent / "fixtures/forms_core.json").read_text())
UUID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}|[0-9A-Z]{32}")


def answered(address, params):
    """What `oracle/Oracle.java` answers for a form's web address."""
    where = address.rpartition("/")[2]
    return {"seven": "7", "none": None}.get(where, "[" + "&".join(sorted(f"{k}={v}" for k, v in params)) + "]")


def fill(xml, answers, tz="UTC", **kwargs):
    c = contract.compile_xform(xml)
    assert not c.unsupported, c.unsupported
    zone = ZoneInfo(tz)
    session = {"fetch": answered, "user_id": "u1", "username": "worker", "device_id": "d1", "app_version": "v1", "data": {},
               "casedb": casedb.casedb(direct.Restore('u1', 'worker', [])), "now": datetime(2026, 5, 6, 7, 8, 9, tzinfo=zone), "tz": zone}  # fmt: skip
    f = form.Form(c, form.Session(**{**session, **kwargs}))
    f.answer(answers)
    f.validate()
    return f


def shape(node):
    """A form's nodes as nested lists, each random id replaced by the order it first appeared in."""
    seen = {}

    def text(value):
        return UUID.sub(lambda m: seen.setdefault(m[0], f"id-{len(seen)}"), value or "")

    def one(n):
        kids = [one(c) for c in n]
        return [n.tag, {k: text(v) for k, v in sorted(n.attrib.items())}, "" if kids else text(n.text), *kids]

    return one(node)


@pytest.mark.parametrize("name", CORE)
def test_a_form_ends_as_commcare_core_ends_it(name):
    case = CORE[name]
    f = fill(case["form"], case["answers"], case["tz"])
    assert f.errors == {}
    f.finalize()
    ours, core = ET.fromstring(f.xml()), ET.fromstring(case["xml"])
    if name == "nested repeat 1":
        # Run in one go, commcare-core puts the first entry inside an added one at that entry's end. Web Apps
        # leaves it where the form has it (seen in the demo form "Register household"), and so do we.
        assert shape(ours) != shape(core)
        put_in_place(core, ours)
    assert shape(ours) == shape(core)


def put_in_place(node, like):
    """Order `node`'s children as `like` has them, keeping entries of one repeat in their order."""
    names = [c.tag for c in like]
    node[:] = sorted(node, key=lambda c: names.index(c.tag))
    for a, b in zip(node, like):
        put_in_place(a, b)


@pytest.mark.parametrize("name", [n for n in CORE if CORE[n]["choices"]])
def test_choices_are_the_ones_commcare_core_offers(name):
    case = CORE[name]
    f = fill(case["form"], case["answers"], case["tz"])
    for line in case["choices"]:
        path, offered = re.fullmatch(r"Q (\S+) (?:req )?\{(.*)\}", line).groups()
        node = f.root
        for step, index in re.findall(r"/([\w-]+)\[(\d+)\]", path):
            node = node.named(step)[int(index) - 1]
        q = next(q for q in f.contract.form.walk() if q.names == f._names(node))
        ours = "".join(f"{value}={label}|" for value, label in f.options(q, node))
        # commcare-core shows nothing for a label its texts don't have
        assert re.sub(r"\[itext:[^\]]*\]", "null", ours) == offered


# -- bad answers ----------------------------------------------------------------------------------

DAY = {"day": "2026-01-02"}
REFUSED = {
    # form, answers: the one question named, and part of what it's told
    "repeat 1": [
        ({"visits": {"day": "2026-01-02"}}, "visits", "list of entries"),
        ({"visits": "x"}, "visits", "list of entries"),
        ({"visits": ["2026-01-02"]}, "visits[0]", "set of answers"),
        ({"visits": [DAY, {}]}, "visits[1].day", "required"),
        ({"visits": [DAY, None]}, "visits[1]", "set of answers"),
        ({"visits": [{**DAY, "weight": 0}]}, "visits[0].weight", "isn't allowed"),
        ({"visits": [{**DAY, "weight": "heavy"}]}, "visits[0].weight", "number"),
        ({"visits": [{"day": "2026-02-30"}]}, "visits[0].day", "date"),
        ({"visits": [{**DAY, "note": "small"}]}, "visits[0].note", "isn't asked"),
        ({"visits": [{**DAY, "double": 4}]}, "visits[0].double", "no such question"),
        ({"visits": [{**DAY, "colour": "red"}]}, "visits[0].colour", "no such question"),
        ({"visits": [{**DAY, "total": 1}]}, "visits[0].total", "no such question"),
        ({"day": "2026-01-02"}, "day", "no such question"),
        ({"total": 9}, "total", "no such question"),
    ],
    "nested repeat 1": [
        ({"house": [{"person": [{"age": "old"}]}]}, "house[0].person[0].age", "number"),
        ({"house": [{"person": {"name": "A"}}]}, "house[0].person", "list of entries"),
        ({"person": []}, "person", "no such question"),
    ],
    "counted repeat 1": [
        ({"many": 1, "kid": [{"name": "A"}, {"name": "B"}]}, "kid[1]", "1 entry"),
        ({"kid": [{"name": "A"}]}, "kid[0]", "no entries"),
        ({"many": 10}, "many", "isn't allowed"),
    ],
    "fixed repeat": [
        ({"slot": [{"done": "yes"}, {"done": "no"}, {"done": "yes"}]}, "slot", "2 entries"),
        ({"slot": [{"when": "am"}]}, "slot[0].when", "can't be changed"),
        ({"slot": [{"done": "maybe"}]}, "slot[0].done", "choices"),
    ],
    "model iteration": [
        ({"kids": [{"seen": "no"}]}, "kids", "@id"),
        ({"kids": [{"@id": "z9", "seen": "no"}]}, "kids[z9]", "'z9'"),
        ({"kids": [{"@id": "a1", "seen": "no"}, {"@id": "a1", "seen": "yes"}]}, "kids", "same"),
        ({"kids": [{"@id": "a1", "seen": "no"}]}, "kids[b2].seen", "required"),
    ],
    "repeat asked only sometimes 1": [
        ({"any": "no", "kid": [{"name": "A"}]}, "kid", "isn't asked"),
        ({"any": "yes", "kid": [{"name": "A", "why": "x"}]}, "kid[0].why", "isn't asked"),
    ],
    "multi-select 1": [
        ({"signs": ["fever", "plague"]}, "signs", "choices"),
        ({"signs": {"fever": True}}, "signs", "list"),
        ({"signs": ["fever", "fever"]}, "signs", "twice"),
        ({"signs": [["fever"]]}, "signs", ""),
        ({"signs": ["fever cough"]}, "signs", "choices"),
        ({"signs": ["other"]}, "other", "required"),
        ({"signs": ["fever"], "other": "x"}, "other", "isn't asked"),
    ],
    "every type answered": [
        ({"int": 1.5}, "int", "whole number"),
        ({"int": 3_000_000_000}, "int", ""),
        ({"int": True}, "int", ""),
        ({"decimal": "1,5"}, "decimal", "number"),
        ({"decimal": float("nan")}, "decimal", ""),
        ({"date": "2026-2-3"}, "date", "YYYY-MM-DD"),
        ({"dateTime": "2026-02-03"}, "dateTime", "date and time"),
        ({"time": "25:00"}, "time", "HH:MM"),
        ({"geopoint": "1.5"}, "geopoint", "latitude"),
        ({"geopoint": "95 10"}, "geopoint", "map"),
        ({"gYear": "26"}, "gYear", "year"),
        ({"string": {"a": 1}}, "string", ""),
        ({"string": "x" * 10_001}, "string", ""),
    ],
    "relative paths and repeated names": [
        ({"name": "M"}, "name", "no such question"),  # there are two: mother/name and baby/name
        ({"mother/name": "M", "/data/mother/name": "N"}, "mother/name", "twice"),
        ({"twin/name": "T"}, "twin/name", "no such question"),
    ],
    "secret and trigger": [
        ({}, "ok", "required"),
        ({"ok": "yes"}, "ok", "true"),
        ({"ok": False}, "ok", "true"),
    ],
    "choices from data 1": [
        ({"country": "ug", "town": "k1"}, "town", "choices"),
        ({"town": "k1"}, "town", "choices"),
        ({"towns": ["k1", "zz"]}, "towns", "choices"),
        ({"country": "ke", "kid": [{"name": "A", "town": "u1"}]}, "kid[0].town", "choices"),
        ({"kid": [{"name": "A"}], "fav": "B"}, "fav", "choices"),
    ],
}


@pytest.mark.parametrize("name,answers,where,why", [(n, *row) for n, rows in REFUSED.items() for row in rows])
def test_answers_that_break_the_form_are_refused_by_name(name, answers, where, why):
    with pytest.raises(contract.ContractError) as err:
        fill(CORE[name]["form"], answers, CORE[name]["tz"])
    assert where in err.value.errors, err.value.errors
    assert why in err.value.errors[where]


def test_several_choices_may_come_as_a_case_property_holds_them():
    f = fill(CORE["multi-select 1"]["form"], {"signs": "cough fever"})
    assert f.root.child("signs").text == "cough fever"  # in the order chosen, as Web Apps saves them


def test_a_form_cannot_be_made_to_grow_without_end():
    many = [DAY] * (form.MAX_ENTRIES + 1)
    with pytest.raises(contract.ContractError, match="1,000"):
        fill(CORE["repeat 1"]["form"], {"visits": many})
    with pytest.raises(contract.ContractError, match="1,000"):
        fill(CORE["counted repeat 1"]["form"], {"many": 100_000})


# -- what a screen is told ------------------------------------------------------------------------


def _described(name):
    return {q["id"]: q for q in contract.compile_xform(CORE[name]["form"]).describe()["questions"]}


def test_the_contract_describes_a_repeat():
    visits = _described("repeat 1")["visits"]
    assert visits["type"] == "repeat" and visits["label"] == "/data/visits"
    assert visits["entries"] == {"set_by": "user", "min": 0, "max": None, "start": 0}
    assert [(q["id"], q["type"], q["required"], q["relevant"]) for q in visits["questions"]] == [
        ("day", "date", True, True), ("weight", "decimal", False, True), ("note", "text", False, "server")]  # fmt: skip


@pytest.mark.parametrize("name,repeat,entries", [
    ("repeat with a first entry 1", "k", {"set_by": "user", "min": 0, "max": None, "start": 1}),
    ("counted repeat 1", "kid", {"set_by": "calculated", "min": 0, "max": None, "start": 0, "from": "many"}),
    ("fixed repeat", "slot", {"set_by": "fixed", "min": 2, "max": 2, "start": 2}),
    ("model iteration", "kids", {"set_by": "calculated", "min": 0, "max": None, "start": 0, "from": None, "key": "@id"}),
])  # fmt: skip
def test_the_contract_says_who_decides_how_many_entries_there_are(name, repeat, entries):
    assert _described(name)[repeat]["entries"] == entries


def test_the_contract_says_which_case_changes_happen_for_each_entry():
    ops = contract.compile_xform(CORE["case blocks in a repeat 1"]["form"]).describe()["case_operations"]
    (op,) = ops
    assert op["each"] == "child" and op["operations"] == ["create", "update", "index", "close"]


def test_each_entry_changes_its_own_case():
    f = fill(CORE["case blocks in a repeat 1"]["form"], CORE["case blocks in a repeat 1"]["answers"])
    one, two = f.case_transactions()
    assert one["case_id"] != two["case_id"]
    assert (one["create"]["case_name"], one["update"]["sex"], one["close"]) == ("A", "m", False)
    assert (two["create"]["case_name"], two["close"]) == ("skip", True) and "sex" not in two["update"]
    assert one["index"]["parent"]["case_id"] == "mother-1"


def test_a_value_every_entry_works_out_the_same_way_reaches_each_entry():
    """Two places with the same calculation, one of them in a repeat, share one trigger: it goes to every entry, not
    only to the first (as in commcare-core's TriggerableDag, and seen in Web Apps)."""
    xml = oracle.form(
        '<who/><by/><visit jr:template=""><day/><owner/></visit>',
        """/data/visit/owner | | calculate="/data/who"
           /data/by | | calculate="/data/who" """,
        oracle.ask("/data/who") + oracle.rep("/data/visit", oracle.ask("/data/visit/day")),
    ).encode()
    f = fill(xml, {"who": "rosa", "visit": [{"day": "a"}, {"day": "b"}, {"day": "c"}]})
    entries = [e for e in ET.fromstring(f.xml()).iter() if e.tag.endswith("visit")]
    assert [[c.text for c in e] for e in entries] == [["a", "rosa"], ["b", "rosa"], ["c", "rosa"]]


# -- data from outside the form ---------------------------------------------------------------------

LOOKUP = """<h:html xmlns:h="http://www.w3.org/1999/xhtml" xmlns="http://www.w3.org/2002/xforms"
 xmlns:jr="http://openrosa.org/javarosa"><h:head><h:title>Clinic</h:title><model>
<instance><data xmlns="http://t/lookup" name="Clinic"><district/><clinic/><beds/><role/><width/><visit><town/></visit></data></instance>
<instance id="clinic" src="jr://fixture/item-list:clinic"/>
<instance id="commcaresession" src="jr://instance/session"/>
<bind nodeset="/data/district" type="xsd:string" required="true()"/>
<bind nodeset="/data/clinic" type="xsd:string" relevant="/data/district != ''"/>
<bind nodeset="/data/beds" type="xsd:int"
 calculate="instance('clinic')/clinic_list/clinic[id = /data/clinic]/beds"/>
<bind nodeset="/data/role" calculate="instance('commcaresession')/session/user/data/role"/>
<bind nodeset="/data/width" calculate="instance('commcaresession')/session/context/window_width"/>
<itext><translation lang="en" default=""><text id="d"><value>District</value></text><text id="c"><value>Clinic</value></text></translation>
<translation lang="fra"><text id="c"><value>Clinique</value></text></translation></itext>
</model></h:head><h:body><input ref="/data/district"><label ref="jr:itext('d')"/></input>
<select1 ref="/data/clinic"><label ref="jr:itext('c')"/>
<itemset nodeset="instance('clinic')/clinic_list/clinic[district = /data/district]"><label ref="name"/><value ref="id"/></itemset></select1>
<group ref="/data/visit"><label>v</label><repeat nodeset="/data/visit"><select1 ref="/data/visit/town"><label>t</label>
<itemset nodeset="instance('clinic')/clinic_list/clinic"><label ref="name"/><value ref="id"/></itemset></select1></repeat></group>
</h:body></h:html>"""
CLINICS = ET.fromstring(
    "<clinic_list>" + "".join(
        f"<clinic><id>{i}</id><name>{n}</name><district>{d}</district><beds>{b}</beds></clinic>"
        for i, n, d, b in (("c1", "North", "a", 4), ("c2", "South", "a", 9), ("c3", "East", "b", 2)))
    + "</clinic_list>")  # fmt: skip


def lookup(answers, **kwargs):
    outside = {"jr://fixture/item-list:clinic": CLINICS}.get
    return fill(LOOKUP, answers, outside=outside, **kwargs)


def test_a_lookup_table_gives_choices_and_values():
    f = lookup({"district": "a", "clinic": "c2"}, user_data={"role": "nurse"}, window_width="390")
    assert [f.root.child(n).text for n in ("clinic", "beds", "role", "width")] == ["c2", "9", "nurse", "390"]
    with pytest.raises(contract.ContractError) as err:
        lookup({"district": "b", "clinic": "c2"})
    assert "choices" in err.value.errors["clinic"]


def test_a_lookup_table_the_project_does_not_have_is_named():
    with pytest.raises(contract.ContractError, match="item-list:clinic"):
        fill(LOOKUP, {"district": "a", "clinic": "c2"})


def test_a_forms_texts_come_in_the_language_asked_for():
    def labels(language):
        d = contract.compile_xform(LOOKUP, language).describe()
        return d["language"], [q["label"] for q in d["questions"][:2]]

    assert contract.compile_xform(LOOKUP).languages == ["en", "fra"]
    assert labels(None) == ("en", ["District", "Clinic"])
    assert labels("fra") == ("fra", ["District", "Clinique"])  # the default's text where it has none
    assert labels("sw") == ("en", ["District", "Clinic"])


def test_a_screen_can_ask_what_the_form_makes_of_the_answers_so_far():
    f = lookup({"district": "a"})
    got = f.check({"district": "a", "visit": [{"town": "c1"}, {"town": "zz"}]})
    asked = got["questions"]
    assert asked["district"] == {"asked": True, "value": "a", "required": True, "readonly": False}
    assert got["choices"]["clinic"] == [{"value": "c1", "label": "North"}, {"value": "c2", "label": "South"}]
    assert asked["visit"] == {"asked": True, "entries": 2}
    assert asked["visit[1].town"]["choices"] == "visit[0].town" and len(got["choices"]["visit[0].town"]) == 3
    assert list(got["errors"]) == ["visit[1].town"]


def test_checking_goes_on_past_what_it_refuses():
    f = lookup({"district": "a"})
    got = f.check({"district": "", "nope": 1, "clinic": "c1"})
    assert set(got["errors"]) == {"district", "nope", "clinic"}
    assert got["questions"]["clinic"] == {"asked": False}


@pytest.mark.parametrize("name", BROKEN)
def test_a_form_commcare_core_cannot_open_is_refused(name):
    """`oracle/gen_forms.py` checks that commcare-core refuses each of these."""
    assert contract.compile_xform(BROKEN[name]).unsupported
