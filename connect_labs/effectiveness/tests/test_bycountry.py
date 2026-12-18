"""One row per country: the footnote vocabulary, the input register and the by-country tables of a scenario and of a
group, with the pages, CSVs and JSON that carry them. Numbers are the sizing's: these tests check the shape."""

import csv
import datetime
import io

import pytest
from django.urls import reverse

from connect_labs.effectiveness import bycountry, footnotes, register, saved, scenario_groups, sizing_hooks
from connect_labs.effectiveness.footnotes import Book, Note

TODAY = datetime.date(2026, 12, 2)


def row(iso3="NGA", country="Nigeria", **o):
    out = {
        "key": iso3,
        "iso3": iso3,
        "country": country,
        "name": country,
        "units": 1000.0,
        "units_all": 1000.0,
        "market_usd": 10_000.0,
        "deaths_averted": 5.0,
        "multiple": 9.0,
        "modelled": True,
        "clears_bar": True,
        "cost_per_person": 10.0,
        "partial": False,
        "regional_proxy": False,
        "births_off": False,
        "births_vs_wpp": None,
        "far_from_country": False,
        "risk": None,
        "risk_basis": "model",
        "input_notes": [],
        "source_bracket": None,
    }
    return {**out, **o}


def model(name, rows, plan=False):
    counted = [r for r in rows if r["market_usd"] is not None]
    clearing = [r for r in counted if r["clears_bar"]]
    return {
        "model": name,
        "noun": {"chc": "children under 5", "mbw": "births", "kc": "low-birthweight newborns"}[name],
        "rows": rows,
        **({"plan": {"totals": {}}} if plan else {}),
        "totals": {
            "places": len(rows),
            "units": sum(r["units"] for r in counted),
            "market_usd": sum(r["market_usd"] for r in counted),
            "deaths_averted": sum(r["deaths_averted"] for r in counted),
            "multiple": sum(r["market_usd"] * r["multiple"] for r in counted if r["multiple"])
            / sum(r["market_usd"] for r in counted if r["multiple"]),
            "clearing_countries": len(clearing),
            "clearing_units": sum(r["units"] for r in clearing),
            "clearing_usd": sum(r["market_usd"] for r in clearing),
            "is_floor": any(r["partial"] for r in rows),
        },
    }


def payload(models, not_sized=(), link=None, bar=6.0):
    return {
        "bar": bar,
        "link": link or {"models": ",".join(m["model"] for m in models)},
        "choices": {"used": []},
        "selection": {"not_sized": list(not_sized)},
        "models": models,
    }


# ----------------------------------------------------------------------------------------------- the vocabulary


class TestFootnotes:
    def test_each_kind_says_what_a_reader_should_know_in_plain_words(self):
        got = footnotes.for_row(
            "kc",
            row(
                multiple=4.0,
                clears_bar=False,
                sized_at="country",
                regional_proxy=True,
                partial=True,
                births_off=True,
                births_vs_wpp=0.8,
                risk=0.13,
                risk_basis="model",
                source_bracket={"disagree": True, "text": "4.0x using the UN estimate. Others give 1.5x to 9x."},
                # an answer cached before the bracket said what disagrees: the note still says it is an input
            ),
            6.0,
        )
        keys = [n.key for n in got]
        assert keys == [
            "below_bar",
            "sized_nationally",
            "regional_lbw",
            "partial",
            "births_off",
            "kc_flat",
            "sources_disagree",
        ]
        text = {n.key: n.text for n in got}
        assert "6x" in text["below_bar"]
        assert "80% of the UN's" in text["births_off"]
        assert "low-birthweight" in text["regional_lbw"]
        assert "13%" in text["kc_flat"]
        assert text["sources_disagree"] == (
            "KC: published estimates of an input behind this country's figure differ by more than 2x."
        )
        assert {n.key: n.scope for n in got}["sized_nationally"] == "row"
        assert all(n.key in footnotes.KINDS for n in got)

    def test_the_disagree_note_names_the_input_quotes_each_estimate_and_the_result_across_them(self):
        # Benin, CHC on the blend: the published death rates are >2x apart (69.9 vs 142.5); the results are not
        rows = sizing_hooks.country_rows("chc", {"baseline_method": "average"})
        ben = next(r for r in rows if r["iso3"] == "BEN")
        got = footnotes.for_row("chc", row(source_bracket=ben["source_bracket"]), 6.0)
        note = next(n for n in got if n.key == "sources_disagree")
        assert note.text == (
            "CHC: published estimates of under-five diarrhoea deaths differ by more than 2x (IHME GBD 2023 69.9, "
            "UN IGME / CA CODE 2024 134.2, WHO GHE 2021 142.5 per 100,000); the result moves from 6.4x "
            "(IHME GBD 2023) to 10.1x (WHO GHE 2021) across them."
        )
        d = ben["source_bracket"]["disagreement"]
        assert d["ratio"] > 2 and d["high"] / d["low"] < 2  # what the note says is 2x apart is the inputs, not results

    def test_the_bracket_says_the_same_disagreement_in_the_same_words(self):
        rows = sizing_hooks.country_rows("chc", {"baseline_method": "average"})
        ssd = next(r for r in rows if r["iso3"] == "SSD")["source_bracket"]
        assert ssd["text"] == (
            "9.8x using a blend of published estimates (UN IGME, IHME GBD 2023). Other published estimates give 5.9x "
            "to 16.9x. Published estimates of under-five diarrhoea deaths differ by more than 2x (UN IGME / CA CODE "
            "2024 126.3, WHO GHE 2021 206.9, IHME GBD 2023 443.2 per 100,000). Check before quoting."
        )
        note = footnotes.for_row("chc", row(source_bracket=ssd), 6.0)[-1].text
        assert ssd["disagreement"]["sentence"][1:].rstrip(".") in note

    def test_a_bracket_that_agrees_carries_no_disagreement(self):
        nga = next(r for r in sizing_hooks.country_rows("mbw", {"baseline_method": "average"}) if r["iso3"] == "NGA")
        assert nga["source_bracket"]["disagreement"] is None and "differ by" not in nga["source_bracket"]["text"]

    def test_a_country_with_no_model_inputs_is_not_valued_rather_than_below_the_bar(self):
        got = footnotes.for_row("chc", row(modelled=False, multiple=None, clears_bar=False), 6.0)
        assert [n.key for n in got] == ["not_valued"]

    def test_the_baseline_and_fertility_fallbacks_are_said(self):
        notes = [
            {"kind": "source", "fallback": True, "input": "nmr"},
            {"kind": "later", "fallback": True},
        ]
        got = [n.key for n in footnotes.for_row("mbw", row(input_notes=notes), 6.0)]
        assert got == ["baseline_fallback", "later_fallback"]

    def test_nothing_says_who_may_use_a_figure(self):
        """Usage is for the people sharing a figure to decide (owner, 2 Dec 2026): no note restricts it."""
        words = " ".join(footnotes.KINDS.values()).lower()
        assert "inside" not in words and "licen" not in words

    def test_a_table_numbers_each_note_once_in_the_order_first_used(self):
        book = Book()
        a, b = Note("below_bar", "Below the bar."), Note("partial", "A floor.")
        assert book.add([a]) == [1]
        assert book.add([b, Note("below_bar", "Below the bar.")]) == [2, 1]
        assert [(e["n"], e["key"], e["short"]) for e in book.entries()] == [
            (1, "below_bar", "below the bar"),
            (2, "partial", "partial counts: a floor"),
        ]


# ----------------------------------------------------------------------------------------------- the register


class TestInputSources:
    def test_free_text_notes_become_the_structured_shape(self):
        got = register.read_notes(
            "chc",
            [
                "ORS use from a 2006 survey.",
                "Vitamin A coverage from 2023 admin data (no survey figure), which often reads higher than surveys.",
                "No DHS deworming figure, median used (46%).",
                "Deworming coverage from a 2015-16 survey.",
            ],
        )
        assert got["ors"]["basis"] == "survey" and got["ors"]["year"] == 2006
        assert got["vas"]["basis"] == "admin" and got["vas"]["year"] == 2023
        assert got["dw_cov"]["basis"] == "median"  # the first note on an input sets its basis
        assert "2015-16" in got["dw_cov"]["note"]

    def test_the_fallbacks_are_the_weak_inputs_named_with_their_year(self):
        weak = {w["key"]: w for w in register.fallbacks("chc", "SOM", TODAY)}
        assert weak["ors"]["why"] == "survey from 2006, 10 or more years old"
        assert weak["vas"]["why"].startswith("admin data (2023)")
        assert weak["dw_cov"]["why"] == "median of other countries used"
        assert weak["worm"]["label"] and "median" in weak["worm"]["why"]
        # A recent survey is not a fallback.
        assert not register.fallbacks("chc", "PAK", TODAY) or all(
            w["key"] not in ("ors", "vas") for w in register.fallbacks("chc", "PAK", TODAY)
        )

    def test_an_older_survey_because_the_newer_is_unpublished_is_a_fallback(self):
        entry = {"basis": "survey", "year": 2019, "note": "ORS from 2019: the 2024 survey is not yet published."}
        assert register.why_weak(entry, TODAY) == "older survey (2019): the newer one is not published"

    def test_published_input_sources_win_over_the_notes(self, monkeypatch):
        from connect_labs.effectiveness import engine

        def published(model, iso3):
            return {"ors": {"value": 0.4, "source": "MICS 2024", "year": 2024, "basis": "survey", "note": None}}

        monkeypatch.setattr(engine, "place_input_sources", published, raising=False)
        got = register.place_input_sources("chc", "SOM")
        assert got["ors"]["source"] == "MICS 2024" and got["ors"]["read_from"] == "input_sources"
        assert got["vas"]["read_from"] == "notes"  # the rest still come from the notes

    def test_a_scenario_narrowed_to_a_country_keeps_what_moves_inputs_and_drops_what_chooses_places(self):
        from connect_labs.effectiveness.scenario import Scenario

        sc = Scenario.from_params({"models": "chc,mbw", "target": "1000", "i.chc.cost": "2", "later": "1.5"})
        got = register.scenario_for_country(sc, "pak")
        assert got.places.iso == ("PAK",) and got.plan.target is None
        assert got.inputs == sc.inputs and got.values() == sc.values()


# ----------------------------------------------------------------------------------------------- the tables


@pytest.fixture
def no_input_notes(monkeypatch):
    """The model inputs behind these made-up rows say nothing: only the rows' own notes are tested."""
    monkeypatch.setattr(register, "fallbacks", lambda model, iso3, today=None: [])


@pytest.mark.usefixtures("no_input_notes")
class TestScenarioTable:
    def test_one_row_per_country_a_column_group_per_programme_best_first(self):
        p = payload(
            [
                model("chc", [row("NGA", multiple=9.0), row("NER", "Niger", multiple=3.0, clears_bar=False)]),
                model("mbw", [row("NGA", multiple=12.0), row("NER", "Niger", multiple=14.0)]),
            ],
            not_sized=[{"iso3": "SSD", "name": "South Sudan", "why": "no_counts", "reason": "no counts"}],
            link={"models": "chc,mbw", "iso": "NGA,NER,SSD"},
        )
        t = bycountry.of_scenario(p)
        assert [c["key"] for c in t["columns"]] == ["chc", "mbw"]
        assert [r["iso3"] for r in t["rows"]] == ["NER", "NGA", "SSD"]  # by best multiple; not sized last
        ner = t["rows"][0]
        assert ner["best"]["column"] == "mbw" and ner["best"]["multiple"] == 14.0
        assert ner["deaths"] == 10.0  # programmes add up within a scenario
        below = next(n for n in t["notes"] if n["key"] == "below_bar")
        assert ner["cells"]["chc"]["notes"] == [below["n"]] and not ner["cells"]["chc"]["clears"]
        ssd = t["rows"][-1]
        assert ssd["missing"] and ssd["cells"]["chc"]["missing"]
        gone = next(n for n in t["notes"] if n["key"] == "not_in_scenario")
        assert gone["text"] == "Not sized in this scenario: no counts."
        assert ssd["cells"]["chc"]["notes"] == ssd["cells"]["mbw"]["notes"] == [gone["n"]]  # one number, said once

    def test_totals_and_the_part_that_clears_the_bar(self):
        t = bycountry.of_scenario(
            payload(
                [model("chc", [row("NGA"), row("NER", "Niger", multiple=3.0, clears_bar=False, deaths_averted=2)])]
            )
        )
        tot = t["totals"]["chc"]
        assert tot["people"] == 2000 and tot["deaths"] == 7.0 and tot["countries"] == 2
        assert tot["clearing"] == {"places": 1, "countries": 1, "people": 1000, "cost": 10_000, "deaths": 5.0}

    def test_territories_add_up_to_their_country_and_the_multiple_is_blended_by_spend(self):
        kano = row(key="k", name="Kano", multiple=12.0, market_usd=30_000.0)
        lagos = row(key="l", name="Lagos", multiple=4.0, market_usd=10_000.0, clears_bar=False)
        t = bycountry.of_scenario(payload([model("chc", [kano, lagos])]))
        cell = t["rows"][0]["cells"]["chc"]
        assert cell["places"] == 2 and cell["clearing_places"] == 1
        assert cell["multiple"] == pytest.approx(10.0) and cell["clears"]
        assert cell["cost"] == 40_000 and cell["people"] == 2000

    def test_territories_that_share_their_countrys_disagreeing_estimates_get_one_note(self):
        sentence = (
            "Published estimates of under-five diarrhoea deaths differ by more than 2x (A 50.0, B 150.0 per 100,000)."
        )

        def bracket(lo, hi):
            d = {"sentence": sentence, "low": lo, "high": hi, "result": f"the result moves from {lo}x to {hi}x"}
            return {"disagree": True, "text": "x", "disagreement": d}

        kano = row(key="k", name="Kano", source_bracket=bracket(8.0, 15.0))
        lagos = row(key="l", name="Lagos", source_bracket=bracket(3.0, 6.0))
        t = bycountry.of_scenario(payload([model("chc", [kano, lagos])]))
        said = [n for n in t["notes"] if n["key"] == "sources_disagree"]
        assert [n["text"] for n in said] == [
            "CHC: published estimates of under-five diarrhoea deaths differ by more than 2x (A 50.0, B 150.0 per "
            "100,000); across them its 2 places' results run from 3.0x to 15.0x."
        ]
        assert t["rows"][0]["cells"]["chc"]["notes"] == [said[0]["n"]]

    def test_a_country_of_territories_is_below_the_bar_only_when_its_blended_figure_is(self):
        # Nigeria at territory grain: one territory under the bar, the country (blended by spend) well over it
        kano = row(key="k", name="Kano", multiple=30.0, market_usd=30_000.0)
        lagos = row(key="l", name="Lagos", multiple=4.0, market_usd=10_000.0, clears_bar=False)
        t = bycountry.of_scenario(payload([model("mbw", [kano, lagos])]))
        cell = t["rows"][0]["cells"]["mbw"]
        kinds = [t["notes"][n - 1]["key"] for n in cell["notes"]]
        assert cell["clears"] and "below_bar" not in kinds and kinds == ["some_below"]
        # all under the bar as a whole: "below the bar", once
        low = [row(key=k, name=k, multiple=3.0, clears_bar=False) for k in "abc"]
        t = bycountry.of_scenario(payload([model("chc", low)]))
        assert [t["notes"][n - 1]["key"] for n in t["rows"][0]["cells"]["chc"]["notes"]] == ["below_bar"]

    def test_a_countrys_territories_carry_each_distinct_note_once(self, monkeypatch):
        monkeypatch.setattr(
            register,
            "fallbacks",
            lambda model, iso3, today=None: [
                {"label": f"Input {i}", "why": "median of other countries used", "source": None, "basis": "median"}
                for i in range(3)
            ],
        )
        places = [
            row(key=str(i), name=f"T{i}", regional_proxy=True, births_off=True, births_vs_wpp=0.7 + i / 100)
            for i in range(12)
        ]
        t = bycountry.of_scenario(payload([model("kc", places)]))
        r = t["rows"][0]
        cell = r["cells"]["kc"]
        assert len(cell["notes"]) == len(set(cell["notes"])) == 4  # regional LBW and three inputs, each once
        births = [n for n in t["notes"] if n["key"] == "births_off"]
        assert len(births) == 1 and "from 70% to 81% of the UN's across its places" in births[0]["text"]
        assert r["notes"] == [births[0]["n"]]

    def test_every_footnote_is_marked_somewhere_in_the_table(self, monkeypatch):
        """No orphan notes: each note listed under the table is pointed to by a column, the table, a row or a cell."""
        monkeypatch.undo()
        p = payload(
            [
                model(
                    "chc",
                    [row("SOM", "Somalia", sized_at="country"), row("NER", "Niger", multiple=2.0, clears_bar=False)],
                ),
                model(
                    "kc",
                    [row("SSD", "South Sudan", sized_at="country", births_off=True, births_vs_wpp=0.6, risk=0.13)],
                ),
            ],
            link={"models": "chc,kc", "confidence": "0.8"},
        )
        t = bycountry.of_scenario(p)
        marked = set(t["table_notes"])
        for c in t["columns"]:
            marked |= set(c["notes"])
        for r in t["rows"]:
            marked |= set(r["notes"])
            for cell in r["cells"].values():
                marked |= set((cell or {}).get("notes") or [])
        assert {n["n"] for n in t["notes"]} == marked
        # the row-scope notes (sized at country level, births far from the UN's) are on the country itself
        som = next(r for r in t["rows"] if r["iso3"] == "SOM")
        ssd = next(r for r in t["rows"] if r["iso3"] == "SSD")
        assert {t["notes"][n - 1]["key"] for n in som["notes"]} == {"sized_nationally"}
        assert {t["notes"][n - 1]["key"] for n in ssd["notes"]} == {"sized_nationally", "births_off"}

    def test_a_countrys_own_notes_go_on_the_row_and_input_fallbacks_on_the_programme(self, monkeypatch):
        monkeypatch.undo()
        t = bycountry.of_scenario(payload([model("chc", [row("SOM", "Somalia", sized_at="country")])]))
        r = t["rows"][0]
        kinds = {n["n"]: n["key"] for n in t["notes"]}
        assert [kinds[n] for n in r["notes"]] == ["sized_nationally"]
        assert "input_fallback" in {kinds[n] for n in r["cells"]["chc"]["notes"]}
        assert any("median" in n["text"] for n in t["notes"] if n["key"] == "input_fallback")

    def test_the_stances_a_programme_ran_under_mark_its_column(self):
        p = payload([model("mbw", [row()])], link={"models": "mbw", "later": "1.5"})
        t = bycountry.of_scenario(p)
        col = t["columns"][0]
        assert col["notes"] and t["notes"][col["notes"][0] - 1]["key"] == "choices"
        assert "1.5" in t["notes"][0]["text"]

    def test_a_baseline_every_programme_shares_is_said_once_in_the_caption(self):
        link = {"models": "chc,mbw", "baseline_method": "average"}
        t = bycountry.of_scenario(payload([model("chc", [row()]), model("mbw", [row()])], link=link))
        assert t["shared_choices"] == ["Baseline: Blend of published estimates (UN IGME, IHME GBD 2023)"]
        assert (
            t["caption"] == "Both columns run under: Baseline: Blend of published estimates (UN IGME, IHME GBD 2023)."
        )
        assert all(not c["notes"] for c in t["columns"]) and not any(n["key"] == "choices" for n in t["notes"])

    def test_only_the_stances_that_differ_between_columns_stay_column_notes(self):
        link = {"models": "chc,mbw", "baseline_method": "average", "later": "1.5"}
        t = bycountry.of_scenario(payload([model("chc", [row()]), model("mbw", [row()])], link=link))
        assert t["caption"].endswith("(UN IGME, IHME GBD 2023).")
        chc, mbw = t["columns"]
        assert not chc["notes"] and len(mbw["notes"]) == 1
        text = t["notes"][mbw["notes"][0] - 1]["text"]
        assert "1.5" in text and "Baseline" not in text
        rows = bycountry.csv_rows(t, "By country")
        assert ["every column", t["caption"]] in rows

    def test_a_flat_risk_kc_column_does_not_stop_the_baseline_being_shared(self):
        # group 4: four columns on the blend, and KC with its flat 13% risk on the default (the baseline moves nothing)
        blend = {"baseline_method": "average"}
        items = [
            {
                "id": 22,
                "name": "CHC blend",
                "short": "CHC blend",
                "payload": payload([model("chc", [row()])], link={"models": "chc", **blend}),
            },
            {
                "id": 25,
                "name": "KC scaled",
                "short": "KC scaled",
                "payload": payload([model("kc", [row()])], link={"models": "kc", **blend}),
            },
            {
                "id": 26,
                "name": "KC flat",
                "short": "KC flat",
                "payload": payload([model("kc", [row()])], link={"models": "kc", "place_risk": "0"}),
            },
        ]
        t = bycountry.of_group(items)
        assert [c["label"] for c in t["columns"]] == ["CHC — blend", "KC — scaled", "KC — flat"]
        assert t["shared_choices"] == ["Baseline: Blend of published estimates (UN IGME, IHME GBD 2023)"]
        assert t["caption"].startswith(
            "Every column except KC — flat runs under: Baseline: Blend of published estimates (UN IGME, IHME GBD "
            "2023). KC — flat uses no baseline figure: its risk is the model's 13% everywhere. "
        )
        # two KC columns: alternatives, so the caption says "highest" picks among them
        assert "Columns of the same programme (KC) are alternative versions of it" in t["caption"]
        kinds = [t["notes"][n - 1]["text"] for c in t["columns"] for n in c["notes"]]
        assert kinds == [
            "KC runs under this scenario's inputs: Kangaroo Care risk by place: The model's 13% everywhere."
        ]

    def test_a_baseline_only_some_columns_use_stays_a_column_note(self):
        items = [
            {
                "id": 1,
                "name": "CHC blend",
                "short": "CHC blend",
                "payload": payload([model("chc", [row()])], link={"models": "chc", "baseline_method": "average"}),
            },
            {
                "id": 2,
                "name": "MBW",
                "short": "MBW",
                "payload": payload([model("mbw", [row()])], link={"models": "mbw"}),
            },
        ]
        t = bycountry.of_group(items)
        assert t["shared_choices"] == [] and t["caption"] == ""
        assert t["columns"][0]["notes"] and not t["columns"][1]["notes"]

    def test_a_plan_says_these_are_whole_markets(self):
        t = bycountry.of_scenario(payload([model("kc", [row()], plan=True)]))
        assert [t["notes"][n - 1]["key"] for n in t["table_notes"]] == ["whole_market"]

    def test_a_cached_compact_answer_gives_the_same_table(self):
        p = payload(
            [
                model(
                    "chc",
                    [
                        row(
                            "SOM",
                            "Somalia",
                            sized_at="country",
                            source_bracket={"disagree": True, "text": "x", "low": 1},
                        )
                    ],
                )
            ]
        )
        assert bycountry.of_scenario(bycountry.compact(p)) == bycountry.of_scenario(p)

    def test_the_csv_has_a_row_per_country_the_totals_and_every_footnote_at_the_end(self):
        p = payload([model("chc", [row("NGA"), row("NER", "Niger", multiple=3.0, clears_bar=False)])])
        rows = bycountry.csv_rows(bycountry.of_scenario(p), "By country", "models=chc")
        assert rows[1][:4] == [
            "country",
            "iso3",
            "Child Health Campaign: multiple of benchmark",
            "Child Health Campaign: clears the bar",
        ]
        niger = next(r for r in rows if r and r[0] == "Niger")
        assert niger[3] == "no" and niger[7] == "[1] below the bar"
        assert ["of which clears the bar", ""] == next(r for r in rows if r and r[0] == "of which clears the bar")[:2]
        foot = rows[rows.index(["footnote", "kind", "note"]) + 1]
        assert foot[0] == 1 and foot[1] == "below the bar" and "6x" in foot[2]


class TestCountryRegister:
    def test_the_countrys_own_notes_are_marked_beside_its_name_and_no_note_is_orphaned(self, monkeypatch):
        """The country page lists every note of its table; each is marked on a programme, its result, the
        country's name (row notes: sized at country level, births far from the UN's) or the figures as a whole."""
        from django.template.loader import render_to_string

        from connect_labs.effectiveness import engine, people
        from connect_labs.effectiveness.scenario import Scenario

        monkeypatch.setattr(register, "_inputs", lambda *a, **k: [])
        monkeypatch.setattr(people, "counts_sources", lambda: {"people": "p", "births": "b", "lbw": "l"})
        monkeypatch.setattr(engine, "describe", lambda: {"label": "Live models"})
        p = payload(
            [
                model("chc", [row("SSD", "South Sudan", sized_at="country", births_off=True, births_vs_wpp=0.6)]),
                model(
                    "mbw", [row("SSD", "South Sudan", sized_at="country", multiple=3.0, clears_bar=False)], plan=True
                ),
            ],
            link={"models": "chc,mbw", "confidence": "0.8"},
        )
        p["choices"] = {"used": [], "baseline": {"label": "UN estimate (IGME 2024)"}}
        reg = register.country(Scenario.from_params(p["link"]), "SSD", sizing_of=lambda sc: p)
        kinds = {n["n"]: n["key"] for n in reg["notes"]}
        assert sorted(kinds[n] for n in reg["row_notes"]) == ["births_off", "sized_nationally"]
        assert reg["row_note_shorts"] == ["sized at country level", "births far from the UN's"]
        marked = set(reg["row_notes"]) | set(reg["table_notes"])
        for prog in reg["programmes"]:
            marked |= set(prog["column_notes"]) | set((prog["result"] or {}).get("notes") or [])
        assert set(kinds) == marked
        html = render_to_string(
            "effectiveness/country.html", {"registers": [{**reg, "sections": []}], "country": "South Sudan"}
        )
        assert 'data-testid="country-row-notes"' in html
        assert f'<b>South Sudan</b><sup class="fn">{",".join(map(str, reg["row_notes"]))}</sup>' in html


@pytest.mark.usefixtures("no_input_notes")
class TestGroupTable:
    def items(self):
        a = payload([model("chc", [row("NGA"), row("NER", "Niger", multiple=5.0, clears_bar=False)])])
        b = payload([model("mbw", [row("NGA", multiple=13.0)])])  # a smaller place set
        return [
            {"id": 22, "name": "Scoping 12 — CHC, blend", "short": "CHC, blend", "payload": a},
            {
                "id": 24,
                "name": "Scoping 12 — MBW with 30 Nov changes",
                "short": "MBW with 30 Nov changes",
                "payload": b,
            },
            {"id": 9, "name": "Scoping 12 — KC broken", "short": "KC broken", "models": ["kc"], "error": "gone"},
        ]

    def test_a_column_group_per_scenario_headed_with_programme_and_short_name(self):
        t = bycountry.of_group(self.items())
        assert [c["label"] for c in t["columns"]] == ["CHC — blend", "MBW — with 30 Nov changes", "KC — broken"]
        assert [c["key"] for c in t["columns"]] == ["s22.chc", "s24.mbw", "s9.kc"]
        assert not t["additive"]

    def test_a_country_missing_from_a_scenario_shows_nothing_there_with_a_footnote(self):
        t = bycountry.of_group(self.items())
        niger = next(r for r in t["rows"] if r["iso3"] == "NER")
        assert niger["cells"]["s24.mbw"]["missing"]
        note = t["notes"][niger["cells"]["s24.mbw"]["notes"][0] - 1]
        assert note["text"] == "Not among the places of “MBW with 30 Nov changes”."
        assert niger["deaths"] == 5.0  # scenarios are alternatives: the most, not the sum

    def test_a_scenario_that_cannot_run_keeps_an_empty_column_that_says_why(self):
        t = bycountry.of_group(self.items())
        col = next(c for c in t["columns"] if c["key"] == "s9.kc")
        assert col["error"] == "gone" and t["notes"][col["notes"][0] - 1]["key"] == "not_run"
        assert all(r["cells"]["s9.kc"] is None for r in t["rows"]) and t["totals"]["s9.kc"] is None

    def test_the_best_is_named_by_its_column(self):
        t = bycountry.of_group(self.items())
        nga = next(r for r in t["rows"] if r["iso3"] == "NGA")
        assert nga["best"]["label"] == "MBW — with 30 Nov changes"
        # one column per programme: the short label is the programme's code, and "best" is the reading
        assert nga["best"]["short"] == "MBW" and not t["alternatives"] and t["best_heading"] == "Best"

    def test_alternatives_of_a_programme_are_told_apart_and_the_highest_picks_among_them(self):
        blend = {"baseline_method": "average"}  # the baseline the group shares: said once, never a variant

        def it(i, short, models, link=None, mult=10.0):
            return {
                "id": i,
                "name": f"Scoping 12 — {short}",
                "short": short,
                "payload": payload(
                    [model(m, [row("NGA", multiple=mult + j)]) for j, m in enumerate(models)],
                    link=link or {"models": ",".join(models), **blend},
                ),
            }

        items = [
            it(22, "CHC, blend IGME 2024 + GBD 2023", ["chc"], mult=9.8),
            it(23, "MBW, blend IGME 2024 + GBD 2023", ["mbw"], mult=29.1),
            it(
                24,
                "MBW with 30 Nov deep-dive changes",
                ["mbw"],
                {"models": "mbw", "confidence": "0.8", **blend},
                13.9,
            ),
            it(25, "KC, risk scaled by place, blend IGME + GBD", ["kc"], mult=12.4),
            it(26, "KC, model's flat 13% risk", ["kc"], {"models": "kc", "place_risk": "0"}, 10.3),
        ]
        t = bycountry.of_group(items)
        assert [c["short"] for c in t["columns"]] == [
            "CHC",
            "MBW (published)",
            "MBW (30 Nov deep-dive)",
            "KC (risk by place)",
            "KC (flat 13%)",
        ]
        assert t["alternatives"] and t["best_heading"] == "Highest multiple"
        assert "Columns of the same programme (MBW and KC) are alternative versions of it" in t["caption"]
        nga = t["rows"][0]
        assert nga["best"]["short"] == "MBW (published)" and nga["best"]["multiple"] == 29.1
        assert [(b["short"], b["multiple"]) for b in nga["best_per_programme"]] == [
            ("CHC", 9.8),
            ("MBW (published)", 29.1),
            ("KC (risk by place)", 12.4),
        ]
        sheet = bycountry.csv_rows(t, "Group")
        assert sheet[1][-3:] == ["highest multiple", "highest per programme", "country notes"]
        line = next(r for r in sheet if r and r[0] == "Nigeria")
        assert line[-3:-1] == ["MBW (published) (29.1x)", "CHC 9.8x; MBW (published) 29.1x; KC (risk by place) 12.4x"]

    def test_a_long_variant_is_cut_at_a_word(self):
        assert bycountry.variant("with a very long name for a scenario variant", []) == "a very long name for…"
        assert bycountry.variant("", ["Dimagi delivery confidence: 0.8"]) == ""

    def test_shared_name_starts_are_cut_at_a_dash_too(self):
        from connect_labs.effectiveness.compare import shortened

        got = shortened(["Scoping 12 — CHC, blend", "Scoping 12 — KC, flat"], [1, 2])
        assert got == {1: "CHC, blend", 2: "KC, flat"}


# ----------------------------------------------------------------------------------------------- over HTTP


@pytest.mark.django_db
class TestPages:
    @pytest.fixture
    def ann(self, client, django_user_model):
        user = django_user_model.objects.create_user(username="ann", password="x")
        client.force_login(user)
        return user

    def test_the_market_api_carries_the_by_country_table(self, client, ann, nigeria):
        got = client.get(reverse("cea:market_data"), {"models": "chc,mbw,kc", "indicator": "u5mr", "threshold": 80})
        t = got.json()["by_country"]
        assert [c["model"] for c in t["columns"]] == ["chc", "mbw", "kc"]
        assert [r["iso3"] for r in t["rows"]] == ["NGA"]
        # the numbers are the sizing's own
        chc = next(m for m in got.json()["models"] if m["model"] == "chc")
        cell = t["rows"][0]["cells"]["chc"]
        assert [cell["multiple"], cell["clears"]] == [chc["rows"][0]["multiple"], chc["rows"][0]["clears_bar"]]
        assert cell["deaths"] == chc["rows"][0]["deaths_averted"] and cell["people"] == chc["rows"][0]["units"]

    def test_the_csv_is_the_same_table_with_its_footnotes(self, client, ann, nigeria):
        got = client.get(
            reverse("cea:market_by_country_csv"), {"models": "chc,kc", "indicator": "u5mr", "threshold": 80}
        )
        assert got.status_code == 200 and got["Content-Type"] == "text/csv"
        rows = list(csv.reader(io.StringIO(got.content.decode())))
        assert rows[0] == ["By country: Child Health Campaign + Kangaroo Care"]
        assert any(r and r[0] == "Nigeria" for r in rows) and ["footnote", "kind", "note"] in rows

    def test_the_country_page_lists_every_input_with_its_source(self, client, ann, nigeria):
        got = client.get(
            reverse("cea:country", args=["nga"]), {"models": "chc,mbw", "indicator": "u5mr", "threshold": 80}
        )
        body = got.content.decode()
        assert got.status_code == 200 and 'data-testid="country-register"' in body
        assert "Children already receiving vitamin A supplements" in body and "dewormed in the last six months" in body
        # each programme's inputs table points at the rules behind its sources
        rules = reverse("cea:sources") + "#how-labs-picks"
        assert 'data-testid="country-rules-link"' in body and rules in body
        page = client.get(reverse("cea:sources")).content.decode()
        assert 'id="how-labs-picks"' in page and "newest survey, across DHS and MICS" in page.replace("<b>", "")
        data = client.get(
            reverse("cea:country", args=["NGA"]),
            {"models": "chc", "indicator": "u5mr", "threshold": 80, "i.chc.cost": "2", "format": "json"},
        ).json()
        reg = data["registers"][0]
        cost = next(i for i in reg["programmes"][0]["inputs"] if i["key"] == "cost")
        assert cost["ran_at"] == 2.0 and cost["labs_changed"] and cost["changed_by"] == "this scenario"
        dw = next(i for i in reg["programmes"][0]["inputs"] if i["key"] == "dw_cov")
        assert dw["year"] == 2018 and dw["basis"] == "survey" and not dw["labs_changed"]
        counts = reg["programmes"][0]["counts"]
        assert "present" in counts and counts["measure"] == "pop_u5" and counts["words"]

    def test_a_country_that_is_not_a_code_is_a_404(self, client, ann):
        assert client.get(reverse("cea:country", args=["NIGERIA"])).status_code == 404

    def test_a_group_by_country_mixes_place_sets_and_links_each_country(self, client, ann, nigeria):
        g, _ = scenario_groups.save(ann, "Scoping", shared=True)
        both = {"models": "chc", "indicator": "u5mr", "threshold": "80", "iso": "NGA,SSD"}
        saved.save(ann, "Scoping — CHC", both, group=g.pk)
        saved.save(ann, "Scoping — KC", {**both, "models": "kc", "iso": "NGA"}, group=g.pk)
        t = client.get(reverse("cea:group_by_country", args=[g.pk])).json()
        assert [c["label"] for c in t["columns"]] == ["CHC", "KC"]
        nga = next(r for r in t["rows"] if r["iso3"] == "NGA")
        assert nga["path"] == f"{reverse('cea:country', args=['NGA'])}?group={g.pk}"
        # South Sudan: asked for by the CHC scenario and not sized there (why is said); the KC one never had it
        ssd = next(r for r in t["rows"] if r["iso3"] == "SSD")
        chc_key, kc_key = (c["key"] for c in t["columns"])
        said = [t["notes"][ssd["cells"][k]["notes"][0] - 1]["text"] for k in (chc_key, kc_key)]
        assert said[0].startswith("Not sized in “CHC”: ") and said[1] == "Not among the places of “KC”."
        sheet = client.get(reverse("cea:group_by_country_csv", args=[g.pk]))
        assert sheet.status_code == 200 and "Scoping: by country across these scenarios" in sheet.content.decode()
        page = client.get(reverse("cea:country", args=["NGA"]), {"group": g.pk}).content.decode()
        assert page.count('data-testid="country-register"') == 2

    def test_the_group_page_offers_the_by_country_table(self, client, ann):
        g, _ = scenario_groups.save(ann, "Empty", shared=True)
        body = client.get(reverse("cea:group", args=[g.pk])).content.decode()
        assert 'data-testid="group-by-country"' in body
        assert reverse("cea:group_by_country", args=[g.pk]) in body
