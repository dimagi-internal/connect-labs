"""Capability and Quality: two scores that decide who a round counts as credible.

A round that sets `credible_scores` in its goals (`goals.py`) stops reading
"credible" from the AI review's recommendation. Instead every applicant that
answered a follow-up form gets two scores, each 1 to 5:

    Capability   can it run the work now (workers it has managed, services it
                 has delivered, its footing, its readiness)
    Quality      how good its plan is (managing 100 workers, fit with the
                 program, its approach to quality, ...)

Each score is made of parts with weights; the AI reads the application and the
follow-ups and gives every part 1-5, one line on why, and the applicant's own
words it rests on, or no score when nothing the applicant was asked bears on it
(a CHC follow-up question for a KC applicant). A score is the weighted mean of
its scored parts, to one decimal; a part with no score drops out with its
weight. Credible is both scores at or above their pass marks. Applicants with no
follow-up form are not scored and are never credible.

The same reading notes distinctive properties: the round's list (women-led,
serves nomadic communities...) and anything else the AI finds worth a look,
each with the words it rests on. They are tags: they never change a score.

The rubric is data on the round, never in a template:

    credible_scores = {
        "capability": {"pass": 2, "parts": [{id, name, weight, strong, followup}]},
        "quality":    {"pass": 3, "parts": [...]},
        "properties": [{key, label, means}],
    }

`strong` says what a 5 looks like; `followup` marks a part asked only on the
follow-up forms. Each score's weights add up to 100.

The model is called in one place, `read_text`, so a test stubs it there. The
Review tab's Credible step draws these (`views.review_page`); its button and the
MCP tool `marketplace_round_credibility_run` run `run`.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from functools import lru_cache

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

SKILL = "labs-credibility"
SCORES = (("capability", "Capability"), ("quality", "Quality"))
LABELS = dict(SCORES)
MAX_PARTS = 12
MAX_PROPERTIES = 16
# How many applicants the model reads at once.
WORKERS = 6
# Seconds one reading may take before it is given up and reported as failed. A reading takes
# about 30 seconds; without a limit a call Anthropic never answers holds its worker for the
# SDK's ten minutes, times its retries, and a run of hundreds stalls on its last few.
CALL_TIMEOUT = 120
_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")

INSTRUCTIONS = """You read one organisation's application to a call for partners, and the follow-up forms it
answered afterwards. Score it on every part you are given, from 1 to 5:

5  everything the part's "5 looks like" names, specific and checkable (places, numbers, names)
4  most of it, specific
3  some of it, with some specifics
2  named, but vague or general
1  nothing, or a claim with nothing behind it

Give no score (null) only when nothing the organisation was asked bears on the part: a follow-up question it
was never sent, or a form for another program. A question it was asked and left blank or answered badly is a
1, not null.

For each part: one line (at most 30 words) on why, and `quote`: the organisation's own words the score rests
on, copied exactly (at most 30 words), or empty when there are none.

Then the distinctive properties: for each property in the list that the answers clearly show, its key and the
words that show it. Note also, with key "other", up to three other things about the organisation that stand
out and that a reviewer choosing partners would want to know (a short label of at most six words, and the
words that show it). Only what the answers say: never guess from a name or a country.
Write in plain English."""


class PartScore(BaseModel):
    part_id: str
    score: int | None = Field(default=None, ge=1, le=5)
    why: str = Field(default="", description="One line, at most 30 words.")
    quote: str = Field(default="", description="The organisation's own words, copied exactly.")


class FoundProperty(BaseModel):
    key: str
    label: str = Field(default="", description="For key 'other': a short label.")
    quote: str = ""


class Reading(BaseModel):
    parts: list[PartScore]
    properties: list[FoundProperty] = Field(default_factory=list)


# --- The rubric ---------------------------------------------------------------


def normalise(raw) -> dict:
    """`credible_scores` as stored. Refuses what could only mislead: unknown keys, weights not adding to 100."""
    if not isinstance(raw, dict):
        raise ValidationError("credible_scores must be an object.")
    unknown = sorted(set(raw) - {"capability", "quality", "properties"})
    if unknown:
        raise ValidationError(f"credible_scores: unknown keys {', '.join(unknown)}")
    out: dict = {}
    seen: set[str] = set()
    for key, label in SCORES:
        score = raw.get(key)
        if not isinstance(score, dict):
            raise ValidationError(f"credible_scores.{key} must be an object with pass and parts.")
        try:
            pass_mark = round(float(score.get("pass")), 1)
        except (TypeError, ValueError):
            raise ValidationError(f"credible_scores.{key}.pass must be a number from 1 to 5.") from None
        if not 1 <= pass_mark <= 5:
            raise ValidationError(f"credible_scores.{key}.pass must be from 1 to 5.")
        parts = score.get("parts")
        if not isinstance(parts, list) or not parts or len(parts) > MAX_PARTS:
            raise ValidationError(f"credible_scores.{key}.parts must list 1 to {MAX_PARTS} parts.")
        clean = []
        for p in parts:
            if not isinstance(p, dict):
                raise ValidationError(f"Each {label} part must be an object.")
            pid = str(p.get("id") or "").strip().lower()
            if not _ID.match(pid) or pid in seen:
                raise ValidationError(f"{label} part id {pid!r} must be short, lower case and used once.")
            seen.add(pid)
            name = str(p.get("name") or "").strip()
            strong = str(p.get("strong") or "").strip()
            if not name or not strong:
                raise ValidationError(f"{label} part {pid!r} needs a name and what a 5 looks like (strong).")
            raw_weight = p.get("weight")
            try:
                weight = int(raw_weight)
            except (TypeError, ValueError):
                raise ValidationError(f"{label} part {pid!r}: weight must be a whole number.") from None
            if isinstance(raw_weight, bool) or float(raw_weight) != weight:
                raise ValidationError(f"{label} part {pid!r}: weight must be a whole number.")
            if weight <= 0:
                raise ValidationError(f"{label} part {pid!r}: weight must be above 0.")
            clean.append(
                {"id": pid, "name": name, "weight": weight, "strong": strong, "followup": bool(p.get("followup"))}
            )
        total = sum(p["weight"] for p in clean)
        if total != 100:
            raise ValidationError(f"{label} weights add up to {total}, not 100.")
        out[key] = {"pass": pass_mark, "parts": clean}
    props = raw.get("properties") or []
    if not isinstance(props, list) or len(props) > MAX_PROPERTIES:
        raise ValidationError(f"credible_scores.properties must list at most {MAX_PROPERTIES} properties.")
    keys: set[str] = set()
    out["properties"] = []
    for p in props:
        if not isinstance(p, dict):
            raise ValidationError("Each property must be an object.")
        pkey = str(p.get("key") or "").strip().lower()
        if not _ID.match(pkey) or pkey in keys or pkey == "other":
            raise ValidationError(f"Property key {pkey!r} must be short, lower case, used once, and not 'other'.")
        keys.add(pkey)
        plabel = str(p.get("label") or "").strip()
        if not plabel:
            raise ValidationError(f"Property {pkey!r} needs a label.")
        out["properties"].append({"key": pkey, "label": plabel, "means": str(p.get("means") or "").strip()})
    return out


def rubric_of(round_) -> dict | None:
    """The round's rubric, or None when the round reads credible from its review."""
    return (round_.goals or {}).get("credible_scores") or None


def rubric_hash(rubric: dict) -> str:
    """What a score was given on: a change to a part, a weight, a follow-up flag or a property asks for a re-score.

    Pass marks are left out: credible is decided when read, so changing one needs no re-score.
    """
    scored = {
        k: [{x: p[x] for x in ("id", "name", "weight", "strong", "followup")} for p in rubric[k]["parts"]]
        for k, _ in SCORES
    }
    scored["properties"] = rubric.get("properties") or []
    return hashlib.sha256(json.dumps(scored, sort_keys=True).encode()).hexdigest()[:16]


def rule(rubric: dict) -> str:
    """What credible means on the round, in the words the page shows."""
    c, q = rubric["capability"]["pass"], rubric["quality"]["pass"]
    return f"answered a follow-up, Capability {c:g}+ and Quality {q:g}+"


def combine(parts: dict, rubric_parts: list[dict]) -> float | None:
    """The weighted mean of the scored parts, to one decimal; None when none scored."""
    total = weight = 0.0
    for p in rubric_parts:
        value = parts.get(p["id"])
        if isinstance(value, (int, float)):
            total += value * p["weight"]
            weight += p["weight"]
    return round(total / weight, 1) if weight else None


# --- Reading one applicant ----------------------------------------------------


def model_name() -> str:
    from connect_labs.solicitations import ai_review

    return ai_review.model_name()


@lru_cache(maxsize=1)
def _agent():
    from pydantic_ai import Agent
    from pydantic_ai.settings import ModelSettings

    # No model: each run is given one, on the API key in force then.
    return Agent(
        output_type=Reading,
        instructions=INSTRUCTIONS,
        model_settings=ModelSettings(max_tokens=3500, temperature=0, timeout=CALL_TIMEOUT),
    )


def read_text(prompt: str) -> Reading:
    """One applicant's reading. The one place that calls the model."""
    from connect_labs.ai import claude

    return _agent().run_sync(prompt, model=claude.model(model_name())).output


BLANK = "(left blank)"


def _answers(round_, response, blanks: bool = False) -> list[tuple[str, str]]:
    """The application's answered questions, contact details left out; `blanks` keeps those asked and left blank."""
    from connect_labs.marketplace import responses as sheet_responses
    from connect_labs.solicitations.answers import answer_text
    from connect_labs.solicitations.past_calls import form_questions

    # Only the questions this applicant's own form asked: a round that ran several forms
    # holds every form's questions, and another form's are not blanks of this one.
    questions = form_questions(round_, response)
    personal = sheet_responses.personal_question_ids(questions)
    answers = response.responses or {}
    out = []
    for q in questions:
        if q.get("id") in personal:
            continue
        text = str(answer_text(answers.get(q.get("id"), "")) or "").strip()
        if text or blanks:
            out.append((str(q.get("text") or q.get("question_text") or q.get("id")), text or BLANK))
    return out


def _left_blank(round_, followup: dict) -> list[str]:
    """The follow-up form's questions this applicant was asked and left blank (contact details left out)."""
    from connect_labs.marketplace import responses as sheet_responses

    form = next((f for f in round_.followup_forms or [] if f.get("key") == followup.get("form")), None)
    if not form:
        return []
    questions = (form.get("questions") or [])[1:]
    personal = sheet_responses.personal_question_ids(questions)
    answered = {a["question"] for a in followup["answers"]}
    return [q["text"] for q in questions if q["id"] not in personal and q.get("text") not in answered]


def build_prompt(round_, rubric: dict, response, followups: list[dict]) -> str:
    """What the model reads: the parts, the properties, the application, then its follow-ups."""
    lines = [f"# Call: {round_.title}", ""]
    for key, label in SCORES:
        lines.append(f"## {label} parts")
        for p in rubric[key]["parts"]:
            where = " Asked only on some follow-up forms." if p["followup"] else ""
            lines.append(f"- id `{p['id']}`: {p['name']}. 5 looks like: {p['strong']}.{where}")
        lines.append("")
    lines.append("## Distinctive properties")
    for p in rubric.get("properties") or []:
        lines.append(f"- `{p['key']}`: {p['label']}" + (f". {p['means']}" if p["means"] else ""))
    lines += ["- `other`: anything else that stands out, with a short label", "", "## The application"]
    # A question asked and left blank is marked, so it scores low rather than dropping out as never asked.
    for question, text in _answers(round_, response, blanks=True):
        lines += [f"### {question}", text, ""]
    for f in followups:
        lines += [f"## Follow-up form answered after applying: {f['program']}", ""]
        for a in f["answers"]:
            lines += [f"### {a['question']}", a["answer"], ""]
        for question in _left_blank(round_, f):
            lines += [f"### {question}", BLANK, ""]
    return "\n".join(lines)


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().lower()


def _cited(quote: str, source: str) -> str:
    """The quote, if the applicant really wrote it; empty otherwise, so nothing is put in their mouth."""
    quote = str(quote or "").strip().strip('"“”').strip()
    if len(quote) < 3:
        return ""
    return quote if _squash(quote) in source else ""


def _record(rubric: dict, reading: Reading, source: str) -> dict:
    """A reading as stored: only the rubric's parts and properties, quotes checked against the answers."""
    known = {p["id"] for key, _ in SCORES for p in rubric[key]["parts"]}
    parts, notes = {}, {}
    for s in reading.parts:
        if s.part_id in known and s.part_id not in parts:
            parts[s.part_id] = s.score
            notes[s.part_id] = {"why": s.why.strip()[:400], "quote": _cited(s.quote, source)[:400]}
    labels = {p["key"]: p["label"] for p in rubric.get("properties") or []}
    found, others = [], 0
    for p in reading.properties:
        quote = _cited(p.quote, source)
        key = p.key.strip().lower()
        if not quote:
            continue
        if key in labels and all(f["key"] != key for f in found):
            found.append({"key": key, "label": labels[key], "quote": quote[:400], "found": "rubric"})
        elif key == "other" and p.label.strip() and others < 3:
            others += 1
            found.append({"key": "other", "label": p.label.strip()[:60], "quote": quote[:400], "found": "ai"})
    return {
        "parts": parts,
        "notes": notes,
        "properties": found,
        "capability": combine(parts, rubric["capability"]["parts"]),
        "quality": combine(parts, rubric["quality"]["parts"]),
    }


# --- Running it ---------------------------------------------------------------


def _applicants(round_) -> list[dict]:
    """The round page's applicants, one per organisation, with their follow-ups."""
    from connect_labs.marketplace import followup_responses, queries

    applicants = queries.round_applicants(round_, queries.first_service_by_org_name())
    followup_responses.attach(round_, applicants)
    return applicants


def _save(round_, response, record: dict, digest: str, model: str, user, replace: bool = False):
    """Replace the organisation's standing score with this one, all or nothing.

    The round row is locked first, so two runs take turns: the second sees the first's
    score, whichever of the organisation's submissions either scored. Without `replace`,
    a score already standing on this rubric (saved by a run that got there first) is kept
    and None returned.
    """
    from connect_labs.solicitations.local_models import CredibilityScore, Solicitation

    with transaction.atomic():
        Solicitation.objects.select_for_update().filter(pk=round_.pk).first()
        now = timezone.now()
        standing = CredibilityScore.objects.filter(solicitation=round_)
        if response.llo_entity_id:
            standing = standing.filter(response__llo_entity_id=response.llo_entity_id)
        else:
            standing = standing.filter(response=response)
        if not replace and standing.filter(rubric_hash=digest).exists():
            return None
        standing.update(superseded_at=now)
        return CredibilityScore.objects.create(
            solicitation=round_,
            response=response,
            rubric_hash=digest,
            model=model,
            scored_by=user if getattr(user, "pk", None) else None,
            scored_at=now,
            **record,
        )


def run(user, round_, response_ids=None, replace: bool = False, limit: int | None = None) -> dict:
    """Score every applicant with a follow-up that has no current score (or those in `response_ids`).

    Runs as `user`, who must review the round. An applicant scored on the rubric as it
    stands is skipped unless `replace`; one scored on an earlier rubric is scored again.
    A failure on one applicant never stops the rest. Returns {scored, skipped, failed, model}.
    """
    from connect_labs.marketplace import followup_responses
    from connect_labs.solicitations import access

    if not access.can_set_round_criteria(user, round_):
        raise PermissionDenied("Only those who review this round may score it.")
    rubric = rubric_of(round_)
    if not rubric:
        raise ValueError("This round has no credible_scores in its goals: set them with marketplace_round_goals_set.")
    applicants = _applicants(round_)
    attach(round_, applicants, rubric)
    wanted = {int(r) for r in response_ids or []}
    todo, skipped = [], []
    for a in applicants:
        c = a["credibility"]
        pk = a["response"].pk
        if wanted and pk not in wanted:
            continue
        if not c["eligible"]:
            if wanted:
                skipped.append({"response_id": pk, "why": "answered no follow-up form"})
            continue
        if c["scored"] and not c["stale"] and not replace:
            skipped.append({"response_id": pk, "why": "already scored on this rubric (replace=true redoes it)"})
            continue
        todo.append(a)
    if limit:
        todo = todo[: max(0, int(limit))]

    followups = followup_responses.answers_for(round_, [a["response"] for a in todo])
    jobs = []
    for a in todo:
        response = a["response"]
        mine = followups.get(response.pk, [])
        prompt = build_prompt(round_, rubric, response, mine)
        source = _squash(
            " ".join(t for _, t in _answers(round_, response))
            + " "
            + " ".join(x["answer"] for f in mine for x in f["answers"])
        )
        jobs.append((a, prompt, source))

    model = model_name()
    digest = rubric_hash(rubric)
    out = {"slug": round_.slug, "model": model, "scored": [], "skipped": skipped, "failed": []}
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = {pool.submit(read_text, prompt): (a, source) for a, prompt, source in jobs}
        for future in as_completed(futures):
            a, source = futures[future]
            response = a["response"]
            try:
                record = _record(rubric, future.result(), source)
            except Exception as e:  # noqa: BLE001 -- one applicant's model error must not stop the rest
                logger.exception("credibility reading failed on response %s", response.pk)
                out["failed"].append({"response_id": response.pk, "error": f"{type(e).__name__}: {e}"[:300]})
                continue
            try:
                score = _save(round_, response, record, digest, model, user, replace=replace)
            except Exception as e:  # noqa: BLE001 -- the old score stands; report it and go on
                logger.exception("credibility save failed on response %s", response.pk)
                out["failed"].append({"response_id": response.pk, "error": f"{type(e).__name__}: {e}"[:300]})
                continue
            if score is None:
                out["skipped"].append({"response_id": response.pk, "why": "scored by another run meanwhile"})
                continue
            out["scored"].append(
                {
                    "response_id": response.pk,
                    "score_id": score.pk,
                    "capability": score.capability,
                    "quality": score.quality,
                }
            )
    return out


# --- Reading the scores back --------------------------------------------------


def credible(capability, quality, rubric: dict) -> tuple[bool, list[str]]:
    """Whether the two scores pass, and which fall short."""
    short = []
    if capability is None or capability < rubric["capability"]["pass"]:
        short.append("capability")
    if quality is None or quality < rubric["quality"]["pass"]:
        short.append("quality")
    return not short, short


def attach(round_, applicants: list[dict], rubric: dict | None = None) -> None:
    """Give each applicant `credibility`: whether it can be scored, its scores, parts and properties.

    A score is found by organisation, from any of its submissions, as its follow-ups are.
    `credible` is True or False for a scored applicant, None for one waiting or not eligible.
    """
    from connect_labs.marketplace import followup_responses
    from connect_labs.solicitations.local_models import CredibilityScore

    rubric = rubric or rubric_of(round_)
    if not rubric:
        return
    if applicants and "followups" not in applicants[0]:
        followup_responses.attach(round_, applicants)
    digest = rubric_hash(rubric)
    by_org: dict = {}
    by_response: dict = {}
    scores = CredibilityScore.objects.filter(solicitation=round_).select_related("response")
    for s in scores.defer("response__responses").order_by("scored_at"):
        by_response[s.response_id] = s
        if s.response.llo_entity_id:
            by_org[s.response.llo_entity_id] = s
    names = {p["id"]: (key, p) for key, _ in SCORES for p in rubric[key]["parts"]}
    for a in applicants:
        org = a.get("org")
        s = by_org.get(org.pk) if org else by_response.get(a["response"].pk)
        eligible = bool(a.get("followups"))
        c = {
            "eligible": eligible,
            "scored": s is not None,
            "capability": None,
            "quality": None,
            "credible": None,
            "short_on": [],
            "parts": [],
            "properties": [],
            "stale": False,
            "scored_at": None,
        }
        if s is not None and eligible:
            ok, short = credible(s.capability, s.quality, rubric)
            asked = sum(1 for v in s.parts.values() if v is not None)
            c.update(
                {
                    "capability": s.capability,
                    "quality": s.quality,
                    "credible": ok,
                    "short_on": short,
                    "stale": s.rubric_hash != digest,
                    "scored_at": s.scored_at,
                    "properties": list(s.properties or []),
                    "asked": {
                        key: (
                            sum(1 for p in rubric[key]["parts"] if s.parts.get(p["id"]) is not None),
                            len(rubric[key]["parts"]),
                        )
                        for key, _ in SCORES
                    },
                    "parts_scored": asked,
                    "parts": [
                        {
                            "score": key,
                            "id": pid,
                            "name": p["name"],
                            "weight": p["weight"],
                            "value": s.parts.get(pid),
                            "why": (s.notes.get(pid) or {}).get("why", ""),
                            "quote": (s.notes.get(pid) or {}).get("quote", ""),
                        }
                        for pid, (key, p) in names.items()
                    ],
                }
            )
        c["state"] = _state(c)
        c["sort"] = _sort(c)
        a["credibility"] = c


# What the round's table says of an applicant, and its filter offers, in this order.
STATES = {"yes": "Credible", "no": "Not credible", "waiting": "Not scored yet", "none": "No follow-up"}


def _state(c: dict) -> str:
    if not c["eligible"]:
        return "none"
    if not c["scored"]:
        return "waiting"
    return "yes" if c["credible"] else "no"


def _sort(c: dict) -> str:
    """Sorts credible first, then not credible, not scored and no follow-up; the higher scores first in each."""
    total = (c["capability"] or 0) + (c["quality"] or 0)
    return f"{list(STATES).index(c['state'])}-{10 - total:05.2f}"


def state_counts(applicants: list[dict]) -> list[dict]:
    """The table's credible filter: each state, its label and how many applicants are in it."""
    found = [a["credibility"]["state"] for a in applicants if "credibility" in a]
    return [{"key": key, "label": label, "count": found.count(key)} for key, label in STATES.items()]


def filter_rows(applicants: list[dict], state: str = "") -> list[dict]:
    """The applicants in one of `STATES`. Any other value filters nothing."""
    if state not in STATES:
        return applicants
    return [a for a in applicants if (a.get("credibility") or {}).get("state") == state]


def summary(applicants: list[dict]) -> dict:
    """The Credible step's header counts."""
    eligible = [a for a in applicants if a["credibility"]["eligible"]]
    scored = [a for a in eligible if a["credibility"]["scored"]]
    yes = sum(1 for a in scored if a["credibility"]["credible"])
    return {
        "applicants": len(applicants),
        "eligible": len(eligible),
        "scored": len(scored),
        "waiting": len(eligible) - len(scored),
        "stale": sum(1 for a in scored if a["credibility"]["stale"]),
        "credible": yes,
        "not_credible": len(scored) - yes,
        "no_followup": len(applicants) - len(eligible),
    }


FILTERS = ("q", "credible", "short", "program", "country", "sort", "dir")
# What the table sorts on, and the direction each starts in: names A to Z, scores highest first.
SORTS = {"name": "asc", "capability": "desc", "quality": "desc"}


def filters_from(params) -> dict:
    return {k: str(params.get(k, "") or "").strip()[:200] for k in FILTERS}


def sorted_by(filters: dict) -> tuple[str, str]:
    """The column and direction these filters sort on; Quality, highest first, unless asked otherwise."""
    sort = filters.get("sort") if filters.get("sort") in SORTS else "quality"
    direction = filters.get("dir") if filters.get("dir") in ("asc", "desc") else SORTS[sort]
    return sort, direction


def table(applicants: list[dict], filters: dict, counts_for) -> list[dict]:
    """The applicants with a follow-up, filtered and sorted as the page asks.

    `counts_for(a)` gives the focus programs an applicant counts for (`goals.programs_counted`).
    """
    rows = [a for a in applicants if a["credibility"]["eligible"]]
    q = filters.get("q", "").lower()
    if q:
        rows = [a for a in rows if q in (a.get("name") or "").lower()]
    if filters.get("credible") in ("yes", "no"):
        want = filters["credible"] == "yes"
        rows = [a for a in rows if a["credibility"]["credible"] is want]
    elif filters.get("credible") == "waiting":
        rows = [a for a in rows if not a["credibility"]["scored"]]
    if filters.get("short") in ("capability", "quality"):
        rows = [a for a in rows if filters["short"] in a["credibility"]["short_on"] and a["credibility"]["scored"]]
    if filters.get("program"):
        rows = [a for a in rows if filters["program"] in counts_for(a)]
    if filters.get("country"):
        rows = [a for a in rows if (a.get("home_country") or "") == filters["country"]]
    sort, direction = sorted_by(filters)

    def name(a):
        return (a.get("name") or "").lower()

    if sort == "name":
        rows.sort(key=name, reverse=direction == "desc")
        return rows
    sign = -1 if direction == "desc" else 1
    other = "quality" if sort == "capability" else "capability"

    def key(a):
        # An applicant with no score goes last whichever way the scores run.
        first, second = a["credibility"][sort], a["credibility"][other]
        return (first is None, sign * (first or 0), second is None, sign * (second or 0), name(a))

    rows.sort(key=key)
    return rows


def properties(applicants: list[dict], rubric: dict, at_least: int = 3) -> dict:
    """Distinctive properties among scored applicants: how many have each, and how many of those are credible.

    The round's own properties always; the AI's other findings when at least `at_least` applicants share a label.
    """
    scored = [a for a in applicants if a["credibility"]["scored"] and a["credibility"]["eligible"]]
    base = sum(1 for a in scored if a["credibility"]["credible"])
    groups: dict = {}
    for p in rubric.get("properties") or []:
        groups[("rubric", p["key"])] = {"label": p["label"], "means": p["means"], "found": "rubric", "who": []}
    for a in scored:
        for p in a["credibility"]["properties"]:
            gk = ("rubric", p["key"]) if p["found"] == "rubric" else ("ai", p["label"].strip().lower())
            group = groups.setdefault(gk, {"label": p["label"], "means": "", "found": "ai", "who": []})
            if all(w["applicant"] is not a for w in group["who"]):
                group["who"].append({"applicant": a, "quote": p["quote"]})
    out = []
    for group in groups.values():
        n = len(group["who"])
        if group["found"] == "ai" and n < at_least:
            continue
        yes = sum(1 for w in group["who"] if w["applicant"]["credibility"]["credible"])
        out.append(
            {
                **group,
                "count": n,
                "credible": yes,
                "rate": round(yes * 100 / n) if n else None,
            }
        )
    out.sort(key=lambda g: (g["found"] != "rubric", -g["count"]))
    return {"scored": len(scored), "base_rate": round(base * 100 / len(scored)) if scored else None, "rows": out}


# --- Export -------------------------------------------------------------------

CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def workbook(round_, rubric: dict, rows: list[dict], said: list[str], counts_for, link) -> bytes:
    """The table as Excel: one row per applicant shown, every part with its reason and quote."""
    import openpyxl
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.styles import Font

    book = openpyxl.Workbook(write_only=True)
    sheet = book.create_sheet("Credible")

    def cell(value, bold=False):
        if isinstance(value, str):
            value = ILLEGAL_CHARACTERS_RE.sub("", value)[:32000]
        c = WriteOnlyCell(sheet, value=value)
        if isinstance(value, str) and value:
            # An applicant's words (and the AI's) are never a formula, whatever they start with.
            c.data_type = "s"
        if bold:
            c.font = Font(bold=True)
        return c

    sheet.append([cell(f"{round_.title}: credible = {rule(rubric)}", bold=True)])
    sheet.append([cell(f"Exported {timezone.localtime():%d %b %Y %H:%M}. Filters: {'; '.join(said) or 'none'}")])
    sheet.append([])
    parts = [p for key, _ in SCORES for p in rubric[key]["parts"]]
    head = ["Organisation", "Country", "Follow-up forms", "Counts for", "Credible", "Capability", "Quality"]
    for p in parts:
        head += [f"{p['name']} ({p['weight']}%)", f"{p['name']}: why", f"{p['name']}: their words"]
    head += ["Distinctive properties", "Scored", "Link"]
    sheet.append([cell(h, bold=True) for h in head])
    for a in rows:
        c = a["credibility"]
        by_id = {p["id"]: p for p in c["parts"]}
        credible_word = "Not scored yet" if not c["scored"] else ("Yes" if c["credible"] else "No")
        line = [
            a.get("name") or "",
            a.get("home_country") or "",
            "; ".join(sorted({f["label"] for f in a.get("followups") or []})),
            ", ".join(k.upper() for k in counts_for(a)),
            credible_word,
            c["capability"],
            c["quality"],
        ]
        for p in parts:
            got = by_id.get(p["id"]) or {}
            value = got.get("value")
            line += [
                value if value is not None else ("not asked" if c["scored"] else ""),
                got.get("why", ""),
                got.get("quote", ""),
            ]
        line += [
            "; ".join(p["label"] for p in c["properties"]),
            c["scored_at"].astimezone(dt.UTC).strftime("%Y-%m-%d") if c["scored_at"] else "",
            link(a["response"]),
        ]
        sheet.append([cell(v) for v in line])
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()
