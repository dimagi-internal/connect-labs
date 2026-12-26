"""org_list takes a search word: the whole list is hundreds of rows, more than an agent's one answer may hold."""

import pytest

from connect_labs.labs.models import LabsOrg
from connect_labs.supply_chain.operations import call_operation


class _Access:
    def list_orgs(self):
        return [
            LabsOrg(id=1, slug="northern-health", name="Northern Health Trust", short_name="NHT"),
            LabsOrg(id=2, slug="river-clinics", name="River Clinics", aliases=["old-river-name"]),
            LabsOrg(id=3, slug="hill-supplies", name="Hill Supplies"),
        ]


def _ids(**kwargs):
    return [o["id"] for o in call_operation("org_list", _Access(), kwargs)]


@pytest.mark.parametrize(
    ("search", "expected"),
    [
        ("northern health", [1]),
        ("nht", [1]),
        ("HILL-SUPP", [3]),
        ("old-river", [2]),
        ("  river ", [2]),
        ("nobody", []),
    ],
)
def test_search_matches_name_short_name_slug_and_alias(search, expected):
    assert _ids(search=search) == expected


@pytest.mark.parametrize("kwargs", [{}, {"search": ""}])
def test_without_a_search_word_every_organisation_is_listed(kwargs):
    assert _ids(**kwargs) == [1, 2, 3]
