"""The Screen: is an applicant one we could work with at all? Pass, fail, or a person decides.

Three checks, and an organisation passes only if it passes all three:

    real      registered (or registering, or under a fiscal sponsor), with a
              website, or already delivering on Connect, whether or not it is
              matched to the directory; matching only groups an organisation's
              submissions
    answers   its open answers are its own: at least `min_answers` of the
              round's open questions answered in `min_words` words or more, not
              blank, "No", copied from the question or repeated from another
              answer
    type      an organisation that delivers in communities, not a business,
              facility or government body, read from what it said it is and
              from its name

The bar is low on purpose: the Screen removes the submissions nobody would work
with; it does not judge quality, which is the review's job. When the data
cannot decide, the answer is "a person decides" (`person`) rather than a guess,
and a person's decision (`ScreenDecision`) then outranks the checks.

A round turns it on in its goals (`goals.screen`), naming its own questions,
one id per form:

    {"answers": [[en id, fr id], ...], "registration": [en id, fr id],
     "org_type": [en id, fr id], "min_words": 8, "min_answers": 3}

An organisation that submitted more than once is screened on its best
submission: one good application is enough.
"""

from __future__ import annotations

import functools
import re

from django.core.exceptions import ValidationError

from connect_labs.marketplace.accents import strip_accents

PASS, PERSON, FAIL = "pass", "person", "fail"
LABELS = {PASS: "Pass", PERSON: "A person decides", FAIL: "Fail"}
CHECKS = (("real", "Real organisation"), ("answers", "Answered the form"), ("type", "Right type"))
_ORDER = {PASS: 0, PERSON: 1, FAIL: 2}

DEFAULT_MIN_WORDS = 8
DEFAULT_MIN_ANSWERS = 3

# Answers that say nothing, in either language.
_EMPTY = {
    "",
    "no",
    "non",
    "n/a",
    "na",
    "none",
    "aucun",
    "aucune",
    "nil",
    "rien",
    "yes",
    "oui",
    "-",
    "ras",
    "not applicable",
    "nothing",
}

_COMMUNITY_TYPES = re.compile(
    r"non-governmental|\bngo\b|non gouvernementale|\bong\b|community-based|communautaire|non-profit|"
    r"but non lucratif|social enterprise|entreprise sociale|faith-based|confessionnelle"
)
_BUSINESS = re.compile(
    r"\b(ltd|limited|plc|llc|sarl|company|enterprises?|factory|export|import|trading|consult|consulting|"
    r"consultancy|ventures|industries|hotel|pharmacy|clinic|hospital|school|college|university)\b"
)
_NOT_A_BUSINESS = re.compile(
    r"foundation|fondation|initiative|\bngo\b|\bong\b|association|asbl|non-profit|social enterprise|charity"
)
# The form's own descriptions that name no type. They say nothing about whether it
# is a business, so a person decides (2026-12-21; they passed from 2026-12-09).
_DESCRIPTIONS = re.compile(r"women-led|founder|less than 10|dirigee par des femmes|fondat|moins de 10")
# A type the Screen exists to keep out, said in the answer rather than the name.
_DISALLOWED_TYPES = re.compile(
    r"private company|\bbusiness\b|for-profit|\bbut lucratif|entreprise privee|hospital|hopital|clinic|"
    r"clinique|\bgovernment\b|\bgouvernement\b|ministry|ministere"
)
# Only the answer that says it works through a sponsor; "no ... fiscal sponsor" is not one.
_SPONSORED = re.compile(r"through a (fiscal )?sponsor|par l'intermediaire d'un parrain")
_GOVERNMENT = re.compile(r"\b(ministry|ministere|government|gouvernement)\b")
_WEBSITE = re.compile(r"[a-z0-9-]+\.[a-z]{2,}")


def _fold(text) -> str:
    return strip_accents(str(text or "").replace("\u2019", "'"), "NFKD").casefold().strip()


@functools.lru_cache(maxsize=512)
def _fold_question(text: str) -> str:
    """A question's own text folded: the same few for every applicant of a round."""
    return _fold(text)


def _ids(raw, key: str, asked: set[str]) -> list[str]:
    if not isinstance(raw, list) or not raw:
        raise ValidationError(f"screen {key} must be a list of question ids, one per form.")
    ids = [str(q) for q in raw]
    missing = [q for q in ids if q not in asked]
    if missing:
        raise ValidationError(f"screen {key}: questions not on this round: {', '.join(missing)}")
    return ids


def normalise(raw, asked: set[str]) -> dict:
    """The Screen's settings as stored on a round's goals, checked against its questions."""
    if not isinstance(raw, dict):
        raise ValidationError("screen must be an object.")
    unknown = sorted(set(raw) - {"answers", "registration", "org_type", "min_words", "min_answers"})
    if unknown:
        raise ValidationError(f"Unknown screen keys: {', '.join(unknown)}")
    groups = raw.get("answers")
    if not isinstance(groups, list) or not groups:
        raise ValidationError("screen answers must list the open questions to read, each as its ids, one per form.")
    out: dict = {"answers": [_ids(g if isinstance(g, list) else [g], "answers", asked) for g in groups]}
    for key in ("registration", "org_type"):
        if raw.get(key) is not None:
            out[key] = _ids(raw[key], key, asked)
    for key, default in (("min_words", DEFAULT_MIN_WORDS), ("min_answers", DEFAULT_MIN_ANSWERS)):
        value = raw.get(key, default)
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValidationError(f"screen {key} must be a positive whole number.")
        out[key] = value
    if out["min_answers"] > len(out["answers"]):
        raise ValidationError("screen min_answers cannot be more than the questions it reads.")
    return out


def _answer(response, ids: list[str]) -> tuple[str, str]:
    """The first answer given to any of these question ids, and which id it was."""
    from connect_labs.solicitations.answers import answer_text

    answers = response.responses or {}
    for qid in ids:
        text = answer_text(answers.get(qid)).strip()
        if text:
            return text, qid
    return "", ""


def check_real(response, settings: dict, *, delivered: bool = False, website: str = "") -> tuple[str, str]:
    """Is it a named organisation we can find?"""
    from connect_labs.solicitations.local_models import SolicitationResponse

    if response.match_state == SolicitationResponse.MATCH_NOT_LLO:
        return FAIL, "a person said this is not an organisation"
    site = _fold(website or response.website_as_submitted)
    has_site = bool(_WEBSITE.search(site)) and "linkedin.com/in/" not in site
    reg = _fold(_answer(response, settings.get("registration", []))[0])
    # Being in the directory is not itself a reason to pass (decided 2026-12-21):
    # matched or not, an applicant passes on the same evidence. Matching still
    # groups an organisation's submissions, so it is screened on its best one.
    if response.match_state == SolicitationResponse.MATCH_UNMATCHED and "@" in (response.org_name or ""):
        return FAIL, "not matched to the directory, and the name given is an email address"
    if delivered:
        return PASS, "has delivered on Connect"
    if reg.startswith(("yes", "oui")):
        return PASS, "registered"
    if _SPONSORED.search(reg):
        return PASS, "works through a fiscal sponsor"
    if "progress" in reg or "en cours" in reg:
        return PASS, "registration in progress"
    if has_site:
        return PASS, "has a website"
    if "do not currently have" in reg or "n'avons pas actuellement" in reg:
        return FAIL, "says it is not registered, has no fiscal sponsor and gave no website"
    if not settings.get("registration"):
        return PERSON, "gave no website"
    return PERSON, f"registration unclear ({reg[:40] or 'not answered'}) and no website"


def check_answers(response, settings: dict, question_text: dict[str, str]) -> tuple[str, str]:
    """Do its open answers say something of its own?"""
    min_words, needed = settings["min_words"], settings["min_answers"]
    seen: set[str] = set()
    good = 0
    for ids in settings["answers"]:
        text, qid = _answer(response, ids)
        folded = re.sub(r"\s+", " ", _fold(text)).strip(" .!")
        words = re.findall(r"\w+", folded)
        if folded in _EMPTY or not words:
            continue
        if len(words) >= 3 and folded in _fold_question(question_text.get(qid, "")):
            continue  # copied from the question ("Country - State - District")
        if folded in seen:
            continue  # the same text pasted into another answer
        seen.add(folded)
        if len(words) >= min_words:
            good += 1
    of = len(settings["answers"])
    said = f"{good} of {of} open answers say something specific ({min_words}+ words)"
    if good >= needed:
        return PASS, said
    if good == needed - 1:
        return PERSON, said
    return FAIL, said


def check_type(response, settings: dict, name: str) -> tuple[str, str]:
    """Is it an organisation that delivers in communities?"""
    folded_name = _fold(name or response.org_name)
    said = _fold(_answer(response, settings.get("org_type", []))[0])
    if _GOVERNMENT.search(folded_name):
        return FAIL, "a government body"
    if _BUSINESS.search(folded_name) and not _NOT_A_BUSINESS.search(folded_name):
        if said:
            return (
                PERSON,
                "its name reads as a business or facility, though it describes itself as a community organisation",
            )
        return FAIL, "its name reads as a business, and it chose no organisation type"
    community = _COMMUNITY_TYPES.search(said)
    if _DISALLOWED_TYPES.search(said):
        if community:
            return (
                PERSON,
                "describes itself both as a community organisation and as a business, facility or government",
            )
        return FAIL, "describes itself as a business, facility or government body"
    if community:
        return PASS, "a community organisation (NGO, CBO, non-profit, social or faith-based)"
    if _DESCRIPTIONS.search(said):
        return PERSON, "ticked only descriptions that name no type (women-led, founder-led or small)"
    if said:
        return PERSON, f"described itself in its own words ({said[:40]})"
    if not settings.get("org_type"):
        return PASS, "nothing in its name says otherwise"
    return PERSON, "chose no organisation type"


def screen_response(response, settings: dict, question_text: dict[str, str], **facts) -> dict:
    """One submission through the three checks."""
    checks = {
        "real": check_real(
            response, settings, delivered=facts.get("delivered", False), website=facts.get("website", "")
        ),
        "answers": check_answers(response, settings, question_text),
        "type": check_type(response, settings, facts.get("name", "")),
    }
    results = [r for r, _ in checks.values()]
    result = FAIL if FAIL in results else PERSON if PERSON in results else PASS
    return {
        "result": result,
        "label": LABELS[result],
        "checks": [{"key": k, "label": label, "result": checks[k][0], "why": checks[k][1]} for k, label in CHECKS],
        "decided_by_person": False,
    }


def attach(round_, applicants: list[dict]) -> bool:
    """Set `a["screen"]` on each applicant of a round that screens. False when it does not.

    Every submission an organisation sent is screened and the best one counts;
    a person's decision on any of them outranks the checks.
    """
    settings = (round_.goals or {}).get("screen")
    if not settings:
        return False
    from connect_labs.solicitations.local_models import ScreenDecision

    question_text = {q.get("id"): q.get("text", "") for q in round_.questions or [] if q.get("id")}
    org_ids = [a["org"].pk for a in applicants if a.get("org") is not None]
    # Most organisations sent one submission, and the applicant row already holds it. Its answers are
    # the largest column on the page, so only the other submissions are read here.
    sent = list(
        round_.responses.exclude(status="draft").filter(llo_entity_id__in=org_ids).values_list("pk", "llo_entity_id")
    )
    held = {a["response"].pk: a["response"] for a in applicants}
    others = round_.responses.in_bulk([pk for pk, _ in sent if pk not in held])
    by_org: dict[int, list] = {}
    for pk, org_id in sent:
        # `sent` keeps the submissions' own order: of two equally good ones, the first is shown.
        response = held.get(pk) or others.get(pk)
        if response is not None:
            by_org.setdefault(org_id, []).append(response)
    response_ids = [r.pk for rs in by_org.values() for r in rs] + [a["response"].pk for a in applicants]
    decisions: dict[int, ScreenDecision] = {}
    for d in ScreenDecision.objects.filter(response_id__in=response_ids).select_related("decided_by"):
        decisions[d.response_id] = d

    for a in applicants:
        org = a.get("org")
        submissions = by_org.get(org.pk, [a["response"]]) if org is not None else [a["response"]]
        profile = getattr(org, "marketplace_profile", None) if org is not None else None
        facts = {
            "delivered": a.get("outcome") in ("before", "after"),
            "website": profile.website if profile else "",
            "name": a.get("name", ""),
        }
        best = min(
            (screen_response(r, settings, question_text, **facts) for r in submissions),
            key=lambda s: _ORDER[s["result"]],
        )
        mine = [decisions[r.pk] for r in submissions if r.pk in decisions]
        if mine:
            decision = max(mine, key=lambda d: d.decided_at)
            best = {
                **best,
                "result": decision.result,
                "label": LABELS[decision.result],
                "decided_by_person": True,
                "decision_why": decision.why,
                "decided_by": (
                    (decision.decided_by.name or decision.decided_by.username) if decision.decided_by else ""
                ),
                "decided_at": decision.decided_at,
                "checks_result": best["result"],
            }
        a["screen"] = best
    return True


def counts(applicants: list[dict]) -> dict[str, int]:
    """How many applicants pass, fail, or wait for a person."""
    out = {PASS: 0, PERSON: 0, FAIL: 0}
    for a in applicants:
        if a.get("screen"):
            out[a["screen"]["result"]] += 1
    return out
