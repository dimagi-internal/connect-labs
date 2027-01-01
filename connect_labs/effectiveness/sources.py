"""The baseline method: which published figures a place's mortality inputs rest on, and how several are combined.

"Baseline inputs" describe a place before Connect arrives. The published sources disagree by more than any judgement
call the team argues about: CHC's under-five diarrhoea deaths in DRC are 157.7 per 100,000 from UN IGME / CA CODE 2024
and 44.9 from IHME GBD 2023, which takes CHC there from 9.9x to 4.8x GiveWell's benchmark. The methods review of
2 Dec 2026 (``baseline-methods-review.md``, approved by Jon the same day) defines what a scenario may choose:

* ``baseline_method`` (``METHODS``): ``newest`` (default: per place, the most recent estimate), ``latest`` (the first
  family asked for), ``average`` (a blend), ``conservative`` or ``projected``;
* ``sources``: source FAMILIES, not releases (``FAMILIES``: ``igme``, ``gbd``, ``givewell``, ``survey``), each pinned
  to one release (``data/alt_sources.json`` ``families``), so a run never mixes GBD releases across countries;
* ``baseline_year``: the year ``projected`` carries rates to, and the year counts are projected to under any method
  (it stands in for the place question's ``target_year`` when that is not set).

The default, ``newest`` (Jon, 3 Dec 2026: "the default should switch to whatever is more recent"), takes for each
place the most recent estimate held for it: the UN estimate (IGME 2024) for a country, where it is newer than GBD
2023, and GBD 2023's own figure for a state or province GBD estimates, where IGME's figure is its 2021 small-area
series (``IGME_AREA_YEAR``). So it moves only those states (``moves_nothing`` is the models' own figures, ``latest``
with ``sources=igme``, which a link still asks for by name). Old links with
``source=`` keep working (``LEGACY``); ``source=average`` now means the geometric blend of IGME and GBD 2023, not the
arithmetic mean of every figure held (which counted WHO GHE, CA CODE's older vintage, as a second vote and took
Nigeria's GBD 2019 figure rather than GBD 2023's).

What the setting moves, as matched sets (review section 5): a set is chosen whole, from one family and one release.

* CHC ``deaths`` (cause-specific rate). When it moves to another family's year, ``rota_gain`` ("coverage gained since
  the death rate's year") is worked out again for that year (rule 2, ``rota_gain_for``).
* MBW ``nmr`` and ``imr``, a pair: the model subtracts them, so they never come from two families (rule 1). A blend
  averages the parts (``nmr`` and post-neonatal ``imr - nmr``) and adds them back.
* Kangaroo Care's risk by place: 4 x the place's NMR on the chosen family, and where the published model sets the
  country (Uganda) the country's own figure, scaled within it by NMR over the country's NMR on the
  same family (``place_risk``, ``kc_reference``), so one family's NMR is never set against another's.

What it does not move, by the review's recommendation: cause and risk SHARES (``rota_share``, ``post_share``,
``neo_share``) stay the models' own GBD-based figures under every method (rule 4: shares may cross families; moving
them to GBD 2023 is one later change); survey COVERAGE (``ors``, ``vas``,
``dw_cov``, ``ebf``) is never projected (the review's back-test, section 4.2) and comes from Labs' newest survey by
default (``labs_inputs``, the ``inputs_from`` key read here beside the method); CHC ``mort659`` stays the UN estimate.

Each method (``resolve``):

* ``latest``: the first family in ``sources`` holding the place, its pinned release.
* ``average``: the geometric mean of each family in ``sources`` holding the place, one vote per family (a lineage:
  GiveWell's Nigeria figure is GBD 2019, so beside GBD 2023 it is dropped as superseded), latest release only, part by
  part of a matched set.
* ``conservative``: per place, the whole family (of ``sources``) that gives the lowest result.
* ``projected``: the ``latest`` figure carried from its own year to ``baseline_year`` on the same family and release's
  own trend (``project``): r = ln(x(t) / x(t0)) / (t - t0), |r| at most ``MAX_RATE`` a year, carried at most
  ``MAX_YEARS`` years. GBD's trend is its own series in the extracts (NMR 2018 and 2023; diarrhoea 2019, 2021, 2023;
  IMR 2023 only, so post-neonatal mortality is held at its latest); IGME's is Labs' indicator series (UNICEF SDMX)
  where held; CA CODE's diarrhoea rate has no series in Labs, so it stays at its latest and says so.

Every resolved figure says how it was made, in the ``baseline.Value.how`` style ("geometric mean of UN IGME 157.7 and
IHME GBD 2023 44.9 = 84.1"). ``spread`` lists each family's figure for a place, so a page can always show the result
under each ("9.9x using the UN estimate; other published estimates give 4.8x to 9.3x").

Pure apart from ``_igme_series`` (Labs' indicator table, read lazily and optional).
"""

from __future__ import annotations

import csv
import json
import math
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path

from connect_labs.effectiveness import engine, labs_inputs, provenance

DATA = Path(__file__).with_name("data") / "alt_sources.json"
GBD_DIR = Path(__file__).with_name("data") / "sources" / "ihme_gbd2023"

METHOD_KEY = "baseline_method"
SOURCES_KEY = "sources"
YEAR_KEY = "baseline_year"
LEGACY_KEY = "source"

METHODS = ("newest", "latest", "average", "conservative", "projected")
DEFAULT_METHOD = "newest"
#: The year of the UN estimate's figure for a state or province: IGME's small-area (subnational) series, levelled to
#: the 2024 national figure but patterned on 2021. ``newest`` compares it with GBD 2023's own figure for the state.
IGME_AREA_YEAR = 2021
FAMILIES = ("igme", "gbd", "givewell", "survey")
DEFAULT_SOURCES = {
    "newest": ("igme", "gbd"),
    "latest": ("igme",),
    "average": ("igme", "gbd"),
    "conservative": ("igme", "gbd"),
    "projected": ("igme",),
}
#: Old ``source=`` links: what each now means (the review, section 6.3).
LEGACY = {
    "default": {},
    "ihme": {METHOD_KEY: "latest", SOURCES_KEY: "gbd"},
    "givewell": {METHOD_KEY: "latest", SOURCES_KEY: "givewell"},
    "average": {METHOD_KEY: "average", SOURCES_KEY: "igme,gbd"},
}
LEGACY_NOTE = (
    "An old link's source=average now means the geometric blend of the UN and IHME GBD 2023 estimates, one vote each; "
    "it used to be the arithmetic mean of every figure Labs held (with WHO GHE as a second vote for the same CA CODE "
    "lineage, and GBD 2019 for Nigeria)."
)

#: Projection caps (review section 4.2).
MAX_RATE = 0.05
MAX_YEARS = 5
TREND_SPAN = 5
#: Families whose figures differ by more than this factor, either way, are flagged (review section 6.4).
DISAGREE = 2.0
BASELINE_YEARS = (2000, 2050)

KC_POST_REF = 13.0


# ---------------------------------------------------------------------------------------------------- data


@lru_cache(maxsize=1)
def registry() -> dict:
    with DATA.open(encoding="utf-8") as f:
        return json.load(f)


def families() -> dict:
    return registry()["families"]


def labels() -> dict:
    """Each family's labels (``label``, ``short``, ``release``)."""
    return families()


@lru_cache(maxsize=None)
def _gbd_csv(rel: str, column: str) -> dict:
    """``{iso3: {"value", "lower", "upper"}}`` from one GBD 2023 extract (names matched to the specs' places)."""
    names = _names()
    out = {}
    with (GBD_DIR / rel).open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            iso = names.get(r["location_name"])
            if not iso:
                continue
            got = {"value": float(r[column])}
            for side in ("lower", "upper"):
                if r.get(f"{column}_{side}"):
                    got[side] = float(r[f"{column}_{side}"])
            out[iso] = got
    return out


@lru_cache(maxsize=1)
def _names() -> dict:
    out = {}
    for m in engine.MODELS:
        for iso in _spec_places(m):
            out[(engine.country(m, iso) or {}).get("name")] = iso
    out.pop(None, None)
    return out


def _spec_places(model: str) -> list[str]:
    return list((engine.spec(model).get("places") or {}).keys())


GBD_FILES = {
    # (model, input): {year: (file, column)}
    ("chc", "deaths"): {
        2019: ("chc/u5_diarrhea_death_rate_2019.csv", "deaths_per_100k"),
        2021: ("chc/u5_diarrhea_death_rate_2021.csv", "deaths_per_100k"),
        2023: ("chc/u5_diarrhea_death_rate_2023.csv", "deaths_per_100k"),
    },
    ("mbw", "nmr"): {
        2018: ("shared/nmr_2018.csv", "nmr_per_1000_both"),
        2023: ("shared/nmr_2023.csv", "nmr_per_1000_both"),
    },
    ("mbw", "imr"): {2023: ("shared/imr_2023.csv", "imr_per_1000_both")},
}
GBD_YEAR = 2023
GBD_CITE = (
    "IHME Global Burden of Disease Study 2023, pulled through the IHME GBD MCP on 2026-12-02 "
    "(data/sources/ihme_gbd2023/{file})."
)


#: GBD's own figures for states and provinces (Nigeria, Kenya, Ethiopia, South Africa, India, Pakistan), the same files
#: as the country extracts under ``subnational/``, one row per GBD unit (``subnational/units.csv``), pulled 2026-12-03.
SUB_DIR = GBD_DIR / "subnational"

#: Admin names that differ between geoBoundaries (Labs' places) and GBD, folded (``_fold``), per country.
UNIT_ALIASES = {
    "NGA": {"federalcapitalterritory": "fctabuja", "abujafederalcapitalterritory": "fctabuja", "fct": "fctabuja"},
    "KEN": {"tharaka": "tharakanithi"},
    "ETH": {
        "snnp": "southernnationsnationalitiesandpeoples",
        "snnpr": "southernnationsnationalitiesandpeoples",
        "southernnationsnationalitiesandpeoplesregion": "southernnationsnationalitiesandpeoples",
        "benshangulgumuz": "benishangulgumuz",
        "beneshangulgumu": "benishangulgumuz",
        "beneshangulgumuz": "benishangulgumuz",
        "hareri": "harari",
        "gambela": "gambella",
        "harer": "harari",
        "southwestethiopiapeoples": "southwest",
    },
    "ZAF": {"nothernCape".lower(): "northerncape", "natal": "kwazulunatal"},
    "IND": {
        "nctofdelhi": "delhi",
        "jammuandkashmir": "jammuandkashmirandladakh",
        "jammukashmir": "jammuandkashmirandladakh",
        "ladakh": "jammuandkashmirandladakh",
        "orissa": "odisha",
        "uttaranchal": "uttarakhand",
        "andamanandnicobar": "otherunionterritories",
        "andamanandnicobarislands": "otherunionterritories",
        "chandigarh": "otherunionterritories",
        "dadraandnagarhaveli": "otherunionterritories",
        "dadraandnagarhavelianddamananddiu": "otherunionterritories",
        "damananddiu": "otherunionterritories",
        "lakshadweep": "otherunionterritories",
        "puducherry": "otherunionterritories",
        "pondicherry": "otherunionterritories",
    },
    "PAK": {
        "azadkashmir": "azadjammuandkashmir",
        "islamabad": "islamabadcapitalterritory",
        "federalcapitalterritory": "islamabadcapitalterritory",
        "northernareas": "gilgitbaltistan",
        "nwfp": "khyberpakhtunkhwa",
        "northwestfrontier": "khyberpakhtunkhwa",
        "federallyadministeredtribalareas": "khyberpakhtunkhwa",
        "fata": "khyberpakhtunkhwa",
    },
}
_UNIT_WORDS = ("state", "region", "province", "county", "regional", "national", "capital", "territory")


def _fold(name: str) -> str:
    import re
    import unicodedata

    n = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    n = n.replace("&", "and")
    return re.sub(r"[^a-z]", "", n)


@lru_cache(maxsize=1)
def _units() -> dict:
    """``{iso3: {folded name: (location_id, GBD name)}}`` from ``subnational/units.csv``."""
    out: dict = {}
    with (SUB_DIR / "units.csv").open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            out.setdefault(r["country_iso3"], {})[_fold(r["location_name"])] = (r["location_id"], r["location_name"])
    return out


def gbd_unit(iso3: str, name: str | None) -> tuple[str, str] | None:
    """The GBD subnational unit a place's name is, ``(location_id, GBD name)``, or None (a country GBD does not split,
    a name it does not know, or a country's own name). Matched on the folded name, then ``UNIT_ALIASES``, then with
    a trailing "state"/"region"/... dropped."""
    units = _units().get((iso3 or "").upper())
    if not units or not name:
        return None
    key = _fold(name)
    key = UNIT_ALIASES.get(iso3.upper(), {}).get(key, key)
    if key in units:
        return units[key]
    for w in _UNIT_WORDS:
        if key.endswith(w) and key[: -len(w)] in units:
            return units[key[: -len(w)]]
    return None


@lru_cache(maxsize=None)
def _gbd_sub_csv(rel: str, column: str) -> dict:
    """``{location_id: {"value", "lower", "upper"}}`` from one subnational GBD 2023 extract (missing file: empty)."""
    path = SUB_DIR / rel
    if not path.exists():
        return {}
    out = {}
    with path.open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if not r.get(column):
                continue
            got = {"value": float(r[column])}
            for side in ("lower", "upper"):
                if r.get(f"{column}_{side}"):
                    got[side] = float(r[f"{column}_{side}"])
            out[r["location_id"]] = got
    return out


# ---------------------------------------------------------------------------------------------------- matched sets

#: The inputs each model's baseline method moves, as one matched set per model; ``parts`` are what a blend averages.
SETS = {
    "chc": {"inputs": ("deaths",), "label": "under-five diarrhoea deaths per 100,000"},
    "mbw": {"inputs": ("nmr", "imr"), "label": "newborn and infant deaths per 1,000 live births"},
    "kc": {"inputs": ("nmr",), "label": "newborn deaths per 1,000 live births (for the risk by place)"},
}


def inputs_for(model: str) -> list[str]:
    """The model inputs (KC: the place-risk measure) the baseline method moves."""
    return list(SETS.get(model, {}).get("inputs", ()))


def _spec_model(model: str) -> str:
    """KC's risk is scaled by the UN estimate of newborn mortality, the figure MBW's spec holds."""
    return "mbw" if model == "kc" else model


def ran_on(model: str, notes) -> dict[str, dict]:
    """The Labs figures a place's set and CHC's ``rota_gain`` ran on beneath the baseline method, by input, from the
    notes ``labs_inputs.apply`` left on it. Empty where the place runs on the published model's; an input a region
    took from its own figure is not in it, since that is built on the published country figure (``baseline``)."""
    keys = {*inputs_for(model), "rota_gain"}
    return {n["input"]: n for n in notes if n.get("input") in keys and not n.get("fallback")}


def _own(model: str, iso3: str, ran: Mapping | None = None) -> dict:
    """The country's inputs before the baseline method moves them: the spec's, with the Labs figures the
    place ran on over them (``ran_on``). A family's figure is applied as a ratio to these, so they must be what it ran.
    """
    iso3 = (iso3 or "").upper()
    m = _spec_model(model)
    spec = {**engine.defaults(m), **((engine.country(m, iso3) or {}).get("inputs") or {})}
    return {**spec, **{k: n["value"] for k, n in (ran or {}).items()}}


def _figure(family: str, model: str, iso3: str, ran: Mapping | None = None) -> dict | None:
    """One family's figures for a model's set in one country: ``{"family", "values", "year", "release", "citation",
    "series", "interval"}``, or None where the family holds none. The UN estimate is the
    figure the place ran on: Labs' own (``ran``, from ``ran_on``), else the published model's."""
    iso3 = (iso3 or "").upper()
    keys = inputs_for(model)
    fam = families()[family]
    if family == "igme":
        place = engine.country(_spec_model(model), iso3)
        if not place or any(k not in (place.get("inputs") or {}) for k in keys):
            return None
        name = "UN IGME / CA CODE" if model == "chc" else "UN IGME"
        if ran and all(k in ran for k in keys):
            year = ran[keys[0]]["year"]
            return {
                "family": "igme",
                "values": {k: ran[k]["value"] for k in keys},
                "year": year,
                # ``newest`` keeps the UN estimate for a country whatever year Labs' copy ends in
                "rank_year": max(year or 0, 2024),
                "release": f"{name} {year}",
                "citation": f"{name} {year}, Labs' own country figure (indicators database)",
                "series": None,
                "interval": None,
            }
        release = f"{name} 2024"
        return {
            "family": "igme",
            "values": {k: place["inputs"][k] for k in keys},
            "year": 2024,
            "release": release,
            "citation": f"{release}, the model's own country figure (connect-cea-models spec)",
            "series": None,
            "interval": None,
        }
    if family == "gbd":
        files = {k: GBD_FILES.get((_spec_model(model), k)) for k in keys}
        if any(f is None for f in files.values()):
            return None
        values, series, interval = {}, {}, {}
        for k, by_year in files.items():
            for year, (rel, col) in by_year.items():
                got = _gbd_csv(rel, col).get(iso3)
                if got is None:
                    continue
                series.setdefault(k, {})[year] = got["value"]
                if year == GBD_YEAR:
                    values[k] = got["value"]
                    if "lower" in got:
                        interval[k] = (got["lower"], got["upper"])
        if set(values) != set(keys):
            return None
        rel = files[keys[0]][GBD_YEAR][0]
        return {
            "family": "gbd",
            "values": values,
            "year": GBD_YEAR,
            "release": fam["release"],
            "citation": GBD_CITE.format(file=rel),
            "series": series,
            "interval": interval or None,
        }
    held = [
        f
        for f in (registry()["inputs"].get(f"{model}.{keys[0]}", {}).get("figures") or {}).get(iso3, [])
        if f["source"] == family
    ]
    if len(keys) != 1 or not held:
        return None
    f = max(held, key=lambda f: f["year"])
    return {
        "family": family,
        "values": {keys[0]: f["value"]},
        "year": f["year"],
        "release": f["release"],
        "citation": f["citation"],
        "series": None,
        "interval": None,
    }


def held(model: str, iso3: str, fams=FAMILIES, ran: Mapping | None = None) -> list[dict]:
    """Each family's figures for a place, in the order asked, where held."""
    return [f for f in (_figure(fam, model, iso3, ran) for fam in fams) if f is not None]


def _area_figure(family: str, model: str, iso3: str, area: dict, ran: Mapping | None = None) -> dict | None:
    """One family's figures for a model's set in ONE AREA (a state or province), or None where it holds none.

    ``area``: ``{"unit": (location_id, GBD name) | None, "name": str, "local": {input: value}}``. The UN estimate's
    area figure is the place's own value as Labs already resolved it (``local``: IGME's subnational pattern levelled
    to the country); GBD's is GBD's own figure for the unit (``subnational/``). Other families hold countries only."""
    keys = inputs_for(model)
    if family == "igme":
        local = area.get("local") or {}
        base = _figure("igme", model, iso3, ran)
        if base is None or any(local.get(k) is None for k in keys):
            return None
        return {
            **base,
            "values": {k: local[k] for k in keys},
            "release": f"{base['release']}, {area.get('name') or 'this area'}",
            "citation": f"{base['citation']}; the area's own figure as Labs resolves it (baseline.Baselines)",
            "area": True,
            # how recent the estimate is (``newest``): IGME's small-area series, not the national release's year
            "data_year": IGME_AREA_YEAR,
        }
    if family == "gbd" and area.get("unit"):
        lid, gname = area["unit"]
        files = {k: GBD_FILES.get((_spec_model(model), k)) for k in keys}
        if any(f is None for f in files.values()):
            return None
        values, series, interval = {}, {}, {}
        for k, by_year in files.items():
            for year, (rel, col) in by_year.items():
                got = _gbd_sub_csv(rel, col).get(lid)
                if got is None:
                    continue
                series.setdefault(k, {})[year] = got["value"]
                if year == GBD_YEAR:
                    values[k] = got["value"]
                    if "lower" in got:
                        interval[k] = (got["lower"], got["upper"])
        if set(values) != set(keys):
            return None
        rel = files[keys[0]][GBD_YEAR][0]
        return {
            "family": "gbd",
            "values": values,
            "year": GBD_YEAR,
            "release": f"{families()['gbd']['release']}, {gname}",
            "citation": GBD_CITE.format(file=f"subnational/{rel}"),
            "series": series,
            "interval": interval or None,
            "area": True,
        }
    return None


# ---------------------------------------------------------------------------------------------------- settings


def _int(v, lo, hi):
    try:
        x = int(float(v))
    except (TypeError, ValueError):
        return None
    return x if lo <= x <= hi else None


def parse_sources(raw) -> tuple[str, ...]:
    """A ``sources`` value (comma list or list) as known families, in order, without repeats."""
    if raw is None:
        return ()
    items = raw if isinstance(raw, list | tuple) else str(raw).split(",")
    out = []
    for s in items:
        s = str(s).strip().lower()
        if s == "ihme":
            s = "gbd"
        if s in FAMILIES and s not in out:
            out.append(s)
    return tuple(out)


def from_params(params: Mapping[str, str]) -> dict[str, str]:
    """The baseline settings a link sets, only where they differ from the default (``newest``, ``sources=igme,gbd``).
    A legacy ``source=`` is read through ``LEGACY`` when the new keys are not given."""
    given = {k: params.get(k) for k in (METHOD_KEY, SOURCES_KEY, YEAR_KEY)}
    legacy = str(params.get(LEGACY_KEY) or "").strip()
    if legacy in LEGACY and not given[METHOD_KEY] and not given[SOURCES_KEY]:
        given.update(LEGACY[legacy])
    method = str(given[METHOD_KEY] or "").strip()
    method = method if method in METHODS else _implied(bool(parse_sources(given[SOURCES_KEY])))
    fams = parse_sources(given[SOURCES_KEY]) or DEFAULT_SOURCES[method]
    year = _int(given[YEAR_KEY], *BASELINE_YEARS)
    out = {}
    if fams != DEFAULT_SOURCES[method]:
        out[SOURCES_KEY] = ",".join(fams)
    if method != _implied(SOURCES_KEY in out):
        out[METHOD_KEY] = method
    if year is not None:
        out[YEAR_KEY] = str(year)
    # where the country coverage inputs come from (``labs_inputs``): the Baseline section's other half
    out.update(labs_inputs.from_params(params))
    return out


def _implied(has_sources: bool) -> str:
    """The method a link means when it names none: ``latest`` when it names sources (``?sources=gbd`` has always meant
    GBD's figure), else the default."""
    return "latest" if has_sources else DEFAULT_METHOD


def method(settings: Mapping[str, str]) -> str:
    return settings.get(METHOD_KEY) or _implied(SOURCES_KEY in settings)


def sources_of(settings: Mapping[str, str]) -> tuple[str, ...]:
    return parse_sources(settings.get(SOURCES_KEY)) or DEFAULT_SOURCES[method(settings)]


def year_of(settings: Mapping[str, str]) -> int | None:
    return _int(settings.get(YEAR_KEY), *BASELINE_YEARS)


#: The models' own baseline: the UN estimate, as each model's spec has it (what ``moves_nothing`` recognises).
MODEL_OWN = {METHOD_KEY: "latest", SOURCES_KEY: "igme"}


def model_label() -> str:
    """The models' own baseline in words, "UN estimate (IGME 2024)": what a changed baseline is shown beside."""
    return label(MODEL_OWN)


def is_default(settings: Mapping[str, str]) -> bool:
    """True at the page's default baseline method (``newest`` on the UN and GBD estimates): nothing to label."""
    return method(settings) == DEFAULT_METHOD and sources_of(settings) == DEFAULT_SOURCES[DEFAULT_METHOD]


def moves_nothing(settings: Mapping[str, str]) -> bool:
    """True when the baseline method moves nothing: the models' own UN estimates (``latest`` on ``igme`` first)."""
    return method(settings) == "latest" and sources_of(settings)[0] == "igme"


def label(settings: Mapping[str, str]) -> str:
    """The page's label for a baseline setting (review section 1 and 6.4)."""
    m, fams = method(settings), sources_of(settings)
    names = [families()[f]["label"] for f in fams]
    if m == "newest":
        return "Most recent estimate per place (" + ", ".join(families()[f]["short"] for f in fams) + ")"
    if m == "latest":
        out = names[0]
        if fams[0] == "givewell":
            out += ", where it has one (otherwise the UN estimate)"
        elif len(fams) > 1:
            out += ", then " + ", then ".join(names[1:]) + " where it has none"
        return out
    if m == "average":
        return "Blend of published estimates (" + ", ".join(families()[f]["short"] for f in fams) + ")"
    if m == "conservative":
        return "Lowest published estimate (conservative: " + ", ".join(families()[f]["short"] for f in fams) + ")"
    year = year_of(settings)
    return names[0] + (f", carried to {year}" if year else " (no year given: not carried)")


def phrase(settings: Mapping[str, str]) -> str:
    """The method as it reads inside a sentence: "9.9x using <phrase>"."""
    m, fams = method(settings), sources_of(settings)
    shorts = ", ".join(families()[f]["short"] for f in fams)
    first = {
        "igme": "the UN estimate (IGME 2024)",
        "gbd": "the IHME estimate (GBD 2023)",
        "givewell": "GiveWell's own figure",
        "survey": "a survey (DHS/MICS)",
    }[fams[0]]
    if m == "newest":
        return f"the most recent estimate for each place ({shorts})"
    if m == "average":
        return f"a blend of published estimates ({shorts})"
    if m == "conservative":
        return f"the lowest published estimate ({shorts})"
    if m == "projected" and year_of(settings):
        return f"{first}, carried to {year_of(settings)}"
    return first


def choices() -> list[dict]:
    """The options a page's Baseline control offers, with their link settings (review section 1)."""
    rows = [
        ({}, "Most recent estimate (UN IGME 2024; GBD 2023 for the states it estimates)"),
        ({METHOD_KEY: "latest", SOURCES_KEY: "igme"}, "UN estimate (IGME 2024)"),
        ({METHOD_KEY: "latest", SOURCES_KEY: "gbd"}, "IHME estimate (GBD 2023)"),
        ({METHOD_KEY: "average", SOURCES_KEY: "igme,gbd"}, "Blend of UN and IHME estimates"),
        ({METHOD_KEY: "conservative", SOURCES_KEY: "igme,gbd"}, "Lowest published estimate (conservative)"),
        (
            {METHOD_KEY: "projected", SOURCES_KEY: "igme", YEAR_KEY: "2026"},
            "UN estimate, carried to 2026 (Mother Baby Wellness and Kangaroo Care only)",
        ),  # CHC: no UN trend in Labs
        ({METHOD_KEY: "latest", SOURCES_KEY: "givewell"}, "GiveWell's own figure (UN estimate elsewhere)"),
    ]
    out = []
    for params, text in rows:
        settings = from_params(params)
        out.append({"key": _choice_key(settings), "label": text, "params": to_params(settings)})
    return out


def _choice_key(settings: Mapping[str, str]) -> str:
    return "|".join([method(settings), ",".join(sources_of(settings)), str(year_of(settings) or "")])


def to_params(settings: Mapping[str, str]) -> dict[str, str]:
    """The link keys for the baseline settings (none at the default); every key is written so a link stands alone."""
    return {
        k: settings[k]
        for k in (METHOD_KEY, SOURCES_KEY, YEAR_KEY, labs_inputs.KEY, labs_inputs.RULE_KEY)
        if k in settings
    }


def describe(settings: Mapping[str, str]) -> dict:
    """The Baseline control's state for a page, a tool or an agent."""
    return {
        "link_keys": [METHOD_KEY, SOURCES_KEY, YEAR_KEY],
        "method": method(settings),
        "sources": list(sources_of(settings)),
        "baseline_year": year_of(settings),
        "label": label(settings),
        "default": is_default(settings) and year_of(settings) is None,
        "current": _choice_key(settings),
        "choices": choices(),
        "methods": list(METHODS),
        "families": {
            k: {"label": v["label"], "short": v["short"], "release": v["release"], "what": v["what"]}
            for k, v in families().items()
            if not v.get("shown_only")
        },
        "inputs": {m: SETS[m]["label"] for m in SETS},
        "not_moved": (
            "Cause and risk shares (CHC rota_share, MBW post_share and neo_share) stay the models' own GBD-based "
            "figures under every method; survey coverage (ORS, vitamin A, deworming, breastfeeding) is never "
            "projected; CHC's mort659 stays the UN estimate."
        ),
        "legacy_note": LEGACY_NOTE,
        # where the country coverage inputs come from: Labs' newest survey (default) or the published model's
        "inputs_from": {
            "link_key": labs_inputs.KEY,
            "current": labs_inputs.LABS if labs_inputs.on(settings) else labs_inputs.MODEL,
            "default": labs_inputs.DEFAULT,
            "label": labs_inputs.label(settings),
            "options": [{"key": k, "label": v} for k, v in labs_inputs.LABELS.items()],
            "mapped": {m: {k: v.indicator for k, v in by.items()} for m, by in labs_inputs.MAPPED.items()},
            "left_on_spec": labs_inputs.LEFT_ON_SPEC,
        },
        # how a survey input is chosen among the national surveys Labs holds (``labs_inputs.choose``)
        "input_rule": {
            "link_key": labs_inputs.RULE_KEY,
            "current": labs_inputs.rule_of(settings),
            "default": labs_inputs.DEFAULT_RULE,
            "options": [{"key": k, "label": v} for k, v in labs_inputs.RULE_LABELS.items()],
            # the registry the options come from: each rule's version and description, and every assumption a value
            # can cite (``provenance``)
            "registry": provenance.describe(),
        },
    }


# ---------------------------------------------------------------------------------------------------- methods


def _gm(xs: list[float]) -> float:
    return math.exp(sum(math.log(x) for x in xs) / len(xs))


def _parts(model: str, values: dict) -> dict:
    """The parts a blend averages: MBW's newborn and post-neonatal mortality, which add back to infant mortality."""
    if model == "mbw":
        return {"nmr": values["nmr"], "post": values["imr"] - values["nmr"]}
    return dict(values)


def _unparts(model: str, parts: dict) -> dict:
    if model == "mbw":
        return {"nmr": parts["nmr"], "imr": parts["nmr"] + parts["post"]}
    return dict(parts)


def _fmt(v: float) -> str:
    return f"{v:,.1f}" if abs(v) >= 10 else f"{v:.2f}"


def _one_vote(figs: list[dict]) -> tuple[list[dict], list[dict]]:
    """One figure per lineage, its latest release; the others (superseded) beside."""
    keep, dropped = {}, []
    for f in figs:
        lin = families()[f["family"]]["lineage"]
        if lin in keep:
            older = f if f["year"] <= keep[lin]["year"] else keep[lin]
            keep[lin] = keep[lin] if older is f else f
            dropped.append(older)
        else:
            keep[lin] = f
    return list(keep.values()), dropped


_IGME_SERIES: dict = {}


def _igme_series(iso3: str, measure: str) -> tuple:
    """Labs' UN IGME national series for one measure (UNICEF SDMX loader, read through ``baseline``), as
    ``((year, value), ...)``; empty where Labs holds none or no database is reachable. Kept per process once found."""
    key = (iso3, measure)
    if key in _IGME_SERIES:
        return _IGME_SERIES[key]
    try:
        from connect_labs.effectiveness import baseline

        got = baseline.national_series(iso3, measure, "igme")
    except Exception:  # noqa: BLE001 a trend is optional: without one the latest figure stands, and says so
        return ()
    if got:
        _IGME_SERIES[key] = got
    return got


def _series_for(fig: dict, model: str, iso3: str) -> dict:
    """``{part: {year: value}}`` from the figure's own family and release, for a projection."""
    out: dict = {}
    if fig["family"] == "gbd":
        s = fig.get("series") or {}
        if model == "mbw":
            out["nmr"] = s.get("nmr", {})
            both = set(s.get("nmr", {})) & set(s.get("imr", {}))
            out["post"] = {y: s["imr"][y] - s["nmr"][y] for y in both}
        else:
            out = {k: dict(v) for k, v in s.items()}
    elif fig["family"] == "igme" and model in ("mbw", "kc"):
        nmr = dict(_igme_series(iso3, "nmr"))
        out["nmr"] = nmr
        if model == "mbw":
            imr = dict(_igme_series(iso3, "imr"))
            out["post"] = {y: imr[y] - nmr[y] for y in set(nmr) & set(imr) if imr[y] > nmr[y]}
    return out


def project(series: dict, year: int, at: int, value: float) -> tuple[float, str]:
    """``value`` (the source's figure for ``at``) carried to ``year`` on its own series' trend: the rate of change
    between ``at`` and the held year nearest ``at - TREND_SPAN``, |r| capped at ``MAX_RATE``, carried at most
    ``MAX_YEARS``. Returns the value and how it was made."""
    if year <= at:
        return value, f"{_fmt(value)} ({at}); {year} is not after the figure's year, so not carried"
    if not series or at not in series:
        return value, f"{_fmt(value)} ({at}); Labs holds no trend for this series, so it is not carried"
    earlier = [y for y in series if y < at and series[y] > 0]
    if not earlier or series[at] <= 0:
        return value, f"{_fmt(value)} ({at}); Labs holds no earlier year of this series, so it is not carried"
    t0 = min(earlier, key=lambda y: abs((at - y) - TREND_SPAN))
    r = math.log(series[at] / series[t0]) / (at - t0)
    capped = max(-MAX_RATE, min(MAX_RATE, r))
    h = min(year - at, MAX_YEARS)
    got = value * math.exp(capped * h)
    how = (
        f"{_fmt(value)} ({at}) x e^({capped * 100:+.2f}% x {h}) = {_fmt(got)}: trend {t0}-{at} of the same series"
        + (f", capped from {r * 100:+.2f}% a year" if capped != r else "")
        + (f", carried {MAX_YEARS} years at most" if h < year - at else "")
    )
    return got, how


def resolve(
    settings: Mapping[str, str],
    model: str,
    iso3: str,
    result_of=None,
    area: dict | None = None,
    ran: Mapping | None = None,
) -> dict | None:
    """The figures a scenario's baseline method gives one model's set in one country.

    ``{"values", "family", "release", "year", "how", "fallback", "families", "dropped"}``, or None when the method is
    the default or the model has no set. ``result_of(values) -> multiple`` is needed for ``conservative`` on CHC and
    MBW (KC's lowest is its lowest risk, ``kc_risk``). ``fallback`` is True when no family asked for holds the place,
    so the UN estimate (the model's own) stands.

    ``area`` (``_area_figure``) asks for one state or province: where a family asked for holds that unit's OWN figure
    (GBD's subnational estimates; the UN estimate's is the place's resolved value), the method runs on the area
    figures and the answer carries ``area: True``, its values the area's own. A family with only a country figure is
    left out of an area answer and named in ``dropped``; with no area figure at all, the country answer stands.

    ``ran``: the Labs figures the place ran on (``ran_on``), so the UN estimate is Labs' own."""
    if model not in SETS or moves_nothing(settings):
        return None
    m, fams = method(settings), sources_of(settings)
    if area is not None:
        area_figs = [f for f in (_area_figure(fam, model, iso3, area, ran) for fam in fams) if f is not None]
        if any(f["family"] != "igme" for f in area_figs):
            got = _resolve_on(
                settings,
                model,
                iso3,
                m,
                fams,
                area_figs,
                _area_figure("igme", model, iso3, area, ran),
                _area_result_of(model, iso3, area, result_of, ran),
            )
            if got is not None:
                left = [f for f in fams if f not in {g["family"] for g in area_figs} and _figure(f, model, iso3)]
                got["dropped"] = [*got.get("dropped", []), *left]
                if left:
                    got["how"] += "; " + ", ".join(
                        f"{families()[f]['short']} left out (a country figure only)" for f in left
                    )
                return {**got, "area": True}
    figs, own = held(model, iso3, fams, ran), _figure("igme", model, iso3, ran)
    got = _resolve_on(settings, model, iso3, m, fams, figs, own, result_of)
    if m == "newest" and got is not None and got["family"] == "igme":
        return None  # the UN estimate is the most recent here: the models' own figures stand, nothing moves
    return got


def _area_result_of(model: str, iso3: str, area: dict, result_of, ran: Mapping | None = None):
    """``result_of`` takes a set's values at the COUNTRY's level (it moves a place by their ratio to the model's own);
    an area figure is already the place's, so it is handed over as the ratio that gives it."""
    if result_of is None:
        return None
    own, local = _own(model, iso3, ran), area.get("local") or {}

    def area_result_of(values):
        return result_of({k: v * own[k] / local[k] if own.get(k) and local.get(k) else v for k, v in values.items()})

    return area_result_of


def _resolve_on(settings, model, iso3, m, fams, figs, own, result_of):
    """The method over these figures (country or area ones): ``resolve``'s body."""
    if not figs:
        if own is None:
            return None
        missing = ", ".join(families()[f]["short"] for f in fams)
        return {
            **own,
            "fallback": True,
            "families": ["igme"],
            "dropped": [],
            "how": f"{missing}: no figure for this place, so the UN estimate stands",
        }
    if m == "newest":
        # the most recent estimate held here; on a tie, the family asked for first
        def recency(f):
            return f.get("data_year") or f.get("rank_year") or f["year"], -fams.index(f["family"])

        fig = max(figs, key=recency)
        others = [f for f in figs if f is not fig]
        how = f"{fig['release']} ({fig.get('data_year') or fig['year']}), the most recent estimate here: " + ", ".join(
            f"{k} {_fmt(v)}" for k, v in fig["values"].items()
        )
        if others:
            how += "; over " + ", ".join(f"{f['release']} ({f.get('data_year') or f['year']})" for f in others)
        return {**fig, "fallback": False, "families": [fig["family"]], "dropped": [], "how": how}
    if m in ("latest", "projected"):
        fig = figs[0]
        out = {**fig, "fallback": fams[0] != fig["family"], "families": [fig["family"]], "dropped": []}
        out["how"] = f"{fig['release']}: " + ", ".join(f"{k} {_fmt(v)}" for k, v in fig["values"].items())
        if out["fallback"]:
            out["how"] = f"{families()[fams[0]]['short']} holds no figure here; {out['how']}"
        if m == "projected":
            out = _projected(out, model, iso3, year_of(settings))
        return out
    voting, dropped = _one_vote(figs)
    if m == "average":
        parts = [_parts(model, f["values"]) for f in voting]
        blended = {k: _gm([p[k] for p in parts]) for k in parts[0]}
        values = _unparts(model, blended)
        how = "; ".join(
            f"{k}: geometric mean of "
            + " and ".join(f"{f['release']} {_fmt(_parts(model, f['values'])[k])}" for f in voting)
            + f" = {_fmt(blended[k])}"
            for k in blended
        )
        if len(voting) == 1:
            how = f"only {voting[0]['release']} holds this place: " + how
        if dropped:
            how += "; " + ", ".join(f"{f['release']} left out (superseded in its lineage)" for f in dropped)
        return {
            "family": "average",
            "values": values,
            "year": max(f["year"] for f in voting),
            "release": " + ".join(f["release"] for f in voting),
            "citation": "; ".join(f["citation"] for f in voting),
            "fallback": False,
            "families": [f["family"] for f in voting],
            "parts": {f["family"]: f for f in voting},
            "dropped": [f["family"] for f in dropped],
            "how": how,
        }
    # conservative: the whole family giving the lowest result here
    scored = [(result_of(f["values"]) if result_of else _kc_score(f, iso3), f) for f in voting]
    low, fig = min(scored, key=lambda t: t[0])
    return {
        **fig,
        "fallback": False,
        "families": [fig["family"]],
        "dropped": [f["family"] for f in dropped],
        "how": f"lowest of {', '.join(f['release'] for _, f in scored)}: {fig['release']} "
        + ", ".join(f"{k} {_fmt(v)}" for k, v in fig["values"].items()),
    }


def _projected(fig: dict, model: str, iso3: str, year: int | None) -> dict:
    if not year:
        return {**fig, "how": fig["how"] + "; no baseline_year given, so not carried"}
    series = _series_for(fig, model, iso3)
    parts = _parts(model, fig["values"])
    hows, out = [], {}
    for k, v in parts.items():
        out[k], h = project(series.get(k) or {}, year, fig["year"], v)
        hows.append(f"{k}: {h}")
    return {
        **fig,
        "values": _unparts(model, out),
        "projected_to": year,
        "how": f"{fig['release']}; " + "; ".join(hows),
    }


# ---------------------------------------------------------------------------------------------------- CHC rota_gain


def rota_gain_for(iso3: str, year: int, model_gain: float) -> tuple[float, str]:
    """``rota_gain`` for a death rate of ``year`` (review section 5, rule 2): today's coverage where the vaccine came
    after that year; otherwise the model's own gain (Labs holds no year-by-year coverage to work out a smaller one)."""
    if year >= 2024:
        return model_gain, f"{model_gain:.0%}, the model's own for a {year} death rate"
    got = registry()["rota_vaccine"]["countries"].get((iso3 or "").upper()) or {}
    if not got.get("coverage"):
        return 0.0, "0%: no rotavirus vaccine in use (no WUENIC estimate)"
    if got["first_year"] and got["first_year"] > year:
        return got["coverage"], (
            f"{got['coverage']:.0%}: the vaccine came in {got['first_year']}, after the {year} death rate, so today's "
            f"coverage (WUENIC {got['coverage_year']}) is taken out"
        )
    return model_gain, (
        f"{model_gain:.0%}, the model's own: the vaccine was in use by {year} (from {got['first_year']}) and Labs "
        "holds no year-by-year coverage to work out the gain since"
    )


def rota_for(fig: dict, iso3: str, ran: Mapping | None = None) -> tuple[float, str]:
    """The ``rota_gain`` that goes with one family's death rate: on the UN estimate, the one the place ran on; on any
    other, worked out for that figure's year, never the UN figure's own gain carried over to it."""
    held = (ran or {}).get("rota_gain")
    if fig["family"] == "igme" and held:
        return held["value"], held["how"]
    return rota_gain_for(iso3, fig["year"], _own("chc", iso3).get("rota_gain", 0.0))


def _rota_factor(inputs: dict, gain: float) -> float:
    if not inputs.get("rota_on", 1):
        return 1.0
    return 1 - gain * inputs["rota_share"] * inputs["rota_eff"] * inputs["rota_adj"]


def chc_rota(resolved: dict, iso3: str, inputs: dict, ran: Mapping | None = None) -> tuple[float, str]:
    """The ``rota_gain`` that goes with a resolved CHC death rate. A blend keeps each family's own adjustment: the gain
    is the one whose factor is the geometric mean of the families' factors."""
    if resolved.get("parts"):
        factors, hows = [], []
        for fam, f in resolved["parts"].items():
            g, h = rota_for(f, iso3, ran)
            factors.append(_rota_factor(inputs, g))
            hows.append(f"{families()[fam]['short']} {h}")
        k = inputs["rota_share"] * inputs["rota_eff"] * inputs["rota_adj"]
        gm = _gm(factors) if all(x > 0 for x in factors) else 1.0
        gain = (1 - gm) / k if k and inputs.get("rota_on", 1) else 0.0
        return gain, "; ".join(hows)
    return rota_for(resolved, iso3, ran)


# ---------------------------------------------------------------------------------------------------- KC risk


def kc_reference(family: str, iso3: str | None = None) -> tuple[float, str]:
    """KC's risk reference on one family, at a place in ``iso3``: the NMR at which the model's 13% holds under the
    agreed rule (``place_risk``). Where the published model sets the country, the country's NMR on this family x 13 /
    its own figure, so the country comes out at that figure on any family; elsewhere 32.5 (4 x NMR / 1,000)."""
    from connect_labs.effectiveness import place_risk

    ref = place_risk.reference("kc", iso3, family)
    own = place_risk.MODEL_SETS["kc"].get(iso3 or "")
    if own is not None and ref != place_risk.PLACE_RISK["kc"].reference:
        return ref, (
            f"{ref:.1f}: the published model's own {own:.1%} for this country, on {families()[family]['short']} NMR"
        )
    if own is not None:
        return ref, f"{ref:.1f}: {families()[family]['short']} holds no NMR for this country, so 4 x NMR is used"
    return ref, f"{ref:.1f}: 4 x newborn mortality (the agreed rule)"


def _kc_score(fig: dict, iso3: str) -> float:
    if fig["family"] == "average":
        return fig["values"]["nmr"]
    return fig["values"]["nmr"] / kc_reference(fig["family"], iso3)[0]


def kc_risk(
    settings: Mapping[str, str], iso3: str, place_name: str | None = None, local_nmr: float | None = None
) -> dict | None:
    """What the baseline method does to KC's risk by place: ``{"factor", "country_factor", "reference", "how",
    "family", ...}``. ``factor`` multiplies the place's NMR, ``country_factor`` its country's, ``reference`` replaces
    the place's reference (``kc_reference``). With ``place_name`` and the place's own NMR (``local_nmr``) a state
    GBD splits out is put on GBD's own figure for it (``area``), not on its country's ratio."""
    area = None
    if place_name and local_nmr:
        area = {"unit": gbd_unit(iso3, place_name), "name": place_name, "local": {"nmr": local_nmr}}
    got = resolve(settings, "kc", iso3, area=area)
    if got is None:
        return None
    own = _figure("igme", "kc", iso3)
    country = resolve(settings, "kc", iso3) if got.get("area") else got
    country_factor = country["values"]["nmr"] / own["values"]["nmr"] if (own and country) else 1.0
    factor = got["values"]["nmr"] / local_nmr if got.get("area") else country_factor
    if got["family"] == "average":
        refs = [kc_reference(f, iso3)[0] for f in got["families"]]
        ref, rhow = _gm(refs), "geometric mean of " + " and ".join(f"{r:.1f}" for r in refs)
    else:
        ref, rhow = kc_reference(got["family"], iso3)
    return {**got, "factor": factor, "country_factor": country_factor, "reference": ref, "reference_how": rhow}


# ---------------------------------------------------------------------------------------------------- applying


def apply(
    settings,
    model: str,
    iso3: str,
    inputs: dict,
    result_of=None,
    place_name: str | None = None,
    ran: Mapping | None = None,
) -> tuple[dict, list[dict]]:
    """``inputs`` (a place's, as the model will run them) with the baseline method's figures in place, and notes.

    The method's figures are national; a place's own figure is moved by its country's ratio (new over the one the
    country ran at: Labs' own from ``ran``, else the model's), so a territory pattern is kept and levelled to the
    chosen national figure (rule 5). Where the place is a state or province GBD estimates in its own right
    (``place_name``, ``gbd_unit``), the area's own figures are used instead (``resolve(area=...)``): GBD's for the
    unit, and the place's resolved value for the UN estimate."""
    if model == "kc":
        return inputs, []
    area = None
    if place_name and gbd_unit(iso3, place_name):
        area = {
            "unit": gbd_unit(iso3, place_name),
            "name": place_name,
            "local": {k: inputs.get(k) for k in inputs_for(model)},
        }
    got = resolve(settings, model, iso3, result_of, area=area, ran=ran)
    if got is None:
        return inputs, []
    own = _own(model, iso3, ran)
    out = dict(inputs)
    notes = []
    for k, v in got["values"].items():
        if got.get("area"):
            out[k] = v
        elif k in out and own.get(k):
            out[k] = out[k] * v / own[k]
        notes.append(_note(got, k, v, settings))
    if model == "chc" and not got["fallback"]:
        full = {**engine.defaults("chc"), **out}
        gain, how = chc_rota(got, iso3, full, ran)
        out["rota_gain"] = gain
        notes.append({**_note(got, "rota_gain", gain, settings), "how": how, "derived": True})
    return out, notes


def _note(got: dict, key: str, value: float, settings) -> dict:
    return {
        "kind": "source",
        "input": key,
        "value": value,
        "source": got["family"],
        "families": got["families"],
        "release": got["release"],
        "year": got.get("projected_to") or got["year"],
        "method": method(settings),
        "how": got["how"],
        "citation": got.get("citation"),
        "fallback": got["fallback"],
        # the area's own figure (a state GBD estimates), not its country's ratio
        "area": bool(got.get("area")),
    }


# ---------------------------------------------------------------------------------------------------- spread


def spread(model: str, iso3: str, ran: Mapping | None = None) -> list[dict]:
    """Every family's figure for a place's set, the UN estimate first: ``[{"source", "short", "release", "year",
    "values", "superseded", "shown_only", "interval", "citation"}]``. Empty where Labs holds no other figure."""
    figs = held(model, iso3, ("igme", "gbd", "givewell", "who_ghe"), ran)
    if len(figs) < 2:
        return []
    _, dropped = _one_vote([f for f in figs if not families()[f["family"]].get("shown_only")])
    gone = {id(f) for f in dropped}
    return [
        {
            "source": f["family"],
            "short": families()[f["family"]]["short"],
            "release": f["release"],
            "year": f["year"],
            "values": f["values"],
            "superseded": id(f) in gone,
            "shown_only": bool(families()[f["family"]].get("shown_only")),
            "interval": f.get("interval"),
            "citation": f["citation"],
        }
        for f in figs
    ]


def disagree(figs: list[dict]) -> bool:
    """True when the latest figures for a place's first input differ by more than ``DISAGREE`` either way."""
    vals = [list(f["values"].values())[0] for f in figs if not f.get("superseded")]
    return len(vals) > 1 and min(vals) > 0 and max(vals) / min(vals) > DISAGREE
