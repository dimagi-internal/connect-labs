"""IHME Local Burden of Disease (LBD) estimates, read on our own boundaries. INTERNAL TESTING ONLY.

IHME's LBD releases are 5 km modelled surfaces with a 95% uncertainty interval per cell: neonatal, infant and
under-five mortality (LMIC 2000-2017), ORS coverage among children with diarrhoea (LMIC 2000-2017), under-five
diarrhoea mortality (Africa 2000-2015) and exclusive breastfeeding of infants under six months (Africa 2000-2017).
They are a second, modelled source below the country beside the one survey Labs holds per region, with an interval
on every place, which is what the CEA's survey rules ("most confident", "blend") need there
(``effectiveness.labs_inputs.choose``, ``effectiveness.baseline``).

**Licence: internal testing only** (owner decision, Jon, 19 Dec 2026: "we do have a way to download from IHME that
we've already been doing, continue doing that we are only using it for internal testing"). The files are downloaded
from GHDx signed in as ACE's IHME account under IHME's Free-of-Charge Non-commercial User Agreement, which does not
allow letting others download the data or building a similar dataset without IHME's written permission. So every row
carries ``License.IHME_INTERNAL`` (in ``NON_COMMERCIAL``), the rows are kept out of the indicator export, the
methodology's source list and the published snapshot (``EXCLUDED_FROM_EXPORT``), and nothing presents them as cleared
for external use. Source line IHME asks for: "Source: Institute for Health Metrics and Evaluation. Used with
permission. All rights reserved."

**What a value is.** The rasters are aggregated on geoBoundaries ADM0-2 (the boundaries Labs owns) outside Labs, by
``scripts/lbd_aggregate.py`` in this source's data folder, because the files need a signed-in download that the
server cannot make. A place's figure is the population-weighted mean of its cells, the weight derived from LBD's own
layers as ``malaria_atlas`` does with MAP's (deaths over probability of death gives births; diarrhoea deaths over the
death rate gives children). Lower and upper are the same weighted mean of the lower and upper surfaces: cell intervals
are not independent, so this is a conservative (wide) interval. Checked against IHME's own state tables for Nigeria:
newborn mortality, diarrhoea deaths and breastfeeding agree to within rounding; ORS runs 1.7 points below IHME's on
average (35 states, at most 5.5), inside its interval (see the README). Values are stored in Labs' units: mortality per
1,000 live births, diarrhoea deaths per 100,000 children under five, coverage in percent.

**Stored under their own codes** (``lbd_*``), never the survey indicators': nothing that reads ``nmr`` or
``ors_coverage`` picks up a modelled 2017 figure unasked. The CEA reads them only as candidates beside the survey.

**Placement.** A place is matched to our boundary by its geoBoundaries ``shapeID``; a boundary loaded from an earlier
geoBoundaries build has a different id, so the fallback is the boundary's name at the same level
(``base.BoundaryMatcher``). Anything that matches neither is reported and left out.
"""

from __future__ import annotations

import csv
import gzip
import logging
from collections import defaultdict
from pathlib import Path

from connect_labs.labs.indicators import boundaries as boundary_set
from connect_labs.labs.indicators.models import License, Source
from connect_labs.labs.indicators.sources.base import BoundaryMatcher, Row

logger = logging.getLogger(__name__)

DATA = Path(__file__).resolve().parents[3] / "effectiveness" / "data" / "sources" / "ihme_lbd"
CSV = DATA / "lbd_on_geoboundaries.csv.gz"

#: The aggregated indicator in the file -> our code, its release, record and what it measures.
MEASURES = {
    "nmr": ("lbd_nmr", "IHME LBD LMIC child mortality 2000-2017", "neonatal mortality per 1,000 live births"),
    "imr": ("lbd_imr", "IHME LBD LMIC child mortality 2000-2017", "infant mortality per 1,000 live births"),
    "u5mr": ("lbd_u5mr", "IHME LBD LMIC child mortality 2000-2017", "under-five mortality per 1,000 live births"),
    "ors_coverage": (
        "lbd_ors_coverage",
        "IHME LBD LMIC oral rehydration therapy 2000-2017",
        "children under five with diarrhoea given ORS, percent",
    ),
    # Global 2000-2019 (2019) everywhere but Nigeria, which keeps Africa 2000-2015 (2015): the 2019 release's Nigeria
    # mortality layer carries its prevalence values (README). The row's year says which.
    "u5_diarrhoea_mortality": (
        "lbd_u5_diarrhoea_mortality",
        "IHME LBD under-5 diarrhoea (Global 2000-2019; Nigeria Africa 2000-2015)",
        "under-five diarrhoea deaths per 100,000 children a year",
    ),
    "exclusive_breastfeeding": (
        "lbd_exclusive_breastfeeding",
        "IHME LBD Africa exclusive breastfeeding 2000-2017",
        "infants under six months exclusively breastfed, percent",
    ),
}
CODES = tuple(m[0] for m in MEASURES.values())
#: Survey indicator -> the LBD code that is its modelled counterpart (the CEA's candidates).
COUNTERPART = {k: v[0] for k, v in MEASURES.items()}
RECORD = "https://ghdx.healthdata.org/series/ihme-local-burden-disease-lbd"
SOURCE_LINE = "Source: Institute for Health Metrics and Evaluation. Used with permission. All rights reserved."


def read(path: Path = CSV) -> list[dict]:
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def rows_for(records: list[dict], boundaries: list, matchers: dict | None = None) -> tuple[list[Row], list[str]]:
    """Rows for the records whose place is one of ``boundaries`` (by shapeID, else by name at its level)."""
    by_id = {(b.iso_code, b.admin_level, b.boundary_id): b for b in boundaries}
    by_country = {(b.iso_code, 0): b for b in boundaries if b.admin_level == 0}
    matchers = matchers if matchers is not None else {}
    out: list[Row] = []
    misses: list[str] = []
    for r in records:
        iso, lvl = r["iso3"], int(r["admin_level"])
        b = by_id.get((iso, lvl, r["shape_id"])) or (by_country.get((iso, 0)) if lvl == 0 else None)
        if b is None and lvl > 0:
            key = (iso, lvl)
            if key not in matchers:
                matchers[key] = BoundaryMatcher(iso, lvl)
            b = matchers[key].match(r["shape_name"])
        if b is None:
            misses.append(f"{iso} ADM{lvl} {r['shape_name']}")
            continue
        code, release, what = MEASURES[r["indicator"]]
        out.append(
            Row(
                indicator=code,
                boundary=b,
                year=int(r["year"]),
                value=float(r["value"]),
                ci_low=float(r["lower"]),
                ci_high=float(r["upper"]),
                source=Source.IHME_LBD,
                source_ref=f"{release} ({r['year']}), internal testing only",
                source_url=RECORD,
                license_code=License.IHME_INTERNAL,
                method=(
                    f"IHME Local Burden of Disease, {what}, {r['year']}: the population-weighted mean of the 5 km "
                    f"surface's {r['cells']} cells inside this boundary (weights from LBD's own count and rate "
                    "layers); the interval is the same mean of the 95% lower and upper surfaces. Modelled, not "
                    f"measured. Internal testing only (owner decision, 19 Dec 2026). {SOURCE_LINE}"
                ),
                extra={
                    "cells": int(r["cells"]),
                    "interval_level": 0.95,
                    "internal_only": True,
                    "shape_id": r["shape_id"],
                },
            )
        )
    return out, misses


def stale(rows: list[Row], isos: list[str]):
    """This source's rows in ``isos`` that the file no longer carries (a release replaced by a newer one, so its year
    changed): deleted after the load, so an old year never lingers beside the new one."""
    from connect_labs.labs.indicators.models import IndicatorValue

    keep = {(r.indicator, r.boundary.pk, r.year) for r in rows}
    qs = IndicatorValue.objects.filter(source=Source.IHME_LBD, iso_code__in=isos).values_list(
        "pk", "indicator", "boundary_id", "year"
    )
    return [pk for pk, ind, bid, year in qs if (ind, bid, year) not in keep]


def load(iso_codes: list[str] | None = None, path: Path = CSV) -> list[Row]:
    records = read(path)
    if iso_codes:
        wanted = {c.upper() for c in iso_codes}
        records = [r for r in records if r["iso3"] in wanted]
    isos = sorted({r["iso3"] for r in records})
    bs = list(boundary_set.owned().filter(iso_code__in=isos).defer("geometry"))
    rows, misses = rows_for(records, bs)
    by_iso = defaultdict(int)
    for m in misses:
        by_iso[m.split()[0]] += 1
    logger.info("IHME LBD: %d rows, %d places unmatched (%s)", len(rows), len(misses), dict(by_iso))
    return rows
