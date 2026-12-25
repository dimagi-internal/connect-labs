"""The KMC registry's four case states, run on Postgres over visits shaped like the
synthetic demo cases of opportunities 10042 and 10016 (2026-10-09)."""

from pathlib import Path

import pytest
from django.db import connection

from connect_labs.semantic import case_states as cs
from connect_labs.semantic.layer1 import visit_columns_sql
from connect_labs.semantic.model import resolve_model
from connect_labs.semantic.runtime import evaluate_with_cases
from connect_labs.utils import fast_yaml

REGISTRY = Path(__file__).resolve().parents[1] / "registry" / "kmc"
REG, FOLLOW = "Child Registration Form", "Record Visit Details"

COLUMNS = [
    ("baby_case_id", "text"),
    ("entity_name", "text"),
    ("visit_id", "text"),
    ("visit_date", "timestamp"),
    ("opportunity_id", "int"),
    ("username", "text"),
    ("weight_g", "double precision"),
    ("form_names", "text"),
    ("enrollment_weight_g", "double precision"),
    ("birth_weight_g", "double precision"),
    ("referral_answer", "text"),
    ("kmc_hours_total", "double precision"),
    ("ds_pus", "text"),
    ("ds_jaundice", "text"),
    ("dsl_fever", "text"),
    ("reg_date", "timestamp"),
    ("gestational_age_wks", "double precision"),
    ("days_discharge_to_reg", "double precision"),
    ("hospital_discharge_date", "timestamp"),
    ("kmc_hours_mean", "double precision"),
    ("death_visits", "text"),
    ("danger_visits", "text"),
    ("referral_visits", "text"),
    ("self_referral_visits", "text"),
    ("ebf_visits", "text"),
    # what the case summary pictures read (the registry's visit_* columns)
    ("child_name", "text"),
    ("mother_name", "text"),
    ("mother_phone", "text"),
    ("gender", "text"),
    ("dob", "text"),
    ("kmc_providers", "text"),
    ("feeding_method", "text"),
    ("cup_feeding", "text"),
    ("feeds_24h", "double precision"),
    ("visit_timeliness", "text"),
    ("danger_answer", "text"),
    ("next_visit_start", "text"),
    ("next_visit_end", "text"),
    ("temperature_c", "double precision"),
    ("heart_rate", "double precision"),
    ("breath_rate", "double precision"),
    ("spo2", "double precision"),
]
# The danger-sign fields the registry reads that this fixture leaves out entirely.
ABSENT_SIGNS = (
    "ds_convulsions",
    "ds_lethargic",
    "ds_poor_feeding",
    "ds_chest_indrawing",
    "ds_bluish",
    "ds_noisy_breathing",
    "dsl_hypothermia",
    "dsl_hypoxia",
    "dsl_fast_breathing",
    "dsl_slow_breathing",
    "dsl_low_heart_rate",
)


def V(
    case,
    name,
    day,
    *,
    weight=None,
    reg_weight=None,
    form=FOLLOW,
    hours=None,
    referred=None,
    pus=None,
    fever=None,
    user="flw_001",
    **more,
):
    return {
        "baby_case_id": case,
        "entity_name": name,
        "visit_id": f"{case}-{day}-{form[:3]}",
        "visit_date": f"{day} 10:00",
        "opportunity_id": 10042,
        "username": user,
        "weight_g": weight,
        "form_names": form,
        "enrollment_weight_g": reg_weight,
        "birth_weight_g": 1250.0,
        "referral_answer": referred,
        "kmc_hours_total": hours,
        "ds_pus": pus,
        "dsl_fever": fever,
        "reg_date": f"{day} 00:00" if form == REG else None,
        **more,
    }


VISITS = [
    # Steady gain (thriving): 1,350 -> 2,285 g over three weeks.
    V("sg", "KMC Demo — Steady Gain", "2026-05-17", reg_weight=1350, form=REG),
    V("sg", "KMC Demo — Steady Gain", "2026-05-18", weight=1350, referred="no"),
    V("sg", "KMC Demo — Steady Gain", "2026-05-25", weight=1635, hours=20, referred="no"),
    V("sg", "KMC Demo — Steady Gain", "2026-06-01", weight=1915, hours=40, referred="no"),
    V("sg", "KMC Demo — Steady Gain", "2026-06-08", weight=2285, hours=40, referred="no"),
    # Transcription error (weight check): +495 g in one day.
    V("te", "KMC Demo — Transcription Error", "2026-05-17", reg_weight=1415, form=REG, user="flw_007"),
    V("te", "KMC Demo — Transcription Error", "2026-05-17", weight=1415, user="flw_007"),
    V("te", "KMC Demo — Transcription Error", "2026-05-18", weight=1910.25, referred="no", user="flw_007"),
    V("te", "KMC Demo — Transcription Error", "2026-05-25", weight=2504.25, hours=22, user="flw_007"),
    # Faltering (Beneficiary 694 of 10016): enrolment 2,000 g, then 2,200, 2,200; hours 16 -> 8.
    # Named on its later visits (the names the summary reads), and its next visit due 12-16 Jun.
    V("fa", "Beneficiary 694", "2026-05-19", reg_weight=2000, form=REG, user="flw_005", dob="2026-04-21"),
    V(
        "fa",
        "Beneficiary 694",
        "2026-06-02",
        weight=2200,
        hours=16,
        user="flw_005",
        child_name="Abubakar",
        mother_name="Hauwa Musa",
        feeds_24h=24.0,
        visit_timeliness="Late",
        danger_answer="no",
    ),
    V(
        "fa",
        "Beneficiary 694",
        "2026-06-09",
        weight=2200,
        hours=8,
        user="flw_005",
        mother_name="Hauwa Musa",
        gender="Male",
        feeds_24h=22.0,
        visit_timeliness="On-time",
        danger_answer="no",
        next_visit_start="2026-06-12",
        next_visit_end="2026-06-16",
    ),
    # Faltering, its registration visit PENDING (the live Beneficiary 694 of 10016 on
    # 2026-10-11, connect-labs#2412). The pipeline keeps approved visits only, so the
    # registration form is not a row; an approved follow-up on the registration day
    # weighs nothing, and every visit repeats reg_date and the enrolment weight as case
    # properties. The weight series seeds 2,000 g on that day from them.
    *[
        V(
            "fp",
            "Beneficiary 695",
            day,
            weight=w,
            hours=h,
            reg_weight=2000,
            user="flw_006",
            reg_date="2026-05-19 00:00",
        )
        for day, w, h in (("2026-05-19", None, None), ("2026-06-02", 2200, 16), ("2026-06-09", 2200, 8))
    ],
    # Danger sign, not referred: pus on 5 Jun, referred: no. Believable weights.
    V("dg", "Beneficiary 410", "2026-05-21", reg_weight=1500, form=REG, referred="yes", user="flw_015"),
    V("dg", "Beneficiary 410", "2026-05-28", weight=1600, referred="no", user="flw_015"),
    V("dg", "Beneficiary 410", "2026-06-05", weight=1700, pus="yes", fever="OK", referred="no", user="flw_015"),
    # 250 g is no baby's weight: a weight check, never a danger-sign case.
    V("bw", "Beneficiary 411", "2026-06-01", weight=250, pus="yes", referred="no", user="flw_015"),
]


@pytest.fixture
def evaluated(db):
    props = fast_yaml.safe_load((REGISTRY / "properties.yml").read_text())
    inds = fast_yaml.safe_load((REGISTRY / "indicators.yml").read_text())
    names = [c for c, _ in COLUMNS]
    with connection.cursor() as cur:
        cur.execute(f"CREATE TEMP TABLE kmc_cs_visits ({', '.join(f'{c} {t}' for c, t in COLUMNS)})")
        cur.executemany(
            f"INSERT INTO kmc_cs_visits ({', '.join(names)}) VALUES ({', '.join(['%s'] * len(names))})",
            [[v.get(n) for n in names] for v in VISITS],
        )
        for col in ABSENT_SIGNS:
            cur.execute(f"ALTER TABLE kmc_cs_visits ADD COLUMN {col} text")
    model = resolve_model(props)
    visit_sql = f"SELECT x.*{visit_columns_sql(list(model.visit_columns))} FROM kmc_cs_visits x"

    def run(as_of="2026-06-10"):
        fields = {**cs.case_fields(props), "case_name": "case_name"}
        rows, cases, dropped = evaluate_with_cases(
            None,
            [10042],
            scopes=["flw"],
            case_fields=fields,
            visit_sql=visit_sql,
            registry_documents=(props, inds),
            as_of=f"DATE '{as_of}'",
        )
        assert not dropped
        return {c["entity_id"]: c for c in cases}, rows

    run.visit_sql = visit_sql
    yield props, run
    with connection.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS kmc_cs_visits")


def _state(props, case):
    st = cs.case_state(case, cs.catalog(props))
    return (st["name"], cs.facts(st, case)) if st else (None, None)


def test_each_demo_case_is_in_its_case_state_with_its_facts(evaluated):
    props, run = evaluated
    cases, _rows = run()
    assert _state(props, cases["sg"]) == (
        "case_state_thriving",
        "Weight rose from 1,350 g on 18 May to 2,285 g on 8 Jun, about 25 g/kg/day on average; "
        "healthy growth is 15-20 g/kg/day.",
    )
    assert _state(props, cases["te"]) == (
        "case_state_weight_check",
        "Weight changed by +495 g in 1 day between 17 May and 18 May, about 298 g/kg/day; the programme "
        "counts a change outside -20 to 45 g/kg/day as impossible.",
    )
    assert _state(props, cases["fa"]) == (
        "case_state_faltering",
        "Weight went from 2,000 g on 19 May to 2,200 g on 9 Jun, about 4.8 g/kg/day; healthy growth is "
        "15-20 g/kg/day. Skin-to-skin fell from 16 h on 2 Jun to 8 h on 9 Jun.",
    )
    assert _state(props, cases["dg"]) == (
        "case_state_danger_unreferred",
        "On 5 Jun 2026 the visit recorded fever, pus in the eyes, skin or belly button, "
        "and the baby was not referred.",
    )
    assert _state(props, cases["bw"])[0] == "case_state_weight_check"
    assert cases["sg"]["case_name"] == "KMC Demo — Steady Gain"


def test_the_states_are_exclusive_and_counted_per_worker(evaluated):
    props, run = evaluated
    cases, rows = run()
    names = [s["name"] for s in cs.catalog(props)]
    for c in cases.values():
        assert sum(bool(c[n]) for n in names) <= 1, c["entity_id"]
    by_worker = {r["username"]: r for r in rows}
    assert by_worker["flw_015"]["count_case_state_danger_unreferred"] == 1
    assert by_worker["flw_015"]["count_case_state_weight_check"] == 1
    assert by_worker["flw_001"]["count_case_state_thriving"] == 1


def test_a_state_is_as_of_the_run(evaluated):
    """Visits after the report date do not exist for it, and a state's evidence must
    be recent (30 days) as of that date."""
    props, run = evaluated
    early, _ = run("2026-05-20")
    # As of 20 May the faltering baby has only its enrolment weighing, and the steady
    # gain baby only two readings a day apart: neither is in a state yet.
    assert _state(props, early["fa"])[0] is None
    assert _state(props, early["sg"])[0] is None
    late, _ = run("2026-08-30")
    assert _state(props, late["sg"])[0] is None  # last weighed 8 Jun: no longer recent
    assert _state(props, late["te"])[0] is None


def test_a_named_case_is_called_by_its_names_and_an_unnamed_one_by_its_label(evaluated):
    """``case_name``: the names the visits give (the latest that recorded each), else the
    label field. The banner's age and the overdue next visit are as of the run."""
    props, run = evaluated
    cases, _rows = run(as_of="2026-06-20")
    fa, sg = cases["fa"], cases["sg"]
    assert (fa["child_name"], fa["mother_name"], fa["child_sex"]) == ("Abubakar", "Hauwa Musa", "Male")
    assert cs.case_display_name(props, fa, fa["case_name"]) == "Baby Abubakar · mother Hauwa Musa"
    assert cs.case_display_name(props, sg, sg["case_name"]) == "KMC Demo — Steady Gain"
    assert fa["age_days"] == 60
    assert fa["next_visit_overdue_days"] == 4
    assert cases["dg"]["next_visit_overdue_days"] is None


def test_every_case_series_reads_unambiguously_from_the_visit_rows(evaluated):
    """What `case_states.case_visits` does: name each series' column on the Layer-1 rows.
    A visit column named like the pipeline field it aliases is ambiguous here."""
    props, run = evaluated
    cols = ", ".join(f"v.{s['column']} AS {s['name']}" for s in cs.case_series(props))
    with connection.cursor() as cur:
        cur.execute(f"SELECT v.visit_date, {cols} FROM ({run.visit_sql}) v LIMIT 1")
        assert cur.fetchall()


def test_the_visit_series_shows_the_weight_the_weight_series_seeds(evaluated):
    """connect-labs#2412. The case's facts read the weight series, which seeds the
    enrolment weight on the registration day; the visit series (the briefing's visit
    lines, every case picture) must show that same weight on that day, not "weight not
    recorded" beside a fact that quotes it."""
    props, run = evaluated
    cases, _rows = run()
    assert _state(props, cases["fp"]) == (
        "case_state_faltering",
        "Weight went from 2,000 g on 19 May to 2,200 g on 9 Jun, about 4.8 g/kg/day; healthy growth is "
        "15-20 g/kg/day. Skin-to-skin fell from 16 h on 2 Jun to 8 h on 9 Jun.",
    )
    visits = cs.case_visits_from_sql(run.visit_sql, props, entity_id="fp", as_of="2026-06-10")
    assert [(str(v["visit_date"])[:10], v["weight"]) for v in visits] == [
        ("2026-05-19", 2000),
        ("2026-06-02", 2200),
        ("2026-06-09", 2200),
    ]
    assert cs.visit_line(cs.case_series(props), visits[0]).startswith("- 19 May 2026: weight 2,000 g;")
    # A measured weighing on that day wins over the seed, as it does in the series.
    sg = cs.case_visits_from_sql(run.visit_sql, props, entity_id="sg", as_of="2026-06-10")
    assert sg[0]["weight"] == 1350
