"""Translate the wizard's image_audits payload into the audit pipeline's
internal related_fields rules plus a question_id -> reviewer list map.

image_audits (from the creation wizard):
    [{"image_path": "form/scale_photo",
      "reviewers": [{"agent_id": "scale_validation",
                     "config": {"comparison_field": "form/child_weight", "label": "Weight Reading"},
                     "auto_apply_actions": ["pass_matched", "fail_unmatched"]}]}]

    An image path may carry more than one reviewer (e.g. MUAC OverZoom +
    MUAC Match both reviewing the same photo, independently) — each entry in
    "reviewers" becomes its own entry in the ai_reviewers list for that path.
    config.label names the review UI's related-fields display for
    comparison_field; omitting it falls back to the raw field path.

context_fields (slim agent-less display):
    [{"image_path": "form/scale_photo", "field_path": "form/child_id", "label": "Child ID"}]

    An optional "keep_before_last" (a separator such as " - ") shows only the
    text before the separator's last occurrence, e.g. "Amina Bello - 0803..."
    shows as "Amina Bello". Values without the separator show unchanged.

related_fields rules consumed by AuditDataAccess:
    {image_path, field_path, label, filter_by_image, filter_by_field}

ai_reviewers map consumed by tasks._run_ai_review_on_sessions:
    {question_id: [{"agent_id": str, "auto_apply_actions": list | None,
                     "comparison_field": str | None}, ...]}

    comparison_field is carried through per-reviewer (not just used to build a
    related_fields rule) so that when two reviewers share an image path, each
    pulls its OWN reading from tasks._reading_for — rather than every reviewer
    on that path sharing whichever related field happened to have a value first.
"""

# The typed weight on the KMC follow-up form ("Record Visit Details"). Workflow pages send
# this one field for every weight photo, and each workflow keeps its own copy of the page
# code, so the correction for other forms is made here, where every run passes.
KMC_VISIT_WEIGHT_FIELD = "child_weight_visit"

# Weight photos on the KMC registration form -> the typed weight on that same form. The
# follow-up field is never on a registration form, so comparing against it skips every photo.
# A bare name is searched for anywhere in the form, which covers the app versions that nest
# it differently (see the enrollment_weight_g paths in kmc_programme_metrics.py).
KMC_REGISTRATION_WEIGHT_FIELDS = {
    "child_details/upload_weight_image": "child_weight_reg",
}

# Photos of a paper birth record, not of a scale. A scale reader has nothing to read there,
# and with "fail unmatched" switched on it would fail a good photo.
DOCUMENT_IMAGE_PATHS = {
    "child_details/birth_weight_group/birth_weight_document_image",
}
SCALE_READER_AGENT_IDS = {"scale_validation", "scale_dial_read"}


def _reading_field_for(image_path: str, comparison_field: str | None) -> str | None:
    """The field holding the typed reading for this photo.

    Only the follow-up default is replaced: any other field was chosen on purpose.
    """
    if comparison_field == KMC_VISIT_WEIGHT_FIELD:
        return KMC_REGISTRATION_WEIGHT_FIELDS.get(image_path, comparison_field)
    return comparison_field


def _filter_rule(image_path: str) -> dict:
    return {
        "image_path": image_path,
        "field_path": "",
        "label": "",
        "filter_by_image": True,
        "filter_by_field": False,
    }


def _value_rule(image_path: str, field_path: str, label: str = "", keep_before_last: str = "") -> dict:
    rule = {
        "image_path": image_path,
        "field_path": field_path,
        "label": label,
        "filter_by_image": False,
        "filter_by_field": False,
    }
    if keep_before_last:
        rule["keep_before_last"] = keep_before_last
    return rule


def build_review_config(
    image_audits: list[dict] | None,
    context_fields: list[dict] | None = None,
) -> tuple[list[dict], dict[str, list[dict]]]:
    """Return (related_fields, ai_reviewers) for the given wizard payload."""
    related_fields: list[dict] = []
    ai_reviewers: dict[str, list[dict]] = {}

    for entry in image_audits or []:
        image_path = (entry or {}).get("image_path")
        if not image_path:
            continue

        # Selecting an image type scopes the audit to visits that have it.
        related_fields.append(_filter_rule(image_path))

        for reviewer in entry.get("reviewers") or []:
            if not reviewer or not reviewer.get("agent_id"):
                continue
            if image_path in DOCUMENT_IMAGE_PATHS and reviewer["agent_id"] in SCALE_READER_AGENT_IDS:
                continue

            # A form_field config value (e.g. the scale agent's comparison_field) becomes
            # the reading rule that supplies form_data["reading"] to the agent, AND is
            # carried on the spec itself so this specific reviewer can find its own
            # value later even when another reviewer on the same path has a different
            # (or no) comparison_field — see the docstring above.
            config = reviewer.get("config") or {}
            comparison_field = _reading_field_for(image_path, config.get("comparison_field"))

            ai_reviewers.setdefault(image_path, []).append(
                {
                    "agent_id": reviewer["agent_id"],
                    "auto_apply_actions": reviewer.get("auto_apply_actions"),
                    "comparison_field": comparison_field,
                }
            )

            if comparison_field:
                related_fields.append(_value_rule(image_path, comparison_field, config.get("label", "")))

    for cf in context_fields or []:
        image_path = (cf or {}).get("image_path")
        field_path = (cf or {}).get("field_path")
        if image_path and field_path:
            keep = cf.get("keep_before_last")
            related_fields.append(
                _value_rule(
                    image_path,
                    field_path,
                    cf.get("label", ""),
                    keep if isinstance(keep, str) else "",
                )
            )

    return related_fields, ai_reviewers
