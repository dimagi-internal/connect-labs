"""The CHC RoofTop WA Picker's downloads, from the squares the page drew and the keys picked on it.

Any square may be picked, whether or not it meets the rules (the user's choice, 2026-12-17: the rules
guide the pick, they do not forbid one). Each pick is checked against the rules again here
(``select.why_not_eligible``) and the detail file says, per row, whether it meets them and why not.

- **Connect upload** (``connect_rows``): Connect's work-area import columns
  (``microplans.core.workarea.CSV_HEADERS``), one row per picked square with its original slug,
  boundary, buildings and ``select.EXPECTED_VISITS`` (3) expected visits, the most household
  surveys a worker may do there. As in WA Revisit R2's file, the Ward column writes spaces as
  underscores and Implementation Area keeps the ward's name.
- **Detail** (``detail_rows``): the same squares with what each round recorded and the neighbours'
  statuses, for checking the pick.
"""

from __future__ import annotations

from connect_labs.microplans.rooftop import select


class PickError(ValueError):
    """A pick that is not in the pulled data; the message says so."""


STATUS_ORDER = [select.CHILD_FOUND, select.NCF, select.INACCESSIBLE, select.NOT_VISITED]


def picked_squares(squares: list[dict], keys: list[str]) -> list[dict]:
    """The picked squares, once each, by ward and then Child Found, NCF, Inaccessible, Not visited."""
    by_key = {s["key"]: s for s in squares}
    unknown = [k for k in keys if k not in by_key]
    if unknown:
        raise PickError(f"{len(unknown)} picked work area(s) are not in this data; pull the data again")
    picked = [by_key[k] for k in dict.fromkeys(keys)]
    return sorted(picked, key=lambda s: (s["ward_key"], STATUS_ORDER.index(s["status"]), s["slug"]))


def _wkt(ring) -> str:
    return "POLYGON ((" + ", ".join(f"{p[0]} {p[1]}" for p in ring) + "))"


def connect_rows(picked: list[dict]) -> tuple[list[str], list[dict]]:
    from connect_labs.microplans.core.workarea import CSV_HEADERS, WorkAreaPayload, to_csv_rows

    payloads = [
        WorkAreaPayload(
            slug=s["slug"],
            ward=s["ward"].strip().replace(" ", "_"),
            centroid_lon=s["lon"],
            centroid_lat=s["lat"],
            boundary_wkt=_wkt(s["ring"]) if s.get("ring") else "",
            building_count=s["buildings"],
            expected_visit_count=select.EXPECTED_VISITS,
            case_properties={"lga": s["lga"], "state": s["state"]},
            implementation_area=s["ward"],
            work_area_group=s["group"],
        )
        for s in picked
    ]
    return list(CSV_HEADERS.values()), to_csv_rows(payloads)


STATUS_LABELS = {
    select.CHILD_FOUND: "Child Found",
    select.NCF: "NCF",
    select.INACCESSIBLE: "Inaccessible",
    select.NOT_VISITED: "Not visited",
}


def detail_rows(picked: list[dict], rounds: list[dict], min_visits: int) -> tuple[list[str], list[dict]]:
    labels = [r.get("label") or f"Round {i}" for i, r in enumerate(rounds)]
    header = [
        "Ward",
        "Area Slug",
        "Picked as",
        "Meets the rules",
        "Service-delivery visits (all rounds)",
        "NCF visits (all rounds)",
        "Buildings",
    ]
    for label in labels:
        header += [
            f"{label} slug",
            f"{label} Connect status",
            f"{label} service-delivery visits",
            f"{label} NCF visits",
        ]
    header += ["Child Found neighbours", "NCF neighbours", "Inaccessible neighbours", "Not visited neighbours"]
    rows = []
    for s in picked:
        row = {
            "Ward": s["ward"],
            "Area Slug": s["slug"],
            "Picked as": STATUS_LABELS[s["status"]],
            "Meets the rules": select.why_not_eligible(s, min_visits) or "Yes",
            "Service-delivery visits (all rounds)": s["hsd"],
            "NCF visits (all rounds)": s["ncf"],
            "Buildings": s["buildings"],
        }
        by_round = {p["r"]: p for p in s["rounds"]}
        for i, label in enumerate(labels):
            p = by_round.get(i)
            row[f"{label} slug"] = p["slug"] if p else "(not in this round)"
            row[f"{label} Connect status"] = p["status"] if p else ""
            row[f"{label} service-delivery visits"] = p["hsd"] if p else ""
            row[f"{label} NCF visits"] = p["ncf"] if p else ""
        nbr = s.get("nbr", {})
        row["Child Found neighbours"] = nbr.get(select.CHILD_FOUND, 0)
        row["NCF neighbours"] = nbr.get(select.NCF, 0)
        row["Inaccessible neighbours"] = nbr.get(select.INACCESSIBLE, 0)
        row["Not visited neighbours"] = nbr.get(select.NOT_VISITED, 0)
        rows.append(row)
    return header, rows
