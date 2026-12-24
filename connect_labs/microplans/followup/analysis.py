"""A follow-up study's final dataset and its analysis.

**The dataset** is one row per issued household: its group, ward arm, batch and cluster from the
key; the interview's outcome, enumerator, date and length; every answer; whether it was back-checked
and whether the back check agreed; the fieldwork checks that flagged it; and two weights:

* ``design_weight``: the key's weight (population over sample), set when the household was drawn;
* ``final_weight``: the design weight adjusted for non-response within the household's group
  (the group's design weight over all issued households, divided by its sum over the households
  interviewed), so the interviewed households stand for the whole group. Households not
  interviewed get 0.

Cleaning rules, all recorded in the codebook: one record per household (the latest visit; earlier
attempts are counted in ``attempts``); answers only for questions that applied (the instrument's
skip logic); "don't know" kept as a value but left out of every share; interviews the checks flagged
(too short, GPS far from the household, an enumerator whose back checks disagree) are KEPT and
marked, so an analyst can run the estimates without them. Interviews opened to be redone (``team.py``)
are different: the redone one replaces the first, and one that could not be redone is ``doubtful``. Its
answers stay in the row, but it is weighted like a household nobody interviewed.

**The analysis**:

* every headline share by group, weighted with ``final_weight``, with a 95% confidence interval by
  Taylor linearisation of the ratio estimator, clusters = the rooftop sample's PSUs (the list
  groups are simple random samples: each household is its own cluster), and the design effect;
* intervention ward minus comparison ward for each headline, with its 95% interval and a two-sided
  p-value (independent samples);
* the treated and screened-not-treated groups against what the programme recorded for them: the
  programme's record says every treated child was screened and referred for treatment, and every
  screened-not-treated child was screened and not referred; the households say how often that
  matches.

Pure: rows in, plain dicts out.
"""

from __future__ import annotations

import csv
import io
import math
from collections import defaultdict

from connect_labs.microplans.followup import survey

ARM_OF_GROUP = {
    "treated": "intervention",
    "screened_not_treated": "intervention",
    "intervention_area": "intervention",
    "comparison_area": "comparison",
}

GROUP_LABELS = {
    "treated": "Treated (programme list)",
    "screened_not_treated": "Screened, not treated (programme list)",
    "intervention_area": "Intervention ward (rooftop sample)",
    "comparison_area": "Comparison ward (rooftop sample)",
}

#: What the programme's records say about each list group, question by question.
PROGRAMME_RECORD = {
    "treated": {"screened": survey.YES, "referred": survey.YES, "received_rutf": survey.YES},
    "screened_not_treated": {"screened": survey.YES, "referred": survey.NO, "received_rutf": survey.NO},
}

Z95 = 1.959964


def _codebook() -> list[dict]:
    rows = [
        ("household_id", "Household id on the firm's list (blind: says nothing about the group)", "text", ""),
        ("group", "Sample group", "category", ", ".join(GROUP_LABELS)),
        ("arm", "Ward arm", "category", "intervention, comparison"),
        ("batch", "Batch the household was issued in", "integer", ""),
        ("cluster", "Sampling cluster (rooftop PSU; list households are their own cluster)", "text", ""),
        ("design_weight", "Design weight: population over sample, from the draw", "number", ""),
        (
            "final_weight",
            "Design weight adjusted for non-response within the group; 0 if not interviewed",
            "number",
            "",
        ),
        (
            "outcome",
            "Result of the last attempt",
            "category",
            "completed, not_home, refused, not_found, not_attempted, doubtful (to be redone and not redone)",
        ),
        ("attempts", "Visits recorded for the household", "integer", ""),
        ("enumerator", "Enumerator who made the last attempt", "text", ""),
        ("visit_date", "Date of the last attempt (UTC)", "date", ""),
        ("interview_minutes", "Form opened to form finished", "number", ""),
        ("gps_offset_m", "Distance from the household's point to where the form was finished, metres", "number", ""),
    ]
    rows += [
        ("redone", "This interview replaces an earlier one that was in doubt", "yes/no", ""),
        ("first_enumerator", "Who made the interview it replaces", "text", ""),
    ]
    for q in survey.QUESTIONS:
        if q["id"] == "reached":
            continue
        when = q.get("when")
        note = f"asked when {when[0]} = {when[1]}" if when else ""
        rows.append((q["id"], q["text"], "category", ", ".join(q["options"]) + (f" ({note})" if note else "")))
    rows += [
        ("backchecked", "Somebody other than the enumerator re-visited the household", "yes/no", ""),
        ("backcheck_agrees", "The back check's answers to the stable questions matched", "yes/no/blank", ""),
        ("flag_short", "Interview under 10 minutes", "yes/no", ""),
        ("flag_gps_far", "Form finished more than 15 m from the household", "yes/no", ""),
        ("flag_enumerator_backcheck", "The enumerator's back checks disagree on over 10%", "yes/no", ""),
    ]
    return [{"variable": v, "label": lab, "type": t, "values": vals} for v, lab, t, vals in rows]


ANSWER_FIELDS = [q["id"] for q in survey.QUESTIONS if q["id"] != "reached"]


def dataset(
    key_rows: list[dict],
    issued_keys: set,
    survey_visits: list[dict],
    backcheck_rows: list[dict],
    backcheck_visits: list[dict],
    enumerator_flags: dict,
    *,
    first_visits: list[dict] | None = None,
    doubtful: set | None = None,
) -> dict:
    """The cleaned final dataset (one row per issued household) and its codebook. ``survey_visits`` are the
    ones the results stand on; ``first_visits`` the interviews as first made, which back checks re-asked;
    ``doubtful`` the households whose interview should have been redone and was not."""
    from connect_labs.microplans.followup import fieldwork_monitor as fm
    from connect_labs.microplans.followup.recurring import STABLE_QUESTIONS, checked_visit, latest_visits

    issued = [r for r in key_rows if (int(r.get("quarter") or 0), int(r.get("batch") or 0)) in issued_keys]
    attempts = defaultdict(int)
    for v in survey_visits:
        attempts[v.get("household_id")] += 1 + int(bool(v.get("redone")))
    latest = latest_visits(survey_visits)
    first = latest_visits(first_visits) if first_visits is not None else latest
    doubtful = doubtful or set()
    bc_by_hh = {r["household_id"]: r for r in backcheck_rows}
    bc_latest = latest_visits(backcheck_visits)

    # Non-response adjustment within group.
    w_all, w_done = defaultdict(float), defaultdict(float)
    for r in issued:
        w = float(r.get("weight") or 1.0)
        w_all[r["group"]] += w
        v = latest.get(r["id"])
        if v and (v.get("answers") or {}).get("reached") == survey.YES and r["id"] not in doubtful:
            w_done[r["group"]] += w
    rows = []
    for r in sorted(issued, key=lambda r: r["id"]):
        v = latest.get(r["id"])
        a = (v or {}).get("answers") or {}
        outcome = (
            "not_attempted"
            if v is None
            else ("completed" if a.get("reached") == survey.YES else (a.get("not_reached") or "not_home"))
        )
        if outcome == "completed" and r["id"] in doubtful:
            outcome = "doubtful"
        w = float(r.get("weight") or 1.0)
        final = w * (w_all[r["group"]] / w_done[r["group"]]) if outcome == "completed" and w_done[r["group"]] else 0.0
        minutes = fm._minutes(v) if v else None
        offset = fm._offset_m(v, r) if v else None
        bcr = bc_by_hh.get(r["id"])
        bcv = bc_latest.get(bcr["id"]) if bcr else None
        checked = checked_visit(bcr, first, latest) if bcr else None
        if (v or {}).get("redone") and checked is not v:
            bcv = None  # it re-asked the interview this one replaces
        agrees = ""
        was = (checked or {}).get("answers") or {}
        if bcv and (bcv.get("answers") or {}).get("reached") == survey.YES and was.get("reached") == survey.YES:
            compared = [
                q
                for q, _ in STABLE_QUESTIONS
                if q in was and q in bcv["answers"] and survey.DONT_KNOW not in (was[q], bcv["answers"][q])
            ]
            if compared:
                agrees = "yes" if all(was[q] == bcv["answers"][q] for q in compared) else "no"
        enum = (v or {}).get("enumerator") or ""
        row = {
            "household_id": r["id"],
            "group": r["group"],
            "arm": ARM_OF_GROUP.get(r["group"], ""),
            "batch": int(r.get("batch") or 0),
            "cluster": str(r.get("source")) if r["group"].endswith("_area") else r["id"],
            "design_weight": round(w, 4),
            "final_weight": round(final, 4),
            "outcome": outcome,
            "attempts": attempts.get(r["id"], 0),
            "enumerator": enum,
            "visit_date": str((v or {}).get("visited_at") or "")[:10],
            "interview_minutes": round(minutes, 1) if minutes is not None and outcome == "completed" else "",
            "gps_offset_m": round(offset, 1) if offset is not None else "",
            "redone": "yes" if (v or {}).get("redone") else "no",
            "first_enumerator": (first.get(r["id"]) or {}).get("enumerator") or "" if (v or {}).get("redone") else "",
            "backchecked": "yes" if bcv else "no",
            "backcheck_agrees": agrees,
            "flag_short": (
                "yes" if minutes is not None and outcome == "completed" and minutes < fm.SHORT_FLOOR_MIN else "no"
            ),
            "flag_gps_far": "yes" if offset is not None and offset > fm.GPS_AWAY_M else "no",
            "flag_enumerator_backcheck": "yes" if enumerator_flags.get(enum) else "no",
        }
        for q in ANSWER_FIELDS:
            row[q] = a.get(q, "") if outcome in ("completed", "doubtful") or q == "not_reached" else ""
        rows.append(row)
    return {"rows": rows, "codebook": _codebook()}


def _columns() -> list[str]:
    return [c["variable"] for c in _codebook()]


def dataset_csv(rows: list[dict]) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=_columns(), extrasaction="ignore")
    writer.writeheader()
    for r in rows:
        writer.writerow(r)
    return buf.getvalue()


def codebook_csv(codebook: list[dict]) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=["variable", "label", "type", "values"])
    writer.writeheader()
    for r in codebook:
        writer.writerow(r)
    return buf.getvalue()


# --- estimation --------------------------------------------------------------------------------


def weighted_share(rows: list[dict], question: str, value: str) -> dict:
    """The weighted share answering ``value`` among households asked and answering (not "don't
    know"), with a 95% CI by linearisation over clusters, and the design effect."""
    data = [
        (float(r["final_weight"]), r["cluster"], 1.0 if r[question] == value else 0.0)
        for r in rows
        if r["outcome"] == "completed" and r.get(question) not in ("", None, survey.DONT_KNOW)
    ]
    n = len(data)
    if not n:
        return {"share": None, "low": None, "high": None, "n": 0, "deff": None}
    sw = sum(w for w, _, _ in data)
    if not sw:
        return {"share": None, "low": None, "high": None, "n": n, "deff": None}
    p = sum(w * y for w, _, y in data) / sw
    z = defaultdict(float)
    for w, c, y in data:
        z[c] += w * (y - p)
    k = len(z)
    var = (k / (k - 1)) * sum(v * v for v in z.values()) / (sw * sw) if k > 1 else 0.0
    se = math.sqrt(var)
    srs = p * (1 - p) / n if n > 1 else None
    return {
        "share": p,
        "low": max(0.0, p - Z95 * se),
        "high": min(1.0, p + Z95 * se),
        "se": se,
        "n": n,
        "clusters": k,
        "deff": (var / srs) if srs else None,
    }


def _p_value(z: float) -> float:
    return math.erfc(abs(z) / math.sqrt(2))


def analyse(rows: list[dict]) -> dict:
    """Estimates by group, intervention vs comparison, and the list groups against the programme."""
    by_group = defaultdict(list)
    for r in rows:
        by_group[r["group"]].append(r)
    estimates = []
    for g in GROUP_LABELS:
        rs = by_group.get(g, [])
        done = sum(1 for r in rs if r["outcome"] == "completed")
        out = {
            "group": g,
            "label": GROUP_LABELS[g],
            "issued": len(rs),
            "interviewed": done,
            "response_rate": (
                (done / sum(1 for r in rs if r["outcome"] != "not_attempted"))
                if any(r["outcome"] != "not_attempted" for r in rs)
                else None
            ),
            "indicators": [],
        }
        for qid, value, label in survey.HEADLINES:
            if qid == "reached":
                continue
            out["indicators"].append({"question": qid, "label": label, **weighted_share(rs, qid, value)})
        estimates.append(out)
    comparison = []
    inter = {i["question"]: i for e in estimates if e["group"] == "intervention_area" for i in e["indicators"]}
    comp = {i["question"]: i for e in estimates if e["group"] == "comparison_area" for i in e["indicators"]}
    for qid, _value, label in survey.HEADLINES:
        a, b = inter.get(qid), comp.get(qid)
        if not a or not b or a["share"] is None or b["share"] is None:
            continue
        diff = a["share"] - b["share"]
        se = math.sqrt((a.get("se") or 0) ** 2 + (b.get("se") or 0) ** 2)
        comparison.append(
            {
                "question": qid,
                "label": label,
                "intervention": a["share"],
                "comparison": b["share"],
                "difference": diff,
                "low": diff - Z95 * se,
                "high": diff + Z95 * se,
                "p_value": _p_value(diff / se) if se else None,
                "n_intervention": a["n"],
                "n_comparison": b["n"],
            }
        )
    records = []
    for g, expected in PROGRAMME_RECORD.items():
        rs = [r for r in by_group.get(g, []) if r["outcome"] == "completed"]
        for qid, value in expected.items():
            asked = [r for r in rs if r.get(qid) not in ("", None)]
            known = [r for r in asked if r[qid] != survey.DONT_KNOW]
            match = sum(1 for r in known if r[qid] == value)
            est = weighted_share(rs, qid, value)
            records.append(
                {
                    "group": g,
                    "label": GROUP_LABELS[g],
                    "question": qid,
                    "record_says": value,
                    "asked": len(asked),
                    "answered": len(known),
                    "matches": match,
                    "share_matching": est["share"],
                    "low": est["low"],
                    "high": est["high"],
                }
            )
    interviewed = sum(e["interviewed"] for e in estimates)
    return {
        "estimates": estimates,
        "comparison": comparison,
        "programme_records": records,
        "interviewed": interviewed,
        "issued": len(rows),
        "method": (
            "Shares weighted by final_weight (design weight adjusted for non-response within each group), among "
            "households asked and answering; 95% intervals by Taylor linearisation over clusters (rooftop PSUs; list "
            "households are their own cluster); differences treat the two ward samples as independent. Flagged "
            "interviews are kept; ones that had to be redone and were not are left out."
        ),
    }
