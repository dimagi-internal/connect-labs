"""UNICEF's global database, national: every survey's country figure (DHS, MICS and other national surveys), the
programme-reported vitamin A figure, and WHO/UNICEF's rotavirus vaccine coverage.

Why it exists. The DHS Program's API (``dhs.py``) carries DHS surveys only, so Labs never saw a MICS: Benin's ORS
coverage read 22.2% from its 2017-18 DHS while its 2021-22 MICS says 14.8%, and the CEA models (connect-cea-models,
which read this same warehouse) were the only place the newer figure lived. UNICEF's global database publishes each
country's national figure from every survey it has harmonised (DHS, MICS, MIS, SMART, national nutrition and family
health surveys), naming the survey on each figure. Loading it makes "the newest survey per indicator" span DHS and
MICS together: ``effectiveness.baseline.labs_national`` takes the newest across ``dhs_national`` and these rows.

Owner decision (Jon, 18 Dec 2026): "There should be no data the model has that labs doesn't also have, as the models
are all getting data from some publicly named source. If we lack that source in labs, go get it."

What is loaded (``SURVEY``, ``ADMIN``, ``WUENIC``), every year each country has, on the country boundary (ADM0):

* survey figures (``Source.UNICEF_SURVEY``): ORS (MNCH_ORS, the CHC model's ``ors``), zinc, care-seeking for
  diarrhoea, and exclusive breastfeeding (NT_BF_EXBF, the MBW model's ``ebf``). UNICEF publishes no survey vitamin A
  or deworming figure, so those stay DHS-only (``dhs.py``);
* vitamin A two-dose coverage as health ministries report it (``Source.UNICEF_ADMIN``, NT_VAS_TWODOSE): the CHC
  model's figure where a country has no survey one, so a different claim and a different source code;
* rotavirus vaccine coverage, WHO/UNICEF's annual estimate (``Source.WUENIC``, IM_ROTAC): the CHC model's rotavirus
  adjustment reads when the vaccine came in and today's coverage from it.

**A survey's year is the year its fieldwork began.** UNICEF dates a survey by the end (ORS) or the middle (exclusive
breastfeeding) of fieldwork; the DHS Program by its survey year, the start ("Benin DHS 2017-18" is 2017 there and
2018 here). Taking the start from the survey's own name (``survey_year``) puts the two on one clock, so the same
DHS from both sources ties and the DHS Program's own figure is kept (``labs_national`` prefers it on a tie), while a
MICS four years newer wins.

Licence: UNICEF datasets are CC BY 3.0 IGO.
"""

from __future__ import annotations

import csv
import io
import logging
import re

from connect_labs.labs.indicators import boundaries
from connect_labs.labs.indicators.africa import SCOPE
from connect_labs.labs.indicators.models import License, Source
from connect_labs.labs.indicators.sources.base import Row, http_get_bytes

logger = logging.getLogger(__name__)

DATA = "https://sdmx.data.unicef.org/ws/public/sdmxapi/rest/data/UNICEF,GLOBAL_DATAFLOW,1.0"
PORTAL = "https://data.unicef.org/resources/data_explorer/unicef_f/?ag=UNICEF&df=GLOBAL_DATAFLOW&dq={iso}.{code}"
TIMEOUT = 180

#: our measure -> UNICEF indicator, survey figures (one row per survey).
SURVEY = {
    "ors_coverage": "MNCH_ORS",
    "zinc_coverage": "MNCH_ZINC",
    "careseeking_diarrhoea": "MNCH_DIARCARE",
    "exclusive_breastfeeding": "NT_BF_EXBF",
}
#: programme-reported figures (one row per year).
ADMIN = {"vitamin_a_two_dose": "NT_VAS_TWODOSE"}
#: WHO/UNICEF immunisation estimates (one row per year).
WUENIC = {"rotavirus_vaccination": "IM_ROTAC"}

SOURCE_OF = {
    **dict.fromkeys(SURVEY, Source.UNICEF_SURVEY),
    **dict.fromkeys(ADMIN, Source.UNICEF_ADMIN),
    **dict.fromkeys(WUENIC, Source.WUENIC),
}
CODE_OF = {**SURVEY, **ADMIN, **WUENIC}

_YEAR = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
#: Surveys named as these are preferred when UNICEF holds two for one country and year.
_NAMED = ("demographic and health", "multiple indicator", "dhs", "mics", "démographique", "grappes", "indicadores")


def fetch(code: str, iso_codes: list[str]) -> list[dict]:
    """Every observation of one indicator for these countries, both sexes, as CSV rows."""
    key = f"{'+'.join(sorted(iso_codes))}.{code}._T"
    payload = http_get_bytes(f"{DATA}/{key}", [("format", "csv")], timeout=TIMEOUT)
    return list(csv.DictReader(io.StringIO(payload.decode("utf-8-sig"))))


def survey_year(rec: dict) -> int | None:
    """The year a survey's fieldwork began: the earliest year named in its coverage period or its name that is no later
    than UNICEF's own year for it and at most three before (a citation's publication year is later, so it never
    counts); else UNICEF's year."""
    try:
        t = int(str(rec.get("TIME_PERIOD") or "")[:4])
    except ValueError:
        return None
    for field in ("COVERAGE_TIME", "REF_PERIOD", "DATA_SOURCE"):
        years = [int(y) for y in _YEAR.findall(rec.get(field) or "") if t - 3 <= int(y) <= t]
        # "2017-18" names its start in four digits and its end in two: the four-digit year is the start
        if years:
            return min(years)
    return t


def _survey_name(rec: dict) -> str:
    return " ".join((rec.get("DATA_SOURCE") or "").split())


def _named(rec: dict) -> bool:
    low = _survey_name(rec).lower()
    return any(w in low for w in _NAMED)


def _float(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def rows_for(measure: str, records: list[dict], adm0: dict) -> list[Row]:
    """Rows for one measure from UNICEF's CSV records: one per country and year (a survey's start year for a survey
    measure), both sexes and all ages only."""
    code, source = CODE_OF[measure], SOURCE_OF[measure]
    is_survey = measure in SURVEY
    best: dict[tuple[str, int], dict] = {}
    for rec in records:
        if rec.get("INDICATOR") != code or rec.get("SEX") not in ("_T", None, ""):
            continue
        if rec.get("AGE") not in (None, "", "_T", "Y0T4", "M12T23", "M0T5", "Y0", "M6T59"):
            continue
        value = _float(rec.get("OBS_VALUE"))
        iso = (rec.get("REF_AREA") or "").upper()
        if value is None or iso not in adm0:
            continue
        year = survey_year(rec) if is_survey else _int(rec.get("TIME_PERIOD"))
        if year is None:
            continue
        key = (iso, year)
        held = best.get(key)
        # two figures for one country and year: a named DHS or MICS over another survey, else the first
        if held is not None and (_named(held) or not _named(rec)):
            continue
        best[key] = {**rec, "_value": value, "_year": year}
    out = []
    for (iso, year), rec in sorted(best.items()):
        name = _survey_name(rec)
        # the common name first: a boundary's own can be formal ("The Republic of Benin")
        country = SCOPE.get(iso) or getattr(adm0[iso], "name", None) or iso
        label = _label(name, country, rec, code, year) if is_survey else _admin_label(source, rec, year)
        out.append(
            Row(
                indicator=measure,
                boundary=adm0[iso],
                year=year,
                value=rec["_value"],
                ci_low=_float(rec.get("LOWER_BOUND")),
                ci_high=_float(rec.get("UPPER_BOUND")),
                source=source,
                source_ref=label[:200],
                source_url=PORTAL.format(iso=iso, code=code),
                license_code=License.CC_BY_3_IGO,
                method=(
                    f"UNICEF global database ({code}), {iso}'s national figure"
                    + (f" from {name}" if name else "")
                    + (
                        f"; stored against the year its fieldwork began ({year}; UNICEF dates it "
                        f"{str(rec.get('TIME_PERIOD'))[:4]})."
                        if is_survey
                        else f", {year}."
                    )
                ),
                extra={
                    "unicef_indicator": code,
                    "survey": name or None,
                    "unicef_year": _int(rec.get("TIME_PERIOD")),
                    "coverage_time": rec.get("COVERAGE_TIME") or rec.get("REF_PERIOD") or None,
                    "obs_status": rec.get("OBS_STATUS") or None,
                    "sample_weighted": _float(rec.get("WGTD_SAMPL_SIZE")),
                    "kind": "survey" if is_survey else ("admin" if source == Source.UNICEF_ADMIN else "estimate"),
                },
            )
        )
    return out


def _int(v) -> int | None:
    try:
        return int(str(v)[:4])
    except (TypeError, ValueError):
        return None


#: Short names for the surveys a reader knows, from the long name UNICEF carries.
_KINDS = (
    ("multiple indicator cluster", "MICS"),
    ("grappes à indicateurs multiples", "MICS"),
    ("grappes a indicateurs multiples", "MICS"),
    ("indicadores múltiplos", "MICS"),
    ("demographic and health", "DHS"),
    ("démographique et de santé", "DHS"),
    ("demographique et de sante", "DHS"),
    ("national family health survey", "NFHS"),
    ("smart", "SMART survey"),
)


def _label(name: str, country: str, rec: dict, code: str, year: int) -> str:
    """ "Benin MICS 2021-22 (UNICEF)": the survey a reader can look up, its fieldwork years, and where it was read."""
    low = name.lower()
    kind = next((k for phrase, k in _KINDS if phrase in low), None)
    end = _int(rec.get("TIME_PERIOD"))
    span = f"{year}-{str(end)[2:]}" if end and end > year else str(year)
    if kind:
        return f"{country} {kind} {span} (UNICEF {code})".strip()
    return f"{name[:140]} ({span}, UNICEF {code})" if name else f"{country} survey {span} (UNICEF {code})"


def _admin_label(source: str, rec: dict, year: int) -> str:
    name = _survey_name(rec)
    if source == Source.WUENIC:
        return f"WUENIC {year}" + (f" ({name})" if name else "")
    what = CODE_OF_ADMIN_LABEL.get(rec.get("INDICATOR"), rec.get("INDICATOR"))
    return f"UNICEF {what} {year} (administrative data)"


CODE_OF_ADMIN_LABEL = {"NT_VAS_TWODOSE": "vitamin A two-dose coverage"}


def load(measure: str, iso_codes: list[str] | None = None, records: list[dict] | None = None) -> list[Row]:
    """One measure's national rows for these countries (every country with a boundary when none are named)."""
    qs = boundaries.owned().filter(admin_level=0)
    if iso_codes:
        qs = qs.filter(iso_code__in=[c.upper() for c in iso_codes])
    adm0 = {b.iso_code: b for b in qs}
    if not adm0:
        return []
    if records is None:
        records = fetch(CODE_OF[measure], list(adm0))
    rows = rows_for(measure, records, adm0)
    logger.info("UNICEF %s (%s): %d rows across %d countries", measure, CODE_OF[measure], len(rows),
                len({r.boundary.iso_code for r in rows}))  # fmt: skip
    return rows
