"""Geography links for many organisations at once: the support page and the email that carries them.

What these pin (geography.directory_orgs / issue_links_for, BulkAreaLinksView,
communication_kinds.GeographyLinksKind):
  * only Dimagi staff (`is_dimagi_staff`: the staff flag OR a Dimagi sign-in) reach the
    page, and they may ask any DIRECTORY organisation; anyone else's set is refused
    whole if any one is not theirs to set;
  * "Make links" shows one fresh link per ticked organisation, once; the CSV carries
    the same and the contacts' addresses;
  * "Email their contacts" opens a draft addressed to the directory's contacts, with
    no link made until it is sent; sending gives each person their own link, the
    stored copy never holds one, and a link goes only to an address the directory has.
"""

from __future__ import annotations

import csv
import io

import pytest
from canopy_sdk.testing.built_once import built_once
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from connect_labs.communications.models import Communication, SentMessage
from connect_labs.marketplace.models import OrgContact, OrgProfile
from connect_labs.solicitations import access, geography
from connect_labs.solicitations.geography_models import GeographyLink, OrgServiceAreas
from connect_labs.solicitations.tests.factories import make_org, make_user

pytestmark = pytest.mark.django_db

KIND = "solicitations.geography_links"


@built_once
def directory():
    bay = make_org("bay-health", name="Bay Health")
    OrgProfile.objects.create(org=bay, countries=["Somalia"], country_iso3="SOM")
    OrgContact.objects.create(org=bay, full_name="Amina Bello", email="amina@bay.example", is_main_poc=True)
    OrgContact.objects.create(org=bay, full_name="Musa Ali", email="musa@bay.example")
    kano = make_org("kano-care", name="Kano Care")
    OrgProfile.objects.create(org=kano, countries=["Nigeria"], country_iso3="NGA")
    OrgContact.objects.create(org=kano, full_name="Hauwa", email="hauwa@kano.example")
    quiet = make_org("quiet-org", name="Quiet Org")
    OrgProfile.objects.create(org=quiet, countries=["Somalia"])
    make_org("not-in-directory", name="Not In Directory")
    return {"bay": bay, "kano": kano, "quiet": quiet}


@built_once
def support():
    return make_user("support", staff=True, email="support@dimagi.com")


@pytest.fixture
def mail(settings, monkeypatch):
    settings.LABS_EMAIL_ENABLED = True
    queued = []

    def fake_send(subject, message, recipient_list, html_message=None, from_email=None, **kw):
        queued.append({"subject": subject, "body": message, "to": recipient_list})
        if kw.get("sent_message_id"):
            from connect_labs.communications.service import delivered

            delivered(kw["sent_message_id"])
        return object()

    monkeypatch.setattr("connect_labs.utils.email.send_labs_email", fake_send)
    monkeypatch.setattr("django.db.transaction.on_commit", lambda fn, using=None, robust=False: fn())
    return queued


URL = "solicitations:bulk_area_links"


# -- choosing ----------------------------------------------------------------------


def test_the_directory_is_filtered_by_name_country_and_missing_areas(directory):
    assert [o.slug for o in geography.directory_orgs()] == ["bay-health", "kano-care", "quiet-org"]
    assert [o.slug for o in geography.directory_orgs(q="kano")] == ["kano-care"]
    assert [o.slug for o in geography.directory_orgs(country="somalia")] == ["bay-health", "quiet-org"]
    assert [o.slug for o in geography.directory_orgs(country="SOM")] == ["bay-health", "quiet-org"]
    OrgServiceAreas.objects.create(org=directory["bay"], areas=[{"name": "Bay", "level": 1}])
    assert [o.slug for o in geography.directory_orgs(missing_only=True)] == ["kano-care", "quiet-org"]
    bay = geography.directory_orgs(q="bay")[0]
    assert bay.has_areas and bay.contact_count == 2


def test_a_set_is_refused_whole_if_any_one_is_not_yours(directory):
    member = make_user("member")
    caller = access.Caller(user=member)
    with pytest.raises(PermissionDenied):
        geography.issue_links_for(caller, [directory["bay"], directory["kano"]])
    assert not GeographyLink.objects.exists()


def test_only_support_reaches_the_page(client, directory):
    client.force_login(make_user("someone"))
    assert client.get(reverse(URL)).status_code == 403
    client.force_login(make_user("helper", staff=True))
    page = client.get(reverse(URL))
    assert page.status_code == 200 and "Bay Health" in page.content.decode()
    assert "Not In Directory" not in page.content.decode()
    assert page["Cache-Control"] == "no-store"


def test_support_finds_the_page_from_manage_calls(client, support):
    client.force_login(support)
    page = client.get(reverse("solicitations:manage_list"), follow=True).content.decode()
    assert reverse(URL) in page and 'data-testid="bulk-area-links-entry"' in page


# -- links -------------------------------------------------------------------------


def test_make_links_shows_one_fresh_link_per_ticked_organisation_once(client, directory, support):
    client.force_login(support)
    page = client.post(reverse(URL), {"action": "links", "org": ["bay-health", "kano-care"], "days": "14"})
    assert page.status_code == 200
    body = page.content.decode()
    links = list(GeographyLink.objects.order_by("org__name"))
    assert [(link.kind, link.org.slug) for link in links] == [("org", "bay-health"), ("org", "kano-care")]
    assert body.count("/solicitations/g/") == 2 and 'data-testid="bulk-results"' in body
    # The page shows them once; the next visit lists none.
    assert "/solicitations/g/" not in client.get(reverse(URL)).content.decode()
    # Each opens the map without a login.
    client.logout()
    token = body.split("/solicitations/g/", 1)[1].split("/", 1)[0]
    assert geography.find_usable_link(token).org.slug == "bay-health"


def test_the_csv_carries_each_link_and_the_contacts(client, directory, support):
    client.force_login(support)
    response = client.post(reverse(URL), {"action": "csv", "org": ["bay-health", "quiet-org"]})
    assert response.status_code == 200 and response["Content-Type"].startswith("text/csv")
    rows = list(csv.DictReader(io.StringIO(response.content.decode())))
    assert [r["slug"] for r in rows] == ["bay-health", "quiet-org"]
    assert "/solicitations/g/" in rows[0]["link"]
    assert rows[0]["contact_emails"] == "amina@bay.example; musa@bay.example" and rows[1]["contact_emails"] == ""
    assert response["Cache-Control"] == "no-store"


def test_nothing_ticked_says_so(client, directory, support):
    client.force_login(support)
    response = client.post(reverse(URL), {"action": "links"})
    assert response.status_code == 400 and "Tick at least one" in response.content.decode()


# -- email -------------------------------------------------------------------------


def _draft(client, support, slugs, days="21"):
    client.force_login(support)
    response = client.post(reverse(URL), {"action": "email", "org": slugs, "days": days})
    assert response.status_code == 302, response
    return Communication.objects.get(pk=int(response.url.rstrip("/").split("/")[-1]))


def test_email_opens_a_draft_to_the_directorys_contacts_with_no_link_yet(client, directory, support):
    draft = _draft(client, support, ["bay-health", "quiet-org"])
    assert draft.kind == KIND and draft.context["days"] == 21
    assert [(r.email, r.org.slug, r.included) for r in draft.recipients.order_by("pk")] == [
        ("amina@bay.example", "bay-health", True),
        ("musa@bay.example", "bay-health", True),
        ("", "quiet-org", False),
    ]
    assert not GeographyLink.objects.exists()
    page = client.get(reverse("communications:detail", args=[draft.pk])).content.decode()
    assert "Dear Amina," in page and "[link to the map]" in page and "/solicitations/g/" not in page


def test_sending_gives_each_person_their_own_link_and_keeps_none(client, directory, support, mail):
    draft = _draft(client, support, ["bay-health"])
    ids = [str(r.pk) for r in draft.recipients.filter(included=True)]
    response = client.post(
        reverse("communications:detail", args=[draft.pk]),
        {"action": "send", "subject": draft.subject, "body": draft.body, "include": ids},
    )
    assert response.status_code == 302
    assert [m["to"] for m in mail] == [["amina@bay.example"], ["musa@bay.example"]]
    tokens = [m["body"].split("/solicitations/g/", 1)[1].split("/", 1)[0] for m in mail]
    assert tokens[0] != tokens[1]
    assert {geography.find_usable_link(t).label for t in tokens} == {
        "emailed to amina@bay.example",
        "emailed to musa@bay.example",
    }
    assert all(geography.find_usable_link(t).expires_at for t in tokens)
    sent = list(SentMessage.objects.filter(communication=draft))
    assert all("[link to the map]" in m.body and "/solicitations/g/" not in m.body for m in sent)
    assert all(m.effects.get("geography_link_id") for m in sent)


def test_a_link_goes_only_to_an_address_the_directory_holds(client, directory, support, mail):
    draft = _draft(client, support, ["bay-health"])
    recipient = draft.recipients.filter(included=True).first()
    recipient.email = "someone@elsewhere.example"
    recipient.save()
    response = client.post(
        reverse("communications:detail", args=[draft.pk]),
        {"action": "send", "subject": draft.subject, "body": draft.body, "include": [str(recipient.pk)]},
    )
    assert response.status_code == 400 and not mail and not GeographyLink.objects.exists()


def test_only_support_may_draft_it(directory):
    from connect_labs.communications import service

    with pytest.raises(PermissionDenied):
        service.create_draft(make_user("member"), KIND, params={"org_slugs": ["bay-health"]})


def test_a_dimagi_sign_in_without_the_staff_flag_reaches_the_page(client, directory):
    """An OAuth-created labs user never gets is_staff; a Dimagi address is enough (owner, 2026-12-02)."""
    client.force_login(make_user("jonathan", email="jjackson@dimagi.com"))
    page = client.get(reverse(URL))
    assert page.status_code == 200 and "Bay Health" in page.content.decode()


def test_dimagi_staff_ask_directory_organisations_but_no_others(directory):
    from connect_labs.labs.models import LabsOrg

    caller = access.Caller(user=make_user("dimagi-person", email="person@dimagi.com"))
    made = geography.issue_links_for(caller, [directory["bay"], directory["kano"]])
    assert {row["org"].pk for row in made} == {directory["bay"].pk, directory["kano"].pk}
    outsider = LabsOrg.objects.get(slug="not-in-directory")
    with pytest.raises(PermissionDenied):
        geography.issue_links_for(caller, [outsider])


def test_the_entry_shows_for_a_dimagi_sign_in(client, directory):
    client.force_login(make_user("dimagi-entry", email="entry@dimagi.com"))
    assert (
        'data-testid="bulk-area-links-entry"'
        in client.get(reverse("solicitations:manage_list"), follow=True).content.decode()
    )
    client.force_login(make_user("outsider"))
    assert (
        'data-testid="bulk-area-links-entry"'
        not in client.get(reverse("solicitations:manage_list"), follow=True).content.decode()
    )
