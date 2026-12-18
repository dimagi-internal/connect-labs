"""MBW Visit Verification — single-table audit of the visit-verification block.

V1 is intentionally a single table, no job handler, no saved runs (action-shaped).

Production-only (opp 765's own ccc-mbw-production domain, app
08cccdc1cdf58efea4a8b898587530b6): the verification block was piloted on a
separate test domain (ccc-mbw-experiments-1) while production didn't have it
yet, but production has carried real verification data for a while now and
the test-domain pipelines were removed (2026-10-14) -- they were adding
~6 of this template's 16 pipelines (6 visit-type forms + eligible-FLWs +
mother-registration, all duplicated per domain) for a domain nobody reads
anymore, and were a meaningful share of the payload this dashboard streams on
every load. All pipelines use the standard app_id_source="opportunity"
resolution: ccc-mbw-production is opp 765's own linked domain, so this stays
correct automatically even if the app is ever rebuilt under a new id.

The six visit-type pipelines (one per form -- cchq_forms fetches one
form_name/xmlns at a time, unlike connect_csv, which merges across form types
automatically) each carry a form_lookback_days cutoff (see
PROD_LOOKBACK_DAYS below): CommCare's Form API has no way to filter by
app-build/version, and without SOME cutoff these pipelines re-download a
form's entire submission history on every cold-cache load, a volume that only
grows. 90 days was chosen as a deliberate trade against the UAT Comparison
tab's pre-UAT-vs-UAT baseline comparisons (see render code, enrichedRows'
comment) -- a mother whose entire pre-UAT history predates the cutoff loses
her baseline comparison, which is the accepted cost of a materially smaller
payload. Shrunk from an initial 180 days (2026-10-14) after a cold-cache
reload (forced by this same day's pipeline-schema changes invalidating every
pipeline's cache at once) timed out against production's full visit volume --
a rolling 90-day window is a stopgap; the better long-term fix is a FIXED
cutoff anchored to when the verification block actually shipped to
production (not yet implemented -- form_lookback_days is rolling-only, see
cchq_fetcher.py's _received_on_start), once that date is confirmed. The
eligible-FLW and mother-registration pipelines (cchq_cases) are NOT cut off
-- registration happens once, so there is no "recent window" to apply there,
and case-type queries are small regardless.

The live dashboard (workflow 28590 on opp 765) is edited in labs; this
template was last synced from it on 2026-12-14 (render code version 229 and
all 17 of its pipelines). Re-sync before changing either here, or a new
instance seeded from this file will lack the live work.

Other derived columns computed client-side because the pipeline engine's
window_fields can't express expanding-window computations today (only
"lag_haversine" is implemented -- see
labs/analysis/backends/sql/query_builder.py::_window_field_to_sql):
  - visit_number: 1st/2nd/3rd... visit per mother_case_id
  - prior_verification_pass_rate: pass rate of this mother's earlier visits
"""

from pathlib import Path

# ---------------------------------------------------------------------------
# UAT history lookback (see module docstring)
# ---------------------------------------------------------------------------

PROD_LOOKBACK_DAYS = 90

# ---------------------------------------------------------------------------
# Visit pipelines (one per visit-type form)
# ---------------------------------------------------------------------------

# form.parents.parent.case.@case_id is the visit case's own parent-case
# index -- verified present on 100/100 real ANC Visit submissions (scanned
# via CommCare HQ's Form API directly). The "_logic" sub-block paths below
# were the ORIGINAL (wrong) primary source: they only populate when a
# next-visit-scheduling branch happens to fire, which produced blank
# mother_case_id for plenty of real rows (e.g. the last scheduled visit,
# where there's no next visit to schedule). Kept as trailing fallbacks in
# case some other visit-type form's parent-index differs.
_MOTHER_CASE_ID_PATHS = [
    "form.parents.parent.case.@case_id",
    "form.confirm_visit_information.postnatal_visit_logic.mother_case_id",
    "form.confirm_visit_information.one_week_visit_logic.mother_case_id",
    "form.confirm_visit_information.one_month_visit_logic.mother_case_id",
    "form.confirm_visit_information.three_month_visit_logic.mother_case_id",
    "form.confirm_visit_information.six_month_visit_logic.mother_case_id",
    "form.visit_rescheduling.visit_rescheduling.mother_case_id",
    "form.visit_rescheduling.postnatal_visit_logic.mother_case_id",
]

_VISIT_FIELDS = [
    {"name": "mother_case_id", "paths": _MOTHER_CASE_ID_PATHS, "aggregation": "first"},
    {"name": "form_instance_id", "path": "form.meta.instanceID", "aggregation": "first"},
    {"name": "form_name", "path": "form.@name", "aggregation": "first"},
    # Built-in visit_date is date-only (always midnight) -- this carries the
    # real submission time-of-day for display.
    {"name": "visit_datetime", "path": "form.meta.timeEnd", "aggregation": "first"},
    # CommCare's own clean integer build number -- NOT form.meta.appVersion,
    # which is a free-text descriptive string ("CommCare Version: X, Build
    # Number: Y...").
    # Added to diagnose/guard against pre-verification-block submissions
    # leaking into this dashboard via a stale xmlns match -- see
    # hasVerificationData()'s PROD_APP_BUILD_FLOOR check in the render code.
    {"name": "app_build_version", "path": "form.meta.app_build_version", "aggregation": "first", "transform": "int"},
    {
        "name": "where_is_the_visit_being_conducted",
        "path": "form.visit_location.where_is_the_visit_being_conducted",
        "aggregation": "first",
    },
    {
        "name": "visit_location_has_prev_home_gps",
        "path": "form.gps_verification.location_check.visit_location_has_prev_home_gps",
        "aggregation": "first",
    },
    {
        "name": "visit_location_has_prev_health_facility_gps",
        "path": "form.gps_verification.location_check.visit_location_has_prev_health_facility_gps",
        "aggregation": "first",
    },
    {
        "name": "gps_visit_verification_matches",
        "path": "form.gps_verification.location_check.gps_visit_verification_matches",
        "aggregation": "first",
    },
    {
        # The FLW's own single-select explanation for why a HOME GPS check
        # failed -- only relevant (per the form's own CommCare `relevant`
        # condition) when where_is_the_visit_being_conducted == 'mothers_home',
        # gps_visit_verification_matches == 'no', and a prior home_gps existed,
        # confirmed via commcare_hq_mcp's get_form_questions. Four options:
        # previously_saved_location_was_incorrect, mother_has_moved_to_a_new_home,
        # app_or_gps_issue, other_specify (with a companion free-text field,
        # home_gps_mismatch_reason_other, not pulled here). No health-facility
        # equivalent question exists on this form.
        "name": "home_gps_mismatch_reason",
        "path": (
            "form.gps_verification.location_check." "select_the_reason_that_may_have_caused_the_home_location_mismatch"
        ),
        "aggregation": "first",
    },
    {
        # CommCare's own distance() XPath result (meters) between this visit's
        # captured GPS and the mother's registered home_gps case property.
        # Only relevant/populated when where_is_the_visit_being_conducted ==
        # 'mothers_home' and a home_gps reference point exists -- same gate
        # as visit_location_has_prev_home_gps. Threshold that sets
        # gps_visit_verification_matches: <= 200 -> pass, > 200 -> fail
        # (form's own "home_gps_within_range" calc). Verified identical
        # (field paths and the 200m threshold) on both the test domain's
        # and opp 765's production app.
        "name": "gps_distance_from_home_meters",
        "path": "form.gps_verification.location_check.calculation_distance_from_home_gps",
        "aggregation": "first",
        "transform": "float",
    },
    {
        # Same as gps_distance_from_home_meters, for the health-facility leg.
        "name": "gps_distance_from_health_facility_meters",
        "path": "form.gps_verification.location_check.calculation_distance_from_health_facility_gps",
        "aggregation": "first",
        "transform": "float",
    },
    {
        # The actual GPS point used for the distance calc above, as CommCare's
        # raw geopoint string ("lat lon altitude accuracy"). Parsed client-side
        # for the accuracy component (index 3) -- not exposed as its own form
        # field, so this is the only way to get the accuracy of the SAME point
        # that produced gps_distance_from_*_meters, rather than a possibly
        # different accuracy reading from earlier in the capture flow.
        # Group name is "gps_block_anc_visit" on 5 of the 6 visit-type forms
        # (ANC/1 Week/1 Month/3 Month/6 Month all share the ANC form's
        # internal block name -- confirmed via commcare_hq_mcp, not renamed
        # per form) and "gps_block_pnc_visit" on Post delivery visit only.
        # Only one of the two paths is ever populated for a given form's
        # submissions, so both as fallbacks is safe across all 6 pipelines.
        "name": "gps_normalized_location",
        "paths": [
            "form.gps_block_anc_visit.normalized_location",
            "form.gps_block_pnc_visit.normalized_location",
        ],
        "aggregation": "first",
    },
    {
        # CommCare's own standard per-submission GPS stamp (form.meta.location)
        # -- present on every form submission regardless of app version or
        # verification-block membership, unlike gps_normalized_location above
        # (which is part of the verification block and blank on pre-UAT
        # submissions). Confirmed via commcare_hq_mcp: the verification
        # block's own normalized_location calc actually falls back to THIS
        # field when its accuracy is good enough, so it's the same underlying
        # capture, just always-present. Used for the UAT Comparison tab's
        # revisit-distance metrics, which need a GPS source spanning both the
        # pre-UAT and UAT periods. Same raw geopoint string format ("lat lon
        # altitude accuracy") as gps_normalized_location.
        "name": "meta_location",
        "paths": [
            "form.meta.location.#text",
            "form.meta.location",
        ],
        "aggregation": "first",
    },
    {
        "name": "qr_code_visit_verification",
        "path": "form.qr_code_verification.qr_code_visit_verification",
        "aggregation": "first",
    },
    {
        # Scanned real submissions: whenever this answer is 'no', the FLW
        # never got a QR code to scan, so qr_code_visit_verification is
        # always blank -- not an error, just "not applicable this visit".
        # Distinguishes that from a genuinely missing/unexpected blank.
        "name": "mother_has_qr_code_available",
        "path": (
            "form.qr_code_verification.qr_code_scan."
            "Does_the_mother_have__the_QR_code_photo_she_took_at_registration"
        ),
        "aggregation": "first",
    },
    {
        "name": "mother_initial_visit_verification",
        "path": "form.additional_visit_verification_block.mother_initial_visit_verification",
        "aggregation": "first",
    },
    {
        "name": "show_mother_questions",
        "path": "form.additional_visit_verification_block.show_mother_questions",
        "aggregation": "first",
    },
    {
        "name": "mother_questions_visit_verification",
        "path": "form.additional_visit_verification_block.mother_questions_visit_verification",
        "aggregation": "first",
    },
    # The random spot-check question bank: up to 4 questions are randomly
    # picked per visit (pick_1..pick_4, each holding a question key like "q1"
    # when a slot is used, blank when not) and administered to the mother.
    # "Number of questions answered" for a visit = count of these 4 that are
    # non-blank. Confirmed via commcare_hq_mcp: this group's path is shared
    # identically across all 6 visit-type forms and both domains (same
    # "additional_visit_verification_block" umbrella as the fields above),
    # unlike the per-form-named GPS block.
    {
        "name": "mother_q_pick_1",
        "path": (
            "form.additional_visit_verification_block.verification_page."
            "random_test_setup_page.random_test_setup.pick_1"
        ),
        "aggregation": "first",
    },
    {
        "name": "mother_q_pick_2",
        "path": (
            "form.additional_visit_verification_block.verification_page."
            "random_test_setup_page.random_test_setup.pick_2"
        ),
        "aggregation": "first",
    },
    {
        "name": "mother_q_pick_3",
        "path": (
            "form.additional_visit_verification_block.verification_page."
            "random_test_setup_page.random_test_setup.pick_3"
        ),
        "aggregation": "first",
    },
    {
        "name": "mother_q_pick_4",
        "path": (
            "form.additional_visit_verification_block.verification_page."
            "random_test_setup_page.random_test_setup.pick_4"
        ),
        "aggregation": "first",
    },
    # Per-question score (0 or 1) for all 14 questions in the bank. Each
    # score_qN is CommCare's own calc, and it is 0 for BOTH "answered wrong"
    # and "not one of this visit's 4 picks" -- the form conflates the two.
    # Render code disambiguates by only counting a question's score for a
    # visit where mother_q_pick_1..4 actually included that question this
    # time -- NOT by checking asked_qN, which is a rolling case property
    # that stays 'yes' on every later visit once a question has ever been
    # asked (until a reset cycle clears it), so it would misreport "wrong"
    # on visits that didn't re-ask the question at all.
    *[
        {
            "name": f"mother_q_score_{i}",
            "path": (
                "form.additional_visit_verification_block.verification_page."
                f"random_test_setup_page.random_test_setup.expected_answer.score_q{i}"
            ),
            "aggregation": "first",
            "transform": "float",
        }
        for i in range(1, 15)
    ],
    {
        "name": "capture_anc_card_visit_verification",
        "path": "form.additional_visit_verification_block.capture_anc_card_visit_verification",
        "aggregation": "first",
    },
    {
        # Same shape as capture_anc_card_visit_verification above -- a
        # DataBindOnly calculate field holding the FLW's verification answer
        # for a separate Image capture question ("Please capture birth
        # certificate"), confirmed present under the same
        # additional_visit_verification_block umbrella on all 6 visit-type
        # forms via commcare_hq_mcp.
        "name": "capture_birth_certificate_visit_verification",
        "path": "form.additional_visit_verification_block.capture_birth_certificate_visit_verification",
        "aggregation": "first",
    },
    {
        # Scanned real submissions: verification_properties is entirely
        # absent on some forms, with visit_verification_outcome sitting at
        # the top level of `form` directly instead (confirmed on 2 of 9
        # forms that had any outcome at all). Both paths needed.
        "name": "visit_verification_outcome",
        "paths": [
            "form.verification_properties.visit_verification_outcome",
            "form.visit_verification_outcome",
        ],
        "aggregation": "first",
    },
    # Build 30+ document block: one document photo per visit, the FLW picks
    # which document it is (ANC card, immunization card, birth certificate,
    # other). Earlier builds had separate ANC-card / birth-certificate photos
    # in additional_visit_verification_block (the two fields above).
    {
        "name": "document_provided",
        "path": "form.documents_verification.document_provided_verification",
        "aggregation": "first",
    },
    {"name": "document_selection", "path": "form.documents_verification.document_selection", "aggregation": "first"},
    {
        "name": "document_other_specify",
        "path": "form.documents_verification.specify_the_other_document",
        "aggregation": "first",
    },
    {
        # The form's own photo outcome ('Pending' once a photo is taken),
        # whichever document was chosen; build 30+ paths first, then the
        # earlier builds' separate ANC-card / birth-certificate fields.
        "name": "document_photo_outcome",
        "paths": [
            "form.documents_verification.capture_anc_card_visit_verification",
            "form.documents_verification.capture_immunization_card_visit_verification",
            "form.documents_verification.capture_other_document_visit_verification",
            "form.documents_verification.capture_birth_certificate_visit_verification",
            "form.additional_visit_verification_block.capture_anc_card_visit_verification",
            "form.additional_visit_verification_block.capture_birth_certificate_visit_verification",
        ],
        "aggregation": "first",
    },
    {
        "name": "reg_date_equal_to_anc_date",
        "path": "form.show_verification_based_on_form_linking.reg_date_equal_to_anc_date",
        "aggregation": "first",
    },
    {
        "name": "hide_verification",
        "path": "form.show_verification_based_on_flw_home_gps.hide_verification",
        "aggregation": "first",
    },
    {
        "name": "gps_fail_category",
        "path": "form.gps_verification.location_check.gps_fail_category",
        "aggregation": "first",
    },
    {
        "name": "home_gps_within_range",
        "path": "form.gps_verification.location_check.home_gps_within_range",
        "aggregation": "first",
    },
    {
        "name": "flw_home_gps_within_range",
        "path": "form.gps_verification.location_check.flw_home_gps_within_range",
        "aggregation": "first",
    },
    {
        "name": "gps_far_reason",
        "path": "form.gps_verification.location_check.select_the_reason_for_location_mismatch_far_from_flw_home",
        "aggregation": "first",
    },
    {
        "name": "gps_near_reason",
        "path": (
            "form.gps_verification.location_check."
            "why_are_you_within_20_m_of_your_own_home_location_during_this_visit"
        ),
        "aggregation": "first",
    },
    {
        "name": "reported_app_gps_issue",
        "path": "form.calibration_properties.reported_app_gps_issue",
        "aggregation": "first",
    },
    {
        "name": "count_times_gps_failed",
        "path": "form.calibration_properties.count_times_gps_failed",
        "aggregation": "first",
        "transform": "int",
    },
    {"name": "calib_status", "path": "form.calibration_properties.calib_status", "aggregation": "first"},
]

_VISIT_FORM_NAMES = [
    "ANC Visit ",
    "Post delivery visit",
    "1 Week Visit",
    "1 Month Visit",
    "3 Month Visit",
    "6 Month Visit",
]

# form_name must match exactly what CommCare HQ's Application Structure API
# returns (get_form_xmlns does an exact string match against the form's name
# dict) -- including the trailing space on "ANC Visit ". form_lookback_days
# (see module docstring) is the UAT history cutoff -- a rolling window, not an
# absolute date, so it keeps moving forward on every load.
PROD_ANC_VISIT_SCHEMA = {
    "data_source": {
        "type": "cchq_forms",
        "form_name": "ANC Visit ",
        "app_id_source": "opportunity",
        "form_lookback_days": PROD_LOOKBACK_DAYS,
    },
    "grouping_key": "username",
    "terminal_stage": "visit_level",
    "fields": _VISIT_FIELDS,
}

PROD_POST_DELIVERY_VISIT_SCHEMA = {
    "data_source": {
        "type": "cchq_forms",
        "form_name": "Post delivery visit",
        "app_id_source": "opportunity",
        "form_lookback_days": PROD_LOOKBACK_DAYS,
    },
    "grouping_key": "username",
    "terminal_stage": "visit_level",
    "fields": _VISIT_FIELDS,
}

PROD_ONE_WEEK_VISIT_SCHEMA = {
    "data_source": {
        "type": "cchq_forms",
        "form_name": "1 Week Visit",
        "app_id_source": "opportunity",
        "form_lookback_days": PROD_LOOKBACK_DAYS,
    },
    "grouping_key": "username",
    "terminal_stage": "visit_level",
    "fields": _VISIT_FIELDS,
}

PROD_ONE_MONTH_VISIT_SCHEMA = {
    "data_source": {
        "type": "cchq_forms",
        "form_name": "1 Month Visit",
        "app_id_source": "opportunity",
        "form_lookback_days": PROD_LOOKBACK_DAYS,
    },
    "grouping_key": "username",
    "terminal_stage": "visit_level",
    "fields": _VISIT_FIELDS,
}

PROD_THREE_MONTH_VISIT_SCHEMA = {
    "data_source": {
        "type": "cchq_forms",
        "form_name": "3 Month Visit",
        "app_id_source": "opportunity",
        "form_lookback_days": PROD_LOOKBACK_DAYS,
    },
    "grouping_key": "username",
    "terminal_stage": "visit_level",
    "fields": _VISIT_FIELDS,
}

PROD_SIX_MONTH_VISIT_SCHEMA = {
    "data_source": {
        "type": "cchq_forms",
        "form_name": "6 Month Visit",
        "app_id_source": "opportunity",
        "form_lookback_days": PROD_LOOKBACK_DAYS,
    },
    "grouping_key": "username",
    "terminal_stage": "visit_level",
    "fields": _VISIT_FIELDS,
}

# ---------------------------------------------------------------------------
# Eligible-FLW pipeline (commcare-user cases, gate which FLWs' visits show)
# ---------------------------------------------------------------------------

PROD_ELIGIBLE_FLW_SCHEMA = {
    "data_source": {"type": "cchq_cases", "case_type": "commcare-user"},
    "grouping_key": "entity_id",
    "terminal_stage": "visit_level",
    "fields": [
        {"name": "visit_verification", "path": "case.properties.visit_verification", "aggregation": "first"},
    ],
}

# ---------------------------------------------------------------------------
# Mother-registration pipelines (mother cases): conduct_visit_now detects
# first visits conducted immediately at registration; home_gps is the GPS
# point captured at registration itself (form.gps_block.normalized_location
# on the Register Mother form, saved as the same-named case property) -- the
# "registration" point plotted on the GPS Map tab. registration_datetime is
# the case's own date_opened (CommCare Case API v2's built-in case-level
# attribute, NOT a custom case property -- same "case.<attr>" dot-notation
# as "case.properties.<prop>", just without the properties segment; see
# normalize_cchq_case_to_visit_dict in cchq_cases_fetcher.py), shown in the
# GPS Map tab's registration-point tooltip. registration_location_type is
# the Register Mother form's own "Where is the registration being
# conducted?" question (form.address_details.where_is_the_registration_being_conducted,
# saved as the same-named case property, same convention as conduct_visit_now
# and home_gps above) -- the registration-time analog of a visit's own
# where_is_the_visit_being_conducted, with a DIFFERENT value vocabulary
# (home / health_facility / others, vs. a visit's mothers_home / health_facility
# / other) -- confirmed via commcare_hq_mcp's get_form_questions.
#
# health_facility_gps is home_gps's sibling field on the SAME form: CommCare
# only populates home_gps when registration_location_type == 'home', and
# only populates health_facility_gps when it == 'health_facility' (confirmed
# via commcare_hq_mcp's get_form_questions -- both fields share the identical
# capture/calculate logic, gated on mutually exclusive `relevant` conditions).
# A mother registered at a facility therefore has NO home_gps at all -- her
# registration GPS lives in health_facility_gps instead. Without this field,
# the GPS Map tab plotted no registration point, and consequently no lines
# to any of her visits, for every facility-registered mother. Render code
# resolves the two into one registration point: home_gps || health_facility_gps
# (a mother only ever has one of the two populated). A mother registered at
# "others" still has no GPS captured for registration at all -- a genuine
# data gap, not something this pipeline can resolve.
#
# mother_reg_for_visit_verification is the mother-level half of the SAME
# eligibility gate CommCare's own verification_properties form group checks
# (its `relevant`: mother_reg_for_visit_verification = 'yes' AND
# commcare-user.visit_verification = 'yes' AND ...) -- set once at
# registration when a mother is randomized into the verification cohort.
# Render code uses it (replacing an earlier visit-level heuristic on
# where_is_the_visit_being_conducted, which could be coincidentally non-blank
# on a pre-cohort submission) as the dashboard's "is this visit part of the
# verification program" gate -- a mother registered before the feature
# existed, or not selected into the sample, never gets this set to 'yes'.
# ---------------------------------------------------------------------------

PROD_MOTHER_REGISTRATION_SCHEMA = {
    "data_source": {"type": "cchq_cases", "case_type": "mother"},
    "grouping_key": "entity_id",
    "terminal_stage": "visit_level",
    "fields": [
        {"name": "conduct_visit_now", "path": "case.properties.conduct_visit_now", "aggregation": "first"},
        {"name": "home_gps", "path": "case.properties.home_gps", "aggregation": "first"},
        {"name": "health_facility_gps", "path": "case.properties.health_facility_gps", "aggregation": "first"},
        {"name": "registration_datetime", "path": "case.date_opened", "aggregation": "first"},
        {
            "name": "registration_location_type",
            "path": "case.properties.where_is_the_registration_being_conducted",
            "aggregation": "first",
        },
        {
            "name": "mother_reg_for_visit_verification",
            "path": "case.properties.mother_reg_for_visit_verification",
            "aggregation": "first",
        },
    ],
}

# ---------------------------------------------------------------------------
# Photo audits, GPS calibration, limits, pay status and relearn tasks
# ---------------------------------------------------------------------------

# Human photo-review counts per audited visit, from Labs image audits of this
# opportunity; xform_id is matched to a visit's form_instance_id. Applied in
# the render code's applyPhotoAudit(): a decided audit changes a visit's Final
# verification outcome only when the form left it at Pending Audit.
PHOTO_AUDITS_SCHEMA = {
    "data_source": {"type": "labs_audits"},
    "grouping_key": "username",
    "terminal_stage": "visit_level",
    "fields": [
        {"name": "n_pass", "path": "audit.n_pass", "transform": "int", "aggregation": "sum"},
        {"name": "n_fail", "path": "audit.n_fail", "transform": "int", "aggregation": "sum"},
        {"name": "n_duplicate_fake", "path": "audit.n_duplicate_fake", "transform": "int", "aggregation": "sum"},
        {"name": "n_pending", "path": "audit.n_pending", "transform": "int", "aggregation": "sum"},
        {"name": "n_decided", "path": "audit.n_decided", "transform": "int", "aggregation": "sum"},
        {"name": "xform_id", "path": "audit.xform_id", "aggregation": "first"},
    ],
}

# The FLW Home GPS Recording form: each FLW's own home GPS point and the
# calibration round counters (blank on the initial capture).
FLW_CALIBRATION_SCHEMA = {
    "data_source": {"type": "cchq_forms", "form_name": "FLW Home GPS Recording", "app_id_source": "opportunity"},
    "grouping_key": "username",
    "terminal_stage": "visit_level",
    "fields": [
        {"name": "form_instance_id", "path": "form.meta.instanceID", "aggregation": "first"},
        {"name": "submitted_at", "path": "form.meta.timeEnd", "aggregation": "first"},
        {
            "name": "app_build_version",
            "path": "form.meta.app_build_version",
            "transform": "int",
            "aggregation": "first",
        },
        {
            "name": "at_own_home",
            "path": "form.gps_capture.confirm_that_you_are_at_your_own_home",
            "aggregation": "first",
        },
        {
            "name": "home_gps_point",
            "paths": ["form.gps_capture.normalized_location", "form.gps_properties.flw_home_gps_location"],
            "aggregation": "first",
        },
        {
            "name": "gps_accuracy_m",
            "path": "form.gps_capture.current_accuracy",
            "transform": "float",
            "aggregation": "first",
        },
        {"name": "round_number_optional", "path": "form.capture_count.round_number_optional", "aggregation": "first"},
        {"name": "round_number_required", "path": "form.capture_count.round_number_required", "aggregation": "first"},
        {
            "name": "total_location_captures",
            "path": "form.capture_count.count_of_total_location_captures",
            "aggregation": "first",
        },
    ],
}

# Visits that count toward each FLW's Connect visit limit (every status except
# over_limit): MBW visits are deliver unit 1707, bonus visits 1708.
FLW_VISITS_USED_SCHEMA = {
    "data_source": {"type": "connect_csv"},
    "grouping_key": "username",
    "linking_field": "flw",
    "terminal_stage": "entity",
    "filters": {"status": ["approved", "rejected", "pending", "duplicate"]},
    "fields": [
        {"name": "flw", "path": "username", "aggregation": "first"},
        {
            "name": "mbw_visits_used",
            "path": "deliver_unit_id",
            "aggregation": "count",
            "filter_path": "deliver_unit_id",
            "filter_value": "1707",
        },
        {
            "name": "bonus_visits_used",
            "path": "deliver_unit_id",
            "aggregation": "count",
            "filter_path": "deliver_unit_id",
            "filter_value": "1708",
        },
    ],
}

# Each FLW's own Connect visit limit for payment unit 994 (MBW visit) and 995
# (bonus). Shared with the MBW V1 semantic layer.
FLW_LIMITS_SCHEMA = {
    "data_source": {"type": "connect_export", "endpoint": "user_data"},
    "grouping_key": "username",
    "terminal_stage": "visit_level",
    "fields": [
        {"name": "flw_username", "path": "user_data.username", "aggregation": "first"},
        {
            "name": "limit_994",
            "path": "user_data.claim_limits[payment_unit=994].max_visits",
            "transform": "int",
            "aggregation": "first",
        },
        {
            "name": "limit_995",
            "path": "user_data.claim_limits[payment_unit=995].max_visits",
            "transform": "int",
            "aggregation": "first",
        },
    ],
}

# Each FLW's mother registration limit, from their commcare-user case.
FLW_REG_LIMITS_SCHEMA = {
    "data_source": {"type": "cchq_cases", "case_type": "commcare-user"},
    "grouping_key": "entity_id",
    "terminal_stage": "visit_level",
    "fields": [
        {"name": "flw_username", "path": "case.case_name", "aggregation": "first"},
        {"name": "reg_limit", "path": "case.properties.mother_reg_limit", "transform": "int", "aggregation": "first"},
        {"name": "reg_count", "path": "case.properties.count_reg_after_28_june", "aggregation": "first"},
        {"name": "reg_count_raw", "path": "properties.count_reg_after_28_june", "aggregation": "first"},
        {"name": "flw_owner_id", "path": "case.owner_id", "aggregation": "first"},
        {"name": "flw_hq_user_id", "path": "case.properties.hq_user_id", "aggregation": "first"},
    ],
}

# Mother cases' owner and registration date, to count each FLW's registrations
# on or after 28 June 2026 (count_reg_after_28_june does not reach Labs).
MOTHER_REGS_BY_FLW_SCHEMA = {
    "data_source": {"type": "cchq_cases", "case_type": "mother"},
    "grouping_key": "entity_id",
    "terminal_stage": "visit_level",
    "fields": [
        {"name": "mother_owner_id", "path": "case.owner_id", "aggregation": "first"},
        {"name": "mother_opened_by", "path": "case.opened_by", "aggregation": "first"},
        {"name": "registration_datetime", "path": "case.date_opened", "aggregation": "first"},
    ],
}

# Which Labs audit sessions each audited visit is in (Audit Queue tab).
AUDIT_SESSIONS_BY_VISIT_SCHEMA = {
    "data_source": {"type": "labs_audits"},
    "grouping_key": "username",
    "terminal_stage": "visit_level",
    "fields": [
        {"name": "xform_id", "path": "audit.xform_id", "aggregation": "first"},
        {"name": "session_ids", "path": "audit.session_ids", "aggregation": "first"},
        {"name": "audited_visit_date", "path": "visit_date", "aggregation": "first"},
        {"name": "n_images", "path": "audit.n_images", "transform": "int", "aggregation": "first"},
    ],
}

# The app's own Pay/Reject per verification visit, beside its Connect status.
PAY_STATUS_BY_VISIT_SCHEMA = {
    "data_source": {"type": "connect_csv"},
    "grouping_key": "username",
    "terminal_stage": "visit_level",
    "filters": {"app_pay_status": ["Pay", "Reject"]},
    "fields": [
        {"name": "xform_id", "path": "form.meta.instanceID", "aggregation": "first"},
        {"name": "app_pay_status", "path": "form.verification_properties.visit_pay_status", "aggregation": "first"},
    ],
}

# Tasks assigned to FLWs in Connect (GPS relearn, document photo relearn...).
RELEARN_TASKS_SCHEMA = {
    "data_source": {"type": "connect_export", "endpoint": "assigned_tasks"},
    "grouping_key": "assigned_task.id",
    "terminal_stage": "visit_level",
    "fields": [
        {"name": "username", "path": "assigned_task.username", "aggregation": "first"},
        {"name": "task_name", "path": "assigned_task.task_type_name", "aggregation": "first"},
        {"name": "status", "path": "assigned_task.status", "aggregation": "first"},
        {"name": "due_date", "path": "assigned_task.due_date", "aggregation": "first"},
        {"name": "date_created", "path": "assigned_task.date_created", "aggregation": "first"},
        {"name": "completed_at", "path": "assigned_task.completed_at", "aggregation": "first"},
    ],
}

# Alias names are read directly by RENDER_CODE (VISIT_PIPELINE_ALIASES and the
# eligible_flws_prod pair) to merge the six visit pipelines and the
# FLW-eligibility gate -- keep them in sync. Aliases keep their historical
# "_prod" suffix even though production is now the only domain, to avoid
# touching every reference to them across the render code and the live
# pipeline records for a purely cosmetic rename.
PIPELINE_SCHEMAS = [
    {
        "alias": "visits_prod_anc_visit",
        "name": "MBW Visit Verification — ANC Visit (production)",
        "description": f"ANC Visit form submissions from opp 765's production app, last {PROD_LOOKBACK_DAYS} days.",
        "schema": PROD_ANC_VISIT_SCHEMA,
    },
    {
        "alias": "visits_prod_post_delivery_visit",
        "name": "MBW Visit Verification — Post delivery visit (production)",
        "description": (
            f"Post delivery visit form submissions from opp 765's production app, last {PROD_LOOKBACK_DAYS} days."
        ),
        "schema": PROD_POST_DELIVERY_VISIT_SCHEMA,
    },
    {
        "alias": "visits_prod_1_week_visit",
        "name": "MBW Visit Verification — 1 Week Visit (production)",
        "description": f"1 Week Visit form submissions from opp 765's production app, last {PROD_LOOKBACK_DAYS} days.",
        "schema": PROD_ONE_WEEK_VISIT_SCHEMA,
    },
    {
        "alias": "visits_prod_1_month_visit",
        "name": "MBW Visit Verification — 1 Month Visit (production)",
        "description": (
            f"1 Month Visit form submissions from opp 765's production app, last {PROD_LOOKBACK_DAYS} days."
        ),
        "schema": PROD_ONE_MONTH_VISIT_SCHEMA,
    },
    {
        "alias": "visits_prod_3_month_visit",
        "name": "MBW Visit Verification — 3 Month Visit (production)",
        "description": (
            f"3 Month Visit form submissions from opp 765's production app, last {PROD_LOOKBACK_DAYS} days."
        ),
        "schema": PROD_THREE_MONTH_VISIT_SCHEMA,
    },
    {
        "alias": "visits_prod_6_month_visit",
        "name": "MBW Visit Verification — 6 Month Visit (production)",
        "description": (
            f"6 Month Visit form submissions from opp 765's production app, last {PROD_LOOKBACK_DAYS} days."
        ),
        "schema": PROD_SIX_MONTH_VISIT_SCHEMA,
    },
    {
        "alias": "eligible_flws_prod",
        "name": "MBW Visit Verification — Eligible FLWs (production)",
        "description": "commcare-user cases with the visit_verification property (opp 765's production domain).",
        "schema": PROD_ELIGIBLE_FLW_SCHEMA,
    },
    {
        "alias": "mother_registration_prod",
        "name": "MBW Visit Verification — Mother Registration (production)",
        "description": (
            "Mother cases with the conduct_visit_now registration-time property, home_gps/"
            "health_facility_gps registration GPS points, registration_datetime, "
            "registration_location_type, and mother_reg_for_visit_verification (opp 765's "
            "production domain) -- used to detect first visits that happened immediately at "
            "registration, to plot the registration point (with its timestamp and location) on "
            "the GPS Map tab, and to gate which visits count as verification-program-eligible. "
            "Not lookback-limited -- registration happens once, so there is no recent window to apply."
        ),
        "schema": PROD_MOTHER_REGISTRATION_SCHEMA,
    },
    {
        "alias": "photo_audits_prod",
        "name": "MBW Visit Verification — Photo audit results (production)",
        "description": "One row per audited visit with its human photo-review counts and CommCare form id.",
        "schema": PHOTO_AUDITS_SCHEMA,
    },
    {
        "alias": "flw_calibration_prod",
        "name": "MBW Visit Verification — FLW home GPS calibration (production)",
        "description": "FLW Home GPS Recording submissions: each FLW's home GPS point, accuracy, calibration rounds.",
        "schema": FLW_CALIBRATION_SCHEMA,
    },
    {
        "alias": "flw_visits_used",
        "name": "MBW Visit Verification — FLW visits used (Connect)",
        "description": "One row per FLW: MBW and bonus visits that count toward the Connect visit limit.",
        "schema": FLW_VISITS_USED_SCHEMA,
    },
    {
        "alias": "flw_limits",
        "name": "MBW V1 FLW visit limits (Connect)",
        "description": "One row per FLW with their Connect visit limits for payment units 994 (MBW) and 995 (bonus).",
        "schema": FLW_LIMITS_SCHEMA,
    },
    {
        "alias": "flw_reg_limits",
        "name": "MBW Visit Verification — FLW registration limits (HQ)",
        "description": "One row per FLW from HQ commcare-user cases: mother registration limit and count.",
        "schema": FLW_REG_LIMITS_SCHEMA,
    },
    {
        "alias": "mother_regs_by_flw",
        "name": "MBW Visit Verification — mother registrations by FLW (HQ)",
        "description": "Mother cases with owner and registration date, to count each FLW's registrations.",
        "schema": MOTHER_REGS_BY_FLW_SCHEMA,
    },
    {
        "alias": "audit_sessions_by_visit",
        "name": "MBW Visit Verification — audited visits with audit IDs",
        "description": "One row per audited visit: the audit sessions it is in and its visit date (Audit Queue tab).",
        "schema": AUDIT_SESSIONS_BY_VISIT_SCHEMA,
    },
    {
        "alias": "pay_status_by_visit",
        "name": "MBW Visit Verification — app pay status vs Connect status",
        "description": "One row per verification visit: the app's Pay/Reject beside the visit's Connect status.",
        "schema": PAY_STATUS_BY_VISIT_SCHEMA,
    },
    {
        "alias": "relearn_tasks",
        "name": "MBW Connect assigned tasks (relearn)",
        "description": "One row per task assigned to an FLW in Connect (GPS relearn, document photo relearn, OCS).",
        "schema": RELEARN_TASKS_SCHEMA,
    },
]

# ---------------------------------------------------------------------------
# Definition
# ---------------------------------------------------------------------------

DEFINITION = {
    "name": "MBW Visit Verification",
    "description": (
        "Single-table audit of GPS, QR, signature, ANC-card, and mother-questions "
        "verification outcomes per visit, for FLWs flagged for visit verification. "
        "Reads from opp 765's own production app — see module docstring."
    ),
    "version": 1,
    "templateType": "mbw_visit_verification",
    "statuses": [
        {"id": "active", "label": "Active", "color": "blue"},
    ],
    "config": {
        # Both the visit pipelines (cchq_forms) and the eligible-FLW pipelines
        # (cchq_cases) require the user's CommCare HQ OAuth session.
        "auth_requires": ["connect", "commcare_hq"],
        "showSummaryCards": False,
        "showFilters": True,
        # The render code runs in the sandboxed frame (workflow/sandbox.py),
        # as the live workflow does.
        "sandbox": True,
    },
    "pipeline_sources": [],
}

RENDER_CODE = (Path(__file__).parent / "mbw_visit_verification_render.js").read_text(encoding="utf-8")

TEMPLATE = {
    "key": "mbw_visit_verification",
    "name": "MBW Visit Verification",
    "description": "Single-table visit-verification audit (GPS/QR/signature/ANC-card/birth-certificate/mother-questions outcomes).",
    "icon": "fa-table",
    "color": "purple",
    "definition": DEFINITION,
    "render_code": RENDER_CODE,
    "pipeline_schemas": PIPELINE_SCHEMAS,
}
