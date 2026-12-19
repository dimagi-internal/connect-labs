"""Worms and deworming below the country, from WHO ESPEN (the Expanded Special Project for Elimination of NTDs).

The CHC model's deworming step reads two place inputs: how heavy the worm burden is (``worm``, as a share of the
level in the Kenya trial; GiveWell's country figures) and how many children are already dewormed (``dw_cov``, DHS).
Both were held only for the whole country, so every district of a country took the same worm burden. ESPEN publishes
what national NTD programmes report to WHO AFRO, by implementation unit (IU, a district), and is the one public source
of soil-transmitted helminth (STH) figures below the country.

Two measures:

* ``sth_prevalence``: the share of children examined in ESPEN's STH survey sites who carried any of the three worms
  (hookworm, roundworm, whipworm), pooled over the country's last ``WINDOW_YEARS`` years of surveys. Each site is
  placed in our own boundaries by its coordinates (no name matching), so a region and a district get the sites inside
  them; the country row pools every placed site. The pooled share is ``sum(positive) / sum(examined)``, and its 95%
  interval treats each site as a cluster (the ratio estimator's between-site variance), so ten sites in one village
  are not counted as ten independent children. An area needs ``MIN_SITES`` sites and ``MIN_EXAMINED`` children, else
  it has no figure of its own (and inherits nothing: ``downscale`` is off). This is the place's worm PATTERN: the CHC
  model's burden for a region is the country's figure times the region's prevalence over the country's
  (``effectiveness.baseline``), the models' own recipe for a subnational place.
* ``sth_mda_coverage_sac``: school-age children treated in the year's STH mass drug administration over those who
  need it (ESPEN's IU table, ``popTreat / popReq``, endemic IUs only), at the latest year the programme reported any
  treatment. Joined to admin-1 by the IU's state or province name. Context for a deworming campaign (where the school
  programme already reaches children); NOT read as the model's ``dw_cov``, which counts under-fives.

**Why not pre-school coverage.** ESPEN's pre-school (PreSAC) rows count only the NTD programme's own MDA. Under-fives
are mostly dewormed in child health weeks with vitamin A, which ESPEN does not record: Nigeria and Benin report zero
pre-school children treated in every year since 2022 while DHS finds a third or more dewormed. Loading that zero as
coverage would say every child is undewormed, so it is left out. WHO's national pre-school figure (``who_pct``) is
the programme-reported country figure the model can fall back on where no survey has one.

Licence: ESPEN's data page publishes the tables with no licence of their own; its cartography page says "freely
available for academic use and other non-commercial use. Redistribution or commercial use is not allowed without
prior permission". Labs serves figures derived from them inside its own pages and never offers the tables for
download; ``License.ESPEN_NC`` marks every row non-commercial. Source: https://espen.afro.who.int (WHO AFRO).
"""

from __future__ import annotations

import csv
import io
import logging
import math
from collections import defaultdict
from dataclasses import dataclass

import shapely

from connect_labs.labs.indicators import boundaries as boundary_set
from connect_labs.labs.indicators.africa import ISO_CODES
from connect_labs.labs.indicators.models import License, Source
from connect_labs.labs.indicators.sources.base import BoundaryMatcher, Row, http_get_bytes

logger = logging.getLogger(__name__)

PORTAL = "https://espen.afro.who.int/maps-data/data-query-tools/download-data"
#: The portal's own download endpoint (its download page calls it): country, disease, level, first and last year.
URL = "https://espen.afro.who.int/api/download-data/{iso2}/STH/{level}/{start}/{end}"
TIMEOUT = 180

PREVALENCE = "sth_prevalence"
COVERAGE_SAC = "sth_mda_coverage_sac"
MEASURES = (PREVALENCE, COVERAGE_SAC)

#: Years of surveys pooled for a place's prevalence: long enough to have sites in most districts, recent enough to be
#: after the scale-up of school deworming (ESPEN re-surveys sentinel sites every few years).
WINDOW_YEARS = 10
#: An area's own prevalence needs at least this many sites and children examined.
MIN_SITES = 3
MIN_EXAMINED = 150
#: The IU table starts here (ESPEN: "IU-level data are available from 2013").
FIRST_IU_YEAR = 2013
Z95 = 1.959964

#: ISO 3166 alpha-3 to alpha-2 for the countries ESPEN covers (WHO African Region plus Sudan, Somalia, Djibouti,
#: Egypt, Libya, Tunisia and Morocco, which ESPEN lists under EMRO).
ISO2 = {
    "AGO": "AO", "BDI": "BI", "BEN": "BJ", "BFA": "BF", "BWA": "BW", "CAF": "CF", "CIV": "CI", "CMR": "CM",
    "COD": "CD", "COG": "CG", "COM": "KM", "CPV": "CV", "DJI": "DJ", "DZA": "DZ", "EGY": "EG", "ERI": "ER",
    "ESH": "EH", "ETH": "ET", "GAB": "GA", "GHA": "GH", "GIN": "GN", "GMB": "GM", "GNB": "GW", "GNQ": "GQ",
    "KEN": "KE", "LBR": "LR", "LBY": "LY", "LSO": "LS", "MAR": "MA", "MDG": "MG", "MLI": "ML", "MOZ": "MZ",
    "MRT": "MR", "MUS": "MU", "MWI": "MW", "NAM": "NA", "NER": "NE", "NGA": "NG", "RWA": "RW", "SDN": "SD",
    "SEN": "SN", "SLE": "SL", "SOM": "SO", "SSD": "SS", "STP": "ST", "SWZ": "SZ", "SYC": "SC", "TCD": "TD",
    "TGO": "TG", "TUN": "TN", "TZA": "TZ", "UGA": "UG", "ZAF": "ZA", "ZMB": "ZM", "ZWE": "ZW",
}  # fmt: skip


@dataclass(frozen=True)
class Site:
    year: int
    lon: float
    lat: float
    examined: int
    positive: float


@dataclass(frozen=True)
class Pooled:
    value: float  # percent
    low: float
    high: float
    sites: int
    examined: int
    first: int
    last: int


def url(iso3: str, level: str, start: int, end: int) -> str:
    return URL.format(iso2=ISO2[iso3], level=level, start=start, end=end)


def fetch(iso3: str, level: str, start: int, end: int) -> str:
    logger.info("ESPEN: %s STH %s %d-%d", iso3, level, start, end)
    return http_get_bytes(url(iso3, level, start, end), [], timeout=TIMEOUT).decode("utf-8-sig")


def _float(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def parse_sites(text: str) -> list[Site]:
    """Survey sites with coordinates and children examined. Positives are read as counted, else from the published
    prevalence (``sthPrevalence`` x examined); a site with neither is dropped."""
    out: list[Site] = []
    for r in csv.DictReader(io.StringIO(text)):
        lon, lat = _float(r.get("longitude")), _float(r.get("latitude"))
        n = _float(r.get("sthExamined"))
        year = _float(r.get("year"))
        if lon is None or lat is None or not n or n <= 0 or year is None or (lon == 0 and lat == 0):
            continue
        pos = _float(r.get("sthPositive"))
        if pos is None:
            prev = _float(r.get("sthPrevalence"))
            if prev is None:
                continue
            pos = prev / 100.0 * n
        out.append(Site(int(year), lon, lat, int(n), min(max(pos, 0.0), n)))
    return dedupe(out)


def dedupe(sites: list[Site]) -> list[Site]:
    """One record per measurement. ESPEN repeats a site's survey under a later year (Benin's 2014 mapping survey
    reappears as a 2018 sentinel-site row with the same children and positives: 345 of its 1,334 rows), which would
    count the same children twice. The same point with the same examined and positive counts is one survey; the
    latest year it is listed under is kept."""
    best: dict[tuple, Site] = {}
    for s in sites:
        key = (round(s.lon, 5), round(s.lat, 5), s.examined, round(s.positive, 3))
        if key not in best or s.year > best[key].year:
            best[key] = s
    return sorted(best.values(), key=lambda s: (s.year, s.lon, s.lat))


def pool(sites: list[Site]) -> Pooled | None:
    """Children positive over children examined across ``sites``, with a 95% interval that treats each site as a
    cluster (ratio estimator). None below ``MIN_SITES`` sites or ``MIN_EXAMINED`` children."""
    k = len(sites)
    n = sum(s.examined for s in sites)
    if k < MIN_SITES or n < MIN_EXAMINED:
        return None
    p = sum(s.positive for s in sites) / n
    var = k / (k - 1) * sum((s.positive - p * s.examined) ** 2 for s in sites) / n**2
    se = math.sqrt(max(var, 0.0))
    return Pooled(
        100 * p,
        100 * max(0.0, p - Z95 * se),
        100 * min(1.0, p + Z95 * se),
        k,
        n,
        min(s.year for s in sites),
        max(s.year for s in sites),
    )


def window(sites: list[Site], width: int = WINDOW_YEARS) -> list[Site]:
    """The sites surveyed in the country's last ``width`` years of surveys."""
    if not sites:
        return []
    last = max(s.year for s in sites)
    return [s for s in sites if s.year > last - width]


def place(sites: list[Site], polygons: dict) -> dict:
    """Each polygon's sites: a site goes to the first polygon (in key order) whose shape holds its point."""
    out: dict = {k: [] for k in polygons}
    if not sites or not polygons:
        return out
    keys = sorted(polygons, key=str)
    tree = shapely.STRtree([polygons[k] for k in keys])
    idx_p, idx_g = tree.query(shapely.points([(s.lon, s.lat) for s in sites]), predicate="intersects")
    taken: dict[int, int] = {}
    for p, g in sorted(zip(idx_p.tolist(), idx_g.tolist())):
        taken.setdefault(p, g)
    for p, g in taken.items():
        out[keys[g]].append(sites[p])
    return out


def _polygon(boundary):
    return shapely.from_wkb(bytes(boundary.geometry.wkb))


def prevalence_rows(sites: list[Site], boundaries: list) -> list[Row]:
    """One ``sth_prevalence`` row per boundary (levels 0 to 2) with enough sites inside it."""
    recent = window(sites)
    rows: list[Row] = []
    for lvl in sorted({b.admin_level for b in boundaries}):
        bs = {b.pk: b for b in boundaries if b.admin_level == lvl}
        placed = place(recent, {pk: _polygon(b) for pk, b in bs.items()})
        for pk, got in placed.items():
            pooled = pool(got)
            if pooled is None:
                continue
            span = f"{pooled.first}-{pooled.last}" if pooled.first != pooled.last else str(pooled.last)
            rows.append(
                Row(
                    indicator=PREVALENCE,
                    boundary=bs[pk],
                    year=pooled.last,
                    value=pooled.value,
                    source=Source.ESPEN,
                    source_ref=f"WHO ESPEN STH survey sites, {span} ({pooled.sites} sites)",
                    source_url=PORTAL,
                    license_code=License.ESPEN_NC,
                    method=(
                        f"Any soil-transmitted helminth (hookworm, roundworm or whipworm): children positive over "
                        f"children examined at the {pooled.sites} ESPEN survey sites inside this boundary, {span} "
                        f"({pooled.examined:,} examined), placed by the sites' coordinates. 95% interval treats each "
                        "site as a cluster. Mostly school-age children at sentinel and impact-survey sites, so a "
                        "pattern across places rather than a census of infection."
                    ),
                    ci_low=pooled.low,
                    ci_high=pooled.high,
                    extra={
                        "sites": pooled.sites,
                        "examined": pooled.examined,
                        "window": [pooled.first, pooled.last],
                        "sample_unweighted": pooled.examined,
                    },
                )
            )
    return rows


@dataclass(frozen=True)
class IuYear:
    admin1: str
    year: int
    required: float
    treated: float


def parse_iu(text: str) -> list[IuYear]:
    """School-age (SAC) rows of the IU table with people requiring treatment."""
    out = []
    for r in csv.DictReader(io.StringIO(text)):
        if (r.get("targetPop") or "").strip() != "SAC":
            continue
        req, year = _float(r.get("popReq")), _float(r.get("year"))
        if not req or req <= 0 or year is None:
            continue
        out.append(IuYear((r.get("admin1") or "").strip(), int(year), req, _float(r.get("popTreat")) or 0.0))
    return out


def coverage_year(ius: list[IuYear]) -> int | None:
    """The latest year the programme reported treating anyone."""
    years = {u.year for u in ius if u.treated > 0}
    return max(years) if years else None


def _coverage_row(boundary, year: int, required: float, treated: float, how: str) -> Row:
    raw = 100 * treated / required
    return Row(
        indicator=COVERAGE_SAC,
        boundary=boundary,
        year=year,
        value=min(raw, 100.0),
        source=Source.ESPEN,
        source_ref=f"WHO ESPEN STH treatment, {year}",
        source_url=PORTAL,
        license_code=License.ESPEN_NC,
        estimate_kind="admin",
        method=(
            f"School-age children treated in the national STH programme's {year} mass drug administration over "
            f"those requiring it (endemic implementation units), as reported to WHO AFRO's ESPEN; {how}. "
            "Programme data, not a survey; capped at 100%."
        ),
        extra={"required": round(required), "treated": round(treated), "raw_coverage": round(raw, 2)},
    )


def coverage_rows(ius: list[IuYear], country, matcher: BoundaryMatcher | None) -> tuple[list[Row], list[str]]:
    """The country's and each state's or province's SAC coverage, at the latest year with any treatment."""
    year = coverage_year(ius)
    if year is None:
        return [], []
    those = [u for u in ius if u.year == year]
    rows = [
        _coverage_row(
            country,
            year,
            sum(u.required for u in those),
            sum(u.treated for u in those),
            "the country's implementation units summed",
        )
    ]
    misses: list[str] = []
    by_admin1: dict[str, list[IuYear]] = defaultdict(list)
    for u in those:
        by_admin1[u.admin1].append(u)
    seen: set[int] = set()
    for name, us in sorted(by_admin1.items()):
        b = matcher.match(name) if (matcher and name) else None
        if b is None or b.pk in seen:
            misses.append(name)
            continue
        seen.add(b.pk)
        rows.append(
            _coverage_row(
                b,
                year,
                sum(u.required for u in us),
                sum(u.treated for u in us),
                f"its implementation units in '{name}' summed",
            )
        )
    return rows, misses


def load(iso_codes: list[str] | None = None, end_year: int | None = None, fetcher=fetch) -> list[Row]:
    """Every ESPEN country's STH prevalence (levels 0 to 2) and SAC MDA coverage (levels 0 and 1)."""
    from django.utils import timezone

    end = end_year or timezone.now().year
    codes = [c.upper() for c in (iso_codes or ISO_CODES) if c.upper() in ISO2]
    rows: list[Row] = []
    for iso in codes:
        bs = list(boundary_set.owned().filter(iso_code=iso, admin_level__in=(0, 1, 2)))
        country = next((b for b in bs if b.admin_level == 0), None)
        if country is None:
            continue
        try:
            sites = parse_sites(fetcher(iso, "sitelevel", end - 2 * WINDOW_YEARS, end))
            ius = parse_iu(fetcher(iso, "iu", FIRST_IU_YEAR, end))
        except Exception as exc:  # noqa: BLE001 — one country's outage must not stop the rest
            logger.warning("ESPEN %s: %s", iso, exc)
            continue
        got = prevalence_rows(sites, bs)
        cov, misses = coverage_rows(ius, country, BoundaryMatcher(iso, 1))
        if misses:
            logger.info("ESPEN %s: admin-1 names not matched: %s", iso, misses)
        rows.extend(got + cov)
    logger.info("ESPEN: %d rows for %d countries", len(rows), len({r.boundary.iso_code for r in rows}))
    return rows
