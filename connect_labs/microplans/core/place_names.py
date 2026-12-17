"""Finding admin areas by the names people use. Pure: no database, no network.

`PlaceIndex` holds one country's areas at every level it can be picked by, each
with its parent, and answers the three questions a place picker asks:

* `search` -- one box for every level: "gwale", "gwale kano", "mmc";
* `tree` -- the regions, each with its districts, for a checklist;
* `match_text` -- a list someone pasted ("Borno: MMC, Jere; Kano (all LGAs)").

Matching a pasted list never guesses. A line is a match only when a place has that
name (or a known other name, `place_aliases`); a near miss is offered as a
suggestion nobody has accepted, a name several places share is a choice to make,
and text that names no place is returned as such. The person confirms all of it.

`place_index.country_index` builds an index from the boundary resolver.
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from connect_labs.microplans.core.place_aliases import ALIASES, COUNTRY_ALIASES, Alias

#: Words that say what kind of place it is, not which one: "Kano State" is Kano.
_KIND_WORDS = frozenset(
    "state states region regions province provinces district districts county counties lga lgas local government "
    "area areas council municipality municipal metropolitan metropolis metro city town ward wards sub subcounty "
    "commune communes department departement the of in".split()
)
#: How the directory's Google Form had people rate each place: answers, not places.
_ACCESS_WORDS = frozenset(
    "easy easily moderate moderately hard difficult all access accessible accessibility "
    "to reach level high medium low "
    "very fairly mixed na nil none yes no".split()
)
_QUANTIFIERS = re.compile(
    r"^(?:(?:all|entire|whole|parts?|some|several|selected|most|various)\s+)+(?:(?:of|in|the|lgas?|districts?|states?|"
    r"regions?|counties|wards?|areas?)\s+)*"
)
#: Labels from the form's own wording ("Country - India, State - Bihar").
_LABELS = frozenset(
    "country countries state states region regions district districts lga lgas province provinces".split()
)
_DASHES = "-\u2013\u2014"
#: The same for inside a regex set, where a bare dash would be a range.
_DASH = r"\-\u2013\u2014"
#: What separates names. A full stop does only after a whole word: "Gulu. Nigeria", not "St. Louis".
_TOKEN = re.compile(
    rf"(?<=\w{{4}})\.(?=\s)|[ ]+[{_DASH}]+[ ]*|[{_DASH}]+[ ]+|[\n;|•·,/&()\[\]:\t_]|\s+(?:and|et|as well as)\s+",
    re.IGNORECASE,
)
_LEADING_MARK = re.compile(rf"^[ \t]*(?:\(?\d{{1,3}}[.)][ \t]+|[*>{_DASH}•·]+[ \t]*)+", re.MULTILINE)

MAX_TEXT = 6000
MAX_PHRASES = 250
MAX_COUNTRIES = 5
SEARCH_LIMIT = 20
CLOSE_ENOUGH = 0.84
CLOSE_INSIDE = 0.74
SEPARATOR = " › "


def norm(text) -> str:
    """Lower case, no accents, no punctuation, single spaces."""
    text = unicodedata.normalize("NFKD", str(text or ""))
    text = "".join(c for c in text if not unicodedata.combining(c)).casefold()
    text = re.sub(r"['’‘`ʼ]", "", text)
    return re.sub(r"[\W_]+", " ", text).strip()


def core(text) -> str:
    """`norm` without the words for the kind of place; unchanged if nothing else is left."""
    whole = norm(text)
    return " ".join(w for w in whole.split() if w not in _KIND_WORDS) or whole


def _group_name(text) -> str:
    """`norm` for a local name, without the words people add to one: "the North East region"."""
    words = norm(text).split()
    while len(words) > 1 and words[0] == "the":
        words.pop(0)
    while len(words) > 1 and words[-1] in {"region", "regions", "subregion", "sub", "zone", "states", "state"}:
        words.pop()
    return "".join(words)  # "West Nile" and "Westnile", "North East" and "Northeast"


@dataclass
class Place:
    key: str
    name: str
    level: int
    source: str
    country: str
    region: str = ""
    ref: dict = field(default_factory=dict)
    parent: str = ""  # the key of the area one level up, when known
    parent_name: str = ""  # what the source says, for a place whose parent is not known
    other_names: tuple[str, ...] = ()

    def descriptor(self) -> dict:
        """What the picker selects and sends back (`service_areas.normalise`)."""
        return {
            "key": self.key,
            "name": self.name,
            "level": self.level,
            "source": self.source,
            "country": self.country,
            "region": self.region,
            "parent_name": self.parent_name,
            "ref": self.ref,
        }


def country_place(alpha3: str, alpha2: str, name: str) -> Place:
    """A whole country, with the identity the map gives it (area_picker.js countryDesc)."""
    key = f"country:{alpha3}"
    return Place(
        key=key,
        name=name,
        level=0,
        source="overture",
        country=alpha3,
        ref={"boundary_id": key, "alpha2": alpha2, "subtype": "country"},
    )


class Countries:
    """The countries, by every name they go by."""

    def __init__(self, rows: Iterable[dict]):
        self.by_iso = {r["alpha3"]: r for r in rows}
        self.by_name: dict[str, str] = {}
        for iso3, row in self.by_iso.items():
            self.by_name[norm(row["name"])] = iso3
        for name, iso3 in COUNTRY_ALIASES.items():
            if iso3 in self.by_iso:
                self.by_name.setdefault(name, iso3)

    def name(self, iso3: str) -> str:
        row = self.by_iso.get(iso3)
        return row["name"] if row else iso3

    def find(self, text: str) -> str | None:
        return self.by_name.get(norm(text))

    def place(self, iso3: str) -> Place | None:
        row = self.by_iso.get(iso3)
        return country_place(row["alpha3"], row["alpha2"], row["name"]) if row else None

    def search(self, q: str) -> list[Place]:
        q = norm(q)
        if not q:
            return []
        starts = {iso3 for name, iso3 in self.by_name.items() if name.startswith(q)}
        if len(q) == 3 and q.upper() in self.by_iso:
            starts.add(q.upper())
        return [self.place(iso3) for iso3 in sorted(starts, key=self.name)]


class PlaceIndex:
    """One country's areas, findable by name."""

    def __init__(
        self, country: str, country_name: str, places: Iterable[Place], aliases: Iterable[Alias] | None = None
    ):
        self.country = country
        self.country_name = country_name
        self.places: dict[str, Place] = {p.key: p for p in places}
        self.children: dict[str, list[Place]] = defaultdict(list)
        self._by_norm: dict[str, list[Place]] = defaultdict(list)
        self._by_core: dict[str, list[Place]] = defaultdict(list)
        self._norms: dict[str, tuple[str, ...]] = {}
        for p in self.places.values():
            if p.parent not in self.places:
                p.parent = ""
            if p.parent:
                self.children[p.parent].append(p)
            names = tuple(dict.fromkeys(n for n in (norm(p.name), *map(norm, p.other_names)) if n))
            self._norms[p.key] = names
            for n in names:
                self._by_norm[n].append(p)
            for c in dict.fromkeys(core(n) for n in names):
                self._by_core[c].append(p)
        for p in self.places.values():
            chain = self.ancestors(p)
            if chain:
                p.parent_name = SEPARATOR.join(a.name for a in reversed(chain))
        self.aliases: list[tuple[Alias, list[Place]]] = []
        for alias in ALIASES.get(country, ()) if aliases is None else aliases:
            members = [m for m in (self._member(alias, names) for names in alias.members) if m is not None]
            if members:
                self.aliases.append((alias, members))

    # -- structure ---------------------------------------------------------------

    def ancestors(self, place: Place) -> list[Place]:
        """The areas above it, nearest first."""
        out, at = [], self.places.get(place.parent)
        while at is not None and at not in out:
            out.append(at)
            at = self.places.get(at.parent)
        return out

    def inside(self, place: Place, other: Place) -> bool:
        """Whether `place` is somewhere beneath `other`."""
        if other.level == 0:
            return place.level > 0 and place.country == other.country
        return any(a.key == other.key for a in self.ancestors(place))

    def _member(self, alias: Alias, names: tuple[str, ...]) -> Place | None:
        for name in names:
            found = [p for p in self._named(name) if p.level == alias.level]
            if alias.within:
                within = core(alias.within)
                # A source with no parent for the area still has it by name; only a KNOWN other parent rules it out.
                found = [p for p in found if not self.ancestors(p) or within == core(self.ancestors(p)[-1].name)]
            if found:
                return found[0]
        return None

    def _named(self, text: str) -> list[Place]:
        """Places with this name: the exact name when one has it, else the name without its kind ("Kano State")."""
        return self._by_norm.get(norm(text)) or self._by_core.get(core(text)) or []

    def path(self, place: Place) -> str:
        """Where it is, largest first: "Uganda > Western Region"."""
        return SEPARATOR.join(p for p in (self.country_name, place.parent_name) if p)

    def describe(self, place: Place, also: str = "") -> dict:
        return {**place.descriptor(), "path": self.path(place), "also": also}

    def tree(self) -> dict:
        """The regions, each with its districts; districts whose region is not known come back apart."""

        def by_name(places):
            return sorted(places, key=lambda p: norm(p.name))

        regions = by_name(p for p in self.places.values() if p.level == 1)
        loose = by_name(p for p in self.places.values() if p.level == 2 and not p.parent)
        return {
            "regions": [
                {
                    **p.descriptor(),
                    "children": [c.descriptor() for c in by_name(self.children.get(p.key, ())) if c.level == 2],
                }
                for p in regions
            ],
            "loose": [p.descriptor() for p in loose],
        }

    # -- the search box ----------------------------------------------------------

    def search(self, q: str, limit: int = SEARCH_LIMIT) -> list[dict]:
        """Areas at every level whose name the words typed match, the likeliest first.

        Every word must be in the area's name or in the names above it, and at least
        one in its own name, so "gwale kano" finds Gwale and "kano" does not list
        every ward in Kano.
        """
        q = norm(q)
        words = [w for w in q.split() if w]
        if not words or len(q) < 2:
            return []
        out = []
        for alias, members in self.aliases:
            single = len(alias.members) == 1
            # "kan" is Kano typed halfway, not the start of "Kano Municipal Council".
            partly = len(q) >= 3 and not (single and any(n.startswith(q) for n in self._norms[members[0].key]))
            hit = next((n for n in alias.names if norm(n) == q or (partly and norm(n).startswith(q))), None)
            if hit is None:
                continue
            if single:
                out.append(self.describe(members[0], also=hit))
            else:
                out.append(self._group(alias, members))
        seen = {row["key"] for row in out if not row.get("group")}
        ranked = []
        country_words = norm(self.country_name).split()
        for p in self.places.values():
            if p.key in seen:
                continue
            best = None
            for name in self._norms[p.key]:
                if name == q:
                    rank = 0
                elif core(name) == core(q):
                    rank = 1
                elif name.startswith(q):
                    rank = 2
                elif any(w.startswith(q) for w in name.split()):
                    rank = 3
                elif len(q) >= 3 and q in name:
                    rank = 4
                elif len(words) > 1 and self._words_match(words, name, p, country_words):
                    rank = 1
                else:
                    continue
                best = rank if best is None else min(best, rank)
            if best is not None:
                ranked.append((best, p.level, norm(p.name), p.key, p))
        ranked.sort(key=lambda r: r[:4])
        out += [self.describe(r[-1]) for r in ranked[: max(0, limit - len(out))]]
        return out[:limit]

    def _words_match(self, words, name, place, country_words) -> bool:
        own = name.split()
        above = norm(place.parent_name).split() + country_words
        in_name = [w for w in words if any(o.startswith(w) for o in own)]
        rest = [w for w in words if w not in in_name and w not in _KIND_WORDS]
        return bool(in_name) and all(any(a.startswith(w) for a in above) for w in rest)

    def _group(self, alias: Alias, members: list[Place]) -> dict:
        return {
            "group": True,
            "key": f"group:{self.country}:{norm(alias.names[0])}",
            "name": alias.names[0],
            "country": self.country,
            "path": self.country_name,
            "also": "",
            "places": [self.describe(m) for m in members],
        }

    # -- a pasted list -----------------------------------------------------------

    def exact(self, phrase: str) -> tuple[list[Place], list[Place], Alias | None]:
        """(places with exactly this name, members of a group of this name, the alias that matched)."""
        for variant in self._variants(phrase):
            whole = norm(variant)
            for alias, members in self.aliases:
                if any(_group_name(n) == _group_name(variant) for n in alias.names):
                    # A real place of the name wins over a group ("Niger" the state, not a nickname).
                    if len(alias.members) > 1 and self._by_norm.get(whole):
                        continue
                    return ([], members, alias) if len(alias.members) > 1 else (members, [], alias)
            found = self._named(variant)
            if found:
                return found, [], None
        return [], [], None

    def _variants(self, phrase: str) -> list[str]:
        """The phrase, then without "parts of ...", then without the country's own name ("Western Uganda")."""
        whole = norm(phrase)
        trimmed = _QUANTIFIERS.sub("", whole + " ").strip()
        out = [whole, trimmed]
        home = norm(self.country_name)
        for v in (whole, trimmed):
            if home and f" {home} " in f" {v} ":
                out.append(f" {v} ".replace(f" {home} ", " ").strip())
        # "Bama LGA of Borno State"
        out.append(re.split(r" (?:of|in) ", whole)[0])
        return [v for v in dict.fromkeys(out) if v]

    def close(self, phrase: str, under: Iterable[Place] = ()) -> list[Place]:
        """Places whose names are nearly this, best first: suggestions, never matches.

        Looked for first inside what the name was written under, where a looser likeness is
        still likely right ("Kubumgu" in Northern Region), then across regions and districts.
        """
        want = core(_QUANTIFIERS.sub("", norm(phrase) + " ").strip())
        if len(want) < 4:
            return []
        for heads, cutoff in ((list(under), CLOSE_INSIDE), ([], CLOSE_ENOUGH)):
            names: dict[str, list[Place]] = defaultdict(list)
            for p in self.places.values():
                if any(self.inside(p, h) for h in heads) if heads else p.level <= 2:
                    names[core(p.name)].append(p)
            # "Mubi" for Mubi North and Mubi South; "Kampala slums" for Kampala.
            part = [n for n in names if n.startswith(want + " ") or (len(n) >= 4 and want.startswith(n + " "))]
            hits = part or difflib.get_close_matches(want, list(names), n=3, cutoff=cutoff)
            if hits:
                return sorted((p for h in hits for p in names[h]), key=lambda p: (p.level, hits.index(core(p.name))))[
                    :4
                ]
        return []


# -- reading a pasted list ---------------------------------------------------------


@dataclass
class Phrase:
    text: str
    #: The phrases it was written under, nearest first: "MMC" is under Borno, then Nigeria, in "Nigeria - Borno - MMC".
    under: list[int] = field(default_factory=list)
    line: int = 0


def phrases(text: str) -> list[Phrase]:
    """The names in a pasted list, each with what it was written under.

    A name before a colon, a dash or an opening bracket heads what follows: to the
    end of the line for the first two, to the closing bracket for the third. People
    write chains ("Borno - MMC - Jere - Konduga"), so every earlier name on the line
    is kept, and `_read` decides which of them a place is really in. Ratings ("easy",
    "hard to reach") are dropped: they rate a place, they do not name one.
    """
    text = str(text or "")[:MAX_TEXT].replace("\r\n", "\n").replace("\r", "\n")
    text = _LEADING_MARK.sub("", text)
    out: list[Phrase] = []
    heads: list[int] = []  # this line's headings, nearest first
    brackets: list[int] = []
    last: int | None = None
    waiting = False  # a heading with a colon that nothing has followed yet: its list may start on the next line
    listing = False  # reading such a list
    at = line = 0

    def add(raw: str) -> None:
        nonlocal last, waiting
        cleaned = raw.strip(" .\"'“”*?!" + _DASHES)
        words = norm(cleaned).split()
        if not words or (len(words) == 1 and words[0] in _LABELS):
            return
        waiting = False
        if all(w in _ACCESS_WORDS for w in words):
            return
        while len(words) > 1 and words[-1] in {"easy", "moderate", "hard", "difficult", "all"}:
            cleaned = cleaned.rsplit(None, 1)[0].rstrip(" " + _DASHES)
            words.pop()
        if len(out) >= MAX_PHRASES:
            return
        out.append(Phrase(cleaned, list(dict.fromkeys([*reversed(brackets), *heads])), line))
        last = len(out) - 1

    for m in _TOKEN.finditer(text):
        mark = m.group(0)
        add(text[at : m.start()])
        at = m.end()
        sign = mark.strip()
        if mark == "\n" or sign == ";":
            blank = not text[at:].split("\n", 1)[0].strip()
            listing = mark == "\n" and (waiting or listing) and not blank
            if not listing:
                heads = []
            brackets, last, line = [], None, line + 1
        elif sign in {"(", "["}:
            if last is not None:
                brackets.append(last)
        elif sign in {")", "]"}:
            if brackets:
                # What follows the bracket stands beside the name before it, not beneath it.
                last = brackets.pop()
        elif sign == ":" or (sign and set(sign) <= set(_DASHES)):
            if last is not None and last not in heads:
                if listing:  # a new heading ends the list under the old one
                    heads, listing = [], False
                heads.insert(0, last)
            waiting = sign == ":"
    add(text[at:])
    return out


def _open_up(text: str, countries: Countries, index, home: str) -> str:
    """Space out the dashes people write tight, where they separate names.

    "Uganda-Kampala" and "Nigeria-Kano-Kano Municipal" are lists; "Igbo-Eze South" and
    "Madi-Okollo" are names. So a hyphenated run is split only where its pieces are places
    and the whole is not. A country written straight before a place ("Nigeria Kano") is
    set apart too.
    """
    text = _LEADING_MARK.sub("", str(text or "")[:MAX_TEXT].replace("\r\n", "\n").replace("\r", "\n"))

    def lead(line: str) -> str:
        words = re.split(rf"([\s{_DASH},:]+)", line.strip(), maxsplit=12)
        for n in range(min(len(words), 11), 0, -2):
            iso3 = countries.find("".join(words[:n]))
            rest = "".join(words[n + 1 :])
            if not iso3 or not norm(rest):
                continue
            if words[n].strip(" \t") == "" and norm(rest).split()[0] in _KIND_WORDS:
                return line  # "Niger State" is a state
            if home and iso3 != home and words[n].strip() == "":
                return line
            sep = words[n] if set(words[n].strip()) - set(_DASHES) else " - "
            return "".join(words[:n]) + sep + rest
        return line

    lines = [lead(line) for line in text.split("\n")]
    isos = [home] if home else []
    for p in phrases("\n".join(lines)):
        iso3 = countries.find(p.text)
        if iso3 and iso3 not in isos:
            isos.append(iso3)
    known = [ix for iso3 in isos if (ix := index(iso3)) is not None]

    def is_name(piece: str) -> bool:
        return bool(countries.find(piece)) or any(any(ix.exact(piece)[:2]) for ix in known)

    def split(m: re.Match) -> str:
        whole = m.group(0)
        pieces = re.split(rf"[{_DASH}]", whole)
        if len(pieces) < 2 or any(not p.strip() for p in pieces) or is_name(whole):
            return whole
        out, i, any_known = [], 0, False
        while i < len(pieces):
            for j in range(len(pieces), i, -1):
                piece = "-".join(pieces[i:j])
                if is_name(piece) or j == i + 1:
                    any_known = any_known or is_name(piece)
                    out.append(piece)
                    i = j
                    break
        return " - ".join(out) if any_known else whole

    # A run is words joined by tight dashes, with the spaces inside its names ("Enugu-Enugu East").
    run = re.compile(
        rf"[^\n;|,/&()\[\]:\t{_DASH}]*[^\s;|,/&()\[\]:{_DASH}]"
        rf"(?:[{_DASH}][^\s;|,/&()\[\]:{_DASH}][^\n;|,/&()\[\]:\t{_DASH}]*)+"
    )
    return "\n".join(run.sub(split, line) for line in lines)


def match_text(
    text: str,
    *,
    countries: Countries,
    load: Callable[[str], PlaceIndex | None],
    country: str = "",
    also: Iterable[str] = (),
) -> dict:
    """Read a pasted list: what each name is, for a person to confirm.

    ``country`` is the one in view. ``also`` are others the person has said they work in:
    a name that is no place in ``country``, or in those the list names, is looked for there.

    ``{"items": [...], "needs_country": bool}``. Each item has the ``text`` it came
    from, its ``places`` (or a group's), whether it should start ``ticked``, a
    ``note``, whether it was only the ``heading`` of places that were read, and a ``status``:

    * ``match``  one place (or one named group) has this name;
    * ``choose`` several places share it: the person says which;
    * ``close``  nothing has it; these are near (a spelling), not ticked;
    * ``none``   no place: the text is shown back.
    """
    indexes: dict[str, PlaceIndex] = {}

    def index(iso3: str) -> PlaceIndex | None:
        if iso3 not in indexes and len(indexes) < MAX_COUNTRIES:
            got = load(iso3)
            if got is not None:
                indexes[iso3] = got
        return indexes.get(iso3)

    home = index(country) if country else None
    also = [iso3 for iso3 in dict.fromkeys(also) if iso3 and iso3 != country]
    found = phrases(_open_up(text, countries, index, country))
    # Which phrases name a country. One that is also a place in the country already chosen is that place:
    # "Niger" with Nigeria chosen (or named before it) is Niger State.
    named: dict[int, str] = {}
    for i, p in enumerate(found):
        iso3 = countries.find(p.text)
        if not iso3 or (home is not None and iso3 != country and home.exact(p.text)[0]):
            continue
        before = [named[j] for j in sorted(named)] + (also if iso3 not in also else [])
        if any(b != iso3 and (ix := index(b)) is not None and ix.exact(p.text)[0] for b in before):
            continue
        named[i] = iso3
    order = list(dict.fromkeys(([country] if country else []) + list(named.values())))
    items: list[dict] = []
    picked: dict[int, list[tuple[PlaceIndex | None, Place]]] = {}  # phrase -> the places it was read as
    open_choices: dict[int, tuple[PlaceIndex, list[Place]]] = {}  # phrase -> the places that share its name

    for i, p in enumerate(found):
        if i in named:
            place = countries.place(named[i])
            picked[i] = [(None, place)]
            # Beside other text a country says where that is, even when the text was not recognised: never take
            # "Ghana - Tamalle" to mean all of Ghana.
            alone = not any(q.line == p.line and countries.find(q.text) is None for q in found)
            note = "" if alone else "Tick this only if you work in the whole country."
            items.append(_item(p.text, "match", [{**place.descriptor(), "path": "", "also": ""}], alone, note))
            continue
        heads = [pl for j in p.under for _, pl in picked.get(j, ())]
        isos = list(dict.fromkeys([pl.country for pl in heads] + order))
        item = _read(p.text, i, heads, [ix for iso3 in isos if (ix := index(iso3))], picked, open_choices)
        # Not under a heading, read or not: what it was written under says where it is.
        if item["status"] in ("close", "none") and not p.under:
            more = [ix for iso3 in also if iso3 not in isos and (ix := index(iso3))]
            other = _read_each(p.text, i, more, picked, open_choices)
            if other["status"] in ("match", "choose") or item["status"] == "none":
                item = other
        items.append(item)

    _settle_choices(items, picked, open_choices, [p.line for p in found])
    _untick_wider(items, picked, indexes)
    return {
        "items": _merge(items),
        "needs_country": not order and not also and any(it["status"] == "none" for it in items),
    }


def _item(text, status, places, ticked, note="", group="") -> dict:
    return {
        "text": text,
        "status": status,
        "places": places,
        "ticked": ticked,
        "note": note,
        "group": group,
        "heading": False,
    }


def _under(ix: PlaceIndex, places: list[Place], heads: list[Place]) -> list[Place]:
    """Which of these places fit what the name was written under. [] when none does."""
    for head in heads:
        inside = [p for p in places if ix.inside(p, head)]
        if inside and head.level > 0:
            return inside
    # "Gwale (Kano)": the bracket says where the name before it is.
    around = [p for p in places if any(ix.inside(h, p) for h in heads)]
    if around:
        return around
    narrow = [h.level for h in heads if h.level > 0]
    # "Abia - Lagos", "MMC - Jere": names beside each other, not one under the other.
    return [p for p in places if not narrow or p.level <= min(narrow)]


def _read(text, i, heads, indexes, picked, open_choices) -> dict:
    elsewhere: dict | None = None
    for ix in indexes:
        mine = [h for h in heads if h.country == ix.country]
        places, members, alias = ix.exact(text)
        if members:
            picked[i] = [(ix, m) for m in members]
            return _item(text, "match", [ix.describe(m) for m in members], True, group=alias.names[0])
        if not places:
            continue
        fits = _under(ix, places, mine)
        if not fits:
            # Written under somewhere it is not in: say so rather than take it.
            if elsewhere is None:
                where = next(h.name for h in mine if h.level > 0)
                elsewhere = _item(text, "close", [ix.describe(p) for p in places[:4]], False, f"Not in {where}.")
            continue
        level = min(p.level for p in fits)
        best = [p for p in fits if p.level == level]
        if len(best) == 1:
            picked[i] = [(ix, best[0])]
            also = text if alias is not None else ""
            return _item(text, "match", [ix.describe(best[0], also=also)], True)
        open_choices[i] = (ix, best)
        return _item(
            text,
            "choose",
            [ix.describe(p) for p in best[:8]],
            False,
            "More than one place has this name. Choose yours.",
        )
    if elsewhere is not None:
        return elsewhere
    for ix in indexes:
        near = ix.close(text, [h for h in heads if h.country == ix.country and h.level > 0])
        if near:
            return _item(text, "close", [ix.describe(p) for p in near], False, "Did you mean this?")
    return _item(text, "none", [], False)


def _read_each(text, i, indexes, picked, open_choices) -> dict:
    """`_read` in countries that are all as likely: a name more than one of them has is a choice."""
    found = [_read(text, i, [], [ix], picked, open_choices) for ix in indexes]
    found = [item for item in found if item["status"] in ("match", "choose")]
    if not found:
        return _read(text, i, [], indexes, picked, open_choices)
    if len(found) == 1:
        return found[0]
    picked.pop(i, None)
    open_choices.pop(i, None)
    each = max(1, 8 // len(found))
    places = [p for item in found for p in item["places"][:each]]
    return _item(text, "choose", places, False, "More than one place has this name. Choose yours.")


def _settle_choices(items, picked, open_choices, lines) -> None:
    """A shared name is settled when one of its places, and only one, is inside another place on the same line.

    "Obi, Benue State" says which Obi. Benue on some other line does not."""
    for i, (ix, options) in open_choices.items():
        others = [
            pl for j, pairs in picked.items() if j != i and lines[j] == lines[i] for _, pl in pairs if pl.level > 0
        ]
        fits = [p for p in options if any(ix.inside(p, o) for o in others)]
        if len(fits) == 1:
            picked[i] = [(ix, fits[0])]
            items[i] = _item(items[i]["text"], "match", [ix.describe(fits[0])], True)


def _untick_wider(items, picked, indexes) -> None:
    """A place listed along with places inside it was the heading, or said twice: leave it out unless asked.

    Keeping both would save only the wider one (`service_areas.normalise` drops what is inside another pick), and
    the person took the trouble to be specific."""
    flat = [(i, pl) for i, pairs in picked.items() for _, pl in pairs]
    for i, pairs in picked.items():
        if len(pairs) != 1:
            continue
        wide = pairs[0][1]
        if (
            any(
                j != i and pl.level > wide.level and pl.country in indexes and indexes[pl.country].inside(pl, wide)
                for j, pl in flat
            )
            and items[i]["ticked"]
        ):
            items[i]["ticked"] = False
            items[i]["note"] = "You also listed places inside it, so those are ticked instead."
            items[i]["heading"] = True
    ticked = {p["country"] for it in items if it["ticked"] for p in it["places"]}
    for it in items:
        if not it["ticked"] and it["status"] == "match" and it["places"][0]["country"] in ticked:
            it["heading"] = it["heading"] or it["places"][0]["level"] == 0


def _merge(items: list[dict]) -> list[dict]:
    """One row per place or text, however often it was written."""
    seen, out = set(), []
    for it in items:
        what = (it["status"], tuple(p["key"] for p in it["places"]) or norm(it["text"]))
        if what in seen:
            continue
        seen.add(what)
        out.append(it)
    return out
