"""Rebuild the DAH-by-country extracts in this folder from IHME's DAH Database CSV.

Usage: python build_extract.py <IHME_DAH_DATABASE_*.CSV> <base-year two digits> <first year> <last year> <out.csv>

Reads the ISO3 list from ../ihme_gbd2023/shared/population_2023.csv (the 63 countries).
Follows the IHME user guide: drop rows with elim_ch == 1 (double-counted transfers between
channels), read "-" (a nonzero value under $500, shown rounded) as 0, then sum. Values stay in
thousands of constant US$ of the base year, as published; nothing is rounded here.
"""

import csv
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
ISO_FILE = HERE.parent / "ihme_gbd2023" / "shared" / "population_2023.csv"

# Output column -> health-focus-area / program-area code in the database (prefix of "<code>_dah_<yy>").
AREA_COLUMNS = {
    "dah_rmh": "rmh",
    "dah_rmh_fp": "rmh_fp",
    "dah_rmh_mh": "rmh_mh",
    "dah_rmh_other": "rmh_other",
    "dah_rmh_hss_other": "rmh_hss_other",
    "dah_rmh_hss_hrh": "rmh_hss_hrh",
    "dah_rmh_hss_me": "rmh_hss_me",
    "dah_nch": "nch",
    "dah_nch_cnn": "nch_cnn",
    "dah_nch_cnv": "nch_cnv",
    "dah_nch_other": "nch_other",
    "dah_nch_hss_other": "nch_hss_other",
    "dah_nch_hss_hrh": "nch_hss_hrh",
    "dah_nch_hss_me": "nch_hss_me",
}
GATES_SOURCES = {
    "BMGF",
    "Gates Foundation",
}  # BMGF in the 2024 release, "Gates Foundation" from 2025
USA_SOURCES = {"United_States"}


def num(value: str) -> float:
    value = value.strip()
    if value in ("", "-"):
        return 0.0
    return float(value)


def fmt(value: float) -> str:
    return str(int(value)) if value.is_integer() else repr(value)


def main() -> None:
    src, yy, first, last, out = (
        sys.argv[1],
        sys.argv[2],
        int(sys.argv[3]),
        int(sys.argv[4]),
        sys.argv[5],
    )
    with ISO_FILE.open() as fh:
        gbd_names = {row["iso3"]: row["location_name"] for row in csv.DictReader(fh)}
    iso3 = sorted(gbd_names)
    total_col = f"dah_{yy}"
    sums: dict[tuple[str, int], dict[str, float]] = defaultdict(
        lambda: defaultdict(float)
    )
    counts: dict[tuple[str, int], dict[str, int]] = defaultdict(
        lambda: defaultdict(int)
    )
    names: dict[str, str] = {}
    with open(src, newline="") as fh:
        for row in csv.DictReader(fh):
            iso = row["recipient_isocode"]
            year = int(row["year"])
            if (
                iso not in iso3
                or not first <= year <= last
                or row["elim_ch"].strip() != "0"
            ):
                continue
            key = (iso, year)
            names[iso] = row["recipient_country"]
            total = num(row[total_col])
            acc = sums[key]
            acc["dah_total"] += total
            if row["source"] in GATES_SOURCES:
                acc["dah_from_gates"] += total
            elif row["source"] in USA_SOURCES:
                acc["dah_from_usa"] += total
            else:
                acc["dah_from_other"] += total
            for col, code in AREA_COLUMNS.items():
                acc[col] += num(row[f"{code}_dah_{yy}"])
            counts[key]["rows"] += 1
            counts[key]["prelim_rows"] += row["prelim_est"].strip() == "1"
    value_cols = [
        "dah_total",
        "dah_rmnch",
        *AREA_COLUMNS,
        "dah_from_gates",
        "dah_from_usa",
        "dah_from_other",
    ]
    with open(out, "w", newline="") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(
            [
                "iso3",
                "recipient_country",
                "year",
                *value_cols,
                "source_rows",
                "preliminary_rows",
            ]
        )
        for iso in iso3:
            for year in range(first, last + 1):
                key = (iso, year)
                if key not in sums:
                    writer.writerow(
                        [
                            iso,
                            names.get(iso, gbd_names[iso]),
                            year,
                            *[""] * len(value_cols),
                            0,
                            0,
                        ]
                    )
                    continue
                acc = dict(sums[key])
                acc["dah_rmnch"] = acc["dah_rmh"] + acc["dah_nch"]
                writer.writerow(
                    [
                        iso,
                        names[iso],
                        year,
                        *[fmt(acc.get(c, 0.0)) for c in value_cols],
                        counts[key]["rows"],
                        counts[key]["prelim_rows"],
                    ]
                )


if __name__ == "__main__":
    main()
