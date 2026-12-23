"""Acute malnutrition in Somalia by district, from FSNAU's yearly burden estimates.

FSNAU (the Food Security and Nutrition Analysis Unit, part of FAO Somalia) publishes, after each season's surveys, how
many children it expects to need treatment for acute malnutrition in every district. DHS has never surveyed Somalia, so
this is the only malnutrition figure Labs holds there. The table is a PDF; its rows are vendored in
``data/fsnau_burden_2026_post_gu.csv``, which names the document. A newer release is a new file here.

**What a value is.** Cases expected over twelve months (July 2026 to June 2027), severe (SAM) and all acute (GAM), and
the under-five population FSNAU worked from: 20% of its 2026 population estimate, not WorldPop's, so it has its own
code and is never read as ``pop_u5``. FSNAU gets cases from survey prevalence with an incidence correction (3.6 for
severe, 2.6 for moderate). The rate is cases over those under-fives, per 100. It is a yearly caseload, NOT a
prevalence: a child who falls ill twice is two cases, so it is far above the share of children malnourished on any one
day (``wasting``) and must not be read as one.

**Placement.** The districts are OCHA's (COD-AB), so each row carries its place code and lands on the ``hdx`` boundary
of that code, checked against its name. A region is the sum of its districts, written on the ``hdx`` region and, so
that a threshold query can answer, on the geoBoundaries region of the same name. FSNAU's own region table differs from
those sums by at most one child under five in a region, from rounding; the cases are identical.

**Licence: not stated.** Neither the document nor fsnau.org says how it may be reused (looked 23 Dec 2026). FAO's
general website terms allow reproduction in non-commercial products with acknowledgement, and its open data licence
(CC BY 4.0) covers its corporate statistical databases, which this is not. Whether either reaches FSNAU's site is not
established, so rows carry ``License.NOT_STATED`` and are treated as non-commercial until someone asks FSNAU.
"""

from __future__ import annotations

import csv
import difflib
import logging
from collections import defaultdict
from pathlib import Path

from connect_labs.labs.admin_boundaries.models import AdminBoundary
from connect_labs.labs.indicators.models import License, Source
from connect_labs.labs.indicators.sources.base import BoundaryMatcher, Row, normalize_name

logger = logging.getLogger(__name__)

CSV = Path(__file__).resolve().parent / "data" / "fsnau_burden_2026_post_gu.csv"
ISO = "SOM"
YEAR = 2026
PERIOD = "July 2026 to June 2027"
URL = (
    "https://fsnau.org/downloads/"
    "Somalia_2026_Post_Gu_Acute_Malnutrition_Burden_Estimates_by_District_23_Sep_2026.pdf"
)
SOURCE_REF = f"FSNAU/FAO, Somalia Acute Malnutrition Burden by District, {PERIOD} (23 Sep 2026), fsnau.org"

CASES = "acute_malnutrition_cases"
SEVERE = "acute_malnutrition_severe_cases"
UNDER5 = "acute_malnutrition_pop_u5"
RATE = "acute_malnutrition_rate"
CODES = (CASES, SEVERE, UNDER5, RATE)

#: How close a boundary's name must be to the row's: a guard against place codes being reassigned in a new release.
NAME_CUTOFF = 0.75


def read(path: Path = CSV) -> list[dict]:
    """The file's rows, one per published district (Banadir's is the whole region), figures as numbers."""
    with path.open(encoding="utf-8") as f:
        rows = list(csv.DictReader(line for line in f if not line.startswith("#")))
    return [{**r, **{k: int(r[k]) for k in ("under5", "sam", "mam", "gam")}} for r in rows]


def regions(records: list[dict]) -> list[dict]:
    """Each region as the sum of its districts."""
    out: dict[str, dict] = {}
    for r in records:
        code = ".".join(r["place_code"].split(".")[:2])
        got = out.setdefault(code, {"name": r["region"], "place_code": code, "under5": 0, "sam": 0, "gam": 0})
        for k in ("under5", "sam", "gam"):
            got[k] += r[k]
    return list(out.values())


def figures(record: dict) -> dict[str, float]:
    """Our indicators for one place."""
    return {
        CASES: record["gam"],
        SEVERE: record["sam"],
        UNDER5: record["under5"],
        RATE: 100 * record["gam"] / record["under5"],
    }


_METHOD = {
    CASES: f"Cases of acute malnutrition FSNAU expects among children under five, {PERIOD}, severe and moderate. "
    "A child can be a case more than once.",
    SEVERE: f"Cases of severe acute malnutrition FSNAU expects among children under five, {PERIOD}. A child can be a "
    "case more than once.",
    UNDER5: "Children under five as FSNAU counted them for this estimate: 20% of its 2026 population estimate.",
    RATE: f"Cases of acute malnutrition FSNAU expects, {PERIOD}, per 100 of the under-fives it counted. A yearly "
    "caseload, not a prevalence: a child can be a case more than once.",
}


def _rows(boundary: AdminBoundary, record: dict, *, summed: bool) -> list[Row]:
    return [
        Row(
            indicator=code,
            boundary=boundary,
            year=YEAR,
            value=value,
            source=Source.FSNAU,
            source_ref=SOURCE_REF,
            source_url=URL,
            license_code=License.NOT_STATED,
            method=_METHOD[code] + (" Summed from FSNAU's districts." if summed else ""),
            extra={"period": PERIOD, "place_code": record["place_code"]},
        )
        for code, value in figures(record).items()
    ]


def _same_place(a: str, b: str) -> bool:
    return difflib.SequenceMatcher(None, normalize_name(a), normalize_name(b)).ratio() >= NAME_CUTOFF


def load(path: Path = CSV) -> tuple[list[Row], dict[str, list[str]]]:
    """Rows for every place with a boundary, and per boundary set the places that have none."""
    records = read(path)
    by_region = regions(records)
    hdx = {
        b.boundary_id: b
        for b in AdminBoundary.objects.filter(source=AdminBoundary.Source.HDX, iso_code=ISO).defer("geometry")
    }
    rows: list[Row] = []
    misses: dict[str, list[str]] = defaultdict(list)

    def on_hdx(record: dict, name: str, *, summed: bool) -> None:
        b = hdx.get(f"hdx-{record['place_code']}")
        if b is None or not _same_place(b.name, name):
            misses["hdx"].append(name)
            return
        rows.extend(_rows(b, record, summed=summed))

    for r in by_region:
        on_hdx(r, r["name"], summed=True)
    for r in records:
        if r["place_code"].count(".") == 2:  # Banadir is published whole: it is the region, already written
            on_hdx(r, r["district"], summed=False)

    matched = BoundaryMatcher(ISO, 1).assign([r["name"] for r in by_region])
    for r in by_region:
        if r["name"] in matched:
            rows.extend(_rows(matched[r["name"]], r, summed=True))
        else:
            misses["geoboundaries"].append(r["name"])
    logger.info("FSNAU: %d rows; no boundary for %s", len(rows), dict(misses))
    return rows, dict(misses)
