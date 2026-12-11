"""Named demo cases are hand-edited onto generated visits, all or nothing."""

import pytest

from connect_labs.labs.synthetic.image_server import SyntheticImageServer
from connect_labs.labs.synthetic.visit_patch import VisitPatchError, apply_visit_patches


def _visits():
    return [
        {
            "id": 11,
            "entity_id": "c1",
            "entity_name": "Beneficiary 1",
            "images": [],
            "form_json": {"form": {"a": {"n": 1}}},
        },
        {"id": 12, "entity_id": "c1", "entity_name": "Beneficiary 1", "images": [], "form_json": {"form": {}}},
        {"id": 13, "entity_id": "c2", "entity_name": "Beneficiary 2", "images": [], "form_json": {"form": {}}},
    ]


def test_sets_fields_photos_and_names():
    visits = _visits()
    out = apply_visit_patches(
        visits,
        [
            {
                "visit_id": "11",
                "fields": {"form.a.n": 14},
                "photos": [{"blob_id": "synth-rutf-full-014", "question": "form.a.sachets_photo"}],
            }
        ],
        entity_names={"c1": "Amina"},
        is_photo=SyntheticImageServer.is_synthetic_blob,
    )
    v = visits[0]
    assert v["form_json"]["form"]["a"] == {"n": 14, "sachets_photo": "synth-rutf-full-014.jpg"}
    # The pairing audit/case cards follow: the image's name is the question's value.
    assert v["images"] == [{"blob_id": "synth-rutf-full-014", "name": "synth-rutf-full-014.jpg"}]
    assert [x["entity_name"] for x in visits] == ["Amina", "Amina", "Beneficiary 2"]
    assert out == {"visits_patched": 1, "fields_set": 1, "photos_set": 1, "visits_renamed": 2}


@pytest.mark.parametrize(
    "patch",
    [
        {"visit_id": "99"},
        {"visit_id": "11", "fields": {"status": "approved"}},
        {"visit_id": "11", "photos": [{"blob_id": "real-blob-123", "question": "form.x"}]},
        {"visit_id": "11", "photos": [{"blob_id": "synth-rutf-full-014", "question": "images"}]},
    ],
)
def test_a_bad_patch_changes_nothing(patch):
    visits = _visits()
    before = repr(visits)
    with pytest.raises(VisitPatchError):
        apply_visit_patches(
            visits,
            [{"visit_id": "12", "fields": {"form.z": 1}}, patch],
            is_photo=SyntheticImageServer.is_synthetic_blob,
        )
    assert repr(visits) == before


def test_unknown_case_is_refused():
    with pytest.raises(VisitPatchError, match="no such case"):
        apply_visit_patches(_visits(), [], entity_names={"nope": "X"}, is_photo=lambda b: True)


@pytest.mark.parametrize(
    "blob,filename",
    [
        ("synth-rutf-full-014", "rutf-full_014.jpg"),
        ("synth-rutf-empty-009", "rutf-empty_009.jpg"),
        ("synth-rutf-scale-072", "rutf-scale_072.jpg"),
        ("synth-rutf-scale-1015", "rutf-scale_1015.jpg"),
        ("synth-rutf-muac-115", "rutf-muac_115.jpg"),
    ],
)
def test_rutf_demo_photos_resolve_to_their_stock_files(blob, filename):
    assert SyntheticImageServer._stock_filename(blob) == filename


def test_visit_date_moves_the_timestamps_with_it():
    visits = [
        {
            "id": 1,
            "entity_id": "c",
            "visit_date": "2026-11-12",
            "date_created": "2026-11-12T13:00:00",
            "review_created_on": "2026-11-12T14:30:00+00:00",
            "form_json": {},
        }
    ]
    apply_visit_patches(visits, [{"visit_id": 1, "visit_date": "2026-11-19"}], is_photo=lambda b: True)
    assert visits[0]["visit_date"] == "2026-11-19"
    assert visits[0]["date_created"] == "2026-11-19T13:00:00"
    assert visits[0]["review_created_on"] == "2026-11-19T14:30:00+00:00"
    with pytest.raises(VisitPatchError):
        apply_visit_patches(visits, [{"visit_id": 1, "visit_date": "19 Nov"}], is_photo=lambda b: True)
