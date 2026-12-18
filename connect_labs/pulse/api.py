"""Read API — the only surface a Pulse card ever talks to.

Cards never reach Connect and never touch the ORM directly. That separation is
what makes "try a bunch of layouts" cheap: a new card is a renderer over these
three responses.

The one rule enforced *here* rather than in the frontend: **the server decides
whether LIVE is honest.** A page that decides for itself will happily show a
green badge over data that stopped arriving on Tuesday. ``summary`` returns
``live_ok`` and the client is not allowed to override it.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone

from django.conf import settings
from django.db.models import Count, F, Func, IntegerField, Max, Min, Q, Sum, Value
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.views import View

from connect_labs.pulse import connectivity, costs, groups, live, where
from connect_labs.pulse.client import PulseAuthError, get_poller_user
from connect_labs.pulse.ingest import SCALAR_SCOPE_DRIFT
from connect_labs.pulse.models import (
    TIER_HOT,
    TIER_INTERVALS_SECONDS,
    PulseEvent,
    PulseGridCell,
    PulseIngestHealth,
    PulseOppGroup,
    PulseOpportunity,
    PulseOrganization,
    PulseProgram,
    PulsePublicToken,
    PulseRollup,
    PulseScalar,
    PulseWork,
)
from connect_labs.pulse.normalize import COUNTRY_NAMES, FLAG_LABELS, SERVICE_LABELS, service_label
from connect_labs.pulse.partner_names import resolve as resolve_partner
from connect_labs.warehouse.core import visit_history_days

MAX_EVENTS = 2000
DEFAULT_REPLAY_HOURS = 48


def _ingest_state() -> dict:
    """Whether anything on screen can honestly be called live.

    Shared through the cache (see ``live.py``): it is the same answer for every
    viewer, and every live poll on every open screen asks for it. Ingest drops
    the cached copy whenever a tier succeeds or fails.
    """
    return live.cached(live.INGEST_KEY, _ingest_state_uncached)


def _ingest_state_uncached() -> dict:
    rows = list(PulseIngestHealth.objects.all())
    healthy = bool(rows) and all(r.is_healthy for r in rows)
    last_success = max((r.last_success_at for r in rows if r.last_success_at), default=None)

    staleness = None
    if last_success:
        staleness = int((timezone.now() - last_success).total_seconds())

    if not rows:
        message = "Ingest has never run."
    elif healthy:
        message = ""
    elif last_success is None:
        message = "Ingest has never succeeded — check the poller's Connect token."
    else:
        # Name the tier that is actually stale, and report ITS age.
        #
        # This used to quote `staleness`, which is the age of the NEWEST success
        # across all tiers -- so when one tier fell behind it complained about a
        # different tier's freshness and rendered "No successful ingest for 0
        # minutes", which is both alarming and self-contradicting. Whoever read
        # it could not tell which stream had stopped.
        stale = [r for r in rows if not r.is_healthy]
        worst = min(stale, key=lambda r: r.last_success_at or timezone.now()) if stale else None
        if worst is not None and worst.last_success_at is not None:
            mins = int((timezone.now() - worst.last_success_at).total_seconds()) // 60
            age = f"{mins} minutes" if mins else "under a minute"
            message = f"The {worst.tier} stream has not succeeded for {age} — showing stored data, not live."
        else:
            message = "An ingest stream has never succeeded — showing stored data, not live."

    # Surface WHO we poll as. Scope follows that account's org membership, so a
    # wrong poller silently rescales every figure on the screen -- it happened
    # on the first prod deploy and nothing errored. Making it visible means the
    # next person can spot it from the page instead of from the numbers.
    #
    # An unresolvable poller also forfeits the LIVE badge immediately rather
    # than waiting for staleness to accumulate: no poller means no further
    # ingest, so whatever is on screen is already the last of it.
    try:
        poller = get_poller_user().username
        poller_error = ""
    except PulseAuthError as exc:
        poller = ""
        poller_error = str(exc).split("\n")[0]
        healthy = False
        message = message or "No Pulse poller configured — ingest cannot run."

    # Opportunities Pulse still tracks but this poller cannot read. Reported
    # beside the poller name for the same reason that is on the page: scope is
    # bounded by one account's org membership, and getting it wrong does not
    # error -- it just makes the figures below quietly smaller. `poller` says
    # WHO we poll as; this says what that choice is currently costing.
    #
    # Deliberately does NOT clear live_ok. Ingest is healthy for everything in
    # scope, and flipping the LIVE badge for a configuration issue would train
    # people to ignore it.
    drift = (PulseScalar.objects.filter(key=SCALAR_SCOPE_DRIFT).first() or PulseScalar(value={})).value or {}
    drift_count = drift.get("count") or 0
    drift_since = drift.get("since") or ""

    return {
        "live_ok": healthy,
        "poller": poller,
        "poller_error": poller_error,
        "scope_drift_count": drift_count,
        "scope_drift_since": drift_since,
        "scope_drift_ids": (drift.get("opportunity_ids") or [])[:20],
        "last_success_at": last_success.isoformat() if last_success else None,
        "staleness_seconds": staleness,
        "hot_interval_seconds": TIER_INTERVALS_SECONDS[TIER_HOT],
        "message": message,
        "tiers": [
            {
                "tier": r.tier,
                "healthy": r.is_healthy,
                "last_success_at": r.last_success_at.isoformat() if r.last_success_at else None,
                "consecutive_failures": r.consecutive_failures,
                "last_error": r.last_error[:300],
            }
            for r in rows
        ],
    }


def _event_row(e: PulseEvent, partners: bool = False) -> list:
    """Compact positional encoding — these ship thousands at a time.

    ``partners`` carries the delivering org so the feed can name who delivered
    each service and open their record. Withheld for a caller not entitled to
    partner identity, for the same reason the partner menu is: a per-event org
    slug would hand an anonymised link the partner breakdown one row at a time.
    """
    return [
        e.connect_visit_id,
        int(e.field_ts.timestamp()),
        int(e.sync_ts.timestamp()),
        # Two decimals is ~1.1 km -- the town scale the screen promises. Four
        # was ~11 m: household precision, readable out of the network tab on a
        # public link even though the map never *drew* it that precisely. Same
        # fail-closed reasoning as partner names above: what must not be shown
        # must not be sent.
        round(e.lat, 2) if e.lat is not None else None,
        round(e.lon, 2) if e.lon is not None else None,
        e.opportunity_id,
        e.status,
        e.flag_type or None,
        e.country or None,
        e.service_slug or None,
        e.worker_hash[:6] or None,
        float(e.usd_to_worker) if e.usd_to_worker is not None else None,
        (e.org_slug or None) if partners else None,
    ]


EVENT_FIELDS = [
    "visit_id",
    "field_ts",
    "sync_ts",
    "lat",
    "lon",
    "opportunity_id",
    "status",
    "flag_type",
    "country",
    "service_slug",
    "worker",
    "usd",
    "org_slug",
]


def _program_scope(request):
    """Resolve ``?program=<id>`` / ``?org=<slug>`` into the querysets every card is drawn from.

    Filtering has to happen HERE rather than in the page: the headline figures
    are server-side aggregates over the whole estate, so a client that hid rows
    would leave "1.6M services" sitting above a filtered map. Every count on
    screen has to be recomputed for the selected program or none of them can
    be trusted.

    ``PulseEvent``, ``PulseWork`` and ``PulseOpportunity`` all carry an indexed
    ``program_id``. ``PulseRollup`` keys on opportunity, so it filters through
    one. ``PulseGridCell`` carries neither -- see ``grid_service`` below.

    Org and program compose rather than override: an org filter narrows to
    that partner, and a program filter on top narrows to their work on that
    program. Making one silently clear the other would let the two controls
    disagree about what the screen is showing.

    ``?from=`` / ``?to=`` (ISO dates) narrow to a reporting window and compose
    with the rest. Both default to absent, so every existing caller -- the live
    displays, which are about *now* and not about a period -- is unchanged.
    The window is applied on ``field_ts`` for events (when the service actually
    happened, which is what a funder's "response window" means) and on
    ``created_ts`` for works. Opportunities are configuration, not occurrences,
    so they are never windowed: narrowing them would drop the rate metadata the
    windowed rows are priced against.
    """
    raw = (request.GET.get("program") or "").strip()
    program = None
    if raw:
        try:
            program = PulseProgram.objects.filter(program_id=int(raw)).first()
        except ValueError:
            program = None

    # The partner filter is only honoured for a caller entitled to partner
    # identity. Scoping to `?org=connect-nigeria` would hand an anonymised
    # caller that partner's volumes and rates keyed to a name they supplied --
    # withholding the *name* from a response whose shape is "this named
    # partner's commercial performance" protects nothing.
    org_raw = (request.GET.get("org") or "").strip()
    org = _resolve_org(org_raw) if org_raw and _partner_names_allowed(request) else None

    # Delivery type -- Connect's own service taxonomy (chc, ecd, kmc, ...), which
    # is a different axis from `program`: a program is one funder's engagement,
    # a delivery type is the kind of work. "All the Kangaroo Mother Care on the
    # platform" spans many programs and many partners, and was previously only
    # answerable by reading a breakdown rather than by narrowing to it.
    #
    # Not gated: a delivery type is a category, not a partner identity, so an
    # anonymised link can use it.
    service_raw = (request.GET.get("service") or "").strip().lower()
    service = service_raw if service_raw in SERVICE_LABELS else ""

    # A single opportunity. Composes like the rest, and is what a partner
    # window uses when one of its engagements is selected -- a partner with 91
    # of them is not one thing, and the roster underneath has to follow.
    # `groups.resolve` is what lets several Connect opportunities that were
    # really one engagement -- the interview cohorts -- answer as one: it takes
    # a group's slug, and a cohort's own id resolves to its group, so two links
    # to the same work cannot report different figures.
    opportunity = groups.resolve(request.GET.get("opportunity"))
    opportunity_ids = groups.members(groups.key_of(opportunity)) if opportunity is not None else []

    window_from = _parse_window_date(request.GET.get("from"))
    # An end date names a whole day, so it is exclusive of the following
    # midnight rather than inclusive of 00:00:00 -- otherwise a report titled
    # "25 June - 31 July" silently drops every service delivered on 31 July.
    window_to = _parse_window_date(request.GET.get("to"))
    if window_to is not None:
        window_to = window_to + timedelta(days=1)

    # Scaffolding never reaches a figure: ACE's demo runs, sandbox orgs and
    # opportunities named as tests are dropped here, at the one place every card
    # is scoped, so no card can count what another leaves out. Events and works
    # carry no flag of their own, so they are excluded by opportunity.
    # A subquery, not a materialized list: the plan is the same hashed NOT IN, but a
    # pasted list of ~360 ids made every card a different statement per list length,
    # and those crowded pg_stat_statements out of its 5,000 slots. opportunity_id is
    # unique and NOT NULL, so NOT IN over it cannot hit the NULL trap.
    test_opps = PulseOpportunity.objects.filter(is_test=True).values("opportunity_id")
    events = PulseEvent.objects.exclude(opportunity_id__in=test_opps)
    works = PulseWork.objects.exclude(opportunity_id__in=test_opps)
    opps = PulseOpportunity.objects.filter(is_test=False)
    rollups = PulseRollup.objects.exclude(opportunity_id__in=test_opps)
    grid_service = None

    if window_from is not None:
        events = events.filter(field_ts__gte=window_from)
        works = works.filter(created_ts__gte=window_from)
        rollups = rollups.filter(bucket_hour__gte=window_from)
    if window_to is not None:
        events = events.filter(field_ts__lt=window_to)
        works = works.filter(created_ts__lt=window_to)
        rollups = rollups.filter(bucket_hour__lt=window_to)

    if org is not None:
        # org_slug is denormalised onto all three spines at ingest, so the
        # partner filter needs no join. Rollups key on opportunity, same as the
        # program path.
        # A partner is an organisation, and one organisation can run several
        # Connect workspaces -- so the filter covers all of them.
        events = events.filter(org_slug__in=org.workspaces)
        works = works.filter(org_slug__in=org.workspaces)
        opps = opps.filter(org_slug__in=org.workspaces)
        rollups = rollups.filter(
            opportunity_id__in=PulseOpportunity.objects.filter(org_slug__in=org.workspaces).values("opportunity_id")
        )

    if opportunity is not None:
        events = events.filter(opportunity_id__in=opportunity_ids)
        works = works.filter(opportunity_id__in=opportunity_ids)
        opps = opps.filter(opportunity_id__in=opportunity_ids)
        rollups = rollups.filter(opportunity_id__in=opportunity_ids)

    if service:
        events = events.filter(service_slug=service)
        works = works.filter(service_slug=service)
        opps = opps.filter(service_slug=service)
        rollups = rollups.filter(
            opportunity_id__in=PulseOpportunity.objects.filter(service_slug=service).values("opportunity_id")
        )
        grid_service = service

    if program is not None:
        pid = program.program_id
        events = events.filter(program_id=pid)
        works = works.filter(program_id=pid)
        opps = opps.filter(program_id=pid)
        rollups = rollups.filter(
            opportunity_id__in=PulseOpportunity.objects.filter(program_id=pid).values("opportunity_id")
        )
        # Cells now carry program_id, so density narrows exactly like the
        # points do. Cells folded before that are null and fall back to
        # delivery type -- see _grid_for.
        grid_service = program.delivery_type or None

    return {
        "program": program,
        "org": org,
        "service": service,
        "opportunity": opportunity,
        # Every opportunity id the selection covers: one, or a whole
        # engagement's cohorts. Restated by anything that filters in raw SQL.
        "opportunity_ids": opportunity_ids,
        "events": events,
        "works": works,
        "opps": opps,
        "rollups": rollups,
        "grid_service": grid_service,
        "window_from": window_from,
        "window_to": window_to,
        # How fixed costs are shown: alongside per-service pay, or spread into it.
        "costs_view": costs.parse_view(request.GET.get("costs")),
    }


def _parse_window_date(raw) -> datetime | None:
    """``YYYY-MM-DD`` -> an aware midnight, or None.

    Returns None for anything unparseable rather than raising: a mistyped date
    in a URL should widen the window back to everything, which is visibly wrong
    on screen, rather than 500 a display that is otherwise fine.
    """
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.strptime(raw, "%Y-%m-%d")
    except ValueError:
        return None
    return parsed.replace(tzinfo=dt_timezone.utc)


def _scope_for(sc):
    """Headline scale — recomputed when a program is selected.

    Unfiltered this is the stored cheap-tier scalar, which counts the whole
    estate for free. Filtered it MUST be recomputed: leaving "498 opportunities
    / 1.65M services" above a single program's map is the same defect as the
    inferred poller and the head-sliced replay -- a true number answering a
    question nobody asked.
    """
    if sc["program"] is None and sc["org"] is None and not sc["service"] and sc["opportunity"] is None:
        row = PulseScalar.objects.filter(key="scope").first()
        return row.value if row else {}

    opps = sc["opps"]
    agg = opps.aggregate(n=Count("id"), visits=Sum("lifetime_visit_count"))
    return {
        # Engagements, not Connect rows: a partner that ran one interview
        # engagement as 37 cohorts ran one thing, and counting the rows said 37.
        "opportunities": (
            len({groups.key_for(oid) for oid in opps.values_list("opportunity_id", flat=True)})
            if groups.any_groups()
            else (agg["n"] or 0)
        ),
        "active_opportunities": opps.filter(is_active=True).count(),
        "lifetime_visits": agg["visits"] or 0,
        # A program is one program; a partner may run several. Counting the
        # distinct programs in scope keeps the header honest under either
        # filter and under both at once.
        "programs": (
            1 if sc["program"] is not None else opps.exclude(program_id=None).values("program_id").distinct().count()
        ),
        # Organisations, not workspaces: a partner running two Connect
        # workspaces is one partner.
        "orgs": len(
            set(_partner_keys(opps.exclude(org_slug="").values_list("org_slug", flat=True).distinct()).values())
        ),
    }


class _UnnamedOrg:
    """A delivery partner Connect will not name to the polling account.

    ``opp_org_program_list`` scopes its ``organizations`` list to the orgs the
    poller is a **member** of, while returning every opportunity under a
    program those orgs *manage* -- which is delivered by other partners
    entirely. Measured on labs prod: 74 distinct partners deliver the work, 10
    of them are named, and the other 64 carry **92.2% of all services**.

    So most partners are visible only as a slug, and there is no endpoint that
    will give up their names -- ``OpportunitySerializer`` also emits
    ``organization`` as a slug.

    The slug is shown verbatim and flagged ``named: False``. It is deliberately
    **not** de-slugified: mechanical title-casing reads plausibly and is wrong
    exactly where it matters: real partner names carry internal capitals,
    hyphens and stylised acronyms that title-casing flattens. A visible
    identifier
    cannot be mistaken for a considered name; a mangled name can.

    Hiding them instead was the worse option: a Partner menu of ten small
    partners, omitting the ones doing 92% of the delivery, would look complete.
    """

    named = False
    funder_slug = ""

    def __init__(self, slug: str):
        self.slug = slug

    @property
    def display_name(self) -> str:
        return self.slug


def _delivery_partner_slugs() -> set:
    """Every org slug that actually appears on an opportunity.

    The authoritative set of delivery partners, which is a superset of the orgs
    Connect names for us -- see ``_UnnamedOrg``.
    """
    return set(PulseOpportunity.objects.exclude(org_slug="").values_list("org_slug", flat=True).distinct())


class _Partner:
    """A delivery partner: one organisation, however many Connect workspaces it runs.

    Connect models an organisation's workspaces as unrelated orgs (the grouping
    FK is not exported -- see ``partner_names``), so COWACDI's main workspace
    and its Connect Interviews workspace arrive as two slugs. Filtering by one
    of them showed half the partner under the whole partner's name.

    ``slug`` is the lead workspace -- the one carrying the most delivery -- and
    is the partner's key in the menu and in links. Any of its workspaces
    resolves to the same partner, so a link to either keeps working.
    """

    def __init__(self, lead, workspaces):
        self._lead = lead
        self.slug = lead.slug
        self.workspaces = tuple(workspaces)
        self.named = bool(getattr(lead, "named", False))
        self.funder_slug = lead.funder_slug

    @property
    def display_name(self) -> str:
        return self._lead.display_name


def _partner_keys(slugs) -> dict:
    """workspace slug -> the organisation that runs it (its slug when unknown).

    Only high-confidence directory matches group workspaces; anything else
    stays its own partner, because folding two organisations together on a
    guess files one's delivery under the other's name.
    """
    slugs = [s for s in slugs if s]
    named = dict(PulseOrganization.objects.filter(slug__in=slugs).values_list("slug", "name"))
    return {s: resolve_partner(s, named.get(s) or "")["parent"] or s for s in slugs}


def _workspace_visits() -> dict:
    """Real (non-test) lifetime delivery per workspace -- how a lead is chosen."""
    return dict(
        PulseOpportunity.objects.exclude(org_slug="")
        .filter(is_test=False)
        .values("org_slug")
        .annotate(v=Sum("lifetime_visit_count"))
        .values_list("org_slug", "v")
    )


def _lead_workspace(workspaces, visits) -> str:
    """The workspace that carries the most delivery; ties broken by slug so it is stable."""
    return min(workspaces, key=lambda s: (-(visits.get(s) or 0), s))


def _resolve_org(slug: str):
    """The partner a workspace slug belongs to, spanning all its workspaces.

    Resolving only against ``PulseOrganization`` would silently ignore the
    filter for 64 of 74 partners -- selecting one would leave the whole
    portfolio on screen under that partner's name, which is the worst available
    outcome: a filter that appears to work and does not.
    """
    delivering = _delivery_partner_slugs()
    if slug not in delivering and not PulseOrganization.objects.filter(slug=slug).exists():
        return None

    keys = _partner_keys(delivering | {slug})
    workspaces = sorted(s for s, key in keys.items() if key == keys[slug])
    lead_slug = _lead_workspace(workspaces, _workspace_visits()) if len(workspaces) > 1 else slug
    lead = PulseOrganization.objects.filter(slug=lead_slug).first() or _UnnamedOrg(lead_slug)
    return _Partner(lead, workspaces)


def _partner_names_allowed(request) -> bool:
    """Whether this response may name delivery partners. **Fails closed.**

    A public link can be minted with ``show_partner_names=False``, and
    ``PulsePublicToken`` has always documented what that means: the page renders
    partners "as descriptors ('a partner in northern Nigeria') instead of
    names". That promise was never implemented -- the flag reached
    ``window.PULSE_CONFIG`` and no card read it -- which was harmless only while
    nothing on screen carried partner identity.

    Enforced HERE rather than in the page, because **this read API is
    unauthenticated**: a clean ``curl`` of ``/labs/pulse/api/summary/`` returns
    200 with the full payload, which it has to, since a public token page has no
    session and its JS still needs to call it. So a client that merely *hid* the
    names would still have been sent them, and an anonymised link's holder could
    read them out of the network tab -- or simply drop the token and ask again.

    Hence the default is **deny**, not allow. Partner names require positive
    authorisation: a labs session, or a token minted to permit them. An
    anonymous caller gets exactly what it gets today, which is a payload with no
    partner identity in it -- so nothing that works now breaks, and naming a
    partner becomes something someone has to be entitled to.
    """
    if getattr(request, "user", None) is not None and request.user.is_authenticated:
        return True
    raw = (request.GET.get("token") or "").strip()
    if not raw:
        return False
    token = PulsePublicToken.objects.filter(token=raw).first()
    return bool(token and token.is_usable and token.show_partner_names)


def _org_label(org, *, country: str = "", allowed: bool = True, index: int = 0) -> str:
    """A partner's name, or the anonymous stand-in used in its place.

    Anonymised partners still need to be told apart -- a filter menu of twenty
    identical "a partner in Nigeria" entries is unusable -- so the stand-in
    carries a stable index over the menu's deterministic order. The index is an
    arbitrary label, not a derived identifier: it says "these are different
    partners" without saying who either of them is.
    """
    if allowed:
        return org.display_name if hasattr(org, "display_name") else (org.name or org.slug)
    where = COUNTRY_NAMES.get(country, "")
    return f"Partner {index} · {where}" if where else f"Partner {index}"


def _org_menu(request):
    """Partners offered in the filter, largest delivery first.

    Empty for a caller not entitled to partner identity. A menu is a list of
    named partners; there is no version of it that both offers the drill-down
    and withholds who the partners are, because "Partner 3 · Nigeria, CHC, 3
    opportunities, $640k" is re-identifiable from a couple of public facts.
    Anonymised links therefore lose this control rather than get a leaky
    version of it, and ``_program_scope`` ignores ``?org=`` for them too.

    Mirrors ``_program_menu``'s hygiene, because the same two traps apply: an
    org with no ingested delivery resolves to a blank screen, and an org whose
    only work is internal scaffolding should not be offered to a funder. The
    latter is judged by the org's programs rather than by its own name --
    Connect marks test *programs*, not test orgs.
    """
    if not _partner_names_allowed(request):
        return []

    # Scaffolding is excluded by dropping test *opportunities* at the source,
    # rather than by asking whether the org owns a non-test program.
    #
    # Those are not the same question, and the difference matters: under
    # Connect's managed model a program belongs to the *managing* org while the
    # opportunities under it belong to the *delivering* partners. So
    # `PulseProgram.org_slug` is the manager, `PulseOpportunity.org_slug` is who
    # actually did the work, and judging a partner by the programs it owns
    # would have hidden almost every real delivery partner -- they own none.
    #
    # Filtering the opportunities also fixes the volume: a partner's menu entry
    # now counts real delivery only, so a test program's 9,035 visits cannot
    # inflate it, and an org whose only work is a test falls out for free by
    # summing to zero.
    # The grouped scans behind the menu (every partner's works, money, fixed costs and
    # sparkline) are the same for every caller and every cost view, and the summary
    # warmer asks for them on every 60s beat while a display is open: shared for
    # PULSE_SUMMARY_SLOW_SECONDS, like the summary's own full-history scans.
    def heavy():
        real_opps = PulseOpportunity.objects.exclude(org_slug="").filter(is_test=False)

        rows = (
            real_opps.values("org_slug")
            .annotate(visits=Sum("lifetime_visit_count"), opps=Count("id"))
            .filter(visits__gt=0)
        )
        by_slug = {r["org_slug"]: r for r in rows}

        recent = {
            r["org_slug"]: r["n"]
            for r in PulseEvent.objects.exclude(org_slug="").values("org_slug").annotate(n=Count("id"))
        }
        # Modal country per partner, so the menu can say where a partner works.
        country_of = {r["org_slug"]: r["country"] for r in real_opps.exclude(country="").values("org_slug", "country")}

        # Money and delivery per partner, carried on the menu row rather than
        # fetched when one is pointed at. The card this feeds appears on hover, and a
        # request per hover would put a query behind a mouse movement -- so each row
        # arrives complete enough to draw the whole card. Two grouped queries against
        # the now-indexed org_slug, both bounded by the number of partners.
        money_of = {
            r["org_slug"]: r
            for r in PulseWork.objects.exclude(org_slug="")
            .exclude(opportunity_id__in=PulseOpportunity.objects.filter(is_test=True).values("opportunity_id"))
            .values("org_slug")
            .annotate(
                works=Count("id"),
                approved=Count("id", filter=Q(status="approved")),
                usd=Sum("usd_to_worker"),
                usd_org=Sum("usd_to_org"),
            )
        }
        spark_of = _weekly_spark_by()
        fixed_of = costs.fixed_for(
            PulseWork.objects.exclude(org_slug="").exclude(
                opportunity_id__in=PulseOpportunity.objects.filter(is_test=True).values("opportunity_id")
            ),
            "org_slug",
        )
        return {
            "by_slug": by_slug,
            "recent": recent,
            "country_of": country_of,
            "money_of": money_of,
            "spark_of": spark_of,
            "fixed_of": fixed_of,
        }

    parts = _slow_cached("menu:orgs", heavy)
    by_slug = parts["by_slug"]
    if not by_slug:
        return []
    recent, country_of, money_of = parts["recent"], parts["country_of"], parts["money_of"]
    spark_of, fixed_of = parts["spark_of"], parts["fixed_of"]
    view = costs.parse_view(request.GET.get("costs"))

    # Built from who actually DELIVERS, with names joined on where Connect gave
    # us one. Iterating PulseOrganization instead would list only the 10
    # partners the poller is a member of and omit the 64 doing 92% of the work
    # -- see _UnnamedOrg.
    named_of = {o.slug: o for o in PulseOrganization.objects.filter(slug__in=by_slug)}

    menu = []
    for slug in by_slug:
        org = named_of.get(slug) or _UnnamedOrg(slug)
        # Connect names 10 of these; the master Organizations list supplies the
        # rest and, more importantly, says which Connect orgs are the SAME real
        # partner -- the largest delivery partner runs two Connect workspaces.
        partner = resolve_partner(org.slug, org.display_name if org.named else "")
        country = country_of.get(org.slug, "")
        m = money_of.get(org.slug) or {}
        worker = float(m.get("usd") or 0)
        org_share = float(m.get("usd_org") or 0)
        approved = m.get("approved") or 0
        works = m.get("works") or 0
        menu.append(
            {
                "slug": org.slug,
                "name": org.display_name,
                # Whether that name is Connect's or just the slug standing in
                # for one. The display marks the difference rather than letting
                # an identifier pass as a considered name.
                "named": bool(getattr(org, "named", False)) or bool(partner["parent"]),
                # The real partner behind this workspace, when we can say so at
                # high confidence. Several Connect orgs can share one.
                "partner": partner["parent"],
                "partner_short": partner["short"],
                "partner_evidence": partner["why"],
                "funder": org.funder_slug,
                "country": country,
                "opportunities": by_slug[org.slug]["opps"],
                "visits": by_slug[org.slug]["visits"],
                "recent_events": recent.get(org.slug, 0),
                "works": works,
                "approved": approved,
                # Share of this partner's work that survived the checks. The
                # denominator is every unit they submitted, not just the paid
                # ones, or the figure would be 100% for everybody.
                "approval_rate": (approved / works) if works else None,
                "usd": worker,
                "usd_org": org_share,
                "usd_total": worker + org_share,
                "rate": ((worker + org_share) / approved) if approved else None,
                "spark": spark_of.get(org.slug, []),
            }
        )
        costs.apply_view(menu[-1], fixed_of.get(org.slug, 0.0), view, rate="rate", units=approved)
    menu = _one_row_per_partner(menu)
    menu.sort(key=lambda m: (-(1 if m["recent_events"] else 0), -m["visits"]))
    return menu


_SUMMED = (
    "opportunities",
    "visits",
    "recent_events",
    "works",
    "approved",
    "usd",
    "usd_org",
    "usd_total",
    # Fixed costs travel with the workspace they were invoiced to, so an
    # organisation's row carries all of them -- see pulse/costs.py.
    "fixed_usd",
    "per_service_usd",
)


def _one_row_per_partner(rows: list) -> list:
    """Fold workspace rows into one row per organisation.

    The picker names organisations, and an organisation can run several Connect
    workspaces -- listing each one put COWACDI in the menu twice under the same
    name. The lead workspace (most delivery) supplies the key, Connect's name
    and the funder; figures are summed; ``workspaces`` lists them all, lead
    first, so the menu can still say where the delivery came from.
    """
    groups: dict = {}
    for row in rows:
        groups.setdefault(row["partner"] or row["slug"], []).append(row)

    out = []
    for members in groups.values():
        members.sort(key=lambda r: (-r["visits"], r["slug"]))
        lead = dict(members[0])
        if len(members) > 1:
            for field in _SUMMED:
                lead[field] = sum(r[field] for r in members)
            lead["country"] = next((r["country"] for r in members if r["country"]), "")
            sparks = [r["spark"] for r in members if r["spark"]]
            lead["spark"] = [sum(week) for week in zip(*sparks)] if sparks else []
            lead["approval_rate"] = (lead["approved"] / lead["works"]) if lead["works"] else None
            lead["rate"] = (lead["usd_total"] / lead["approved"]) if lead["approved"] else None
        lead["workspaces"] = [r["slug"] for r in members]
        out.append(lead)
    return out


def _weekly_spark_by(field: str = "org_slug", qs=None) -> dict:
    """A fixed-length weekly delivery series per group, oldest bucket first.

    Padded to ``WEEKLY_WEEKS`` slots with zeroes for the weeks a partner did
    nothing, so every partner's sparkline shares one x-axis. Without the
    padding a partner active for three weeks and one active for six months
    would draw the same width of chart, which makes a new partner look
    established and an ending one look continuous.
    """
    from django.db.models.functions import TruncWeek

    now = timezone.now()
    start = (now - timedelta(weeks=WEEKLY_WEEKS - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    start = start - timedelta(days=start.weekday())

    base = PulseWork.objects.all() if qs is None else qs
    rows = (
        base.filter(created_ts__gte=start)
        .annotate(bucket=TruncWeek("created_ts"))
        .values(field, "bucket")
        .annotate(n=Count("id"))
    )
    out: dict = {}
    for r in rows:
        if r["bucket"] is None or r[field] in (None, ""):
            continue
        idx = int((r["bucket"] - start).days // 7)
        if not (0 <= idx < WEEKLY_WEEKS):
            continue
        out.setdefault(r[field], [0] * WEEKLY_WEEKS)[idx] = r["n"]
    return out


def _trend_series(sc, connectivity_rows=None) -> list:
    """Full-history weekly trends: verification pass rate and worker connectivity.

    Pass rate comes off the works spine (claimed units vs approved), the same
    ledger the money figures use, so the two can never disagree about what
    "approved" means.

    Connectivity is a judgement about a *worker's week*, not about a
    submission: see ``pulse/connectivity.py`` for the test (was each visit
    sent before the next one was started?) and why it replaced "arrived
    within a day". Each judged worker-week is online, online sometimes, or
    offline; ``online_rate`` is the first share and ``connected_rate`` the
    first two together -- a worker who had signal at least some of the time.

    Only whole weeks tell the truth; the current partial week is flagged the
    same way the delivery series flags it.
    """
    from django.db.models.functions import TruncWeek

    quality = {}
    for r in (
        sc["works"]
        .annotate(bucket=TruncWeek("created_ts"))
        .values("bucket")
        .annotate(works=Count("id"), approved=Count("id", filter=Q(status="approved")))
    ):
        if r["bucket"] is not None:
            quality[r["bucket"]] = r

    if connectivity_rows is None:
        connectivity_rows = connectivity.worker_weeks(sc["events"])
    by_week = connectivity.weekly(connectivity_rows)

    this_week = timezone.now()
    this_week = (this_week - timedelta(days=this_week.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    out = []
    for bucket in sorted(set(quality) | set(by_week)):
        # field_ts comes from the device clock, and a wrong clock produces
        # visits dated months into the future (observed: October 2027). Each
        # would become its own bucket and stretch the axis with empty future.
        # The current week is the last honest bucket; drop anything past it.
        if bucket > this_week:
            continue
        q = quality.get(bucket, {})
        conn = by_week.get(bucket) or {}
        workers = conn.get("workers", 0)
        online = conn.get(connectivity.ONLINE, 0)
        sometimes = conn.get(connectivity.SOMETIMES, 0)
        works = q.get("works", 0)
        approved = q.get("approved", 0)
        out.append(
            {
                "t": int(bucket.timestamp()),
                "works": works,
                "approved": approved,
                "pass_rate": (approved / works) if works else None,
                "workers": workers,
                "online": online,
                "sometimes": sometimes,
                "offline": conn.get(connectivity.OFFLINE, 0),
                "online_rate": (online / workers) if workers else None,
                "connected_rate": ((online + sometimes) / workers) if workers else None,
                "partial": bucket >= this_week,
            }
        )
    return out


def _service_menu():
    """Delivery types offered in the filter, largest first.

    Built from what has actually been delivered rather than from
    ``SERVICE_LABELS``, so the menu can never offer a type that resolves to an
    empty screen -- the table carries 17 labels and only 12 have any work
    against them.

    Counts come from opportunities (lifetime, free) and events (recent), the
    same pair the program menu uses, so "no recent delivery" means the same
    thing in both menus.
    """
    rows = (
        PulseOpportunity.objects.exclude(service_slug="")
        .filter(is_test=False)
        .values("service_slug")
        .annotate(visits=Sum("lifetime_visit_count"), opps=Count("id"))
        .filter(visits__gt=0)
    )
    recent = {
        r["service_slug"]: r["n"]
        for r in PulseEvent.objects.exclude(service_slug="").values("service_slug").annotate(n=Count("id"))
    }
    menu = [
        {
            "slug": r["service_slug"],
            "name": service_label(r["service_slug"]),
            "opportunities": r["opps"],
            "visits": r["visits"],
            "recent_events": recent.get(r["service_slug"], 0),
        }
        for r in rows
    ]
    menu.sort(key=lambda m: (-(1 if m["recent_events"] else 0), -m["visits"]))
    return menu


def _program_menu():
    """Programs offered in the filter.

    Excludes internal scaffolding by name (``is_test``) and anything that has
    never received a visit. Both matter: the test programs carry real volume
    -- one has 9,035 visits -- so they cannot be filtered out by size, and the
    empty ones would pad the menu with dozens of entries that resolve to a
    blank screen.
    """
    rows = (
        PulseOpportunity.objects.exclude(program_id=None)
        .filter(is_test=False)
        .values("program_id")
        .annotate(visits=Sum("lifetime_visit_count"), opps=Count("id"))
        .filter(visits__gt=0)
    )
    by_id = {r["program_id"]: r for r in rows}
    # Stored events are the retention window, not all history. Most of the
    # largest programs by lifetime volume finished months ago, so ordering on
    # lifetime alone puts a blank map at the top of the menu -- picking "[Batch
    # 04] Dimagi-GiveWell CHC Program", 547,474 services, currently yields no
    # points at all because none of them are recent.
    programs = PulseProgram.objects.filter(program_id__in=by_id, is_test=False)
    recent = {
        r["program_id"]: r["n"]
        for r in PulseEvent.objects.exclude(program_id=None).values("program_id").annotate(n=Count("id"))
    }
    menu = [
        {
            "id": p.program_id,
            "name": p.name or f"Program {p.program_id}",
            "delivery_type": p.delivery_type,
            "service_label": service_label(p.delivery_type),
            "opportunities": by_id[p.program_id]["opps"],
            "visits": by_id[p.program_id]["visits"],
            # Lets the menu say which programs are currently delivering
            # rather than letting someone discover it by selecting one.
            "recent_events": recent.get(p.program_id, 0),
        }
        for p in programs
    ]
    # Currently-delivering programs first, each group by lifetime volume.
    menu.sort(key=lambda m: (-(1 if m["recent_events"] else 0), -m["visits"]))
    return menu


WEEKLY_WEEKS = 26


def _activity_strip(sc, hours: int = 24 * 30) -> list:
    """Hourly delivery across the retention window, for the range picker.

    Drawn from the rollups, which exist precisely so no card scans raw events.
    Its purpose is discovery: a partner with two visits all week should LOOK
    like that before anyone drags a range over it, rather than after.
    """
    since = timezone.now() - timedelta(hours=hours)
    return [
        {"t": int(r["bucket_hour"].timestamp()), "n": r["n"]}
        for r in sc["rollups"]
        .filter(bucket_hour__gte=since)
        .values("bucket_hour")
        .annotate(n=Sum("n"))
        .order_by("bucket_hour")
        if r["bucket_hour"] is not None
    ]


def _weekly_rows(sc):
    """Weekly delivery and money for the current scope, from the works spine.

    **Not from the rollups.** Rollups aggregate ``PulseEvent``, which is capped
    at ``PULSE_EVENT_RETENTION_DAYS`` (30) -- so anything drawn from them is a
    one-month window whatever axis label sits under it, and "performance over
    time" over 30 days is a month, not a trend.

    ``PulseWork`` is the spine that carries full history (~53 B/row, no form
    JSON, which is why all 1.65M visits' worth fits in ~87 MB), so a partner's
    trajectory over half a year costs one grouped query against an indexed
    ``created_ts``.

    Returns whole weeks only, oldest first. The current partial week is included
    and flagged, because dropping it makes a live trend look like it stopped and
    keeping it unmarked makes every trend look like it just fell off a cliff.

    Each row carries its fixed-cost share unapplied, as ``_fixed``, so one
    query serves both cost views; ``_weekly_series`` applies the scope's.
    """
    from django.db.models.functions import TruncWeek

    since = timezone.now() - timedelta(weeks=WEEKLY_WEEKS)
    rows = (
        sc["works"]
        .filter(created_ts__gte=since)
        .annotate(bucket=TruncWeek("created_ts"))
        .values("bucket")
        .annotate(
            works=Count("id"),
            approved=Count("id", filter=Q(status="approved")),
            usd=Sum("usd_to_worker"),
            usd_org=Sum("usd_to_org"),
        )
        .order_by("bucket")
    )
    fixed_by_week = costs.fixed_for(
        sc["works"].filter(created_ts__gte=since).annotate(bucket=TruncWeek("created_ts")), "bucket"
    )
    out = []
    for r in rows:
        if r["bucket"] is None:
            continue
        worker = float(r["usd"] or 0)
        org = float(r["usd_org"] or 0)
        out.append(
            {
                "t": int(r["bucket"].timestamp()),
                "works": r["works"],
                "approved": r["approved"],
                "usd": worker,
                "usd_org": org,
                "usd_total": worker + org,
                "_fixed": fixed_by_week.get(r["bucket"], 0.0),
            }
        )
    # Flag the trailing partial week rather than letting it read as a collapse.
    if out:
        week_start = timezone.now() - timedelta(days=timezone.now().weekday())
        cutoff = int(week_start.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        for row in out:
            row["partial"] = row["t"] >= cutoff
    return out


def _weekly_series(sc):
    """``_weekly_rows`` in the scope's view of fixed costs."""
    return [_apply_fixed(row, sc["costs_view"]) for row in _weekly_rows(sc)]


def _apply_fixed(row: dict, view: str, **kw) -> dict:
    """Stamp a row carrying its unapplied fixed share (``_fixed``) in ``view``."""
    return costs.apply_view(row, row.pop("_fixed"), view, **kw)


SUMMARY_WATCHED_KEY = "pulse:summary:watched:v1"


def _shared_key(request, sc) -> str:
    """What makes two summary requests the same scope: the query, minus the
    cost view, and minus ``org`` when it was not honoured (an anonymised
    caller's ``?org=`` is the unscoped view, see ``_program_scope``)."""
    from urllib.parse import urlencode

    drop = {"costs"} | ({"org"} if sc["org"] is None else set())
    return urlencode(sorted((k, v) for k, v in request.GET.items() if k not in drop))


def _slow_cached(scope_key: str, fill):
    """``fill()`` for a summary scope, shared across workers for ``PULSE_SUMMARY_SLOW_SECONDS``.

    The summary's full-history scans of the works spine and the connectivity window
    pass were ~15s of database time per warm, and the warmer runs every 60s while a
    wall display is open: a third of a core on the shared labs database for figures
    that move when the poller ingests (works every two minutes, connectivity by the
    week). 0 computes them every time (tests). The caller deep-copies before changing
    anything, so a cached value is never mutated.
    """
    import hashlib

    from django.core.cache import cache

    seconds = getattr(settings, "PULSE_SUMMARY_SLOW_SECONDS", 600)
    if not seconds:
        return fill()
    key = "pulse:summary:slow:v1:" + hashlib.md5(scope_key.encode()).hexdigest()
    hit = cache.get(key)
    if hit is not None:
        return hit
    value = fill()
    cache.set(key, value, seconds)
    return value


class SummaryView(View):
    """Scalars, rollups, scope and ingest health — everything a card needs at load.

    Cached briefly (``PULSE_SUMMARY_CACHE_SECONDS``): the payload aggregates the
    full-history event table, which crossed 1.6M rows the day the fact store
    was completed -- and with it this endpoint went from instant to ~18s, which
    is what every display's "Connecting…" was waiting on. The data underneath
    only changes on poller ticks, so a short cache loses nothing a wall display
    could show, and ``warm_summary_cache`` recomputes it on a timer so nobody
    pays the cold cost interactively. The key carries the full query string and
    the caller's naming entitlement, so scoped and anonymised variants can
    never serve each other.

    Every viewer's request also marks the summary as WATCHED. The warmer only
    keeps its 60s cadence while that mark is fresh; with nobody watching it
    refreshes rarely and writes a TTL that outlives the gap (``warm_summary_cache``).

    ``shared`` is a dict the caller owns for building several variants of one
    scope: the full-history aggregates are computed once per scope into it and
    each variant only adds what differs (``_build``).
    """

    def get(self, request, refresh=False, ttl=None, shared=None):
        import hashlib
        from urllib.parse import urlencode

        from django.core.cache import cache

        if ttl is None:
            ttl = getattr(settings, "PULSE_SUMMARY_CACHE_SECONDS", 180)
        key = None
        if ttl:
            raw = urlencode(sorted(request.GET.items())) + f"|names={int(_partner_names_allowed(request))}"
            key = "pulse:summary:" + hashlib.md5(raw.encode()).hexdigest()
            if not refresh:
                cache.set(SUMMARY_WATCHED_KEY, 1, getattr(settings, "PULSE_SUMMARY_WATCHED_SECONDS", 900))
                hit = cache.get(key)
                if hit is not None:
                    return HttpResponse(hit, content_type="application/json")

        response = self._build(request, shared)
        if key is not None and response.status_code == 200:
            cache.set(key, response.content, ttl)
        return response

    def _build(self, request, shared=None):
        """The payload: the scope's aggregates, then what this variant changes.

        Variants of one scope differ only in the partner-name entitlement
        (``orgs`` and the ``org`` block) and the view of fixed costs (the money
        and weekly figures). Everything else -- every full-history scan,
        including the connectivity window pass that was ~26% of the database's
        active time on its own -- is the same, so ``_scope_payload`` computes it
        once per scope and ``shared`` hands it to the next variant. Warming four
        variants used to run every scan four times (~54s a warm).
        """
        import copy

        sc = _program_scope(request)
        key = _shared_key(request, sc)
        base = shared.get(key) if shared is not None else None
        if base is None:
            base = self._scope_payload(request, sc)
            if shared is not None:
                shared[key] = base
        payload = copy.deepcopy(base)

        view = sc["costs_view"]
        money = payload["money"]
        for row in money["by_service"]:
            _apply_fixed(row, view, rate="total_rate", units=row["approved"])
        money["by_service"].sort(key=lambda r: -r["usd_total"])
        money["by_service"] = money["by_service"][:12]
        for row in money["by_country"]:
            _apply_fixed(row, view)
        if view == costs.VIEW_SPREAD:
            money["total_paid"] += money["fixed_costs"]
        approved_works = money["approved_works"]
        money["total_per_approved_work"] = money["total_paid"] / approved_works if approved_works else 0
        money["costs_view"] = view
        payload["weekly"] = [_apply_fixed(row, view) for row in payload["weekly"]]

        payload["ingest"] = _ingest_state()
        payload["orgs"] = _org_menu(request)
        payload["org"] = (
            {
                "slug": sc["org"].slug,
                "name": sc["org"].display_name,
                "named": bool(getattr(sc["org"], "named", False)),
                "funder": sc["org"].funder_slug,
            }
            if sc["org"] is not None
            else None
        )
        return JsonResponse(payload)

    def _scope_payload(self, request, sc):
        """Everything in the summary that depends only on the scope.

        Money rows carry their fixed-cost share unapplied (``_fixed``) and the
        service breakdown is neither sorted nor cut: both depend on the cost
        view, which ``_build`` applies per variant.
        """
        window_hours = min(int(request.GET.get("hours", 72)), 24 * 30)
        since = timezone.now() - timedelta(hours=window_hours)

        program = sc["program"]
        off_map = PulseScalar.objects.filter(key="off_map_points").first()

        agg = sc["events"].aggregate(
            n=Count("id"),
            flagged=Count("id", filter=Q(flagged=True)),
            usd=Sum("usd_to_worker"),
        )

        by_status = {
            row["status"]: row["n"] for row in sc["events"].values("status").annotate(n=Count("id")).order_by("-n")
        }
        by_flag = {
            row["flag_type"]: row["n"]
            for row in sc["events"].exclude(flag_type="").values("flag_type").annotate(n=Count("id")).order_by("-n")
        }
        by_country = {
            row["country"]: row["n"]
            for row in sc["events"].exclude(country="").values("country").annotate(n=Count("id")).order_by("-n")
        }

        hourly = list(
            sc["rollups"]
            .filter(bucket_hour__gte=since)
            .values("bucket_hour")
            .annotate(n=Sum("n"), usd=Sum("usd"))
            .order_by("bucket_hour")
        )

        opps = [
            {
                "id": o.opportunity_id,
                "name": o.name,
                "org": o.org_slug,
                "program_id": o.program_id,
                "service": o.service_slug,
                "active": o.is_active,
                "lifetime_visits": o.lifetime_visit_count,
                "usd_per_service": float(o.usd_per_service) if o.usd_per_service else None,
                "currency": o.currency,
            }
            for o in sc["opps"].order_by("-lifetime_visit_count")[:600]
        ]

        # The full-history scans -- the works spine and the connectivity window pass, ~15s
        # together -- move on poller ticks, not per minute. They are computed at most once
        # per PULSE_SUMMARY_SLOW_SECONDS for a scope (``_slow_cached``), so a watched wall
        # display's 60s warm stops re-running all of them every minute.
        def slow_parts():
            # Money comes from the works spine, which carries full history at ~53
            # B/row — not from visits, which are only a rolling window.
            money = sc["works"].aggregate(
                to_workers=Sum("usd_to_worker"),
                to_orgs=Sum("usd_to_org"),
                works=Count("id"),
            )
            # The headline figure is everything verified delivery has moved: the
            # worker's payout AND the delivery organisation's share. Showing only
            # the worker side understated the platform by 47% on real data -- the
            # org share is $422,889 against the workers' $480,144, not a rounding
            # error.
            #
            # These two are ADDITIVE, which is the one thing worth being sure of
            # before summing them -- an inclusive figure would double-count. Two
            # independent confirmations from Connect's own source
            # (opportunity/utils/completed_work.py):
            #
            #   1. They are computed from separate payment-unit fields --
            #      `approved_count * payment_unit.amount` for the worker,
            #      `approved_count * payment_unit.org_amount` for the org.
            #   2. Connect's invoice generator defines the billed total as exactly
            #      this sum: `"total_amount_usd": flw_usd + org_usd`.
            #
            # So this is not our interpretation of the money; it is the arithmetic
            # Connect invoices on. Note org_amount is only set for *managed*
            # opportunities, so `to_orgs` covers a subset of the portfolio -- which
            # is why the split stays on screen beside the total rather than being
            # folded away into one number.
            total_paid = float(money["to_workers"] or 0) + float(money["to_orgs"] or 0)
            approved_works = sc["works"].filter(status="approved").count()
            by_work_status = {
                row["status"]: row["n"] for row in sc["works"].values("status").annotate(n=Count("id")).order_by("-n")
            }
            money_by_country = [
                {
                    "country": row["country"],
                    "name": COUNTRY_NAMES.get(row["country"], row["country"]),
                    "works": row["n"],
                    "usd": float(row["usd"] or 0),
                    "usd_org": float(row["usd_org"] or 0),
                    "usd_total": float(row["usd"] or 0) + float(row["usd_org"] or 0),
                }
                for row in sc["works"]
                .exclude(country="")
                .values("country")
                .annotate(n=Count("id"), usd=Sum("usd_to_worker"), usd_org=Sum("usd_to_org"))
            ]
            money_by_country.sort(key=lambda r: -r["usd_total"])
            # Country comes from the opportunity, and Connect leaves it blank on
            # most of them -- `pulse_backfill --countries` resolves it by sampling a
            # visit's GPS, but any opportunity with no ingested visit stays blank.
            # The excluded rows used to just vanish, so the panel rendered
            # full-width bars over 6% of the money and read as the whole picture.
            # Report the remainder instead: a consumer can then say what the
            # breakdown covers rather than implying it covers everything.
            country_usd = sum(r["usd"] for r in money_by_country)
            country_total = sum(r["usd_total"] for r in money_by_country)
            country_works = sum(r["works"] for r in money_by_country)
            money_country_unattributed = {
                "works": (money["works"] or 0) - country_works,
                "usd": float(money["to_workers"] or 0) - country_usd,
                "usd_share": (country_usd / float(money["to_workers"]) if money["to_workers"] else 0),
                "usd_total": total_paid - country_total,
                "usd_total_share": (country_total / total_paid if total_paid else 0),
            }
            # Rate per service is VOLUME-WEIGHTED, computed from money actually
            # accrued over approved work. Averaging each opportunity's own rate
            # instead lets a two-row test opportunity count as much as a
            # 106,719-work program -- which put "Malaria rapid test" at $17.03
            # when the real program pays $1.08.
            money_by_service = [
                {
                    "service": row["service_slug"],
                    "name": service_label(row["service_slug"]),
                    "works": row["n"],
                    "approved": row["approved"],
                    "usd": float(row["usd"] or 0),
                    "usd_org": float(row["usd_org"] or 0),
                    "usd_total": float(row["usd"] or 0) + float(row["usd_org"] or 0),
                    # Worker payout per approved unit -- what the unit-economics
                    # card ranks. The all-in figure per unit is total_rate.
                    "rate": (float(row["usd"] or 0) / row["approved"]) if row["approved"] else None,
                    "total_rate": (
                        (float(row["usd"] or 0) + float(row["usd_org"] or 0)) / row["approved"]
                        if row["approved"]
                        else None
                    ),
                }
                for row in sc["works"]
                .exclude(service_slug="")
                .values("service_slug")
                .annotate(
                    n=Count("id"),
                    approved=Count("id", filter=Q(status="approved")),
                    usd=Sum("usd_to_worker"),
                    usd_org=Sum("usd_to_org"),
                )
            ]
            # Fixed costs (custom invoices, costs entered in labs): the slice's
            # share by approved units, shown alongside per-service pay or spread
            # into it, per `?costs=`. See pulse/costs.py. Applied per variant in
            # `_build`; here each row only carries its share.
            fixed_total = costs.fixed_for(sc["works"])
            fixed_by_service = costs.fixed_for(sc["works"], "service_slug")
            for row in money_by_service:
                row["_fixed"] = fixed_by_service.get(row["service"], 0.0)
            fixed_by_country = costs.fixed_for(sc["works"], "country")
            for row in money_by_country:
                row["_fixed"] = fixed_by_country.get(row["country"], 0.0)

            # One window-function pass serves both the weekly connectivity trend
            # and the lifetime distribution across workers.
            conn_rows = connectivity.worker_weeks(sc["events"])
            return {
                "money": money,
                "total_paid": total_paid,
                "approved_works": approved_works,
                "by_work_status": by_work_status,
                "money_by_country": money_by_country,
                "money_country_unattributed": money_country_unattributed,
                "money_by_service": money_by_service,
                "fixed_total": fixed_total,
                "weekly": _weekly_rows(sc),
                "trends": _trend_series(sc, conn_rows),
                "connectivity": connectivity.distribution(connectivity.per_worker(conn_rows)),
            }

        slow = _slow_cached(_shared_key(request, sc), slow_parts)
        money = slow["money"]
        total_paid = slow["total_paid"]
        approved_works = slow["approved_works"]
        by_work_status = slow["by_work_status"]
        money_by_country = slow["money_by_country"]
        money_country_unattributed = slow["money_country_unattributed"]
        money_by_service = slow["money_by_service"]
        fixed_total = slow["fixed_total"]

        return {
            "generated_at": timezone.now().isoformat(),
            "scope": _scope_for(sc),
            "program": (
                {
                    "id": program.program_id,
                    "name": program.name,
                    "delivery_type": program.delivery_type,
                    "service_label": service_label(program.delivery_type),
                }
                if program
                else None
            ),
            "service": ({"slug": sc["service"], "name": service_label(sc["service"])} if sc["service"] else None),
            "programs": _program_menu(),
            "services": _service_menu(),
            "weekly": slow["weekly"],
            "trends": slow["trends"],
            "connectivity": slow["connectivity"],
            "activity": _activity_strip(sc),
            "retention_days": visit_history_days(),
            "money": {
                "to_workers": float(money["to_workers"] or 0),
                "to_orgs": float(money["to_orgs"] or 0),
                # Per-service until `_build` applies the cost view, which
                # also sets `total_per_approved_work` and `costs_view`.
                "total_paid": total_paid,
                "works": money["works"] or 0,
                "approved_works": approved_works,
                "usd_per_approved_work": (float(money["to_workers"] or 0) / approved_works if approved_works else 0),
                # The parts either view needs to say what the other would.
                "per_service_paid": total_paid,
                "fixed_costs": fixed_total,
                # Fixed costs on opportunities with no approved work have
                # nothing to spread over; only the unscoped view reports them.
                "fixed_unallocated": (
                    float(costs.fixed_rates()["unallocated"])
                    if sc["program"] is None and sc["org"] is None and not sc["service"] and sc["opportunity"] is None
                    else 0.0
                ),
                "by_work_status": by_work_status,
                "by_country": money_by_country,
                "by_country_unattributed": money_country_unattributed,
                "by_service": money_by_service,
            },
            "stored": {
                "events": agg["n"] or 0,
                "flagged": agg["flagged"] or 0,
                "usd_to_workers": float(agg["usd"] or 0),
                "off_map_points": (off_map.value.get("count", 0) if off_map else 0),
            },
            "by_status": by_status,
            "by_flag": by_flag,
            "by_country": by_country,
            "hourly": [
                {"t": int(r["bucket_hour"].timestamp()), "n": r["n"], "usd": float(r["usd"] or 0)} for r in hourly
            ],
            "opportunities": opps,
            "labels": {
                "countries": COUNTRY_NAMES,
                "flags": FLAG_LABELS,
                "services": SERVICE_LABELS,
            },
        }


def _grid_for(sc):
    """Density cells for the current scope, and whether the match is exact.

    Cells key on program now, so a filtered map narrows its accumulated
    geography the same way its points do. Cells folded before that carry a null
    program and can only be matched on delivery type -- which is why a
    Nigeria-only program could light up Cameroon and DR Congo beside a header
    reading "COUNTRIES 1".

    Those legacy cells are re-derivable rather than lost: the events they came
    from always carried program_id, the fold just never selected it, and visits
    can be re-fetched from Connect. Until that runs they stand in, and the
    response says which of the two it gave you.
    """
    cells = PulseGridCell.objects.all()

    # Unlike the partner filter, this one is exact: cells key on service_slug
    # directly, so the accumulated geography narrows the same way the live
    # points do with nothing inferred.
    if sc["service"]:
        cells = cells.filter(service_slug=sc["service"])

    # A partner has no column on the cell, but it owns programs and cells key
    # on program -- so the accumulated geography narrows through that. It is
    # only as complete as the org's program coverage: an opportunity with no
    # program folded a null-program cell, which cannot be attributed back to
    # a partner. Declared as inexact rather than quietly under-drawn, the same
    # way the program path declares its legacy cells.
    if sc["org"] is not None:
        pids = list(sc["opps"].exclude(program_id=None).values_list("program_id", flat=True).distinct())
        cells = cells.filter(program_id__in=pids) if pids else cells.none()
        unattributed = sc["opps"].filter(program_id=None).exists()
        if sc["program"] is None:
            return cells, not unattributed

    if sc["program"] is None:
        return cells, True

    pid = sc["program"].program_id
    exact = cells.filter(program_id=pid)
    if exact.exists():
        return exact, True
    if sc["grid_service"]:
        return cells.filter(service_slug=sc["grid_service"], program_id=None), False
    return cells.none(), False


class GridView(View):
    """The historical map layer: anonymous ~1 km cells.

    This is what the map is *made of*. Live events light up on top of it, but
    the accumulated shape of where Connect works comes from here — cells that
    outlive the visit rows that produced them, and so keep getting denser while
    labs holds no deep beneficiary-level archive.
    """

    def get(self, request):
        limit = min(int(request.GET.get("limit", 20000)), 60000)
        sc = _program_scope(request)
        cells, exact = _grid_for(sc)
        cells = cells.order_by("-n")[:limit]

        rows = [
            [c.lat_q, c.lon_q, c.n, c.approved_n, c.flagged_n, c.country or None, c.service_slug or None, c.program_id]
            for c in cells
        ]
        return JsonResponse(
            {
                "fields": ["lat_q", "lon_q", "n", "approved_n", "flagged_n", "country", "service", "program_id"],
                # Cells are quantised to 1/100 degree; divide to get coordinates.
                "quantum": 100,
                "cells": rows,
                "total_points": sum(r[2] for r in rows),
                "truncated": len(rows) >= limit,
                # Whether the density shown is this program's own history or
                # a delivery-type approximation standing in for cells folded
                # before program attribution existed.
                "filtered_by": (sc["program"].program_id if exact and sc["program"] else sc["grid_service"]),
                "exact": exact,
            }
        )


class EventsView(View):
    """Live tail. ``since`` is a visit id, matching Connect's own cursor semantics."""

    def get(self, request):
        since = request.GET.get("since")
        # Nearly every live poll arrives already caught up. If its cursor is at
        # the newest visit Pulse holds, nothing is new in ANY scope, so it is
        # answered from the cache without resolving a scope or reading events.
        # Anything newer falls through to the full query as before.
        if since and int(since) >= live.head():
            return JsonResponse({"fields": EVENT_FIELDS, "events": [], "cursor": None, "ingest": _ingest_state()})

        limit = min(int(request.GET.get("limit", 500)), MAX_EVENTS)
        partners = _partner_names_allowed(request)

        qs = _program_scope(request)["events"].order_by("connect_visit_id")
        if since:
            qs = qs.filter(connect_visit_id__gt=int(since))
        else:
            qs = qs.order_by("-connect_visit_id")[:limit]
            rows = sorted(qs, key=lambda e: e.connect_visit_id)
            return JsonResponse(_events_payload(rows, partners))

        return JsonResponse(_events_payload(list(qs[:limit]), partners))


def _events_payload(rows, partners: bool = False) -> dict:
    return {
        "fields": EVENT_FIELDS,
        "events": [_event_row(e, partners) for e in rows],
        "cursor": rows[-1].connect_visit_id if rows else None,
        "ingest": _ingest_state(),
    }


# The header widget refreshes at the hot ingest tier's cadence -- 15s, the
# freshest the poller itself can be -- and every open page shares one
# computation per interval: however many pages are open, the payload is built
# at most four times a minute.
WIDGET_CACHE_KEY = "pulse:widget:v3"


class _HoursBefore(Func):
    """Whole hours between two timestamps: ``floor((a - b) / 1 hour)``."""

    template = "FLOOR(EXTRACT(EPOCH FROM (%(expressions)s)) / 3600)"
    arg_joiner = " - "
    output_field = IntegerField()


WIDGET_CACHE_SECONDS = 15


def widget_payload(now: datetime | None = None) -> dict:
    """Pulse in one line: is it live, how much in the last day, and the latest.

    Built only from the last 24 hours on ``sync_ts`` -- indexed, and the clock
    Pulse trusts (``field_ts`` comes off a handset). Nothing here touches the
    full-history aggregates behind SummaryView, which is what makes it safe to
    put on every page.

    It carries no partner identity and no coordinates: a service, a country,
    and counts. So it needs no naming entitlement and cannot leak one. The
    ingest verdict is reduced to live-or-not and the data's age; the poller
    account and its errors stay on the pages built to show them.
    """
    now = now or timezone.now()
    since = now - timedelta(hours=24)
    test_opps = PulseOpportunity.objects.filter(is_test=True).values("opportunity_id")
    day = PulseEvent.objects.filter(sync_ts__gt=since, sync_ts__lte=now).exclude(opportunity_id__in=test_opps)

    # 24 rolling one-hour bins ending NOW, oldest first: bin 23 is the last
    # sixty minutes. Clock-hour bins were wrong twice over. A 24-hour window
    # spans 25 clock hours, so keeping 24 of them dropped whatever sat in the
    # partial oldest hour from a total that claimed to be the whole day; and
    # the newest bar held only the minutes since the top of the hour, so the
    # sparkline fell off a cliff every hour on the hour. Rolling bins are all
    # the same width and sum to exactly the window. Grouped in SQL, so at most
    # 24 rows come back however busy the day was.
    hourly = [0] * 24
    bins = day.annotate(back=_HoursBefore(Value(now), F("sync_ts"))).values("back").annotate(n=Count("id"))
    for row in bins:
        back = int(row["back"])
        if 0 <= back < 24:
            hourly[23 - back] += row["n"]

    latest = day.exclude(service_slug="").order_by("-sync_ts").only("service_slug", "country", "sync_ts").first()
    ingest = _ingest_state()
    return {
        "live": bool(ingest["live_ok"]),
        "staleness_seconds": ingest["staleness_seconds"],
        "services_24h": sum(hourly),
        "hourly": hourly,
        "countries_24h": day.exclude(country="").values("country").distinct().count(),
        "latest": (
            {
                "service": service_label(latest.service_slug),
                "country": COUNTRY_NAMES.get(latest.country, "") if latest.country else "",
                "seconds_ago": max(int((now - latest.sync_ts).total_seconds()), 0),
            }
            if latest
            else None
        ),
        "poll_seconds": max(WIDGET_CACHE_SECONDS, TIER_INTERVALS_SECONDS[TIER_HOT]),
    }


class WidgetView(View):
    """The Pulse header widget's data. See ``widget_payload``."""

    def get(self, request):
        from django.core.cache import cache

        payload = cache.get(WIDGET_CACHE_KEY)
        if payload is None:
            payload = widget_payload()
            cache.set(WIDGET_CACHE_KEY, payload, WIDGET_CACHE_SECONDS)
        return JsonResponse(payload)


class ReplayView(View):
    """A bounded window for replay.

    Windowed on **field_ts**, not sync_ts. Replay is paced on field time, so
    selecting on arrival time would make a window span far wider than its label
    claims — the prototype's "last 48h" actually covered nine days because of
    the offline-sync tail.
    """

    def get(self, request):
        limit = min(int(request.GET.get("limit", MAX_EVENTS)), MAX_EVENTS)

        # An explicit range wins over the rolling one. The rolling window only
        # bounds the QUERY -- the loop a viewer actually sees is the span
        # between the first and last event that came back, so a partner with two
        # visits ten minutes apart loops over ten minutes however many hours
        # were asked for. Being able to name the range is the only way to say
        # "show me the whole of Tuesday" when Tuesday is mostly empty.
        raw_from = (request.GET.get("from") or "").strip()
        raw_to = (request.GET.get("to") or "").strip()
        start = end = None
        if raw_from and raw_to:
            try:
                start = datetime.fromtimestamp(int(raw_from), tz=dt_timezone.utc)
                end = datetime.fromtimestamp(int(raw_to), tz=dt_timezone.utc)
            except (TypeError, ValueError, OSError, OverflowError):
                start = end = None
            if start and end and end <= start:
                start = end = None
        if start is None:
            hours = min(int(request.GET.get("hours", DEFAULT_REPLAY_HOURS)), 24 * 14)
            end = timezone.now()
            start = end - timedelta(hours=hours)
        hours = max((end - start).total_seconds() / 3600.0, 0.0)

        sc = _program_scope(request)
        partners = _partner_names_allowed(request)
        qs = sc["events"].filter(field_ts__gte=start, field_ts__lte=end)

        # Sample ACROSS the window rather than taking its head. Slicing an
        # ordered queryset returns the chronologically first `limit` rows, which
        # makes a longer window show *less*: asking for 336h returned 2000 rows
        # spanning 12.8h -- 3.8% of what was requested -- and 94% of them
        # Nigeria, because whichever program submitted first monopolises the
        # head. Four of the eight countries with delivery never appeared at all,
        # so the map read as one country however wide the window.
        #
        # Strided on rank in field-time order, so the sample is uniform over the
        # window and fills the point budget exactly. Striding on `visit_id % n`
        # instead is a one-liner but under-delivers whenever ids are sparse
        # relative to the stride -- 12 events at limit 3 yields 2 -- which is the
        # small-window case a country- or day-filtered view actually hits.
        # ROW_NUMBER is exact at every size. Deterministic, so consecutive polls
        # agree and points do not appear and vanish between frames.
        total = qs.count()
        stride = max(1, math.ceil(total / limit)) if total > limit else 1
        if stride > 1:
            # Rank inside the SAME filtered set, or the stride would skip over
            # rows excluded by the program filter and return far fewer than
            # the budget.
            table = PulseEvent._meta.db_table
            where = "field_ts >= %s AND field_ts <= %s"
            params = [start, end]
            # EVERY axis the scope narrowed must be restated here, or the
            # stride samples the whole estate's time range and hands back rows
            # the filter excluded. Program was restated from day one; the
            # single-opportunity life-replay is what surfaced the others.
            if sc["program"] is not None:
                where += " AND program_id = %s"
                params.append(sc["program"].program_id)
            if sc["opportunity"] is not None:
                where += " AND opportunity_id = ANY(%s)"
                params.append(list(sc["opportunity_ids"]))
            if sc["org"] is not None:
                where += " AND org_slug = ANY(%s)"
                params.append(list(sc["org"].workspaces))
            if sc["service"]:
                where += " AND service_slug = %s"
                params.append(sc["service"])
            rows = list(
                PulseEvent.objects.raw(
                    f"""SELECT * FROM (
                            SELECT *, ROW_NUMBER() OVER (ORDER BY field_ts, id) AS rn
                            FROM {table} WHERE {where}
                        ) ranked
                        WHERE (rn - 1) %% %s = 0
                        ORDER BY field_ts, id
                        LIMIT %s""",
                    params + [stride, limit],
                )
            )
        else:
            rows = list(qs.order_by("field_ts")[:limit])

        return JsonResponse(
            {
                "fields": EVENT_FIELDS,
                "events": [_event_row(e, partners) for e in rows],
                "window": {"from": start.isoformat(), "to": end.isoformat(), "hours": hours, "basis": "field_ts"},
                # A sample is not a truncation, and conflating them would let the
                # display claim completeness it does not have. Both are declared.
                "truncated": len(rows) >= limit and stride == 1,
                "sampled": stride > 1,
                "sample_stride": stride,
                "matched": total,
                "ingest": _ingest_state(),
            }
        )


# ---------------------------------------------------------------------------
# Drill-down: a partner, and the workers inside it
# ---------------------------------------------------------------------------
#
# These are on-demand rather than folded into `summary`, because summary is
# polled continuously by every open display and these answer a question nobody
# has asked until they click.
#
# **Workers are opaque.** Connect's export publishes `username` already hashed
# (`985770f1bf2079f58119`), so a worker here is an anonymous identifier with a
# delivery record attached -- there is no name or phone anywhere in Pulse to
# show, by construction. That is what makes a per-worker view safe to put on a
# funder screen at all.

WORKER_ROSTER_LIMIT = 250


def _worker_roster(sc) -> list:
    """Every worker who has delivered inside the current scope.

    Money and volume come from the works spine, which carries full history;
    recency, flags and geography come from events, which are the rolling
    retention window. Neither alone answers "who delivers for this partner and
    how are they doing".
    """
    money = {
        r["worker_hash"]: r
        for r in sc["works"]
        .exclude(worker_hash="")
        .values("worker_hash")
        .annotate(
            works=Count("id"),
            approved=Count("id", filter=Q(status="approved")),
            usd=Sum("usd_to_worker"),
        )
    }
    recent = {
        r["worker_hash"]: r
        for r in sc["events"]
        .exclude(worker_hash="")
        .values("worker_hash")
        .annotate(
            events=Count("id"),
            flagged=Count("id", filter=Q(flagged=True)),
            last_ts=Max("field_ts"),
        )
    }
    country_of = {
        r["worker_hash"]: r["country"]
        for r in sc["events"].exclude(worker_hash="").exclude(country="").values("worker_hash", "country")
    }
    online = connectivity.per_worker(connectivity.worker_weeks(sc["events"]))

    rows = []
    for h in set(money) | set(recent):
        m = money.get(h) or {}
        e = recent.get(h) or {}
        works = m.get("works") or 0
        approved = m.get("approved") or 0
        events = e.get("events") or 0
        flagged = e.get("flagged") or 0
        rows.append(
            {
                # Truncated the same way the ticker truncates it: enough to tell
                # two workers apart on screen, and never the whole identifier.
                "worker": h[:6],
                "worker_full": h,
                "works": works,
                "approved": approved,
                "approval_rate": (approved / works) if works else None,
                "events": events,
                "flagged": flagged,
                "flag_rate": (flagged / events) if events else None,
                "usd": float(m.get("usd") or 0),
                "country": country_of.get(h, ""),
                "last_ts": int(e["last_ts"].timestamp()) if e.get("last_ts") else None,
                # Share of this worker's visits sent before the next was
                # started, and the class it puts them in (None: too few to say).
                "online_share": (online.get(h) or {}).get("share"),
                "online_class": (online.get(h) or {}).get("class"),
            }
        )
    rows.sort(key=lambda r: (-(r["last_ts"] or 0), -r["works"]))
    return rows[:WORKER_ROSTER_LIMIT]


def _opportunity_roster(sc) -> list:
    """The partner's engagements, one row each.

    A partner is not one thing. On real data they run anywhere from one
    opportunity to ninety-one, and a window that renders both identically
    answers "how is this partner doing" without ever saying "at what".

    Volume and money come from the works spine; recency and worker count from
    events. `lifetime_visits` comes off the opportunity itself, which Connect
    keeps current for free, so it survives the event retention window that the
    other two figures are bounded by.
    """
    money = {
        r["opportunity_id"]: r
        for r in sc["works"]
        .values("opportunity_id")
        .annotate(
            works=Count("id"),
            approved=Count("id", filter=Q(status="approved")),
            usd=Sum("usd_to_worker"),
            usd_org=Sum("usd_to_org"),
        )
    }
    live = {
        r["opportunity_id"]: r
        for r in sc["events"]
        .values("opportunity_id")
        .annotate(
            events=Count("id"),
            flagged=Count("id", filter=Q(flagged=True)),
            workers=Count("worker_hash", distinct=True),
            last_ts=Max("field_ts"),
        )
    }
    spark_of = _weekly_spark_by("opportunity_id", qs=sc["works"])
    fixed_of = costs.fixed_for(sc["works"], "opportunity_id")

    rows = []
    for opp in sc["opps"]:
        m = money.get(opp.opportunity_id) or {}
        e = live.get(opp.opportunity_id) or {}
        works = m.get("works") or 0
        approved = m.get("approved") or 0
        events = e.get("events") or 0
        worker = float(m.get("usd") or 0)
        org_share = float(m.get("usd_org") or 0)
        rows.append(
            {
                "id": opp.opportunity_id,
                # Opportunity names are operational ("KMC - UG - PIPN - P1 -
                # Apr 26") and shown verbatim: it is what the partner and
                # Connect both call it, and shortening it in labs would invent
                # a name for something that already has one.
                "name": opp.name or f"Opportunity {opp.opportunity_id}",
                "service": opp.service_slug,
                "service_name": service_label(opp.service_slug),
                "country": opp.country,
                "active": bool(opp.is_active),
                "end_date": opp.end_date.isoformat() if opp.end_date else None,
                "visits": opp.lifetime_visit_count or 0,
                "works": works,
                "approved": approved,
                "approval_rate": (approved / works) if works else None,
                "flagged": e.get("flagged") or 0,
                "flag_rate": ((e.get("flagged") or 0) / events) if events else None,
                "workers": e.get("workers") or 0,
                "usd": worker,
                "usd_total": worker + org_share,
                "rate": ((worker + org_share) / approved) if approved else None,
                "last_ts": int(e["last_ts"].timestamp()) if e.get("last_ts") else None,
                "spark": spark_of.get(opp.opportunity_id, []),
            }
        )
        costs.apply_view(
            rows[-1], fixed_of.get(opp.opportunity_id, 0.0), sc["costs_view"], rate="rate", units=approved
        )
    # Cohorts of one engagement report as one row. Sorted by volume first so
    # the busiest cohort seeds the fold and lends it its delivery type and
    # country; the display order is restored immediately below.
    rows.sort(key=lambda r: -r["visits"])
    rows = groups.collapse(rows)
    # Delivering now first, then by lifetime volume -- the same ordering rule
    # the partner and program menus use, so "recent" means one thing.
    rows.sort(key=lambda r: (-(1 if r["last_ts"] else 0), -r["visits"]))
    return rows


class _ReqWithParams:
    """A request view with different GET params, for one re-scoped read.

    ``_program_scope`` reads straight off ``request.GET``, so asking it a second
    question -- "what would this scope be without the opportunity filter?" --
    means handing it a request whose GET says so. Wrapping is safer than
    mutating: ``request.GET`` is shared with everything downstream.
    """

    def __init__(self, request, params):
        self._request = request
        self.GET = params

    def __getattr__(self, name):
        return getattr(self._request, name)


class PartnerView(View):
    """Everything a partner window shows, for one partner.

    Entitlement is the same as the partner menu's: this is a named partner's
    commercial and quality record, so an anonymised link cannot have it.
    """

    def get(self, request):
        if not _partner_names_allowed(request):
            return JsonResponse({"error": "not_authorised"}, status=403)

        sc = _program_scope(request)
        org = sc["org"]
        if org is None:
            return JsonResponse({"error": "unknown_partner"}, status=404)

        partner = resolve_partner(org.slug, org.display_name if org.named else "")
        works = sc["works"]
        agg = works.aggregate(
            works=Count("id"),
            approved=Count("id", filter=Q(status="approved")),
            usd=Sum("usd_to_worker"),
            usd_org=Sum("usd_to_org"),
        )
        worker = float(agg["usd"] or 0)
        org_share = float(agg["usd_org"] or 0)
        approved = agg["approved"] or 0

        roster = _worker_roster(sc)

        # The engagement list is built WITHOUT the opportunity filter applied.
        # Scoping it too collapses the grid to the one you just picked, which
        # takes away both the way back and the way to any other -- selecting
        # became a one-way door. The figures narrow; the list of what you can
        # narrow to does not.
        unscoped = request.GET.copy()
        unscoped.pop("opportunity", None)
        sc_all = _program_scope(_ReqWithParams(request, unscoped))
        return JsonResponse(
            {
                "generated_at": timezone.now().isoformat(),
                "ingest": _ingest_state(),
                "partner": {
                    "slug": org.slug,
                    "workspace": org.display_name,
                    "workspaces": list(org.workspaces),
                    "name": partner["parent"] or org.display_name,
                    "named": bool(partner["parent"]) or bool(getattr(org, "named", False)),
                    "funder": getattr(org, "funder_slug", ""),
                    "evidence": partner["why"],
                },
                "scope": _scope_for(sc),
                "money": costs.apply_view(
                    {
                        "to_workers": worker,
                        "to_orgs": org_share,
                        "total_paid": worker + org_share,
                        "works": agg["works"] or 0,
                        "approved_works": approved,
                        "rate": ((worker + org_share) / approved) if approved else None,
                        "costs_view": sc["costs_view"],
                    },
                    costs.fixed_for(works),
                    sc["costs_view"],
                    total="total_paid",
                    rate="rate",
                    units=approved,
                ),
                "by_status": {
                    r["status"]: r["n"] for r in works.values("status").annotate(n=Count("id")).order_by("-n")
                },
                "by_service": [
                    {
                        "service": r["service_slug"],
                        "name": service_label(r["service_slug"]),
                        "works": r["n"],
                        "usd": float(r["usd"] or 0),
                    }
                    for r in works.exclude(service_slug="")
                    .values("service_slug")
                    .annotate(n=Count("id"), usd=Sum("usd_to_worker"))
                    .order_by("-n")[:8]
                ],
                "weekly": _weekly_series(sc),
                "opportunities": _opportunity_roster(sc_all),
                "selected_opportunity": groups.key_of(sc["opportunity"]),
                "workers": roster,
                "worker_count": len(roster),
                "workers_truncated": len(roster) >= WORKER_ROSTER_LIMIT,
            }
        )


class ConnectivityView(View):
    """Everything the connectivity page draws, for the current scope.

    Which workers send their work as they go, where they are, and at what hour
    of the day there is signal -- see ``pulse/connectivity.py`` for the test and
    its thresholds, which ride along in ``method`` so the page states them.

    Gated like the partner window: it carries the partner menu, and the map
    places workers (to ~11 km, never fewer than three per cell). Cached per
    scope, because it is three window-function passes over the scoped events.
    """

    CACHE_SECONDS = 10 * 60

    def get(self, request):
        import hashlib
        from urllib.parse import urlencode

        from django.core.cache import cache

        if not _partner_names_allowed(request):
            return JsonResponse({"error": "not_authorised"}, status=403)

        key = "pulse:connectivity:v4:" + hashlib.md5(urlencode(sorted(request.GET.items())).encode()).hexdigest()
        hit = cache.get(key)
        if hit is not None:
            return HttpResponse(hit, content_type="application/json")
        response = self._build(request)
        if response.status_code == 200:
            cache.set(key, response.content, self.CACHE_SECONDS)
        return response

    def _build(self, request):
        sc = _program_scope(request)
        events = sc["events"]
        # Where the visit happened, which is what a map of connectivity is
        # about. Local to this view: no other card filters by country.
        country = (request.GET.get("country") or "").strip().upper()[:2]
        if country:
            events = events.filter(country=country)
        backlog = connectivity.backlog_days()
        skip = [d["date"] for d in backlog]

        rows = connectivity.worker_weeks(events, exclude_days=skip)
        workers = connectivity.merge(connectivity.per_worker(rows), connectivity.worker_profiles(events))

        this_week = timezone.now()
        this_week = (this_week - timedelta(days=this_week.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        weekly = [
            {"t": int(week.timestamp()), **counts, "partial": week >= this_week}
            for week, counts in sorted(connectivity.weekly(rows).items())
            # A wrong device clock dates visits into the future; see _trend_series.
            if week <= this_week
        ]

        org_menu = _org_menu(request)
        by_org = connectivity.breakdown(workers, "org")
        # The menu omits partners it would not offer as a filter; a partner
        # that has workers here still gets its own name rather than its slug.
        org_name = {
            o.slug: o.display_name for o in PulseOrganization.objects.filter(slug__in=[r["key"] for r in by_org])
        }
        # The menu's `name` is Connect's, which for most partners is only the
        # slug; `partner` is the real organisation from the directory.
        org_name.update({o["slug"]: o.get("partner") or o["name"] for o in org_menu})
        for r in by_org:
            r["name"] = org_name.get(r["key"]) or r["key"]
        by_opp = connectivity.breakdown(workers, "opportunity")
        opp_rows = {
            o.opportunity_id: o for o in PulseOpportunity.objects.filter(opportunity_id__in=[r["key"] for r in by_opp])
        }
        for r in by_opp:
            o = opp_rows.get(r["key"])
            r["name"] = (o.name if o else "") or f"Opportunity {r['key']}"
            r["org"] = o.org_slug if o else ""
            r["org_name"] = org_name.get(r["org"]) or r["org"]
            r["active"] = bool(o and o.is_active)
            r["end_date"] = o.end_date.isoformat() if o and o.end_date else None
        by_country = connectivity.breakdown(workers, "country")
        for r in by_country:
            r["name"] = COUNTRY_NAMES.get(r["key"], r["key"])

        program = sc["program"]
        opportunity = sc["opportunity"]
        return JsonResponse(
            {
                "generated_at": timezone.now().isoformat(),
                "program": ({"id": program.program_id, "name": program.name} if program else None),
                "org": ({"slug": sc["org"].slug, "name": sc["org"].display_name} if sc["org"] is not None else None),
                "service": sc["service"] or None,
                "opportunity": (
                    {"key": request.GET.get("opportunity"), "name": getattr(opportunity, "name", "")}
                    if opportunity is not None
                    else None
                ),
                "country": country or None,
                "window": {
                    "from": sc["window_from"].date().isoformat() if sc["window_from"] else None,
                    "to": request.GET.get("to") or None,
                },
                "programs": [{"id": p["id"], "name": p["name"]} for p in _program_menu()],
                "orgs": [{"slug": o["slug"], "name": o["name"]} for o in org_menu],
                "services": [{"slug": m["slug"], "name": m["name"]} for m in _service_menu()],
                "countries": sorted(
                    ({"code": r["key"], "name": r["name"]} for r in by_country), key=lambda c: c["name"]
                ),
                "summary": connectivity.summarise(workers.values()),
                "distribution": connectivity.distribution(workers),
                "weekly": weekly,
                "hours": connectivity.by_hour(events, exclude_days=skip),
                "map": connectivity.tile_levels(workers, connectivity.home_cells(events)),
                "by_org": by_org,
                "by_opportunity": by_opp,
                "by_country": by_country,
                "backlog_days": [{**d, "date": d["date"].isoformat()} for d in backlog],
                "method": connectivity.method(),
            }
        )


class WorkerView(View):
    """One worker's delivery record.

    The identifier is Connect's own hash. Callers pass the truncated form the
    rest of the UI shows, so the lookup is a prefix match -- and a prefix that
    matches more than one worker is refused rather than silently answered with
    whichever came first, which would blend two people's records.
    """

    def get(self, request):
        if not _partner_names_allowed(request):
            return JsonResponse({"error": "not_authorised"}, status=403)

        raw = (request.GET.get("w") or "").strip()
        if not raw:
            return JsonResponse({"error": "no_worker"}, status=400)

        sc = _program_scope(request)
        matches = list(
            sc["events"].filter(worker_hash__startswith=raw).values_list("worker_hash", flat=True).distinct()[:3]
        ) or list(sc["works"].filter(worker_hash__startswith=raw).values_list("worker_hash", flat=True).distinct()[:3])
        if not matches:
            return JsonResponse({"error": "unknown_worker"}, status=404)
        if len(matches) > 1:
            return JsonResponse({"error": "ambiguous_worker", "candidates": len(matches)}, status=409)

        full = matches[0]
        events = sc["events"].filter(worker_hash=full)
        works = sc["works"].filter(worker_hash=full)

        agg = works.aggregate(
            works=Count("id"),
            approved=Count("id", filter=Q(status="approved")),
            usd=Sum("usd_to_worker"),
        )
        ev = events.aggregate(n=Count("id"), flagged=Count("id", filter=Q(flagged=True)), last_ts=Max("field_ts"))
        conn_rows = connectivity.worker_weeks(events)
        conn = connectivity.per_worker(conn_rows).get(full) or {"pairs": 0, "prompt": 0, "share": None, "class": None}
        conn_weeks = [
            {
                "t": int(r.week.timestamp()),
                "pairs": r.pairs,
                "prompt": r.prompt,
                "class": connectivity.classify(r.pairs, r.prompt, connectivity.MIN_PAIRS_WEEK),
            }
            for r in sorted(conn_rows, key=lambda r: r.week)
            if r.week >= timezone.now() - timedelta(weeks=WEEKLY_WEEKS)
        ]

        from django.db.models.functions import TruncWeek

        weekly = [
            {
                "t": int(r["bucket"].timestamp()),
                "works": r["n"],
                "usd": float(r["usd"] or 0),
            }
            for r in works.filter(created_ts__gte=timezone.now() - timedelta(weeks=WEEKLY_WEEKS))
            .annotate(bucket=TruncWeek("created_ts"))
            .values("bucket")
            .annotate(n=Count("id"), usd=Sum("usd_to_worker"))
            .order_by("bucket")
            if r["bucket"] is not None
        ]

        return JsonResponse(
            {
                "generated_at": timezone.now().isoformat(),
                "worker": raw[:6],
                "org": sc["org"].slug if sc["org"] is not None else "",
                "totals": {
                    "works": agg["works"] or 0,
                    "approved": agg["approved"] or 0,
                    "approval_rate": ((agg["approved"] or 0) / agg["works"]) if agg["works"] else None,
                    "usd": float(agg["usd"] or 0),
                    "events": ev["n"] or 0,
                    "flagged": ev["flagged"] or 0,
                    "flag_rate": ((ev["flagged"] or 0) / ev["n"]) if ev["n"] else None,
                    "last_ts": int(ev["last_ts"].timestamp()) if ev.get("last_ts") else None,
                },
                "by_status": {
                    r["status"]: r["n"] for r in works.values("status").annotate(n=Count("id")).order_by("-n")
                },
                "by_flag": {
                    r["flag_type"]: r["n"]
                    for r in events.exclude(flag_type="").values("flag_type").annotate(n=Count("id")).order_by("-n")
                },
                "by_service": [
                    {"service": r["service_slug"], "name": service_label(r["service_slug"]), "works": r["n"]}
                    for r in works.exclude(service_slug="")
                    .values("service_slug")
                    .annotate(n=Count("id"))
                    .order_by("-n")[:6]
                ],
                "weekly": weekly,
                "connectivity": {**conn, "weekly": conn_weeks, "method": connectivity.method()},
                # Same shape and same town-scale rounding as /api/events/,
                # so this adds no location exposure beyond the ticker.
                "recent": [
                    {
                        "t": int(e.field_ts.timestamp()),
                        "lat": round(e.lat, 2) if e.lat is not None else None,
                        "lon": round(e.lon, 2) if e.lon is not None else None,
                        "status": e.status,
                        "flag": e.flag_type or None,
                        "service": e.service_slug or None,
                    }
                    for e in events.order_by("-field_ts")[:60]
                ],
            }
        )


def _last_end_date(cohorts) -> str | None:
    """When the engagement ends: the last of its cohorts to finish."""
    ends = [c.end_date for c in cohorts if c.end_date]
    return max(ends).isoformat() if ends else None


def _budget_usd(cohorts) -> dict:
    """Connect's ``total_budget`` for these cohorts in USD (each at its own ``usd_rate``). ``total_budget_usd`` is None
    unless every cohort's budget and rate are known: a partial sum would read as a smaller budget, not a missing one.
    """
    known = [o for o in cohorts if o.total_budget is not None and o.usd_rate is not None]
    total = sum(float(o.total_budget) * float(o.usd_rate) for o in known)
    return {
        "total_budget_usd": round(total, 2) if cohorts and len(known) == len(cohorts) else None,
        "cohorts_with_budget": len(known),
        "cohorts": len(cohorts),
    }


class OpportunityView(View):
    """Everything the opportunity dossier shows, for one engagement.

    Authenticated-only: the dossier names the partner and itemises money, so a
    public token never reaches it. Every query here is keyed on the indexed
    ``opportunity_id`` -- the full-history event table is large, and this page
    must stay fast enough to open casually.
    """

    def get(self, request):
        if not request.user.is_authenticated:
            return JsonResponse({"error": "not_authorised"}, status=403)
        # One id, or a group's slug for an engagement Connect recorded as
        # several opportunities. The page is the same either way -- the
        # cohorts are listed on it, and every figure covers all of them.
        selected = groups.resolve(request.GET.get("id", ""))
        if selected is None:
            return JsonResponse({"error": "unknown_opportunity"}, status=404)
        group = selected if isinstance(selected, PulseOppGroup) else None
        opp_ids = groups.members(groups.key_of(selected))
        cohorts = list(PulseOpportunity.objects.filter(opportunity_id__in=opp_ids).order_by("-lifetime_visit_count"))
        if not cohorts:
            return JsonResponse({"error": "unknown_opportunity"}, status=404)
        # Identity (delivery type, country, partner, program) comes from the
        # busiest cohort; an engagement's cohorts share all of it.
        opp = cohorts[0]

        from django.db.models.functions import Round, TruncWeek

        events = PulseEvent.objects.filter(opportunity_id__in=opp_ids)
        works = PulseWork.objects.filter(opportunity_id__in=opp_ids)

        ev = events.aggregate(
            n=Count("id"),
            flagged=Count("id", filter=Q(flagged=True)),
            workers=Count("worker_hash", distinct=True),
            first_ts=Min("field_ts"),
            last_ts=Max("field_ts"),
        )
        money = works.aggregate(
            works=Count("id"),
            approved=Count("id", filter=Q(status="approved")),
            usd_workers=Sum("usd_to_worker"),
            usd_org=Sum("usd_to_org"),
        )
        usd_workers = float(money["usd_workers"] or 0)
        usd_org = float(money["usd_org"] or 0)
        approved_works = money["approved"] or 0

        # Full history in one pass -- the point of holding the fact store.
        weekly = [
            {
                "t": int(r["bucket"].timestamp()),
                "n": r["n"],
                "approved": r["approved"],
                "flagged": r["flagged"],
            }
            for r in events.annotate(bucket=TruncWeek("field_ts"))
            .values("bucket")
            .annotate(
                n=Count("id"),
                approved=Count("id", filter=Q(status="approved")),
                flagged=Count("id", filter=Q(flagged=True)),
            )
            .order_by("bucket")
            if r["bucket"] is not None
        ]

        statuses = {r["status"]: r["n"] for r in events.values("status").annotate(n=Count("id")).order_by("-n")}
        flags = {
            r["flag_type"]: r["n"]
            for r in events.exclude(flag_type="").values("flag_type").annotate(n=Count("id")).order_by("-n")[:8]
        }

        paid_by_worker = {
            r["worker_hash"]: float(r["usd"] or 0)
            for r in works.exclude(worker_hash="").values("worker_hash").annotate(usd=Sum("usd_to_worker"))
        }
        workers = [
            {
                "w": r["worker_hash"][:6],
                "events": r["n"],
                "flagged": r["flagged"],
                "usd": round(paid_by_worker.get(r["worker_hash"], 0), 2),
                "last_ts": int(r["last_ts"].timestamp()) if r["last_ts"] else None,
            }
            for r in events.exclude(worker_hash="")
            .values("worker_hash")
            .annotate(n=Count("id"), flagged=Count("id", filter=Q(flagged=True)), last_ts=Max("field_ts"))
            .order_by("-n")[:12]
        ]

        # Town scale (~1.1 km), the same resolution the public grid uses; the
        # dossier map shows footprint, never households.
        points = [
            [r["la"], r["lo"], r["n"]]
            for r in events.filter(lat__isnull=False)
            .annotate(la=Round("lat", 2), lo=Round("lon", 2))
            .values("la", "lo")
            .annotate(n=Count("id"))
            .order_by("-n")[:3000]
        ]

        org = _resolve_org(opp.org_slug) if opp.org_slug else None
        partner = resolve_partner(opp.org_slug, org.display_name if org is not None and org.named else "")
        program = PulseProgram.objects.filter(program_id=opp.program_id).first() if opp.program_id else None

        n = ev["n"] or 0
        return JsonResponse(
            {
                "generated_at": timezone.now().isoformat(),
                "opp": {
                    "id": group.slug if group else opp.opportunity_id,
                    "name": (group.name if group else opp.name) or f"Opportunity {opp.opportunity_id}",
                    "service": opp.service_slug,
                    "service_name": service_label(opp.service_slug),
                    "country": opp.country,
                    "country_name": COUNTRY_NAMES.get(opp.country, opp.country),
                    "active": any(c.is_active for c in cohorts),
                    "end_date": _last_end_date(cohorts),
                    # A resolved parent is a real name; otherwise the slug is
                    # shown verbatim (see _UnnamedOrg for why it is never
                    # title-cased into a plausible-looking wrong name).
                    "partner": partner["parent"]
                    or (org.display_name if org is not None and org.named else opp.org_slug or None),
                    "partner_slug": opp.org_slug or None,
                    "program": program.name if program else None,
                    "program_id": opp.program_id,
                    "lifetime_visits": sum(c.lifetime_visit_count or 0 for c in cohorts),
                    # What Connect actually holds, when an engagement is
                    # several of its opportunities. Empty for an ordinary one.
                    "cohorts": (
                        [
                            {
                                "id": c.opportunity_id,
                                "name": c.name or f"Opportunity {c.opportunity_id}",
                                "visits": c.lifetime_visit_count or 0,
                                "active": bool(c.is_active),
                            }
                            for c in cohorts
                        ]
                        if group
                        else []
                    ),
                    "why_grouped": group.why if group else "",
                },
                "totals": {
                    "events": n,
                    "flagged": ev["flagged"] or 0,
                    "flag_rate": ((ev["flagged"] or 0) / n) if n else None,
                    "workers": ev["workers"] or 0,
                    "first_ts": int(ev["first_ts"].timestamp()) if ev["first_ts"] else None,
                    "last_ts": int(ev["last_ts"].timestamp()) if ev["last_ts"] else None,
                },
                "money": costs.apply_view(
                    {
                        "works": money["works"] or 0,
                        "approved": approved_works,
                        "usd_workers": round(usd_workers, 2),
                        "usd_org": round(usd_org, 2),
                        "usd_total": round(usd_workers + usd_org, 2),
                        "rate": ((usd_workers + usd_org) / approved_works) if approved_works else None,
                        "costs_view": costs.parse_view(request.GET.get("costs")),
                    },
                    costs.fixed_for(works),
                    costs.parse_view(request.GET.get("costs")),
                    rate="rate",
                    units=approved_works,
                ),
                # Connect's budget for the engagement, in USD at each cohort's own rate: how far along a live
                # opportunity is (``money.per_service_usd`` over it), which the invoices build reads.
                "budget": _budget_usd(cohorts),
                # Every invoice Connect holds for this opportunity, with the USD
                # figure labs uses and on what basis (see pulse/costs.py).
                "invoices": [
                    {
                        "number": i.invoice_number,
                        "kind": "service delivery" if i.service_delivery else "fixed cost",
                        "date": i.date.isoformat() if i.date else None,
                        "amount": float(i.amount) if i.amount is not None else None,
                        "currency": opp.currency,
                        "usd": float(i.usd) if i.usd is not None else None,
                        "basis": i.basis,
                    }
                    for i in sorted(
                        [inv for c in costs.opportunity_costs(opp_ids).values() for inv in c.invoices],
                        key=lambda i: (i.date or datetime.min.date()),
                    )
                ],
                "statuses": statuses,
                "flags": {k: {"n": v, "label": FLAG_LABELS.get(k, k)} for k, v in flags.items()},
                "weekly": weekly,
                "workers": workers,
                "points": points,
            }
        )


class _WhereBase(View):
    """The stored where-we-work payload. **Login only.**

    Unlike the rest of this read API it is not open to a public token: the
    payload names delivery partners per admin area, which is exactly what
    ``_partner_names_allowed`` exists to withhold. Failing closed on the whole
    endpoint is simpler and safer than redacting a nested payload.
    """

    key = ""

    def get(self, request):
        if not (getattr(request, "user", None) is not None and request.user.is_authenticated):
            return JsonResponse({"error": "sign in to labs to see this"}, status=403)
        row = PulseScalar.objects.filter(key=self.key).first()
        if row is None:
            return JsonResponse({"error": "not built yet", "built": False}, status=404)
        response = JsonResponse(row.value)
        response["Cache-Control"] = "private, max-age=300"
        return response


class WhereView(_WhereBase):
    key = where.SCALAR_KEY


class WhereGeoView(_WhereBase):
    key = where.GEO_SCALAR_KEY
