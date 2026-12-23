"""Turning a directory name into a stable organisation row.

The importer runs daily. If a name produced a different slug on the second run,
every organisation would be duplicated, so determinism here is not a nicety.
"""

import pytest

from connect_labs.labs.models import LabsOrg
from connect_labs.labs.org_merge import merge_orgs
from connect_labs.marketplace.identity import ensure_org, find_org, slug_for
from connect_labs.marketplace.models import OrgProfile
from connect_labs.supply_chain.identity import find_or_mint_supplier_org


class TestSlugFor:
    def test_is_deterministic(self):
        assert slug_for("Harbourside Health Initiative") == slug_for("Harbourside Health Initiative")

    def test_is_stable_across_incidental_differences(self):
        """Whitespace and case drift in a hand-maintained sheet must not fork a row."""
        assert slug_for("  Harbourside Health Initiative ") == slug_for("Harbourside Health Initiative")
        assert slug_for("HARBOURSIDE HEALTH INITIATIVE") == slug_for("Harbourside Health Initiative")

    def test_strips_accents_and_punctuation(self):
        assert slug_for("Santé Générale (SG)") == "sante-generale-sg"

    def test_distinct_names_get_distinct_slugs(self):
        assert slug_for("Fenwick Trust") != slug_for("Fenwick Trust International")

    def test_falls_back_when_a_name_has_no_usable_characters(self):
        """A row whose name is punctuation still needs a handle rather than ''."""
        assert slug_for("!!!").startswith("org-")

    def test_is_truncated_to_fit_the_column(self):
        assert len(slug_for("Organisation " * 40)) <= 120


@pytest.mark.django_db
class TestEnsureOrg:
    def test_creates_once_and_returns_the_same_row(self):
        first = ensure_org("Harbourside Health Initiative", short_name="HHI", country="NG")
        second = ensure_org("Harbourside Health Initiative")
        assert first.pk == second.pk
        assert LabsOrg.objects.count() == 1

    def test_updates_identity_fields_it_is_given(self):
        ensure_org("Harbourside Health Initiative")
        org = ensure_org("Harbourside Health Initiative", short_name="HHI", country="NG")
        assert org.short_name == "HHI"
        assert org.country == "NG"

    def test_does_not_blank_a_known_value_with_an_empty_one(self):
        """A sheet cell someone cleared must not wipe a value another source set."""
        ensure_org("Harbourside Health Initiative", short_name="HHI")
        org = ensure_org("Harbourside Health Initiative", short_name="")
        assert org.short_name == "HHI"

    def test_two_names_colliding_on_a_slug_do_not_merge(self):
        """Merging two organisations on the strength of a truncated string would
        fold two histories together. Distinct names stay distinct rows."""
        long_a = "Organisation " * 12 + "Alpha"
        long_b = "Organisation " * 12 + "Beta"
        a, b = ensure_org(long_a), ensure_org(long_b)
        assert a.pk != b.pk
        assert a.slug != b.slug


@pytest.mark.django_db
class TestOneNameInTwoCountries:
    def test_a_namesake_based_elsewhere_is_its_own_record(self):
        ghana = ensure_org("Fenwick Trust", country="GH")
        togo = ensure_org("Fenwick Trust", country="TG")
        assert ghana.pk != togo.pk
        assert (togo.slug, togo.name, togo.country) == ("fenwick-trust-togo", "Fenwick Trust (Togo)", "TG")

    def test_the_same_rows_find_the_same_records_in_any_order(self):
        first = {c: ensure_org("Fenwick Trust", country=c).pk for c in ("GH", "TG", "BJ")}
        for order in (("BJ", "GH", "TG"), ("TG", "BJ", "GH")):
            assert {c: ensure_org("Fenwick Trust", country=c).pk for c in order} == first
        assert LabsOrg.objects.filter(name__startswith="Fenwick Trust").count() == 3

    @pytest.mark.parametrize("known, given", [("", "TG"), ("GH", ""), ("GH", "nowhere"), ("GH", "Ghana")])
    def test_an_unknown_or_equal_country_never_splits(self, known, given):
        org = LabsOrg.objects.create(slug="fenwick-trust", name="Fenwick Trust", country=known)
        assert find_org("Fenwick Trust", country=given) == org

    def test_a_corrected_country_still_finds_the_record_its_row_made(self):
        ensure_org("Fenwick Trust", country="GH")
        togo = ensure_org("Fenwick Trust", country="TG")
        LabsOrg.objects.filter(pk=togo.pk).update(country="BJ")
        again = ensure_org("Fenwick Trust", country="TG")
        assert (again.pk, again.country) == (togo.pk, "BJ")

    def test_the_head_office_counts_and_where_it_works_does_not(self):
        org = LabsOrg.objects.create(slug="fenwick-trust", name="Fenwick Trust")
        profile = OrgProfile.objects.create(
            org=org, countries=["Ghana", "Togo"], country_iso3="GHA", location_precision="country"
        )
        assert find_org("Fenwick Trust", country="BJ") == org  # a country's centre is not a head office
        profile.location_precision = "city"
        profile.save()
        assert find_org("Fenwick Trust", country="GH") == org
        assert find_org("Fenwick Trust", country="TG") == org  # as likely its office there
        assert find_org("Fenwick Trust", country="BJ") is None

    def test_two_merged_by_a_person_stay_one(self):
        ghana = ensure_org("Fenwick Trust", country="GH")
        togo = ensure_org("Fenwick Trust", country="TG")
        merge_orgs(keep_id=ghana.pk, merge_id=togo.pk)
        again = ensure_org("Fenwick Trust", country="TG")
        assert (again.pk, again.name) == (ghana.pk, "Fenwick Trust")

    def test_a_supplier_based_elsewhere_is_not_its_namesake(self):
        ghana = find_or_mint_supplier_org("Fenwick Trust", country="GH")
        togo = find_or_mint_supplier_org("Fenwick Trust", country="TG")
        assert ghana.pk != togo.pk
        assert find_or_mint_supplier_org("Fenwick Trust", country="TG") == togo
        assert find_or_mint_supplier_org("Fenwick Trust") == ghana
