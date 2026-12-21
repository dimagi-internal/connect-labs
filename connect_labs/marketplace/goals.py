"""What a marketplace round set out to achieve, and how far it has got.

A round's goals are data on the round (`Solicitation.goals`), set by the
organisation that ran it (`marketplace_round_goals_set`), never written into a
template: the Community Health RFI 2026 wanted 250 submissions and 50 credible
ones, and the next round will want something else. A round with no goals draws
no goals section.

The keys, all optional:

    country_submissions
                     submissions wanted from each country by a date:
                     {target, by ("2026-12-22"), targets ({"India": 30}: a
                     country's own target), countries (the round's priority
                     countries if not given)}. A submission counts for every
                     country it works in. Met when every country is at its
                     target; amber once `amber_from`% of the countries are
    submissions      how many submissions the round wants
    credible         how many applicants it wants Dimagi to rate credible
    credible_score   the review score (1-100) at or above which an applicant is
                     credible; 50 if not set
    credible_outcomes
                     instead of a score: the review outcomes that count as
                     credible (["pick", "backup"]: Recommended and Recommended
                     backup), read from the applicant's latest review, a
                     person's ahead of the AI's
    credible_scores  instead of the review: two scores read from the follow-up
                     forms, Capability and Quality, each with a pass mark;
                     credible is both at or above it, and only an applicant
                     that answered a follow-up can be. The rubric's shape and
                     how it is scored are `marketplace.credibility`'s
    amber_from       the share of a target (percent) from which a goal is amber
                     rather than red; 60 if not set
    programs         the programs the form asked applicants to rank, each
                     {key, label, questions}: `questions` are the ranking
                     question's ids, one per form (English, French...), whose
                     answers read "1st choice", "1er choix" and so on.
                     A program may add `countries`: its own priority countries,
                     used for it in place of the round's (Kangaroo Care has its
                     own list); names are resolved to ISO 3166's words.
                     `top_choices` (1 if not set): how far down its ranking an
                     applicant may put the program and still count for it in
                     `per_program` (3: its first, second or third choice)
    focus            the program keys the round is funding, in the order shown
    starts           when the funded programs would start, as the form asked it
                     ("Q1 2027"); shown in the "where could they start" question
    per_program      credible applicants wanted per focus program, counting
                     those who ranked it within its `top_choices`, are based in
                     one of its priority countries (its own, else the round's;
                     anywhere when neither is set) and did not fail the Screen
                     (one waiting for a person still counts). An applicant can
                     count for more than one program
    country_cap      at most this many of those counted from one country
    area_choice_questions
                     the ids of "how did you choose the areas you work in", one
                     per form; an AI files each answer as data, need or other
                     (`marketplace.area_choice`)
    area_choice_target
                     the share (percent) of applicants answering it whose answer
                     cites data; without it the split is shown with no verdict
    open_questions   questions the round must answer that its form cannot,
                     each {question, inputs}: what is needed from outside it
    tool_choice      how applicants came to the digital tools they use, from the
                     follow-up forms: their own reasons or an outside requirement
                     (`marketplace.tool_choice` defines its keys). Evidence on
                     whether they would want a tool, never a verdict
    profile          who is applying, as shares of the applicants who answered a
                     question, each {label, questions, answers}: `questions` are
                     its ids, one per form; `answers` the options that count, read
                     from the start of the answer, ignoring case and accents
                     ("Yes, registered", "Oui enregistr"). No target: shown, not
                     graded. One per organisation, from its latest submission,
                     like the table of applicants
    screen           turns on the Screen (`marketplace.screen`): pass, fail, or
                     a person decides, on three checks (a real organisation,
                     answers of its own, the right type). {answers: [[en id,
                     fr id], ...] the open questions read, registration and
                     org_type: [en id, fr id], min_words (8), min_answers (3)}.
                     Each country row then splits its applicants by the
                     Screen; the target still counts every applicant

Grading: a goal with a target is green once met, amber from `amber_from`% of
it, red below. A goal with no target (which programs applicants want, where
they could start) is grey: the page shows what they said, not a verdict.
"""

from __future__ import annotations

import math
import re

from django.core.exceptions import ValidationError

DEFAULT_CREDIBLE_SCORE = 50
DEFAULT_AMBER_FROM = 60

KEYS = frozenset(
    {
        "country_submissions",
        "submissions",
        "credible",
        "credible_score",
        "credible_outcomes",
        "credible_scores",
        "amber_from",
        "programs",
        "focus",
        "per_program",
        "country_cap",
        "starts",
        "area_choice_questions",
        "area_choice_target",
        "open_questions",
        "tool_choice",
        "profile",
        "screen",
    }
)

NOT_STATED = "Not stated"

# "1st choice", "2nd choice", "1er choix", "2e choix": the rank is the leading digit.
_RANK = re.compile(r"\s*(\d)")


def normalise(
    raw: dict,
    questions: list[dict],
    priority_countries: list[str] | None = None,
    followup_forms: list[dict] | None = None,
) -> dict:
    """A round's goals as stored, checked against the round's own questions.

    `tool_choice` alone reads the follow-up forms, so it is checked against theirs.

    Refuses what could only ever mislead: an unknown key (a misspelt one would
    be silently ignored), a target that is not a positive whole number, a
    question id the round never asked (it would count nobody), a focus program
    that is not one of `programs`.
    """
    if not isinstance(raw, dict):
        raise ValidationError("Goals must be an object.")
    unknown = sorted(set(raw) - KEYS)
    if unknown:
        raise ValidationError(f"Unknown goal keys: {', '.join(unknown)}")
    asked = {q.get("id") for q in questions or [] if q.get("id")}
    out: dict = {}
    for key in ("submissions", "credible", "per_program", "country_cap"):
        if raw.get(key) is not None:
            out[key] = _positive_int(raw[key], key)
    for key, low, high in (("credible_score", 1, 100), ("amber_from", 1, 99), ("area_choice_target", 1, 100)):
        if raw.get(key) is not None:
            value = _positive_int(raw[key], key)
            if not low <= value <= high:
                raise ValidationError(f"{key} must be between {low} and {high}.")
            out[key] = value

    outcomes = [str(o).strip() for o in _list(raw, "credible_outcomes")]
    if outcomes:
        from connect_labs.solicitations import vocabulary

        bad = sorted(set(outcomes) - set(vocabulary.OUTCOMES))
        if bad:
            raise ValidationError(
                f"credible_outcomes: unknown outcomes {', '.join(bad)}; use {', '.join(vocabulary.OUTCOMES)}."
            )
        if "credible_score" in out:
            raise ValidationError("Give credible_score or credible_outcomes, not both.")
        out["credible_outcomes"] = list(dict.fromkeys(outcomes))
    if raw.get("credible_scores"):
        from connect_labs.marketplace import credibility

        if "credible_score" in out or "credible_outcomes" in out:
            raise ValidationError("Give one of credible_score, credible_outcomes or credible_scores.")
        out["credible_scores"] = credibility.normalise(raw["credible_scores"])

    if raw.get("country_submissions") is not None:
        out["country_submissions"] = _country_submissions(raw["country_submissions"], priority_countries or [])

    if raw.get("starts") is not None:
        if not isinstance(raw["starts"], str):
            raise ValidationError("starts must be text.")
        if raw["starts"].strip():
            out["starts"] = raw["starts"].strip()

    programs = []
    for p in _list(raw, "programs"):
        if not isinstance(p, dict) or not str(p.get("key") or "").strip():
            raise ValidationError("Each program needs a key.")
        ids = [str(q) for q in _list(p, "questions", f"Program {p['key']!r} questions")]
        missing = [q for q in ids if q not in asked]
        if not ids or missing:
            raise ValidationError(
                f"Program {p['key']!r}: "
                + (f"questions not on this round: {', '.join(missing)}" if missing else "needs its questions")
            )
        key = str(p["key"]).strip().lower()
        program = {"key": key, "label": str(p.get("label") or key.upper()).strip(), "questions": ids}
        own = _program_countries(p)
        if own:
            program["countries"] = own
        if p.get("top_choices") is not None:
            program["top_choices"] = _positive_int(p["top_choices"], f"Program {p['key']!r} top_choices")
        programs.append(program)
    if len({p["key"] for p in programs}) != len(programs):
        raise ValidationError("Program keys must be different.")
    if programs:
        out["programs"] = programs

    known = {p["key"] for p in programs}
    focus = [str(k).strip().lower() for k in _list(raw, "focus")]
    stray = [k for k in focus if k not in known]
    if stray:
        raise ValidationError(f"Focus programs not in programs: {', '.join(stray)}")
    if focus:
        out["focus"] = list(dict.fromkeys(focus))

    area = [str(q) for q in _list(raw, "area_choice_questions")]
    missing = [q for q in area if q not in asked]
    if missing:
        raise ValidationError(f"area_choice_questions not on this round: {', '.join(missing)}")
    if area:
        out["area_choice_questions"] = area
    if "area_choice_target" in out and not area:
        raise ValidationError("area_choice_target needs area_choice_questions.")

    open_questions = []
    for item in _list(raw, "open_questions"):
        if not isinstance(item, dict) or not str(item.get("question") or "").strip():
            raise ValidationError("Each open question needs its question.")
        inputs = [str(i).strip() for i in _list(item, "inputs", "An open question's inputs") if str(i).strip()]
        open_questions.append({"question": str(item["question"]).strip(), "inputs": inputs})
    if open_questions:
        out["open_questions"] = open_questions

    profile = []
    for item in _list(raw, "profile"):
        if not isinstance(item, dict) or not str(item.get("label") or "").strip():
            raise ValidationError("Each profile figure needs a label.")
        label = str(item["label"]).strip()
        ids = [str(q) for q in _list(item, "questions", f"Profile {label!r} questions")]
        missing = [q for q in ids if q not in asked]
        if not ids or missing:
            raise ValidationError(
                f"Profile {label!r}: "
                + (f"questions not on this round: {', '.join(missing)}" if missing else "needs its questions")
            )
        options = [str(a).strip() for a in _list(item, "answers", f"Profile {label!r} answers") if str(a).strip()]
        if not options:
            raise ValidationError(f"Profile {label!r} needs the answers that count.")
        profile.append({"label": label, "questions": ids, "answers": options})
    if len(profile) > 8:
        raise ValidationError("At most 8 profile figures.")
    if profile:
        out["profile"] = profile

    if raw.get("screen") is not None:
        from connect_labs.marketplace import screen

        out["screen"] = screen.normalise(raw["screen"], asked)

    if raw.get("tool_choice") is not None:
        from connect_labs.marketplace import tool_choice

        out["tool_choice"] = tool_choice.normalise(raw["tool_choice"], followup_forms or [])
    return out


def _program_countries(program: dict) -> list[str]:
    """A program's own priority countries in ISO 3166's words; a name nothing resolves is refused.

    Stored resolved, like the round's own priority countries, so "DRC" and
    "Congo, Democratic Republic of the" are one country and match the country
    an applicant is based in.
    """
    from connect_labs.marketplace import countries as country_names

    names: list[str] = []
    unresolved: list[str] = []
    for raw in _list(program, "countries", f"Program {program['key']!r} countries"):
        found, missed = country_names.parse_cell(str(raw))
        unresolved.extend(missed)
        names.extend(n for n in found if n not in names)
    if unresolved:
        raise ValidationError(f"Program {program['key']!r}: not countries: {', '.join(unresolved)}")
    return names


def _list(container: dict, key: str, name: str = "") -> list:
    """A list-valued goal key: absent or null is empty, anything else but a list is refused.

    Iterating a string would read "Interviews" as ten one-letter inputs, and a
    number would raise TypeError (a server error, not a refusal).
    """
    value = container.get(key)
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValidationError(f"{name or key} must be a list.")
    return value


def _positive_int(value, key: str) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValidationError(f"{key} must be a whole number.") from None
    if number != value and str(number) != str(value).strip():
        raise ValidationError(f"{key} must be a whole number.")
    if number < 1:
        raise ValidationError(f"{key} must be at least 1.")
    return number


def _country_submissions(raw, priority: list[str]) -> dict:
    import datetime

    if not isinstance(raw, dict):
        raise ValidationError("country_submissions must be an object.")
    unknown = sorted(set(raw) - {"target", "by", "targets", "countries"})
    if unknown:
        raise ValidationError(f"Unknown country_submissions keys: {', '.join(unknown)}")
    out = {"target": _positive_int(raw.get("target"), "country_submissions target")}
    countries = [str(c).strip() for c in _list(raw, "countries", "country_submissions countries") if str(c).strip()]
    if countries:
        out["countries"] = list(dict.fromkeys(countries))
    elif not priority:
        raise ValidationError("country_submissions needs countries: this round has no priority countries.")
    named = countries or priority
    targets = raw.get("targets") or {}
    if not isinstance(targets, dict):
        raise ValidationError("country_submissions targets must be an object of country: number.")
    stray = sorted(set(targets) - set(named))
    if stray:
        raise ValidationError(f"country_submissions targets for countries not counted: {', '.join(stray)}")
    if targets:
        out["targets"] = {c: _positive_int(v, f"target for {c}") for c, v in targets.items()}
    if raw.get("by") not in (None, ""):
        try:
            out["by"] = datetime.date.fromisoformat(str(raw["by"])).isoformat()
        except ValueError as e:
            raise ValidationError("country_submissions by must be a date, YYYY-MM-DD.") from e
    return out


def _country_row(round_, goal: dict, amber_from: int, applicants: list[dict]) -> dict:
    """Applicants per country against each country's target, and the days left.

    Counted from the round table's own rows, so the two agree: one per
    organisation (a second submission from it is not counted again), in the one
    country it is based in (`home_country`), which the table shows.
    """
    import datetime

    from django.utils import timezone

    countries = goal.get("countries") or list(round_.priority_countries or [])
    behind = {country: [] for country in countries}
    for a in applicants:
        if a.get("home_country") in behind:
            behind[a["home_country"]].append(a)
    counts = {country: len(rows) for country, rows in behind.items()}
    targets = goal.get("targets", {})
    screened = bool((round_.goals or {}).get("screen"))
    rows = []
    for country in countries:
        target = targets.get(country, goal["target"])
        rows.append(
            {
                "country": country,
                "value": counts[country],
                "target": target,
                "status": grade(counts[country], target, amber_from),
                "pct": _pct(counts[country], target),
                "applicants": sorted(behind[country], key=lambda a: a["name"].lower()),
                # Who among them passes the Screen; the target counts them all.
                "screen": _screen_split(behind[country]) if screened else None,
            }
        )
    met = sum(1 for r in rows if r["status"] == "green")
    by = datetime.date.fromisoformat(goal["by"]) if goal.get("by") else None
    days_left = (by - timezone.localdate()).days if by else None
    question = f"Can we get {goal['target']} applicants from each of the {len(rows)} countries"
    question += f" by {by.day} {by:%b}?" if by else "?"
    return {
        "key": "country_submissions",
        "question": question,
        "status": grade(met, len(rows), amber_from),
        "value": met,
        "target": len(rows),
        "by": by,
        "days_left": days_left,
        "countries": sorted(rows, key=lambda r: (r["status"] == "green", r["value"] / r["target"])),
        "own_targets": sorted(targets.items()),
        "screened": screened,
    }


def _screen_split(applicants: list[dict]) -> dict:
    """Pass, a person decides, fail: counts, and each as a share of a bar."""
    from connect_labs.marketplace import screen

    counts = screen.counts(applicants)
    total = len(applicants)
    return {
        "pass": counts[screen.PASS],
        "person": counts[screen.PERSON],
        "fail": counts[screen.FAIL],
        "pass_pct": _share(counts[screen.PASS], total),
        "person_pct": _share(counts[screen.PERSON], total),
        "fail_pct": _share(counts[screen.FAIL], total),
    }


def _screen_row(applicants: list[dict]) -> dict:
    """Every applicant through the Screen, ungraded: who could be worked with at all."""
    from connect_labs.marketplace import screen

    split = _screen_split(applicants)
    failing = {key: 0 for key, _ in screen.CHECKS}
    for a in applicants:
        for check in a["screen"]["checks"]:
            if check["result"] != screen.PASS:
                failing[check["key"]] += 1
    order = {screen.PERSON: 0, screen.FAIL: 1, screen.PASS: 2}
    return {
        "key": "screen",
        "question": "Which applicants pass the Screen?",
        "status": "none",
        "summary": f"{split['pass']} pass · {split['person']} for a person · {split['fail']} fail",
        **split,
        "decided": sum(1 for a in applicants if a["screen"].get("decided_by_person")),
        "checks": [{"key": k, "label": label, "not_passing": failing[k]} for k, label in screen.CHECKS],
        "applicants": sorted(
            (a for a in applicants if a["screen"]["result"] != screen.PASS),
            key=lambda a: (order[a["screen"]["result"]], a["name"].lower()),
        ),
    }


def grade(value: int, target: int | None, amber_from: int = DEFAULT_AMBER_FROM) -> str:
    """green, amber or red for a count against its target; none without one."""
    if not target:
        return "none"
    if value >= target:
        return "green"
    if value * 100 >= target * amber_from:
        return "amber"
    return "red"


def rank(answer) -> int | None:
    """1 for "1st choice" / "1er choix", 2 for the second... None when not ranked."""
    if isinstance(answer, (list, tuple)):
        answer = answer[0] if answer else ""
    match = _RANK.match(str(answer or ""))
    return int(match.group(1)) if match else None


def ranks(response, programs: list[dict]) -> dict[str, int]:
    """This submission's rank for each program it ranked, by program key."""
    answers = response.responses or {}
    out = {}
    for p in programs:
        for qid in p["questions"]:
            r = rank(answers.get(qid))
            if r is not None:
                out[p["key"]] = r
                break
    return out


def progress(round_, applicants: list[dict]) -> dict | None:
    """Every goal the round set, graded, with the rows behind each figure.

    `applicants` are the round page's rows (`queries.round_applicants`), one per
    organisation, with `review` already set by `queries.review_status`. None
    when the round set no goals.
    """

    goals = round_.goals or {}
    if not goals:
        return None
    amber_from = goals.get("amber_from", DEFAULT_AMBER_FROM)
    cutoff = goals.get("credible_score", DEFAULT_CREDIBLE_SCORE)
    by_outcome = goals.get("credible_outcomes") or []
    programs = goals.get("programs", [])
    labels = {p["key"]: p["label"] for p in programs}
    focus = goals.get("focus", [])
    priority = list(round_.priority_countries or [])
    if goals.get("screen") and not any("screen" in a for a in applicants):
        from connect_labs.marketplace import screen

        screen.attach(round_, applicants)

    by_scores = goals.get("credible_scores")
    if by_scores and not any("credibility" in a for a in applicants):
        from connect_labs.marketplace import credibility

        credibility.attach(round_, applicants, by_scores)
    for a in applicants:
        a["goal_ranks"] = ranks(a["response"], programs) if programs else {}
        review = a.get("review") or {}
        if by_scores:
            a["credible"] = bool((a.get("credibility") or {}).get("credible"))
        elif by_outcome:
            a["credible"] = review.get("outcome", "") in by_outcome
        else:
            a["credible"] = review.get("score") is not None and review["score"] >= cutoff

    out: dict = {
        "credible_score": cutoff,
        "credible_rule": _credible_rule(by_outcome, cutoff, by_scores),
        "by_scores": bool(by_scores),
        "amber_from": amber_from,
        "tiles": [],
        "rows": [],
    }

    # Submissions from each country by a date: the round's first goal.
    if goals.get("country_submissions"):
        row = _country_row(round_, goals["country_submissions"], amber_from, applicants)
        out["rows"].append(row)
        out["tiles"].append(
            {"label": "Countries at target", "value": row["value"], "of": row["target"], "status": row["status"]}
        )

    # The Screen: pass, fail, or a person decides. No target: it says who could be worked with at all.
    if goals.get("screen"):
        out["rows"].append(_screen_row(applicants))

    # Submissions: every one, not organisations, because that is what the target counts.
    if goals.get("submissions"):
        submitted = round_.responses.count()
        target = goals["submissions"]
        from_priority = sum(1 for a in applicants if a.get("home_country") in priority)
        row = {
            "key": "submissions",
            "question": f"Can we get {target} submissions?",
            "status": grade(submitted, target, amber_from),
            "value": submitted,
            "target": target,
            "pct": _pct(submitted, target),
            "organisations": len(applicants),
            "from_priority": from_priority if priority else None,
            "deadline": round_.application_deadline,
        }
        out["rows"].append(row)
        out["tiles"].append({"label": "Submissions", "value": submitted, "of": target, "status": row["status"]})

    # Credible: the latest review's score, a person's ahead of the AI's; or the two scores.
    if goals.get("credible"):
        credible = sorted(
            (a for a in applicants if a["credible"]), key=lambda a: -((a.get("review") or {}).get("score") or 0)
        )
        if by_scores:
            credible.sort(key=lambda a: -(a["credibility"]["capability"] + a["credibility"]["quality"]))
        checked = sum(1 for a in credible if a["review"].get("by_person"))
        target = goals["credible"]
        row = {
            "key": "credible",
            "question": f"Does Dimagi rate at least {target} submissions credible?",
            "status": grade(len(credible), target, amber_from),
            "value": len(credible),
            "target": target,
            "checked": checked,
            "ai_only": len(credible) - checked,
            "checked_pct": _pct(checked, target),
            "ai_pct": _pct(len(credible), target) - _pct(checked, target),
            "reviewed": sum(1 for a in applicants if (a.get("review") or {}).get("score") is not None),
            "applicants": credible,
        }
        if by_scores:
            from connect_labs.marketplace import credibility

            # The summary's own "applicants" is a count: the row keeps its list of who is credible.
            row.update({k: v for k, v in credibility.summary(applicants).items() if k != "applicants"})
        out["rows"].append(row)
        out["tiles"].append({"label": "Rated credible", "value": len(credible), "of": target, "status": row["status"]})

    # Per focus program: credible applicants who ranked it high enough, from its countries, capped per country.
    if focus and goals.get("per_program"):
        target = goals["per_program"]
        cap = goals.get("country_cap")
        by_key = {p["key"]: p for p in programs}
        per = []
        for key in focus:
            top = by_key[key].get("top_choices", 1)
            ranked = [a for a in applicants if a["credible"] and _ranked_high(a, by_key[key])]
            passed = [a for a in ranked if not _failed_screen(a)]
            chosen = [a for a in passed if _in_countries(a, by_key[key], priority)]
            by_country: dict[str, list] = {}
            for a in chosen:
                by_country.setdefault(_home_country(a), []).append(a)
            counted = sum(min(len(v), cap) if cap else len(v) for v in by_country.values())
            per.append(
                {
                    "key": key,
                    "label": labels[key],
                    "top_choices": top,
                    "credible": len(chosen),
                    "counted": counted,
                    # Credible and ranked it high enough, but left out: why, so the count can be checked.
                    "screen_failed": len(ranked) - len(passed),
                    "elsewhere": len(passed) - len(chosen),
                    "status": grade(counted, target, amber_from),
                    "capped": sorted(
                        ((c, len(v)) for c, v in by_country.items() if cap and len(v) > cap), key=lambda kv: -kv[1]
                    ),
                    "countries": sorted(by_country.items(), key=lambda kv: (-len(kv[1]), kv[0])),
                }
            )
        met = sum(1 for p in per if p["status"] == "green")
        worst = min((p["status"] for p in per), key=["red", "amber", "green"].index)
        out["rows"].append(
            {
                "key": "per_program",
                "question": f"{target} credible per program"
                + (f", at most {cap} from one country" if cap else "")
                + f": {', '.join(labels[k] for k in focus)}",
                "status": worst,
                "target": target,
                "cap": cap,
                "screened": bool(goals.get("screen")),
                "programs": per,
                "counted": sum(p["counted"] for p in per),
                "of": target * len(per),
            }
        )
        out["tiles"].append({"label": "Programs at target", "value": met, "of": len(per), "status": worst})

    # Which programs applicants want: every ranked program, no verdict.
    if programs:
        majority = len(programs) // 2 + 1
        table = []
        for p in programs:
            counts = [sum(1 for a in applicants if a["goal_ranks"].get(p["key"]) == r) for r in (1, 2, 3)]
            table.append({"key": p["key"], "label": p["label"], "counts": counts, "focus": p["key"] in focus})
        table.sort(key=lambda r: (-r["counts"][0], -r["counts"][1]))
        firsts = sum(r["counts"][0] for r in table) or 1
        for r in table:
            r["share"] = round(100 * r["counts"][0] / firsts)
        top = table[0] if table and table[0]["counts"][0] else None
        out["rows"].append(
            {
                "key": "wanted",
                "question": "Which programs do LLOs want to deliver?",
                "status": "none",
                "summary": f"{top['label']} leads first choices" if top else "No rankings yet",
                "programs": table,
                "ranked": sum(1 for a in applicants if a["goal_ranks"]),
                "no_preference": sum(
                    1 for a in applicants if sum(1 for r in a["goal_ranks"].values() if r == 1) >= majority
                ),
                "majority": majority,
                "of_programs": len(programs),
            }
        )

    # Can they guide where: the share whose answer cites data, as the AI labelled it.
    if goals.get("area_choice_questions"):
        out["rows"].append(_area_choice_row(round_, goals, applicants, amber_from))

    # Where each focus program could start: countries of the applicants ranking it first.
    if focus:
        out["rows"].append(_where_row(goals, applicants, priority, labels))

    # How they came to the tools they use: evidence from the follow-up forms, no verdict.
    if goals.get("tool_choice"):
        from connect_labs.marketplace import followup_responses, tool_choice

        out["rows"].append(tool_choice.row(goals["tool_choice"], followup_responses.by_applicant(round_, applicants)))

    for item in goals.get("open_questions", []):
        out["rows"].append(
            {
                "key": "open",
                "question": item["question"],
                "status": "input",
                "summary": "Can't be answered from the submissions alone",
                "inputs": item["inputs"],
            }
        )

    if goals.get("profile"):
        out["profile"] = [_profile_figure(item, applicants) for item in goals["profile"]]
    return out


def _where_row(goals: dict, applicants: list[dict], priority: list[str], labels: dict) -> dict:
    """Where each focus program could start: the countries of the applicants ranking it first.

    Each program is read against its own priority countries when it has them
    (`programs[].countries`), else the round's. A country is listed even at
    zero when it is a priority for any focus program; each cell says whether it
    is a priority for that column's program.
    """
    focus = goals["focus"]
    own = {p["key"]: p["countries"] for p in goals.get("programs", []) if p.get("countries")}
    lists = {k: own.get(k, priority) for k in focus}
    grid: dict[str, dict[str, int]] = {}
    for a in applicants:
        firsts_ = [k for k in focus if a["goal_ranks"].get(k) == 1]
        if not firsts_:
            continue
        cell = grid.setdefault(a.get("home_country") or NOT_STATED, {})
        for k in firsts_:
            cell[k] = cell.get(k, 0) + 1
    listed = list(dict.fromkeys(c for k in focus for c in lists[k]))
    rows = []
    for c in set(grid) | set(listed):
        priority_for = [k for k in focus if c in lists[k]]
        rows.append(
            {
                "country": c,
                "priority": bool(priority_for),
                # Named only when it is a priority for some focus programs and not others.
                "priority_for": [labels[k] for k in priority_for] if len(priority_for) < len(focus) else [],
                "counts": [grid.get(c, {}).get(k, 0) for k in focus],
                "cells": [
                    {"count": grid.get(c, {}).get(k, 0), "priority": c in lists[k] and bool(own.get(k))} for k in focus
                ],
                "total": sum(grid.get(c, {}).values()),
            }
        )
    rows.sort(key=lambda r: (not r["priority"], r["country"] == NOT_STATED, -r["total"], r["country"]))
    leaders = [r["country"] for r in sorted(rows, key=lambda r: -r["total"]) if r["total"]][:3]
    summary = ", ".join(leaders) + " lead" if leaders else "No first choices yet"
    if own:
        summary += " · " + ", ".join(
            f"{labels[k]} {sum(1 for c in lists[k] if grid.get(c, {}).get(k))} of {len(lists[k])}"
            for k in focus
            if lists[k]
        )
        summary += " priority countries covered"
    elif priority:
        covered = [c for c in priority if grid.get(c)]
        summary += f" · {len(covered)} of {len(priority)} priority countries covered"
    return {
        "key": "where",
        "question": "Where could LLOs start each program"
        + (f" in {goals['starts']}" if goals.get("starts") else "")
        + "?",
        "status": "none",
        "summary": summary,
        "labels": [labels[k] for k in focus],
        "own_lists": [labels[k] for k in focus if k in own],
        "countries": rows,
    }


def _plain(text: str) -> str:
    import unicodedata

    decomposed = unicodedata.normalize("NFD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).casefold().strip()


def _profile_figure(item: dict, applicants: list[dict]) -> dict:
    """The share of applicants who answered the question with one of the answers that count.

    One per organisation, from the submission its row in the table shows. Those
    who left it blank are left out of the share, and said.
    """
    options = [_plain(a) for a in item["answers"]]
    answered = matched = 0
    for a in applicants:
        text = _plain(_first_answer(a["response"], item["questions"]))
        if not text:
            continue
        answered += 1
        if any(text.startswith(o) for o in options):
            matched += 1
    return {
        "label": item["label"],
        "value": matched,
        "answered": answered,
        "pct": round(100 * matched / answered) if answered else None,
    }


def _ranked_high(applicant: dict, program: dict) -> bool:
    """Whether it ranked the program within the program's `top_choices`."""
    top = program.get("top_choices", 1)
    return (applicant["goal_ranks"].get(program["key"]) or top + 1) <= top


def _in_countries(applicant: dict, program: dict, priority: list[str]) -> bool:
    """Whether it is based in one of the program's priority countries (its own, else the round's; any when neither)."""
    countries = program.get("countries") or priority
    return not countries or _home_country(applicant) in countries


def programs_counted(round_, applicant: dict) -> list[str]:
    """The focus programs an applicant could count for, credible or not: ranked high enough, from its
    countries, not failed by the Screen. What the per-program goal counts once it is credible.
    """
    goals = round_.goals or {}
    programs = goals.get("programs", [])
    if "goal_ranks" not in applicant:
        applicant["goal_ranks"] = ranks(applicant["response"], programs) if programs else {}
    by_key = {p["key"]: p for p in programs}
    priority = list(round_.priority_countries or [])
    if _failed_screen(applicant):
        return []
    return [
        k
        for k in goals.get("focus", [])
        if k in by_key and _ranked_high(applicant, by_key[k]) and _in_countries(applicant, by_key[k], priority)
    ]


def _failed_screen(applicant: dict) -> bool:
    """Whether the Screen failed it; False on a round that does not screen."""
    from connect_labs.marketplace import screen

    return (applicant.get("screen") or {}).get("result") == screen.FAIL


def _home_country(applicant: dict) -> str:
    """The one country an applicant counts under for a per-country cap: where it is based.

    `queries.round_applicants` sets it (`marketplace.home_country`), in ISO
    3166's words, so "DRC" and "Congo, Democratic Republic of the" share one cap.
    """
    return applicant.get("home_country") or NOT_STATED


AREA_KINDS = (("data", "Cites data"), ("need", "Names a need"), ("other", "Other"))


def _area_choice_row(round_, goals: dict, applicants: list[dict], amber_from: int) -> dict:
    """Each answer with its label; graded on the share labelled `data`.

    An answer is the applicant's own with its follow-ups' about where and why
    (`area_choice.compose`), the same text the AI labelled.

    A label counts only while the answer is the text it read: one whose answer
    has changed since is waiting, like one never labelled.
    """
    from connect_labs.marketplace import followup_responses
    from connect_labs.marketplace.area_choice import answer_hash, compose
    from connect_labs.solicitations.local_models import AreaChoiceLabel

    extras = followup_responses.area_extras(round_)
    answered = []
    for a in applicants:
        text = compose(_first_answer(a["response"], goals["area_choice_questions"]), extras.get(a["response"].pk, []))
        if text:
            answered.append({"applicant": a, "text": text, "label": "", "reason": ""})
    labels = {
        lab.response_id: lab
        for lab in AreaChoiceLabel.objects.filter(response_id__in=[i["applicant"]["response"].pk for i in answered])
    }
    for item in answered:
        label = labels.get(item["applicant"]["response"].pk)
        if label and label.answer_hash == answer_hash(item["text"]):
            item["label"], item["reason"] = label.label, label.reason
    order = {key: i for i, (key, _) in enumerate(AREA_KINDS)}
    answered.sort(key=lambda i: (order.get(i["label"], len(order)), (i["applicant"]["name"] or "").lower()))

    total = len(answered)
    counts = {key: sum(1 for i in answered if i["label"] == key) for key, _ in AREA_KINDS}
    waiting = total - sum(counts.values())
    target = goals.get("area_choice_target")
    if not total or waiting == total:
        status = "pending"
    elif target:
        status = grade(counts["data"] * 100, total * target, amber_from)
    else:
        status = "none"
    data_pct = round(100 * counts["data"] / total) if total else 0
    answers_ = f"{total} answer{'' if total == 1 else 's'}"
    summary = f"{data_pct}% of {answers_} cite data" if total and waiting < total else answers_
    if waiting:
        summary += f" · {waiting} not yet labelled"
    return {
        "key": "area_choice",
        "question": "Can LLOs credibly guide where to implement?",
        "status": status,
        "summary": summary,
        "target": target,
        "value": counts["data"],
        "of": total,
        "data_pct": data_pct,
        "waiting": waiting,
        "kinds": [
            {"key": key, "label": label, "count": counts[key], "pct": _share(counts[key], total)}
            for key, label in AREA_KINDS
        ],
        "waiting_pct": _share(waiting, total),
        "answers": answered,
    }


def _share(value: int, total: int) -> float:
    """A segment's width in a stacked bar: one decimal, so the segments add up to the bar."""
    return round(100 * value / total, 1) if total else 0


def _profile(applicant: dict):
    org = applicant.get("org")
    return getattr(org, "marketplace_profile", None) if org else None


def _first_answer(response, question_ids: list[str]) -> str:
    from connect_labs.solicitations.answers import answer_text

    answers = response.responses or {}
    for qid in question_ids:
        text = answer_text(answers.get(qid)).strip()
        if text:
            return text
    return ""


def _credible_rule(outcomes: list[str], cutoff: int, scores: dict | None = None) -> str:
    """What "credible" means on this round, in the words the page shows."""
    if scores:
        from connect_labs.marketplace import credibility

        return credibility.rule(scores)
    if not outcomes:
        return f"latest review score {cutoff}+"
    from connect_labs.solicitations import vocabulary

    labels = [vocabulary.OUTCOMES[o]["label"] for o in outcomes]
    return "review outcome " + (
        " or ".join(labels) if len(labels) < 3 else ", ".join(labels[:-1]) + " or " + labels[-1]
    )


def _pct(value: int, target: int) -> int:
    """Width of a progress bar: the share of the target, never past the whole bar."""
    if not target:
        return 0
    return min(100, math.floor(100 * value / target))
