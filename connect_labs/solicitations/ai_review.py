"""The Labs AI review: a model scores each submitted response against the call's criteria, server-side.

This is labs' own reviewer, not an agent's. For each submitted response it asks
the model for a 1-10 score and a one-line reason on every evaluation criterion,
an outcome (`pick`, `backup`, `waitlist`, `pass`), strengths, concerns, flags
(labs' own vocabulary) and what to ask the applicant next. It saves the answer
through `SolicitationsDataAccess.create_review(kind="ai")`, so every rule a review
is held to applies unchanged: only someone who may review the response can write
it, flags and outcomes must be labs' words, and the overall score is computed
from the criteria's weights. The review records `provenance = {model, skill:
"labs-ai-review"}`.

Who may run it: whoever may open the call's Review tab (`access.can_open_review`:
an owned call's managers, a directory round's owner). Everyone else gets
`NoSuchCall`, as for a call that does not exist.

It runs once per response: a response that already has a standing AI review is
skipped unless `replace=True`, so a run interrupted half-way can be run again
safely. `demonstration=True` marks a review as a demonstration wherever
`access.can_demonstrate` allows it (a synthetic response, entered by the call's
owner, on an unlisted call they manage -- ACE's simulated calls); elsewhere the
ordinary review rules apply.

Entry points: the MCP tool `solicitation_ai_review_run` (a background job), and
the Review tab's "Run the AI review" button on an owned call (the Celery task
`solicitations.tasks.run_ai_review`). The model is called in one place,
`score_text`, so a test stubs it there. Model configuration follows
`marketplace/area_choice.py`.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from typing import Literal

from django.conf import settings
from pydantic import BaseModel, Field

from connect_labs.marketplace.area_choice import DEFAULT_MODEL
from connect_labs.solicitations import vocabulary

logger = logging.getLogger(__name__)

SKILL = "labs-ai-review"

INSTRUCTIONS = """You review one response to a call for partners: an organisation's answers to the
call's questions. Score it on every evaluation criterion you are given, from 1 (does not meet it) to
10 (fully meets it, with specific, checkable evidence), following each criterion's scoring guide.
Judge only what the answers say. Never invent facts, partners, numbers or past work the answers do
not state; an unsupported claim scores lower and may be flagged.

Give:
- scores: one entry per criterion, using the criterion's id exactly, with a 1-10 score and one line
  (at most 30 words) on why, pointing to what in the answers decided it.
- outcome: "pick" (recommend for the call's places now), "backup" (ready to step in), "waitlist"
  (credible but not needed now) or "pass" (not a fit).
- strengths and concerns: a few short sentences each, citing the answers.
- flags: only from the allowed list, only where they clearly apply; usually none.
- ask_next: what to ask the applicant before deciding, or empty.
Write in plain English."""

Outcome = Literal["pick", "backup", "waitlist", "pass"]


class CriterionScore(BaseModel):
    criterion_id: str
    score: int = Field(ge=1, le=10)
    reason: str = Field(description="One line, at most 30 words.")


class AIReview(BaseModel):
    scores: list[CriterionScore]
    outcome: Outcome
    strengths: str = ""
    concerns: str = ""
    flags: list[str] = Field(default_factory=list, description="Keys from the allowed flags only.")
    ask_next: str = ""


class NoSuchCall(Exception):
    """No call by that id or slug that the caller may review (or none at all: the two look the same)."""


class MembershipUnknown(Exception):
    """Whether the caller manages the call could not be established: Connect's org list did not answer.

    Not a refusal to report as "no such call" (connect-labs#3583): it is retryable.
    """

    MESSAGE = (
        "Could not confirm that you manage this call: Connect's organisation list "
        "(/export/opp_org_program_list/) did not answer in time (a timeout, or Connect unavailable). "
        "Nothing was reviewed. Try again in a minute."
    )

    def __init__(self, message: str = ""):
        super().__init__(message or self.MESSAGE)


def _refuse(user, call, key):
    """NOT_FOUND for a caller who does not manage the call; retryable when we could not ask Connect."""
    from connect_labs.solicitations import access

    if call is not None and access.manager_unconfirmed(user, call):
        raise MembershipUnknown()
    raise NoSuchCall(f"No call {key!r} that you can review.")


def model_name() -> str:
    return getattr(settings, "SOLICITATION_AI_REVIEW_MODEL", "") or DEFAULT_MODEL


@lru_cache(maxsize=1)
def _agent():
    from pydantic_ai import Agent
    from pydantic_ai.settings import ModelSettings

    # No model: each run is given one, on the API key in force then.
    return Agent(
        output_type=AIReview,
        instructions=INSTRUCTIONS,
        model_settings=ModelSettings(max_tokens=2000, temperature=0),
    )


def score_text(prompt: str) -> AIReview:
    """One response's review. The one place that calls the model."""
    from connect_labs.ai import claude

    return _agent().run_sync(prompt, model=claude.model(model_name())).output


def build_prompt(call, response) -> str:
    """What the model reads: the call, its criteria, the response's answers in order, then its follow-ups."""
    from connect_labs.marketplace import followup_responses
    from connect_labs.solicitations.answers import answer_text

    lines = [f"# Call: {call.title}", ""]
    if call.description:
        lines += ["## What the call asks for", call.description.strip(), ""]
    if call.scope_of_work and call.scope_of_work.strip() != (call.description or "").strip():
        lines += ["## Scope of work", call.scope_of_work.strip(), ""]
    lines.append("## Evaluation criteria")
    for c in call.evaluation_criteria or []:
        guide = c.get("scoring_guide") or c.get("description") or ""
        lines.append(f"- id `{c.get('id')}`: {c.get('name')} (weight {c.get('weight') or 0}%). {guide}".rstrip())
    lines += ["", "## Allowed flags"]
    lines += [f"- `{key}`: {meaning['definition']}" for key, meaning in vocabulary.FLAGS.items()]
    lines += ["", "## The response's answers"]
    answers = response.responses or {}
    for q in call.questions or []:
        text = answer_text(answers.get(q.get("id"), "")) or "(no answer)"
        lines += [f"### {q.get('text') or q.get('question_text') or q.get('id')}", str(text), ""]
    for f in followup_responses.answers_for(call, [response]).get(response.pk, []):
        lines += [f"## Follow-up form the applicant answered after applying: {f['program']}", ""]
        for a in f["answers"]:
            lines += [f"### {a['question']}", a["answer"], ""]
    return "\n".join(lines)


def find_call(user, solicitation_id=None, slug: str = ""):
    """The call to review, by id or slug, if `user` may open its Review tab; else `NoSuchCall`."""
    from connect_labs.solicitations import access
    from connect_labs.solicitations.data_access import SolicitationsDataAccess

    call = None
    if solicitation_id:
        call = SolicitationsDataAccess(user=user).get_solicitation_by_id(int(solicitation_id))
    elif slug:
        from connect_labs.solicitations.local_models import Solicitation

        call = Solicitation.objects.select_related("owner_org").filter(slug=slug).first()
    if call is None or not access.can_open_review(user, call):
        _refuse(user, call, solicitation_id or slug)
    return call


def _review_data(call, result: AIReview, model: str) -> dict:
    criteria = {c.get("id") for c in call.evaluation_criteria or []}
    scores = {s.criterion_id: s.score for s in result.scores if s.criterion_id in criteria}
    notes = {s.criterion_id: s.reason for s in result.scores if s.criterion_id in criteria}
    return {
        "kind": "ai",
        "criteria_scores": scores,
        "criteria_notes": notes,
        "outcome": result.outcome,
        "strengths": result.strengths,
        "concerns": result.concerns,
        "flags": [f for f in result.flags if vocabulary.flag_key(f)],
        "ask_next": result.ask_next,
        "provenance": {"model": model, "skill": SKILL},
    }


def run(user, call, response_ids=None, demonstration: bool = False, replace: bool = False) -> dict:
    """Review each submitted response to `call` (or those in `response_ids`) as `user`; a failure never stops the rest.

    Returns {call, model, reviewed: [{response_id, review_id, score, outcome}], skipped: [{response_id, why}],
    failed: [{response_id, error}]}.
    """
    from django.core.exceptions import PermissionDenied, ValidationError
    from django.utils import timezone

    from connect_labs.solicitations import access
    from connect_labs.solicitations.data_access import SolicitationsDataAccess
    from connect_labs.solicitations.local_models import REVIEW_AI, SolicitationReview

    if not access.can_open_review(user, call):
        _refuse(user, call, call.pk)
    if not call.evaluation_criteria:
        raise ValueError("This call has no evaluation criteria to score against.")
    responses = call.responses.exclude(status="draft").order_by("pk")
    wanted = {int(r) for r in response_ids or []}
    if wanted:
        unknown = wanted - set(responses.values_list("pk", flat=True))
        if unknown:
            raise ValueError(f"Not submitted responses to this call: {sorted(unknown)}.")
        responses = responses.filter(pk__in=wanted)
    has_ai = set(
        SolicitationReview.objects.filter(response__solicitation=call, kind=REVIEW_AI).values_list(
            "response_id", flat=True
        )
    )
    da = SolicitationsDataAccess(user=user)
    model = model_name()
    out = {"call": call.public_id, "slug": call.slug, "model": model, "reviewed": [], "skipped": [], "failed": []}
    for response in responses:
        if response.pk in has_ai and not replace:
            out["skipped"].append(
                {"response_id": response.pk, "why": "already has an AI review (replace=true redoes it)"}
            )
            continue
        try:
            result = score_text(build_prompt(call, response))
            data = _review_data(call, result, model)
            if demonstration and access.can_demonstrate(user, response):
                data["demonstration"] = True
            review = da.create_review(response.pk, data)
            if replace:
                # An earlier AI review by someone else (an agent's pass) is kept as history, not deleted:
                # the response keeps one standing AI review, this one.
                SolicitationReview.objects.filter(response=response, kind=REVIEW_AI).exclude(pk=review.pk).update(
                    superseded_at=timezone.now()
                )
        except (PermissionDenied, ValidationError) as e:
            out["failed"].append({"response_id": response.pk, "error": "; ".join(getattr(e, "messages", [str(e)]))})
            continue
        except Exception as e:  # noqa: BLE001 -- a model error on one response must not stop the rest
            logger.exception("labs AI review failed on response %s", response.pk)
            out["failed"].append({"response_id": response.pk, "error": f"{type(e).__name__}: {e}"[:300]})
            continue
        out["reviewed"].append(
            {"response_id": response.pk, "review_id": review.pk, "score": review.score, "outcome": review.outcome}
        )
    return out
