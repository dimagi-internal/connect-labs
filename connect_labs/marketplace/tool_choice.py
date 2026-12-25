"""How applicants choose their digital tools: for their own reasons, or because someone required it.

A round can ask whether its applicants would want a tool or only accept it to
be funded. No form can settle that, but how an organisation came to the tools it
already uses is evidence, and the follow-up forms (`followup_responses`) ask it.
The page shows it as a goal row with no verdict.

Set in the round's goals (`goals.tool_choice`), naming the follow-up forms' own
question ids, one per language:

    question  the row's question, as the page asks it
    reasons   {questions, options: [{label, kind, answers}]}: what decided the
              tools. `kind` is "own" (the organisation's reason) or "outside"
              (a donor, government or partner required it)
    tools     {questions, options: [{label, answers}]}: the tools it has used
    figures   [{label, questions, answers}]: shares shown as tiles, each of the
              organisations that answered its question. At most 6
    compare   {tool, from}: a tool in `tools` whose users are set beside everyone
              else, shown only once both groups have `from` organisations (30 if
              not set), because a split of ten people reads as a finding and is not

`answers` are read from the start of an option, ignoring case, accents and the
shape of an apostrophe, so "A donor" and "Un bailleur" can name one reason.

One organisation counts once per question, with its latest answer, however many
follow-up forms it sent, and each figure is out of those who answered its own
question. A follow-up linked to no applicant is not counted. A question that
asks for a person's contact details is refused: the row prints answers.
"""

from __future__ import annotations

import functools
import re

from django.core.exceptions import ValidationError

from connect_labs.marketplace.accents import strip_accents

OWN, OUTSIDE, BOTH, OTHER = "own", "outside", "both", "other"
# In the order the bar draws them.
KINDS = (
    (OWN, "Own reasons only"),
    (BOTH, "Both"),
    (OUTSIDE, "Outside requirement only"),
    (OTHER, "Another reason"),
)
DEFAULT_COMPARE_FROM = 30
MAX_FIGURES = 6


def normalise(raw, followup_forms: list[dict]) -> dict:
    """The settings as stored, checked against the questions the follow-up forms ask."""
    _keys(raw, {"question", "reasons", "tools", "figures", "compare"}, "tool_choice")
    from connect_labs.marketplace.responses import personal_question_ids

    asked, personal = set(), set()
    for form in followup_forms or []:
        on_form = [q for q in form.get("questions") or [] if q.get("id")]
        asked |= {q["id"] for q in on_form}
        personal |= personal_question_ids(on_form)
    asked -= personal
    question = _text(raw.get("question"))
    if not question:
        raise ValidationError("tool_choice needs its question.")
    out: dict = {"question": question, "reasons": _choices(raw.get("reasons"), "reasons", asked, kinds=True)}
    if raw.get("tools") is not None:
        out["tools"] = _choices(raw["tools"], "tools", asked)

    figures = []
    for item in _list(raw.get("figures"), "figures"):
        _keys(item, {"label", "questions", "answers"}, "tool_choice figure")
        figures.append({**_option(item, "figure"), "questions": _ids(item.get("questions"), "figure", asked)})
    if len(figures) > MAX_FIGURES:
        raise ValidationError(f"tool_choice: at most {MAX_FIGURES} figures.")
    if len({f["label"] for f in figures}) != len(figures):
        raise ValidationError("tool_choice figures: labels must be different.")
    if figures:
        out["figures"] = figures

    if raw.get("compare") is not None:
        _keys(raw["compare"], {"tool", "from"}, "tool_choice compare")
        tool, at_least = _text(raw["compare"].get("tool")), raw["compare"].get("from", DEFAULT_COMPARE_FROM)
        if tool not in {o["label"] for o in out.get("tools", {}).get("options", [])}:
            raise ValidationError("tool_choice compare: tool must be the label of one of its tools.")
        if isinstance(at_least, bool) or not isinstance(at_least, int) or at_least < 1:
            raise ValidationError("tool_choice compare: from must be a positive whole number.")
        out["compare"] = {"tool": tool, "from": at_least}
    return out


def _keys(raw, known: set[str], name: str) -> None:
    if not isinstance(raw, dict):
        raise ValidationError(f"{name} must be an object.")
    unknown = sorted(set(raw) - known)
    if unknown:
        raise ValidationError(f"Unknown {name} keys: {', '.join(unknown)}")


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _list(value, name: str) -> list:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValidationError(f"tool_choice {name} must be a list.")
    return value


def _ids(raw, name: str, asked: set[str]) -> list[str]:
    ids = [str(q) for q in _list(raw, f"{name} questions")]
    missing = [q for q in ids if q not in asked]
    if not ids or missing:
        raise ValidationError(
            f"tool_choice {name}: "
            + (
                f"questions not on the follow-up forms, or asking for contact details: {', '.join(missing)}"
                if missing
                else "needs its questions"
            )
        )
    return ids


def _option(item: dict, name: str) -> dict:
    label = _text(item.get("label"))
    answers = [str(a).strip() for a in _list(item.get("answers"), f"{name} answers") if str(a).strip()]
    if not label or not answers:
        raise ValidationError(f"tool_choice {name}: each needs a label and the answers that count.")
    return {"label": label, "answers": answers}


def _choices(raw, name: str, asked: set[str], kinds: bool = False) -> dict:
    _keys(raw, {"questions", "options"}, f"tool_choice {name}")
    options = []
    for item in _list(raw.get("options"), f"{name} options"):
        _keys(item, {"label", "answers"} | ({"kind"} if kinds else set()), f"tool_choice {name} option")
        option = _option(item, name)
        if kinds:
            if item.get("kind") not in (OWN, OUTSIDE):
                raise ValidationError(f"tool_choice reason {option['label']!r}: kind is 'own' or 'outside'.")
            option["kind"] = item["kind"]
        options.append(option)
    if not options:
        raise ValidationError(f"tool_choice {name} needs its options.")
    if len({o["label"] for o in options}) != len(options):
        raise ValidationError(f"tool_choice {name}: labels must be different.")
    return {"questions": _ids(raw.get("questions"), name, asked), "options": options}


def _plain(text: str) -> str:
    return strip_accents(text.replace("’", "'"), "NFD").casefold().strip()


@functools.lru_cache(maxsize=512)
def _option_pattern(answer: str) -> re.Pattern:
    """Where an option starts in a folded cell. The same few options are looked for in every answer."""
    return re.compile(r"(?:^|, )" + re.escape(_plain(answer)))


def ticked(text: str, answers: list[str]) -> bool:
    """Whether any of `answers` starts an option of this answer.

    A follow-up is stored as its sheet's cell, which joins the options ticked
    with ", ". An option can hold a comma of its own, so the cell is not split:
    an option starts where the cell does, or after a ", ".
    """
    return _starts_an_option(_plain(text), answers)


def _starts_an_option(cell: str, answers: list[str]) -> bool:
    """`ticked`, for a cell already folded: fold it once, then ask about each option."""
    return any(_option_pattern(a).search(cell) for a in answers)


def _latest(followups: list, questions: list[str]) -> str:
    """The newest non-blank answer to one question, whichever form (or language) asked it."""
    for f in followups:
        for qid in questions:
            value = (f.answers or {}).get(qid)
            text = ", ".join(str(v) for v in value) if isinstance(value, (list, tuple)) else str(value or "")
            if text.strip():
                return text.strip()
    return ""


def row(settings: dict, followups: list[tuple[dict, list]]) -> dict:
    """The goal row. `followups` pairs each applicant with its follow-ups, newest first."""
    reasons, tools = settings["reasons"], settings.get("tools")
    # Everyone who sent a follow-up: an answer to one question counts whether or not the others were answered.
    everyone = []
    for applicant, rows in followups:
        if not rows:
            continue
        text = _latest(rows, reasons["questions"])
        reasons_cell = _plain(text)
        given = [o for o in reasons["options"] if _starts_an_option(reasons_cell, o["answers"])]
        used = _latest(rows, tools["questions"]) if tools else ""
        tools_cell = _plain(used)
        kinds = {o["kind"] for o in given}
        everyone.append(
            {
                "applicant": applicant,
                # Blank where they did not say what decided their tools.
                "kind": "" if not text else BOTH if len(kinds) == 2 else next(iter(kinds), OTHER),
                "reasons": [o["label"] for o in given],
                # Their own words when no listed reason was ticked.
                "text": "" if given else text,
                "tools": (
                    [o["label"] for o in tools["options"] if _starts_an_option(tools_cell, o["answers"])]
                    if tools
                    else []
                ),
                # No answer is not the same as using none of them.
                "tools_answered": bool(used),
                "figures": {
                    f["label"]: ticked(answer, f["answers"]) if (answer := _latest(rows, f["questions"])) else None
                    for f in settings.get("figures", [])
                },
            }
        )
    organisations = [o for o in everyone if o["kind"]]
    with_tools = [o for o in everyone if o["tools_answered"]]
    labels = dict(KINDS)
    order = {key: i for i, (key, _) in enumerate(KINDS)}
    organisations.sort(key=lambda o: (order[o["kind"]], (o["applicant"]["name"] or "").lower()))
    for o in organisations:
        o["kind_label"] = labels[o["kind"]]

    total = len(organisations)
    counts = {key: sum(1 for o in organisations if o["kind"] == key) for key, _ in KINDS}
    return {
        "key": "tool_choice",
        "question": settings["question"],
        "status": "partial",
        "summary": "No answers yet on what decided their tools",
        "answered": total,
        "not_answered": len(everyone) - total,
        "kinds": [
            {"key": key, "label": label, "count": counts[key], "pct": _share(counts[key], total)}
            for key, label in KINDS
            if key != OTHER or counts[key]
        ],
        "reasons": _bars(reasons["options"], organisations, "reasons"),
        "tools": _bars(tools["options"], with_tools, "tools") if tools else [],
        "tools_answered": len(with_tools),
        "figures": [_figure(f["label"], everyone) for f in settings.get("figures", [])],
        # Any of the three: one question's answers show even where the others have none.
        "has_answers": any(
            o["kind"] or o["tools_answered"] or any(v is not None for v in o["figures"].values()) for o in everyone
        ),
        "compare": _compare(settings, with_tools),
        "organisations": organisations,
    }


def _bars(options: list[dict], organisations: list[dict], key: str) -> list[dict]:
    """How many named each option, most first; reasons keep outside requirements together."""
    total = len(organisations)
    rows = []
    for o in options:
        count = sum(1 for org in organisations if o["label"] in org[key])
        rows.append({"label": o["label"], "kind": o.get("kind", ""), "count": count, "pct": _share(count, total)})
    return sorted(rows, key=lambda r: (r["kind"] != OUTSIDE if r["kind"] else False, -r["count"]))


def _figure(label: str, organisations: list[dict]) -> dict:
    answers = [o["figures"][label] for o in organisations if o["figures"][label] is not None]
    return {"label": label, "value": sum(answers), "answered": len(answers)}


def _compare(settings: dict, organisations: list[dict]) -> dict | None:
    """One tool's users beside everyone else who said what they use; `ready` only when both are large enough."""
    wanted = settings.get("compare")
    if not wanted:
        return None
    tool = wanted["tool"]
    users = [o for o in organisations if tool in o["tools"]]
    others = [o for o in organisations if tool not in o["tools"]]
    if min(len(users), len(others)) < wanted["from"]:
        return {"tool": tool, "ready": False, "from": wanted["from"], "users": len(users), "others": len(others)}
    rows = [
        {
            "label": "Named an outside requirement",
            "users": _required(users),
            "others": _required(others),
        }
    ]
    for f in settings.get("figures", []):
        # "Used this tool" is what splits the groups, so it compares nothing.
        if _is_use_of(tool, f, settings["tools"]):
            continue
        rows.append({"label": f["label"], "users": _figure(f["label"], users), "others": _figure(f["label"], others)})
    for r in rows:
        for side in ("users", "others"):
            # None, not 0%, where nobody in the group answered.
            answered = r[side]["answered"]
            r[side]["pct"] = round(_share(r[side]["value"], answered)) if answered else None
        r["sides"] = [r["users"], r["others"]]
    return {"tool": tool, "ready": True, "users": len(users), "others": len(others), "rows": rows}


def _required(organisations: list[dict]) -> dict:
    """How many named an outside requirement, of those who said what decided their tools."""
    kinds = [o["kind"] for o in organisations if o["kind"]]
    return {"value": sum(k in (OUTSIDE, BOTH) for k in kinds), "answered": len(kinds)}


def _is_use_of(tool: str, figure: dict, tools: dict) -> bool:
    """Whether a figure counts the use of `tool`: read from its settings, since a real
    difference can also be all of one group and none of the other."""
    answers = next(o["answers"] for o in tools["options"] if o["label"] == tool)
    return bool(set(figure["questions"]) & set(tools["questions"])) and any(
        ticked(a, answers) for a in figure["answers"]
    )


def _share(value: int, total: int) -> float:
    return round(100 * value / total, 1) if total else 0
