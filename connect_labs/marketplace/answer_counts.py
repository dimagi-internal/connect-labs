"""How many submissions gave each answer to a round's questions, in a form short enough to receive whole.

An answer the form offered (a choice, a rank) is listed with its count. One the applicant typed
can name a person, and typed answers rarely repeat, so it is listed only when several submissions
gave the same one. The rest are counted under ``not_listed``, never shown.
"""

from __future__ import annotations

from collections import Counter

from django.db.models.fields.json import KeyTransform

from connect_labs.solicitations.answers import OTHER, chosen

#: The most questions counted at once. A ranking is one question per row of its grid.
MAX_QUESTIONS = 30
#: The most answers listed for one question, and for all of them together.
MAX_VALUES, MAX_VALUES_IN_ALL = 25, 240
#: A typed answer is listed once this many submissions gave it.
MIN_TYPED = 3
MAX_VALUE_CHARS, MAX_QUESTION_CHARS = 100, 200


def _short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _plain(text) -> str:
    """One spacing, so an option the form holds with a stray space is still the answer that picked it."""
    return " ".join(str(text).split())


def count_answers(rows, questions: list[dict]) -> list[dict]:
    """Per question: how many answered, and its answers with their counts, most given first.

    ``rows`` are the submissions. Several choices in one answer each count, once per submission.
    Which questions the caller may read is for the caller of this function to have settled.
    """
    if not questions:
        return []
    names = {f"_answer_{i}": KeyTransform(q["id"], "responses") for i, q in enumerate(questions)}
    counts: list[Counter] = [Counter() for _ in questions]
    answered = [0] * len(questions)
    # A typed answer's first spelling stands for the others: "Radio", "radio ".
    spelling: list[dict] = [{_plain(o): _plain(o) for o in q.get("options") or [] if o != OTHER} for q in questions]
    offered = [set(s) for s in spelling]
    for given in rows.order_by("pk").values_list(*names.values()).iterator():
        for i, value in enumerate(given):
            keys = set()
            for text in chosen(questions[i], value):
                text = _plain(text)
                if not text:
                    continue
                # A pair, so a typed answer never passes for an offered one.
                key = (True, text) if text in offered[i] else (False, text.casefold())
                spelling[i].setdefault(key[1], text)
                keys.add(key)
            answered[i] += bool(keys)
            counts[i].update(keys)

    most = min(MAX_VALUES, MAX_VALUES_IN_ALL // len(questions))
    out = []
    for i, question in enumerate(questions):
        order = {_plain(o): n for n, o in enumerate(question.get("options") or [])}
        listable = [(key, n) for key, n in counts[i].items() if key[0] or n >= MIN_TYPED]
        # Ties read in the form's own order.
        listable.sort(key=lambda kn: (-kn[1], order.get(kn[0][1], len(order)), kn[0][1]))
        listed = listable[:most]
        out.append(
            {
                "question_id": question["id"],
                "question": _short(question["text"], MAX_QUESTION_CHARS),
                "answered": answered[i],
                "values": [{"value": _short(spelling[i][key[1]], MAX_VALUE_CHARS), "count": n} for key, n in listed],
                "not_listed": {
                    "values": len(counts[i]) - len(listed),
                    "count": sum(counts[i].values()) - sum(n for _, n in listed),
                },
            }
        )
    return out
