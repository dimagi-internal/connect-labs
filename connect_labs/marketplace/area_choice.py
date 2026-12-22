"""How applicants say they chose the areas they work in, read by an AI.

A round's goals ask "Can LLOs credibly guide where to implement?", and its form
asked each applicant how they chose their areas (`goals.area_choice_questions`,
one question id per form: the answers come in English and French). This reads
each answer and files it as one of three kinds, with a one-line reason:

    data   cites surveys, health or population data, assessments, evidence
    need   names a need (poverty, distance, disease) but shows no evidence
    other  where they already are, access, a donor's choice, or not stated

Answers the applicant gave on a follow-up form about where they would work and
what guided that (`followup_responses`, a form's `area_questions`) are read with
it, as one answer: a follow-up arriving changes the text, so it is read again.

The label is kept on the submission (`AreaChoiceLabel`) with a hash of the text
it read, so a run reads only answers that are new or have changed: re-running
after an import picks up new submissions and leaves the rest alone. The round
page (`goals.progress`) grades the share labelled `data`.

Runs server-side only: the Celery task `classify_area_choices` (queued after an
EOI import, by the MCP tool `marketplace_round_area_choice_classify`, or by
`manage.py marketplace_area_choice`).
"""

from __future__ import annotations

import hashlib
import logging
from functools import lru_cache
from typing import Literal

from django.conf import settings
from django.utils import timezone
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "anthropic:claude-sonnet-4-6"

INSTRUCTIONS = """You read one answer from a community health organisation applying to a funding round.
The question was: "How did you choose the areas (districts, regions) you work in?"
The answer may be in English or French. It may go on with the organisation's answers to a later
follow-up form, each starting with a line like "[Follow-up, CHC]", about where they would work and
what need or data guided that: read them all together as one answer.

Classify the answer as exactly one of:
- "data": it says the areas were chosen using evidence: a survey (DHS, MICS, SMART, a baseline),
  health facility or HMIS/DHIS2 data, population or census data, mortality or malnutrition rates,
  a needs assessment or mapping exercise, government or ministry data. Naming the source or the
  figure is enough; it need not be detailed.
- "need": it names a need or a hardship (poverty, high disease burden, distance from facilities,
  underserved, vulnerable people) but gives no evidence for how that need was established.
- "other": anything else: where the organisation is already based or already works, access or
  security, a donor's or government's assignment without saying on what basis, community request,
  or the answer does not say how the areas were chosen.

If an answer cites evidence AND names a need, it is "data".
Give a one-line reason in English (at most 25 words) that points to what in the answer decided it.
Never invent anything the answer does not say."""


class AreaChoice(BaseModel):
    label: Literal["data", "need", "other"]
    reason: str = Field(description="One line, in English, at most 25 words.")


def model_name() -> str:
    return getattr(settings, "MARKETPLACE_AREA_CHOICE_MODEL", "") or DEFAULT_MODEL


@lru_cache(maxsize=1)
def _agent():
    from pydantic_ai import Agent
    from pydantic_ai.settings import ModelSettings

    # No model: each run is given one, on the API key in force then.
    return Agent(
        output_type=AreaChoice,
        instructions=INSTRUCTIONS,
        model_settings=ModelSettings(max_tokens=300, temperature=0),
    )


def classify_text(text: str) -> AreaChoice:
    """One answer's label and reason. The one place that calls the model."""
    from connect_labs.ai import claude

    return _agent().run_sync(text, model=claude.model(model_name())).output


def answer_hash(text: str) -> str:
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def compose(own: str, extras: list[tuple[str, str]]) -> str:
    """The text an answer is labelled on: the applicant's own answer, then each follow-up's."""
    parts = [own] if own else []
    parts += [f"[{label}]\n{text}" for label, text in extras]
    return "\n\n".join(parts)


def answers(round_) -> list[tuple]:
    """(response, answer text) for every submission that answered the question, or a follow-up's."""
    from connect_labs.marketplace import followup_responses
    from connect_labs.marketplace.goals import _first_answer

    questions = (round_.goals or {}).get("area_choice_questions") or []
    if not questions:
        return []
    extras = followup_responses.area_extras(round_)
    out = []
    for response in round_.responses.select_related("area_choice_label").order_by("pk"):
        text = compose(_first_answer(response, questions), extras.get(response.pk, []))
        if text:
            out.append((response, text))
    return out


def stale(round_) -> list[tuple]:
    """The answers with no label yet, or whose text changed since it was labelled."""
    out = []
    for response, text in answers(round_):
        label = getattr(response, "area_choice_label", None)
        if label is None or label.answer_hash != answer_hash(text):
            out.append((response, text))
    return out


def classify_round(round_, limit: int | None = None) -> dict:
    """Label every stale answer in the round; one failure never stops the rest."""
    from connect_labs.solicitations.local_models import AreaChoiceLabel

    todo = stale(round_)
    if limit is not None:
        todo = todo[:limit]
    model = model_name()
    done = failed = 0
    for response, text in todo:
        try:
            result = classify_text(text)
        except Exception:
            logger.exception("area choice: could not classify response %s", response.pk)
            failed += 1
            continue
        AreaChoiceLabel.objects.update_or_create(
            response=response,
            defaults={
                "label": result.label,
                "reason": result.reason.strip()[:500],
                "answer_hash": answer_hash(text),
                "model": model,
                "labelled_at": timezone.now(),
            },
        )
        done += 1
    return {"slug": round_.slug, "classified": done, "failed": failed, "remaining": len(stale(round_))}


def queue(round_) -> bool:
    """Queue a classification run for a round whose goals name the question."""
    if not (round_.goals or {}).get("area_choice_questions"):
        return False
    from connect_labs.marketplace.tasks import classify_area_choices

    classify_area_choices.delay(round_.pk)
    return True
