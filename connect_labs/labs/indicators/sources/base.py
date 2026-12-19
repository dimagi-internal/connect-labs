"""Shared machinery for source loaders.

Loaders fetch, normalise, and hand back rows; ``upsert`` is the only writer.
Keeping the write in one place means every value acquires ``retrieved_at`` and a
licence without each loader having to remember.
"""

from __future__ import annotations

import difflib
import logging
import re
import time
import unicodedata
from dataclasses import dataclass, field

import requests
from django.utils import timezone

from connect_labs.labs.admin_boundaries.models import AdminBoundary
from connect_labs.labs.indicators import boundaries
from connect_labs.labs.indicators.models import IndicatorValue

logger = logging.getLogger(__name__)

USER_AGENT = "connect-labs-targeting/1.0 (+https://labs.connect.dimagi.com)"
TIMEOUT = 60


def http_json(url: str, params: dict | None = None, retries: int = 3, timeout: int | None = None) -> dict:
    """GET JSON with linear backoff. Raises on final failure."""
    last: Exception | None = None
    for attempt in range(retries):
        try:
            resp = requests.get(url, params=params, timeout=timeout or TIMEOUT, headers={"User-Agent": USER_AGENT})
            resp.raise_for_status()
            return resp.json()
        except Exception as exc:  # noqa: BLE001 — retried, then re-raised
            last = exc
            if attempt < retries - 1:
                time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"GET {url} failed after {retries} attempts: {last}")


def http_get_bytes(url: str, params, retries: int = 3, timeout: int | None = None) -> bytes:
    """GET raw bytes. Takes params as a sequence of pairs, not a dict.

    OGC services repeat a parameter to mean "and also" — a WCS subsets on
    ``subset=Lat(...)`` *and* ``subset=Long(...)`` — which a dict cannot express.
    """
    last: Exception | None = None
    for attempt in range(retries):
        try:
            resp = requests.get(url, params=params, timeout=timeout or TIMEOUT, headers={"User-Agent": USER_AGENT})
            resp.raise_for_status()
            return resp.content
        except Exception as exc:  # noqa: BLE001 — retried, then re-raised
            last = exc
            if attempt < retries - 1:
                time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"GET {url} failed after {retries} attempts: {last}")


class RateLimited(RuntimeError):
    """The upstream refused us for quota reasons, not for this request's sake.

    Worth its own type because the right response is the opposite of a normal
    failure: stop the whole run at once. Retrying spends more of a quota that is
    already gone, and a three-retry loop across hundreds of pieces turns one
    refusal into a thousand.
    """


def http_json_post(url: str, data: dict, retries: int = 3, timeout: int | None = None) -> dict:
    """POST form-encoded, expect JSON back.

    Exists because a boundary polygon does not fit in a query string: WorldPop's
    stats endpoint accepts the geometry either way, but a GET of an ADM1 polygon
    returns 414 Request-URI Too Long. Sending it as a body removes the length
    limit entirely, so geometry never has to be degraded to fit a URL.
    """
    last: Exception | None = None
    for attempt in range(retries):
        try:
            resp = requests.post(url, data=data, timeout=timeout or TIMEOUT, headers={"User-Agent": USER_AGENT})
            if resp.status_code == 429:
                raise RateLimited(f"POST {url} refused: quota exhausted ({resp.text[:160]})")
            resp.raise_for_status()
            return resp.json()
        except RateLimited:
            raise
        except Exception as exc:  # noqa: BLE001 — retried, then re-raised
            last = exc
            if attempt < retries - 1:
                time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"POST {url} failed after {retries} attempts: {last}")


def sdmx_attribute_positions(structure: dict) -> dict[str, tuple[int, list[str]]]:
    """Where each observation attribute sits in an SDMX-JSON observation, and what its coded values are.

    An observation is ``[value, attr0, attr1, ...]`` where each attribute is an index into that attribute's own list of
    values (or null), so a bound that looks like a small integer is a pointer, not the bound.
    """
    attrs = (structure or {}).get("attributes", {}).get("observation", [])
    return {a["id"]: (1 + i, [v.get("id") for v in a.get("values", [])]) for i, a in enumerate(attrs)}


def sdmx_number(obs: list, positions: dict[str, tuple[int, list[str]]], attribute: str) -> float | None:
    """A numeric attribute of one observation (a published bound, a standard error), or None when it has none."""
    where = positions.get(attribute)
    if where is None:
        return None
    at, values = where
    if at >= len(obs) or obs[at] is None:
        return None
    try:
        return float(values[int(obs[at])])
    except (TypeError, ValueError, IndexError):
        return None


@dataclass
class Row:
    """One value a loader wants written."""

    indicator: str
    boundary: AdminBoundary
    year: int
    value: float
    source: str
    source_ref: str = ""
    source_url: str = ""
    license_code: str = ""
    method: str = ""
    ci_low: float | None = None
    ci_high: float | None = None
    extra: dict = field(default_factory=dict)
    #: First-class provenance columns (``IndicatorValue``); left None, they are read from ``extra`` and the source.
    estimate_kind: str | None = None
    sample_size: int | None = None
    interval_level: float | None = None


def provenance_columns(r: Row) -> dict:
    """The row's first-class provenance columns: as the loader set them, else from what it already keeps in
    ``extra`` (``sample_unweighted``, ``interval_level``) and its source's kind (``models.KIND_OF_SOURCE``)."""
    from connect_labs.labs.indicators.models import kind_of

    extra = r.extra or {}
    n = r.sample_size if r.sample_size is not None else extra.get("sample_unweighted")
    try:
        n = int(n) if n is not None and int(n) >= 0 else None
    except (TypeError, ValueError):
        n = None
    level = r.interval_level if r.interval_level is not None else extra.get("interval_level")
    if level is None and r.ci_low is not None and r.ci_high is not None:
        level = 0.95  # a published interval with no stated coverage: surveys and IHME publish 95%
    return {
        "estimate_kind": r.estimate_kind or kind_of(r.source),
        "sample_size": n,
        "interval_level": float(level) if level is not None else None,
    }


def upsert(rows: list[Row]) -> int:
    """Write rows, replacing any existing value for the same natural key.

    The natural key is ``(indicator, boundary, year, source)`` — so re-running a
    loader refreshes its own numbers and leaves every other source's alone.
    """
    now = timezone.now()
    written = 0
    for r in rows:
        if r.value is None:
            continue
        IndicatorValue.objects.update_or_create(
            indicator=r.indicator,
            boundary=r.boundary,
            year=r.year,
            source=r.source,
            defaults={
                "iso_code": r.boundary.iso_code,
                "admin_level": r.boundary.admin_level,
                "value": float(r.value),
                "ci_low": r.ci_low,
                "ci_high": r.ci_high,
                "source_ref": r.source_ref,
                "source_url": r.source_url,
                "license_code": r.license_code,
                "method": r.method,
                "retrieved_at": now,
                "extra": r.extra,
                **provenance_columns(r),
            },
        )
        written += 1
    return written


def retract_unmatched(rows: list[Row]) -> int:
    """Remove what an earlier run stored for regions this run no longer gives a figure, and return how many.

    ``upsert`` only adds and replaces, so a figure once attached to the wrong region outlives the matching that put it
    there. Per (indicator, source, year, country) in ``rows``, a region with no row here loses its stored one. A
    country or a year with no row at all is left alone: that is a failed fetch or an older survey, not a correction.
    """
    kept: dict[tuple, set[int]] = {}
    for r in rows:
        if r.value is not None:
            kept.setdefault((r.indicator, r.source, r.year, r.boundary.iso_code), set()).add(r.boundary.pk)
    removed = 0
    for (indicator, source, year, iso), pks in kept.items():
        n, _ = (
            IndicatorValue.objects.filter(indicator=indicator, source=source, year=year, iso_code=iso)
            .exclude(boundary_id__in=pks)
            .delete()
        )
        if n:
            logger.info("%s %s %s: removed %d figures of regions no longer matched", source, indicator, iso, n)
        removed += n
    return removed


# ---------------------------------------------------------------------------
# Name matching
# ---------------------------------------------------------------------------

#: Substrings that appear in survey labels but never in boundary names.
_NOISE = re.compile(
    r"\b(region|province|state|county|district|governorate|zone|department|prefecture)\b",
    re.I,
)
_PUNCT = re.compile(r"[^a-z0-9 ]+")

#: What a survey adds to a region's name to say which version of it is meant: "Northern (pre 2022)", "Pool before
#: 2024", "Centre (including Ouagadougou)". Dropped only when the full label matches nothing.
_ANNOTATION = re.compile(
    r"\(.*?\)|\b(?:incl|including|excl|excluding|before|after|since|pre|post)\b.*$|\b(?:19|20)\d{2}\b",
    re.I,
)
#: An annotation that makes the label only part of the region ("Analamanga excluding capital").
_PART_ONLY = re.compile(r"\bexcl(?:uding)?\b", re.I)
#: A label naming several regions at once ("Adamaoua/Nord/Extrême-Nord"): a zone, never one of its regions.
_SEVERAL = re.compile(r"[/,]")
_WS = re.compile(r"\s+")

#: Survey-vocabulary → boundary-vocabulary, for the cases normalisation and
#: token-subset matching cannot reach. Keys AND values must already be in
#: normalised form (lowercase, unaccented, no punctuation) — an alias whose value
#: still contains a hyphen can never match, because boundary keys are normalised
#: too. Entries that normalisation alone already resolves do not belong here.
ALIASES: dict[str, str] = {
    "fct abuja": "abuja",
    "fct": "abuja",
    "nassarawa": "nasarawa",
    "murang a": "muranga",
    "addis ababa": "addis abeba",
    "benishangul gumuz": "benishangul gumz",
    "snnpr": "south nations nationalities and peoples",
    "kinshasa city": "kinshasa",
    # Not a vocabulary difference — geoBoundaries spells Niger's Dosso region
    # "Dossa". Normalising both sides onto the correct spelling is the least-bad
    # fix; the alternative is loosening the fuzzy cutoff for everyone.
    "dossa": "dosso",
    # geoBoundaries spells Benin's Couffo "Kouffo"; DHS writes Couffo, so its survey figures were dropped.
    "kouffo": "couffo",
    # Cameroon's survey is labelled in French, its boundary file in English (compass words are in TOKEN_ALIASES).
    "extreme north": "far north",
    # Eritrea's Maekel is the survey's "Central". (Debub, its "Southern", is already a compass word below.)
    "maekel": "central",
    # Places renamed or respelled between the survey and the boundary file: DRC's Bas-Congo became Kongo-Central,
    # South Africa's Northern Province became Limpopo, Namibia's Caprivi became Zambezi.
    "bas congo": "kongo central",
    "lomani": "lomami",
    "limpopo": "north",
    "zambezi": "caprivi",
    "haute matsiatra": "matsiatra ambony",
    "karusi": "karuzi",
    "guidimagha": "guidimaka",
    "ville de ndjamena": "n djamena",
    # Sierra Leone's Western Area is the survey's "Western".
    "west area": "west",
    # The World Bank's poverty atlas writes DRC provinces and two Ethiopian regions another way from geoBoundaries.
    # Both spellings land on one form, so it does not matter which side uses which.
    "bas uele": "lower uele",
    "haut uele": "upper uele",
    "kasai central": "central kasai",
    "hareri": "harari",
    "beneshangul gumu": "benishangul gumz",
    # Ethiopian zone names reach us transliterated from Amharic while
    # geoBoundaries carries the English. These are the compass words, which are
    # what most of the mismatches turn on.
    "mirab": "west",
    "misraq": "east",
    "semien": "north",
    "debub": "south",
}

#: Applied token-by-token rather than to the whole string, since these appear as
#: one word inside a longer name ("Mirab Welega" -> "west welega").
TOKEN_ALIASES: dict[str, str] = {
    "mirab": "west",
    "misraq": "east",
    "semien": "north",
    "debub": "south",
    "mi irabaw": "west",
    # French compass words, and the "-ern" forms: Rwanda's survey says "South" where the boundary file says "Southern
    # Province". Both sides are folded, so a country that uses one form throughout is unaffected.
    "est": "east",
    "ouest": "west",
    "nord": "north",
    "sud": "south",
    "eastern": "east",
    "western": "west",
    "northern": "north",
    "southern": "south",
    "northeast": "north east",
    "northwest": "north west",
    "southeast": "south east",
    "southwest": "south west",
    # geoBoundaries' own misspellings (Eritrea's "Northen Red Sea", South Africa's "Nothern Cape").
    "northen": "north",
    "nothern": "north",
}

#: Words that say which part of somewhere, never which somewhere. Two names that share only these are not the same
#: place ("Central" is not "Central Darfur"), and two names that differ in one are never a spelling of each other.
QUALIFIERS = frozenset(
    "north south east west central centre center far upper lower haut haute bas basse grand".split()
)

#: Normalised names close enough to pass the fuzzy cutoff that are different places. Madagascar: Antsiranana is a
#: former province in the north, Atsinanana a region on the east coast.
DIFFERENT_PLACES = frozenset({frozenset({"antsiranana", "atsinanana"})})


def normalize_name(raw: str) -> str:
    """Fold a survey's region label toward a boundary name.

    Handles DHS's ``..Benue`` nesting prefix, decorative punctuation, and the
    trailing unit words surveys add but boundary files don't.
    """
    s = (raw or "").strip()
    s = s.lstrip(".").strip()  # DHS marks nesting with leading dots
    s = s.lower()
    # Boundary files and survey exports disagree constantly about accents —
    # "Tillabéri" vs "Tillaberi", "Ségou" vs "Segou". Fold them away.
    s = "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))
    s = s.replace("&", " and ")
    s = _PUNCT.sub(" ", s)
    s = _NOISE.sub(" ", s)
    s = _WS.sub(" ", s).strip()
    s = " ".join(TOKEN_ALIASES.get(t, t) for t in s.split())
    return ALIASES.get(s, s)


class BoundaryMatcher:
    """Match survey region labels to ADM1 boundaries for one country.

    Four passes, loosening: exact on the normalised name, exact once the survey's annotation is dropped ("Northern
    (pre 2022)"), then a token-subset match, then a conservative fuzzy pass. The cutoff is deliberately high — a
    wrong region silently attaches a mortality rate to the wrong million people,
    which is far worse than reporting a miss.

    The token-subset pass exists because survey and boundary vocabularies
    disagree about qualifiers rather than about identity: "Tharaka-Nithi" against
    a boundary called "Tharaka", "FCT Abuja" against "Abuja Federal Capital
    Territory". It only fires when exactly one candidate matches and the shared
    tokens carry real information, so "North" cannot capture "North West".

    A compass word never carries identity (``QUALIFIERS``). Cameroon's "Est" was once a fuzzy match for "West", so the
    West region carried the East's mortality, and Sudan's "Central" was Central Darfur. A label naming several regions
    matches only a boundary of that very name.

    ``assign`` matches a whole survey at once, so no two labels land on one boundary: the closer match keeps it.
    """

    FUZZY_CUTOFF = 0.85
    #: A token must be at least this long to anchor a subset match. Short tokens
    #: ("nord", "est", "sud") are qualifiers, not identities.
    MIN_ANCHOR = 4
    #: How a label was matched, closest first. An annotated name is as good as an exact one (DRC's "..Equateur (>=
    #: 2015)" is today's province and its plain "Equateur" the larger one it was cut from); a part of a region is not.
    EXACT, PART, SUBSET, FUZZY = 1, 2, 3, 4

    def __init__(self, iso_code: str, admin_level: int = 1):
        self.iso_code = iso_code
        self.admin_level = admin_level
        self._by_norm: dict[str, AdminBoundary] = {}
        self._ambiguous: set[str] = set()

        for b in boundaries.owned().filter(iso_code=iso_code, admin_level=admin_level):
            key = normalize_name(b.name)
            if key in self._by_norm and self._by_norm[key].pk != b.pk:
                self._ambiguous.add(key)
            self._by_norm.setdefault(key, b)

        self._tokens = {k: set(k.split()) for k in self._by_norm}
        self.misses: list[str] = []

    def __len__(self) -> int:
        return len(self._by_norm)

    def _subset_match(self, key: str) -> AdminBoundary | None:
        want = set(key.split())
        anchors = {t for t in want if len(t) >= self.MIN_ANCHOR and t not in QUALIFIERS}
        if not anchors:
            return None

        hits = [k for k, toks in self._tokens.items() if (want <= toks or toks <= want) and anchors & toks]
        if len(hits) == 1:
            return self._by_norm[hits[0]]
        return None

    def _fuzzy_match(self, key: str) -> AdminBoundary | None:
        part = QUALIFIERS & set(key.split())
        candidates = [
            k
            for k, toks in self._tokens.items()
            if QUALIFIERS & toks == part and frozenset({k, key}) not in DIFFERENT_PLACES
        ]
        close = difflib.get_close_matches(key, candidates, n=1, cutoff=self.FUZZY_CUTOFF)
        return self._by_norm[close[0]] if close else None

    def _find(self, label: str) -> tuple[AdminBoundary | None, int]:
        """The boundary a label names and how it was matched (``EXACT`` is closest), or ``(None, 0)``."""
        key = normalize_name(label)
        if not key or key in self._ambiguous:
            return None, 0
        if key in self._by_norm:
            return self._by_norm[key], self.EXACT
        if _SEVERAL.search(label):
            return None, 0

        bare = normalize_name(_ANNOTATION.sub(" ", label))
        if bare and bare != key:
            if bare in self._ambiguous:
                return None, 0
            if bare in self._by_norm:
                return self._by_norm[bare], self.PART if _PART_ONLY.search(label) else self.EXACT
            key = bare

        hit = self._subset_match(key)
        if hit is not None:
            return hit, self.SUBSET
        hit = self._fuzzy_match(key)
        return (hit, self.FUZZY) if hit is not None else (None, 0)

    def match(self, label: str) -> AdminBoundary | None:
        hit, _ = self._find(label)
        if hit is None and normalize_name(label) and normalize_name(label) not in self._ambiguous:
            self.misses.append(label)
        return hit

    def assign(self, labels: list[str]) -> dict[str, AdminBoundary]:
        """Every label of one survey matched together, at most one per boundary.

        A survey reports zones beside their regions and old regions beside new ones, and two labels can reach one
        boundary. The closer match keeps it; between equals, the more deeply nested label (DHS's leading dots), which
        is the region rather than the zone, then the first.
        """
        best: dict[int, tuple[tuple[int, int, int], str, AdminBoundary]] = {}
        for at, label in enumerate(labels):
            hit, how = self._find(label)
            if hit is None:
                self.misses.append(label)
                continue
            dots = len(label) - len(label.lstrip("."))
            rank = (how, -dots, at)
            if hit.pk not in best or rank < best[hit.pk][0]:
                best[hit.pk] = (rank, label, hit)
        return {label: hit for _, label, hit in best.values()}
