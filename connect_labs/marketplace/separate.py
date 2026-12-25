"""Telling apart two organisations that one name folded into one record.

The other half of `labs.org_merge`: a merge says two rows are one body, this
says one row is two. A person names the answers that belong to the other
organisation; they move with everything recorded on them (reviews, Screen
decisions, area labels and scores hang on the answer itself), and what labs
worked out per organisation (which follow-up is whose, the targeting chain) is
worked out again. All of it or none of it, and a dry run is the same work
rolled back, so what it reports is what would happen.

An import would undo this, since the name and often a contact email still
point at the first organisation, so the answers are marked `separated`, which
`eoi.ingest_round` keeps.
"""

from __future__ import annotations

from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone

from connect_labs.labs.models import LabsOrg
from connect_labs.marketplace import followup_responses
from connect_labs.marketplace.identity import country_code, mint_namesake, recorded_homes
from connect_labs.marketplace.matching import names_agree
from connect_labs.marketplace.models import OrgContact, OrgMembership
from connect_labs.solicitations import access
from connect_labs.solicitations.local_models import (
    CredibilityScore,
    Solicitation,
    SolicitationFollowup,
    SolicitationResponse,
    SolicitationReview,
)


def separate(
    user,
    org: LabsOrg,
    response_ids: list[int],
    *,
    why: str,
    country: str = "",
    to: LabsOrg | None = None,
    move_members: bool = False,
    dry_run: bool = True,
) -> dict:
    """Move `response_ids` from `org` to `to`, or to a new organisation of its name based in `country`.

    An answer nobody could attribute because two organisations share its name
    can be placed the same way. Raises ValueError for a request that cannot be
    done and PermissionDenied for one this person may not make; either way
    nothing has changed.
    """
    why = (why or "").strip()
    wanted = sorted(set(response_ids or []))
    if not why:
        raise ValueError("say why these are two organisations")
    if not wanted:
        raise ValueError("name the answers to move")
    if (to is None) == (not country):
        raise ValueError("give either an existing organisation, or the country the other one is based in")
    if to is None and country_code(country) is None:
        raise ValueError(f"{country!r} is not a country")
    if to is not None and to.pk == org.pk:
        raise ValueError(f"{org.slug} is the organisation they are already with")
    if org.labs_only or (to is not None and to.labs_only):
        raise ValueError("a labs-only (synthetic) organisation cannot be separated")
    _require_directory_keeper(user)
    if move_members and not access.caller_for(user).is_operator:
        raise PermissionDenied("Only platform support may move members between organisations.")
    _refuse_during_import()

    with transaction.atomic():
        _lock_rounds(wanted)
        responses = _responses(user, org, wanted)
        new = to is None
        target = mint_namesake(org, country) if new else to
        stamp = f"by {_who(user)} on {timezone.localdate().isoformat()}: {why}"
        if new:
            target.notes = f"Separated from {org.slug} {stamp}"
            target.save(update_fields=["notes", "updated_at"])

        for r in responses:
            r.llo_entity = target
            r.match_state = SolicitationResponse.MATCH_SEPARATED
            r.match_basis = f"separated from {org.slug} {stamp}"
            if r.source_row is None and r.llo_entity_name == org.name:
                r.llo_entity_name = target.name  # a sheet row keeps the name it was submitted under
            r.save(update_fields=["llo_entity", "match_state", "match_basis", "llo_entity_name"])
        # The name alone no longer decides, so the answers it did decide are kept where they are.
        SolicitationResponse.objects.directory_rounds().filter(
            llo_entity=org, match_state=SolicitationResponse.MATCH_NAME
        ).update(
            match_state=SolicitationResponse.MATCH_SEPARATED,
            match_basis=f"kept with {org.slug} when {target.slug} was separated from it {stamp}",
        )

        followups = {"moved": 0, "not_linked": 0}
        retired = 0
        for round_ in {r.solicitation for r in responses}:
            both = list(round_.responses.filter(llo_entity__in=[org, target]).values_list("pk", flat=True))
            if not SolicitationFollowup.objects.filter(response_id__in=both).exists():
                continue
            got = followup_responses.relink(round_, both)
            for key in followups:
                followups[key] += got[key]
            if any(got.values()):
                # Read from both organisations' follow-ups: kept as history, to be scored again.
                standing = CredibilityScore.objects.filter(solicitation=round_, response_id__in=both)
                retired += standing.update(superseded_at=timezone.now())
        _split_targeting(org, target, wanted, user)
        members = _move_members(user, org, target, wanted) if move_members else []

        report = {
            "dry_run": dry_run,
            "from": {"slug": org.slug, "name": org.name},
            "to": {"slug": target.slug, "name": target.name, "country": target.country, "new": new},
            "moved": [
                {
                    "response_id": r.pk,
                    "round": r.solicitation.slug,
                    "form": r.source_form,
                    "source_row": r.source_row,
                    "country": r.country_as_submitted,
                }
                for r in responses
            ],
            "left_with_original": org.solicitation_responses.count(),
            "reviews_moved": SolicitationReview.objects.filter(response_id__in=wanted).count(),
            "followups": followups,
            "scores_to_run_again": retired,
            "members_moved": members,
            "check": _left_to_do(org, target, responses, followups, retired, wanted),
        }
        if dry_run:
            transaction.set_rollback(True)

    if not dry_run:
        from connect_labs.marketplace import queries
        from connect_labs.pulse import partner_names

        queries.invalidate()
        partner_names.invalidate()
    return report


def _who(user) -> str:
    return getattr(user, "username", "") or str(user)


def _require_directory_keeper(user) -> None:
    from connect_labs.supply_chain.runner import dimagi_org

    caller = access.caller_for(user)
    if not (caller.is_operator or caller.is_member(dimagi_org())):
        raise PermissionDenied("Only Dimagi members and platform support may separate organisations.")


def _refuse_during_import() -> None:
    from connect_labs.marketplace.importer import LOCK_KEY

    if cache.get(LOCK_KEY):
        raise ValueError("a marketplace import is running and would write over this; try again when it is done")


def _lock_rounds(wanted) -> None:
    """Lock these answers' rounds before the answers, the order `credibility._save` and the import take."""
    rounds = SolicitationResponse.objects.filter(pk__in=wanted).values("solicitation_id")
    list(Solicitation.objects.select_for_update(no_key=True).only("pk").filter(pk__in=rounds).order_by("pk"))


def _responses(user, org, wanted) -> list[SolicitationResponse]:
    """The answers to move, locked, or the first reason one of them may not be."""
    found = {
        r.pk: r
        for r in SolicitationResponse.objects.select_for_update(of=("self",))
        .select_related("solicitation__owner_org")
        .defer("responses")
        .filter(pk__in=wanted)
    }
    for pk in wanted:
        r = found.get(pk)
        # One this person may not read is answered as one that does not exist.
        if r is None or not access.can_open_review(user, r.solicitation):
            raise ValueError(f"no answer {pk}")
        unplaced = r.llo_entity_id is None and r.match_state == SolicitationResponse.MATCH_UNMATCHED
        if r.llo_entity_id != org.pk and not (unplaced and r.org_name and names_agree(r.org_name, org.name)):
            raise ValueError(f"answer {pk} is not one of {org.slug}'s")
        if r.match_state == SolicitationResponse.MATCH_HUMAN:
            raise ValueError(
                f"answer {pk} was placed by the directory sheet's EOI Response Mapping tab, which the next "
                "import would apply again; change or remove its row there, import, and try again"
            )
        if r.status in ("draft", "awarded"):
            raise ValueError(f"answer {pk} is {r.status}, so whose it is cannot be changed here")
    return [found[pk] for pk in wanted]


def _split_targeting(org, target, wanted, user) -> None:
    """Move what the answers said about where to work, and give each organisation its own chain."""
    from connect_labs.solicitations.targeting import refresh_service_areas
    from connect_labs.solicitations.targeting_models import TargetingSubmission

    mine = TargetingSubmission.objects.filter(org=org, response_id__in=wanted)
    kinds = set(mine.values_list("programme", "synthetic"))
    if not kinds:
        return
    mine.update(org=target)
    for programme, synthetic in kinds:
        chains = TargetingSubmission.objects.filter(
            org__in=[org, target], programme=programme, synthetic=synthetic
        ).order_by("submitted_at", "pk")
        chains.update(supersedes=None)
        for owner in (org, target):
            previous = None
            for submission in chains.filter(org=owner):
                submission.supersedes = previous
                submission.save(update_fields=["supersedes"])
                previous = submission
    for owner in (org, target):
        refresh_service_areas(owner, user=user)


def _move_members(user, org, target, wanted) -> list[str]:
    """Move the members who sent the moved answers and none of the ones that stay."""
    sent = SolicitationResponse.objects.filter(pk__in=wanted).exclude(submitted_by=None).values("submitted_by")
    stayed = org.solicitation_responses.exclude(submitted_by=None).values("submitted_by")
    moved = []
    rows = OrgMembership.objects.filter(org=org, user__in=sent).exclude(user__in=stayed).select_related("user")
    for membership in rows:
        OrgMembership.objects.get_or_create(
            org=target,
            user=membership.user,
            defaults={"role": membership.role, "added_by": user if getattr(user, "pk", None) else None},
        )
        membership.delete()
        moved.append(membership.user.username)
    return moved


def _left_to_do(org, target, responses, followups, retired, wanted) -> list[str]:
    """What this could not settle, in words, for the person who asked."""
    out = []
    emails = {e.strip().lower() for r in responses for e in (r.submitted_by_email or "").split(",") if e.strip()}
    contacts = sum(1 for c in OrgContact.objects.filter(org=org) if c.email.lower() in emails)
    if contacts:
        out.append(
            f"{contacts} of {org.slug}'s directory contacts sent the moved answers. Contacts come from the "
            f"directory sheet: file them there under {target.name!r}, with a row for it on the Organizations "
            "tab, or their next answer goes to the first organisation."
        )
    if not recorded_homes(org):
        out.append(f"{org.slug} has no country on file; record where it is based.")
    if followups["not_linked"]:
        out.append(
            f"{followups['not_linked']} follow-up(s) gave only the shared name and are now not linked; "
            "link each with marketplace_round_followup_link."
        )
    if retired:
        out.append(f"{retired} credibility score(s) read both organisations' follow-ups; score the round again.")
    members = OrgMembership.objects.filter(
        org=org, user__in=SolicitationResponse.objects.filter(pk__in=wanted).values("submitted_by")
    ).count()
    if members:
        out.append(f"{members} member(s) of {org.slug} sent the moved answers; platform support can move them.")
    return out
