"""Who is writing, derived from who is signed in.

Every provenance-bearing row records `recorded_by_org` and a `source`
(design doc section 17.3), because a fact we did not witness is a claim and a
claim is worth only as much as its claimant. Until now both arrived **in the
payload**, which means a caller could assert any of them: a partner could
record a receipt as though we had witnessed it, and nothing in the system
would know. A self-asserted assertion carries no weight, so provenance has to
be derived from the session rather than accepted from the request body.

The derivation is org membership, and it needs no new grant mechanism.
Connect already knows which organisations a user belongs to, labs already
carries that list, and `LabsOrg` already joins on both of Connect's keys
(design doc section 27). So "which organisation is this caller acting for" is a join,
not a new concept.

Three ways in, and each knows the user:

  - a web screen and the HTTP API sit behind `login_required`, so the orgs are
    on the session already and resolution costs nothing;
  - an MCP tool handler is passed `user`, and its Connect token fetches the
    same list -- cached with a TTL, so a write does not mean a round trip;
  - a management command has no user at all. It must be TOLD which
    organisation it acts as, because a caller that cannot say who it is has no business
    writing provenance. That is a refusal, not a fallback.
"""

import logging
import re
from dataclasses import dataclass

from connect_labs.labs.models import LabsOrg
from connect_labs.utils.dimagi_user import is_dimagi_user

logger = logging.getLogger(__name__)

# How a fact reached us implies how much it is worth. `we_recorded` is not a
# default -- it is what is TRUE when the programme's own people enter something,
# and it is only reachable by the programme itself: a member of the
# organisation that RUNS it (`runner`), or platform support acting for it.
# `agency` and `supplier` are deliberately absent: an agency's report is not a
# partner's, and SOURCES has no term for it, so those callers state their
# source rather than have one guessed.
#
# Dimagi used to be "the programme" everywhere, by slug. It is now one
# organisation that runs programmes (#2458); these names stay importable.
from connect_labs.supply_chain.runner import DIMAGI_ORG_SLUG, dimagi_org  # noqa: E402,F401


def source_for(standing) -> str:
    """How a fact from this caller reached us: first-hand for the programme, reported otherwise.

    Derived from WHO is acting in THIS programme rather than from a field on
    the organisation. It used to read `Party.kind`, and then `org.slug ==
    "dimagi"` -- both made "is the programme" a property of an organisation,
    which is not true of any organisation operating in more than one programme.
    """
    return "we_recorded" if standing.is_programme else "partner_reported"


class IdentityUnresolved(ValueError):
    """The caller cannot be attributed to an organisation.

    A `ValueError` because that is what it is: the request cannot be carried
    out as sent. It subclassed `Exception`, and the HTTP dispatch maps only
    `jsonschema.ValidationError` and `ValueError` to 400 -- so every refusal
    here was a 500, and the message naming the fix never reached anybody.
    Found by attaching a document on labs, before any organisation existed.

    Raised rather than returned so a write cannot proceed on a shrug. The
    message names what would fix it, because the two causes need different
    fixes: a user whose organisation is not on file, and a command that was
    not told which organisation it speaks for.
    """


def _as_org_id(value):
    """An organisation id as an integer, or None for a synthetic slug."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def caller_org_slugs(organizations) -> set[str]:
    """The organisation slugs the caller belongs to.

    Collected alongside the integer ids because `LabsOrg` matches on either,
    and a labs-only organisation has ONLY a slug. Reading just the integers
    is what made a synthetic organisation unmatchable and pushed an importer
    into inventing a local row for it.
    """
    return {org["slug"] for org in organizations or [] if org.get("slug")}


def _integer_org_ids(organizations) -> set[int]:
    """The organisation ids that could match a row.

    Labs folds labs-only synthetic opportunities into the user's organisation
    list with `"id"` set to a SLUG rather than an integer (see
    `labs/context.py`, `_merge_labs_only_opps`), so this list is not uniformly
    typed. `LabsOrg.connect_organization_id` is an integer, so a slug can
    never match one -- it is skipped rather than coerced, and coercing it is
    what made every provenance write by a user entitled to see synthetic
    opportunities a 500.

    A user whose organisations are ALL synthetic therefore resolves to the
    empty set, which is honest: they belong to nothing on file, and the
    stamping layer turns that into a refusal naming `org_upsert`.
    """
    ids = set()
    for org in organizations or []:
        raw = org.get("id")
        if isinstance(raw, bool) or raw is None:
            continue
        try:
            ids.add(int(raw))
        except (TypeError, ValueError):
            continue
    return ids


def _caller_organizations(access):
    """The caller's Connect organisations, or None if unknowable.

    None and the empty list mean different things and must not be conflated.
    None is "there is nobody to ask" -- a management command, or a fetch that
    failed. The empty list is "we asked, and this user belongs to nothing",
    which is a real answer and a refusal.

    Returns the raw entries rather than ids, because an organisation is
    matched on either key and a labs-only one has only a slug.
    """
    request = getattr(access, "request", None)
    if request is not None:
        # Session route: the orgs were fetched at login and include labs-only
        # synthetic orgs for users entitled to them, which is why this goes
        # through get_org_data rather than reading the session directly.
        from connect_labs.labs.context import get_org_data

        org_data = get_org_data(request) or {}
        if "organizations" in org_data:
            return org_data["organizations"]
        # A request whose session carries no organisation list at all is not
        # evidence that the user belongs to nothing -- an expired or
        # half-built session looks exactly like this. Fall through to the
        # token rather than reporting a permission fact we have not
        # established.

    user = getattr(access, "user", None)
    if user is None:
        return None

    from connect_labs.labs.connect_tokens import get_valid_access_token
    from connect_labs.labs.integrations.connect.oauth import fetch_user_organization_data

    try:
        token = get_valid_access_token(user)
    except Exception:
        logger.info("supply identity: no usable Connect token for %s", getattr(user, "username", user))
        return []
    org_data = fetch_user_organization_data(token, owner=getattr(user, "username", None))
    if org_data is None:
        # A network blip is not a revoked permission, so say nothing is known
        # rather than reporting a permission fact we have not established.
        return None
    return org_data.get("organizations") or []


def caller_org_ids(access) -> set[int] | None:
    """The integer organisation ids the caller belongs to, or None."""
    organizations = _caller_organizations(access)
    return None if organizations is None else _integer_org_ids(organizations)


def resolve_org(access, prefer_id=None):
    """The caller's OWN organisation -- who they are, whatever programme this is.

    Not who they act for: in a programme their organisation runs, that is the
    running organisation (`acting_org`). Two rules, and no third for demo data:

      1. A Dimagi address belongs to Dimagi -- Dimagi's people are spread
         across many Connect organisations, and labs has always recognised
         them by domain. That makes them Dimagi, not the programme.
      2. Anyone else acts for the organisation they belong to, matched on
         `LabsOrg`'s own rule: the Connect id where there is one, the slug
         where there is not.

    `prefer_id` settles a caller who belongs to more than one organisation
    here: it is honoured only when it is one of theirs.

    The slug half matters. A labs-only organisation has no integer id, so an
    earlier version could never match one and no number of local rows would
    have fixed it.
    """
    user = getattr(access, "user", None)
    if user is not None and is_dimagi_user(user):
        return dimagi_org()

    organizations = _caller_organizations(access)
    if not organizations:
        return None

    # Each entry's id and slug describe ONE organisation, so they are tested
    # together. Tested independently, a caller's organisation 999 could match
    # a linked row through some OTHER organisation's stale slug, and the
    # record would be attributed to a body the caller has nothing to do with.
    pairs = [(_as_org_id(entry.get("id")), entry.get("slug")) for entry in organizations]
    pairs = [(i, s) for i, s in pairs if i is not None or s]
    if not pairs:
        return None

    candidates = [
        org for org in LabsOrg.objects.all() if any(org.matches(organization_id=i, slug=s) for i, s in pairs)
    ]
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]
    chosen = [org for org in candidates if prefer_id is not None and org.pk == _as_org_id(prefer_id)]
    if chosen:
        return chosen[0]
    raise IdentityUnresolved(
        "this caller belongs to more than one organisation acting here "
        f"({', '.join(sorted(o.slug for o in candidates))}), so one cannot be chosen "
        "for them. Pass recorded_by_org_id to say which."
    )


# Sources that assert first-hand knowledge. Only the programme's own staff and
# a document can carry them; a partner claiming `we_recorded` would be
# claiming that WE witnessed what they are telling us.
WITNESSED_SOURCES = {"we_recorded", "document"}


def acting_org(access, prefer_id=None):
    """The organisation this caller acts for IN THIS PROGRAMME.

    The programme itself -- a member of its running organisation, or platform
    support -- acts for the running organisation. Anyone else acts for their own.
    """
    from connect_labs.supply_chain.runner import standing

    held = standing(access)
    if held.is_programme and held.runner is not None:
        return held.runner
    return resolve_org(access, prefer_id=prefer_id)


def takes_provenance(operation) -> bool:
    """Whether this operation writes a row that records who said so.

    Read off the schema rather than listed here, so an operation added later
    is covered without anyone remembering to add it. Provenance is compulsory
    below the contract (section 17.3), so procurement writes -- suppliers,
    tenders, quotes, outreach -- are untouched by any of this.
    """
    if not operation.is_write:
        return False
    data = (operation.input_schema.get("properties") or {}).get("data") or {}
    return "recorded_by_org_id" in (data.get("properties") or {})


def stamp_provenance(access, operation, payload: dict) -> dict:
    """Fill in who recorded this, and refuse a claim the caller cannot make.

    Returns the payload to dispatch. Three cases, and the distinction between
    the last two is the whole point:

      - the operation records no provenance: untouched.
      - the caller is UNKNOWABLE (a management command, no user, nobody to
        ask): untouched. Such a caller must declare its own organisation, and the
        commands that write provenance already do. Refusing here would turn a
        missing argument into a permission error.
      - the caller is KNOWABLE: the row is attributed to the organisation it
        acts for, and a claim it is not entitled to make is refused.

    The asymmetry between us and a partner is deliberate and is not a
    privilege: we record a partner's receipt on their behalf routinely -- that
    is what `partner_reported` is for -- so the programme's own staff may
    attribute a row to another organisation. A partner may not, because a partner
    attributing a row to us would make its own claim read as first-hand, which
    is the substitution provenance exists to prevent.
    """
    if not takes_provenance(operation):
        return payload

    # Only a caller with NO USER AT ALL is left to declare its own organisation --
    # a management command, run by an operator with a shell. A signed-in
    # caller whose organisations could not be read is refused.
    #
    # These were conflated: `caller_org_ids` returns None both for "nobody to
    # ask" and for "the org fetch failed", so a network blip made a signed-in
    # user unknowable and their payload-supplied `recorded_by_org_id` and
    # `source` were taken at face value. That is self-attribution, which is
    # the one thing this function exists to stop.
    if getattr(access, "user", None) is None and getattr(access, "request", None) is None:
        return payload

    data = payload.get("data")
    if not isinstance(data, dict):
        return payload

    from connect_labs.supply_chain.runner import OPERATOR, standing

    held = standing(access)
    claimed_org_id = data.get("recorded_by_org_id")
    claimed_source = data.get("source")
    org = (
        held.runner if held.is_programme and held.runner is not None else resolve_org(access, prefer_id=claimed_org_id)
    )
    if org is None:
        raise IdentityUnresolved(
            "this caller acts for no organisation in this program, so a record "
            "cannot be attributed to anyone. Add the organisation with org_upsert and "
            "set its connect_organization_id, or call as a member of one."
        )

    # Being the programme is a fact about who is acting HERE -- a member of the
    # organisation that runs this programme, or support acting for it -- not a
    # property an organisation carries into every programme it appears in.
    is_programme = held.is_programme

    if claimed_org_id is not None and int(claimed_org_id) != org.pk and not is_programme:
        raise IdentityUnresolved(
            f"{org.name} cannot record this against another organisation. Omit "
            "recorded_by_org_id and it will be attributed to you."
        )
    if claimed_source in WITNESSED_SOURCES and not is_programme:
        raise IdentityUnresolved(
            f"{org.name} cannot record {claimed_source!r}, which asserts first-hand "
            "knowledge. Use 'partner_reported', or attach a document."
        )

    if held.role == OPERATOR and not claimed_source:
        # Support typing something in for a programme is not the programme's own
        # people seeing it, so nothing is presumed first-hand on their behalf.
        raise IdentityUnresolved(
            "you are acting as platform support in this program, so say how this reached you: "
            "pass source (e.g. 'partner_reported', 'supplier_reported' or 'document')."
        )
    data = dict(data)
    data.setdefault("recorded_by_org_id", org.pk)
    data.setdefault("source", source_for(held))
    return {**payload, "data": data}


def find_or_mint_supplier_org(name: str, *, country: str = "", connect_organization_id=None):
    """The company a supplier's name and Connect id describe, minting one if none.

    Resolved the way `LabsOrg` says identity resolves: the Connect id first,
    because it is the identity; then the one organisation with exactly this
    name; then the organisation the name's slug already belongs to. Failing
    all three, a new organisation -- "local for good" in the procurement
    design's words: a manufacturer that quotes us has no reason to be a
    Connect org, and is a complete organisation without one. A minted
    organisation carries a Connect id only when the caller gave one.
    """
    from connect_labs.marketplace.identity import based_elsewhere, find_org, mint_org, slug_for

    if connect_organization_id:
        linked = LabsOrg.objects.filter(connect_organization_id=connect_organization_id).first()
        if linked is not None:
            return linked
    if not (name or "").strip():
        raise ValueError("a supplier needs a name, or the id of the organisation it is")
    # The same name exactly (ignoring case) is the same company -- an org
    # recorded as "Harmattan Health Supplies" under the slug `harmattan` is the
    # supplier of that name, not a second one. Only an exact name, and only
    # when it picks out one organisation: "Nutriset" and "Nutriset Nigeria"
    # stay two. When two organisations share the name, the one holding the
    # name's own slug is the one this name has always resolved to. A supplier's
    # country is where the company is based (`countries_served` is where it
    # sells), so a namesake known to be based elsewhere is not it.
    named = list(LabsOrg.objects.real().filter(name__iexact=name.strip())[:2])
    org = find_org(name, country=country)
    if (org is None or org.labs_only) and len(named) == 1 and not based_elsewhere(named[0], country):
        org = named[0]
    if org is None:
        # A name somebody merged away. `org_merge` keeps the merged row's slug
        # as an alias on the survivor precisely so a lookup by that name still
        # finds it -- and a re-run of the tracker import is exactly that
        # lookup. Without this it minted the duplicate straight back.
        aliased = list(LabsOrg.objects.real().filter(aliases__contains=[slug_for(name)])[:2])
        if len(aliased) == 1:
            org = aliased[0]
    if org is None:
        org = mint_org(name, country=country)
    if connect_organization_id and org.connect_organization_id not in (None, connect_organization_id):
        # Same name, different Connect identity: two organisations, and
        # which one was meant is not ours to guess.
        raise ValueError(
            f"“{org.name}” is already Connect organisation {org.connect_organization_id}, "
            f"not {connect_organization_id} -- name the organisation by its id instead"
        )
    if connect_organization_id and org.connect_organization_id is None:
        org.connect_organization_id = connect_organization_id
        org.save(update_fields=["connect_organization_id", "updated_at"])
    return org


# Accounts that are a machine, not a person. Connect gives a sign-in with no given and family name no
# name at all, and labs then stores the login itself as the user's name (`oauth_views`: `... or username`),
# so "the name is the handle" is true of every such PERSON as well as of a service account. Only the second
# must never sign an email; the first is somebody who has to be able to.
SERVICE_ACCOUNT_HANDLES = frozenset({"ace", "canopy", "canopy-probe"})
SERVICE_ACCOUNT_DOMAINS = frozenset({"dimagi-ai.com"})


def is_service_account(user) -> bool:
    """True for a machine login (the agents' mailboxes, the canopy probe), by handle or by mail domain."""
    username = (user.get_username() or "").strip().lower()
    email = (getattr(user, "email", "") or "").strip().lower()
    local, _, domain = email.partition("@")
    return bool({username, local} & SERVICE_ACCOUNT_HANDLES) or domain in SERVICE_ACCOUNT_DOMAINS


def _readable(handle: str) -> str:
    """A person's handle as a name: "sophie.feintuch" -> "Sophie Feintuch"; one without a break as written."""
    words = [w for w in re.split(r"[._\-\s]+", handle) if w]
    return " ".join(w[:1].upper() + w[1:] for w in words) if len(words) > 1 else handle


def person_name(user) -> str:
    """The signed-in person's own name, or "" when there is no person to sign as.

    `User.name` is free text, and on a shared or service account it holds the
    login itself. Prefilled into "Decided by", that read as though somebody
    called "ace" had made the purchasing decision -- the exact reading the
    field exists to prevent. So a service account's handle is never a name
    (nothing is prefilled; the decider types who decided; a drafted email
    shows a visible "[your name]" rather than signing "ace").

    A PERSON whose Connect profile has no name is different: labs stored their
    login as their name, and refusing it left every email they drafted signed
    "[your name]" (reported on the award emails, 5 Nov 2026). Their login is
    all we know of them, so it signs, written readably.
    """
    if user is None:
        return ""
    name = (getattr(user, "name", "") or "").strip()
    if not name:
        # Not `get_full_name()`: it joins the two halves unconditionally, so a
        # user with both unset reads "None None" -- which would then be
        # prefilled as the person who decided.
        name = " ".join(
            str(part).strip() for part in (getattr(user, "first_name", ""), getattr(user, "last_name", "")) if part
        ).strip()
    handles = {
        (user.get_username() or "").strip().lower(),
        (getattr(user, "email", "") or "").split("@")[0].strip().lower(),
    }
    handles.discard("")
    if not name or name.lower() in handles:
        if is_service_account(user):
            return ""
        # A person with no name on their profile: their login is all there is, and a blank name signs "[your name]".
        login = name or (user.get_username() or "").strip() or (sorted(handles)[0] if handles else "")
        return _readable(login) if login else ""
    return name


# --- the name an email is signed with ----------------------------------------------------------

SIGNED_AS_NAMESPACE = "profile"  # scope_config namespace, user layer: a person's own "sign my emails as"
SIGNED_AS_MAX = 120


@dataclass(frozen=True)
class Signature:
    """What a person's drafted emails are signed with, and whether the page should ask them for a name.

    `source`: "chosen" (the name they set), "profile" (their Connect name, or a login written readably as one),
    "handle" (only a bare login is known: NOT signed, the draft keeps its visible placeholder and the page asks),
    or "none" (a service account, or nothing at all).
    """

    name: str
    source: str
    service_account: bool = False

    @property
    def needs_name(self) -> bool:
        return self.source in ("handle", "none") and not self.service_account


def clean_signed_as(raw) -> str:
    """A name to sign with: one line of plain text, whitespace collapsed, at most SIGNED_AS_MAX characters."""
    text = " ".join(str(raw or "").split())
    if any(ord(c) < 32 or ord(c) == 127 for c in text):
        raise ValueError("a name is one line of plain text")
    if len(text) > SIGNED_AS_MAX:
        raise ValueError(f"a name is at most {SIGNED_AS_MAX} characters")
    return text


def chosen_signed_as(user) -> str:
    """The name this person set for their emails, or "" (read from their own settings layer; never anyone else's)."""
    username = (user.get_username() or "") if user is not None and getattr(user, "pk", None) else ""
    if not username:
        return ""
    from connect_labs.scope_config.models import ScopeConfig

    row = ScopeConfig.objects.filter(scope_type="user", scope_key=username, namespace=SIGNED_AS_NAMESPACE).first()
    value = ((row.data if row else None) or {}).get("signed_as")
    try:
        return clean_signed_as(value) if isinstance(value, str) else ""
    except ValueError:
        return ""


def set_signed_as(user, name, *, request=None) -> str:
    """Save (or, with a blank name, clear) the name this person signs their emails with. Raises ValueError.

    Through the settings service, so it is attributed, versioned and undoable like every other setting; a
    person can only ever write their own layer. A service account has no name to sign with, so it cannot set one.
    """
    from connect_labs.labs.access.scopes import Caller
    from connect_labs.scope_config import service
    from connect_labs.scope_config.scopes import Scope

    if user is None or not getattr(user, "pk", None):
        raise ValueError("sign in to set a name")
    if is_service_account(user):
        raise ValueError("a service account is never signed as a person")
    name = clean_signed_as(name)
    try:
        service.update(
            SIGNED_AS_NAMESPACE,
            Scope.of("user", user.get_username()),
            {"signed_as": name or None},
            Caller(user=user, request=request),
            via="supply:signed_as",
        )
    except service.ConfigError as exc:
        raise ValueError(str(exc)) from None
    return name


def signature(user) -> Signature:
    """The name `user`'s drafted emails are signed with.

    A name they chose wins; then their own name, or a login that reads as one ("sophie.feintuch"). A login with
    no break in it ("sfeintuch") is not a name -- signing it put a handle at the foot of an award email -- so it
    is left as the visible "[your name]" and the page asks. A service account is never signed, whatever it set.
    """
    if user is None:
        return Signature("", "none")
    if is_service_account(user):
        return Signature("", "none", service_account=True)
    chosen = chosen_signed_as(user)
    if chosen:
        return Signature(chosen, "chosen")
    name = person_name(user)
    handles = {
        (user.get_username() or "").strip().lower(),
        (getattr(user, "email", "") or "").split("@")[0].strip().lower(),
    }
    handles.discard("")
    if not name:
        return Signature("", "none")
    if name.lower() in handles:
        return Signature("", "handle")
    return Signature(name, "profile")


def acting_org_name(access) -> str:
    """The name of the organisation this caller acts for here, or "" when it cannot be said.

    For a signature, not for provenance: in a programme the caller's
    organisation runs it is the running organisation's name, otherwise their
    own; a caller who belongs to two organisations here signs with a
    placeholder rather than having one chosen for them.
    """
    if getattr(access, "user", None) is None and getattr(access, "request", None) is None:
        return ""
    try:
        org = acting_org(access)
    except IdentityUnresolved:
        return ""
    return org.name if org is not None else ""
