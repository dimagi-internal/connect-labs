"""Tests for build_review_config (image_audits -> related_fields + ai_reviewers)."""

from connect_labs.audit.ai_review_config import build_review_config


def test_scale_reviewer_produces_filter_rule_reading_rule_and_map():
    image_audits = [
        {
            "image_path": "form/scale_photo",
            "reviewers": [
                {
                    "agent_id": "scale_validation",
                    "config": {"comparison_field": "form/child_weight"},
                    "auto_apply_actions": ["pass_matched", "fail_unmatched"],
                }
            ],
        }
    ]
    related_fields, ai_reviewers = build_review_config(image_audits)

    # One filter rule (scope to visits with the image) + one reading rule (comparison field)
    assert {
        "image_path": "form/scale_photo",
        "field_path": "",
        "label": "",
        "filter_by_image": True,
        "filter_by_field": False,
    } in related_fields
    assert {
        "image_path": "form/scale_photo",
        "field_path": "form/child_weight",
        "label": "",
        "filter_by_image": False,
        "filter_by_field": False,
    } in related_fields

    assert ai_reviewers == {
        "form/scale_photo": [
            {
                "agent_id": "scale_validation",
                "auto_apply_actions": ["pass_matched", "fail_unmatched"],
                "comparison_field": "form/child_weight",
            }
        ]
    }


def test_image_only_agent_has_no_reading_rule():
    image_audits = [
        {
            "image_path": "form/muac_photo",
            "reviewers": [{"agent_id": "muac_overzoom", "config": {}, "auto_apply_actions": ["fail_overzoomed"]}],
        }
    ]
    related_fields, ai_reviewers = build_review_config(image_audits)
    # Only the filter rule — no reading rule because there's no comparison_field
    assert related_fields == [
        {
            "image_path": "form/muac_photo",
            "field_path": "",
            "label": "",
            "filter_by_image": True,
            "filter_by_field": False,
        }
    ]
    assert ai_reviewers["form/muac_photo"][0]["agent_id"] == "muac_overzoom"
    assert ai_reviewers["form/muac_photo"][0]["comparison_field"] is None


def test_multiple_reviewers_on_one_image_path_each_get_their_own_entry():
    """Two independent reviewers (e.g. MUAC OverZoom + MUAC Match) can both
    watch the same image path — each keeps its own auto_apply_actions and,
    if configured, its own reading rule."""
    image_audits = [
        {
            "image_path": "form/muac_photo",
            "reviewers": [
                {"agent_id": "muac_overzoom", "config": {}, "auto_apply_actions": ["fail_overzoomed"]},
                {
                    "agent_id": "muac_match",
                    "config": {"comparison_field": "form/muac_reading"},
                    "auto_apply_actions": ["fail_unmatched"],
                },
            ],
        }
    ]
    related_fields, ai_reviewers = build_review_config(image_audits)

    assert ai_reviewers["form/muac_photo"] == [
        {"agent_id": "muac_overzoom", "auto_apply_actions": ["fail_overzoomed"], "comparison_field": None},
        {
            "agent_id": "muac_match",
            "auto_apply_actions": ["fail_unmatched"],
            "comparison_field": "form/muac_reading",
        },
    ]
    # Only muac_match has a comparison_field, so only one reading rule is added
    assert {
        "image_path": "form/muac_photo",
        "field_path": "form/muac_reading",
        "label": "",
        "filter_by_image": False,
        "filter_by_field": False,
    } in related_fields


def test_type_with_no_reviewer_filters_but_no_map_entry():
    related_fields, ai_reviewers = build_review_config([{"image_path": "form/consent", "reviewers": []}])
    assert related_fields == [
        {
            "image_path": "form/consent",
            "field_path": "",
            "label": "",
            "filter_by_image": True,
            "filter_by_field": False,
        }
    ]
    assert ai_reviewers == {}


def test_context_fields_become_display_rules():
    related_fields, ai_reviewers = build_review_config(
        [],
        context_fields=[{"image_path": "form/scale_photo", "field_path": "form/child_id", "label": "Child ID"}],
    )
    assert related_fields == [
        {
            "image_path": "form/scale_photo",
            "field_path": "form/child_id",
            "label": "Child ID",
            "filter_by_image": False,
            "filter_by_field": False,
        }
    ]
    assert ai_reviewers == {}


def test_blank_image_path_is_ignored():
    related_fields, ai_reviewers = build_review_config([{"image_path": "", "reviewers": []}])
    assert related_fields == []
    assert ai_reviewers == {}


def test_context_field_keep_before_last_is_carried_onto_the_rule():
    related_fields, _ = build_review_config(
        [{"image_path": "doc_photo", "reviewers": []}],
        context_fields=[
            {"image_path": "doc_photo", "field_path": "entity_name", "label": "Mother", "keep_before_last": " - "},
            {"image_path": "doc_photo", "field_path": "display_baby_name", "label": "Baby"},
        ],
    )
    by_path = {r["field_path"]: r for r in related_fields if r["field_path"]}
    assert by_path["entity_name"]["keep_before_last"] == " - "
    assert "keep_before_last" not in by_path["display_baby_name"]


def test_context_field_keep_before_last_ignores_a_non_string():
    related_fields, _ = build_review_config(
        [{"image_path": "doc_photo", "reviewers": []}],
        context_fields=[{"image_path": "doc_photo", "field_path": "entity_name", "keep_before_last": 3}],
    )
    assert all("keep_before_last" not in r for r in related_fields)


REGISTRATION_WEIGHT = "child_details/upload_weight_image"
BIRTH_DOCUMENT = "child_details/birth_weight_group/birth_weight_document_image"
VISIT_WEIGHT = "anthropometric/upload_weight_image"


def _weight_audit(image_path, field="child_weight_visit", agent_id="scale_validation"):
    return {
        "image_path": image_path,
        "reviewers": [
            {
                "agent_id": agent_id,
                "config": {"comparison_field": field, "label": "Scale Weight Reading"},
                "auto_apply_actions": ["fail_unmatched"],
            }
        ],
    }


def test_registration_weight_photo_is_compared_with_the_registration_weight():
    related_fields, ai_reviewers = build_review_config([_weight_audit(REGISTRATION_WEIGHT)])

    assert ai_reviewers[REGISTRATION_WEIGHT][0]["comparison_field"] == "child_weight_reg"
    # The value extracted onto the image must be the same field the reviewer looks for.
    assert [r["field_path"] for r in related_fields if r["field_path"]] == ["child_weight_reg"]


def test_registration_weight_is_found_where_the_form_nests_it():
    from connect_labs.audit.data_access import AuditDataAccess

    related_fields, _ = build_review_config([_weight_audit(REGISTRATION_WEIGHT)])
    path = next(r["field_path"] for r in related_fields if r["field_path"])

    nested = {"child_details": {"birth_weight_reg": {"child_weight_reg": "1535"}}}
    flat = {"child_details": {"child_weight_reg": "1540"}}
    assert AuditDataAccess._extract_field_value(nested, path) == "1535"
    assert AuditDataAccess._extract_field_value(flat, path) == "1540"


def test_follow_up_weight_and_a_chosen_field_are_left_alone():
    _, reviewers = build_review_config(
        [_weight_audit(VISIT_WEIGHT), _weight_audit(REGISTRATION_WEIGHT, field="child_details/my_weight")]
    )
    assert reviewers[VISIT_WEIGHT][0]["comparison_field"] == "child_weight_visit"
    assert reviewers[REGISTRATION_WEIGHT][0]["comparison_field"] == "child_details/my_weight"


def test_scale_reader_does_not_run_on_a_birth_document_photo():
    for agent_id in ("scale_validation", "scale_dial_read"):
        related_fields, reviewers = build_review_config([_weight_audit(BIRTH_DOCUMENT, agent_id=agent_id)])
        assert reviewers == {}
        # The photo is still in the audit, for a person to review.
        assert [r["image_path"] for r in related_fields if r["filter_by_image"]] == [BIRTH_DOCUMENT]
