"""Geography links and organisation service areas: the one place they are read and written.

Who may do what:

* An organisation's service areas: its members and platform support
  (`access.can_manage_org`), signed in; or anyone holding a usable link of kind
  ``org`` for it.
* A call's area limits: whoever manages the call (`access.can_manage`), signed in,
  through the call's edit page; or anyone holding a usable link of kind ``call``.
* Issuing and revoking a link needs the same standing as the change it allows,
  checked when it is issued. A link is the issuer's permission handed to one
  person for a while: it expires (30 days by default, at most 90), can be revoked,
  and records every save.

A call that offers its micro-plan's study areas (``plans``) has no area limits to
set, so no call link is issued for one, and a link issued before plans were added
refuses to save.
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from connect_labs.solicitations import access, reach, service_areas, targeting
from connect_labs.solicitations.geography_models import (
    KIND_CALL,
    KIND_ORG,
    GeographyLink,
    GeographyLinkSave,
    OrgServiceAreas,
)
from connect_labs.supply_chain.update_links import tokens as _tokens

DEFAULT_DAYS = 30
MAX_DAYS = 90
MAX_LABEL = 255


# -- tokens ------------------------------------------------------------------------


def hash_token(raw: str) -> str:
    """A keyed hash in its own key context, so no other link's token can ever match."""
    key = f"geography-link:{settings.SECRET_KEY}".encode()
    return hmac.new(key, raw.encode(), hashlib.sha256).hexdigest()


def find_usable_link(raw) -> GeographyLink | None:
    """The link this token belongs to if it can still be used; None otherwise.

    One answer for a token that never existed, expired or was revoked, so the
    page behind a link cannot tell a guesser which guesses were once real.
    """
    if not raw or not isinstance(raw, str) or len(raw) > _tokens.MAX_TOKEN_LENGTH:
        return None
    digest = hash_token(raw)
    link = GeographyLink.objects.filter(token_hash=digest).select_related("org", "solicitation", "answers").first()
    if link is None or not hmac.compare_digest(link.token_hash, digest) or not link.is_usable:
        return None
    return link


# -- reading -----------------------------------------------------------------------


def org_areas(org) -> list[dict]:
    """The areas an organisation says it works in ([] if it has not said)."""
    record = OrgServiceAreas.objects.filter(org=org).first()
    return list(record.areas) if record else []


def org_areas_record(org) -> OrgServiceAreas | None:
    return OrgServiceAreas.objects.filter(org=org).first()


def current_areas(link: GeographyLink) -> list[dict]:
    """What the link's target holds now: the organisation's areas, or the call's limits."""
    if link.kind == KIND_CALL:
        return list(link.solicitation.service_area_limits or [])
    return org_areas(link.org)


def links_for(*, org=None, solicitation=None):
    """The links issued for one organisation's areas, or for one call, newest first."""
    qs = GeographyLink.objects.select_related("org", "solicitation", "issued_by")
    if solicitation is not None:
        return qs.filter(kind=KIND_CALL, solicitation=solicitation)
    return qs.filter(kind=KIND_ORG, org=org)


# -- permissions -------------------------------------------------------------------


def _require_org(caller, org) -> None:
    if not access.can_manage_org(caller, org):
        raise PermissionDenied(f"Only members of {org.name} (or platform support) can set where it works.")


def _require_asker(caller, org) -> None:
    """Who may ask an organisation where it could work for a call: itself, support, or Dimagi staff."""
    if not may_ask_many(caller):
        _require_org(caller, org)


def _require_call(caller, solicitation) -> None:
    if not access.can_manage(caller, solicitation):
        raise PermissionDenied("Only the organisation that owns this call (or platform support) can change it.")


def _refuse_plan_call(solicitation) -> None:
    if service_areas.area_mode(solicitation) == service_areas.AREA_MODE_PLANS:
        raise ValidationError(
            {"service_area_limits": "this call offers its micro-plan's study areas, so it has no area limits to set"}
        )


# -- writing -----------------------------------------------------------------------


def _resolve(raw, field: str, **kw) -> list[dict]:
    areas = service_areas.normalise(raw, field=field, **kw)
    if not areas:
        raise ValidationError({field: "Pick at least one area."})
    return areas


def set_org_areas(caller, org, raw, *, user=None, reach_raw=None, require_reach=False) -> OrgServiceAreas:
    """A signed-in member (or support) sets where their organisation works.

    ``reach_raw`` says how easy each place is to reach (`reach.clean`); a page
    passes ``require_reach`` so every place must be rated before anything is saved.
    """
    _require_org(caller, org)
    areas = _resolve(raw, "service_areas", country_only=True)
    rated = reach.clean(reach_raw, areas, required=require_reach)
    # Kept as a submission (every area "working"), so the list it replaces is not lost.
    return targeting.record_service_areas(org, areas, user=user, reach=rated)


def record_from_response(caller, response, *, user=None) -> OrgServiceAreas | None:
    """Keep the answer to "where do you work now?" as the organisation's own service areas.

    A call with no area limits asks an organisation every place it works today, which
    is the question its service areas answer; saving it once keeps the two from
    disagreeing. Nothing is recorded for a draft, for an empty answer (not answering
    is not "nowhere"), for a call limited to some areas (that asks which of them you
    would take on), for an organisation that is not registered, or for a response
    entered or marked as invented.
    """
    org = response.llo_entity
    if (
        org is None
        or response.status == "draft"
        or response.synthetic
        or not response.service_areas
        or service_areas.area_mode(response.solicitation) != service_areas.AREA_MODE_ANY
        or not access.caller_for(caller).is_member(org)
    ):
        return None
    from connect_labs.solicitations.local_models import SOURCE_DIRECTORY
    from connect_labs.solicitations.targeting_models import SOURCE_CALL, SOURCE_EOI

    source = SOURCE_EOI if response.solicitation.source == SOURCE_DIRECTORY else SOURCE_CALL
    return targeting.record_service_areas(
        org,
        list(response.service_areas),
        response=response,
        user=user,
        source=source,
        reach=list(response.service_area_reach or []),
    )


def may_ask_many(caller) -> bool:
    """May ask directory organisations where they work, many at once: Dimagi staff.

    `utils.dimagi_user.is_dimagi_staff` (the staff flag OR a Dimagi sign-in), not
    `is_operator`: asking an organisation in the directory to say where it works is
    Dimagi's job, and an OAuth-created labs user never gets the staff flag (owner,
    2026-12-02). It covers organisations in the directory only (`directory_orgs`).
    """
    from connect_labs.utils.dimagi_user import is_dimagi_staff

    return is_dimagi_staff(access.caller_for(caller).user)


def issue_link(
    caller,
    *,
    org=None,
    solicitation=None,
    label: str = "",
    days: int | None = None,
    user=None,
    targeting_mode: bool = False,
    programme: str = "",
    answers=None,
    synthetic: bool = False,
    _for_directory: bool = False,
):
    """A new link and its raw token -- the only time the token exists.

    Pass ``org`` for a link that sets that organisation's service areas, or
    ``solicitation`` for one that sets that call's area limits. ``targeting_mode``
    makes an org link ask for graded areas per programme (`targeting`) instead of a
    plain list; ``programme`` fixes the programme (blank: the person chooses).
    ``answers`` is the call it asks for: what is saved is that call's answer, and the
    page shows the call's need map. ``synthetic`` keeps what is saved simulated.
    """
    if (org is None) == (solicitation is None):
        raise ValidationError({"target": "name an organisation or a call, not both"})
    programme = (programme or "").strip().lower()
    if programme and not targeting_mode:
        raise ValidationError({"programme": "a programme is for a targeting link"})
    if (answers is not None or synthetic) and not targeting_mode:
        raise ValidationError({"targeting": "only a targeting link answers a call, or is simulated"})
    if targeting_mode and solicitation is not None:
        raise ValidationError({"targeting": "a targeting link is for an organisation, not a call's limits"})
    if programme and programme not in {p["key"] for p in targeting.vocabulary()["programmes"]}:
        raise ValidationError({"programme": f"{programme!r} is not a programme (targeting_vocabulary)"})
    days = DEFAULT_DAYS if days in (None, "") else int(days)
    if not 1 <= days <= MAX_DAYS:
        raise ValidationError({"days": f"a link lasts between 1 and {MAX_DAYS} days"})
    if solicitation is not None:
        _require_call(caller, solicitation)
        _refuse_plan_call(solicitation)
        if solicitation.owner_org is None:
            raise ValidationError({"solicitation": "this call has no owning organisation to issue a link for"})
        kind, target_org = KIND_CALL, solicitation.owner_org
    else:
        if answers is not None:
            _require_asker(caller, org)
        elif not _for_directory:
            _require_org(caller, org)
        kind, target_org = KIND_ORG, org
    raw = _tokens.new_token()
    link = GeographyLink.objects.create(
        kind=kind,
        org=target_org,
        solicitation=solicitation,
        label=(label or "").strip()[:MAX_LABEL],
        targeting=bool(targeting_mode),
        programme=programme,
        answers=answers,
        synthetic=bool(synthetic),
        token_hash=hash_token(raw),
        token_hint=_tokens.hint(raw),
        expires_at=timezone.now() + timedelta(days=days),
        issued_by=user,
    )
    return link, raw


def revoke_link(caller, link: GeographyLink, *, user=None) -> GeographyLink:
    if link.kind == KIND_CALL:
        _require_call(caller, link.solicitation)
    else:
        _require_org(caller, link.org)
    if link.revoked_at is None:
        link.revoked_at = timezone.now()
        link.revoked_by = user
        link.save(update_fields=["revoked_at", "revoked_by"])
    return link


@transaction.atomic
def save_through_link(link: GeographyLink, raw, reach_raw=None, *, require_reach=False) -> list[dict]:
    """Set the link's target to the areas posted. Returns the stored areas.

    An organisation's areas carry how easy each place is to reach (``reach_raw``,
    `reach.clean`); the link's page passes ``require_reach`` so every place must be
    rated. A call's limits are not rated.
    """
    link = GeographyLink.objects.select_for_update(of=("self",)).select_related("org", "solicitation").get(pk=link.pk)
    if not link.is_usable:
        raise PermissionDenied("This link can no longer be used.")
    now = timezone.now()
    if link.kind == KIND_CALL:
        solicitation = link.solicitation
        _refuse_plan_call(solicitation)
        areas = _resolve(raw, "service_area_limits")
        solicitation.service_area_limits = areas
        solicitation.save(update_fields=["service_area_limits"])
    else:
        areas = _resolve(raw, "service_areas", country_only=True)
        rated = reach.clean(reach_raw, areas, required=require_reach)
        targeting.record_service_areas(link.org, areas, link=link, reach=rated)
    link.last_used_at = now
    link.save(update_fields=["last_used_at"])
    GeographyLinkSave.objects.create(
        link=link, saved_at=now, area_count=len(areas), summary="\n".join(service_areas.describe(areas))
    )
    return areas


@transaction.atomic
def save_targeting_through_link(link: GeographyLink, graded, *, programme: str, submitted_by_name: str = "", note=""):
    """Record a targeting submission through a targeting link. Returns it."""
    link = GeographyLink.objects.select_for_update(of=("self",)).select_related("org", "answers").get(pk=link.pk)
    if not link.is_usable or not link.targeting:
        raise PermissionDenied("This link can no longer be used.")
    if link.programme and programme != link.programme:
        raise ValidationError({"programme": "this link is for another programme"})
    from connect_labs.solicitations.targeting_models import SOURCE_LINK

    sub = targeting.submit(
        None,
        link.org,
        programme=programme,
        source=SOURCE_LINK,
        areas=graded,
        link=link,
        solicitation=link.answers,
        submitted_by_name=submitted_by_name,
        note=note,
        synthetic=link.synthetic,
        _checked=True,
    )
    now = timezone.now()
    link.last_used_at = now
    link.save(update_fields=["last_used_at"])
    rows = list(sub.areas.all())
    GeographyLinkSave.objects.create(
        link=link,
        saved_at=now,
        area_count=len(rows),
        summary="\n".join(f"{r.name}: {r.grade}" for r in rows),
    )
    return sub


def link_url(request_or_none, raw: str) -> str:
    """The absolute URL of a link's page."""
    from django.urls import reverse

    path = reverse("solicitations:geography_link", kwargs={"token": raw})
    if request_or_none is not None:
        return request_or_none.build_absolute_uri(path)
    base = (getattr(settings, "LABS_PUBLIC_URL", "") or "").rstrip("/")
    return f"{base}{path}"


def serialize_link(link: GeographyLink) -> dict:
    return {
        "id": link.pk,
        "kind": link.kind,
        "org": link.org.slug,
        "org_name": link.org.name,
        "solicitation_id": link.solicitation.public_id if link.solicitation_id else None,
        "solicitation_title": link.solicitation.title if link.solicitation_id else None,
        "label": link.label,
        "targeting": link.targeting,
        "programme": link.programme,
        "answers_solicitation_id": link.answers.public_id if link.answers_id else None,
        "synthetic": link.synthetic,
        "token_hint": link.token_hint,
        "state": link.state,
        "created_at": link.created_at.isoformat(),
        "expires_at": link.expires_at.isoformat(),
        "revoked_at": link.revoked_at.isoformat() if link.revoked_at else None,
        "last_used_at": link.last_used_at.isoformat() if link.last_used_at else None,
        "issued_by": getattr(link.issued_by, "email", "") or getattr(link.issued_by, "username", "") or "",
        "saves": link.saves.count(),
    }


# -- many organisations at once ----------------------------------------------------


def directory_orgs(*, q: str = "", country: str = "", round_slug: str = "", missing_only: bool = False):
    """Directory organisations (those with a marketplace profile), filtered for the bulk links page.

    `round_slug` narrows to the organisations that applied to that directory round;
    `missing_only` to those that have not said where they work. Each comes back with
    `contact_count`, `has_areas` and `profile_countries` set.
    """
    from django.db.models import Count, Exists, OuterRef

    from connect_labs.labs.models import LabsOrg

    qs = (
        LabsOrg.objects.filter(marketplace_profile__isnull=False)
        .select_related("marketplace_profile")
        .annotate(
            contact_count=Count("contacts", distinct=True),
            has_areas=Exists(OrgServiceAreas.objects.filter(org=OuterRef("pk")).exclude(areas=[])),
        )
        .order_by("name")
    )
    if q:
        qs = qs.filter(name__icontains=q.strip())
    if missing_only:
        qs = qs.filter(has_areas=False)
    if round_slug:
        from connect_labs.solicitations import communication_kinds
        from connect_labs.solicitations.local_models import Solicitation

        round_ = Solicitation.objects.directory_rounds().filter(slug=round_slug).first()
        ids = [a.org.pk for a in communication_kinds.applicants(round_)[0]] if round_ is not None else []
        qs = qs.filter(pk__in=ids)
    orgs = list(qs)
    country = (country or "").strip().lower()
    for org in orgs:
        profile = org.marketplace_profile
        org.profile_countries = [str(c) for c in (profile.countries or [])]
    if country:
        from connect_labs.microplans.core.place_index import countries as all_countries

        named = all_countries()
        iso3 = country.upper() if country.upper() in named.by_iso else named.find(country)
        if iso3:  # a country's name or code in full: "Niger" is not also Nigeria
            orgs = [o for o in orgs if _listed_in(o, iso3, named)]
        else:
            orgs = [o for o in orgs if any(country in c.lower() for c in o.profile_countries)]
    return orgs


def _in_directory(org) -> bool:
    from connect_labs.marketplace.models import OrgProfile

    return OrgProfile.objects.filter(org=org).exists()


def issue_links_for(caller, orgs, *, days=None, label: str = "", user=None, request=None) -> list[dict]:
    """One new link per organisation: [{org, link, url}]. The raw tokens exist only in the result.

    Checked per organisation, so a caller who may manage some of them and not others
    is refused for the whole set before any link is made.
    """
    # Dimagi staff may ask any DIRECTORY organisation (one with a marketplace profile);
    # anyone else only the organisations they manage.
    asker = may_ask_many(caller)
    refused = [o.name for o in orgs if not (asker and _in_directory(o)) and not access.can_manage_org(caller, o)]
    if refused:
        raise PermissionDenied("You can't set where these organisations work: " + ", ".join(refused))
    out = []
    with transaction.atomic():
        for org in orgs:
            link, raw = issue_link(caller, org=org, label=label, days=days, user=user, _for_directory=asker)
            out.append({"org": org, "link": link, "url": link_url(request, raw)})
    return out


# -- who works where ---------------------------------------------------------------


def who_works_where(places: list[dict]) -> dict:
    """The organisations that say they work in any of ``places`` (resolved areas).

    ``{"works": [{"org", "areas", "wider"}], "whole_country": [{"org", "areas"}], "unanswered": int}``,
    each organisation once:

    * ``works``: an area it picked is one of the places or inside one, or a region it
      picked as a whole contains one (``wider``: it did not name the place itself);
    * ``whole_country``: the only area that covers the place is the whole country, which
      may mean everywhere or only that nobody asked for more. Kept apart, so a count for
      a funder does not rest on it. Asking about a whole country, it is simply ``works``.
      Its ``areas`` are those countries, each marked ``no_detail`` if it was only named;
    * ``unanswered``: directory organisations in those countries that have not said.
    """
    wanted = service_areas.places_to_match(places)
    countries = {place["country"] for place in places}
    unanswered = {org.pk for iso3 in countries for org in directory_orgs(country=iso3, missing_only=True)}
    works, whole_country = [], []
    records = (
        OrgServiceAreas.objects.exclude(areas=[])
        .filter(org__labs_only=False)
        .select_related("org")
        .order_by("org__name")
    )
    for record in records:
        by_relation: dict[str, list[dict]] = {}
        for area in record.areas or []:
            by_relation.setdefault(service_areas.how_covered(area, wanted), []).append(area)
        if by_relation.get("in") or by_relation.get("wider"):
            mine = by_relation.get("in") or by_relation["wider"]
            works.append({"org": record.org, "areas": mine, "wider": not by_relation.get("in")})
        elif by_relation.get("country"):
            whole_country.append({"org": record.org, "areas": by_relation["country"]})
    return {"works": works, "whole_country": whole_country, "unanswered": len(unanswered)}


def countries_worked_in() -> list[str]:
    """The countries (ISO3) organisations are likely to name next, most organisations first.

    Each organisation counts once per country: where it says it works, and where the directory
    lists it. Then the countries calls are limited to.
    """
    from collections import Counter

    from connect_labs.marketplace.models import OrgProfile
    from connect_labs.microplans.core.place_index import countries as all_countries
    from connect_labs.solicitations.local_models import Solicitation

    named = all_countries()
    by_org: dict[int, set[str]] = {}
    for org_id, areas in OrgServiceAreas.objects.values_list("org_id", "areas").iterator():
        by_org.setdefault(org_id, set()).update(a.get("country") or "" for a in areas or [])
    for org_id, iso3, names in OrgProfile.objects.values_list("org_id", "country_iso3", "countries").iterator():
        listed = by_org.setdefault(org_id, set())
        listed.add((iso3 or "").upper())
        listed.update(named.find(str(n)) or "" for n in names or [])
    count = Counter(iso3 for isos in by_org.values() for iso3 in isos if iso3 in named.by_iso)
    for limits in Solicitation.objects.exclude(service_area_limits=[]).values_list("service_area_limits", flat=True):
        count.update({a.get("country"): 0 for a in limits or [] if a.get("country") in named.by_iso})
    return sorted(count, key=lambda iso3: (-count[iso3], iso3))


def _listed_in(org, iso3: str, named) -> bool:
    """Whether the directory lists the organisation in this country."""
    if (org.marketplace_profile.country_iso3 or "").upper() == iso3:
        return True
    return any(named.find(c) == iso3 for c in org.profile_countries)
