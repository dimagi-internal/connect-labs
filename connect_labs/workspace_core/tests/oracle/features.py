"""The forms of the "Form features" test app: one small form for each thing a form can do. Each has the
answers a screen sends, the steps a person takes in Web Apps to give the same ones, and answers the form's
design doesn't allow (with the question the refusal names).

`tests/test_features.py` fills them in. Steps, as in `forms.py`: ``/data/x=5`` answers, ``+/data/r`` adds an entry,
``-/data/r[2]`` deletes one."""

import struct
import zlib

try:
    from .forms import ask, form, rep
except ImportError:  # run from this directory, as `gen_forms.py` does
    from forms import ask, form, rep

CASE = "http://commcarehq.org/case/transaction/v2"
SESSION = "instance('commcaresession')/session"
DB = "instance('casedb')/casedb/case"
INSTANCES = ('<instance id="commcaresession" src="jr://instance/session"/>'
             '<instance id="casedb" src="jr://instance/casedb"/>')  # fmt: skip

FORMS = {}


def case_block(at, case_type, name, update, parent=None, extra=""):
    """A case for each `at`: ``(data, binds)``. `update`: ``{property: expression}``."""
    props = "".join(f"<{k}/>" for k in update)
    index = f'<index><parent case_type="{parent[0]}"/></index>' if parent else ""
    data = (f'<case xmlns="{CASE}" case_id="" date_modified="" user_id=""><create><case_name/><owner_id/><case_type>'
            f"{case_type}</case_type></create><update>{props}</update>{index}</case>")  # fmt: skip
    rows = [
        f'{at}/case/@case_id | | calculate="uuid()"',
        f'{at}/case/@date_modified | xsd:dateTime | calculate="/data/meta/timeEnd"',
        f'{at}/case/@user_id | | calculate="/data/meta/userID"',
        f'{at}/case/create/case_name | | calculate="{name}"',
        f'{at}/case/create/owner_id | | calculate="/data/meta/userID"',
        *(f'{at}/case/update/{k} | | calculate="{v}"' for k, v in update.items()),
    ]
    if parent:
        rows.append(f'{at}/case/index/parent | | calculate="{parent[1]}"')
    if extra:
        rows.append(f"{at}/case | | {extra}")
    return data, "\n".join(rows) + "\n"


def feature(key, name, data, binds, body, runs, bad, *, menu="Surveys", actions="", instances=""):
    """`runs`: ``(answers, steps)``; `bad`: ``(answers, the question refused)``."""
    # Web Apps opens only a form with translated text in it, which the form builder always writes
    text = f'<text id="title"><value>{name}</value></text>'
    xml = form(data, binds, body, actions, INSTANCES + instances, text)
    xml = xml.replace("http://t/f", f"http://openrosa.org/formdesigner/form-features-{key}")
    xml = xml.replace('name="t"', f'name="{name}" version="1" uiVersion="1"').replace(
        "<h:title>t<", f"<h:title>{name}<"
    )
    FORMS[key] = {"name": name, "xml": xml, "runs": runs, "bad": bad, "menu": menu,
                  "xmlns": f"http://openrosa.org/formdesigner/form-features-{key}"}  # fmt: skip


# -- repeats: a case for each entry, and entries inside entries -----------------------------------------

house, house_binds = case_block("/data", "household", "/data/family", {"members": "count(/data/member)"})
person, person_binds = case_block(
    "/data/member", "person", "../../../name", {"born": "../../../born", "doses": "count(../../../dose)"},
    parent=("household", "/data/case/@case_id"))  # fmt: skip
feature(
    "household", "Register household",
    f'<family/><member jr:template=""><name/><born/><dose jr:template=""><vaccine/><given/></dose>{person}</member>'
    f"<youngest/>{house}",
    f"""/data/family | xsd:string | required="true()"
        /data/member/name | xsd:string | required="true()"
        /data/member/born | xsd:date | constraint=". &lt;= today()" jr:constraintMsg="A birth date can't be in the future."
        /data/member/dose/vaccine | xsd:string | required="true()"
        /data/member/dose/given | xsd:date | constraint=". &gt;= ../../born"
        /data/youngest | xsd:date | calculate="date(max(/data/member/born))"
        {house_binds}{person_binds}""",
    ask("/data/family") + rep(
        "/data/member", ask("/data/member/name"), ask("/data/member/born"),
        rep("/data/member/dose", ask("/data/member/dose/vaccine", "select1", "bcg opv measles"),
            ask("/data/member/dose/given"))),
    [
        ({"family": "Okello", "member": [
            {"name": "Akello", "born": "2024-05-01", "dose": [{"vaccine": "bcg", "given": "2024-05-02"},
                                                              {"vaccine": "opv", "given": "2024-06-12"}]},
            {"name": "Opio", "born": "1990-01-31"}]},
         "/data/family=Okello +/data/member /data/member[1]/name=Akello /data/member[1]/born=2024-05-01 "
         "+/data/member[1]/dose /data/member[1]/dose[1]/vaccine=bcg /data/member[1]/dose[1]/given=2024-05-02 "
         "+/data/member[1]/dose /data/member[1]/dose[2]/vaccine=opv /data/member[1]/dose[2]/given=2024-06-12 "
         "+/data/member /data/member[2]/name=Opio /data/member[2]/born=1990-01-31"),
        ({"family": "Nobody"}, "/data/family=Nobody"),
        ({"family": "Two", "member": [{"name": "A"}, {"name": "B"}, {"name": "C"}][:2]},
         "/data/family=Two +/data/member /data/member[1]/name=A +/data/member /data/member[2]/name=X "
         "-/data/member[2] +/data/member /data/member[2]/name=B"),
    ],
    [
        ({"family": "X", "member": [{"born": "2024-05-01"}]}, "member[0].name"),
        ({"family": "X", "member": [{"name": "A", "born": "2099-01-01"}]}, "member[0].born"),
        ({"family": "X", "member": [{"name": "A", "born": "2024-05-01", "dose": [
            {"vaccine": "bcg", "given": "2020-01-01"}]}]}, "member[0].dose[0].given"),
        ({"family": "X", "member": [{"name": "A", "dose": [{"vaccine": "tea"}]}]}, "member[0].dose[0].vaccine"),
        ({"family": "X", "member": {"name": "A"}}, "member"),
        ({"family": "X", "member": [{"name": "A", "case_id": "abc"}]}, "member[0].case_id"),
    ],
)  # fmt: skip

feature(
    "counted", "Counted and fixed lists",
    '<rooms/><room jr:template=""><number/><nets/></room><nets/>'
    "<shift><when>morning</when><staff/></shift><shift><when>night</when><staff/></shift>",
    """/data/rooms | xsd:int | required="true()" constraint=". &lt;= 5"
       /data/room/number | xsd:int | calculate="position(..) + 1"
       /data/room/nets | xsd:int | required="true()"
       /data/nets | xsd:int | calculate="sum(/data/room/nets)"
       /data/shift/when | | readonly="true()"
       /data/shift/staff | xsd:int |""",
    ask("/data/rooms") + rep("/data/room", ask("/data/room/nets"), extra='jr:count="/data/rooms"')
    + rep("/data/shift", ask("/data/shift/when"), ask("/data/shift/staff"), extra='jr:noAddRemove="true()"'),
    [
        ({"rooms": 2, "room": [{"nets": 1}, {"nets": 3}], "shift": [{"staff": 4}, {"staff": 2}]},
         "/data/rooms=2 /data/room[1]/nets=1 /data/room[2]/nets=3 /data/shift[1]/staff=4 /data/shift[2]/staff=2"),
        ({"rooms": 0}, "/data/rooms=0"),
    ],
    [
        ({"rooms": 6}, "rooms"),
        ({"rooms": 2, "room": [{"nets": 1}]}, "room[1].nets"),
        ({"rooms": 1, "room": [{"nets": 1}, {"nets": 1}]}, "room[1]"),
        ({"rooms": 0, "shift": [{}, {}, {}]}, "shift"),
    ],
)  # fmt: skip

# -- choices ------------------------------------------------------------------------------------------

feature(
    "choices", "Several choices",
    "<signs/><other/><count/><worst/><fever/>",
    """/data/signs | xsd:string | required="true()" constraint="not(selected(., 'none') and count-selected(.) &gt; 1)"
       /data/other | xsd:string | relevant="selected(/data/signs, 'other')" required="true()"
       /data/count | xsd:int | calculate="count-selected(/data/signs)"
       /data/worst | xsd:string | relevant="count-selected(/data/signs) &gt; 1"
       /data/fever | | calculate="if(selected(/data/signs, 'fever'), 'yes', 'no')" """,
    ask("/data/signs", "select", "fever cough rash other none") + ask("/data/other")
    + ask("/data/worst", "select1", "fever cough rash other"),
    [
        ({"signs": ["cough", "fever"], "worst": "fever"}, "/data/signs=cough,fever /data/worst=fever"),
        ({"signs": ["other"], "other": "itch"}, "/data/signs=other /data/other=itch"),
    ],
    [
        ({"signs": []}, "signs"), ({"signs": ["plague"]}, "signs"), ({"signs": ["none", "fever"]}, "signs"),
        ({"signs": ["other"]}, "other"), ({"signs": ["fever"], "other": "x"}, "other"),
    ],
)  # fmt: skip

clinic = "instance('clinic')/clinic_list/clinic"
feature(
    "lookup", "Lookup table",
    '<district/><clinic/><beds/><services/><stop jr:template=""><clinic/><name/></stop>',
    f"""/data/district | xsd:string | required="true()"
        /data/clinic | xsd:string | required="true()"
        /data/beds | xsd:int | calculate="{clinic}[id = /data/clinic]/beds"
        /data/stop/name | | calculate="{clinic}[id = current()/../clinic]/name" """,
    ask("/data/district", "select1", "north south")
    + ask("/data/clinic", "select1", extra=f'<itemset nodeset="{clinic}[district = /data/district]"><label ref="name"/>'
          '<value ref="id"/></itemset>')
    + ask("/data/services", "select", extra=f'<itemset nodeset="{clinic}[beds &gt; 5]"><label ref="name"/>'
          '<value ref="id"/><sort ref="name"/></itemset>')
    + rep("/data/stop", ask("/data/stop/clinic", "select1", extra=f'<itemset nodeset="{clinic}[district = /data/district]">'
          '<label ref="name"/><value ref="id"/></itemset>')),
    [
        ({"district": "north", "clinic": "c2", "services": ["c4", "c2"], "stop": [{"clinic": "c1"}, {"clinic": "c2"}]},
         "/data/district=north /data/clinic=c2 /data/services=c4,c2 +/data/stop /data/stop[1]/clinic=c1 "
         "+/data/stop /data/stop[2]/clinic=c2"),
        ({"district": "south", "clinic": "c3"}, "/data/district=south /data/clinic=c3"),
    ],
    [
        ({"district": "north", "clinic": "c3"}, "clinic"), ({"district": "south", "clinic": "c3", "services": ["c1"]}, "services"),
        ({"district": "north", "clinic": "c1", "stop": [{"clinic": "c4"}]}, "stop[0].clinic"),
    ],
    instances='<instance id="clinic" src="jr://fixture/item-list:clinic"/>',
)  # fmt: skip

CLINICS = [
    {"id": "c1", "name": "Riverside", "district": "north", "beds": "4"},
    {"id": "c2", "name": "Hilltop", "district": "north", "beds": "12"},
    {"id": "c3", "name": "Lakeview", "district": "south", "beds": "3"},
    {"id": "c4", "name": "Central", "district": "south", "beds": "40"},
]

# -- answer types ----------------------------------------------------------------------------------------

feature(
    "types", "Every answer type",
    "<text/><whole/><long/><decimal/><day/><time/><moment/><place/><code/><pin/><phone/><seen/><year/>",
    """/data/text | xsd:string |
       /data/whole | xsd:int | constraint=". &gt; 0"
       /data/long | xsd:long |
       /data/decimal | xsd:decimal |
       /data/day | xsd:date |
       /data/time | xsd:time |
       /data/moment | xsd:dateTime |
       /data/place | geopoint |
       /data/code | barcode |
       /data/pin | xsd:string |
       /data/phone | xsd:string |
       /data/seen | | required="true()"
       /data/year | | calculate="format-date(/data/day, '%Y')" """,
    "".join(map(ask, "/data/text /data/whole /data/long /data/decimal /data/day /data/time /data/moment /data/place "
                     "/data/code".split()))
    + ask("/data/pin", "secret") + ask("/data/phone", extra="").replace("<input ", '<input appearance="numeric" ')
    + ask("/data/seen", "trigger"),
    [
        ({"text": "Zoë & <b>", "whole": 7, "long": 5000000000, "decimal": 3.25, "day": "2026-02-28", "time": "14:30",
          "moment": "2026-02-28T14:30", "place": "0.3476 32.5825", "code": "X-1", "pin": "0042", "phone": "0700123456",
          "seen": True},
         "/data/text=Zoë_&_<b> /data/whole=7 /data/long=5000000000 /data/decimal=3.25 /data/day=2026-02-28 "
         "/data/time=14:30 /data/moment=2026-02-28T14:30 /data/place=0.3476,32.5825 /data/code=X-1 /data/pin=0042 /data/phone=0700123456 "
         "/data/seen=OK"),
        ({"seen": True}, "/data/seen=OK"),
    ],
    [
        ({}, "seen"), ({"whole": "seven"}, "whole"), ({"whole": 0}, "whole"), ({"decimal": "x"}, "decimal"), ({"day": "28/02/2026"}, "day"),
        ({"day": "2026-02-30"}, "day"), ({"time": "25:00"}, "time"), ({"moment": "yesterday"}, "moment"),
        ({"place": "north"}, "place"), ({"place": "95 0"}, "place"), ({"seen": "yes"}, "seen"), ({"text": ["a"]}, "text"),
        ({"year": "1999"}, "year"),
    ],
)  # fmt: skip

# -- what a form reads: the session, the user's cases -------------------------------------------------------

feature(
    "session", "Who and where",
    "<who/><id/><project/><name/><role/><language/><ok/>",
    f"""/data/who | | calculate="{SESSION}/context/username"
        /data/id | | calculate="{SESSION}/context/userid"
        /data/project | | calculate="{SESSION}/user/data/commcare_project"
        /data/name | | calculate="{SESSION}/user/data/commcare_first_name"
        /data/role | | calculate="{SESSION}/user/data/commcare_user_type"
        /data/language | | calculate="{SESSION}/context/applanguage" """,
    ask("/data/ok", "select1", "yes no"),
    [({"ok": "yes"}, "/data/ok=yes")],
    [({"ok": "yes", "who": "admin"}, "who")],
)  # fmt: skip

feature(
    "search", "Searching the user's cases",
    "<kind/><mine/><open/><closed/><heavy/><one/><person/><person_name/><siblings/>",
    f"""/data/kind | xsd:string | required="true()"
        /data/mine | xsd:int | calculate="count({DB}[@case_type = 'person'])"
        /data/open | xsd:int | calculate="count({DB}[@case_type = 'sample'][@status = 'open'])"
        /data/closed | xsd:int | calculate="count({DB}[@case_type = 'sample'][@status = 'closed'])"
        /data/heavy | xsd:int | calculate="count({DB}[@case_type = 'sample'][kind = /data/kind][weight &gt; 50])"
        /data/one | | calculate="{DB}[@case_type = 'sample'][case_name = 'Sample 00042']/weight"
        /data/person_name | | calculate="{DB}[@case_id = /data/person]/case_name"
        /data/siblings | xsd:int |
            calculate="count({DB}[index/parent = {DB}[@case_id = /data/person]/index/parent])" """.replace("|\n            calc", "| calc"),
    ask("/data/kind", "select1", "red blue green") + ask(
        "/data/person", "select1",
        extra=f"""<itemset nodeset="{DB}[@case_type = 'person'][@status = 'open']"><label ref="case_name"/>"""
              '<value ref="@case_id"/></itemset>'),
    [({"kind": "red"}, "/data/kind=red")],
    [({"kind": "red", "person": "not-mine"}, "person"), ({"kind": "red", "mine": 5}, "mine")],
)  # fmt: skip

# -- one entry for each case of a list, and a change to each ------------------------------------------------

each = ('<visit id="" index="" jr:template=""><name/><well/><note/>'
        f'<case xmlns="{CASE}" case_id="" date_modified="" user_id=""><update><well/></update></case></visit>')  # fmt: skip
feature(
    "each", "Visit every member",
    f'<members ids="" count="" current_index="">{each}</members>',
    f"""/data/members/visit/name | | calculate="{DB}[@case_id = current()/../@id]/case_name"
        /data/members/visit/well | xsd:string | required="true()"
        /data/members/visit/note | xsd:string | relevant="../well = 'no'"
        /data/members/visit/case | | relevant="../well = 'no'"
        /data/members/visit/case/@case_id | | calculate="../../@id"
        /data/members/visit/case/@date_modified | xsd:dateTime | calculate="/data/meta/timeEnd"
        /data/members/visit/case/@user_id | | calculate="/data/meta/userID"
        /data/members/visit/case/update/well | | calculate="../../../well"
        /data/members/@current_index | | calculate="count(/data/members/visit)" """,
    rep("/data/members/visit", ask("/data/members/visit/well", "select1", "yes no"), ask("/data/members/visit/note"),
        extra='jr:count="/data/members/@count" jr:noAddRemove="true()"'),
    [], [],
    menu="Households",
    actions=f"""<setvalue event="xforms-ready" ref="/data/members/@ids" value="join(' ', """
            f"""{DB}[@case_type = 'person'][@status = 'open'][index/parent = {SESSION}/data/case_id]/@case_id)"/>"""
            """<setvalue event="xforms-ready" ref="/data/members/@count" value="count-selected(/data/members/@ids)"/>"""
            """<setvalue event="jr-insert" ref="/data/members/visit/@index" value="int(/data/members/@current_index)"/>"""
            """<setvalue event="jr-insert" ref="/data/members/visit/@id" """
            """value="selected-at(/data/members/@ids, ../@index)"/>""",
)  # fmt: skip

# -- values set by events ----------------------------------------------------------------------------------

feature(
    "events", "Values set by events",
    '<opened/><colour>red</colour><changes>0</changes><copy/><item jr:template=""><made/><n/></item>',
    """/data/changes | xsd:int |
       /data/item/n | xsd:int |""",
    ask("/data/colour", "select1", "red blue",
        extra='<setvalue event="xforms-value-changed" ref="/data/copy" value="concat(\'was \', /data/colour)"/>'
              '<setvalue event="xforms-value-changed" ref="/data/changes" value="/data/changes + 1"/>')
    + rep("/data/item", ask("/data/item/n")),
    [({"colour": "blue", "item": [{"n": 1}, {"n": 2}]},
      "/data/colour=blue +/data/item /data/item[1]/n=1 +/data/item /data/item[2]/n=2")],
    [({"colour": "blue", "changes": 9}, "changes")],
    actions='<setvalue event="xforms-ready" ref="/data/opened" value="\'yes\'"/>'
            '<setvalue event="jr-insert" ref="/data/item/made" value="concat(\'item \', position(..) + 1)"/>',
)  # fmt: skip

# -- files -----------------------------------------------------------------------------------------------


def _png(shade):
    """A small picture, one shade of gray."""

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = zlib.compress(b"".join(b"\0" + bytes([shade]) * 8 for _ in range(8)))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 8, 8, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", rows) + chunk(b"IEND", b""))  # fmt: skip


#: The files the answers below name, and the steps as ``@name``.
FILES = {
    "house.png": _png(40), "door.png": _png(90), "roof.png": _png(160), "signed.png": _png(250),
    "song.mp3": b"ID3\x04\0\0\0\0\0\0" + b"\xff\xfb\x90\0" * 40, "clip.mp4": b"\0\0\0\x18ftypisom" + b"\0" * 60,
    "letter.pdf": b"%PDF-1.4\n%%EOF\n", "page.html": b"<!DOCTYPE html><p>Hello</p>", "not-a-picture.png": b"<html>",
    "empty.png": b"",
}  # fmt: skip


def upload(path, media, extra=""):
    return ask(path, "upload").replace("<upload ", f'<upload mediatype="{media}" {extra} ')


def sent(name):
    return {"file": name}


feature(
    "files", "Files of every kind",
    '<photo/><sound/><clip/><paper/><signed/><damage jr:template=""><what/><picture/></damage><pictures/>'
    f'<case xmlns="{CASE}" case_id="" date_modified="" user_id=""><create><case_name/><owner_id/><case_type>visit</case_type>'
    '</create><update><photo_name/></update><attachment><photo src="" from="local"/></attachment></case>',
    """/data/photo | binary | required="true()"
       /data/sound | binary |
       /data/clip | binary | relevant="/data/sound != ''"
       /data/paper | binary |
       /data/signed | binary |
       /data/damage/what | xsd:string | required="true()"
       /data/damage/picture | binary | required="true()"
       /data/pictures | xsd:int | calculate="count(/data/damage[picture != ''])"
       /data/case/@case_id | | calculate="uuid()"
       /data/case/@date_modified | xsd:dateTime | calculate="/data/meta/timeEnd"
       /data/case/@user_id | | calculate="/data/meta/userID"
       /data/case/create/case_name | | calculate="concat('Visit with ', /data/pictures, ' pictures')"
       /data/case/create/owner_id | | calculate="/data/meta/userID"
       /data/case/update/photo_name | | calculate="/data/photo"
       /data/case/attachment/photo | | relevant="count(/data/photo) = 1"
       /data/case/attachment/photo/@src | | calculate="/data/photo" """,
    upload("/data/photo", "image/*") + upload("/data/sound", "audio/*") + upload("/data/clip", "video/*")
    + upload("/data/paper", "application/*,text/*") + upload("/data/signed", "image/*", 'appearance="signature"')
    + rep("/data/damage", ask("/data/damage/what"), upload("/data/damage/picture", "image/*")),
    [
        ({"photo": sent("house.png"), "sound": sent("song.mp3"), "clip": sent("clip.mp4"), "paper": sent("letter.pdf"),
          "signed": sent("signed.png"), "damage": [{"what": "door", "picture": sent("door.png")},
                                                   {"what": "roof", "picture": sent("roof.png")}]},
         "/data/photo=@house.png /data/sound=@song.mp3 /data/clip=@clip.mp4 /data/paper=@letter.pdf "
         "/data/signed=@signed.png +/data/damage /data/damage[1]/what=door /data/damage[1]/picture=@door.png "
         "+/data/damage /data/damage[2]/what=roof /data/damage[2]/picture=@roof.png"),
        ({"photo": sent("house.png"), "paper": sent("page.html")}, "/data/photo=@house.png /data/paper=@page.html"),
    ],
    [
        ({}, "photo"),
        ({"photo": "house.png"}, "photo"),
        ({"photo": sent("letter.pdf")}, "photo"),
        ({"photo": sent("not-a-picture.png")}, "photo"),
        ({"photo": sent("empty.png")}, "photo"),
        ({"photo": sent("house.png"), "clip": sent("clip.mp4")}, "clip"),
        ({"photo": sent("house.png"), "signed": sent("house.png")}, "signed"),
        ({"photo": sent("house.png"), "damage": [{"what": "door"}]}, "damage[0].picture"),
    ],
)  # fmt: skip


#: What a web address answers. HQ's own "I'm up" page, so that the demo contacts no one else.
UP = "https://hq.example/serverup.txt"
FETCHED = {UP: "success", UP.replace("serverup", "nothing-here"): None}


def _get(name, address, target):
    # Web Apps never makes a request that sends nothing (its handler fails without a `ref`), so each of these has one
    return f'<submission id="{name}" resource="{address}" method="get" replace="text" mode="synchronous" targetref="{target}" ref="/data/asked"/>'


feature(
    "fetched", "Values from a web address", "<name/><opened/><asked><who/></asked><told/><missing>as it was</missing><length/><word/>",
    """/data/name | xsd:string | required="true()"
       /data/asked/who | | calculate="/data/name"
       /data/length | xsd:int | calculate="string-length(/data/told)"
       /data/word | xsd:string | relevant="/data/told != ''" constraint=". = /data/told" """,
    ask("/data/name", extra='<send event="xforms-value-changed" submission="ask"/>'
                            '<send event="xforms-value-changed" submission="missing"/>') + ask("/data/word"),
    [({"name": "Ada", "word": "success"}, "/data/name=Ada /data/word=success"), ({"name": "Ada"}, "/data/name=Ada")],
    [({"name": "Ada", "word": "failure"}, "word"), ({}, "name"), ({"name": "Ada", "told": "made up"}, "told")],
    actions='<send event="xforms-ready" submission="opened"/>' + _get("opened", UP, "/data/opened")
          + _get("ask", UP, "/data/told") + _get("missing", list(FETCHED)[1], "/data/missing"),
)  # fmt: skip


# -- a project's own data: places, groups, products, programs, stock and a report ------------------------------

PROJECT = {
    "locations": """<locations><location type="district" id="l1" district_id="l1"><name>North</name></location>
        <location type="village" id="l2" district_id="l1"><name>Oakham</name></location>
        <location type="village" id="l3" district_id="l1"><name>Pinewood</name></location></locations>""",
    "user-groups": '<groups><group id="g1"><name>Outreach team</name></group></groups>',
    "commtrack:products": """<products><product id="p1"><name>Vitamin A</name><code>vita</code><program_id>v1</program_id></product>
        <product id="p2"><name>Zinc</name><code>zinc</code><program_id>v1</program_id></product></products>""",
    "commtrack:programs": '<programs><program id="v1"><name>Vitamins</name></program></programs>',
    "commcare-reports:stores": '<rows><row index="0"><name>Store A</name></row><row index="1"><name>Store B</name></row></rows>',
    "ledgerdb": """<ledgerdb><ledger entity-id="store-a"><section section-id="stock"><entry id="p1">12</entry><entry id="p2">5</entry>
        </section></ledger><ledger entity-id="store-b"><section section-id="stock"><entry id="p1">0</entry><entry id="p2">40</entry>
        </section></ledger></ledgerdb>""",
}
#: What Web Apps shows for a choice whose label isn't its value in capitals.
LABELS = {"store-a": "Store A", "store-b": "Store B", "vita": "Vitamin A", "zinc": "Zinc"}
_PRODUCT = "instance('commtrack:products')/products/product"
_STOCK = "instance('ledgerdb')/ledgerdb/ledger[@entity-id = /data/store]/section[@section-id = 'stock']/entry"
feature(
    "project", "The project's data", "<store/><product/><here/><villages/><groups/><program/><level/><out/><stores/>",
    f"""/data/store | xsd:string | required="true()"
        /data/product | xsd:string | required="true()" constraint="{_STOCK}[@id = {_PRODUCT}[code = /data/product]/@id] &gt; 0" jr:constraintMsg="The store has none left."
        /data/here | | calculate="instance('locations')/locations/location[@id = {SESSION}/user/data/commcare_location_id]/name"
        /data/villages | | calculate="join(', ', instance('locations')/locations/location[@type = 'village']/name)"
        /data/groups | | calculate="join(', ', instance('groups')/groups/group/name)"
        /data/program | | calculate="instance('commtrack:programs')/programs/program[@id = {_PRODUCT}[code = /data/product]/program_id]/name"
        /data/level | xsd:int | calculate="{_STOCK}[@id = {_PRODUCT}[code = /data/product]/@id]"
        /data/out | xsd:int | calculate="count({_STOCK}[. = 0])"
        /data/stores | | calculate="join(', ', instance('commcare-reports:stores')/rows/row/name)" """,
    f"""<select1 ref="/data/store"><label>/data/store</label><itemset nodeset="{DB}[@case_type = 'store'][@status = 'open']">"""
    '<label ref="case_name"/><value ref="@case_id"/></itemset></select1>'
    f'<select1 ref="/data/product"><label>/data/product</label><itemset nodeset="{_PRODUCT}"><label ref="name"/>'
    '<value ref="code"/></itemset></select1>',
    [({"store": "store-a", "product": "zinc"}, "/data/store=store-a /data/product=zinc"),
     ({"store": "store-b", "product": "zinc"}, "/data/store=store-b /data/product=zinc")],
    [({"store": "store-b", "product": "vita"}, "product"), ({"store": "store-c", "product": "zinc"}, "store"),
     ({"store": "store-a", "product": "iron"}, "product")],
    instances="".join(f'<instance id="{"groups" if k == "user-groups" else k}" '
                      f'src="jr://{"instance" if k == "ledgerdb" else "fixture"}/{k}"/>' for k in PROJECT),
)  # fmt: skip


# -- a day of outreach: visits, and the people met at each -----------------------------------------------------

day, day_binds = case_block(
    "/data", "outreach_day", "concat(/data/clinic_name, ' ', /data/day)",
    {"clinic": "/data/clinic", "clinic_name": "/data/clinic_name", "day": "/data/day", "people": "/data/people",
     "doses": "/data/doses"})  # fmt: skip
seen, seen_binds = case_block(
    "/data/person", "outreach_person", "../../../name",
    {"age": "../../../age", "vaccines": "../../../vaccines", "photo_name": "../../../photo"},
    parent=("outreach_day", "/data/case/@case_id"))  # fmt: skip
feature(
    "outreach", "Record outreach day",
    f'<clinic/><day/><person jr:template=""><name/><age/><vaccines/><photo/><doses/>{seen}</person>'
    f"<clinic_name/><people/><doses/>{day}",
    f"""/data/clinic | xsd:string | required="true()"
        /data/day | xsd:date | required="true()" constraint=". &lt;= today()" jr:constraintMsg="The day can't be in the future."
        /data/person/name | xsd:string | required="true()"
        /data/person/age | xsd:int | required="true()" constraint=". &gt;= 0 and . &lt;= 120" jr:constraintMsg="Enter an age from 0 to 120."
        /data/person/vaccines | | required="true()" constraint="not(selected(., 'hpv')) or ../age &gt;= 9" jr:constraintMsg="HPV is for people aged 9 and over."
        /data/person/photo | binary |
        /data/person/doses | xsd:int | calculate="count-selected(../vaccines)"
        /data/clinic_name | | calculate="instance('clinic')/clinic_list/clinic[id = /data/clinic]/name"
        /data/people | xsd:int | calculate="count(/data/person)"
        /data/doses | xsd:int | calculate="sum(/data/person/doses)"
        {day_binds}{seen_binds}""",
    '<select1 ref="/data/clinic"><label>/data/clinic</label><itemset nodeset="instance(\'clinic\')/clinic_list/clinic">'
    '<label ref="name"/><value ref="id"/></itemset></select1>' + ask("/data/day")
    + rep("/data/person", ask("/data/person/name"), ask("/data/person/age"),
          ask("/data/person/vaccines", "select", "bcg opv mmr hpv"), upload("/data/person/photo", "image/*")),
    [
        ({"clinic": "c1", "day": "2026-12-01", "person": [
            {"name": "Ada", "age": 11, "vaccines": ["opv", "hpv"], "photo": sent("house.png")},
            {"name": "Ben", "age": 0, "vaccines": ["bcg"]}]},
         "/data/clinic=c1 /data/day=2026-12-01 +/data/person /data/person[1]/name=Ada /data/person[1]/age=11 "
         "/data/person[1]/vaccines=opv,hpv /data/person[1]/photo=@house.png +/data/person /data/person[2]/name=Ben "
         "/data/person[2]/age=0 /data/person[2]/vaccines=bcg"),
        ({"clinic": "c4", "day": "2026-12-01", "person": []}, "/data/clinic=c4 /data/day=2026-12-01"),
    ],
    [
        ({"clinic": "c9", "day": "2026-12-01"}, "clinic"),
        ({"clinic": "c1", "day": "2099-01-01"}, "day"),
        ({"clinic": "c1", "day": "2026-12-01", "person": [{"name": "Ada", "age": 4, "vaccines": ["hpv"]}]}, "person[0].vaccines"),
        ({"clinic": "c1", "day": "2026-12-01", "person": [{"name": "Ada", "age": 4, "vaccines": []}]}, "person[0].vaccines"),
        ({"clinic": "c1", "day": "2026-12-01", "person": [{"name": "Ada", "age": 130, "vaccines": ["opv"]}]}, "person[0].age"),
        ({"clinic": "c1", "day": "2026-12-01", "person": [{"name": "Ada", "age": 4, "vaccines": ["opv"], "photo": sent("letter.pdf")}]},
         "person[0].photo"),
    ],
    instances='<instance id="clinic" src="jr://fixture/item-list:clinic"/>',
)  # fmt: skip


def files_in(answers):
    """The names of the files some answers refer to."""
    if isinstance(answers, dict):
        return {answers["file"]} if set(answers) == {"file"} else set().union(*map(files_in, answers.values()), set())
    return set().union(*map(files_in, answers), set()) if isinstance(answers, list) else set()


# -- what a person chooses before the form opens --------------------------------------------------------------

#: The app's menus. A menu with a case type opens its forms on a case; the rest is how HQ's app builder says
#: what its case list does.
MENUS = {
    "Surveys": {"case_type": ""},
    "Households": {"case_type": "household"},
    "Members": {"case_type": "person", "parent": "Households"},
    "Several members": {"case_type": "person", "several": True},
    "Find a member": {"case_type": "person", "search": {}},
    "Search first": {
        "case_type": "person",
        "search": {"inline_search": True, "auto_launch": True, "instance_name": ""},
    },
    # shown only while a rule holds: the menu, or the form once its case is chosen
    "Larger households": {"case_type": "household", "form_filter": "#case/members > 2"},
    "Before any household": {
        "case_type": "",
        "menu_filter": "count(instance('casedb')/casedb/case[@case_type = 'household']) = 0",
    },
}
SEARCH_FIELDS = [{"name": "case_name", "label": {"en": "Name"}}]
CHOSEN = f"{DB}[@case_id = {SESSION}/data/case_id]"
OK = '/data/ok | xsd:string | required="true()"'

feature(
    "member", "One member of a household", "<ok/><member/><house/><same/>",
    f"""{OK}
        /data/member | | calculate="{CHOSEN}/case_name"
        /data/house | | calculate="{DB}[@case_id = {SESSION}/data/parent_id]/case_name"
        /data/same | | calculate="{CHOSEN}/index/parent = {SESSION}/data/parent_id" """,
    ask("/data/ok"), [], [], menu="Members",
)  # fmt: skip
feature(
    "several", "Several members at once", "<ok/><ids/><count/><names/>",
    f"""{OK}
        /data/ids | | calculate="join(' ', instance('selected_cases')/results/value)"
        /data/count | xsd:int | calculate="count(instance('selected_cases')/results/value)"
        /data/names | | calculate="sort(join(' ', {DB}[selected(/data/ids, @case_id)]/case_name))" """,
    ask("/data/ok"), [], [], menu="Several members",
    instances='<instance id="selected_cases" src="jr://instance/selected-entities/selected_cases"/>',
)  # fmt: skip
feature(
    "found", "A member found by searching", "<ok/><who/><owner/>",
    f"""{OK}
        /data/who | | calculate="{CHOSEN}/case_name"
        /data/owner | | calculate="{CHOSEN}/@owner_id" """,
    ask("/data/ok"), [], [], menu="Find a member",
)  # fmt: skip
feature(
    "inline", "A member, with the search kept", "<ok/><who/><result/><typed/>",
    f"""{OK}
        /data/who | | calculate="{CHOSEN}/case_name"
        /data/result | | calculate="instance('results:inline')/results/case[@case_id = {SESSION}/data/case_id]/case_name"
        /data/typed | | calculate="instance('search-input:results:inline')/input/field[@name = 'case_name']" """,
    ask("/data/ok"), [], [], menu="Search first",
    instances='<instance id="results:inline" src="jr://instance/remote/results:inline"/>'
              '<instance id="search-input:results:inline" src="jr://instance/search-input/results:inline"/>',
)  # fmt: skip

# -- when the app shows a form, and what day it is there -----------------------------------------------------

feature("larger", "A larger household", "<ok/><house/>", f"""{OK}
        /data/house | | calculate="{CHOSEN}/case_name" """, ask("/data/ok"), [], [], menu="Larger households")  # fmt: skip
feature("before", "The first household", "<ok/>", OK, ask("/data/ok"), [], [], menu="Before any household")
feature(  # run where the date isn't UTC's (form_features.py)
    "today", "The day here", "<ok/><day/><same/><hour/>",
    f"""{OK}
        /data/day | xsd:date | calculate="today()"
        /data/same | | calculate="format-date(now(), '%Y-%m-%d') = string(/data/day)"
        /data/hour | | calculate="format-date(now(), '%H')" """,
    ask("/data/ok"), [({"ok": "yes"}, "/data/ok=yes")], [],
)  # fmt: skip
