"""Whole forms run in commcare-core and in form.py. Each: the form, the answers as a screen sends them, and
the same steps as Web Apps would take them: ``/data/x=5`` answers, ``+/data/r`` adds an entry, ``-/data/r[2]``
deletes one."""

HEAD = ('<h:html xmlns:h="http://www.w3.org/1999/xhtml" xmlns="http://www.w3.org/2002/xforms" '
        'xmlns:xsd="http://www.w3.org/2001/XMLSchema" xmlns:jr="http://openrosa.org/javarosa"><h:head><h:title>t</h:title>'
        '<model><instance><data xmlns="http://t/f" name="t">')  # fmt: skip
CASE = 'xmlns="http://commcarehq.org/case/transaction/v2"'


def form(data, binds="", body="", actions="", instances="", itext=""):
    """`binds`: one per line, ``path | type | attributes``."""
    rows = []
    for line in filter(None, map(str.strip, binds.splitlines())):
        path, kind, rest = ([*map(str.strip, line.split("|", 2)), "", ""])[:3]
        rows.append(f'<bind nodeset="{path}"' + (f' type="{kind}"' if kind else "") + f" {rest}/>")
    itext = f'<itext><translation lang="en" default="">{itext}</translation></itext>' if itext else ""
    return (f"{HEAD}{data}</data></instance>{instances}{''.join(rows)}{actions}{itext}</model></h:head>"
            f"<h:body>{body}</h:body></h:html>")  # fmt: skip


def ask(path, control="input", choices="", extra=""):
    items = "".join(f"<item><label>{c.upper()}</label><value>{c}</value></item>" for c in choices.split())
    return f'<{control} ref="{path}"><label>{path}</label>{items}{extra}</{control}>'


def rep(path, *questions, extra=""):
    return f'<group ref="{path}"><label>{path}</label><repeat nodeset="{path}" {extra}>{"".join(questions)}</repeat></group>'


SCENARIOS = {}


def scenario(name, xml, *runs, tz="UTC", instances=None):
    for i, (answers, steps) in enumerate(runs):
        SCENARIOS[f"{name} {i + 1}" if len(runs) > 1 else name] = {
            "form": xml, "answers": answers, "steps": steps.split(), "tz": tz, "instances": instances or {}}  # fmt: skip


# -- repeats --------------------------------------------------------------------------------------

VISITS = form(
    '<total/><n/><visits jr:template=""><day/><weight>2.5</weight><double/><note>x</note></visits><last/>',
    """/data/total | xsd:decimal | calculate="sum(/data/visits/weight)"
       /data/n | xsd:int | calculate="count(/data/visits)"
       /data/visits/day | xsd:date | required="true()"
       /data/visits/weight | xsd:decimal | constraint=". &gt; 0"
       /data/visits/double | | calculate="../weight * 2"
       /data/visits/note | | relevant="/data/visits/weight &gt; 5"
       /data/last | | calculate="/data/visits[position() = count(/data/visits)]/day" """,
    rep("/data/visits", ask("/data/visits/day"), ask("/data/visits/weight"), ask("/data/visits/note")),
)
scenario("repeat", VISITS,
    ({"visits": [{"day": "2026-01-02", "weight": 3}, {"day": "2026-01-03", "weight": 7.5, "note": "big"}]},
     "+/data/visits /data/visits[1]/day=2026-01-02 /data/visits[1]/weight=3 +/data/visits "
     "/data/visits[2]/day=2026-01-03 /data/visits[2]/weight=7.5 /data/visits[2]/note=big"),
    ({"visits": []}, ""),
    ({}, ""),
    ({"visits": [{"day": "2026-01-02"}]}, "+/data/visits /data/visits[1]/day=2026-01-02"),
)  # fmt: skip

FIRST = form(
    '<k kind="old"><name>first</name><age/></k><count/>',
    '/data/k/age | xsd:int |\n/data/count | | calculate="count(/data/k)"',
    rep("/data/k", ask("/data/k/name"), ask("/data/k/age")),
)
scenario("repeat with a first entry", FIRST,
    ({}, ""),
    ({"k": []}, "-/data/k[1]"),
    ({"k": [{"name": "A", "age": 3}, {"age": 4}]},
     "/data/k[1]/name=A /data/k[1]/age=3 +/data/k /data/k[2]/age=4"),
)  # fmt: skip

NESTED = form(
    '<house jr:template=""><street/><person jr:template=""><name/><age/><label/></person><people/><oldest/></house><everyone/>'
    "<houses/>",
    """/data/house/person/age | xsd:int |
       /data/house/person/label | | calculate="concat(../../street, '/', ../name, '/', position(..), '/', position(../..))"
       /data/house/people | | calculate="count(../person)"
       /data/house/oldest | | calculate="max(/data/house/person/age)"
       /data/everyone | | calculate="count(/data/house/person)"
       /data/houses | | calculate="join(',', /data/house/street)" """,
    rep("/data/house", ask("/data/house/street"),
        rep("/data/house/person", ask("/data/house/person/name"), ask("/data/house/person/age"))),
)  # fmt: skip
scenario("nested repeat", NESTED,
    ({"house": [{"street": "Elm", "person": [{"name": "A", "age": 30}, {"name": "B", "age": 40}]},
                {"street": "Oak"}, {"street": "Ash", "person": [{"name": "C"}]}]},
     "+/data/house /data/house[1]/street=Elm +/data/house[1]/person /data/house[1]/person[1]/name=A "
     "/data/house[1]/person[1]/age=30 +/data/house[1]/person /data/house[1]/person[2]/name=B "
     "/data/house[1]/person[2]/age=40 +/data/house /data/house[2]/street=Oak +/data/house /data/house[3]/street=Ash "
     "+/data/house[3]/person /data/house[3]/person[1]/name=C"),
    ({"house": [{"person": []}]}, "+/data/house"),
)  # fmt: skip

NESTED_FIRST = form(
    "<a><x>1</x><b><y>2</y></b></a><n/>",
    '/data/n | | calculate="count(/data/a/b)"',
    rep("/data/a", ask("/data/a/x"), rep("/data/a/b", ask("/data/a/b/y"))),
)
scenario("nested repeat with first entries", NESTED_FIRST,
    ({}, ""),
    ({"a": [{"x": 5, "b": [{"y": 6}, {"y": 7}]}, {"b": [{"y": 8}]}, {}]},
     "/data/a[1]/x=5 /data/a[1]/b[1]/y=6 +/data/a[1]/b /data/a[1]/b[2]/y=7 +/data/a +/data/a[2]/b /data/a[2]/b[1]/y=8 "
     "+/data/a"),
)  # fmt: skip

COUNTED = form(
    '<many/><kid jr:template=""><name/><at/></kid><names/>',
    """/data/many | xsd:int | constraint=". &lt; 10"
       /data/kid/at | | calculate="position(..) + 1"
       /data/names | | calculate="join('+', /data/kid/name)" """,
    ask("/data/many") + rep("/data/kid", ask("/data/kid/name"), extra='jr:count="/data/many"'),
)
scenario("counted repeat", COUNTED,
    ({"many": 3, "kid": [{"name": "A"}, {"name": "B"}, {"name": "C"}]},
     "/data/many=3 /data/kid[1]/name=A /data/kid[2]/name=B /data/kid[3]/name=C"),
    ({"many": 2, "kid": [{"name": "A"}]}, "/data/many=2 /data/kid[2]/name= /data/kid[1]/name=A"),
    ({"many": 0}, "/data/many=0"),
    ({}, ""),
)  # fmt: skip

COUNTED_INSIDE = form(
    '<fixed>2</fixed><g jr:template=""><n/><i jr:template=""><v/></i></g>',
    "/data/fixed | xsd:int |\n/data/g/n | xsd:int |",
    rep("/data/g", ask("/data/g/n"), rep("/data/g/i", ask("/data/g/i/v"), extra='jr:count="/data/g/n"'),
        extra='jr:count="/data/fixed"'),
)  # fmt: skip
scenario("counted repeat inside a counted repeat", COUNTED_INSIDE,
    ({"g": [{"n": 1, "i": [{"v": "a"}]}, {"n": 2, "i": [{"v": "b"}, {"v": "c"}]}]},
     "/data/g[1]/n=1 /data/g[1]/i[1]/v=a /data/g[2]/n=2 /data/g[2]/i[1]/v=b /data/g[2]/i[2]/v=c"),
)  # fmt: skip

FIXED = form(
    "<slot><when>am</when><done/></slot><slot><when>pm</when><done/></slot>",
    '/data/slot/when | | readonly="true()"',
    rep("/data/slot", ask("/data/slot/when"), ask("/data/slot/done", "select1", "yes no"), extra='jr:noAddRemove=""'),
)
scenario("fixed repeat", FIXED,
    ({"slot": [{"done": "yes"}, {"done": "no"}]}, "/data/slot[1]/done=yes /data/slot[2]/done=no"),
)  # fmt: skip

ITERATION = form(
    '<ids>b2 a1</ids><kids ids="" count="" current_index=""><item id="" index="" jr:template=""><name/><seen/>'
    f'<case {CASE} case_id="" user_id="u"><update><seen/></update></case></item></kids><done/>',
    """/data/kids/@current_index | | calculate="count(/data/kids/item)"
       /data/kids/item/name | | calculate="instance('kids')/kids/kid[@id = current()/../@id]/name"
       /data/kids/item/seen | | required="true()"
       /data/kids/item/case/@case_id | | calculate="/data/kids/item/@id"
       /data/kids/item/case/update/seen | | calculate="/data/kids/item/seen" relevant="count(/data/kids/item/seen) &gt; 0"
       /data/done | | calculate="count(/data/kids/item[seen = 'yes'])" """,
    rep("/data/kids/item", ask("/data/kids/item/seen", "select1", "yes no"), extra='jr:count="/data/kids/@count"'),
    actions="""<setvalue event="xforms-ready" ref="/data/kids/@ids" value="join(' ', instance('kids')/kids/kid[@age &lt; 5]/@id)"/>
<setvalue event="xforms-ready" ref="/data/kids/@count" value="count-selected(/data/kids/@ids)"/>
<setvalue event="jr-insert" ref="/data/kids/item/@index" value="int(/data/kids/@current_index)"/>
<setvalue event="jr-insert" ref="/data/kids/item/@id" value="selected-at(/data/kids/@ids, ../@index)"/>""",
    instances='<instance id="kids"><kids><kid id="a1" age="3"><name>Ann</name></kid><kid id="z9" age="7"><name>Zed</name></kid>'
    '<kid id="b2" age="2"><name>Bob</name></kid></kids></instance>',
)
scenario("model iteration", ITERATION,
    ({"kids": [{"@id": "b2", "seen": "no"}, {"@id": "a1", "seen": "yes"}]},
     "/data/kids/item[1]/seen=yes /data/kids/item[2]/seen=no"),
)  # fmt: skip

CASES = form(
    f'<child jr:template=""><name/><sex/><close_it/><case {CASE} case_id="" date_modified="2026-01-01" user_id="u">'
    '<create><case_name/><owner_id>u</owner_id><case_type/></create><update><sex/><order/></update>'
    '<index><parent case_type="mother"/></index><close/></case></child>',
    """/data/child/case/create/case_name | | calculate="/data/child/name"
       /data/child/case/create/case_type | | calculate="'child'"
       /data/child/case/update/sex | | calculate="/data/child/sex" relevant="count(/data/child/sex) &gt; 0"
       /data/child/case/update/order | | calculate="position(..)"
       /data/child/case/index/parent | | calculate="'mother-1'"
       /data/child/case/close | | relevant="/data/child/close_it = 'yes'"
       /data/child/sex | | relevant="../name != 'skip'" """,
    rep("/data/child", ask("/data/child/name"), ask("/data/child/sex", "select1", "m f"),
        ask("/data/child/close_it", "select1", "yes no")),
    actions='<setvalue event="jr-insert" ref="/data/child/case/@case_id" value="uuid()"/>',
)  # fmt: skip
scenario("case blocks in a repeat", CASES,
    ({"child": [{"name": "A", "sex": "m"}, {"name": "skip", "close_it": "yes"}]},
     "+/data/child /data/child[1]/name=A /data/child[1]/sex=m +/data/child /data/child[2]/name=skip "
     "/data/child[2]/close_it=yes"),
    ({"child": []}, ""),
)  # fmt: skip

CONDITIONAL = form(
    '<any/><kid jr:template=""><name/><g><old/><why/></g></kid><n/>',
    """/data/kid | | relevant="/data/any = 'yes'"
       /data/kid/g | | relevant="../name = 'B'"
       /data/n | | calculate="count(/data/kid)" """,
    ask("/data/any", "select1", "yes no")
    + rep("/data/kid", ask("/data/kid/name"),
          f'<group ref="/data/kid/g">{ask("/data/kid/g/old")}{ask("/data/kid/g/why")}</group>'),
)  # fmt: skip
scenario("repeat asked only sometimes", CONDITIONAL,
    ({"any": "yes", "kid": [{"name": "A"}, {"name": "B", "why": "so"}]},
     "/data/any=yes +/data/kid /data/kid[1]/name=A +/data/kid /data/kid[2]/name=B /data/kid[2]/g/why=so"),
    ({"any": "no"}, "/data/any=no"),
    ({"any": "no", "kid": []}, "/data/any=no"),
)  # fmt: skip

NEIGHBOURS = form(
    '<r jr:template=""><v/><prev/><first/><run/></r>',
    """/data/r/v | xsd:int |
       /data/r/prev | | calculate="/data/r[position() = position(current()/..)]/v"
       /data/r/first | | calculate="/data/r[1]/v"
       /data/r/run | | calculate="sum(/data/r[position() &lt;= position(current()/..) + 1]/v)" """,
    rep("/data/r", ask("/data/r/v")),
)
scenario("entries that read each other", NEIGHBOURS,
    ({"r": [{"v": 1}, {"v": 2}, {"v": 4}]},
     "+/data/r /data/r[1]/v=1 +/data/r /data/r[2]/v=2 +/data/r /data/r[3]/v=4"),
)  # fmt: skip

# -- questions and types --------------------------------------------------------------------------

SELECTS = form(
    "<signs>cough</signs><other/><n/><first/><names/>",
    """/data/other | | relevant="selected(/data/signs, 'other')" required="true()"
       /data/n | | calculate="count-selected(/data/signs)"
       /data/first | | calculate="if(count-selected(/data/signs) > 0, selected-at(/data/signs, 0), '')"
       /data/names | | calculate="jr:choice-name('fever', '/data/signs')" """,
    ask("/data/signs", "select", "fever cough other") + ask("/data/other"),
)
scenario("multi-select", SELECTS,
    ({"signs": ["fever", "other"], "other": "rash"}, "/data/signs=fever~other /data/other=rash"),
    ({"signs": []}, "/data/signs="),
    ({}, ""),
)  # fmt: skip

TYPES = ["string", "int", "long", "decimal", "date", "dateTime", "time", "geopoint", "barcode", "gYear"]
TYPED = form(
    "".join(f"<{t}/>" for t in TYPES) + "<seen/>",
    "\n".join(f"/data/{t} | {'' if t in ('geopoint', 'barcode') else 'xsd:'}{t} |" for t in TYPES)
    + '\n/data/seen | | calculate="concat('
    + ", '|', ".join(f"/data/{t}" for t in TYPES)
    + ')"',
    "".join(ask(f"/data/{t}") for t in TYPES),
)
TYPED_ANSWERS = {"string": "a b", "int": 5, "long": 30000000000, "decimal": 2.50, "date": "2026-02-03",
                 "dateTime": "2026-02-03T04:05", "time": "14:30", "geopoint": "1.5 -2.25 10.129", "barcode": "0012",
                 "gYear": "2026"}  # fmt: skip
TYPED_STEPS = " ".join(f"/data/{k}={v}".replace(" ", "~") for k, v in TYPED_ANSWERS.items())
scenario("every type answered", TYPED, (TYPED_ANSWERS, TYPED_STEPS))
scenario("every type answered, in India", TYPED, (TYPED_ANSWERS, TYPED_STEPS), tz="Asia/Kolkata")

GIVEN = ["'abc'", "'12'", "12", "12.5", "true()", "date('2026-02-03')", "number('x')", "''", "'10:20:30'", "30000000000",
         "1 div 0", "-0.4", "false()", "1000000000000000000000", "0.1 + 0.2"]  # fmt: skip
KINDS = [
    "",
    "xsd:string",
    "xsd:int",
    "xsd:long",
    "xsd:decimal",
    "xsd:date",
    "xsd:dateTime",
    "xsd:time",
    "geopoint",
    "xsd:gYear",
]
COMPUTED = form(
    "".join(f"<c{i}_{j}/>" for i in range(len(KINDS)) for j in range(len(GIVEN))),
    "\n".join(f'/data/c{i}_{j} | {k} | calculate="{e}"' for i, k in enumerate(KINDS) for j, e in enumerate(GIVEN)),
)
scenario("every type calculated", COMPUTED, ({}, ""))
scenario("every type calculated, in India", COMPUTED, ({}, ""), tz="Asia/Kolkata")

STARTS = form(
    "<i>012</i><f>1e3</f><d>2026-2-3</d><t>10:20</t><g>1.5 2.5</g><s> pad </s><r><v>7</v></r><sum/>",
    """/data/i | xsd:int |
       /data/f | xsd:float |
       /data/d | date |
       /data/t | xsd:time |
       /data/g | geopoint |
       /data/r/v | xsd:integer |
       /data/sum | | calculate="/data/i + /data/f + /data/r/v" """,
    ask("/data/i"),
)
scenario("starting values", STARTS, ({}, ""), ({"i": 4}, "/data/i=4"))

# -- actions ----------------------------------------------------------------------------------------

ACTIONS = form(
    '<a/><b>keep</b><c/><d/><n>0</n><r jr:template=""><x/><y/><z/></r><w id="1"><v/></w><w id="2"><v/></w><e at=""/>',
    """/data/c | xsd:int | id="see"
       /data/n | xsd:int |
       /data/r/z | | calculate="concat(../y, '!')" """,
    ask("/data/a", extra='<setvalue event="xforms-value-changed" ref="/data/n" value="/data/n + 1"/>'
        '<setvalue event="xforms-value-changed" ref="/data/d">said</setvalue>')
    + rep("/data/r", ask("/data/r/x")),
    actions="""<setvalue event="xforms-ready" ref="/data/b" value="concat(/data/b, '-', 'more')"/>
<setvalue event="xforms-ready" bind="see" value="12.7"/>
<setvalue event="xforms-ready" ref="/data/w[@id = '2']/v" value="'two'"/>
<setvalue event="jr-insert" ref="/data/r/y" value="count(/data/r)"/>
<setvalue event="xforms-revalidate" ref="/data/e/@at" value="concat('end', /data/n)"/>""",
)  # fmt: skip
scenario("actions", ACTIONS,
    ({"a": "hi", "r": [{"x": 1}, {}]}, "/data/a=hi +/data/r /data/r[1]/x=1 +/data/r"),
    ({}, ""),
)  # fmt: skip

SHARED = form(
    '<one/><two/><r jr:template=""><id/><same/></r>',
    """/data/one | | calculate="uuid()"
       /data/two | | calculate="uuid()"
       /data/r/id | | calculate="string-length(/data/one)"
       /data/r/same | | calculate="string-length(/data/one)" """,
    rep("/data/r", ask("/data/r/id")),
)
scenario("one expression on two nodes", SHARED, ({}, ""), ({"r": [{}, {}]}, "+/data/r +/data/r"))

# -- where things are ---------------------------------------------------------------------------------

RELATIVE = form(
    "<a/><mother><name/><age/></mother><baby><name/><age/><twin><name/></twin></baby><sum/>",
    """a | | id="a"
       ./mother/age | xsd:int | id="mage"
       baby/age | xsd:int |
       /data/baby/twin/name | | calculate="concat(../../name, ' 2')" readonly="true()"
       sum | | calculate="/data/mother/age + /data/baby/age" """,  # core never reruns a relative one here
    '<input bind="a"><label>a</label></input><group ref="mother"><input ref="name"><label>n</label></input>'
    '<input bind="mage"><label>x</label></input></group><group ref="baby"><input ref="./name"><label>n</label></input>'
    '<input ref="age"><label>x</label></input><group><input ref="twin/name"><label>t</label></input></group></group>',
)
scenario("relative paths and repeated names", RELATIVE,
    ({"a": 1, "mother/name": "M", "mother/age": 30, "/data/baby/name": "B", "baby/age": 1},
     "/data/a=1 /data/mother/name=M /data/mother/age=30 /data/baby/name=B /data/baby/age=1"),
)  # fmt: skip

HIDDEN = form(
    '<q/><g><a>1</a><b/><h><c>3</c></h></g><seen/><x m="1" n=""/><never>9</never>',
    """/data/g | | relevant="/data/q = 'yes'"
       /data/g/b | | calculate="/data/g/a + 1"
       /data/g/h | | relevant="/data/g/b &gt; 1"
       /data/seen | | calculate="concat(count(/data/g/h/c), '-', /data/g/h/c, '-', count(/data/g), '-', /data/x/@m)"
       /data/x/@m | | relevant="/data/q != 'yes'"
       /data/x/@n | xsd:date | calculate="date('2026-03-04')"
       /data/never | | relevant="false()" """,
    ask("/data/q", "select1", "yes no") + f'<group ref="/data/g">{ask("/data/g/a")}</group>' + ask("/data/never"),
)
scenario(
    "relevance", HIDDEN, ({}, ""), ({"q": "yes"}, "/data/q=yes"), ({"q": "yes", "a": 5}, "/data/q=yes /data/g/a=5")
)

EDITED = form(
    "<a>1</a><b/><c/>",
    '/data/b | xsd:int | calculate="/data/a * 10"\n/data/c | | calculate="/data/b + 1"',
    ask("/data/a") + ask("/data/b"),
)
scenario("a calculated question answered over", EDITED,
    ({"b": 7}, "/data/b=7"), ({"a": 2, "b": 7}, "/data/a=2 /data/b=7"), ({"a": 2}, "/data/a=2"),
)  # fmt: skip

STARS = form(
    "<g><a>1</a><b>2</b></g><sum/><n/>",
    '/data/sum | | calculate="sum(/data/g/*)"\n/data/n | | calculate="count(/data/*)"',
    ask("/data/g/a"),
)
scenario("any child", STARS, ({}, ""))

OTHER = form(
    "<pin/><ok/><note/>",
    '/data/ok | | required="true()"',
    ask("/data/pin", "secret")
    + ask("/data/ok", "trigger")
    + '<trigger ref="/data/note" appearance="minimal"><label>x</label></trigger>',
)
scenario("secret and trigger", OTHER, ({"pin": "1234", "ok": True}, "/data/pin=1234 /data/ok=OK"))

# -- choices from data --------------------------------------------------------------------------------

PLACES = (
    '<instance id="places"><places><p id="k1" in="ke"><name>Kisumu</name><rank>2</rank></p><p id="k2" in="ke"><name>Embu</name>'
    '<rank>1</rank></p><p id="u1" in="ug"><name>Gulu</name><rank>1</rank></p></places></instance>'
)


def itemset(nodes, label="name", value="@id", more=""):
    return f'<itemset nodeset="{nodes}"><label ref="{label}"/><value ref="{value}"/>{more}</itemset>'


CHOICES = form(
    '<country/><town/><towns/><kid jr:template=""><name/><town/></kid><fav/>',
    "",
    ask("/data/country", "select1", "ke ug")
    + ask("/data/town", "select1", extra=itemset("instance('places')/places/p[@in = /data/country]", more='<sort ref="rank"/>'))
    + ask("/data/towns", "select", extra=itemset("instance('places')/places/p", "jr:itext(@id)"))
    + rep("/data/kid", ask("/data/kid/name"),
          ask("/data/kid/town", "select1", extra=itemset("instance('places')/places/p[@in = current()/../../country]")))
    + ask("/data/fav", "select1", extra=itemset("/data/kid[name != '']", "name", "name")),
    instances=PLACES,
    itext='<text id="k1"><value>K one</value></text>',
)  # fmt: skip
scenario("choices from data", CHOICES,
    ({"country": "ke", "town": "k2", "towns": ["k1", "u1"], "kid": [{"name": "A", "town": "k1"}, {"name": "B"}], "fav": "B"},
     "/data/country=ke /data/town=k2 /data/towns=k1~u1 +/data/kid /data/kid[1]/name=A /data/kid[1]/town=k1 "
     "+/data/kid /data/kid[2]/name=B /data/fav=B"),
    ({"country": "ug", "town": "u1"}, "/data/country=ug /data/town=u1"),
)  # fmt: skip

COPIED = form(
    '<shelf><item id="k1"><name>One</name><rank>1</rank></item><item id="u1"><name>Two</name><rank>2</rank></item></shelf>'
    '<picked><item id="new"><name/><rank/></item></picked><n/>',
    '/data/n | | calculate="count(/data/picked/item)"',
    ask("/data/picked", "select", extra='<itemset nodeset="/data/shelf/item"><label ref="name"/><value ref="rank"/><copy ref="."/>'
        '</itemset>'),
)  # fmt: skip
scenario(
    "chosen items copied into the form",
    COPIED,
    ({"picked": ["2", "1"]}, "/data/picked=2~1"),
    ({"picked": ["1", "2"]}, "/data/picked=1~2"),
    ({"picked": ["2"]}, "/data/picked=1 /data/picked=2"),
    ({}, ""),
)

# -- values a web address answers ---------------------------------------------------------------------

FETCHED = form(
    "<name/><born/><asked><who/><empty/><year/></asked><told/><seven/><twice/><none>as it was</none><start/>",
    """/data/born | xsd:date |
       /data/asked/who | | calculate="upper-case(/data/name)"
       /data/asked/year | xsd:int | calculate="format-date(/data/born, '%Y')"
       /data/seven | xsd:int |
       /data/twice | | calculate="/data/seven * 2" """,
    ask("/data/name") + ask("/data/born", extra='<send event="xforms-value-changed" submission="ask"/>'
        '<send event="xforms-value-changed" submission="seven"/><send event="xforms-value-changed" submission="none"/>'),
    '<send event="xforms-ready" submission="start"/>'
    '<submission id="ask" resource="http://t/echo" method="get" replace="text" mode="synchronous" targetref="/data/told" ref="/data/asked"/>'
    '<submission id="seven" resource="http://t/seven" method="get" replace="text" mode="synchronous" targetref="/data/seven"/>'
    '<submission id="none" resource="http://t/none" method="get" replace="text" mode="synchronous" targetref="/data/none"/>'
    '<submission id="start" resource="http://t/echo" method="get" replace="text" mode="synchronous" targetref="/data/start"/>',
)  # fmt: skip
scenario(
    "a value from a web address",
    FETCHED,
    ({"name": "Ada", "born": "2020-02-03"}, "/data/name=Ada /data/born=2020-02-03"),
    ({"name": "Ada"}, "/data/name=Ada"),
)

# -- unusual, but commcare-core runs it ---------------------------------------------------------------

LINES = '<r id="a"><v/><w/><n/></r><r id="b"><v/><w/><n/></r><x/>'
SOME = form(LINES,
    """/data/r[@id = 'a']/v | xsd:int | required="true()" constraint=". &gt; 1"
       /data/r[@id = 'b']/w | | calculate="concat(../v, '!')"
       /data/r[v = 'hide']/n | | relevant="false()"
       /data/x | | calculate="count(/data/r[w != ''])" """,
    rep("/data/r[@id = 'a']", ask("/data/r/v"), ask("/data/r/n")))  # fmt: skip
scenario("binds and a repeat with a filter", SOME,
    ({"r": [{"v": 5, "n": "1"}, {"v": "word"}]}, "/data/r[1]/v=5 /data/r[1]/n=1 /data/r[2]/v=word"),
    ({"r": [{"v": 5}, {"v": "hide"}]}, "/data/r[1]/v=5 /data/r[2]/v=hide"),
)  # fmt: skip

TWICE = form('<how/><g1><none/></g1><g2><none/></g2><r jr:template=""><v/><w/></r><y/><n/>',
    """/data/g1 | | relevant="/data/how != 'b'"
       /data/g2 | | relevant="/data/how = 'b'"
       /data/n | | calculate="count(/data/r)" """,
    ask("/data/how")
    + '<group ref="/data/g1">' + rep("/data/r", ask("/data/r/v")) + ask("/data/y", "select1", "p q") + "</group>"
    + '<group ref="/data/g2">' + rep("/data/r", ask("/data/r/w")) + ask("/data/y") + "</group>")  # fmt: skip
scenario("one place shown in two ways", TWICE,
    ({"how": "a", "r": [{"v": "1"}, {"v": "2"}], "y": "q"},
     "/data/how=a +/data/r /data/r[1]/v=1 +/data/r /data/r[2]/v=2 /data/y=q"),
    ({"how": "b", "r": [{"w": "1"}], "y": "words"}, "/data/how=b +/data/r /data/r[1]/w=1 /data/y=words"),
)  # fmt: skip
scenario("copied choices without a value", COPIED.replace('<value ref="rank"/>', ""), ({}, ""))

# What the form builder writes for "Android App Callout", and for a location taken in the background.
PHONE = form("<read/><note/><where/>", """/data/read | xsd:int | constraint=". &lt; 50"
       /data/where | xsd:string |""",
    ask("/data/read").replace("<input ", '<input appearance="intent:read" ') + ask("/data/note"),
    '<orx:pollsensor xmlns:orx="http://openrosa.org/xforms" event="xforms-ready" ref="/data/where"/>',
).replace("</h:head>", """<odkx:intent xmlns:odkx="http://opendatakit.org/xforms" id="read" class="org.example.READ">
       <extra key="who" ref="/data/note"/><response key="odk_intent_data" ref="/data/read"/></odkx:intent></h:head>""")  # fmt: skip
scenario(
    "another app's answer and a background location", PHONE, ({"read": 7, "note": "n"}, "/data/read=7 /data/note=n")
)

# -- forms commcare-core itself can't open: the ones the contract may refuse ----------------------------------

_R = '<r id="a"><v/><w/></r><x/>'
_X = ask("/data/x")
_CALL = '<submission id="s" resource="http://t/a" method="get" replace="text" mode="synchronous" targetref="/data/x"/>'
_SEND = ask("/data/x", extra='<send event="xforms-value-changed" submission="s"/>')
BROKEN = {
    "a question whose path has a filter": form(_R, "", ask("/data/r[@id = 'a']/v")),
    "another question inside a repeat": form(_R, "", rep("/data/r", _X, ask("/data/r/w"))),
    "a question about nothing": form("<x/>", "", "<input><label>a</label></input>" + _X),
    "a question about a place that isn't there": form("<x/>", "", ask("/data/zz") + _X),
    "a value set in a place that isn't there": form(
        "<x/>", "", _X, '<setvalue event="xforms-ready" ref="/data/zz" value="1"/>'
    ),
    "an event there isn't": form("<x/>", "", _X, '<setvalue event="xforms-focus" ref="/data/x" value="1"/>'),
    "calculations in a circle": form(
        "<x/><y/>", '/data/x | | calculate="/data/y"\n/data/y | | calculate="/data/x"', _X
    ),
    "data the form doesn't declare": form("<x/>", "/data/x | | calculate=\"instance('zz')/a/b\"", _X),
    "a source of data there isn't": form(
        "<x/>", "/data/x | | calculate=\"instance('f')/a/b\"", _X, "", '<instance id="f" src="jr://file/x.xml"/>'
    ),
    "a bind for nothing": form("<x/>", "", _X).replace("</instance>", '</instance><bind type="int"/>'),
    "a function there isn't": form("<x/>", '/data/x | | calculate="pollsensor2()"', _X),
    "a submission that isn't there": form("<x/>", "", _SEND),
    "a submission that posts": form("<x/>", "", _SEND, _CALL.replace('"get"', '"post"')),
    "a submission that replaces the form": form("<x/>", "", _SEND, _CALL.replace('"text"', '"instance"')),
    "a submission that doesn't wait": form("<x/>", "", _SEND, _CALL.replace('"synchronous"', '"asynchronous"')),
}
