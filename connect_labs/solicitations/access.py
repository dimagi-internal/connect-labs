"""Who may do what to a solicitation -- decided here and nowhere else.

A call is owned by an organisation (``Solicitation.owner_org``). Standing on a
call is one of:

    owner       a member of the owning organisation BY GRANT: edit, publish,
                close, read responses, review, award.
    operator    Django staff who is not a member: platform support. Everything an
                owner may do, recorded as themselves.
    public      everyone else, signed in or not: read listed calls, respond as
                their own organisation.

On a response there is one more: the **respondent**, the user who submitted it.
They read their own response and edit it until it is submitted; they never
review or award it, whatever else they are. The response's **applicant** side
is the respondent plus every member of the organisation it is from
(`is_applicant`): they all read it once it is submitted, and while its call is
open they may amend it (`can_amend_response`) -- on a directory round only where
they would work, since its answers are the Google Form's.

Nobody reviews or awards a response from their own side, with one narrow
exception: a **demonstration** (`can_demonstrate`) -- an explicitly requested
review or award of a `synthetic` response the owner entered on an unlisted
call, flagged on the record, with no mail and no money.

Membership is Supply's (`supply_chain.runner.is_member`): an `OrgMembership`
granted for the organisation, Connect's own membership of an organisation
Connect knows, or a Dimagi address for Dimagi. An organisation being *visible*
in someone's labs context is not membership. An unowned historical round has
no owner, so only staff manage it -- there is no Dimagi fallback.

A marketplace directory round (`is_directory_round`) is owned by Dimagi, which
ran every one of them, but the call itself is a record kept in the LLO Directory
sheet: nobody edits or awards one here. Its owner -- and platform support -- may
read its responses and review them (`can_read_round_responses`,
`readable_round_ids`, `can_review`); everyone else sees the call and how many
answered it, never who answered or what they said.

Every check fails closed: a membership that cannot be established is none.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from django.core.exceptions import PermissionDenied
from django.db.models import F

from connect_labs.labs.models import LabsOrg
from connect_labs.supply_chain import runner

logger = logging.getLogger(__name__)

OWNER = "owner"
OPERATOR = "operator"
PUBLIC = "public"


@dataclass
class Caller:
    """The person asking, shaped like the access objects Supply's checks read.

    `supply_chain.runner.is_member` reads `.user`, and (through
    `supply_chain.identity`) `.request` for the session's Connect organisations,
    falling back to the user's stored Connect token. `program_id` is always
    None: standing on a call comes from its owner, never from a programme.
    """

    user: object = None
    request: object = None
    program_id: object = None
    caller: object = None
    _members: dict = field(default_factory=dict, repr=False)

    @property
    def is_authenticated(self) -> bool:
        return bool(self.user is not None and getattr(self.user, "is_authenticated", False))

    @property
    def user_pk(self):
        return getattr(self.user, "pk", None) if self.is_authenticated else None

    @property
    def is_operator(self) -> bool:
        return self.is_authenticated and runner.is_operator(self.user)

    def is_member(self, org) -> bool:
        """Membership of `org` by grant, cached for the life of this caller."""
        if org is None or not self.is_authenticated:
            return False
        key = org.pk
        if key not in self._members:
            try:
                self._members[key] = bool(runner.is_member(self, org))
            except Exception:  # noqa: BLE001 -- an unknowable membership grants nothing
                logger.info("solicitations: could not establish membership of %s for %s", org, self.user)
                self._members[key] = False
        return self._members[key]


def caller_for(subject) -> Caller:
    """A `Caller` from a request, a user, an existing caller, or None (anonymous)."""
    if isinstance(subject, Caller):
        return subject
    if subject is None:
        return Caller()
    if hasattr(subject, "session") or hasattr(subject, "META"):
        return Caller(user=getattr(subject, "user", None), request=subject)
    return Caller(user=subject)


def is_directory_round(solicitation) -> bool:
    """A marketplace EOI round imported from the LLO Directory sheet.

    Shown read-only as a past call (`past_calls.py`); nobody manages, reviews,
    awards or responds to one from the solicitations side -- staff included,
    and Dimagi's members included. Its owner may read its responses
    (`can_read_round_responses`); the sheet stays the place it is edited.
    """
    from connect_labs.solicitations.local_models import SOURCE_DIRECTORY

    return getattr(solicitation, "source", None) == SOURCE_DIRECTORY


def can_read_round_responses(subject, solicitation) -> bool:
    """Read the submissions to a directory round: a member of its owning
    organisation (Dimagi), or platform support. Never anyone else, and never a
    call that is not a directory round -- those are `can_read_response`'s."""
    if not is_directory_round(solicitation):
        return False
    caller = caller_for(subject)
    if solicitation.owner_org_id and caller.is_member(solicitation.owner_org):
        return True
    return caller.is_operator


def readable_round_ids(subject) -> frozenset:
    """The directory rounds whose submissions this caller may read, by pk.

    One answer per page, so a page that draws on every round (the network, an
    organisation's history) filters by it instead of asking round by round.
    Membership is cached on the caller, so this is one check per owning org.
    """
    from connect_labs.solicitations.local_models import Solicitation

    caller = caller_for(subject)
    if not caller.is_authenticated:
        return frozenset()
    rounds = Solicitation.objects.directory_rounds().select_related("owner_org")
    return frozenset(r.pk for r in rounds if can_read_round_responses(caller, r))


def standing(subject, solicitation) -> str:
    """`owner`, `operator` or `public` on this call. Always `public` on a directory round."""
    if is_directory_round(solicitation):
        return PUBLIC
    caller = caller_for(subject)
    if solicitation.owner_org_id and caller.is_member(solicitation.owner_org):
        return OWNER
    if caller.is_operator:
        return OPERATOR
    return PUBLIC


def can_manage(subject, solicitation) -> bool:
    """Edit, publish, close, read every response, review and award."""
    return standing(subject, solicitation) in (OWNER, OPERATOR)


def can_manage_org(subject, org) -> bool:
    """May create and manage calls owned by `org`."""
    caller = caller_for(subject)
    return org is not None and (caller.is_member(org) or caller.is_operator)


def is_publicly_visible(solicitation) -> bool:
    """Readable by anyone: published (not a draft), and listed.

    The invented demo organisation's calls are the one exception: they are
    unlisted, so they stay out of the directory where someone real might answer
    one, but anyone sent a link (to the call or the demo organisation's page)
    can read them.
    """
    if solicitation.status == "draft":
        return False
    from connect_labs.solicitations import demo

    return bool(solicitation.listed) or demo.is_demo_org(solicitation.owner_org if solicitation.owner_org_id else None)


def is_respondent(subject, response) -> bool:
    caller = caller_for(subject)
    return caller.user_pk is not None and response.submitted_by_id == caller.user_pk


def has_responded(subject, solicitation) -> bool:
    caller = caller_for(subject)
    if caller.user_pk is None:
        return False
    return solicitation.responses.filter(submitted_by_id=caller.user_pk).exists()


def can_read(subject, solicitation) -> bool:
    """See the call itself. A respondent keeps seeing a call that was unlisted after they answered."""
    if is_publicly_visible(solicitation):
        return True
    return can_manage(subject, solicitation) or has_responded(subject, solicitation)


def is_applicant(subject, response) -> bool:
    """The respondent, or a member (by grant) of the organisation the response is from."""
    caller = caller_for(subject)
    if is_respondent(caller, response):
        return True
    return bool(response.llo_entity_id) and caller.is_member(response.llo_entity)


def can_read_response(subject, response) -> bool:
    if is_respondent(subject, response):
        return True
    # The organisation that applied reads what it submitted -- never a
    # colleague's unsent draft, never someone's invented demonstration answer.
    if response.status != "draft" and not response.synthetic and is_applicant(subject, response):
        return True
    if is_directory_round(response.solicitation):
        return can_read_round_responses(subject, response.solicitation)
    # An owner sees what was submitted, never someone's unsent draft.
    return response.status != "draft" and can_manage(subject, response.solicitation)


def can_edit_response(subject, response) -> bool:
    """The respondent, until they submit it."""
    return is_respondent(subject, response) and response.status == "draft"


# A response its call's owner has decided on is no longer the applicant's to change.
_DECIDED_STATUSES = ("awarded", "rejected")


def can_amend_response(subject, response) -> bool:
    """Change a submitted response while its call is still open: the applicant side.

    Never a draft (the respondent finishes that on the respond page), never one
    the owner has decided on, never an invented one, never once the call has
    closed. What may change is `SolicitationsDataAccess.amend_response`'s to say.
    """
    if response.status == "draft" or response.status in _DECIDED_STATUSES:
        return False
    if response.synthetic or not response.solicitation.can_accept_responses:
        return False
    return is_applicant(subject, response)


def _is_own_side(subject, response) -> bool:
    """The respondent; a member of the organisation that responded; or, for a
    member of the owning organisation, a response a colleague submitted --
    whatever name it was submitted under (a typed name proves nothing)."""
    caller = caller_for(subject)
    if is_respondent(caller, response):
        return True
    if response.llo_entity_id and caller.is_member(response.llo_entity):
        return True
    owner_org = response.solicitation.owner_org if response.solicitation.owner_org_id else None
    if response.submitted_by_id and owner_org is not None and caller.is_member(owner_org):
        return Caller(user=response.submitted_by).is_member(owner_org)
    return False


def can_demonstrate(subject, response) -> bool:
    """Review or award a response as a DEMONSTRATION -- the one exception to "never your own side".

    For an agent exercising a call end to end with one identity (ACE's
    `labs_e2e` run: the same person manages the call, belongs to the invented
    winning organisation, and entered its answer). Allowed only when all hold:

    - the response is `synthetic`: the owner entered it and marked it invented
      when it was created (never a response a signed-in person submitted);
    - the call is unlisted, and is not a directory round;
    - the caller manages the call (owner or platform support).

    The caller asks for it explicitly (`demonstration=True` on the review or
    award), the record carries the flag, and a demonstration award sends no
    mail and allocates no fund (`data_access.award_response`).
    """
    solicitation = response.solicitation
    return (
        bool(getattr(response, "synthetic", False))
        and response.submitted_by_id is None
        and not is_directory_round(solicitation)
        and not solicitation.listed
        and can_manage(subject, solicitation)
    )


def can_read_reviews(subject, solicitation) -> bool:
    """See the reviews of a call's responses: whoever may review them."""
    return can_manage(subject, solicitation) or can_read_round_responses(subject, solicitation)


def can_review(subject, response, *, demonstration: bool = False) -> bool:
    """Owner or operator of the call -- and never on their own response.

    A directory round is reviewed by whoever may read its responses: the round
    is decided outside labs, but the reading and scoring happen here.
    `demonstration=True` asks for a demonstration review instead, allowed only
    as `can_demonstrate` says (and then whichever side the caller is on).
    """
    if demonstration:
        return can_demonstrate(subject, response)
    if is_directory_round(response.solicitation):
        allowed = can_read_round_responses(subject, response.solicitation)
    else:
        allowed = can_manage(subject, response.solicitation)
    return allowed and not _is_own_side(subject, response)


def can_open_review(subject, solicitation) -> bool:
    """Open a call's Review tab (criteria -> AI review -> AI analysis -> human review).

    One review experience for both kinds of call: a directory round's, for whoever
    may read its responses (`can_read_round_responses`), and an owned call's, for
    whoever manages it (`can_manage`: the owning organisation's members and platform
    support). Never anyone else -- an owned call's responses are confidential to its
    owner, and a signed-in user who does not manage the call gets a 404, as if the
    page did not exist.
    """
    if is_directory_round(solicitation):
        return can_read_round_responses(subject, solicitation)
    return can_manage(subject, solicitation)


def manager_unconfirmed(subject, solicitation) -> bool:
    """Whether "may not manage this call" might be wrong because Connect could not be asked.

    Membership of an organisation Connect knows is read from Connect's org list
    (`/export/opp_org_program_list/`). Where that fetch fails (a timeout on the worker,
    with no session to read it from), `is_member` fails closed and says no -- which is
    right for access, and wrong to report as "no such call". This says when a refusal
    may be that: True if the owner is a Connect-known organisation and the caller's
    Connect organisations cannot be read, or can be read now and include it (the
    earlier answer was the failure). Never grants anything: callers report a retryable
    error instead of NOT_FOUND, and still refuse.
    """
    from connect_labs.supply_chain.identity import caller_org_ids

    caller = caller_for(subject)
    org = solicitation.owner_org if getattr(solicitation, "owner_org_id", None) else None
    if org is None or not caller.is_authenticated or caller.is_operator:
        return False
    if org.slug == runner.DIMAGI_ORG_SLUG or org.labs_only or org.connect_organization_id is None:
        return False
    try:
        ids = caller_org_ids(caller)
    except Exception:  # noqa: BLE001 -- could not ask: that is the case this names
        return True
    return ids is None or org.connect_organization_id in ids


def reviewable_call(subject, slug: str):
    """The call or directory round with this slug, if `subject` may open its review; else None.

    None both when there is no such call and when the caller may not review it, so
    a caller cannot tell an owned call they do not manage from one that does not exist.
    """
    from connect_labs.solicitations.local_models import Solicitation

    call = Solicitation.objects.select_related("owner_org").filter(slug=slug).first() if slug else None
    return call if call is not None and can_open_review(subject, call) else None


def can_set_round_criteria(subject, solicitation) -> bool:
    """Write a directory round's evaluation criteria: whoever reviews it."""
    return can_read_round_responses(subject, solicitation)


def can_award(subject, response, *, demonstration: bool = False) -> bool:
    """Never on a directory round: those are decided, and contracted, outside labs.

    `demonstration=True` asks for a demonstration award (`can_demonstrate`). A
    synthetic response is never given any other kind: an invented answer must
    not become a real award, whoever awards it.
    """
    if demonstration:
        return can_demonstrate(subject, response)
    if getattr(response, "synthetic", False):
        return False
    return can_manage(subject, response.solicitation) and not _is_own_side(subject, response)


def require(allowed: bool, message: str) -> None:
    """Raise `PermissionDenied(message)` unless `allowed`."""
    if not allowed:
        raise PermissionDenied(message)


def manageable_orgs(subject) -> list[LabsOrg]:
    """Organisations whose calls this caller may manage, by name.

    Candidates are gathered cheaply -- grants, the Connect organisations the
    caller belongs to (fetched once), Dimagi -- and each is then kept only if
    the caller `is_member` of it, so this list and every per-call check agree
    (a membership row on Dimagi is not Dimagi membership; a Dimagi address is).
    Staff manage every organisation that owns a call, so their workspace
    switcher lists those too.
    """
    from connect_labs.marketplace.models import OrgMembership
    from connect_labs.utils.dimagi_user import is_dimagi_user

    caller = caller_for(subject)
    if not caller.is_authenticated:
        return []
    # A grant counts only for the organisation it was made for: a merge can
    # move `org` underneath a membership (`OrgMembership.granted_for_org_id`).
    ids = set(
        OrgMembership.objects.filter(user=caller.user, org_id=F("granted_for_org_id")).values_list("org_id", flat=True)
    )
    connect_ids = _connect_org_ids(caller)
    if connect_ids:
        ids |= set(
            LabsOrg.objects.filter(connect_organization_id__in=connect_ids, labs_only=False).values_list(
                "pk", flat=True
            )
        )
    if is_dimagi_user(caller.user):
        ids.add(runner.dimagi_org().pk)
    orgs = [org for org in LabsOrg.objects.filter(pk__in=ids).order_by("name") if caller.is_member(org)]
    if caller.is_operator:
        from connect_labs.solicitations.local_models import Solicitation

        owners = set(Solicitation.objects.calls().exclude(owner_org=None).values_list("owner_org_id", flat=True))
        return list(LabsOrg.objects.filter(pk__in=owners | {org.pk for org in orgs}).order_by("name"))
    return orgs


def member_orgs(subject) -> list[LabsOrg]:
    """Organisations the caller belongs to by grant -- who they may respond as.

    `manageable_orgs` minus what staff manage only as platform support.
    """
    caller = caller_for(subject)
    return [org for org in manageable_orgs(caller) if caller.is_member(org)]


def _connect_org_ids(caller) -> set[int]:
    from connect_labs.supply_chain.identity import caller_org_ids

    try:
        return set(caller_org_ids(caller) or ())
    except Exception:  # noqa: BLE001 -- unknowable membership grants nothing
        logger.info("solicitations: could not read Connect organisations for %s", caller.user)
        return set()


def resolve_org(key) -> LabsOrg | None:
    """A `LabsOrg` by slug, alias, Connect slug or Connect id -- the keys callers hold."""
    if key in (None, ""):
        return None
    if isinstance(key, LabsOrg):
        return key
    text = str(key).strip()
    org = LabsOrg.objects.filter(slug=text).first()
    if org is not None:
        return org
    if text.isdigit():
        org = LabsOrg.objects.filter(connect_organization_id=int(text)).first()
        if org is not None:
            return org
    org = LabsOrg.objects.filter(connect_organization_slug=text).first()
    if org is not None:
        return org
    return LabsOrg.objects.filter(aliases__contains=[text]).first()


def caller_org_tree(subject) -> dict:
    """The caller's Connect organisations / programmes / opportunities ({} if unknowable).

    From the session when there is a request (`labs.context.get_org_data`,
    which folds in labs-only programmes the caller may see), else from the
    user's stored Connect token -- the same two routes Supply's identity uses.
    """
    caller = caller_for(subject)
    if not caller.is_authenticated:
        return {}
    request = caller.request
    if request is not None and hasattr(request, "session"):
        from connect_labs.labs.context import get_org_data

        try:
            data = get_org_data(request) or {}
        except Exception:  # noqa: BLE001 -- an unreadable session tells us nothing
            data = {}
        if data.get("programs") or data.get("organizations"):
            return data
    try:
        from connect_labs.labs.connect_tokens import get_valid_access_token
        from connect_labs.labs.integrations.connect.oauth import fetch_user_organization_data

        token = get_valid_access_token(caller.user)
        return fetch_user_organization_data(token, owner=getattr(caller.user, "username", None)) or {}
    except Exception:  # noqa: BLE001 -- no token, no tree
        logger.info("solicitations: could not read the Connect org tree for %s", caller.user)
        return {}


def programme_owner(subject, program_id) -> LabsOrg | None:
    """The organisation a programme's calls belong to, before asking who may use it.

    1. the programme's declared running organisation (Supply's `ProgrammeRunner`);
    2. a labs-only programme (id >= 10,000): its synthetic opportunity's labs organisation;
    3. otherwise the programme's Connect organisation, as the caller's own org
       tree names it, matched to a `LabsOrg` by Connect id, then Connect slug.

    Returns None when none of these names one. Whether the caller may create a
    call for the result is `can_manage_org`, asked by the caller of this.
    """
    from connect_labs.labs.synthetic.models import LABS_ONLY_OPP_ID_FLOOR, SyntheticOpportunity

    try:
        program_id = int(program_id)
    except (TypeError, ValueError):
        return None
    org = runner.running_org(program_id)
    if org is not None:
        return org
    if program_id >= LABS_ONLY_OPP_ID_FLOOR:
        from django.db.models import Q

        opp = (
            SyntheticOpportunity.objects.filter(labs_only=True, labs_org__isnull=False)
            .filter(Q(program_id=program_id) | Q(program_id__isnull=True, opportunity_id=program_id))
            .select_related("labs_org")
            .order_by("pk")
            .first()
        )
        return opp.labs_org if opp is not None else None

    org_data = caller_org_tree(subject)
    programme = next(
        (p for p in org_data.get("programs") or [] if str(p.get("id")) == str(program_id)),
        None,
    )
    if programme is None:
        return None
    org_key = programme.get("organization")
    if org_key in (None, ""):
        return None
    entry = next(
        (o for o in org_data.get("organizations") or [] if org_key in (o.get("slug"), o.get("id"))),
        None,
    )
    connect_id = entry.get("id") if entry else (org_key if str(org_key).isdigit() else None)
    if connect_id is not None and str(connect_id).isdigit():
        org = LabsOrg.objects.filter(connect_organization_id=int(connect_id)).first()
        if org is not None:
            return org
    slug = entry.get("slug") if entry else org_key
    if slug and not str(slug).isdigit():
        return (
            LabsOrg.objects.filter(connect_organization_slug=slug).first() or LabsOrg.objects.filter(slug=slug).first()
        )
    return None
