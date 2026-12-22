"""Transplant: the same programme, a new app, a new place (labs/synthetic/transplant.py)."""

from __future__ import annotations

import datetime as dt
from types import SimpleNamespace

import pytest

from connect_labs.labs.synthetic import transplant as T
from connect_labs.labs.synthetic.generator.fixtures.manifest import Manifest

SQUARE_A = {"type": "Polygon", "coordinates": [[[45.0, 2.0], [45.2, 2.0], [45.2, 2.2], [45.0, 2.2], [45.0, 2.0]]]}
SQUARE_B = {"type": "Polygon", "coordinates": [[[43.6, 3.1], [43.8, 3.1], [43.8, 3.3], [43.6, 3.3], [43.6, 3.1]]]}


def _q(path, qtype, options=None, calculate=None):
    q = {"value": path, "type": qtype}
    if options:
        q["options"] = [{"value": o, "label": o} for o in options]
    if calculate:
        q["calculate"] = calculate
    return q


def _app(questions, name="Child visit"):
    return {"deliver_app": {"modules": [{"forms": [{"name": {"en": name}, "xmlns": "x", "questions": questions}]}]}}


SOURCE_APP = _app(
    [
        _q("/data/vacc_card", "Select", ["yes", "no", "unknown"]),
        _q("/data/muac_mm", "Int"),
        _q("/data/old_vaccines", "MSelect", ["bcg", "opv0", "measles"]),
        _q("/data/referral", "Select", ["clinic", "chw", "nutrition_centre"]),
        _q("/data/nigeria_only", "Select", ["a", "b"]),
    ]
)
TARGET_APP = _app(
    [
        _q("/data/vacc_card", "Select", ["yes", "no", "unknown"]),
        _q("/data/muac_mm", "Int"),
        _q("/data/vaccines/given", "MSelect", ["bcg", "opv_0", "measles_1", "penta_1"]),
        _q("/data/referral", "Select", ["clinic", "chw", "otp"]),
        _q("/data/somali_new", "Select", ["x", "y"]),
        _q("/data/unasked", "Select", ["p", "q"]),
        _q("/data/derived", "Text", calculate="concat(1,2)"),
    ]
)


def _manifest(**over) -> Manifest:
    data = {
        "opportunity_id": 2364,
        "opportunity_name": "CHC S4 real",
        "random_seed": 42,
        "timeline": {
            "start_date": "2026-08-01",
            "end_date": "2026-08-29",
            "weeks": 4,
            "visit_cadence_per_week_per_flw": {"mean": 30, "stddev": 6},
        },
        "flw_personas": [
            {
                "id": f"src_{i}",
                "display_name": f"Real Name {i}",
                "archetype": a,
                "accuracy_distribution": {"mean": 0.9, "stddev": 0.0},
                "completeness_distribution": {"mean": 0.9, "stddev": 0.0},
                "flag_rate": 0.05,
            }
            for i, a in enumerate(["steady", "rockstar", "struggling", "steady", "new_hire"])
        ],
        "beneficiary_cohorts": [
            {
                "id": "main",
                "size": 400,
                "progression": "flat",
                "field_distributions": {
                    "form.vacc_card": {
                        "distribution": "categorical",
                        "values": {"yes": 0.6, "no": 0.3, "unknown": 0.1},
                    },
                    "form.muac_mm": {"distribution": "normal", "mean": 140, "stddev": 12, "lo": 90, "hi": 200},
                    "form.old_vaccines": {
                        "distribution": "categorical",
                        "values": {"bcg opv0": 0.5, "bcg": 0.3, "measles": 0.2},
                    },
                    "form.referral": {
                        "distribution": "categorical",
                        "values": {"clinic": 0.5, "chw": 0.3, "nutrition_centre": 0.2},
                    },
                    "form.nigeria_only": {"distribution": "categorical", "values": {"a": 0.5, "b": 0.5}},
                },
            }
        ],
        "kpi_config": [
            {
                "kpi": "accuracy",
                "field_path": "form.muac_mm",
                "aggregation": "validated_rate",
                "threshold_underperform": 0.7,
                "threshold_target": 0.9,
            }
        ],
        "geography": {"persona_centers": {"src_0": [8.5, 12.0]}},
        "temporal": {"hour_of_day": [0] * 8 + [1] * 10 + [0] * 6, "day_of_week": [1, 1, 1, 1, 1, 1, 0]},
    }
    data.update(over)
    return Manifest.from_dict(data)


def _spec(**over) -> T.TransplantSpec:
    data = {
        "target_app": {"domain": "connect-ace-prod", "app_id": "abc", "version": 3},
        "clones": [
            {
                "name": "IDIL — Somalia CHC campaign",
                "areas": [
                    {"name": "Buur Hakaba", "geometry": SQUARE_A},
                    {"name": "Diinsoor", "geometry": SQUARE_B},
                ],
                "size": {
                    "beneficiaries": 600,
                    "workers": 12,
                    "start_date": "2027-01-10",
                    "days": 7,
                    "max_visits_per_worker_day": 10,
                },
                "person_names_locale": "so",
            }
        ],
        "field_map": [
            {
                "from": "form.old_vaccines",
                "to": "form.vaccines.given",
                "options": {"opv0": "opv_0", "measles": "measles_1"},
                "note": "Somalia schedule names",
            },
            {
                "from": "form.referral",
                "options": {"nutrition_centre": "otp"},
                "note": "Somalia refers acute malnutrition to an OTP site",
            },
        ],
        "authored": {
            "form.somali_new": {
                "distribution": {"distribution": "categorical", "values": {"x": 0.7, "y": 0.3}},
                "note": "assumption, no source",
            }
        },
        "person_names": {"child": ["form.child_name_missing"]},
    }
    data.update(over)
    return T.parse_spec(data, opportunity_ids=[2364])


def _areas(spec):
    return [
        {"name": a.name, "geometry": a.geometry, "source": "geometry given", "workers": a.workers}
        for a in spec.clones[0].areas
    ]


def _apply(spec=None, manifest=None):
    spec = spec or _spec()
    return T.apply_transplant(
        manifest or _manifest(),
        spec=spec,
        clone=spec.clones[0],
        clone_index=0,
        source_app_structure=SOURCE_APP,
        target_app_structure=TARGET_APP,
        areas=_areas(spec),
    )


def test_every_measured_field_is_carried_remapped_or_dropped_and_new_ones_authored_or_blank():
    manifest, schema, report = _apply()
    f = report["fields"]
    assert f["measured_carried"] == ["form.muac_mm", "form.vacc_card"]
    assert {r["to"] for r in f["measured_remapped"]} == {"form.vaccines.given", "form.referral"}
    assert f["authored"] == [{"path": "form.somali_new", "note": "assumption, no source"}]
    assert f["dropped_not_in_target_app"] == ["form.nigeria_only"]
    # Asked of the person, measured by no one, authored by no one: left blank, not invented.
    assert f["left_blank_not_measured_or_authored"] == ["form.unasked"]
    dists = manifest.beneficiary_cohorts[0].field_distributions
    assert dists["form.vaccines.given"].values == {"bcg opv_0": 0.5, "bcg": 0.3, "measles_1": 0.2}
    assert dists["form.referral"].values == {"clinic": 0.5, "chw": 0.3, "otp": 0.2}
    assert "form.unasked" not in {q.json_path for q in schema.questions}


def test_an_undeclared_option_change_is_refused_by_default_and_trimmed_on_request():
    spec = _spec(field_map=[_spec().field_map[0].model_dump(by_alias=True)])
    with pytest.raises(T.TransplantError, match=r"form.referral.*nutrition_centre"):
        _apply(spec)
    trim = _spec(field_map=spec.model_dump(by_alias=True)["field_map"], undeclared_option_changes="trim")
    manifest, _schema, report = _apply(trim)
    assert report["fields"]["measured_options_trimmed"] == [
        {"path": "form.referral", "removed_options": ["nutrition_centre"]}
    ]
    assert manifest.beneficiary_cohorts[0].field_distributions["form.referral"].values == {"clinic": 0.5, "chw": 0.3}


def test_declared_weights_replace_the_measured_shares_and_say_so():
    entry = {"from": "form.vacc_card", "weights": {"yes": 0.4, "no": 0.6}, "note": "Somalia MICS card retention"}
    spec = _spec(field_map=[*_spec().model_dump(by_alias=True)["field_map"], entry])
    manifest, _s, report = _apply(spec)
    assert report["fields"]["reweighted_declared"][0]["to"] == "form.vacc_card"
    assert "form.vacc_card" not in report["fields"]["measured_carried"]
    assert manifest.beneficiary_cohorts[0].field_distributions["form.vacc_card"].values == {"yes": 0.4, "no": 0.6}


def test_a_map_or_authored_path_the_target_app_lacks_is_refused_with_every_problem_listed():
    spec = _spec(
        field_map=[{"from": "form.vacc_card", "to": "form.nowhere", "note": "typo"}],
        authored={"form.also_nowhere": {"distribution": {"distribution": "binary", "rate": 0.5}, "note": "x y z"}},
        undeclared_option_changes="trim",
    )
    with pytest.raises(T.TransplantError) as exc:
        _apply(spec)
    assert "form.nowhere" in str(exc.value) and "form.also_nowhere" in str(exc.value)


def test_workers_size_and_places_are_the_declared_choices():
    manifest, _s, report = _apply()
    assert len(manifest.flw_personas) == 12
    assert all(p.display_name is None for p in manifest.flw_personas)  # no source worker's name travels
    assert manifest.beneficiary_cohorts[0].size == 600
    assert manifest.timeline.start_date == dt.date(2027, 1, 10) and manifest.timeline.weeks == 1
    geo = manifest.geography
    assert geo.households_follow_workers and set(geo.areas) == {"Buur Hakaba", "Diinsoor"}
    assert sorted(g["workers"] for g in report["geography"]) == [6, 6]
    assert manifest.opportunity_name.endswith("(simulated)")


def test_a_size_the_day_cap_cannot_carry_names_the_workers_needed():
    data = _spec().model_dump(by_alias=True, mode="json")
    data["clones"][0]["size"].update(beneficiaries=5000, workers=12)
    with pytest.raises(T.TransplantError, match=r"needs at least 84 workers"):
        _apply(T.parse_spec(data))


def test_case_timelines_are_refused():
    m = _manifest()
    cohort = m.beneficiary_cohorts[0].model_copy(update={"longitudinal": SimpleNamespace(mode="modelled")})
    with pytest.raises(T.TransplantError, match="case_timelines"):
        _apply(manifest=m.model_copy(update={"beneficiary_cohorts": [cohort]}))


def test_enforce_daily_cap_moves_then_drops():
    start = dt.date(2027, 1, 10)
    visits = [{"username": "w", "visit_date": "2027-01-10", "date_created": "2027-01-10T09:00:00"} for _ in range(25)]
    out = T.enforce_daily_cap(visits, cap=10, start=start, end=start + dt.timedelta(days=2))
    assert out == {"moved": 10, "dropped": 5}
    assert T.day_load(visits)["max"] == 10
    assert {v["visit_date"] for v in visits} == {"2027-01-10", "2027-01-11"}


def test_the_whole_build_lands_every_visit_in_its_workers_area_within_the_cap():
    from connect_labs.labs.synthetic.transplant_build import build_one

    spec = _spec()
    bundle = SimpleNamespace(
        source_opp_id=2364,
        manifest_yaml=_manifest().model_dump_json(),
        app_structure=SOURCE_APP,
        opportunity={
            "id": 2364,
            "name": "CHC - NG - S4",
            "currency": "NGN",
            "deliver_units": [{"id": 7, "name": "visit"}],
        },
    )
    resolved = {
        "app_structure": TARGET_APP,
        "app_meta": {"name": "CHC Deliver - SO", "app_id": "abc", "version": 3, "source": "hq"},
        "clones": [{"name": spec.clones[0].label, "areas": _areas(spec)}],
    }
    fixtures, report, manifest = build_one(
        bundle=bundle,
        spec=spec,
        clone=spec.clones[0],
        clone_index=0,
        resolved=resolved,
        measured_at="2026-12-21T10:00:00+00:00",
        opportunity_id=10900,
    )
    visits = fixtures["user_visits"]
    assert 500 <= len(visits) <= 700, len(visits)
    assert report["generated"]["visits_per_worker_day"]["max"] <= 10
    assert report["coverage"]["share_inside_worker_area"] == 1.0
    assert all(v["opportunity_id"] == 10900 for v in visits)
    assert fixtures["opportunity"]["id"] == 10900 and fixtures["opportunity"]["name"].endswith("(simulated)")
    assert "SIMULATED" in fixtures["opportunity"]["description"] and "#2364" in fixtures["opportunity"]["description"]
    assert fixtures["app_structure"] is TARGET_APP
    first = visits[0]["form_json"]["form"]
    assert "nigeria_only" not in first and "unasked" not in first
    assert set(first) >= {"vacc_card", "muac_mm"}
    assert report["fidelity"]["measured_categorical_fields"] >= 1
    assert all(dt.date(2027, 1, 10) <= dt.date.fromisoformat(v["visit_date"]) < dt.date(2027, 1, 17) for v in visits)


def test_a_definition_with_a_transplant_round_trips_and_refuses_case_timelines():
    from connect_labs.labs.synthetic import definitions

    yaml_text = """
program_name: Somalia CHC (simulated)
org_name: Labs Synthetic
case_timelines: false
opportunity_ids: [2364]
transplant:
  target_app: {domain: connect-ace-prod, app_id: abc, version: 3}
  clones:
    - name: IDIL
      areas: [{admin_area: {country: SOM, level: 2, name: Buur Hakaba}}]
      size: {beneficiaries: 5000, workers: 84, start_date: 2027-01-10, days: 7, max_visits_per_worker_day: 10}
"""
    definition = definitions.definition_from_yaml(yaml_text)
    assert definition["transplant"]["clones"][0]["size"]["start_date"] == "2027-01-10"
    spec = definitions.spec_from_definition(definition)
    assert spec.transplant["clones"][0]["name"] == "IDIL"
    with pytest.raises(ValueError, match="case_timelines"):
        definitions.definition_from_yaml(yaml_text.replace("case_timelines: false", "case_timelines: true"))


def test_a_source_outside_the_spec_is_refused():
    data = _spec().model_dump(by_alias=True, mode="json")
    data["clones"][0]["source_opportunity_id"] = 999
    with pytest.raises(ValueError, match="999"):
        T.parse_spec(data, opportunity_ids=[2364])


# --- the job and the tool (database) -------------------------------------------------


class _FakeDrive:
    def __init__(self):
        self.files = {}
        self.n = 0

    def create_folder(self, name, parent_id):
        self.n += 1
        return f"folder-{self.n}"

    def upload_file(self, folder_id, filename, content):
        self.files[(folder_id, filename)] = content
        return f"{folder_id}/{filename}"


TRANSPLANT_YAML = """
program_name: Somalia CHC campaign (simulated)
org_name: Labs Synthetic
case_timelines: false
opportunity_ids: [2364]
transplant:
  target_app: {domain: connect-ace-prod, app_id: abc, version: 3}
  undeclared_option_changes: trim
  field_map:
    - {from: form.old_vaccines, to: form.vaccines.given, options: {opv0: opv_0, measles: measles_1}, note: renamed}
  clones:
    - name: IDIL — Buur Hakaba
      areas: [{name: Buur Hakaba, geometry: %s}]
      size: {beneficiaries: 300, workers: 6, start_date: 2027-01-10, days: 7, max_visits_per_worker_day: 10}
"""


@pytest.fixture
def transplant_job(monkeypatch, django_user_model, tmp_path, settings):
    import json as _json

    settings.LABS_SYNTHETIC_GDRIVE_PARENT_FOLDER_ID = "parent"

    from connect_labs.labs.synthetic import clone_from_prod, tasks
    from connect_labs.labs.synthetic.bundle import write_bundle

    write_bundle(
        tmp_path,
        2364,
        manifest_yaml=_manifest().model_dump_json(),
        app_structure=SOURCE_APP,
        opportunity={"id": 2364, "name": "CHC - NG - S4", "deliver_units": [{"id": 7, "name": "visit"}]},
    )

    def _profile(spec, *, failures, **kwargs):
        spec.bundle_root = str(tmp_path)
        return spec

    drive = _FakeDrive()
    monkeypatch.setattr(clone_from_prod, "profile_cohort", _profile)
    monkeypatch.setattr("connect_labs.labs.synthetic.gdrive.DriveClient", lambda: drive)
    monkeypatch.setattr(tasks, "_progress_reporter", lambda task, **k: (lambda *a, **kw: None))
    user = django_user_model.objects.create_user(username="builder", password="x", email="b@dimagi.com")
    from connect_labs.labs.synthetic import definitions

    definition = definitions.definition_from_yaml(TRANSPLANT_YAML % _json.dumps(SQUARE_A))
    spec = definitions.spec_from_definition(definition)
    resolved = {
        "app_structure": TARGET_APP,
        "app_meta": {"name": "CHC Deliver - SO", "app_id": "abc", "version": 3, "source": "hq"},
        "clones": [
            {
                "name": "IDIL — Buur Hakaba (simulated)",
                "areas": [{"name": "Buur Hakaba", "geometry": SQUARE_A, "source": "geometry given", "workers": None}],
            }
        ],
    }
    assert spec.transplant

    def run(program_id=None, the_definition=None):
        return tasks.run_synthetic_programme_generate.run(
            definition=the_definition or definition,
            program_id=program_id,
            oauth_token="t",
            user_id=user.pk,
            restricted=False,
            transplant_resolved=resolved,
        )

    return run, drive, definition


@pytest.mark.django_db
def test_a_transplant_job_registers_one_labelled_generated_clone_and_keeps_its_provenance(transplant_job):
    import json as _json

    from connect_labs.labs.synthetic import definitions
    from connect_labs.labs.synthetic.models import SyntheticOpportunity
    from connect_labs.labs.synthetic.provenance import is_generated

    run, drive, definition = transplant_job
    out = run()
    (clone,) = out["clones"]
    row = SyntheticOpportunity.objects.get(opportunity_id=clone["opportunity_id"])
    assert row.label == "IDIL — Buur Hakaba (simulated)" and row.labs_only and row.cloned_from_opportunity_id == 2364
    assert is_generated(row)
    (summary,) = out["transplant"]
    assert summary["source_opportunity"]["id"] == 2364 and summary["coverage_inside_areas"] == 1.0
    assert summary["fields"]["measured_remapped"] == 1
    layer = definitions.stored(out["program_id"])
    assert layer["last_generation"]["transplant"][0]["opportunity_id"] == row.opportunity_id
    assert layer["definition"]["transplant"]["clones"][0]["name"] == "IDIL — Buur Hakaba"
    report = _json.loads(drive.files[(row.gdrive_folder_id, "transplant_provenance.json")])
    assert report["fields"]["dropped_not_in_target_app"] == ["form.nigeria_only"]

    again = run(program_id=out["program_id"], the_definition=definitions.definition_for(out["program_id"]))
    assert again["clones"][0]["opportunity_id"] == row.opportunity_id  # rebuilt in place


@pytest.mark.django_db
def test_the_tool_resolves_the_target_as_the_caller_and_hands_the_job_the_result(monkeypatch, django_user_model):
    import json as _json

    import connect_labs.mcp.tools.synthetic as synthetic_tools
    from connect_labs.labs.synthetic import tasks, transplant_resolve
    from connect_labs.mcp import visit_access
    from connect_labs.mcp.tool_registry import get_tool

    calls, seen = [], {}
    monkeypatch.setattr(tasks.run_synthetic_programme_generate, "apply_async", lambda **kw: calls.append(kw))
    monkeypatch.setattr(synthetic_tools, "_require_opportunity_access", lambda u, opp: None)
    monkeypatch.setattr(synthetic_tools, "require_connect_token", lambda u: "tok")
    monkeypatch.setattr(visit_access, "caller_restricted", lambda: True)

    def _resolve(user, transplant, *, opportunity_ids, app_json=None):
        seen.update(user=user, opportunity_ids=opportunity_ids)
        return {"app_structure": TARGET_APP, "app_meta": {}, "clones": []}

    monkeypatch.setattr(transplant_resolve, "resolve", _resolve)
    user = django_user_model.objects.create_user(username="jj", password="x", email="jj@dimagi.com")
    get_tool("synthetic_clone_opp").handler(user=user, definition_yaml=TRANSPLANT_YAML % _json.dumps(SQUARE_A))
    (call,) = calls
    assert seen == {"user": user, "opportunity_ids": [2364]}
    assert call["kwargs"]["transplant_resolved"]["app_structure"] is TARGET_APP
    assert call["kwargs"]["restricted"] is True


def test_the_transplant_path_is_on_the_no_user_visit_address():
    from connect_labs.mcp.token_scopes import SYNTHETIC_TOOLS

    assert "synthetic_clone_opp" in SYNTHETIC_TOOLS and "synthetic_programme_regenerate" in SYNTHETIC_TOOLS


@pytest.mark.django_db
def test_a_rebuild_finds_the_opportunity_that_is_its_own_programme():
    """The first opp of a programme has no program_id: it IS the programme. Not matching it
    gave Somalia's IDIL a second opportunity on Regenerate and left the first with no visits."""
    from connect_labs.labs.synthetic.models import SyntheticOpportunity
    from connect_labs.labs.synthetic.transplant_build import _existing

    SyntheticOpportunity.objects.create(opportunity_id=19264, label="IDIL (simulated)", labs_only=True)
    SyntheticOpportunity.objects.create(
        opportunity_id=19268, program_id=19264, label="IDIL (simulated)", labs_only=True
    )
    SyntheticOpportunity.objects.create(opportunity_id=19300, label="IDIL (simulated)", labs_only=True)
    assert _existing(19264, "IDIL (simulated)") == 19264
    assert _existing(19301, "IDIL (simulated)") is None
