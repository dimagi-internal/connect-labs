"""The follow-up survey itself: what the firm asks, what it sends back, and how the owner reads it.

Two sides, kept apart on purpose:

* **The firm's side** knows only its list (``id, lat, lon``). It records one visit per household id
  (``validate_visit``) and sees its own progress (``firm_progress``): which ids it has visited. Nothing
  on this side takes or returns the key.
* **The owner's side** joins the firm's visits to the key (``monitor``): completion and the headline
  answers per group, each weighted back with the key's design weights.

``simulate_visits`` stands in for a real firm on a synthetic programme. It plays the households,
who know their own story, so it reads each household's group to give answers that fit it; what it
records is still only what a firm would send: the id, a point near the household and the answers.

The questions are a short, illustrative instrument for an RUTF community-screening programme
(screening, referral, treatment, recovery, satisfaction). The survey questions are out of scope for
the study design; this is enough to exercise the monitoring end to end.
"""

from __future__ import annotations

import math
import random
from datetime import datetime, timedelta, timezone

from connect_labs.microplans.followup.frame import GROUPS

YES, NO, DONT_KNOW = "yes", "no", "dont_know"

#: The instrument. ``when`` names the answer an earlier question must have for this one to be asked.
QUESTIONS = (
    {"id": "reached", "text": "Household found and agreed to the interview", "options": (YES, NO)},
    {
        "id": "not_reached",
        "text": "Why the interview did not happen",
        "options": ("not_home", "refused", "not_found"),
        "when": ("reached", NO),
    },
    {
        "id": "child_under5",
        "text": "A child under five lives here",
        "options": (YES, NO),
        "when": ("reached", YES),
    },
    {
        "id": "children_under5",
        "text": "How many children under five live here",
        "options": ("1", "2", "3", "4+"),
        "when": ("child_under5", YES),
    },
    {
        "id": "screened",
        "text": "A community worker measured a child's arm (MUAC) in the last six months",
        "options": (YES, NO, DONT_KNOW),
        "when": ("child_under5", YES),
    },
    {
        "id": "referred",
        "text": "The worker said the child needed treatment",
        "options": (YES, NO, DONT_KNOW),
        "when": ("screened", YES),
    },
    {
        "id": "received_rutf",
        "text": "The child received RUTF sachets",
        "options": (YES, NO, DONT_KNOW),
        "when": ("child_under5", YES),
    },
    {
        "id": "recovered",
        "text": "The child finished treatment and recovered",
        "options": (YES, "still_in_treatment", NO, DONT_KNOW),
        "when": ("received_rutf", YES),
    },
    {
        "id": "satisfaction",
        "text": "Satisfaction with the screening visit (1 = very unhappy, 5 = very happy)",
        "options": ("1", "2", "3", "4", "5"),
        "when": ("screened", YES),
    },
)
QUESTION_IDS = tuple(q["id"] for q in QUESTIONS)
_BY_ID = {q["id"]: q for q in QUESTIONS}

#: The headline shares the monitor reports, each over the households where it was asked.
HEADLINES = (
    ("reached", YES, "Interviewed"),
    ("screened", YES, "Child screened"),
    ("referred", YES, "Told to seek treatment"),
    ("received_rutf", YES, "Received RUTF"),
    ("recovered", YES, "Recovered (of those treated)"),
)

#: Below this many answers a share is shown but marked: too few to read as a finding.
FEW_ANSWERS = 20

#: Fields that exist only on the owner's side. Nothing returned to the firm may carry them.
KEY_FIELDS = ("group", "weight", "source", "worker")


class VisitError(ValueError):
    """A visit the firm cannot record, with a reason it can act on."""


def asked(question_id: str, answers: dict) -> bool:
    """Whether ``question_id`` applies, given the answers so far (its ``when`` chain holds)."""
    question = _BY_ID[question_id]
    when = question.get("when")
    if not when:
        return True
    parent, value = when
    return asked(parent, answers) and answers.get(parent) == value


def validate_visit(firm_ids, household_id: str, answers: dict) -> dict:
    """The clean answers for one visit, or ``VisitError``.

    ``firm_ids`` is the firm's own list of ids: a visit to an id not on it is refused. Answers must
    be one of each question's options, and only for questions that apply."""
    household_id = str(household_id or "").strip()
    if household_id not in set(firm_ids):
        raise VisitError(f"{household_id or 'A blank id'} is not on your household list.")
    if not isinstance(answers, dict):
        raise VisitError("Answers must be an object of question id to answer.")
    unknown = sorted(set(answers) - set(QUESTION_IDS))
    if unknown:
        raise VisitError(f"Unknown questions: {', '.join(unknown)}.")
    clean = {}
    for qid in QUESTION_IDS:
        if qid not in answers or answers[qid] in (None, ""):
            continue
        value = str(answers[qid])
        if value not in _BY_ID[qid]["options"]:
            raise VisitError(f"{qid}: {value!r} is not one of {', '.join(_BY_ID[qid]['options'])}.")
        clean[qid] = value
    if "reached" not in clean:
        raise VisitError("Say whether the household was reached.")
    for qid in list(clean):
        if not asked(qid, clean):
            raise VisitError(f"{qid} does not apply given the earlier answers.")
    return clean


def firm_progress(firm_rows: list[dict], visits: list[dict]) -> dict:
    """The firm's view of its own work: each id it was given, and whether it has visited it.

    Built from the firm list and the visits only. Returns ``{total, visited, households}``."""
    done = {v["household_id"]: v for v in visits}
    households = []
    for row in firm_rows:
        visit = done.get(row["id"])
        households.append(
            {
                "id": row["id"],
                "lat": row["lat"],
                "lon": row["lon"],
                "visited": visit is not None,
                "visited_at": visit.get("visited_at") if visit else None,
            }
        )
    return {
        "total": len(firm_rows),
        "visited": sum(1 for h in households if h["visited"]),
        "households": households,
    }


def _weighted_share(rows, question_id, value):
    """(weighted share, n asked) of households answering ``value``, among those asked and answering."""
    num = den = 0.0
    n = 0
    for weight, answers in rows:
        if not asked(question_id, answers) or question_id not in answers:
            continue
        if answers[question_id] == DONT_KNOW:
            continue
        den += weight
        n += 1
        if answers[question_id] == value:
            num += weight
    return (num / den if den else None), n


def _weighted_mean(rows, question_id):
    num = den = 0.0
    n = 0
    for weight, answers in rows:
        if question_id not in answers or not asked(question_id, answers):
            continue
        num += weight * float(answers[question_id])
        den += weight
        n += 1
    return (num / den if den else None), n


def monitor(key_rows: list[dict], visits: list[dict]) -> dict:
    """Completion and headline answers per group: the owner's monitoring view.

    Joins each visit to the key by household id. Shares and the satisfaction mean are weighted by
    the key's design weight (population over sample) and are over the households where the question
    was asked and answered (``dont_know`` left out). A visit to an id not in the key is counted under
    ``unmatched`` and nowhere else."""
    by_id = {row["id"]: row for row in key_rows}
    visits_by_group = {g: [] for g in GROUPS}
    unmatched = 0
    last = None
    for visit in visits:
        row = by_id.get(visit["household_id"])
        if row is None:
            unmatched += 1
            continue
        visits_by_group.setdefault(row["group"], []).append((float(row.get("weight") or 1.0), visit["answers"]))
        stamp = visit.get("visited_at")
        if stamp and (last is None or str(stamp) > str(last)):
            last = stamp
    assigned = {g: 0 for g in GROUPS}
    for row in key_rows:
        assigned[row["group"]] = assigned.get(row["group"], 0) + 1

    groups = []
    for group in GROUPS:
        rows = visits_by_group.get(group, [])
        headline = []
        for qid, value, label in HEADLINES:
            share, n = _weighted_share(rows, qid, value)
            headline.append({"question": qid, "label": label, "share": share, "n": n, "few": n < FEW_ANSWERS})
        sat, sat_n = _weighted_mean(rows, "satisfaction")
        visited = len(rows)
        groups.append(
            {
                "group": group,
                "assigned": assigned.get(group, 0),
                "visited": visited,
                "completion": (visited / assigned[group]) if assigned.get(group) else None,
                "headline": headline,
                "satisfaction": {"mean": sat, "n": sat_n},
            }
        )
    total_assigned = sum(assigned.values())
    total_visited = sum(g["visited"] for g in groups)
    return {
        "groups": groups,
        "total": {
            "assigned": total_assigned,
            "visited": total_visited,
            "completion": (total_visited / total_assigned) if total_assigned else None,
        },
        "unmatched": unmatched,
        "last_visit_at": last,
    }


# --- the simulated firm ------------------------------------------------------------------------

#: Each group's synthetic truth: the chance of each answer, given the questions before it applied.
#: Treated children mostly were screened, referred and got RUTF; the comparison ward mostly wasn't
#: reached by the programme at all. Illustrative numbers, for synthetic data only.
PROFILES = {
    "treated": {
        "reached": 0.90,
        "child_under5": 0.97,
        "screened": 0.92,
        "referred": 0.86,
        "received_rutf": 0.78,
        "recovered": 0.72,
        "satisfaction": 4.1,
    },
    "screened_not_treated": {
        "reached": 0.88,
        "child_under5": 0.95,
        "screened": 0.84,
        "referred": 0.06,
        "received_rutf": 0.04,
        "recovered": 0.6,
        "satisfaction": 3.8,
    },
    "intervention_area": {
        "reached": 0.85,
        "child_under5": 0.62,
        "screened": 0.55,
        "referred": 0.09,
        "received_rutf": 0.06,
        "recovered": 0.65,
        "satisfaction": 3.7,
    },
    "comparison_area": {
        "reached": 0.85,
        "child_under5": 0.63,
        "screened": 0.07,
        "referred": 0.15,
        "received_rutf": 0.02,
        "recovered": 0.55,
        "satisfaction": 3.2,
    },
}


def simulate_answers(group: str, rng: random.Random) -> dict:
    """One household's plausible answers, following the questions' skip logic."""
    profile = PROFILES[group]
    answers: dict = {}

    def coin(qid):
        return YES if rng.random() < profile[qid] else NO

    answers["reached"] = coin("reached")
    if answers["reached"] != YES:
        # DHS's non-response categories: nobody competent at home, refused, dwelling not found.
        roll = rng.random()
        answers["not_reached"] = "not_home" if roll < 0.6 else ("refused" if roll < 0.9 else "not_found")
        return answers
    answers["child_under5"] = coin("child_under5")
    if answers["child_under5"] != YES:
        return answers
    roll = rng.random()
    answers["children_under5"] = "1" if roll < 0.45 else ("2" if roll < 0.8 else ("3" if roll < 0.95 else "4+"))
    answers["screened"] = DONT_KNOW if rng.random() < 0.03 else coin("screened")
    if answers["screened"] == YES:
        answers["referred"] = coin("referred")
        mean = profile["satisfaction"]
        answers["satisfaction"] = str(min(5, max(1, round(rng.gauss(mean, 0.8)))))
    answers["received_rutf"] = coin("received_rutf")
    if answers["received_rutf"] == YES:
        roll = rng.random()
        if roll < profile["recovered"]:
            answers["recovered"] = YES
        elif roll < profile["recovered"] + 0.12:
            answers["recovered"] = "still_in_treatment"
        else:
            answers["recovered"] = NO
    return answers


def _jitter(lat, lon, rng, metres=6.0):
    """A point within a few metres of the household, as a phone's GPS would record it."""
    d_lat = rng.uniform(-metres, metres) / 111_320.0
    d_lon = rng.uniform(-metres, metres) / (111_320.0 * max(0.1, math.cos(math.radians(lat))))
    return round(lat + d_lat, 6), round(lon + d_lon, 6)


def simulate_visits(
    key_rows: list[dict],
    *,
    seed: int = 1,
    completion: float = 0.92,
    start: datetime | None = None,
    days: int = 12,
) -> list[dict]:
    """A simulated firm's visits: ``{household_id, lat, lon, visited_at, answers}`` per visit.

    Visits ``completion`` of the households, spread over ``days`` from ``start``. Same inputs, same
    visits. Each returned visit carries only what a firm sends."""
    rng = random.Random(seed)
    start = start or datetime.now(timezone.utc) - timedelta(days=days)
    out = []
    for row in sorted(key_rows, key=lambda r: r["id"]):
        if rng.random() >= completion:
            continue
        lat, lon = _jitter(float(row["lat"]), float(row["lon"]), rng)
        when = start + timedelta(days=rng.randrange(days), minutes=rng.randrange(8 * 60, 17 * 60))
        out.append(
            {
                "household_id": row["id"],
                "lat": lat,
                "lon": lon,
                "visited_at": when.isoformat(),
                "answers": simulate_answers(row["group"], rng),
            }
        )
    return out
