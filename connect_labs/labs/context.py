"""
Labs Context Management

Provides unified context selection (organization, program, opportunity) that works
across all labs projects. Context is represented as URL parameters and backed by session.
"""

import logging
import re
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

from django.core.cache import cache
from django.http import HttpRequest, HttpResponseRedirect
from django.utils.deprecation import MiddlewareMixin

logger = logging.getLogger(__name__)


CONTEXT_PARAMS = ["organization_id", "program_id", "opportunity_id"]

# The context the middleware picked on its own (the person holds exactly one), kept
# in the session so a page can tell "they came here for it" from "it was chosen for them".
AUTO_SELECTED_KEY = "labs_context_auto_selected"


#: In a session's ``labs_oauth``: the forget mark its ``organization_data`` was
#: fetched after (``oauth.forget_user_organization_data``).
_FORGOTTEN_MARK_SEEN = "organization_data_forgotten_mark"


def _refetch_if_forgotten(request, labs_oauth: dict) -> dict:
    """A session holds the org tree it fetched at login. When an admin has since
    cleared this person's access cache, fetch it again from Connect, once.

    Fails closed: if Connect cannot be reached, this request sees no organisations
    (the session keeps no mark, so the next request tries again) rather than the
    copy an admin asked to be dropped."""
    user = getattr(request, "user", None)
    if not labs_oauth or user is None or not getattr(user, "is_authenticated", False):
        return labs_oauth
    if getattr(request, "_org_data_forgotten_checked", False):
        return labs_oauth
    from connect_labs.labs.integrations.connect.oauth import (
        fetch_user_organization_data,
        organization_data_forgotten_mark,
    )

    username = getattr(user, "username", None)
    if not username:
        return labs_oauth
    try:
        mark = organization_data_forgotten_mark(username)
    except Exception:  # noqa: BLE001 -- the cache is down, and the mark went with it
        logger.warning("Could not read the org data forget mark for %s", username, exc_info=True)
        return labs_oauth
    if not mark or labs_oauth.get(_FORGOTTEN_MARK_SEEN) == mark:
        _mark_checked(request)
        return labs_oauth
    token = labs_oauth.get("access_token")
    fresh = fetch_user_organization_data(token, force_refresh=True, owner=username) if token else None
    labs_oauth = dict(labs_oauth)
    if fresh is None:
        logger.warning("Org data for %s was cleared and could not be re-fetched; showing none", username)
        labs_oauth["organization_data"] = {}
        return labs_oauth
    labs_oauth["organization_data"] = fresh
    labs_oauth[_FORGOTTEN_MARK_SEEN] = mark
    request.session["labs_oauth"] = labs_oauth
    if hasattr(request.session, "modified"):
        request.session.modified = True
    _mark_checked(request)
    return labs_oauth


def forget_labs_context(user) -> None:
    """Make labs ask Connect again everything it remembers about what ``user`` may
    access -- the whole labs context, for an admin (Labs Admin › Access cache).

    * the org tree cached for them (``oauth.forget_user_organization_data``), and
      every signed-in session's copy, which re-fetches on its next request; the
      opportunity, programme or organisation a session has selected is checked
      against that copy on every request, so it follows;
    * the copies cached under their stored Connect token, which no username names;
    * every other per-person access cache, keyed on ``oauth.access_generation``.

    Safe: it only discards caches. Connect still decides what they may access."""
    from connect_labs.audit.link_helpers import forget_org_data
    from connect_labs.labs.integrations.connect.oauth import _org_data_cache_key, forget_user_organization_data
    from connect_labs.labs.models import UserConnectToken

    forget_user_organization_data(user.username)
    token = UserConnectToken.objects.filter(user=user).values_list("access_token", flat=True).first()
    if token:
        cache.delete(_org_data_cache_key(token))
        forget_org_data(token)


def _mark_checked(request) -> None:
    try:
        request._org_data_forgotten_checked = True
    except AttributeError:  # a request stand-in that refuses attributes
        pass


#: How long before the same person's context miss may re-ask Connect again. Bounds
#: the cost of an id they genuinely cannot reach being retried on every request.
_CONTEXT_REFETCH_COOLDOWN_SECONDS = 60


def _refetch_org_data_after_miss(request):
    """Re-ask Connect for this user's org tree, at most once per request.

    A session keeps the tree it fetched at login, and until this existed nothing
    refreshed it while it was merely *stale*: ``_refetch_if_forgotten`` fires only
    when an admin explicitly cleared the person's cache. So a membership granted
    after login -- or a login whose org call flaked and stored ``{}``
    (``oauth_views``) -- left every scoped deep link failing, with signing out and
    back in as the only remedy. Found live 2026-11-19: two Dimagi users, one link,
    one of them bounced to a different opportunity and told the workflow did not
    exist there.

    Called only once a requested programme or opportunity has already failed to
    resolve, so the extra Connect call lands on the path that would otherwise deny,
    never on the happy one. It widens nobody's access: it re-reads what Connect
    says right now, and every downstream rule still applies.

    Returns the freshly merged org tree, or ``None`` when nothing could be
    refreshed (no session, no token, cooling down, or Connect unreachable) -- in
    which case the caller keeps the answer it already had.
    """
    user = getattr(request, "user", None)
    if user is None or not getattr(user, "is_authenticated", False):
        return None
    if getattr(request, "_labs_context_refetched", False):
        return None
    try:
        request._labs_context_refetched = True
    except AttributeError:  # a request stand-in that refuses attributes
        return None

    session = getattr(request, "session", None)
    labs_oauth = session.get("labs_oauth", {}) if session is not None else {}
    token = (labs_oauth or {}).get("access_token")
    username = getattr(user, "username", None)
    if not token or not username:
        return None

    cooldown_key = f"labs_context_refetch:{username}"
    try:
        if cache.get(cooldown_key):
            return None
        cache.set(cooldown_key, True, _CONTEXT_REFETCH_COOLDOWN_SECONDS)
    except Exception:  # noqa: BLE001 -- the cache being down must not change who gets in
        logger.warning("Could not read the context refetch cooldown for %s", username, exc_info=True)

    from connect_labs.labs.integrations.connect.oauth import fetch_user_organization_data

    try:
        fresh = fetch_user_organization_data(token, force_refresh=True, owner=username)
    except Exception:  # noqa: BLE001 -- Connect being unreachable must not change who gets in
        logger.warning("Could not re-fetch org data for %s after a context miss", username, exc_info=True)
        return None
    if fresh is None:
        return None

    labs_oauth = dict(labs_oauth)
    labs_oauth["organization_data"] = fresh
    if session is not None:
        session["labs_oauth"] = labs_oauth
        if hasattr(session, "modified"):
            session.modified = True
    logger.info("Re-fetched org data for %s after a context miss", username)
    return get_org_data(request)


def get_org_data(request) -> dict:
    """Get organization data from session, with labs-only synthetic opps merged in.

    Returns the organizations/programs/opportunities dict stored during OAuth login.
    When the authenticated user has ``view_synthetic_opps`` enabled, any
    ``labs_only=True`` SyntheticOpportunity rows whose ``allowed_domains`` match
    the user's email are folded into the org/program/opp lists. This is the
    single chokepoint that lets labs-only opps appear in URL validation,
    auto-select, template context, and registry.accessible_opp_ids without
    needing any real Connect membership.
    """
    from connect_labs.labs.synthetic.org_tree import drop_labs_only_keys

    labs_oauth = getattr(request, "session", {}).get("labs_oauth", {}) if hasattr(request, "session") else {}
    labs_oauth = _refetch_if_forgotten(request, labs_oauth)
    # A Connect organisation claiming a reserved labs-only key ("Labs Synthetic X")
    # is dropped before anything reads the tree: it would otherwise stand in for,
    # and hold, the labs-only organisation with that key.
    org_data = drop_labs_only_keys(dict(labs_oauth.get("organization_data", {})))

    user = getattr(request, "user", None)
    if user is None or not getattr(user, "is_authenticated", False):
        return org_data
    # A workspace derives its Network Managers from this same Connect tree; hand it
    # over so deciding who someone is never needs a second fetch (labs.workspaces).
    from connect_labs.labs import workspaces

    workspaces.remember_org_data(user, org_data)
    if not getattr(user, "view_synthetic_opps", False):
        # The synthetic-data toggle is an opt-in for demo data; a workspace
        # programme someone has a role in is shown to them without it.
        try:
            workspace_opps = workspaces.programs_for(user)
        except Exception:  # noqa: BLE001 — DB unavailable should never break context
            logger.exception("Failed to resolve workspace programmes")
            return org_data
        if not workspace_opps:
            return org_data
        return _merge_labs_only_opps(org_data, user, only_opportunity_ids=workspace_opps)

    return _merge_labs_only_opps(org_data, user)


def _merge_labs_only_opps(org_data: dict, user, only_opportunity_ids=None) -> dict:
    """Append visible labs-only synthetic opps to org/program/opportunity lists.

    ``only_opportunity_ids`` limits the candidates (the workspace programmes of a
    user without the synthetic-data toggle)."""
    # Local import to avoid circular dependency with labs.synthetic.models at module load.
    from connect_labs.labs.synthetic.models import SyntheticOpportunity
    from connect_labs.labs.synthetic.org_tree import synthetic_org_name, synthetic_org_slug, synthetic_program_id

    try:
        query = SyntheticOpportunity.objects.filter(labs_only=True, enabled=True)
        if only_opportunity_ids is not None:
            query = query.filter(opportunity_id__in=only_opportunity_ids)
        candidates = list(query.select_related("labs_org__workspace"))
    except Exception:  # noqa: BLE001 — DB unavailable should never break context
        logger.exception("Failed to query labs-only synthetic opportunities")
        return org_data

    visible = [opp for opp in candidates if opp.is_visible_to(user)]
    if not visible:
        return org_data

    merged = dict(org_data)
    opportunities = list(merged.get("opportunities", []))
    organizations = list(merged.get("organizations", []))
    programs = list(merged.get("programs", []))

    existing_opp_ids = {int(o["id"]) for o in opportunities if o.get("id") is not None}
    existing_org_slugs = {o.get("slug") for o in organizations if o.get("slug")}
    existing_program_ids = {p.get("id") for p in programs if p.get("id") is not None}

    for opp in visible:
        if opp.opportunity_id in existing_opp_ids:
            continue
        program_label = opp.program_name or "Labs Synthetic"
        # The organisation is the opp's registry row (SyntheticOpportunity.labs_org), keyed
        # by that row's slug -- not its free-text org_name, which only labels it. Rules are
        # shared with the /api/export/opp_org_program_list endpoint (labs.synthetic.org_tree)
        # so the two surfaces can't drift.
        org_slug = synthetic_org_slug(opp)
        org_label = synthetic_org_name(opp)
        # Labs-only program id, in the reserved >= 10_000 range so it can't collide with
        # real Connect program PKs. Defaults to the opp's own id (1 opp = 1 program), but
        # several opps can share one program by setting SyntheticOpportunity.program_id —
        # the dedup below then files them all under that one program.
        program_id = synthetic_program_id(opp)

        opportunities.append(
            {
                "id": opp.opportunity_id,
                "name": opp.label or f"Synthetic {opp.opportunity_id}",
                # `organization` carries the org slug to match Connect's serializer shape
                # (templates do {{ opp.organization }} expecting a slug for URL building).
                "organization": org_slug,
                "program": program_id,
                "program_name": program_label,
                "is_active": True,
                "end_date": None,
                # Cached on the registry row (set at generation / refresh command); the
                # real fixture count lives in GDrive, too costly to fetch per request.
                "visit_count": opp.visit_count or 0,
                "labs_only": True,
            }
        )
        existing_opp_ids.add(opp.opportunity_id)

        if org_slug not in existing_org_slugs:
            organizations.append(
                {
                    "id": org_slug,
                    "slug": org_slug,
                    "name": org_label,
                    "labs_only": True,
                }
            )
            existing_org_slugs.add(org_slug)

        if program_id not in existing_program_ids:
            programs.append(
                {
                    "id": program_id,
                    "name": program_label,
                    # Connect's serializer uses `organization` as a SlugRelatedField,
                    # so a program's `organization` value is the slug, not the name.
                    "organization": org_slug,
                    "labs_only": True,
                }
            )
            existing_program_ids.add(program_id)

    merged["opportunities"] = opportunities
    merged["organizations"] = organizations
    merged["programs"] = programs
    return merged


def extract_context_from_url(request: HttpRequest) -> dict:
    """Extract context parameters from URL query string.

    Args:
        request: HttpRequest object

    Returns:
        Dict with context IDs (e.g., {'opportunity_id': 123, 'program_id': 456})
    """
    context = {}
    for param in CONTEXT_PARAMS:
        value = request.GET.get(param)
        if value:
            # Convert to int if it's numeric (program_id, opportunity_id)
            # Keep as string if it's a slug (organization_id)
            if param in ["program_id", "opportunity_id"]:
                try:
                    context[param] = int(value)
                except (ValueError, TypeError):
                    logger.warning(f"Invalid {param} in URL: {value}")
            else:
                context[param] = value
    return context


def extract_context_from_session(request: HttpRequest) -> dict:
    """Extract context from session storage.

    Args:
        request: HttpRequest object

    Returns:
        Dict with context IDs from session
    """
    return request.session.get("labs_context", {})


def save_context_to_session(request: HttpRequest, context: dict) -> None:
    """Save context to session.

    Args:
        request: HttpRequest object
        context: Dict with context IDs
    """
    request.session["labs_context"] = context


def clear_context_from_session(request: HttpRequest) -> None:
    """Clear context from session.

    Args:
        request: HttpRequest object
    """
    request.session.pop("labs_context", None)


def validate_context_access(request: HttpRequest, context: dict) -> dict:
    """Validate that user has access to the specified context.

    Checks user's OAuth data to ensure they have access to the specified
    organization, program, or opportunity.

    Args:
        request: HttpRequest object with authenticated user
        context: Dict with context IDs to validate

    A programme or opportunity that does not resolve is retried ONCE against a
    freshly fetched org tree (``_refetch_org_data_after_miss``) before the answer
    stands: the cached tree can simply be older than the access it is being asked
    about, and until that existed the only remedy was signing out and back in.

    Args:
        request: HttpRequest object with authenticated user
        context: Dict with context IDs to validate

    Returns:
        Dict with validated context and full objects from OAuth data
    """
    validated = _resolve_context(request, context, get_org_data(request) or {})
    if _scope_missed(context, validated):
        fresh = _refetch_org_data_after_miss(request)
        if fresh is not None:
            validated = _resolve_context(request, context, fresh)
    return validated


def _scope_missed(context: dict, validated: dict) -> bool:
    """True when a requested programme/opportunity did not survive validation.

    ``organization_id`` is deliberately excluded: a slug left unresolved without
    cached data is documented behaviour rather than a staleness symptom, and
    retrying on it would re-ask Connect for every context-free headless render.
    """
    return any(key in context and key not in validated for key in ("program_id", "opportunity_id"))


def _resolve_context(request: HttpRequest, context: dict, org_data: dict) -> dict:
    """Resolve ``context`` against one org tree. Fetches nothing, retries nothing.

    Note: we intentionally do NOT bail out when org_data is empty. A session whose
    cached OAuth `organization_data` came back empty (e.g. the Connect org-list API
    flaked at login and was stored as {} — see oauth_views.py) must still be able to
    apply an opportunity_id/program_id from the URL. The per-field passthrough below
    forwards those IDs for downstream LabsRecord API enforcement; returning {} here
    instead would make LabsContextMiddleware treat the param as "no access" and strip
    it from the URL, breaking opportunity-scoped deep links (e.g. headless renders).
    organization_id (a slug) stays unresolved without cached data, which is correct.
    """
    # Lazy import to avoid any import-time cycle with the synthetic app during
    # middleware initialization.
    from connect_labs.labs.synthetic.access import labs_only_scope_denied_reason

    validated = {}

    # Validate organization_id
    # OAuth API now returns integer IDs alongside slugs
    # URLs use slugs (human-readable), but APIs need integer IDs
    if "organization_id" in context:
        org_slug = context["organization_id"]
        organizations = org_data.get("organizations", [])
        for org in organizations:
            if org.get("slug") == org_slug:
                # Store organization object for display
                validated["organization"] = org
                # Store slug for URLs
                validated["organization_slug"] = org_slug
                # Store integer ID for API calls
                validated["organization_id"] = org.get("id")
                break

    # Validate program_id
    if "program_id" in context:
        program_id = context["program_id"]
        programs = org_data.get("programs", [])
        program_found = False
        for program in programs:
            if program.get("id") == program_id:
                validated["program_id"] = program_id
                validated["program"] = program
                program_found = True
                break

        # If program not found in cached data, still pass through the ID — same
        # fallback as opportunity_id below. The cached OAuth org_data can be
        # incomplete (membership granted after login, or paginated short), and the
        # downstream LabsRecord API enforces real access per request. Without this,
        # /microplans/program/N/ for an accessible-but-not-cached program left the
        # context unset and the picker pill stuck on the previous (stale) selection.
        #
        # Exception: labs-only programs have NO production Connect side to enforce
        # access downstream — they route to the local backend. So the pass-through
        # would let any authenticated user scope to another tenant's labs-only
        # program. Gate labs-only scopes here against the synthetic access model.
        if not program_found:
            denied = labs_only_scope_denied_reason(getattr(request, "user", None), program_id=program_id)
            if denied:
                logger.warning("Blocking labs-only program scope: %s", denied)
            else:
                logger.info(f"Program {program_id} not in cached OAuth data, passing through for API validation")
                validated["program_id"] = program_id

    # Validate opportunity_id
    if "opportunity_id" in context:
        opp_id = context["opportunity_id"]
        opportunities = org_data.get("opportunities", [])
        opp_found = False
        for opp in opportunities:
            if opp.get("id") == opp_id:
                validated["opportunity_id"] = opp_id
                validated["opportunity"] = opp
                opp_found = True
                break

        # If opportunity not found in cached data, still pass through the ID
        # Let the view/API handle authorization (handles managed opps bug).
        #
        # Exception: labs-only opps route to the local backend with no downstream
        # Connect check, so pass-through would expose another tenant's synthetic
        # records. Gate labs-only scopes against the synthetic access model.
        if not opp_found:
            denied = labs_only_scope_denied_reason(getattr(request, "user", None), opportunity_id=opp_id)
            if denied:
                logger.warning("Blocking labs-only opportunity scope: %s", denied)
            else:
                logger.info(f"Opportunity {opp_id} not in cached OAuth data, passing through for API validation")
                validated["opportunity_id"] = opp_id

    return validated


def add_context_to_url(url: str, context: dict) -> str:
    """Add context parameters to a URL.

    Args:
        url: URL to modify
        context: Dict with context parameters to add

    Returns:
        Modified URL with context parameters
    """
    parsed = urlparse(url)
    query_params = parse_qs(parsed.query, keep_blank_values=True)

    # Add context params (only the ID fields, not the full objects)
    for param in CONTEXT_PARAMS:
        # For organization_id, prefer slug for human-readable URLs
        if param == "organization_id" and "organization_slug" in context:
            query_params[param] = [str(context["organization_slug"])]
        elif param in context:
            query_params[param] = [str(context[param])]

    new_query = urlencode(query_params, doseq=True)
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, new_query, parsed.fragment))


def get_context_url_params(context: dict) -> str:
    """Get context as URL query string.

    Args:
        context: Dict with context IDs

    Returns:
        Query string (e.g., "opportunity_id=123&program_id=456")
    """
    params = {}
    for param in CONTEXT_PARAMS:
        # For organization_id, prefer slug for human-readable URLs
        if param == "organization_id" and "organization_slug" in context:
            params[param] = context["organization_slug"]
        elif param in context:
            params[param] = context[param]
    return urlencode(params)


def try_auto_select_context(request: HttpRequest) -> dict | None:
    """Try to auto-select context if user has exactly one option.

    Auto-selects if:
    - User has exactly 1 opportunity -> select that opportunity
    - User has exactly 1 program (and no opportunities) -> select that program
    - User has exactly 1 organization (and no programs/opportunities) -> select that org

    Args:
        request: HttpRequest object with authenticated user

    Returns:
        Dict with auto-selected context, or None if can't auto-select
    """
    org_data = get_org_data(request)
    if not org_data:
        return None

    organizations = org_data.get("organizations", [])
    programs = org_data.get("programs", [])
    opportunities = org_data.get("opportunities", [])

    # Priority 1: Auto-select if exactly 1 opportunity
    if len(opportunities) == 1:
        opp = opportunities[0]
        return {"opportunity_id": opp.get("id")}

    # Priority 2: Auto-select if exactly 1 program (and no opportunities)
    if len(programs) == 1 and len(opportunities) == 0:
        program = programs[0]
        return {"program_id": program.get("id")}

    # Priority 3: Auto-select if exactly 1 organization (and no programs/opportunities)
    if len(organizations) == 1 and len(programs) == 0 and len(opportunities) == 0:
        org = organizations[0]
        org_id = org.get("slug") or org.get("id")
        if org_id:
            return {"organization_id": org_id}

    # Can't auto-select - user has multiple options or no options
    return None


def labs_org_data_context(request):
    """Template context processor: expose org data lists from session."""
    org_data = get_org_data(request)
    return {
        "user_organizations": org_data.get("organizations", []),
        "user_programs": org_data.get("programs", []),
        "user_opportunities": org_data.get("opportunities", []),
    }


# Sub-resource paths that must NOT be redirected just to decorate the URL.
#
# The redirect below exists so a PAGE url is self-describing — paste it to a
# colleague and they land in the same scope. That is worth one extra round trip
# on a navigation. It is worth nothing at all on a sub-resource the browser
# fetches by the hundred and nobody ever shares, and on ``/audit/image/`` it is
# worse than nothing: the opportunity id is already POSITIONAL in the path
# (``/audit/image/<opp_id>/<blob_id>/``), so the redirect's entire effect is to
# append a value the URL is already carrying.
#
# The cost is not the redirect itself, it is that a redirect is a whole extra
# Django request — auth, session load, the full middleware chain and an
# audit-trail write — for the highest-volume endpoint on the site, on a tier
# with 1 vCPU per task.
#
# Measured in ALB access logs, 2026-08-25 06:00-09:00 UTC: **1,888 redirects to
# serve 1,839 images**. 1,710 of 1,828 distinct tile URLs show the exact
# sequence 302-then-200. A bulk-assessment page with 200 tiles issues 400
# requests. This one prefix is ~half of all `/audit/` traffic in that window.
#
# Behaviour is otherwise unchanged: skipping the redirect falls through to
# ``context = url_context if url_context else session_context`` a few lines
# below, so the session's scope is still applied to the request. The view then
# reads its opportunity from the URL kwarg exactly as before. What is dropped is
# the round trip, not the context.
#
# Extend this list only for paths that (a) are fetched by a browser as a
# sub-resource rather than navigated to, and (b) already carry their scope or do
# not need it. A page a human can land on belongs in the redirect.
#
# ``/supply/api/`` is the supply pages' own operation endpoint, fetched by their
# scripts: it reads its programme from the session's context like any request, and
# a redirect would only add a round trip to every read.
# An invitation link carries its token in the path: decorating it would copy the
# token into a Location header and the next request's URL, which the link pages
# take care never to do.
REDIRECT_EXEMPT_PREFIXES = ("/audit/image/", "/supply/api/", "/supply/market/invites/", "/solicitations/join/")

# Apps scoped by programme alone, where an opportunity in view implies its
# programme. Supply's records belong to a programme and an opportunity only narrows
# them, so a URL (or a session) naming just the opportunity -- left by any
# opportunity page -- showed no programme at all, and every pinned supply tab 404'd.
# It is NOT done everywhere: the LabsRecord API AND-filters every scope it is given,
# so adding a programme to an opportunity page's context would hide that
# opportunity's own records (see WorkflowDataAccess).
PROGRAMME_FROM_OPPORTUNITY_PREFIXES = ("/supply/",)


def _with_opportunitys_programme(request: HttpRequest, context: dict) -> dict:
    """The context, plus the programme of the opportunity in it when none is named.

    The programme is read from the cached org data (Connect's opportunities and the
    synthetic ones both carry ``program``), else from Pulse's register of every
    visible opportunity. It is validated like any programme, so a labs-only
    programme stays behind its access check.
    """
    if context.get("program_id") or not context.get("opportunity_id"):
        return context
    program_id = (context.get("opportunity") or {}).get("program")
    if not program_id:
        from connect_labs.pulse.models import PulseOpportunity

        program_id = (
            PulseOpportunity.objects.filter(opportunity_id=context["opportunity_id"])
            .values_list("program_id", flat=True)
            .first()
        )
    try:
        program_id = int(program_id)
    except (TypeError, ValueError):
        return context
    return {**context, **validate_context_access(request, {"program_id": program_id})}


# Pages a human lands on that are deliberately NOT about the context in view:
# they look across organisations, programmes and opportunities, and carry the one
# they are about in their path. Decorating them with the session's context added
# ``?opportunity_id=`` to a page that then (rightly) ignored it, so the URL claimed
# a scope the page was not showing. They still get ``request.labs_context`` from
# the session; only the redirect is skipped.
#
# ``/labs/admin/usage/``: labs usage across every scope (labs/admin/usage_views.py).
# Its overview honours an explicit context param by redirecting to that scope's page.
CROSS_SCOPE_PAGE_PREFIXES = ("/labs/admin/usage/",)


def _redirect_is_pointless(path: str) -> bool:
    """True when decorating this URL with context params buys nothing."""
    return path.startswith(REDIRECT_EXEMPT_PREFIXES)


#: Paths that never read, save or redirect for a labs context.
#: ``/commcare/`` (and its old address ``/hq/``) is a satellite: it never reads a labs context, and without this a
#: ``?opportunity_id=`` on one of its URLs would be validated and saved as the session's context.
CONTEXT_FREE_PREFIXES = ("/labs/sandbox/render/", "/labs/workflow/shared/", "/static/", "/commcare/", "/hq/")


#: In the session: the context a link asked for that was refused and stripped off
#: the URL, so the page it lands on can name it. Cleared the moment any context
#: validates, so it never describes an older failure.
DENIED_CONTEXT_SESSION_KEY = "labs_denied_context"
#: The path that link was for: the refusal is said there and nowhere else.
DENIED_CONTEXT_PATH_SESSION_KEY = "labs_denied_context_path"

_RUN_PAGE = re.compile(r"^/labs/workflow/\d+/run/$")


def remember_denied_context(request, context: dict) -> None:
    """Keep the refused programme/opportunity ids for the page about to be drawn."""
    session = getattr(request, "session", None)
    if session is None:
        return
    refused = {key: context[key] for key in ("program_id", "opportunity_id") if context.get(key)}
    if not refused:
        return
    try:
        session[DENIED_CONTEXT_SESSION_KEY] = refused
        session[DENIED_CONTEXT_PATH_SESSION_KEY] = request.path
    except Exception:  # noqa: BLE001 -- a session stand-in that refuses writes
        pass


def forget_denied_context(request) -> None:
    """Drop any remembered refusal; the viewer now has a context that resolved."""
    session = getattr(request, "session", None)
    if session is None:
        return
    try:
        if DENIED_CONTEXT_SESSION_KEY in session:
            del session[DENIED_CONTEXT_SESSION_KEY]
        if DENIED_CONTEXT_PATH_SESSION_KEY in session:
            del session[DENIED_CONTEXT_PATH_SESSION_KEY]
    except Exception:  # noqa: BLE001 -- a session stand-in that refuses writes
        pass


def denied_context(request) -> dict:
    """The context a link to this page asked for and did not get, or ``{}``."""
    session = getattr(request, "session", None)
    if session is None:
        return {}
    try:
        if session.get(DENIED_CONTEXT_PATH_SESSION_KEY) != request.path:
            return {}
        return session.get(DENIED_CONTEXT_SESSION_KEY) or {}
    except Exception:  # noqa: BLE001 -- a session stand-in that refuses reads
        return {}


class LabsContextMiddleware(MiddlewareMixin):
    """Middleware to handle labs context selection.

    Extracts context from URL parameters, validates access, and manages session storage.
    If session has context but URL doesn't, redirects to add params to URL.
    """

    def process_request(self, request: HttpRequest):
        """Process request to extract and validate context."""
        if not request.user.is_authenticated:
            request.labs_context = {}
            return None
        # The sandbox frame's shell and static files are drawn with no scope: a
        # sandboxed frame can navigate itself to the shell (and load a static file)
        # with any query, and must not move the viewer's labs context with it
        # (workflow/sandbox.py).
        if request.path.startswith(CONTEXT_FREE_PREFIXES):
            request.labs_context = {}
            return None

        # Extract context from URL params
        url_context = extract_context_from_url(request)

        # Check session for context
        session_context = extract_context_from_session(request)

        # If session has context but URL doesn't, redirect to add params
        # Only redirect GET requests - POST/PUT/DELETE requests can't preserve their body through redirects
        if session_context and not url_context and request.method == "GET":
            # Check if this is a labs whitelisted path (not login/logout)
            path = request.path
            whitelisted_prefixes = [
                "/audit/",
                "/tasks/",
                "/solicitations/",
                "/ai/",
                "/labs/admin/",
                "/labs/workflow/",
                "/labs/pipelines/",
                "/labs/scout/",
                "/labs/scout-prod/",
                "/funder/",
                # Programme-scoped: a bare supply URL picks up the session's programme
                # and shows it, so the links a supply page offers name their scope.
                "/supply/",
                # The global Simple Microplan list filters by the picked context; the
                # picker reads its selection from the URL, so the URL must carry it.
                "/microplans/simple/",
            ]
            is_whitelisted = any(path.startswith(prefix) for prefix in whitelisted_prefixes)

            if is_whitelisted and not _redirect_is_pointless(path) and not path.startswith(CROSS_SCOPE_PAGE_PREFIXES):
                logger.debug(f"Redirecting {path} to add context params from session")
                redirect_url = add_context_to_url(request.get_full_path(), session_context)
                return HttpResponseRedirect(redirect_url)

        # URL params take precedence over session
        context = url_context if url_context else session_context

        # Validate user has access to this context
        if context:
            validated_context = validate_context_access(request, context)

            if not validated_context:
                # User doesn't have access, clear context
                logger.warning(f"User {request.user.username} doesn't have access to context: {context}")
                clear_context_from_session(request)
                request.labs_context = {}
                # Remember what the link asked for before it is stripped off the URL.
                # Without this the page can only describe the context it FELL BACK to,
                # so a denied deep link reads as "this workflow doesn't exist under
                # opportunity <some opp the viewer never asked for>" -- which is how an
                # hour went on this on 2026-11-19.
                remember_denied_context(request, context)

                # If we got here from URL params that are invalid, redirect without them
                if url_context:
                    # Remove context params from URL
                    parsed = urlparse(request.get_full_path())
                    query_params = parse_qs(parsed.query, keep_blank_values=True)
                    for param in CONTEXT_PARAMS:
                        query_params.pop(param, None)
                    new_query = urlencode(query_params, doseq=True)
                    clean_url = urlunparse(
                        (parsed.scheme, parsed.netloc, parsed.path, parsed.params, new_query, parsed.fragment)
                    )
                    return HttpResponseRedirect(clean_url)
            else:
                forget_denied_context(request)
                if request.path.startswith(PROGRAMME_FROM_OPPORTUNITY_PREFIXES):
                    validated_context = _with_opportunitys_programme(request, validated_context)
                request.labs_context = validated_context

                # Update session with current context from URL
                if url_context:
                    save_context_to_session(request, url_context)
                    if request.session.get(AUTO_SELECTED_KEY) not in (None, url_context):
                        request.session.pop(AUTO_SELECTED_KEY, None)
        else:
            # No context set - check for auto-selection. Not for a run link whose own scope was just
            # refused: the page says so, and another opportunity would replace that with "not found".
            refused_run_link = bool(_RUN_PAGE.match(request.path) and denied_context(request))
            auto_selected_context = None if refused_run_link else try_auto_select_context(request)
            if auto_selected_context:
                # Redirect to add auto-selected context to URL
                redirect_url = add_context_to_url(request.get_full_path(), auto_selected_context)
                save_context_to_session(request, auto_selected_context)
                # Remembered as chosen FOR the person, not by them: the overview's
                # "organisation coming in" redirect reads this and stands down.
                request.session[AUTO_SELECTED_KEY] = auto_selected_context
                logger.info(f"Auto-selected context for user {request.user.username}: {auto_selected_context}")
                return HttpResponseRedirect(redirect_url)

            request.labs_context = {}

        return None
