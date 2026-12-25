"""Past calls: the marketplace's historical EOI rounds, read-only on Solicitations.

Directory rounds (``source="directory"``) were all run by Dimagi and every
announcement was public (product owner, 2026-10-15), so their *call* is shown to
anyone. What is never shown: the application form, the response sheet, the
column map, the import notes, and anything about who applied -- except a bare
count, and that only to someone signed in. Nothing on the solicitations side
may manage, edit, award or respond to one. Every name and address is invented.
"""

from datetime import date, timedelta

import pytest
from canopy_sdk.testing.built_once import built_once
from django.urls import reverse
from django.utils import timezone

from connect_labs.solicitations import access
from connect_labs.solicitations.data_access import SolicitationsDataAccess
from connect_labs.solicitations.local_models import SOURCE_DIRECTORY, Solicitation
from connect_labs.solicitations.tests.factories import grant, make_call, make_org, make_response, make_user

pytestmark = pytest.mark.django_db

FORM_URL = "https://forms.invalid/apply-here"
SHEET_ID = "1SheetIdThatMustNeverRender0123456789"
NOTE = "internal note: chased twice"


def make_round(slug="chc-2025", **kw):
    defaults = {
        "slug": slug,
        "source": SOURCE_DIRECTORY,
        "title": "Community health partners 2025",
        "solicitation_type": "eoi",
        "status": "closed",
        "delivery_type": "chc",
        "target_countries": "Nigeria, Kenya",
        "published_on": date(2025, 1, 8),
        "application_deadline": date(2025, 2, 1),
        "decision_on": date(2025, 3, 1),
        "announcement_url": "https://announce.invalid/chc-2025",
        "form_url": FORM_URL,
        "response_spreadsheet_id": SHEET_ID,
        "response_tab": "Form Responses 1",
        "column_map": {"Organisation name": "org_name"},
        "notes": NOTE,
        "listed": False,
        "questions": [],
        "evaluation_criteria": [],
    }
    defaults.update(kw)
    return Solicitation.objects.create(**defaults)


@built_once
def world():
    dimagi = make_org("dimagi", name="Dimagi")
    applicant_org = make_org("applicant-org", name="Applicant Org")
    round_ = make_round()
    first = make_response(
        round_,
        None,
        source_row=2,
        llo_entity=applicant_org,
        org_name="Applicant Org",
        submitted_by_name="Ada Applicant",
        submitted_by_email="ada@applicant.invalid",
    )
    make_response(round_, None, source_row=3, org_name="Unmatched Group", submitted_by_email="b@unmatched.invalid")
    return {
        "dimagi": dimagi,
        "round": round_,
        "response": first,
        "user": make_user("reader"),
        "staff": make_user("support", staff=True),
    }


def url(name, **kw):
    return reverse(f"solicitations:{name}", kwargs=kw)


def login(client, user):
    client.force_login(user)
    return client


def assert_no_private_fields(body):
    for secret in (FORM_URL, SHEET_ID, "Form Responses 1", "Organisation name", NOTE):
        assert secret not in body, secret
    for pii in ("Ada Applicant", "ada@applicant.invalid", "Applicant Org", "Unmatched Group", "b@unmatched.invalid"):
        assert pii not in body, pii


# --- the directory ---------------------------------------------------------------


def test_directory_lists_past_calls_by_year_with_program_and_owner(client, world):
    make_round("readers-2024", title="Readers partners 2024", delivery_type="readers", published_on=date(2024, 5, 2))
    body = client.get(url("public_list")).content.decode()
    assert "Past calls" in body
    assert "Community health partners 2025" in body and "Readers partners 2024" in body
    assert body.index(">2025<") < body.index(">2024<")
    assert "Published 8 Jan 2025" in body
    assert "Nigeria, Kenya" in body
    assert "images/programs/chc.jpg" in body
    assert "Dimagi" in body
    assert url("past_detail", slug="chc-2025") in body
    assert_no_private_fields(body)


def test_a_round_without_a_publication_date_is_dated_by_its_deadline(client, world):
    make_round("rfp-2023", title="Undated round", published_on=None, application_deadline=date(2023, 6, 30))
    body = client.get(url("public_list")).content.decode()
    assert ">2023<" in body and "Deadline 30 Jun 2023" in body


def test_a_round_still_taking_applications_is_an_open_call_not_a_past_one(client, world):
    make_round(
        "open-round",
        title="Still open round",
        status="active",
        decision_on=None,
        application_deadline=timezone.localdate() + timedelta(days=10),
    )
    body = client.get(url("public_list")).content.decode()
    assert "Still open round" in body
    assert "1 open call" in body and "No calls are open right now" not in body
    open_section = body.split('id="past-calls"')[0]
    assert "Still open round" in open_section  # above the archive, not in it
    assert 'id="past-calls"' not in body or "Still open round" not in body.split('id="past-calls"')[1]
    detail = client.get(url("past_detail", slug="open-round"))
    assert detail.status_code == 200
    page = detail.content.decode()
    assert "This call is open until" in page and "no longer takes responses" not in page
    assert FORM_URL not in body and FORM_URL not in page and SHEET_ID not in page


def test_an_untagged_round_gets_the_neutral_picture(client, world):
    make_round("untagged-open", title="Untagged open", status="active", decision_on=None, delivery_type="")
    body = client.get(url("public_list")).content.decode()
    assert "images/programs/cross-program.svg" in body


def test_an_open_round_follows_the_filters(client, world):
    make_round("open-malaria", title="Open malaria EOI", status="active", decision_on=None, delivery_type="malaria")
    make_round("open-chc", title="Open chc EOI", status="active", decision_on=None, delivery_type="chc")
    body = client.get(url("public_list"), {"program": "malaria"}).content.decode()
    assert "Open malaria EOI" in body and "Open chc EOI" not in body


def test_past_calls_follow_the_type_program_owner_filters_and_search(client, world):
    make_round("rfp-malaria", title="Malaria survey RFP", solicitation_type="rfp", delivery_type="malaria")
    rfp = client.get(url("public_list"), {"type": "rfp"}).content.decode()
    assert "Malaria survey RFP" in rfp and "Community health partners 2025" not in rfp

    program = client.get(url("public_list"), {"program": "chc"}).content.decode()
    assert "Community health partners 2025" in program and "Malaria survey RFP" not in program

    search = client.get(url("public_list"), {"q": "malaria"}).content.decode()
    assert "Malaria survey RFP" in search and "Community health partners 2025" not in search
    by_country = client.get(url("public_list"), {"q": "kenya"}).content.decode()
    assert "Community health partners 2025" in by_country

    other = make_org("other-org", name="Other Org")
    make_call(other, title="Other org call")
    dimagi_only = client.get(url("public_list"), {"owner": "dimagi"}).content.decode()
    assert "Community health partners 2025" in dimagi_only and "Other org call" not in dimagi_only
    other_only = client.get(url("public_list"), {"owner": "other-org"}).content.decode()
    assert "Other org call" in other_only and "Community health partners 2025" not in other_only


def test_reading_the_pages_never_changes_a_rounds_owner(client, world):
    client.get(url("public_list"))
    client.get(url("past_detail", slug="chc-2025"))
    world["round"].refresh_from_db()
    assert world["round"].owner_org_id is None


# --- the page for one past call -----------------------------------------------------


def test_past_call_page_for_anonymous_shows_the_call_and_nothing_private(client, world):
    response = client.get(url("past_detail", slug="chc-2025"))
    assert response.status_code == 200
    body = response.content.decode()
    assert "Community health partners 2025" in body
    assert "Expression of Interest" in body and "Closed" in body
    assert "Child Health Campaign" in body  # the program label
    assert "Nigeria, Kenya" in body
    assert "8 Jan 2025" in body and "1 Feb 2025" in body and "1 Mar 2025" in body
    assert "Read the announcement" in body and "https://announce.invalid/chc-2025" in body
    assert "organisations applied" not in body and "organisation applied" not in body  # no count for anonymous
    assert reverse("marketplace:round", args=["chc-2025"]) not in body
    assert url("respond", pk=world["round"].pk) not in body
    assert_no_private_fields(body)


def test_past_call_page_shows_the_count_and_marketplace_link_to_a_signed_in_user(client, world):
    body = login(client, world["user"]).get(url("past_detail", slug="chc-2025")).content.decode()
    assert "2 organisations applied" in body
    assert reverse("marketplace:round", args=["chc-2025"]) in body
    assert_no_private_fields(body)


def test_past_call_page_without_an_announcement_says_so(client, world):
    make_round("quiet-2024", title="Quiet round", announcement_url="")
    body = client.get(url("past_detail", slug="quiet-2024")).content.decode()
    assert "Read the announcement" not in body


def test_an_unsafe_announcement_link_is_not_rendered(client, world):
    make_round("odd-2024", title="Odd round", announcement_url="javascript:alert(1)")
    body = client.get(url("past_detail", slug="odd-2024")).content.decode()
    assert "javascript:alert" not in body


def test_past_call_shows_description_and_scope_when_present(client, world):
    make_round("described", title="Described round", description="What we looked for.", scope_of_work="Two states.")
    body = client.get(url("past_detail", slug="described")).content.decode()
    assert "What we looked for." in body and "Two states." in body


def test_past_call_is_reachable_by_id(client, world):
    round_ = world["round"]
    for path in (url("public_detail", pk=round_.pk), url("past_detail", slug=str(round_.pk))):
        response = client.get(path)
        assert response.status_code == 302, path
        assert response["Location"] == url("past_detail", slug="chc-2025")


def test_an_unknown_past_call_is_404(client, world):
    assert client.get(url("past_detail", slug="nope")).status_code == 404
    call = make_call(make_org("owner-org"), title="An owned call", slug="owned-call")
    # An owned call is not a past call, whatever its slug.
    assert client.get(url("past_detail", slug=call.slug)).status_code == 404


# --- nothing on the solicitations side manages one -------------------------------------


def test_access_never_lets_anyone_manage_a_directory_round(world):
    for who in (None, world["user"], world["staff"]):
        assert access.can_manage(who, world["round"]) is False
        assert access.can_award(who, world["response"]) is False
    for who in (None, world["user"]):
        assert access.can_review(who, world["response"]) is False
        assert access.can_read_response(who, world["response"]) is False
    # Platform support reads and reviews a round's responses, as its owner does;
    # nobody edits or awards one.
    assert access.can_review(world["staff"], world["response"]) is True
    assert access.can_read_response(world["staff"], world["response"]) is True
    assert access.standing(world["staff"], world["round"]) == access.PUBLIC


def test_edit_responses_award_refused_on_a_directory_round(client, world):
    round_, response = world["round"], world["response"]
    login(client, world["staff"])
    for path in (url("edit", pk=round_.pk), url("responses_list", pk=round_.pk)):
        assert client.get(path).status_code == 404, path
    # Its responses are read and reviewed here; never awarded.
    assert client.get(url("response_detail", pk=response.pk)).status_code == 200
    assert client.get(url("review", pk=response.pk)).status_code == 200
    assert client.get(url("award", pk=response.pk)).status_code == 403
    # Its form shows, read-only; nothing answers a round here.
    assert client.get(url("respond", pk=round_.pk)).status_code == 200
    assert client.post(url("respond", pk=round_.pk), {"org_choice": "x"}).status_code == 403
    assert client.post(url("award", pk=response.pk), {"reward_budget": "5"}).status_code == 403
    response.refresh_from_db()
    assert response.status == "submitted" and response.reward_budget is None


def test_data_access_refuses_writes_on_a_directory_round(world):
    staff = SolicitationsDataAccess(user=world["staff"])
    with pytest.raises(Solicitation.DoesNotExist):
        staff.create_response(world["round"].pk, None, {"responses": {}})
    assert staff.get_responses_for_solicitation(world["round"].pk) == []
    assert world["round"].responses.count() == 2


def test_past_call_page_offers_no_respond_or_manage_controls_to_staff(client, world):
    body = login(client, world["staff"]).get(url("past_detail", slug="chc-2025")).content.decode()
    round_ = world["round"]
    for path in (url("respond", pk=round_.pk), url("edit", pk=round_.pk), url("responses_list", pk=round_.pk)):
        assert path not in body
    assert FORM_URL not in body and SHEET_ID not in body


# --- Dimagi's organisation page -----------------------------------------------------------


def test_dimagi_org_page_lists_the_past_calls(client, world):
    body = client.get(url("org_page", org_slug="dimagi")).content.decode()
    assert "Past calls" in body
    assert "Community health partners 2025" in body
    assert url("past_detail", slug="chc-2025") in body
    assert_no_private_fields(body)


def test_other_org_pages_do_not_list_the_past_calls(client, world):
    other = make_org("other-org", name="Other Org")
    make_call(other, title="Other org call")
    body = client.get(url("org_page", org_slug="other-org")).content.decode()
    assert "Community health partners 2025" not in body


def test_without_a_dimagi_org_row_the_owner_is_still_named(client, world):
    world["dimagi"].delete()
    body = client.get(url("past_detail", slug="chc-2025")).content.decode()
    assert "Dimagi" in body
    assert "dimagi" not in [o.slug for o in access.manageable_orgs(None)]


# --- the marketplace round links to the public page ---------------------------------------


def test_marketplace_round_links_to_the_public_call_page(client, world):
    login(client, world["user"])
    body = client.get(reverse("marketplace:round", args=["chc-2025"])).content.decode()
    assert "Public call page" in body
    assert url("past_detail", slug="chc-2025") in body


def test_marketplace_round_still_open_links_to_its_public_call_page(client, world):
    make_round(
        "open-round",
        title="Still open",
        status="active",
        decision_on=None,
        application_deadline=timezone.localdate() + timedelta(days=5),
    )
    login(client, world["user"])
    body = client.get(reverse("marketplace:round", args=["open-round"])).content.decode()
    assert "Public call page" in body
    assert url("past_detail", slug="open-round") in body


def test_member_of_dimagi_gets_no_management_of_past_calls(client, world):
    member = make_user("dimagi-member", email="someone@example.org")
    grant(member, world["dimagi"])
    assert access.can_manage(member, world["round"]) is False
    body = login(client, member).get(url("past_detail", slug="chc-2025")).content.decode()
    assert url("edit", pk=world["round"].pk) not in body


def _two_form_round():
    return make_round(
        slug="rfi-2026",
        status="active",
        forms=[
            {"key": "rfi-2026-en", "label": "RFI (English)"},
            {"key": "rfi-2026-fr", "label": "RFI (French)"},
        ],
        questions=[
            {"id": "timestamp", "text": "Timestamp", "column": 0, "forms": ["rfi-2026-en", "rfi-2026-fr"]},
            {"id": "org", "text": "Organization name", "column": 1, "forms": ["rfi-2026-en"], "long": False},
            {"id": "why", "text": "Why this programme?", "column": 2, "forms": ["rfi-2026-en"], "long": True},
            {"id": "nom", "text": "Nom de l'organisation", "column": 1, "forms": ["rfi-2026-fr"], "long": False},
        ],
    )


def test_a_two_form_round_shows_one_form_at_a_time(client, world):
    round_ = _two_form_round()
    login(client, world["user"])
    body = client.get(url("respond", pk=round_.pk)).content.decode()
    assert "Organization name" in body and "Nom de l&#x27;organisation" not in body
    assert 'data-testid="round-form-switcher"' in body
    body = client.get(url("respond", pk=round_.pk) + "?form=rfi-2026-fr").content.decode()
    assert "Nom de l&#x27;organisation" in body and "Organization name" not in body


def test_a_round_s_short_answers_are_one_line_and_its_prose_three_rows(client, world):
    round_ = _two_form_round()
    login(client, world["user"])
    form = client.get(url("respond", pk=round_.pk)).context["form"]
    assert form.fields["question_org"].widget.input_type == "text"
    assert form.fields["question_why"].widget.attrs["rows"] == 3


def test_a_round_s_copy_offers_the_area_map_as_a_preview(client, world):
    round_ = _two_form_round()
    login(client, world["user"])
    response = client.get(url("respond", pk=round_.pk))
    body = response.content.decode()
    assert 'data-testid="round-area-picker"' in body
    assert "disabled" not in str(response.context["form"]["service_areas"])
    # Still nothing answers a round here.
    assert client.post(url("respond", pk=round_.pk), {"service_areas": "[]"}).status_code == 403


def test_a_one_form_round_has_no_switcher(client, world):
    login(client, world["user"])
    body = client.get(url("respond", pk=world["round"].pk)).content.decode()
    assert 'data-testid="round-form-switcher"' not in body


def test_a_round_s_copy_draws_its_forms_choices_grids_and_sections(client, world):
    from connect_labs.marketplace import form_structure
    from connect_labs.marketplace.tests.test_form_structure import FORM, _questions

    questions = _questions()
    form_structure.annotate(questions, FORM)
    round_ = make_round(slug="rfi-structured", questions=questions)
    login(client, world["user"])
    body = client.get(url("respond", pk=round_.pk)).content.decode()
    assert "data-question-section" in body and ">Identity<" in body and "See the overview." in body
    assert 'type="checkbox" name="question_q2" value="CBO"' in body
    # The grid is one table, a radio per row and column, not a box per row.
    assert body.count("data-question-grid") == 1 and ">Kangaroo care" in body
    assert 'type="radio" name="question_q3" value="2nd"' in body
    assert "Which programmes? [Lead]" not in body
    assert '<select name="question_q5"' in body
    assert body.count('<span class="text-red-500 ml-1">*</span>') >= 2


def test_the_far_left_rail_is_the_marketplace_for_everyone_with_no_separate_solicitations_item(client, world):
    solicitations_item = '<span class="text-xs whitespace-nowrap">Solicitations</span>'
    marketplace_item = '<span class="text-xs whitespace-nowrap">Marketplace</span>'
    visitor = client.get(url("public_list")).content.decode()
    signed_in = login(client, world["user"]).get(url("public_list")).content.decode()
    for page in (visitor, signed_in):
        assert marketplace_item in page and solicitations_item not in page


def test_the_table_view_lists_every_call_and_a_visitor_sees_no_applicant_counts(client, world):
    make_round(
        "open-round",
        title="Still open round",
        status="active",
        decision_on=None,
        application_deadline=timezone.localdate() + timedelta(days=10),
    )
    visitor = client.get(url("public_list"), {"view": "table"}).content.decode()
    assert 'data-testid="calls-table"' in visitor
    for title in ("Still open round", "Community health partners 2025"):
        assert title in visitor
    for heading in ("Applicants", "Organizations", "This round on the marketplace"):
        assert heading not in visitor
    assert "1 organisation applied" not in visitor

    signed_in = login(client, world["user"]).get(url("public_list"), {"view": "table"}).content.decode()
    for heading in ("Applicants", "Organizations", "This round on the marketplace"):
        assert heading in signed_in
    assert reverse("marketplace:round", args=["open-round"]) in signed_in


def test_the_table_view_follows_the_filters(client, world):
    make_round("rfp-malaria", title="Malaria survey RFP", solicitation_type="rfp", delivery_type="malaria")
    body = client.get(url("public_list"), {"view": "table", "type": "rfp"}).content.decode()
    assert "Malaria survey RFP" in body and "Community health partners 2025" not in body


def test_the_old_rounds_list_leads_to_the_table_view(client, world):
    response = client.get(reverse("marketplace:rounds"))
    assert response.status_code == 302
    assert response["Location"] == url("public_list") + "?view=table"


def test_the_page_offers_the_cards_and_table_views_and_keeps_filters_across_them(client, world):
    body = client.get(url("public_list"), {"type": "eoi"}).content.decode()
    assert "type=eoi&view=table" in body.replace("&amp;", "&")
    table = client.get(url("public_list"), {"type": "eoi", "view": "table"}).content.decode()
    assert "type=eoi&view=cards" in table.replace("&amp;", "&")
    assert 'name="view" value="table"' in table
