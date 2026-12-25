"""Program tags: Connect's vocabulary, not one this app invented.

All data invented.
"""

import pytest
from canopy_sdk.testing.built_once import built_once
from django.urls import reverse

from connect_labs.marketplace import programs, queries
from connect_labs.marketplace.testing import make_partner
from connect_labs.solicitations.local_models import Solicitation, SolicitationResponse
from connect_labs.supply_chain.runner import dimagi_org


class TestTheVocabulary:
    def test_a_known_slug_reads_as_connects_name_for_it(self):
        assert programs.label("kmc") == "Kangaroo Mother Care"
        assert programs.label("chc") == "Child Health Campaign"

    def test_an_unknown_slug_stays_visibly_a_code(self):
        """Pulse's rule, inherited deliberately: an invented label does not look
        uncertain, so an unrecognised slug is shown in capitals instead."""
        assert programs.label("zzz") == "ZZZ"

    def test_the_unclassified_bucket_is_not_a_program(self):
        """Connect's `other` means "no delivery type recorded". Treating it as a
        program would put 264 opportunities behind a label meaning "unknown".
        """
        assert not programs.is_program("other")
        assert programs.chips(["other", "kmc"]) == [{"slug": "kmc", "label": "Kangaroo Mother Care"}]

    def test_a_round_that_is_not_a_program_says_so_rather_than_going_blank(self):
        """A matching grant is a funding instrument. "Nobody has tagged this"
        and "somebody looked and it is not a program" are different states,
        and only the first is work outstanding."""
        assert programs.label(programs.PROGRAM_NONE) == "Cross-program"
        assert not programs.is_program(programs.PROGRAM_NONE)
        assert programs.chips([programs.PROGRAM_NONE]) == []

    def test_chips_deduplicate_and_sort_by_what_is_read(self):
        assert [c["label"] for c in programs.chips(["readers", "kmc", "readers"])] == [
            "Kangaroo Mother Care",
            "Readers Distribution",
        ]


@pytest.fixture
def user(db, django_user_model):
    return django_user_model.objects.create_user(username="staff", password="x", email="staff@dimagi.com")


@built_once
def one_org(db):
    org = make_partner("Lakeside Health Trust", "LHT", countries=["Kenya"], delivers=["kmc", "other"])
    round_ = Solicitation.objects.create(
        owner_org=dimagi_org(),
        slug="rutf-2026",
        title="RUTF 2026 — Nigeria",
        status="closed",
        delivery_type="nutrition",
    )
    SolicitationResponse.objects.create(
        solicitation=round_, llo_entity=org, source_row=2, org_name=org.name, match_state="name"
    )
    return {"org": org, "round": round_}


@pytest.mark.django_db
class TestDeliveredComesFromPulseNotFromAForm:
    def test_an_organisation_carries_the_programs_its_opportunities_ran(self, one_org):
        assert queries.delivered_programs_by_org_name()["Lakeside Health Trust"] == {"kmc"}

    def test_the_unclassified_opportunity_does_not_become_a_program(self, one_org):
        """`delivers=["kmc", "other"]` seeded two opportunities; only one names
        a program."""
        assert "other" not in queries.delivered_programs_by_org_name()["Lakeside Health Trust"]

    def test_delivered_and_applied_do_not_bleed_into_each_other(self, one_org):
        org = queries.all_rows_with_rounds()[0]
        assert queries.delivered_programs_by_org_name()["Lakeside Health Trust"] == {"kmc"}
        assert queries.applied_programs_of(org) == {"nutrition"}


@pytest.mark.django_db
class TestThePagesShowTheTags:
    def test_the_round_page_names_its_program(self, client, user, one_org):
        client.force_login(user)
        body = client.get(reverse("marketplace:round", args=["rutf-2026"])).content.decode()
        assert "Ready-to-Use Therapeutic Food (RUTF)" in body

    def test_an_untagged_round_shows_no_program_rather_than_a_wrong_one(self, client, user, one_org):
        Solicitation.objects.filter(slug="rutf-2026").update(delivery_type="")
        client.force_login(user)
        response = client.get(reverse("marketplace:round", args=["rutf-2026"]))
        assert response.context["round"].program_label == ""

    def test_the_organisation_page_separates_delivered_from_applied(self, client, user, one_org):
        client.force_login(user)
        context = client.get(reverse("marketplace:organisation", args=[one_org["org"].slug])).context
        assert [p["label"] for p in context["delivered_programs"]] == ["Kangaroo Mother Care"]
        assert [p["label"] for p in context["applied_programs"]] == ["Ready-to-Use Therapeutic Food (RUTF)"]

    def test_the_network_row_no_longer_claims_an_flw_count(self, client, user, one_org):
        """It was self-reported free text — "20-100 FLWs", "Medium", "50-80
        sampling sites capacity" — so the column could be displayed but never
        compared, and a number in a table reads as comparable."""
        client.force_login(user)
        body = client.get(reverse("marketplace:network")).content.decode()
        # Paired with a positive assertion on purpose: a test that only checks
        # an absence passes just as happily when the whole row stops rendering.
        assert "Kangaroo Mother Care" in body
        assert "FLWS" not in body


class TestChlorineIsOneProgram:
    """The 2025 Chlorine EOI was tagged `water` before Connect had a delivery
    type for it; Connect's opportunities say `chlorine`. One program, one card.
    """

    def test_chlorine_reads_as_a_name_not_a_code(self):
        assert programs.label("chlorine") == "Water Chlorination Hand Pumps"
        assert programs.label("water") == "Water Chlorination Hand Pumps"

    def test_water_is_read_as_chlorine(self):
        assert programs.canonical(" Water ") == "chlorine"
        assert programs.canonical("chc") == "chc"

    def test_the_directory_import_stores_the_one_tag(self):
        from connect_labs.marketplace.directory import parse_rounds
        from connect_labs.marketplace.tests.test_eoi import ROUND_ROWS

        header, row = list(ROUND_ROWS[0]), list(ROUND_ROWS[1])
        at = next(i for i, h in enumerate(header) if h.startswith("Connect Programme"))
        row += [""] * (len(header) - len(row))
        row[at] = "Water"
        rounds, _ = parse_rounds([header, row])
        assert rounds[0].delivery_type == "chlorine"

    def test_non_managed_opportunities_are_not_a_program(self):
        assert not programs.is_program("non-managed-opportunity")
        assert programs.chips(["non-managed-opportunity", "chc"]) == [
            {"slug": "chc", "label": "Child Health Campaign"}
        ]

    def test_a_round_still_works_on_the_applied_side_without_delivery(self, db):
        """The round's tag must not depend on delivery having happened."""
        org = make_partner("Riverbank Water Trust", "RWT", countries=["Nigeria"])
        round_ = Solicitation.objects.create(
            owner_org=dimagi_org(),
            slug="chlorine-2025",
            title="Chlorine 2025",
            status="closed",
            delivery_type="chlorine",
        )
        SolicitationResponse.objects.create(
            solicitation=round_, llo_entity=org, source_row=2, org_name=org.name, match_state="name"
        )
        fetched = next(o for o in queries.all_rows_with_rounds() if o.pk == org.pk)
        assert queries.applied_programs_of(fetched) == {"chlorine"}
        assert queries.delivered_programs_by_org_name().get("Riverbank Water Trust") is None


class TestEveryLiveProgramHasAName:
    """Three real delivery types ran with no label and rendered as TMS,
    CONVERSATION and CHOLERA. The fallback to capitals is deliberate — a code
    is visibly a code — but it is a prompt to go and ask, not a destination.
    """

    def test_the_last_three_unnamed_types_are_named(self):
        assert programs.label("tms") == "Turmeric Market Survey"
        assert programs.label("conversation") == "Low-resource languages"
        assert programs.label("cholera") == "Cholera"

    def test_every_delivery_type_seen_in_production_has_a_name(self):
        """The 15 slugs `PulseProgram.delivery_type` actually carried on
        2026-09-17. A new one appearing is not a failure — it renders as a code
        and this test then says whose name is missing."""
        live = {
            "chc",
            "malaria",
            "interview",
            "nutrition",
            "ecd",
            "ace",
            "hhs",
            "kmc",
            "readers",
            "ivp",
            "wellme",
            "mbw",
            "cholera",
            "tms",
            "conversation",
        }
        # Membership, not shape: ACE's real name IS its slug in capitals, so
        # comparing against `.upper()` calls a named program unnamed.
        unnamed = live - programs.known_slugs()
        assert unnamed == set(), f"these production delivery types have no name: {sorted(unnamed)}"


class TestPictures:
    def test_every_program_card_seen_in_production_has_a_picture(self):
        """A card with no picture is a blank band of colour. These are the
        program cards the marketplace page showed on 2026-10-15."""
        cards = {
            "chc",
            "kmc",
            "mbw",
            "readers",
            "ecd",
            "nutrition",
            "interview",
            "chlorine",
            "tms",
            "malaria",
            "cholera",
            "ivp",
            "hhs",
            "wellme",
            "conversation",
            "rs",
            "ulab",
            programs.PROGRAM_NONE,
        }
        missing = {slug for slug in cards if programs.image(slug) is None}
        assert missing == set(), f"these program cards have no picture: {sorted(missing)}"

    def test_every_registered_picture_is_a_static_file(self):
        from django.contrib.staticfiles import finders

        for slug in programs._IMAGES:
            src = programs.image(slug)["src"]
            assert finders.find(src), f"{slug}: {src} is not in static/"
