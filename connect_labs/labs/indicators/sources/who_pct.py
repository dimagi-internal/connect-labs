"""Deworming of pre-school children as programmes report it, from WHO's preventive chemotherapy (PCT) databank.

The CHC model's ``dw_cov`` (children 12-59 months dewormed in the last six months) is a DHS survey figure. Where a
country has no survey one, the model and Labs fell back to a stated median (46%). WHO publishes each country's
programme-reported STH treatment of pre-school children every year (the PCT databank, national only): the same kind of
figure the model already takes for vitamin A where no survey has one (``vitamin_a_two_dose``). So it is loaded as
``deworming_presac_admin``, the programme-reported counterpart of ``deworming_coverage``, and the CEA reads it where no
survey figure exists (``effectiveness.labs_inputs.ADMIN_FALLBACK``).

**What a value is.** WHO's "National coverage, Pre-SAC (%)": pre-school children treated over all pre-school children
requiring preventive chemotherapy for STH in the country, for the year. A country-year with several drug rounds repeats
the national figure on each row; it is read once. Values above 100% (double counting across rounds and partners) are
capped at 100 and the raw figure kept. Programme data, often higher than a survey finds.

Licence: WHO's terms for datasets ("royalty-free, worldwide, non-exclusive right to use, reproduce, extract,
download, copy, distribute, display or include the Datasets ... for public health purposes"; not "for or in
conjunction with the promotion of a commercial enterprise"), https://www.who.int/about/policies/publishing/data-policy
/terms-and-conditions. Attribution: WHO, PCT databank: soil-transmitted helminthiases, with the reporting countries.
"""

from __future__ import annotations

import io
import logging

import openpyxl

from connect_labs.labs.indicators import boundaries as boundary_set
from connect_labs.labs.indicators.africa import ISO_CODES
from connect_labs.labs.indicators.models import License, Source
from connect_labs.labs.indicators.sources.base import Row, http_get_bytes

logger = logging.getLogger(__name__)

URL = "https://apps.who.int/neglected_diseases/ntddata/data/STH_data.xlsx"
PORTAL = "https://www.who.int/teams/control-of-neglected-tropical-diseases/data-platforms/pct-databank"
TIMEOUT = 120
MEASURE = "deworming_presac_admin"
COLUMN = "National coverage, Pre-SAC (%)"


def fetch() -> bytes:
    logger.info("WHO PCT: fetching %s", URL)
    return http_get_bytes(URL, [], timeout=TIMEOUT)


def _num(v) -> float | None:
    if isinstance(v, int | float):
        return float(v)
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return None


def parse(xlsx: bytes, iso_codes: list[str] | None = None) -> dict[tuple[str, int], dict]:
    """``{(iso3, year): {"value" (percent, raw), "country"}}``: the first non-empty national pre-school figure per
    country-year."""
    wb = openpyxl.load_workbook(io.BytesIO(xlsx), read_only=True, data_only=True)
    ws = wb[wb.sheetnames[0]]
    rows = ws.iter_rows(values_only=True)
    head = [str(c).strip() if c is not None else "" for c in next(rows)]
    ix = {h: i for i, h in enumerate(head) if h}
    wanted = {c.upper() for c in iso_codes} if iso_codes else None
    out: dict[tuple[str, int], dict] = {}
    for r in rows:
        iso = str(r[ix["country_code"]] or "").strip().upper()
        year = _num(r[ix["year"]])
        v = _num(r[ix[COLUMN]])
        if not iso or year is None or v is None or (wanted is not None and iso not in wanted):
            continue
        out.setdefault((iso, int(year)), {"value": v, "country": r[ix["country"]]})
    return out


def load(iso_codes: list[str] | None = None, payload: bytes | None = None) -> list[Row]:
    payload = payload if payload is not None else fetch()
    got = parse(payload, iso_codes or ISO_CODES)
    countries = {
        b.iso_code: b for b in boundary_set.owned().filter(admin_level=0, iso_code__in=sorted({iso for iso, _ in got}))
    }
    rows = []
    for (iso, year), d in sorted(got.items()):
        b = countries.get(iso)
        if b is None:
            continue
        raw = d["value"]
        rows.append(
            Row(
                indicator=MEASURE,
                boundary=b,
                year=year,
                value=min(raw, 100.0),
                source=Source.WHO_PCT,
                source_ref=f"WHO PCT databank, STH {year} (programme-reported)",
                source_url=PORTAL,
                license_code=License.WHO_DATA,
                method=(
                    f"Pre-school children treated for soil-transmitted helminths in {year} over all pre-school "
                    "children requiring preventive chemotherapy, as the national programme reported it to WHO "
                    "(national coverage). Programme data, not a survey; capped at 100%."
                ),
                extra={"raw_coverage": round(raw, 2)},
            )
        )
    logger.info("WHO PCT: %d national pre-school deworming rows", len(rows))
    return rows
