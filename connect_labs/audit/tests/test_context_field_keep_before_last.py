"""A context field's keep_before_last shows only the text before the
separator's last occurrence (e.g. a mother's name without her phone number)."""

from connect_labs.audit.data_access import AuditCriteria, AuditDataAccess


def _images_for(form, rules):
    access = AuditDataAccess.__new__(AuditDataAccess)  # no Connect/OAuth needed
    visit_images = {"1": [{"question_id": "doc_photo"}]}
    visits = [{"id": 1, "form_json": {"form": form}}]
    return access._add_related_fields_to_images(visit_images, visits, rules)["1"][0]["related_fields"]


def _rule(field_path, label, keep=None):
    rule = {"image_path": "doc_photo", "field_path": field_path, "label": label}
    if keep is not None:
        rule["keep_before_last"] = keep
    return rule


def test_keeps_the_name_and_drops_the_phone():
    form = {"visit_completion": {"mbw_visit": {"deliver": {"entity_name": "Amina Bello - 08031234567"}}}}
    fields = _images_for(form, [_rule("entity_name", "Mother", " - ")])
    assert fields == [{"path": "entity_name", "label": "Mother", "value": "Amina Bello"}]


def test_splits_on_the_last_separator_only():
    form = {"entity_name": "Amina Bello - Musa - 0803"}
    assert _images_for(form, [_rule("entity_name", "Mother", " - ")])[0]["value"] == "Amina Bello - Musa"


def test_value_without_the_separator_is_unchanged():
    form = {"entity_name": "Amina Bello"}
    assert _images_for(form, [_rule("entity_name", "Mother", " - ")])[0]["value"] == "Amina Bello"


def test_rule_without_the_option_is_unchanged():
    form = {"display_baby_name": "Baby Bello", "entity_name": "Amina Bello - 0803"}
    fields = _images_for(form, [_rule("display_baby_name", "Baby"), _rule("entity_name", "Mother")])
    assert [f["value"] for f in fields] == ["Baby Bello", "Amina Bello - 0803"]


def test_criteria_from_dict_keeps_the_option():
    criteria = AuditCriteria.from_dict(
        {"related_fields": [_rule("entity_name", "Mother", " - "), _rule("display_baby_name", "Baby")]}
    )
    assert criteria.related_fields[0]["keep_before_last"] == " - "
    assert "keep_before_last" not in criteria.related_fields[1]
