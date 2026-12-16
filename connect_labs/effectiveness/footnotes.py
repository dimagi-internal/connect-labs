"""Footnotes: one vocabulary for what a reader should know about a figure, said once per table.

Every table of countries and programmes (the scenario's by-country table, a group's countries across its scenarios,
the country page, their CSVs and the agent tools) marks a figure with a number and lists each note in full under the
table. The notes are worked out here, from a row of ``sizing.market_of``'s answer and the country's model inputs
(``register.fallbacks``), so a page, a CSV and an agent say the same thing in the same words.

A ``Note`` has a stable ``key`` (what kind of note: ``KINDS``), a ``short`` label (a few words, for a tooltip or a
CSV cell) and its ``text`` in full. Two notes with the same text are the same note: a table numbers each distinct text
once (``Book``), so "Below the bar" is one footnote however many cells it marks, and "sources disagree" quoting a
country's own bracket is one per country. ``scope`` says where a marker goes: on a programme's figure (``cell``), on
the country (``row``, true of every programme there), or on a programme's column (``column``: the chosen inputs it runs
under).

Usage terms are not notes: a figure says its source and method plainly, and the people using it decide how to share it.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

from connect_labs.effectiveness import market

#: Every kind of note, with its short label: the vocabulary a reader learns once.
KINDS: dict[str, str] = {
    "below_bar": "below the bar",
    "some_below": "some of its territories below the bar",
    "not_valued": "no model inputs: not valued",
    "sized_nationally": "sized at country level",
    "unsurveyed": "some regions have no survey figure",
    "regional_lbw": "regional low-birthweight rate",
    "sources_disagree": "published input estimates differ by more than 2x",
    "births_off": "births far from the UN's",
    "partial": "partial counts: a floor",
    "kc_flat": "the model's single risk figure",
    "far_from_country": "far from its country's figure",
    "input_fallback": "a model input is a fallback",
    "baseline_fallback": "baseline source holds no figure: UN used",
    "later_fallback": "no fertility figure: model's 2.0 used",
    "choices": "scenario inputs applied",
    "not_in_scenario": "not in this scenario",
    "not_run": "scenario cannot be run",
    "whole_market": "whole market, not the plan",
}


@dataclass(frozen=True)
class Note:
    key: str
    text: str
    scope: str = "cell"

    @property
    def short(self) -> str:
        return KINDS[self.key]

    def as_dict(self) -> dict:
        return {**asdict(self), "short": self.short}


def programme_code(model: str) -> str:
    return model.upper()


def for_row(model: str, row: dict, bar: float) -> list[Note]:
    """What a reader should know about one programme's figure in one place (a row of ``market.size``), in the order a
    reader needs it: whether it is valued at all, then the counts, then the inputs."""
    code = programme_code(model)
    out: list[Note] = []
    if not row.get("modelled", True):
        out.append(
            Note(
                "not_valued",
                f"{code} has no model inputs for this country: its people count in the market, but it is not valued "
                "(no multiple, never counted as clearing the bar).",
            )
        )
    elif row.get("multiple") is not None and not row.get("clears_bar"):
        out.append(below_bar(bar))
    if row.get("sized_at") == "country":
        out.append(
            Note(
                "sized_nationally",
                "Sized at country level: no survey places this country by region, so it is sized whole from its "
                "national counts.",
                "row",
            )
        )
    if row.get("sized_at") == "unsurveyed_region":
        out.append(
            Note(
                "unsurveyed",
                "No survey figure for this region: its people are counted, and its country's figures are used where "
                "Labs has none of its own.",
                "row",
            )
        )
    if row.get("unsurveyed"):
        u = row["unsurveyed"]
        share = f", {u['share'] * 100:.0f}% of its under-fives" if u.get("share") is not None else ""
        out.append(
            Note(
                "unsurveyed",
                f"{u['regions']} of its {u['of']} regions have no survey figure{share}: their people are counted at "
                "the country's figures.",
                "row",
            )
        )
    if row.get("regional_proxy"):
        what = "low-birthweight" if market.UNITS[model].measure == "births_lbw" else "count's"
        out.append(
            Note(
                "regional_lbw",
                f"The {what} rate is its UN subregion's: the country publishes no national one.",
            )
        )
    if row.get("partial"):
        out.append(Note("partial", "Some of its areas have no count, so the total is a floor (shown with +)."))
    if row.get("births_off"):
        pct = row.get("births_vs_wpp")
        said = f" (ours are {pct * 100:.0f}% of the UN's)" if pct is not None else ""
        out.append(
            Note(
                "births_off",
                f"Births more than 15% from the UN World Population Prospects'{said}, so the counts are less sure.",
                "row",
            )
        )
    if row.get("far_from_country"):
        out.append(
            Note(
                "far_from_country",
                "A place's newborn mortality is more than twice (or under half) its country's: check the source.",
            )
        )
    if model == "kc" and row.get("risk") is not None and row.get("risk_basis") != "place":
        out.append(
            Note(
                "kc_flat",
                f"KC's risk is the model's single figure ({row['risk'] * 100:.0f}%) in every country, not scaled to "
                "this one, so every country gets the same multiple.",
            )
        )
    bracket = row.get("source_bracket") or {}
    if bracket.get("disagree"):
        out.append(Note("sources_disagree", disagree_text(code, bracket.get("disagreement"))))
    for n in row.get("input_notes") or []:
        if n.get("kind") == "source" and n.get("fallback") and not n.get("derived"):
            out.append(
                Note(
                    "baseline_fallback",
                    f"{code}: the baseline method's source holds no figure for this country, so the UN estimate "
                    "(IGME 2024) is used.",
                )
            )
            break
    if any(n.get("kind") == "later" and n.get("fallback") for n in row.get("input_notes") or []):
        out.append(
            Note(
                "later_fallback",
                "MBW later children: Labs holds no fertility figure here, so the model's own 2.0 is used.",
            )
        )
    return out


def disagree_text(code: str, got: dict | None) -> str:
    """The "sources disagree" note: which published input estimates are more than 2x apart, quoted, and how far the
    result moves across them (``sizing_hooks.disagreement``). The results themselves are never what is 2x apart."""
    if not got:
        return f"{code}: published estimates of an input behind this country's figure differ by more than 2x."
    s = got["sentence"].rstrip(".")
    text = f"{code}: {s[0].lower()}{s[1:]}"
    return text + (f"; {got['result']}." if got.get("result") else ".")


def disagree_over_places(code: str, got: list[dict | None]) -> Note:
    """One "sources disagree" note for a country sized as several territories: the published estimates are the
    country's (the same for every territory), and the result's range runs over all its territories, so the note is
    said once per country rather than once per territory."""
    said = [g for g in got if g]
    if not said:
        return Note("sources_disagree", disagree_text(code, None))
    lows = [g["low"] for g in said if g.get("low") is not None]
    highs = [g["high"] for g in said if g.get("high") is not None]
    merged = {"sentence": said[0]["sentence"], "result": ""}
    if lows and highs:
        merged["result"] = (
            f"across them its {len(said)} places' results run from {min(lows):.1f}x to {max(highs):.1f}x"
        )
    return Note("sources_disagree", disagree_text(code, merged))


def below_bar(bar: float) -> Note:
    return Note("below_bar", f"Below the bar: under {bar:g}x GiveWell's benchmark.")


def some_below(bar: float) -> Note:
    """A country sized as several territories that clears the bar as a whole (its multiple blended by spend) while
    some of its territories do not: said once, not "below the bar" on a figure that clears it."""
    return Note(
        "some_below",
        f"Clears the bar as a whole, but some of its territories are under {bar:g}x GiveWell's benchmark.",
    )


def births_off_over_places(got: list[float | None]) -> Note:
    """One "births far from the UN's" note for a country sized as several territories: the comparison is the
    country's, so it is said once, with the range over its territories."""
    pcts = [p for p in got if p is not None]
    if not pcts:
        said = ""
    elif min(pcts) == max(pcts) or len(pcts) == 1:
        said = f" (ours are {pcts[0] * 100:.0f}% of the UN's)"
    else:
        said = f" (ours run from {min(pcts) * 100:.0f}% to {max(pcts) * 100:.0f}% of the UN's across its places)"
    return Note(
        "births_off",
        f"Births more than 15% from the UN World Population Prospects'{said}, so the counts are less sure.",
        "row",
    )


def for_inputs(model: str, weak: list[dict]) -> list[Note]:
    """A note per place input that rests on a fallback (``register.fallbacks``): the input, why it is weak, its
    source, and the models' own word on it where that explains the fallback."""
    code = programme_code(model)
    out = []
    for w in weak:
        text = f"{code} input: {w['label']}: {w['why']}"
        if w.get("source") and w["source"] not in w["why"]:
            text += f" ({w['source']})"
        note = (w.get("note") or "").strip().rstrip(".")
        if note and (w.get("basis") != "survey" or "publish" in note.lower()):
            text += f". {note}"
        out.append(Note("input_fallback", text + "."))
    return out


def for_column(model: str, used: list[str], whose: str = "this scenario's inputs") -> list[Note]:
    """The chosen inputs a programme ran under, named, where any differ from the models as published. ``whose`` names
    them ("this scenario's inputs"; on Implementations, "the inputs set on this page")."""
    if not used:
        return []
    return [Note("choices", f"{programme_code(model)} runs under {whose}: {'; '.join(used)}.", "column")]


def not_in(label: str, entry: dict | None) -> Note:
    """A country a scenario has no figure for: asked for but not sized (with why), or not among its places.
    ``label`` names the scenario (blank: "this scenario")."""
    which = f"“{label}”" if label else "this scenario"
    if entry:
        return Note("not_in_scenario", f"Not sized in {which}: {entry['reason']}.")
    return Note("not_in_scenario", f"Not among the places of {which}.")


def not_run(label: str, error: str) -> Note:
    return Note("not_run", f"“{label}” cannot be run now: {error}", "column")


class Book:
    """The notes of one table, numbered once each in the order they are first used."""

    def __init__(self):
        self._by_text: dict[str, int] = {}
        self._notes: list[Note] = []

    def add(self, notes: list[Note]) -> list[int]:
        out = []
        for n in notes:
            if n.text not in self._by_text:
                self._notes.append(n)
                self._by_text[n.text] = len(self._notes)
            num = self._by_text[n.text]
            if num not in out:
                out.append(num)
        return out

    def entries(self) -> list[dict]:
        return [{"n": i, **n.as_dict()} for i, n in enumerate(self._notes, 1)]
