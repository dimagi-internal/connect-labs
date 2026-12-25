"""Tests for the synthetic MCP tools (Phase 3, Plan A)."""

import pytest

import connect_labs.mcp.tools.synthetic  # noqa: F401 — trigger @register side effects
from connect_labs.labs.synthetic.models import LABS_ONLY_OPP_ID_FLOOR, SyntheticOpportunity
from connect_labs.mcp.tool_registry import MCPToolError, get_tool

# Capture the real gate before the autouse ``_allow_opp_access`` fixture stubs
# the module attribute, so the access-gate tests below exercise the genuine
# three-path implementation rather than the stub.
_REAL_REQUIRE_OPPORTUNITY_ACCESS = connect_labs.mcp.tools.synthetic._require_opportunity_access


@pytest.fixture(autouse=True)
def _allow_opp_access(monkeypatch):
    """By default, every test sees all opps as accessible.

    Tests that exercise the permission denial path override this with
    monkeypatch.setattr(syn, "_require_opportunity_access", _raise_403).
    """
    from connect_labs.mcp.tools import synthetic as syn

    monkeypatch.setattr(syn, "_require_opportunity_access", lambda user, opportunity_id: None)
    # The Dimagi-staff rule for fixtures on a REAL opportunity is tested on its own in
    # test_synthetic_hardening.py; here every caller passes it.
    monkeypatch.setattr(syn, "real_opp_fixtures_denied_reason", lambda user, opportunity_id: None)


@pytest.mark.django_db
def test_synthetic_register_creates_row(user):
    tool = get_tool("synthetic_register")
    result = tool.handler(
        user=user,
        opportunity_id=4242,
        gdrive_folder_id="folder-x",
        enabled=True,
        label="My Demo",
    )
    assert result["opportunity_id"] == 4242
    assert result["enabled"] is True
    row = SyntheticOpportunity.objects.get(opportunity_id=4242)
    assert row.gdrive_folder_id == "folder-x"
    assert row.label == "My Demo"


@pytest.mark.django_db
def test_synthetic_register_updates_existing_row(user):
    SyntheticOpportunity.objects.create(opportunity_id=4242, gdrive_folder_id="old", enabled=False)
    tool = get_tool("synthetic_register")
    tool.handler(
        user=user,
        opportunity_id=4242,
        gdrive_folder_id="new",
        enabled=True,
        label=None,
    )
    row = SyntheticOpportunity.objects.get(opportunity_id=4242)
    assert row.gdrive_folder_id == "new"
    assert row.enabled is True


@pytest.mark.django_db
def test_synthetic_repoint_by_source_updates_cloned_opp_in_place(user):
    SyntheticOpportunity.objects.create(
        opportunity_id=10012,
        gdrive_folder_id="old-folder",
        enabled=True,
        cloned_from_opportunity_id=523,
    )
    tool = get_tool("synthetic_repoint_by_source")
    result = tool.handler(user=user, source_opportunity_id=523, gdrive_folder_id="new-folder")
    assert result["opportunity_id"] == 10012
    assert result["previous_gdrive_folder_id"] == "old-folder"
    assert result["gdrive_folder_id"] == "new-folder"
    row = SyntheticOpportunity.objects.get(opportunity_id=10012)
    assert row.gdrive_folder_id == "new-folder"  # repointed in place, same labs opp id
    assert row.enabled is True


@pytest.mark.django_db
def test_synthetic_repoint_by_source_raises_when_no_clone_exists(user):
    tool = get_tool("synthetic_repoint_by_source")
    with pytest.raises(MCPToolError) as exc:
        tool.handler(user=user, source_opportunity_id=999999, gdrive_folder_id="x")
    assert exc.value.code == "NOT_FOUND"


@pytest.mark.django_db
def test_synthetic_disable_clears_enabled_flag(user):
    SyntheticOpportunity.objects.create(opportunity_id=4242, gdrive_folder_id="x", enabled=True)
    tool = get_tool("synthetic_disable")
    result = tool.handler(user=user, opportunity_id=4242)
    assert result["enabled"] is False
    row = SyntheticOpportunity.objects.get(opportunity_id=4242)
    assert row.enabled is False
    # folder retained
    assert row.gdrive_folder_id == "x"


@pytest.mark.django_db
def test_synthetic_disable_404s_on_missing_row(user):
    tool = get_tool("synthetic_disable")
    with pytest.raises(MCPToolError) as exc:
        tool.handler(user=user, opportunity_id=99999)
    assert exc.value.code == "NOT_FOUND"


@pytest.mark.django_db
def test_synthetic_generate_from_manifest_creates_folder_and_row(user, monkeypatch):
    """Tool wires manifest -> engine -> uploader and returns folder_id + counts."""
    from connect_labs.mcp.tools import synthetic as syn_tools

    manifest_yaml = (
        "opportunity_id: 4242\n"
        "opportunity_name: Demo\n"
        "random_seed: 7\n"
        "timeline:\n"
        "  start_date: 2026-02-01\n"
        "  end_date: 2026-02-14\n"
        "  weeks: 2\n"
        "  visit_cadence_per_week_per_flw: { mean: 2, stddev: 0 }\n"
        "flw_personas:\n"
        "  - id: a\n"
        "    archetype: steady\n"
        "    accuracy_distribution: { mean: 0.9, stddev: 0 }\n"
        "    completeness_distribution: { mean: 0.95, stddev: 0 }\n"
        "    flag_rate: 0\n"
        "beneficiary_cohorts:\n"
        "  - id: primary\n"
        "    size: 5\n"
        "    field_distributions: {}\n"
        "    progression: flat\n"
        "anomalies: []\n"
        "kpi_config:\n"
        "  - kpi: accuracy\n"
        "    field_path: form.weight_kg\n"
        "    aggregation: validated_rate\n"
        "    threshold_underperform: 0.75\n"
        "coaching_arcs: []\n"
    )

    class _FakeDrive:
        def create_folder(self, name, parent_id):
            return f"folder-{name}"

        def upload_file(self, fid, fname, content):
            return f"file-{fname}"

    monkeypatch.setattr(syn_tools, "DriveClient", lambda: _FakeDrive())
    monkeypatch.setattr(
        syn_tools,
        "_load_opportunity_detail",
        lambda opp_id, user: {"id": opp_id, "name": "X", "payment_units": [], "deliver_units": []},
    )
    monkeypatch.setattr(
        syn_tools,
        "_load_app_structure_for_opp",
        lambda opp_id, user: {},
    )

    from django.test import override_settings

    with override_settings(LABS_SYNTHETIC_GDRIVE_PARENT_FOLDER_ID="p"):
        tool = get_tool("synthetic_generate_from_manifest")
        result = tool.handler(user=user, opportunity_id=4242, manifest_yaml=manifest_yaml)

    assert result["folder_id"].startswith("folder-")
    assert result["folder_url"] == f"https://drive.google.com/drive/folders/{result['folder_id']}"
    assert "user_visits" in result["record_counts"]
    assert SyntheticOpportunity.objects.get(opportunity_id=4242).enabled is True
    # A parametric cohort replays no case: the caller is told the data counts as generated.
    assert result["generated"] is True and "not_generated_because" not in result


@pytest.mark.django_db
def test_synthetic_generate_refuses_a_paid_form_whose_deliver_unit_is_unknown(user, monkeypatch):
    # A form flow that does not fit the opportunity comes back as a schema error,
    # not a crash -- and nothing is uploaded.
    from connect_labs.labs.synthetic.generator.fixtures.tests.test_form_flow import APP, DETAIL, _manifest_yaml
    from connect_labs.mcp.tools import synthetic as syn_tools

    monkeypatch.setattr(syn_tools, "_load_opportunity_detail", lambda opp_id, user: {**DETAIL, "deliver_units": []})
    monkeypatch.setattr(syn_tools, "_load_app_structure_for_opp", lambda opp_id, user: APP)
    monkeypatch.setattr(syn_tools, "DriveClient", lambda: pytest.fail("nothing should be uploaded"))
    tool = get_tool("synthetic_generate_from_manifest")
    with pytest.raises(MCPToolError) as exc:
        tool.handler(user=user, opportunity_id=10950, manifest_yaml=_manifest_yaml(size=5))
    assert exc.value.code == "INVALID_SCHEMA"
    assert "adult_enrolled" in str(exc.value)


@pytest.mark.django_db
def test_synthetic_generate_rejects_invalid_manifest(user):
    tool = get_tool("synthetic_generate_from_manifest")
    with pytest.raises(MCPToolError) as exc:
        tool.handler(user=user, opportunity_id=1, manifest_yaml="not: valid: yaml: at all: :")
    assert exc.value.code == "INVALID_SCHEMA"


def test_all_phase6_tools_are_registered():
    """All five tools added in Phase 6 are present in the registry by name."""
    from connect_labs.mcp.tool_registry import list_tools

    names = {t["name"] for t in list_tools()}
    expected = {
        "synthetic_register",
        "synthetic_disable",
        "synthetic_generate_from_manifest",
        "task_create_synthetic",
        "workflow_save_snapshot",
    }
    assert expected.issubset(names), f"missing tools: {expected - names}"


# -----------------------------------------------------------------------------
# Permission-denial tests (Plan A C3 fix)
# -----------------------------------------------------------------------------


def _raise_403(user, opportunity_id):
    raise MCPToolError("PERMISSION_DENIED", "stubbed")


@pytest.mark.django_db
def test_synthetic_register_denies_inaccessible_opp(user, monkeypatch):
    from connect_labs.mcp.tools import synthetic as syn

    monkeypatch.setattr(syn, "_require_opportunity_access", _raise_403)
    tool = get_tool("synthetic_register")
    with pytest.raises(MCPToolError) as exc:
        tool.handler(user=user, opportunity_id=9999, gdrive_folder_id="f")
    assert exc.value.code == "PERMISSION_DENIED"
    # The DB row is never created when access is denied.
    assert not SyntheticOpportunity.objects.filter(opportunity_id=9999).exists()


@pytest.mark.django_db
def test_synthetic_disable_denies_inaccessible_opp(user, monkeypatch):
    from connect_labs.mcp.tools import synthetic as syn

    SyntheticOpportunity.objects.create(opportunity_id=9999, gdrive_folder_id="x", enabled=True)
    monkeypatch.setattr(syn, "_require_opportunity_access", _raise_403)
    tool = get_tool("synthetic_disable")
    with pytest.raises(MCPToolError) as exc:
        tool.handler(user=user, opportunity_id=9999)
    assert exc.value.code == "PERMISSION_DENIED"
    # The row's enabled flag is unchanged.
    assert SyntheticOpportunity.objects.get(opportunity_id=9999).enabled is True


@pytest.mark.django_db
def test_synthetic_generate_denies_inaccessible_opp(user, monkeypatch):
    from connect_labs.mcp.tools import synthetic as syn

    monkeypatch.setattr(syn, "_require_opportunity_access", _raise_403)
    tool = get_tool("synthetic_generate_from_manifest")
    with pytest.raises(MCPToolError) as exc:
        tool.handler(user=user, opportunity_id=9999, manifest_yaml="opportunity_id: 9999\n")
    assert exc.value.code == "PERMISSION_DENIED"


@pytest.mark.django_db
def test_accessible_opp_ids_uses_user_token(user, monkeypatch):
    """The User-callable helper hits fetch_user_organization_data with the user's token."""
    from connect_labs.mcp.tools import synthetic as syn

    captured = {}

    def _fake_token(u):
        captured["user"] = u
        return "tok-abc"

    def _fake_fetch(token, **_):
        captured["token"] = token
        return {"opportunities": [{"id": 1}, {"id": 2}, {"id": 3}]}

    # Patch the symbols in the module where they're used.
    monkeypatch.setattr(syn, "require_connect_token", _fake_token)
    # fetch_user_organization_data is imported lazily inside the helper.
    import connect_labs.labs.integrations.connect.oauth as oauth_mod

    monkeypatch.setattr(oauth_mod, "fetch_user_organization_data", _fake_fetch)

    accessible = syn._accessible_opp_ids_for_user(user)
    assert accessible == {1, 2, 3}
    assert captured["token"] == "tok-abc"
    assert captured["user"] is user


@pytest.mark.django_db
def test_accessible_opp_ids_empty_set_when_no_token(user, monkeypatch):
    """Helper returns empty set when require_connect_token raises."""
    from connect_labs.mcp.tools import synthetic as syn

    def _raise(u):
        raise MCPToolError("PERMISSION_DENIED", "no token")

    monkeypatch.setattr(syn, "require_connect_token", _raise)
    assert syn._accessible_opp_ids_for_user(user) == set()


# -----------------------------------------------------------------------------
# Labs-only synthetic tools (clone + create)
# -----------------------------------------------------------------------------


@pytest.mark.django_db
def test_synthetic_create_labs_only_allocates_opp_id(user):
    """Creating a labs-only opp auto-allocates from the reserved 10_000+ range."""
    from connect_labs.labs.synthetic.models import LABS_ONLY_OPP_ID_FLOOR

    tool = get_tool("synthetic_create_labs_only")
    result = tool.handler(
        user=user,
        label="CHC demo",
        gdrive_folder_id="folder-abc",
        org_name="Acme",
        program_name="AcmeProg",
        allowed_domains=["@dimagi.com"],
    )
    assert result["opportunity_id"] == LABS_ONLY_OPP_ID_FLOOR
    assert result["labs_only"] is True
    assert result["allowed_domains"] == ["@dimagi.com"]
    row = SyntheticOpportunity.objects.get(opportunity_id=result["opportunity_id"])
    assert row.labs_only is True
    assert row.gdrive_folder_id == "folder-abc"


@pytest.mark.django_db
def test_synthetic_create_labs_only_defaults_allowed_domains(user):
    """Default allowed_domains is ['@dimagi.com'] when not specified."""
    tool = get_tool("synthetic_create_labs_only")
    result = tool.handler(
        user=user,
        label="X",
        gdrive_folder_id="folder-x",
    )
    assert result["allowed_domains"] == ["@dimagi.com"]


@pytest.mark.django_db
def test_synthetic_clone_to_labs_only_reuses_gdrive_folder(user):
    """Cloning a real-backed opp creates a labs-only opp sharing the gdrive_folder_id."""
    source = SyntheticOpportunity.objects.create(
        opportunity_id=814,
        gdrive_folder_id="folder-814",
        label="Source",
        labs_only=False,
    )

    tool = get_tool("synthetic_clone_to_labs_only")
    result = tool.handler(user=user, source_opportunity_id=814)

    assert result["source_opportunity_id"] == 814
    assert result["opportunity_id"] >= 10_000
    assert result["gdrive_folder_id"] == "folder-814"
    assert result["labs_only"] is True
    # Default broad allowlist so ace@dimagi-ai.com can see clones.
    assert "@dimagi.com" in result["allowed_domains"]
    assert "@dimagi-ai.com" in result["allowed_domains"]

    new_row = SyntheticOpportunity.objects.get(opportunity_id=result["opportunity_id"])
    assert new_row.labs_only is True
    assert new_row.gdrive_folder_id == source.gdrive_folder_id


@pytest.mark.django_db
def test_synthetic_clone_to_labs_only_404s_on_missing_source(user):
    tool = get_tool("synthetic_clone_to_labs_only")
    with pytest.raises(MCPToolError) as exc:
        tool.handler(user=user, source_opportunity_id=999_999)
    assert exc.value.code == "NOT_FOUND"


@pytest.mark.django_db
def test_synthetic_clone_to_labs_only_requires_access_to_a_real_backed_source(user, monkeypatch):
    """The clone re-exposes the source's folder to a new audience, so a caller who
    cannot see the source cannot clone it: a real-backed source needs Connect access."""
    SyntheticOpportunity.objects.create(opportunity_id=814, gdrive_folder_id="folder-814", labs_only=False)

    from connect_labs.mcp.tools import synthetic as syn

    monkeypatch.setattr(syn, "_require_opportunity_access", _raise_403)

    tool = get_tool("synthetic_clone_to_labs_only")
    with pytest.raises(MCPToolError) as exc:
        tool.handler(user=user, source_opportunity_id=814)
    assert exc.value.code == "PERMISSION_DENIED"
    assert not SyntheticOpportunity.objects.filter(gdrive_folder_id="folder-814", labs_only=True).exists()


@pytest.mark.django_db
def test_synthetic_clone_to_labs_only_refuses_a_labs_only_source_outside_the_callers_allowlist(user, monkeypatch):
    """A labs-only source is gated by its own access model, exactly as reading it is."""
    from connect_labs.mcp.tools import synthetic as syn

    monkeypatch.setattr(syn, "_require_opportunity_access", _REAL_REQUIRE_OPPORTUNITY_ACCESS)
    user.email = "bob@external.com"
    user.save()

    SyntheticOpportunity.objects.create(
        opportunity_id=10_000,
        gdrive_folder_id="folder-src",
        labs_only=True,
        allowed_domains=["@partner.org"],
    )

    tool = get_tool("synthetic_clone_to_labs_only")
    with pytest.raises(MCPToolError) as exc:
        tool.handler(user=user, source_opportunity_id=10_000)
    assert exc.value.code == "PERMISSION_DENIED"
    assert SyntheticOpportunity.objects.filter(gdrive_folder_id="folder-src").count() == 1


# -----------------------------------------------------------------------------
# synthetic_set_my_visibility
# -----------------------------------------------------------------------------


@pytest.mark.django_db
def test_synthetic_set_my_visibility_flips_user_flag(user):
    user.view_synthetic_opps = False
    user.save()

    tool = get_tool("synthetic_set_my_visibility")
    result = tool.handler(user=user, enabled=True)

    assert result["view_synthetic_opps"] is True
    user.refresh_from_db()
    assert user.view_synthetic_opps is True

    result = tool.handler(user=user, enabled=False)
    assert result["view_synthetic_opps"] is False
    user.refresh_from_db()
    assert user.view_synthetic_opps is False


# -----------------------------------------------------------------------------
# Task 19: profile / generate / fidelity tools
# -----------------------------------------------------------------------------


def test_profile_opp_tool_queues_with_the_users_token(tmp_path):
    """synthetic_profile_opp QUEUES; it does not profile inside the request.

    It used to call profile_opp_to_bundle inline, which cannot complete for a
    large opportunity: gunicorn caps one request at 600s total (#1581). The
    token still has to be resolved HERE, in the request — the worker has none.
    """
    from unittest.mock import patch

    from connect_labs.mcp.tools import synthetic as tools

    class _User:
        email = "admin@example.com"

    with (
        patch.object(tools, "require_connect_token", return_value="tok"),
        patch.object(tools, "_require_opportunity_access", return_value=None),
        patch("connect_labs.labs.synthetic.tasks.run_synthetic_profile_opp.apply_async") as sent,
    ):
        out = tools.synthetic_profile_opp(_User(), source_opportunity_id=523, out_dir=str(tmp_path))

    assert out["state"] == "QUEUED" and out["task_id"]
    kwargs = sent.call_args.kwargs["kwargs"]
    assert kwargs["source_opportunity_id"] == 523
    assert kwargs["oauth_token"] == "tok", "the caller's token must travel with the job"


def test_clone_profile_tool_queues_the_whole_cohort():
    """synthetic_clone_profile validates the spec and access, then queues.

    The resolved bundle_root now comes back from the task (poll
    synthetic_profile_status), not from this call — a cohort is every opportunity
    in the spec one after another, so it is the profiling call that could never
    have finished inline.
    """
    from unittest.mock import patch

    from connect_labs.mcp.tools import synthetic as tools

    class _User:
        email = "admin@example.com"

    spec_yaml = "opportunity_ids: [523, 524]\nbundle_root: 'gdrive:'\nprogram_name: KMC\n"
    with (
        patch.object(tools, "require_connect_token", return_value="tok"),
        patch.object(tools, "_require_opportunity_access", return_value=None),
        patch("connect_labs.labs.synthetic.tasks.run_synthetic_clone_profile.apply_async") as sent,
    ):
        out = tools.synthetic_clone_profile(_User(), spec_yaml=spec_yaml)

    assert out["state"] == "QUEUED" and out["task_id"]
    assert out["opportunity_ids"] == [523, 524]
    assert sent.call_args.kwargs["kwargs"]["spec_yaml"] == spec_yaml


def test_clone_profile_rejects_a_bad_spec_before_queueing():
    """A malformed spec must fail loudly in the request, not inside a worker where
    the caller only sees FAILURE with no idea the YAML was the problem."""
    from unittest.mock import patch

    from connect_labs.mcp.tools import synthetic as tools

    class _User:
        email = "admin@example.com"

    with (
        patch("connect_labs.labs.synthetic.tasks.run_synthetic_clone_profile.apply_async") as sent,
        pytest.raises(MCPToolError),
    ):
        tools.synthetic_clone_profile(_User(), spec_yaml="opportunity_ids: []\n")
    sent.assert_not_called()


# -----------------------------------------------------------------------------
# _require_opportunity_access — three-path gate (labs-only id-floor fix)
#
# These tests call the REAL gate (captured at import time) rather than the
# autouse-fixture stub, so they validate the genuine three-path logic.
# -----------------------------------------------------------------------------


@pytest.mark.django_db
def test_require_access_allows_dimagi_internal_across_domain(user):
    """Dimagi-internal users are the platform operators: they reach a labs-only opp
    scoped to another Dimagi-internal domain (an ``@dimagi-ai.com`` user reaching an
    opp registered for ``@dimagi.com``). The ``view_synthetic_opps`` UI toggle is a
    picker convenience, not a security control, so access does not depend on it.
    """
    user.email = "ace@dimagi-ai.com"
    user.view_synthetic_opps = False  # toggle off must NOT affect data access
    user.save()
    labs_only_id = LABS_ONLY_OPP_ID_FLOOR + 8
    SyntheticOpportunity.objects.create(
        opportunity_id=labs_only_id,
        gdrive_folder_id="folder-x",
        labs_only=True,
        enabled=True,
        allowed_domains=["@dimagi.com"],  # does NOT include @dimagi-ai.com
    )
    # Allowed via the Dimagi-internal operator carve-out. Does not raise.
    assert _REAL_REQUIRE_OPPORTUNITY_ACCESS(user, labs_only_id) is None


@pytest.mark.django_db
def test_require_access_denies_partner_outside_allowed_domains(user):
    """A non-Dimagi (partner) user whose email domain is NOT in the opp's
    ``allowed_domains`` is denied — the enforced cross-tenant boundary. The
    self-serve ``view_synthetic_opps`` flag cannot grant this access.
    """
    user.email = "worker@partner-x.com"
    user.view_synthetic_opps = True  # self-granted flag is not a security boundary
    user.save()
    labs_only_id = LABS_ONLY_OPP_ID_FLOOR + 8
    SyntheticOpportunity.objects.create(
        opportunity_id=labs_only_id,
        gdrive_folder_id="folder-x",
        labs_only=True,
        enabled=True,
        allowed_domains=["@partner-y.com"],
    )

    with pytest.raises(MCPToolError) as exc:
        _REAL_REQUIRE_OPPORTUNITY_ACCESS(user, labs_only_id)
    assert exc.value.code == "PERMISSION_DENIED"


@pytest.mark.django_db
def test_require_access_allows_partner_within_allowed_domains(user):
    """A partner user whose email domain matches ``allowed_domains`` is allowed,
    independent of the ``view_synthetic_opps`` toggle."""
    user.email = "worker@partner-y.com"
    user.view_synthetic_opps = False
    user.save()
    labs_only_id = LABS_ONLY_OPP_ID_FLOOR + 8
    SyntheticOpportunity.objects.create(
        opportunity_id=labs_only_id,
        gdrive_folder_id="folder-x",
        labs_only=True,
        enabled=True,
        allowed_domains=["@partner-y.com"],
    )
    assert _REAL_REQUIRE_OPPORTUNITY_ACCESS(user, labs_only_id) is None  # does not raise


@pytest.mark.django_db
def test_require_access_allows_registered_visible_labs_only_opp(user):
    """Path 1: a registered + visible labs-only SyntheticOpportunity passes even
    though it shares the labs-only id floor (path 1 is checked before path 2).
    """
    user.email = "dev@dimagi.com"
    user.view_synthetic_opps = True
    user.save()
    labs_only_id = LABS_ONLY_OPP_ID_FLOOR + 8
    SyntheticOpportunity.objects.create(
        opportunity_id=labs_only_id,
        gdrive_folder_id="folder-x",
        labs_only=True,
        enabled=True,
        allowed_domains=["@dimagi.com"],
    )

    # Does not raise (visible via path 1).
    assert _REAL_REQUIRE_OPPORTUNITY_ACCESS(user, labs_only_id) is None


@pytest.mark.django_db
def test_require_access_real_opp_allows_member(user, monkeypatch):
    """Path 3: a real opp id below the labs-only floor goes through the
    Connect-membership path and is allowed when the user is a member.
    """
    from connect_labs.mcp.tools import synthetic as syn

    real_opp_id = 1821  # below LABS_ONLY_OPP_ID_FLOOR
    assert real_opp_id < LABS_ONLY_OPP_ID_FLOOR
    monkeypatch.setattr(syn, "_accessible_opp_ids_for_user", lambda u: {1821, 1822})

    # Does not raise.
    _REAL_REQUIRE_OPPORTUNITY_ACCESS(user, real_opp_id)


@pytest.mark.django_db
def test_require_access_real_opp_denies_non_member(user, monkeypatch):
    """Path 3: a real opp id below the floor is denied when the user is not a
    member (and there's no registered labs-only row for it).
    """
    from connect_labs.mcp.tools import synthetic as syn

    real_opp_id = 1821
    monkeypatch.setattr(syn, "_accessible_opp_ids_for_user", lambda u: {9999})

    with pytest.raises(MCPToolError) as exc:
        _REAL_REQUIRE_OPPORTUNITY_ACCESS(user, real_opp_id)
    assert exc.value.code == "PERMISSION_DENIED"


def _fidelity_bundle(tmp_path, opp_id=523):
    from connect_labs.labs.synthetic.bundle import write_bundle

    return write_bundle(
        tmp_path,
        opp_id,
        manifest_yaml=(
            f"opportunity_id: {opp_id}\n"
            "opportunity_name: KMC\n"
            "random_seed: 42\n"
            "timeline: {start_date: 2026-05-04, end_date: 2026-06-01, weeks: 4,"
            " visit_cadence_per_week_per_flw: {mean: 5, stddev: 1}}\n"
            "flw_personas: [{id: a, archetype: steady,"
            " accuracy_distribution: {mean: 0.8, stddev: 0.05},"
            " completeness_distribution: {mean: 0.8, stddev: 0.05}, flag_rate: 0.1}]\n"
            "beneficiary_cohorts: [{id: primary, size: 20, progression: flat,"
            ' field_distributions: {"form.w": {distribution: normal, mean: 12.0, stddev: 2.0}}}]\n'
            "kpi_config: [{kpi: a, field_path: form.w, aggregation: mean, threshold_underperform: 1.0}]\n"
        ),
        app_structure={"learn_app": None, "deliver_app": {"modules": []}},
        opportunity={"id": opp_id, "name": "KMC"},
    )


@pytest.mark.django_db
def test_fidelity_vs_source_scores_clone_against_real_opp(user, tmp_path, monkeypatch):
    """The clone-vs-REAL scorer is exposed and returns a score plus its components.

    ``fidelity.compare_to_source`` has existed and been unit-tested since #713 but
    was never wired to a caller, so no clone had ever been measured against its
    source. Only ``synthetic_fidelity_report`` was exposed, and that compares a clone
    to its OWN manifest — which by construction cannot detect drift from reality.
    """
    from connect_labs.mcp.tools import synthetic as syn

    real_visits = [
        {
            "id": i,
            "username": f"flw_{i % 3}",
            "entity_id": f"case-{i % 7}",
            "visit_date": f"2026-05-{(i % 28) + 1:02d}",
            "form_json": {"form": {"w": 12.0 + (i % 5) * 0.4}},
        }
        for i in range(60)
    ]
    monkeypatch.setattr(syn, "_fetch_endpoint", lambda *a, **k: real_visits)
    monkeypatch.setattr(syn, "require_connect_token", lambda u: "tok")

    out = get_tool("synthetic_fidelity_vs_source").handler(user=user, bundle_dir=str(_fidelity_bundle(tmp_path)))
    assert out["source_opportunity_id"] == 523
    assert 0.0 <= out["score"] <= 1.0
    assert out["source_visit_count"] == 60
    assert out["clone_visit_count"] > 0
    assert "visits_per_case_tvd" in out and "cases_per_flw_tvd" in out
    # Aggregate only — no row-level payload leaves the source.
    assert "rows" not in out and "visits" not in out


@pytest.mark.django_db
def test_fidelity_vs_source_errors_when_source_has_no_visits(user, tmp_path, monkeypatch):
    from connect_labs.mcp.tools import synthetic as syn

    monkeypatch.setattr(syn, "_fetch_endpoint", lambda *a, **k: [])
    monkeypatch.setattr(syn, "require_connect_token", lambda u: "tok")
    with pytest.raises(MCPToolError) as exc:
        get_tool("synthetic_fidelity_vs_source").handler(
            user=user, bundle_dir=str(_fidelity_bundle(tmp_path, opp_id=999))
        )
    assert exc.value.code == "UPSTREAM_ERROR"


@pytest.mark.django_db
def test_access_set_is_fetched_once_per_bulk_operation(user, monkeypatch):
    """A bulk operation must not re-fetch the whole production org list per opp.

    `synthetic_clone_profile` gates every opportunity in the spec, and each gate call
    used to make its own full `/export/opp_org_program_list/` round-trip: an 11-opp
    cohort meant 11 production fetches purely to authorize, so a single transient
    failure among them failed the whole run — reported as "opportunity_id 523 is not
    in your accessible set" for an opp the caller demonstrably owns.
    """
    from connect_labs.mcp.tools import synthetic as syn

    syn._ACCESS_CACHE.clear()
    calls = []
    monkeypatch.setattr(syn, "require_connect_token", lambda u: "tok")
    import connect_labs.labs.integrations.connect.oauth as _oauth

    monkeypatch.setattr(
        _oauth,
        "fetch_user_organization_data",
        lambda tok, **_: (calls.append(1), {"opportunities": [{"id": i} for i in (523, 524, 675)]})[1],
    )
    monkeypatch.setattr(syn, "_require_opportunity_access", _REAL_REQUIRE_OPPORTUNITY_ACCESS)
    for opp in (523, 524, 675):
        syn._require_opportunity_access(user, opp)
    assert len(calls) == 1, f"expected one org-list fetch for the whole operation, got {len(calls)}"
    syn._ACCESS_CACHE.clear()


@pytest.mark.django_db
def test_upstream_failure_is_not_reported_as_permission_denied(user, monkeypatch):
    """A network blip must not masquerade as a denial (see above)."""
    from connect_labs.mcp.tools import synthetic as syn

    syn._ACCESS_CACHE.clear()
    monkeypatch.setattr(syn, "require_connect_token", lambda u: "tok")
    import connect_labs.labs.integrations.connect.oauth as _oauth

    monkeypatch.setattr(_oauth, "fetch_user_organization_data", lambda tok, **_: None)
    with pytest.raises(MCPToolError) as exc:
        syn._accessible_opp_ids_for_user(user)
    assert exc.value.code == "UPSTREAM_ERROR"
    syn._ACCESS_CACHE.clear()


@pytest.mark.django_db
def test_truncated_list_does_not_deny_access_production_confirms(user, monkeypatch):
    """A partial opportunity list must not read as a permission decision.

    The list is a local copy of something production owns. It came back with 273
    entries whose lowest id was 948, so every older opportunity looked inaccessible
    — while labs_context listed those same opportunities and production served
    their exports 200 OK (connect-labs#1195). The gate now asks production.
    """
    import connect_labs.labs.integrations.connect.oauth as _oauth
    from connect_labs.mcp.tools import synthetic as syn

    syn._ACCESS_CACHE.clear()
    syn._PROBE_CACHE.clear()
    monkeypatch.setattr(syn, "require_connect_token", lambda u: "tok")
    # The truncated list: everything below 948 is missing.
    monkeypatch.setattr(
        _oauth,
        "fetch_user_organization_data",
        lambda tok, **_: {"opportunities": [{"id": i} for i in (948, 1116, 1739)]},
    )

    monkeypatch.setattr(syn, "_fetch_endpoint", lambda *a, **k: {"id": 523, "name": "NAMA"})
    # 523 is absent from the list, but production confirms it — must be allowed.
    assert _REAL_REQUIRE_OPPORTUNITY_ACCESS(user, 523) is None
    syn._ACCESS_CACHE.clear()
    syn._PROBE_CACHE.clear()


@pytest.mark.django_db
def test_a_real_denial_is_still_a_denial(user, monkeypatch):
    """The probe may only GRANT what production confirms — never override a denial."""
    import connect_labs.labs.integrations.connect.oauth as _oauth
    from connect_labs.mcp.tools import synthetic as syn

    syn._ACCESS_CACHE.clear()
    syn._PROBE_CACHE.clear()
    monkeypatch.setattr(syn, "require_connect_token", lambda u: "tok")
    monkeypatch.setattr(_oauth, "fetch_user_organization_data", lambda tok, **_: {"opportunities": [{"id": 948}]})

    def _refuse(*a, **k):
        raise RuntimeError("403 Forbidden")

    monkeypatch.setattr(syn, "_fetch_endpoint", _refuse)
    with pytest.raises(MCPToolError) as exc:
        _REAL_REQUIRE_OPPORTUNITY_ACCESS(user, 99999)
    assert exc.value.code == "PERMISSION_DENIED"
    syn._ACCESS_CACHE.clear()
    syn._PROBE_CACHE.clear()


@pytest.mark.django_db
def test_unreachable_production_is_not_a_grant(user, monkeypatch):
    """If we cannot ask the authority, the denial stands — fail closed."""
    import connect_labs.labs.integrations.connect.oauth as _oauth
    from connect_labs.mcp.tools import synthetic as syn

    syn._ACCESS_CACHE.clear()
    syn._PROBE_CACHE.clear()
    monkeypatch.setattr(syn, "require_connect_token", lambda u: "tok")
    monkeypatch.setattr(_oauth, "fetch_user_organization_data", lambda tok, **_: {"opportunities": [{"id": 948}]})

    def _boom(*a, **k):
        raise RuntimeError("network down")

    monkeypatch.setattr(syn, "_fetch_endpoint", _boom)
    with pytest.raises(MCPToolError):
        _REAL_REQUIRE_OPPORTUNITY_ACCESS(user, 523)
    syn._ACCESS_CACHE.clear()
    syn._PROBE_CACHE.clear()


@pytest.mark.django_db
def test_profile_tools_accept_curate_and_mirror(user, tmp_path):
    """curate/mirror must not be reachable only through the cohort-spec path.

    They were exposed solely on synthetic_clone_profile, so when that path is
    unavailable there is no way to produce a high-fidelity mirror bundle at all —
    which left the KMC clones stuck with curation's invented deaths
    (connect-labs#1195). The per-opp profiler takes the same two flags and now
    passes them to the queued job.
    """
    from unittest.mock import patch

    from connect_labs.mcp.tools import synthetic as syn

    with (
        patch.object(syn, "require_connect_token", lambda u: "tok"),
        patch("connect_labs.labs.synthetic.tasks.run_synthetic_profile_opp.apply_async") as sent,
    ):
        get_tool("synthetic_profile_opp").handler(
            user=user, source_opportunity_id=523, out_dir=str(tmp_path), curate=True, mirror=True
        )
        kw = sent.call_args.kwargs["kwargs"]
        assert (kw["source_opportunity_id"], kw["curate"], kw["mirror"]) == (523, True, True)

        # Defaults stay faithful (no curation, no mirror) when the flags are omitted.
        sent.reset_mock()
        get_tool("synthetic_profile_opp").handler(user=user, source_opportunity_id=524, out_dir=str(tmp_path))
        kw = sent.call_args.kwargs["kwargs"]
        assert (kw["source_opportunity_id"], kw["curate"], kw["mirror"]) == (524, False, False)


# -----------------------------------------------------------------------------
# Access gate — a wrong answer must not become sticky (connect-labs#1195)
# -----------------------------------------------------------------------------


@pytest.mark.django_db
def test_a_failed_probe_is_not_cached(user, monkeypatch):
    """A DENIAL must never be cached. Only a confirmed grant may be.

    The probe exists because the accessible-opportunity list is an unreliable copy
    of a decision production owns. Caching its negative answer takes one bad reply
    and applies it to every subsequent opportunity for the whole TTL — which is
    exactly how an 11-opp cohort came to refuse all 11 opps that the single-opp
    tool profiled fine seconds either side (connect-labs#1195). The retry the
    caller reaches for is silently answered from the cache, so the run cannot
    recover inside 60 seconds however many times it is re-driven.
    """
    from connect_labs.mcp.tools import synthetic as syn

    syn._ACCESS_CACHE.clear()
    syn._PROBE_CACHE.clear()
    monkeypatch.setattr(syn, "require_connect_token", lambda u: "tok")

    attempts = []

    def _flaky(*a, **k):
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("transient 404 from production")
        return {"id": 523, "name": "NAMA"}

    monkeypatch.setattr(syn, "_fetch_endpoint", _flaky)

    assert syn._production_grants_access(user, 523) is False
    # Second call must ask production again rather than replay the denial.
    assert syn._production_grants_access(user, 523) is True
    assert len(attempts) == 2

    syn._ACCESS_CACHE.clear()
    syn._PROBE_CACHE.clear()


@pytest.mark.django_db
def test_a_confirmed_grant_is_cached(user, monkeypatch):
    """A grant production confirmed is safe to reuse for the TTL — that is what
    keeps a bulk operation to one probe per opportunity rather than one per gate.
    """
    from connect_labs.mcp.tools import synthetic as syn

    syn._ACCESS_CACHE.clear()
    syn._PROBE_CACHE.clear()
    monkeypatch.setattr(syn, "require_connect_token", lambda u: "tok")

    attempts = []

    def _grant(*a, **k):
        attempts.append(1)
        return {"id": 523}

    monkeypatch.setattr(syn, "_fetch_endpoint", _grant)

    assert syn._production_grants_access(user, 523) is True
    assert syn._production_grants_access(user, 523) is True
    assert len(attempts) == 1

    syn._ACCESS_CACHE.clear()
    syn._PROBE_CACHE.clear()


@pytest.mark.django_db
def test_denial_names_the_identity_labs_resolved(user, monkeypatch):
    """The denial must say WHO labs thinks the caller is.

    "opportunity_id 523 is not in your accessible set" is true of two very
    different situations: the caller genuinely lacks access, or the call resolved
    to a different identity than the caller believes (a second PAT, another
    labs account). Without the resolved identity in the message the two are
    indistinguishable from outside, and connect-labs#1195 burned days on exactly
    that ambiguity — production answered consistently for each identity the whole
    time. Name the user and the orgs the accessible set was derived from.
    """
    import connect_labs.labs.integrations.connect.oauth as _oauth
    from connect_labs.mcp.tools import synthetic as syn

    syn._ACCESS_CACHE.clear()
    syn._PROBE_CACHE.clear()
    user.username = "jjackson"
    user.save()
    monkeypatch.setattr(syn, "require_connect_token", lambda u: "tok")
    monkeypatch.setattr(
        _oauth,
        "fetch_user_organization_data",
        lambda tok, **_: {
            "opportunities": [{"id": 948}],
            "organizations": [{"slug": "dimagi-kmc", "name": "Dimagi KMC"}],
        },
    )

    def _refuse(*a, **k):
        raise RuntimeError("404")

    monkeypatch.setattr(syn, "_fetch_endpoint", _refuse)

    with pytest.raises(MCPToolError) as exc:
        _REAL_REQUIRE_OPPORTUNITY_ACCESS(user, 523)
    message = exc.value.message
    assert "jjackson" in message, f"denial must name the resolved labs user: {message}"
    assert "dimagi-kmc" in message, f"denial must name the orgs behind the set: {message}"

    syn._ACCESS_CACHE.clear()
    syn._PROBE_CACHE.clear()


def test_org_list_fetch_follows_redirects(monkeypatch):
    """The org-list fetch must follow redirects, like every other caller here.

    Production emits http:// URLs behind its proxy (gunicorn without
    --forwarded-allow-ips) and the proxy 301s them back to https://. Every other
    caller of this API sets follow_redirects=True for that reason — the export
    client at integrations/connect/export_client.py, _fetch_endpoint, and the
    access probe after connect-labs#1214. This one was left bare, so a redirect
    reads as an unparseable body, becomes None, and surfaces as UPSTREAM_ERROR.
    """
    import connect_labs.labs.integrations.connect.oauth as _oauth

    seen = {}

    class _Resp:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {"opportunities": []}

    def _get(url, **kwargs):
        seen.update(kwargs)
        return _Resp()

    monkeypatch.setattr(_oauth.httpx, "get", _get)
    _oauth.fetch_user_organization_data("tok")
    assert seen.get("follow_redirects") is True, f"bare httpx.get — kwargs were {seen}"


@pytest.mark.django_db
def test_synthetic_register_does_not_leave_a_stale_visit_count(user, monkeypatch):
    """#1197: repointing an opp at new fixtures used to keep the old count, and
    the labs-context picker renders that column directly."""
    from connect_labs.mcp.tools import synthetic as syn

    SyntheticOpportunity.objects.create(opportunity_id=4243, gdrive_folder_id="old", visit_count=940)

    seen = {}

    def _fake_resync(row, *, previous_folder_id=None):
        seen["opportunity_id"] = row.opportunity_id
        seen["previous_folder_id"] = previous_folder_id
        seen["current_folder_id"] = row.gdrive_folder_id
        row.visit_count = 12
        row.save(update_fields=["visit_count"])
        return 12

    monkeypatch.setattr(syn, "resync_visit_count", _fake_resync)

    result = get_tool("synthetic_register").handler(
        user=user, opportunity_id=4243, gdrive_folder_id="new", enabled=True, label=None
    )

    assert seen == {"opportunity_id": 4243, "previous_folder_id": "old", "current_folder_id": "new"}
    assert result["visit_count"] == 12
    assert SyntheticOpportunity.objects.get(opportunity_id=4243).visit_count == 12


@pytest.mark.django_db
def test_synthetic_repoint_by_source_does_not_leave_a_stale_visit_count(user, monkeypatch):
    from connect_labs.mcp.tools import synthetic as syn

    SyntheticOpportunity.objects.create(
        opportunity_id=4244,
        gdrive_folder_id="old",
        cloned_from_opportunity_id=879,
        visit_count=940,
    )

    seen = {}

    def _fake_resync(row, *, previous_folder_id=None):
        seen["previous_folder_id"] = previous_folder_id
        seen["current_folder_id"] = row.gdrive_folder_id
        return None

    monkeypatch.setattr(syn, "resync_visit_count", _fake_resync)

    get_tool("synthetic_repoint_by_source").handler(
        user=user, source_opportunity_id=879, gdrive_folder_id="new", enabled=True
    )

    assert seen == {"previous_folder_id": "old", "current_folder_id": "new"}


def test_every_registration_path_resyncs_the_visit_count():
    """Only synthetic_generate_from_manifest ever refreshed this column, which
    is exactly how four other write paths shipped leaving it stale (#1197).
    A new registration path that forgets should fail here."""
    import inspect

    from connect_labs.labs.synthetic import provisioning
    from connect_labs.labs.synthetic.generator.io import uploader

    for label, fn in (
        ("synthetic_register", get_tool("synthetic_register").handler),
        ("synthetic_repoint_by_source", get_tool("synthetic_repoint_by_source").handler),
        ("upload_and_register", uploader.upload_and_register),
        ("register_labs_only_opp", provisioning.register_labs_only_opp),
    ):
        src = inspect.getsource(fn)
        assert "update_or_create" in src or "row.save" in src, f"{label} changed shape — update this test"
        assert "resync_visit_count" in src, (
            f"{label} points an opp at a fixture folder without resyncing visit_count; "
            "the labs picker will print the previous fixture's count (#1197)"
        )


# ---------------------------------------------------------------------------
# synthetic_set_allowed_domains — widen/narrow a labs-only opp's audience
# (ACE's clone-to-new-workspace: let a partner's domain see ONE run's labs data)
# ---------------------------------------------------------------------------


def _labs_only(opp_id=LABS_ONLY_OPP_ID_FLOOR + 500, **kw):
    fields = {
        "opportunity_id": opp_id,
        "gdrive_folder_id": "f",
        "enabled": True,
        "labs_only": True,
        "allowed_domains": ["@dimagi.com"],
    }
    fields.update(kw)
    return SyntheticOpportunity.objects.create(**fields)


@pytest.mark.django_db
def test_set_allowed_domains_normalises_and_saves(user):
    user.email = "ace@dimagi-ai.com"
    user.save()
    row = _labs_only()
    result = get_tool("synthetic_set_allowed_domains").handler(
        user=user,
        opportunity_id=row.opportunity_id,
        allowed_domains=["SparkMicrogrants.org", "@dimagi.com", "@dimagi.com"],
    )
    assert result["allowed_domains"] == ["@sparkmicrogrants.org", "@dimagi.com"]
    row.refresh_from_db()
    assert row.allowed_domains == ["@sparkmicrogrants.org", "@dimagi.com"]


@pytest.mark.django_db
def test_set_allowed_domains_refuses_an_empty_list(user):
    """Empty means 'anyone' (fail-open) — too easy to do by accident."""
    user.email = "ace@dimagi-ai.com"
    user.save()
    row = _labs_only()
    with pytest.raises(MCPToolError) as exc:
        get_tool("synthetic_set_allowed_domains").handler(
            user=user, opportunity_id=row.opportunity_id, allowed_domains=[]
        )
    assert exc.value.code == "INVALID_ARGUMENT"


@pytest.mark.django_db
@pytest.mark.parametrize("bad", ["nodot", "@", "a b.org", "https://x.org"])
def test_set_allowed_domains_rejects_non_domains(user, bad):
    user.email = "ace@dimagi-ai.com"
    user.save()
    row = _labs_only()
    with pytest.raises(MCPToolError) as exc:
        get_tool("synthetic_set_allowed_domains").handler(
            user=user, opportunity_id=row.opportunity_id, allowed_domains=[bad]
        )
    assert exc.value.code == "INVALID_ARGUMENT"


@pytest.mark.django_db
def test_set_allowed_domains_only_for_labs_only_opps(user):
    user.email = "ace@dimagi-ai.com"
    user.save()
    row = _labs_only(opp_id=4242, labs_only=False)
    with pytest.raises(MCPToolError) as exc:
        get_tool("synthetic_set_allowed_domains").handler(
            user=user, opportunity_id=row.opportunity_id, allowed_domains=["@x.org"]
        )
    assert exc.value.code == "INVALID_ARGUMENT"


@pytest.mark.django_db
def test_partner_with_access_cannot_widen_the_audience(user):
    """A partner who can READ an opp must not be able to invite other domains."""
    user.email = "anne@sparkmicrogrants.org"
    user.save()
    row = _labs_only(allowed_domains=["@sparkmicrogrants.org"])
    with pytest.raises(MCPToolError) as exc:
        get_tool("synthetic_set_allowed_domains").handler(
            user=user, opportunity_id=row.opportunity_id, allowed_domains=["@evil.org"]
        )
    assert exc.value.code == "PERMISSION_DENIED"
    row.refresh_from_db()
    assert row.allowed_domains == ["@sparkmicrogrants.org"]


@pytest.mark.django_db
def test_a_dimagi_associate_is_staff_and_may_change_the_audience(user):
    """Associates are Dimagi staff in labs, so they may change who sees an opp."""
    user.email = "helper@dimagi-associate.com"
    user.save()
    row = _labs_only(allowed_domains=["@dimagi.com"])
    result = get_tool("synthetic_set_allowed_domains").handler(
        user=user, opportunity_id=row.opportunity_id, allowed_domains=["@partner.org", "@dimagi.com"]
    )
    assert result["previous_allowed_domains"] == ["@dimagi.com"]
    row.refresh_from_db()
    assert row.allowed_domains == ["@partner.org", "@dimagi.com"]


@pytest.mark.django_db
def test_creator_may_change_the_audience(user):
    user.email = "someone@partner.org"
    user.save()
    row = _labs_only(created_by=user)
    result = get_tool("synthetic_set_allowed_domains").handler(
        user=user, opportunity_id=row.opportunity_id, allowed_domains=["@partner.org"]
    )
    assert result["allowed_domains"] == ["@partner.org"]


@pytest.mark.django_db
def test_set_allowed_domains_404s_on_missing_row(user):
    user.email = "ace@dimagi-ai.com"
    user.save()
    with pytest.raises(MCPToolError) as exc:
        get_tool("synthetic_set_allowed_domains").handler(
            user=user, opportunity_id=LABS_ONLY_OPP_ID_FLOOR + 999_999, allowed_domains=["@x.org"]
        )
    assert exc.value.code == "NOT_FOUND"


@pytest.mark.django_db
def test_synthetic_visits_patch_rewrites_the_fixture_in_place(user, monkeypatch):
    import json

    from connect_labs.mcp.tools import synthetic as syn

    opp_id = LABS_ONLY_OPP_ID_FLOOR + 77
    SyntheticOpportunity.objects.create(opportunity_id=opp_id, gdrive_folder_id="f1", enabled=True, labs_only=True)
    monkeypatch.setattr(syn, "_require_labs_only_target", lambda user, opportunity_id: None)
    stored = {"bytes": json.dumps([{"id": 5, "entity_id": "c", "entity_name": "B", "images": [], "form_json": {}}])}

    class FakeDrive:
        def list_folder(self, folder_id):
            assert folder_id == "f1"
            return {"user_visits.json": "file-uv"}

        def download_file(self, file_id):
            return stored["bytes"].encode()

        def update_file(self, file_id, content):
            assert file_id == "file-uv"
            stored["bytes"] = content.decode()

    monkeypatch.setattr(syn, "DriveClient", FakeDrive)
    invalidated = []
    monkeypatch.setattr(syn, "invalidate_synthetic_caches", lambda opp: invalidated.append(opp))
    out = get_tool("synthetic_visits_patch").handler(
        user=user,
        opportunity_id=opp_id,
        visits=[{"visit_id": 5, "photos": [{"blob_id": "synth-rutf-scale-072", "question": "form.w.photo"}]}],
        entity_names={"c": "Amina"},
    )
    visit = json.loads(stored["bytes"])[0]
    assert visit["images"] == [{"blob_id": "synth-rutf-scale-072", "name": "synth-rutf-scale-072.jpg"}]
    assert visit["entity_name"] == "Amina"
    assert out["photos_set"] == 1 and invalidated == [opp_id]

    with pytest.raises(MCPToolError):
        get_tool("synthetic_visits_patch").handler(user=user, opportunity_id=opp_id, visits=[{"visit_id": 404}])


@pytest.mark.django_db
def test_synthetic_campaign_steps_applies_and_takes_back(user, monkeypatch):
    import json

    from connect_labs.labs.synthetic import campaign_steps_apply
    from connect_labs.mcp.tools import synthetic as syn

    opp_id = LABS_ONLY_OPP_ID_FLOOR + 78
    row = SyntheticOpportunity.objects.create(
        opportunity_id=opp_id, gdrive_folder_id="f1", generated_folder_id="f1", enabled=True, labs_only=True
    )
    monkeypatch.setattr(syn, "_require_labs_only_target", lambda user, opportunity_id: None)
    monkeypatch.setattr(campaign_steps_apply, "invalidate_synthetic_caches", lambda opp: None)
    visit = {
        "id": 5,
        "username": "w1",
        "entity_id": "c",
        "visit_date": "2026-12-05",
        "status": "approved",
        "images": [],
        "form_json": {},
    }
    files = {
        "opportunity.json": {"currency": "KES", "payment_units": []},
        "user_visits.json": [visit],
        "user_data.json": [{"username": "w1", "name": "Worker One"}],
    }

    class FakeDrive:
        def list_folder(self, folder_id):
            return {name: name for name in files}

        def download_file(self, file_id):
            return json.dumps(files[file_id]).encode()

        def update_file(self, file_id, content):
            files[file_id] = json.loads(content)

        def upload_file(self, folder_id, filename, content):
            files[filename] = json.loads(content)

    monkeypatch.setattr(syn, "DriveClient", FakeDrive)
    monkeypatch.setattr(syn, "require_connect_token", lambda user: "tok")
    taken_back = []

    def fake_take_back(program_id, opportunity_id, gone, caller):
        taken_back.append(caller.access_token)
        return 0

    monkeypatch.setattr(campaign_steps_apply, "_take_back_stock", fake_take_back)
    tool = get_tool("synthetic_campaign_steps").handler
    pay = {"amount_per_visit": "2", "currency": "USD", "pay_dates": ["2026-12-20"], "note": "assumption"}

    assert tool(user=user, opportunity_id=opp_id, steps={"payments": pay})["steps"]["payments"]["paid"] == "2.00"
    assert "payment.json" not in files, "a dry run writes nothing"
    tool(user=user, opportunity_id=opp_id, steps={"payments": pay}, dry_run=False)
    assert files["payment.json"][0]["amount"] == "2.00" and files["opportunity.json"]["currency"] == "USD"
    tool(user=user, opportunity_id=opp_id, steps={}, dry_run=False)
    assert files["payment.json"] == [] and files["opportunity.json"]["currency"] == "KES"
    assert files["user_visits.json"] == [visit]
    assert set(taken_back) == {"tok"}, "the stock ledger refuses a caller with no token"

    row.generated_folder_id = None
    row.save()
    with pytest.raises(MCPToolError, match="generated visits"):
        tool(user=user, opportunity_id=opp_id, steps={}, dry_run=False)


@pytest.mark.django_db
def test_steps_are_refused_where_two_opportunities_share_one_folder(user, monkeypatch):
    from connect_labs.mcp.tools import synthetic as syn

    monkeypatch.setattr(syn, "_require_labs_only_target", lambda user, opportunity_id: None)
    monkeypatch.setattr(syn, "DriveClient", object)
    monkeypatch.setattr(syn, "require_connect_token", lambda user: "tok")
    ids = [LABS_ONLY_OPP_ID_FLOOR + 81, LABS_ONLY_OPP_ID_FLOOR + 82]
    for opp_id in ids:
        SyntheticOpportunity.objects.create(
            opportunity_id=opp_id, gdrive_folder_id="f1", generated_folder_id="f1", enabled=True, labs_only=True
        )
    with pytest.raises(MCPToolError, match=f"shares its data with {ids[1]}"):
        get_tool("synthetic_campaign_steps").handler(user=user, opportunity_id=ids[0], steps={}, dry_run=False)


@pytest.mark.django_db
def test_a_clone_with_its_own_data_leaves_the_source_folder_alone(user, monkeypatch, settings):
    from connect_labs.labs.synthetic.provenance import is_generated
    from connect_labs.mcp.tools import synthetic as syn

    settings.LABS_SYNTHETIC_GDRIVE_PARENT_FOLDER_ID = "parent"
    source_id = LABS_ONLY_OPP_ID_FLOOR + 83
    source = SyntheticOpportunity.objects.create(
        opportunity_id=source_id, gdrive_folder_id="f1", generated_folder_id="f1", enabled=True, labs_only=True
    )
    folders = {"f1": {"user_visits.json": b"[]", "plan_state.json": b"{}"}}

    class FakeDrive:
        def list_folder(self, folder_id):
            return {name: (folder_id, name) for name in folders[folder_id]}

        def create_folder(self, name, parent_id):
            assert parent_id == "parent"
            folders["f2"] = {}
            return "f2"

        def download_file(self, file_id):
            return folders[file_id[0]][file_id[1]]

        def upload_file(self, folder_id, filename, content):
            folders[folder_id][filename] = content

    monkeypatch.setattr(syn, "DriveClient", FakeDrive)
    clone = get_tool("synthetic_clone_to_labs_only").handler
    copied = clone(user=user, source_opportunity_id=source_id, own_data=True)
    assert copied["gdrive_folder_id"] == "f2" and folders["f2"] == folders["f1"]
    # The copy can be changed like anything generated, and only it is.
    assert is_generated(SyntheticOpportunity.objects.get(opportunity_id=copied["opportunity_id"]))

    source.generated_folder_id = None
    source.save()
    with pytest.raises(MCPToolError, match="generated data only"):
        clone(user=user, source_opportunity_id=source_id, own_data=True)
