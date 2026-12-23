"""A directory name in, a stable ``LabsOrg`` out.

The importer runs daily over a sheet people edit by hand, so the same
organisation arrives repeatedly with incidental differences — a trailing space,
a changed capitalisation, an accent typed two ways. Any of those forking a new
row would duplicate the registry within a week, so the slug is normalised hard.

What it does NOT do is merge. Two different names that normalise close to each
other stay two rows, and a slug collision is resolved by suffixing rather than
by reuse: merging two organisations on the strength of a truncated string folds
two histories together, and ``LabsOrg``'s own matching rules already refuse that
for exactly this reason.

One name can also be two organisations in two countries. When the caller gives
the country the organisation is BASED in (never one it merely works in) and the
one on file is known to be based elsewhere, the newcomer is a row of its own,
named "<name> (<country>)". An unknown country never splits.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata

from connect_labs.labs.models import LABS_ONLY_ORG_PREFIX, LabsOrg
from connect_labs.marketplace.countries import country_to_iso3
from connect_labs.microplans.core import iso as iso_codes

SLUG_MAX = 120


def _strip_accents(value: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", value) if not unicodedata.combining(c))


def slug_for(name: str) -> str:
    """A deterministic handle for an organisation name.

    Deterministic is the whole requirement: the same name must give the same
    slug on every run, on every machine, forever. A hash of the name would also
    be deterministic, but a readable slug is what makes a row identifiable in
    the admin and in a URL.
    """
    base = _strip_accents((name or "").strip().lower())
    base = re.sub(r"[^a-z0-9]+", "-", base).strip("-")
    if not base:
        # A name of pure punctuation still needs a handle. Hash the original so
        # two such rows do not collide on one shared fallback.
        digest = hashlib.sha1((name or "").encode("utf-8")).hexdigest()[:10]
        return f"org-{digest}"
    if base.startswith(LABS_ONLY_ORG_PREFIX):
        # Reserved for labs-only organisations (labs.synthetic.org_tree): a company
        # registering as "Labs Synthetic X" must not land on a labs-only key.
        base = f"org-{base}"
    return base[:SLUG_MAX].rstrip("-")


def country_code(country: str) -> str | None:
    """ISO alpha-2 for a code or a country name, or None when it is not a country."""
    country = (country or "").strip()
    return iso_codes.to_alpha2(country) or iso_codes.to_alpha2(country_to_iso3(country) or "")


def recorded_homes(org: LabsOrg) -> set[str]:
    """Where `org` is on file as based: its own country, and a head office the directory placed in a town.

    Both, because either may be the corrected one. A location no finer than a
    country or region comes from where it works, so it says nothing here.
    """
    homes = {country_code(org.country)}
    profile = getattr(org, "marketplace_profile", None)
    if profile is not None and profile.location_precision == "city":
        homes.add(country_code(profile.country_iso3))
    return homes - {None}


def based_elsewhere(org: LabsOrg, country: str) -> bool:
    """Whether `org` is known to be based in another country than `country`.

    False whenever either side is unknown. Also False when the only home known
    is the directory's head office and `org` works in `country`: that is as
    likely its local office as a namesake (`quality.same_name_two_countries`
    shows it to a person).
    """
    home, homes = country_code(country), recorded_homes(org)
    if not home or not homes or home in homes:
        return False
    profile = getattr(org, "marketplace_profile", None)
    if not country_code(org.country) and profile is not None:
        return home not in {country_code(c) for c in profile.countries or []}
    return True


def name_in_country(name: str, country: str) -> str:
    """What a second organisation of this name is called: "<name> (<country>)"."""
    suffix = f" ({iso_codes.country_name(country_code(country) or '') or country})"
    return name[: LabsOrg._meta.get_field("name").max_length - len(suffix)] + suffix


def _slot_for(name: str, country: str = "") -> tuple[str, str, LabsOrg | None]:
    """(slug, name to file under, organisation already there) for a name and its home country.

    The namesake is looked for by its own name, not by its stored country, so
    the same row finds it again after someone corrects that country, and in
    whichever order the rows arrive.
    """
    slug, org = _named(name)
    home = country_code(country)
    if not home or (org is not None and home in recorded_homes(org)):
        return slug, name, org
    own_name = name_in_country(name, home)
    own_slug, own = _named(own_name)
    if own is None:
        # Merged away by a person, who said the two are one: `org_merge` keeps the slug as an alias.
        own = LabsOrg.objects.real().filter(aliases__contains=[own_slug]).first()
    if own is not None or (org is not None and based_elsewhere(org, home)):
        return own_slug, own_name, own
    return slug, name, org


def _named(name: str) -> tuple[str, LabsOrg | None]:
    """The slug this name owns, and the organisation already holding it, if any.

    Two different names normalised onto one slug — which truncation makes
    likely for long names — do not share a row: the newcomer gets its own,
    suffixed slug rather than being folded into an organisation it is not.
    """
    slug = slug_for(name)
    org = LabsOrg.objects.filter(slug=slug).first()
    if org is not None and org.name.strip().lower() != name.lower():
        digest = hashlib.sha1(name.encode("utf-8")).hexdigest()[:6]
        slug = f"{slug[: SLUG_MAX - 7]}-{digest}"
        org = LabsOrg.objects.filter(slug=slug).first()
    return slug, org


def find_org(name: str, *, country: str = "") -> LabsOrg | None:
    """The organisation this name already refers to, or None. Writes nothing.

    `country` is where it is based; a namesake based elsewhere is not it.

    The read half of `ensure_org`, for callers that must not rename an
    organisation on the way past -- supply links a supplier to a company, and
    a company Connect names is not supply's to rename.
    """
    return _slot_for((name or "").strip(), country)[2]


def mint_org(name: str, *, country: str = "") -> LabsOrg:
    """A new organisation for a name `find_org` found nothing for."""
    name = (name or "").strip()
    slug, name, existing = _slot_for(name, country)
    if existing is not None:
        return existing
    return LabsOrg.objects.create(slug=slug, name=name, country=country)


def mint_namesake(org: LabsOrg, country: str) -> LabsOrg:
    """A second organisation of `org`'s name, based in `country`; `OrgExists` when there is one.

    For a person who has decided they are two (`marketplace.separate`), so what
    is on file about `org`'s own country does not matter here.
    """
    name = name_in_country(org.name, country)
    slug, existing = _named(name)
    if existing is not None:
        raise OrgExists(f"“{existing.name}” is already on file as {existing.slug}; name it instead")
    # An earlier merge said the two were one, and left this slug as the way to find it.
    for merged in LabsOrg.objects.real().filter(aliases__contains=[slug]):
        merged.aliases = [alias for alias in merged.aliases if alias != slug]
        merged.save(update_fields=["aliases", "updated_at"])
    return LabsOrg.objects.create(slug=slug, name=name, country=country_code(country) or "")


class OrgExists(ValueError):
    """A new organisation was asked for under a name one already answers to."""


def taken_by(name: str) -> LabsOrg | None:
    """An organisation this name already refers to, however it is punctuated.

    Stricter than `find_org`, for the one caller that must never create a
    second row: a self-registration. "Acme Ltd." and "ACME Ltd" are one
    company, and so is a name an organisation carries as its short name or an
    alias. Compared on the normalised slug, over every organisation -- a
    registration is rare and a duplicate is expensive to undo.
    """
    key = slug_for(name)
    for org in LabsOrg.objects.real().only("pk", "slug", "name", "short_name", "aliases"):
        names = [org.name, org.short_name, *(org.aliases or [])]
        if org.slug == key or any(n and slug_for(n) == key for n in names):
            return org
    return None


def mint_new_org(name: str, *, country: str = "") -> LabsOrg:
    """A brand-new organisation, or `OrgExists` -- never an existing row.

    `mint_org` returns the organisation already holding the name, which is
    right for linking and wrong for registering: two people registering one
    name at once would otherwise both pass the form's check and the second
    would become an admin of the first's organisation. The unique slug is the
    lock; losing the race is a refusal, not a merge.
    """
    from django.db import IntegrityError, transaction

    name = (name or "").strip()
    if taken_by(name) is not None:
        raise OrgExists(f"“{name}” is already on file")
    try:
        with transaction.atomic():
            return LabsOrg.objects.create(slug=slug_for(name), name=name, country=country)
    except IntegrityError:
        raise OrgExists(f"“{name}” is already on file")


def ensure_org(name: str, *, short_name: str = "", country: str = "") -> LabsOrg:
    """Find or create the organisation this directory name refers to.

    Identity fields are only ever written when a value is supplied. A cleared
    cell in the sheet must not blank a value another source filled in — an
    import should add knowledge, never subtract it.

    `country` is where it is based: another one is another organisation
    (`_slot_for`), so it fills a blank and never replaces a recorded one.
    """
    slug, name, org = _slot_for((name or "").strip(), country)

    if org is None:
        return LabsOrg.objects.create(slug=slug, name=name, short_name=short_name, country=country)

    updates = {}
    if short_name and org.short_name != short_name:
        updates["short_name"] = short_name
    if country and not org.country:
        updates["country"] = country
    if org.name != name and org.name.strip().lower() == name.lower():
        updates["name"] = name
    if updates:
        for field, value in updates.items():
            setattr(org, field, value)
        org.save(update_fields=[*updates, "updated_at"])
    return org
