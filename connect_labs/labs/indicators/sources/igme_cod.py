"""Under-five diarrhoea deaths per 100,000 children, from UN IGME's cause-of-death estimates (CA CODE) and WPP.

The CHC cost-effectiveness model's death rate (connect-cea-models ``data/pull_data.py``): UN IGME / CA CODE under-five
diarrhoea deaths for a country and year (UNICEF SDMX dataflow ``CME_CAUSE_OF_DEATH``, ``DEATHS.DIARRHOEAL._T.Y0T4``),
divided by UN WPP 2024's under-five population for the same year (medium variant, ``PopTotal`` of age group 0-4),
times 100,000. Benin 2024: 2,954 deaths over 2,200,874 children = 134.22, the model's figure exactly.

Labs held the published model's copy of this figure only (``effectiveness/sources.py``'s ``igme`` family read the
spec). Owner decision (Jon, 18 Dec 2026): "There should be no data the model has that labs doesn't also have ... If we
lack that source in labs, go get it." So Labs now holds the series itself, every year IGME publishes, with IGME's own
bounds on the deaths carried to the rate (``ci_low`` / ``ci_high``; WPP publishes no interval, so the population is
taken as given).

Licence: UNICEF / UN IGME data CC BY 3.0 IGO; UN WPP CC BY 3.0 IGO.
"""

from __future__ import annotations

import csv
import gzip
import io
import logging

from connect_labs.labs.indicators import boundaries
from connect_labs.labs.indicators.models import License, Source
from connect_labs.labs.indicators.sources.base import Row, http_get_bytes

logger = logging.getLogger(__name__)

MEASURE = "u5_diarrhoea_mortality"
COD = "https://sdmx.data.unicef.org/ws/public/sdmxapi/rest/data/UNICEF,CME_CAUSE_OF_DEATH,1.0"
WPP_RELEASE = "WPP2024"
WPP_POP5 = (
    "https://population.un.org/wpp/assets/Excel%20Files/1_Indicator%20(Standard)/CSV_FILES/"
    "WPP2024_PopulationByAge5GroupSex_Medium.csv.gz"
)
PORTAL = "https://childmortality.org/causes-of-death/data?refArea={iso}"
TIMEOUT = 300
FIRST_YEAR = 2000


def fetch_deaths(iso_codes: list[str]) -> list[dict]:
    key = f"{'+'.join(sorted(iso_codes))}.DEATHS.DIARRHOEAL._T.Y0T4"
    payload = http_get_bytes(f"{COD}/{key}", [("format", "csv")], timeout=TIMEOUT)
    return list(csv.DictReader(io.StringIO(payload.decode("utf-8-sig"))))


def fetch_population() -> bytes:
    logger.info("WPP: fetching %s", WPP_POP5)
    return http_get_bytes(WPP_POP5, [], timeout=TIMEOUT)


def parse_population(payload: bytes, iso_codes: set[str], years: set[int]) -> dict[tuple[str, int], float]:
    """``{(iso3, year): children under five}`` from WPP's population by five-year age group (thousands to persons)."""
    out: dict[tuple[str, int], float] = {}
    text = io.TextIOWrapper(gzip.GzipFile(fileobj=io.BytesIO(payload)), encoding="utf-8-sig")
    for row in csv.DictReader(text):
        if row.get("AgeGrp") != "0-4" or row.get("Variant", "Medium") != "Medium":
            continue
        iso = (row.get("ISO3_code") or "").upper()
        if iso not in iso_codes:
            continue
        try:
            year, pop = int(row["Time"]), float(row["PopTotal"]) * 1000.0
        except (KeyError, TypeError, ValueError):
            continue
        if year in years:
            out[(iso, year)] = pop
    return out


def _float(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def rows_for(deaths: list[dict], population: dict[tuple[str, int], float], adm0: dict) -> list[Row]:
    rows = []
    for rec in deaths:
        iso = (rec.get("REF_AREA") or "").upper()
        if rec.get("INDICATOR") != "DEATHS" or rec.get("CAUSE_OF_DEATH") != "DIARRHOEAL" or iso not in adm0:
            continue
        if rec.get("SEX") != "_T" or rec.get("AGE_GROUP") != "Y0T4":
            continue
        try:
            year = int(str(rec["TIME_PERIOD"])[:4])
        except (KeyError, ValueError):
            continue
        d, pop = _float(rec.get("OBS_VALUE")), population.get((iso, year))
        if d is None or not pop or year < FIRST_YEAR:
            continue
        lo, hi = _float(rec.get("LOWER_BOUND")), _float(rec.get("UPPER_BOUND"))
        rate = d / pop * 100_000
        rows.append(
            Row(
                indicator=MEASURE,
                boundary=adm0[iso],
                year=year,
                value=rate,
                ci_low=lo / pop * 100_000 if lo is not None else None,
                ci_high=hi / pop * 100_000 if hi is not None else None,
                source=Source.IGME_COD,
                source_ref=f"UN IGME / CA CODE {year} (deaths); UN {WPP_RELEASE} (population)",
                source_url=PORTAL.format(iso=iso),
                license_code=License.CC_BY_3_IGO,
                method=(
                    f"UN IGME / CA CODE under-five diarrhoea deaths, {year} ({d:,.0f}; UNICEF SDMX "
                    "CME_CAUSE_OF_DEATH), "
                    f"divided by UN {WPP_RELEASE}'s under-five population for {year} ({pop:,.0f}, medium variant), "
                    "x 100,000. The bounds are IGME's on the deaths over the same population."
                ),
                extra={
                    "deaths": d,
                    "deaths_low": lo,
                    "deaths_high": hi,
                    "population_u5": pop,
                    "population_release": WPP_RELEASE,
                    "series": rec.get("SERIES_NAME") or "CA CODE",
                },
            )
        )
    return rows


def load(iso_codes: list[str] | None = None, deaths: list[dict] | None = None, population: bytes | None = None):
    qs = boundaries.owned().filter(admin_level=0)
    if iso_codes:
        qs = qs.filter(iso_code__in=[c.upper() for c in iso_codes])
    adm0 = {b.iso_code: b for b in qs}
    if not adm0:
        return []
    deaths = deaths if deaths is not None else fetch_deaths(list(adm0))
    years = {int(str(r["TIME_PERIOD"])[:4]) for r in deaths if str(r.get("TIME_PERIOD", ""))[:4].isdigit()}
    pop = parse_population(population if population is not None else fetch_population(), set(adm0), years)
    rows = rows_for(deaths, pop, adm0)
    logger.info("IGME CA CODE: %d rows across %d countries", len(rows), len({r.boundary.iso_code for r in rows}))
    return rows
