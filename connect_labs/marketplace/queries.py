"""What the marketplace screens ask for.

Kept out of the views because these are the questions, and the views are only
their arrangement: a marketplace has two sides, and every query here answers
something about one of them — the organisations that deliver, or the rounds
they answer.

Nothing is stored that can be derived. Delivery comes off the pulse spine at
read time through the same resolver the rest of labs uses, so a partner that
started delivering this morning is delivering here this morning, and the
directory can never disagree with the wall display about who is live.
"""

from __future__ import annotations

import datetime
import decimal
import re
import time

from django.db.models import Count, Max, Prefetch, Q
from django.db.models.fields.json import KeyTransform

from connect_labs.labs.models import LabsOrg
from connect_labs.marketplace import home_country, programs
from connect_labs.marketplace.models import OrgProfile
from connect_labs.solicitations.local_models import (
    ACCESS_OK,
    SOURCE_DIRECTORY,
    Solicitation,
    SolicitationResponse,
)

# The segments people actually work, in the order they are offered. Each one is
# a real job — "who can I still activate", "who can I not even write to" — not a
# permutation of the filter controls.
SEGMENTS = [
    (
        "all",
        "All",
        "Every organization labs knows of, including those Connect has no row for.",
    ),
    ("delivering", "Delivering", "Currently running at least one Connect opportunity."),
    (
        "available",
        "Available",
        "Answered a round, not delivering today. The largest untapped part of the network.",
    ),
    (
        "repeat",
        "Applied more than once",
        "Came back for another round. Interest is already demonstrated.",
    ),
]


# Delivery and workspace resolution both read the pulse spine -- PulseEvent is
# millions of rows -- and both are asked for repeatedly while rendering one
# page: the list, each facet dimension's counts, and the globe all need them.
# So they are cached for a minute, exactly as `partner_names` caches the
# registry and for the same reason: the underlying answer changes when the
# poller ingests, not between two queries in one request.
_CACHE_TTL_SECONDS = 60
# Everything cached for the TTL, keyed by the function that fills it.
_CACHED = (
    "delivering",
    "workspaces",
    "delivered",
    "first_service",
    "committed",
    "fixed",
    "fx",
)
_cache: dict = dict.fromkeys(_CACHED) | {"loaded_at": 0.0}


def invalidate() -> None:
    """Drop the cache. Called after an import, and by tests that seed delivery.

    Clears by iterating `_CACHED` rather than naming each entry: an earlier
    version listed them by hand, and adding a fourth left it uncleared, which
    surfaced as a test that passed alone and failed in the suite — the cache
    from the previous test answering this one.
    """
    _cache.update(dict.fromkeys(_CACHED))
    _cache["loaded_at"] = 0.0
    from django.core.cache import cache

    cache.delete(_SPINE_KEY)
    cache.delete_many(list(_MONEY_KEYS))


def _fresh() -> bool:
    return bool(_cache["loaded_at"]) and (time.monotonic() - _cache["loaded_at"]) < _CACHE_TTL_SECONDS


# The spine aggregate under both answers below is a MIN over every visit labs
# holds -- millions of rows, seconds cold. Held only in the minute-long process
# cache above, each of the three web workers paid it again every minute, so a
# filter click after a pause took 2-4s where a warm one took a quarter of a
# second. It is shared across workers in Redis and re-warmed on beat
# (`marketplace.tasks.warm_network`) before it lapses, so no click pays it.
# What it answers is when a partner FIRST delivered: it changes when a new
# partner starts, which half an hour of staleness does not hide for long.
_SPINE_KEY = "marketplace:first_service_by_partner:v1"
_SPINE_TTL_SECONDS = 30 * 60


def spine_first_service(refresh: bool = False) -> dict:
    """Partner name -> first verified delivery, through the shared cache."""
    from django.core.cache import cache

    if not refresh:
        hit = cache.get(_SPINE_KEY)
        if hit is not None:
            return hit

    from connect_labs.pulse.network_api import first_service_by_partner

    out = dict(first_service_by_partner())
    cache.set(_SPINE_KEY, out, _SPINE_TTL_SECONDS)
    return out


# The program page's money figures (`committed_by_program`, `fixed_costs_by_program`)
# are SUMs over every completed work -- about a second each on production. One was
# held only in the minute-long process cache and the other not at all, so every load
# of /labs/marketplace/ paid ~2s of database time (measured 2026-11-06: 36 queries,
# db_ms ~2,000 of ~2,600). Like the spine above, they are shared across workers in
# Redis and re-warmed by `marketplace.tasks.warm_network`, so no visitor pays them.
# Staleness is bounded by the warm interval: money moves when the poller ingests.
_MONEY_TTL_SECONDS = 30 * 60
_MONEY_KEYS = {
    "committed": "marketplace:committed_by_program:v1",
    "fixed": "marketplace:fixed_costs_by_program:v1",
}


def _shared(name: str, fill, refresh: bool = False):
    """The process cache, then Redis, then `fill()` -- writing back to both."""
    from django.core.cache import cache

    if not refresh:
        if _fresh() and _cache[name] is not None:
            return _cache[name]
        hit = cache.get(_MONEY_KEYS[name])
        if hit is not None:
            _cache[name] = hit
            _cache["loaded_at"] = _cache["loaded_at"] or time.monotonic()
            return hit
    out = fill()
    cache.set(_MONEY_KEYS[name], out, _MONEY_TTL_SECONDS)
    _cache[name] = out
    _cache["loaded_at"] = _cache["loaded_at"] or time.monotonic()
    return out


def delivering_names() -> set[str]:
    """Organisation names with at least one verified service on Connect.

    Cached: this aggregates over the whole pulse spine, and one page render
    asks for it four times over.
    """
    if _fresh() and _cache["delivering"] is not None:
        return _cache["delivering"]

    names = set(spine_first_service())
    _cache["delivering"] = names
    _cache["loaded_at"] = time.monotonic()
    return names


def first_service_by_org_name() -> dict:
    """Organisation name -> the date it first delivered a verified service.

    The date, not just the fact, because "is delivering" and "started
    delivering because of this round" are different claims and only the second
    is interesting on a round page.
    """
    if _fresh() and _cache["first_service"] is not None:
        return _cache["first_service"]

    out = spine_first_service()
    _cache["first_service"] = out
    _cache["loaded_at"] = _cache["loaded_at"] or time.monotonic()
    return out


def workspace_slugs_by_org_name() -> dict[str, set[str]]:
    """Organisation name -> every Connect workspace slug that resolves to it.

    One pass over the distinct slugs rather than a resolve per organisation:
    the directory asks this for 240 organisations at once, and `resolve()` is
    cached per process for a minute, not per call.
    """
    from connect_labs.pulse.models import PulseOpportunity
    from connect_labs.pulse.partner_names import resolve as resolve_partner

    if _fresh() and _cache["workspaces"] is not None:
        return _cache["workspaces"]

    out: dict[str, set[str]] = {}
    slugs = PulseOpportunity.objects.exclude(org_slug="").values_list("org_slug", flat=True).distinct()
    for slug in slugs:
        parent = resolve_partner(slug)["parent"]
        if parent:
            out.setdefault(parent, set()).add(slug)
    _cache["workspaces"] = out
    _cache["loaded_at"] = _cache["loaded_at"] or time.monotonic()
    return out


def delivered_programs_by_org_name() -> dict[str, set[str]]:
    """Organisation name -> the Connect delivery types it has actually run.

    Read off the pulse spine, which carries Connect's own `delivery_type` on
    every opportunity. This is the honest half of the program filter: not
    what an organisation says it does, but what it has been paid to do.
    """
    from connect_labs.pulse.models import PulseOpportunity

    if _fresh() and _cache["delivered"] is not None:
        return _cache["delivered"]

    by_slug: dict[str, set[str]] = {}
    for slug, service in (
        PulseOpportunity.objects.exclude(org_slug="")
        .exclude(service_slug="")
        .filter(is_test=False)
        .values_list("org_slug", "service_slug")
    ):
        # `other` is Connect's unclassified bucket, not a program. Offering
        # it in the filter would put 264 opportunities behind a label that
        # means "we do not know what this is".
        if programs.is_program(service):
            by_slug.setdefault(slug, set()).add(service)

    out: dict[str, set[str]] = {}
    for name, slugs in workspace_slugs_by_org_name().items():
        services = set().union(*(by_slug.get(s, set()) for s in slugs)) if slugs else set()
        if services:
            out[name] = services
    _cache["delivered"] = out
    _cache["loaded_at"] = _cache["loaded_at"] or time.monotonic()
    return out


def fx_rates() -> dict[str, decimal.Decimal]:
    """USD per unit of each currency, from Connect's own conversions.

    Every completed work records what it accrued locally and what Connect
    converted that to, so each opportunity carries a rate Connect actually
    applied. Pooling them per currency covers the opportunities whose own works
    have not been sampled yet.

    The MEDIAN, not the mean: a single opportunity with a malformed accrual
    produced a rate of zero in the first sample of this data, and a mean would
    have carried that into every figure the currency touches.
    """
    from statistics import median

    from connect_labs.pulse.models import PulseOpportunity

    if _fresh() and _cache["fx"] is not None:
        return _cache["fx"]

    seen: dict[str, list] = {}
    for currency, rate in (
        PulseOpportunity.objects.exclude(currency="")
        .exclude(usd_rate=None)
        .filter(usd_rate__gt=0)
        .values_list("currency", "usd_rate")
    ):
        seen.setdefault(currency, []).append(rate)

    out = {currency: median(rates) for currency, rates in seen.items()}
    # A currency is its own unit. Asserting it rather than deriving it means a
    # broken derivation shows up as USD figures that are wrong by a factor,
    # which is visible, instead of quietly rescaling the one currency whose
    # answer everybody knows.
    out["USD"] = decimal.Decimal(1)
    _cache["fx"] = out
    _cache["loaded_at"] = _cache["loaded_at"] or time.monotonic()
    return out


def committed_by_program(refresh: bool = False) -> dict[str, dict]:
    """Per program, through the shared cache (see `_shared`); `_committed_by_program` computes it."""
    return _shared("committed", _committed_by_program, refresh)


def _committed_by_program() -> dict[str, dict]:
    """Per program: what has been deployed, and what live work is still funded.

    Two numbers, deliberately built from different things:

    * DEPLOYED is money Connect actually paid — the USD accrued on every
      completed work, to workers and to organisations. It is not estimated
      from visits: a payment unit can cover several visits, so multiplying
      visits by a per-visit budget overstated delivery wherever it did.

    * REMAINING is budget still available on opportunities that are LIVE —
      active and not past their end date — net of what each has already paid.
      An ended opportunity contributes nothing, however much of its budget went
      unspent: that money expired, it is not waiting to be spent.

      It is an UPPER BOUND, and should be presented as "up to". Real budgets
      are not uniformly spent: across 193 finished real opportunities the
      median paid 40% of its budget and a quarter paid 1% or less. Most of the
      gap is one program — KMC Uganda Roll-out's five opportunities held
      $2.5M between them and paid about $95k — and that program's live
      opportunity is the majority of today's KMC figure. Forecasting a spend
      rate onto it would be inventing a number; saying "up to" is not.

    The second rule is most of the correction. `total_budget` on Connect is a
    ceiling set generously, not a commitment — one Kangaroo Mother Care
    opportunity carried $1.48M of budget and paid $4,722 before it closed — so
    counting ended opportunities put $5M of lapsed allowance into a figure
    that should have been about $1M, and made "remaining" read as twice what
    had ever been spent.

    Figures are USD at the rate Connect applied (see `fx_rates`). Opportunities
    whose budget has not been read, or whose currency has no rate, are left out
    of REMAINING and counted in `unconvertible`, never guessed at.
    """
    from django.db.models import Sum
    from django.utils import timezone

    from connect_labs.pulse.models import PulseOpportunity, PulseWork

    today = timezone.now().date()
    rates = fx_rates()
    # Scaffolding is excluded from both figures, by the flag pulse sets at
    # ingest (`PulseOpportunity.is_test`: a test program, a sandbox or demo
    # org such as ACE's `ai-demo-space`, or an opportunity named as a test).
    # Connect's own `Opportunity.is_test` is part of that flag (the export does
    # carry it; see `normalize.is_test_opportunity`). It matters here more than
    # anywhere: one test opportunity alone carried
    # $312,500 of budget, and ACE's runs were 31 of Malaria's live opportunities.
    test_opps = PulseOpportunity.objects.filter(is_test=True).values("opportunity_id")

    paid = {
        row["opportunity_id"]: (row["worker"] or 0) + (row["org"] or 0)
        for row in PulseWork.objects.values("opportunity_id").annotate(
            worker=Sum("usd_to_worker"), org=Sum("usd_to_org")
        )
    }

    def blank():
        return {
            "deployed": 0,
            "remaining": 0,
            "live_opportunities": 0,
            "unconvertible": 0,
            "currencies": set(),
        }

    out: dict[str, dict] = {}

    # DEPLOYED is pulse's own aggregation, verbatim: completed works grouped by
    # the delivery type stamped on the WORK, scaffolding excluded. That is what
    # the Pulse wall's money-by-service shows, and two labs pages quoting
    # different dollars for the same program is how a dashboard loses trust.
    for row in (
        PulseWork.objects.exclude(service_slug="")
        .exclude(opportunity_id__in=test_opps)
        .values("service_slug")
        .annotate(worker=Sum("usd_to_worker"), org=Sum("usd_to_org"))
    ):
        if programs.is_program(row["service_slug"]):
            out.setdefault(row["service_slug"], blank())["deployed"] = int((row["worker"] or 0) + (row["org"] or 0))

    for opp in (
        PulseOpportunity.objects.exclude(service_slug="")
        .filter(is_test=False)
        .only(
            "opportunity_id",
            "program_id",
            "service_slug",
            "total_budget",
            "currency",
            "usd_rate",
            "is_active",
            "end_date",
        )
    ):
        if not programs.is_program(opp.service_slug):
            continue
        entry = out.setdefault(opp.service_slug, blank())
        spent = decimal.Decimal(paid.get(opp.opportunity_id, 0) or 0)

        live = opp.is_active and (opp.end_date is None or opp.end_date >= today)
        if not live:
            continue
        entry["live_opportunities"] += 1

        rate = opp.usd_rate or rates.get(opp.currency)
        if opp.total_budget is None or not rate or rate <= 0:
            entry["unconvertible"] += 1
            continue
        budget_usd = decimal.Decimal(opp.total_budget) * rate
        # Never below zero: an opportunity can pay out beyond its budget, and
        # "minus $4,000 still available" is not something anyone can act on.
        entry["remaining"] += int(max(budget_usd - spent, 0))
        if opp.currency:
            entry["currencies"].add(opp.currency)

    for entry in out.values():
        entry["currencies"] = sorted(entry["currencies"])
    return out


def services_by_program() -> dict[str, int]:
    """Services delivered per delivery type — pulse's service menu, verbatim.

    Lifetime visit counts off the opportunity mirror, summed by the
    opportunity's delivery type, which is exactly what the Pulse wall's
    program picker reports.
    """
    from django.db.models import Sum

    from connect_labs.pulse.models import PulseOpportunity

    return {
        row["service_slug"]: int(row["visits"] or 0)
        for row in PulseOpportunity.objects.exclude(service_slug="")
        .filter(is_test=False)
        .values("service_slug")
        .annotate(visits=Sum("lifetime_visit_count"))
        if programs.is_program(row["service_slug"])
    }


# The state of a program's market, in the order the page presents them. Each
# is a fact about the numbers, not a label someone chose — so a program moves
# between them on its own as the data does.
# Where a program is in its life, and nothing else. One axis, three stages,
# read straight off whether work is live today and whether any ever was.
#
# This replaced a four-way split whose third section, "Delivered without going
# to market", claimed a program had never been sourced through a round. It
# could not: the only link between a round and a program is the delivery_type
# tag somebody types onto the round in the directory sheet, and that tag is
# blank on plenty of rounds — the rounds table renders them "untagged". An
# untagged round that DID source the work was invisible to the rule, so the
# program was labelled as never having gone to market when it had. Connect
# records no placement from a round to an opportunity, so the claim was not
# derivable from anything we hold; it is gone rather than softened.
#
# The old "more want it than do it" split is gone for a different reason: it
# is a supply-and-demand observation, not a stage of life, and `_note` already
# says it per card in the one place it means something.
# Delivering leads: what is running today is the first thing a visitor should
# see, and the pipeline behind it second (Jonathan, 2026-09-25).
STATES = (
    ("delivering", "Delivering", "Live on Connect today."),
    # No subtitle: the cards already say "N organizations have applied. None has
    # delivered this program on Connect yet." (Jonathan, 2026-11-06.)
    ("design", "In Design and Development", ""),
    (
        "funding",
        "Delivered, awaiting funding",
        "Proven on Connect. Nothing is live today — funding is what would restart it.",
    ),
)


def _state(card: dict) -> str:
    """Live work wins: a program with a live opportunity is delivering, whatever
    else is true of it. Past delivery with nothing live is waiting on money,
    not finished — which is why that section does not say "complete".
    A program someone has said is still in design (`programs.IN_DESIGN`) is
    there before any of that."""
    if card["slug"] in programs.IN_DESIGN:
        return "design"
    if card["live"]:
        return "delivering"
    if card["services"] or card["spent"] or card["delivering"]:
        return "funding"
    return "design"


def _money(n: int) -> str:
    if n >= 1_000_000:
        return f"${n / 1_000_000:.2f}M"
    if n >= 10_000:
        return f"${n / 1_000:.0f}k"
    return f"${n:,}"


def _note(card: dict) -> str:
    """The one thing most worth knowing about this program, from its figures.

    Generated, never written: a hand-written line about a program is true
    the day it is written and quietly false thereafter, and this page is
    meant to stay right as the data moves.
    """
    applied, delivering = card["applied"], card["delivering"]
    if applied and not delivering:
        return f"{applied} organizations have applied. None has delivered this program on Connect yet."
    if card["remaining"]:
        # The card's own "up to … still funded" line already says this, so a
        # note repeating it is left blank rather than said twice.
        return ""
    if card["live"]:
        # Live work with no budget left on it: the paid figure is already on
        # the card, and "no live work is funded" would contradict its LIVE chip.
        return ""
    if card["spent"]:
        return f"{_money(card['spent'])} paid out. No live work is funded right now."
    if delivering:
        orgs = "organization" if delivering == 1 else "organizations"
        return f"Delivered by {delivering} {orgs}. Nothing is live right now."
    return "No delivery recorded yet."


def fixed_costs_by_program(refresh: bool = False) -> dict[str, int]:
    """Fixed costs per delivery type, through the shared cache (see `_shared`)."""
    return _shared("fixed", _fixed_costs_by_program, refresh)


def _fixed_costs_by_program() -> dict[str, int]:
    """Start-up and other fixed costs per delivery type, each opportunity's
    spread over its approved work -- `pulse.costs`, the same share the Pulse
    wall uses, so the two agree in either view."""
    from connect_labs.pulse import costs
    from connect_labs.pulse.models import PulseOpportunity, PulseWork

    real = PulseWork.objects.exclude(
        opportunity_id__in=PulseOpportunity.objects.filter(is_test=True).values("opportunity_id")
    )
    return {k: int(v) for k, v in costs.fixed_for(real, "service_slug").items() if programs.is_program(k)}


def program_cards(view: str = "separate") -> list[dict]:
    """Everything the program page shows, one card per delivery type.

    SPENT and SERVICES are pulse's own figures, computed the way the Pulse wall
    computes them, so the two surfaces agree to the dollar — a test pins that
    against pulse's real endpoint. REMAINING is budget still available on live,
    non-test work, an upper bound (see `committed_by_program`).

    FIXED is start-up and other invoiced costs. ``view="spread"`` folds it into
    SPENT, as the Pulse wall does under the same choice; ``separate`` keeps it
    beside SPENT.
    """
    committed = committed_by_program()
    fixed = fixed_costs_by_program()
    services = services_by_program()
    delivered = delivered_programs_by_org_name()

    delivering: dict[str, int] = {}
    for slugs in delivered.values():
        for slug in slugs:
            delivering[slug] = delivering.get(slug, 0) + 1

    applied: dict[str, set] = {}
    for response in (
        SolicitationResponse.objects.directory_rounds().exclude(llo_entity=None).select_related("solicitation")
    ):
        slug = response.solicitation.delivery_type
        if programs.is_program(slug):
            applied.setdefault(slug, set()).add(response.llo_entity_id)

    rounds: dict[str, int] = {}
    for slug in Solicitation.objects.directory_rounds().values_list("delivery_type", flat=True):
        if programs.is_program(slug):
            rounds[slug] = rounds.get(slug, 0) + 1

    slugs = set(committed) | set(services) | set(applied) | set(rounds) | set(fixed)
    cards = []
    for slug in slugs:
        money = committed.get(slug, {})
        card = {
            "slug": slug,
            "label": programs.label(slug),
            "image": programs.image(slug),
            "services": services.get(slug, 0),
            "spent": money.get("deployed", 0),
            "remaining": money.get("remaining", 0),
            "live": money.get("live_opportunities", 0),
            "delivering": delivering.get(slug, 0),
            "applied": len(applied.get(slug, ())),
            "rounds": rounds.get(slug, 0),
            "fixed": fixed.get(slug, 0),
            "view": view,
        }
        card["per_service_spent"] = card["spent"]
        if view == "spread":
            card["spent"] += card["fixed"]
        card["fixed_fmt"] = _money(card["fixed"])
        total = card["spent"] + card["remaining"]
        card["spent_pct"] = round(card["spent"] * 100 / total, 1) if total else 0
        card["spent_fmt"] = _money(card["spent"])
        card["remaining_fmt"] = _money(card["remaining"])
        card["state"] = _state(card)
        card["note"] = _note(card)
        cards.append(card)

    order = {key: i for i, (key, _, _) in enumerate(STATES)}
    cards.sort(key=lambda c: (order[c["state"]], -c["spent"], -c["applied"], c["label"]))
    position: dict[str, int] = {}
    for card in cards:
        index = position.get(card["state"], 0)
        card["hue"] = programs.section_hue(card["state"], index)
        position[card["state"]] = index + 1
    return cards


def in_segment(row, segment: str, delivering: set[str]) -> bool:
    """Whether one annotated organisation belongs to a segment."""
    if segment == "delivering":
        return row.name in delivering
    if segment == "available":
        return row.name not in delivering
    if segment == "repeat":
        return row.rounds_applied > 1
    return True


def segment_counts(rows, delivering: set[str]) -> dict[str, int]:
    """How many organisations each segment holds, over the rows given.

    Counted over the SAME rows the list is showing, so a count can never
    promise a number the list then fails to produce.
    """
    rows = list(rows)
    return {key: sum(1 for r in rows if in_segment(r, key, delivering)) for key, _, _ in SEGMENTS}


def facet_counts(rows, delivering: set[str]) -> dict[str, list[dict]]:
    """Countries, programs and rounds with the number of organisations in each.

    The point of a facet count is that you see the size of a filter before you
    spend a click on it, so these are computed over the rows currently in
    scope rather than over the whole registry.
    """
    rows = list(rows)
    delivered_by_name = delivered_programs_by_org_name()
    countries: dict[str, int] = {}
    delivered: dict[str, int] = {}
    applied: dict[str, int] = {}
    for row in rows:
        profile = getattr(row, "marketplace_profile", None)
        for country in (profile.countries if profile else None) or []:
            countries[country] = countries.get(country, 0) + 1
        for slug in delivered_by_name.get(row.name, ()):  # noqa: SIM118
            delivered[slug] = delivered.get(slug, 0) + 1
        for slug in applied_programs_of(row):
            applied[slug] = applied.get(slug, 0) + 1

    # From the prefetch rather than a fresh aggregate: the caller has already
    # fetched every organisation with its responses, and asking the database to
    # recount what is in memory is three more round-trips per page.
    per_round: dict[str, dict] = {}
    for row in rows:
        for response in row.solicitation_responses.all():
            round_ = response.solicitation
            entry = per_round.setdefault(round_.slug, {"slug": round_.slug, "title": round_.title, "orgs": set()})
            entry["orgs"].add(row.pk)
    rounds = sorted(
        ({"slug": e["slug"], "title": e["title"], "orgs": len(e["orgs"])} for e in per_round.values()),
        key=lambda e: (-e["orgs"], e["title"]),
    )

    def ranked(counts: dict[str, int]) -> list[dict]:
        return [
            {"value": value, "count": count} for value, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
        ]

    def ranked_programs(counts: dict[str, int]) -> list[dict]:
        # Labelled here rather than in the template: the slug is what the URL
        # carries and the label is what a person reads, and only this module
        # knows that `programs.label` is where the second comes from.
        return [
            {"value": slug, "label": programs.label(slug), "count": count}
            for slug, count in sorted(counts.items(), key=lambda kv: (-kv[1], programs.label(kv[0])))
        ]

    return {
        "countries": ranked(countries),
        "delivered": ranked_programs(delivered),
        "applied": ranked_programs(applied),
        "rounds": [{"value": r["slug"], "label": r["title"], "count": r["orgs"]} for r in rounds],
    }


def network_orgs(readable=None):
    """The organisations that make up the network, as a queryset.

    `readable` (round pks, from `access.readable_round_ids`) limits "answered a
    round" to rounds the viewer may read: that an organisation applied is part
    of its submission. None counts every round, for totals that name nobody.

    `LabsOrg` is labs' ONE registry of organisations, so it also holds the
    companies supply chain buys from — manufacturers, couriers, clearing
    agents, a regulator — which since suppliers became organisations (#2019)
    all have a row. Those are the buyers' vendors, not a delivery network, and
    counting them grew "the network" by twenty overnight without one EOI.

    An organisation is in the network when it has a directory profile (it came
    from the sheet) or answered a round. Anything else is an organisation some
    other feature needed a name for.

    Delivering on Connect is deliberately NOT a way in. Delivery is attributed
    by partner NAME, and only directory organisations can carry one
    (`pulse.partner_names`), so every delivering organisation already has a
    profile. Matching on the name as well let in any other row that happened
    to share it: a demo seed's own copy of a real partner showed up beside
    the directory's row, delivering the same programs.
    """
    applied = SolicitationResponse.objects.directory_rounds().exclude(llo_entity=None)
    if readable is not None:
        applied = applied.filter(solicitation_id__in=readable)
    return LabsOrg.objects.filter(Q(marketplace_profile__isnull=False) | Q(pk__in=applied.values("llo_entity")))


def network_totals() -> dict:
    """The headline figures for the marketplace hero.

    `services` comes from pulse's own opportunity mirror rather than being
    recounted here — it is the same number the wall display shows, and two
    figures for one fact is how a dashboard loses trust.
    """
    from connect_labs.pulse.models import PulseOpportunity

    profiles = OrgProfile.objects.exclude(country_iso3="")
    services = sum(PulseOpportunity.objects.filter(is_test=False).values_list("lifetime_visit_count", flat=True))
    return {
        "organisations": network_orgs().count(),
        "countries": len({p.country_iso3 for p in profiles}),
        "services": services,
        "rounds": Solicitation.objects.directory_rounds().count(),
        "applications": SolicitationResponse.objects.directory_rounds().count(),
        "delivering": len(delivering_names()),
    }


def rounds_with_counts():
    """Every round, with how many applications and organisations it drew."""
    return (
        Solicitation.objects.directory_rounds()
        .annotate(
            applications=Count("responses", distinct=True),
            # Identified organisations PLUS the submissions nobody could attribute.
            # `COUNT(DISTINCT llo_entity_id)` ignores NULLs, so on its own it drops
            # every applicant awaiting a verdict — the French Readers round showed
            # "4 organisations" over a list of five, one of which was simply not
            # matched yet. An unattributed submission is still an applicant; what
            # is unknown is WHICH one, and the verdict count next to it says so.
            # Each is counted separately because assuming two of them are the same
            # organisation is precisely the judgement being deferred.
            organisations=Count("responses__llo_entity_id", distinct=True)
            + Count("responses", filter=Q(responses__llo_entity__isnull=True), distinct=True),
            unresolved=Count(
                "responses",
                filter=Q(responses__match_state=SolicitationResponse.MATCH_UNMATCHED),
                distinct=True,
            ),
        )
        .order_by("-published_on", "title")
    )


# A round is open only if its own dates still say so. `status` is typed onto
# the directory sheet by hand and goes stale the day a deadline passes: every
# round this page called open carried an application deadline already in the
# past, which is the one thing a visitor would act on. The stored status can
# only close a round here, never hold one open past its own deadline or past
# the day it was decided.
def _still_open() -> Q:
    today = datetime.date.today()
    return (
        Q(status="active")
        & Q(decision_on__isnull=True)
        & (Q(application_deadline__isnull=True) | Q(application_deadline__gte=today))
    )


def open_rounds():
    """Rounds still taking applications: said to be active, not yet decided,
    and not past their own deadline."""
    return rounds_with_counts().filter(_still_open())


def closed_rounds():
    """Rounds no longer taking applications, busiest first — the track record."""
    return rounds_with_counts().exclude(_still_open()).order_by("-applications")


def round_since(round_: Solicitation):
    """The date after which delivery could plausibly have come FROM this round.

    The decision date if there is one, else the deadline, else publication.
    """
    return round_.decision_on or round_.application_deadline or round_.published_on


def round_applicants(round_: Solicitation, first_service: dict):
    """Who applied to a round, and what became of them.

    The outcome is the join this whole project exists to make: an EOI answered
    in 2025 and a first delivered service in 2026 live in two systems that have
    never been able to see each other.

    It reports the ORDER of those two events and nothing stronger. An
    organisation already delivering when the round opened did not start because
    of it, and saying only "delivering" of both invites exactly that reading —
    which was the state of this page until someone asked what it meant. One
    that first delivered afterwards is consistent with having won, and that is
    as much as two dates can tell you: this round is not the only thing that
    happened to these organisations.
    """
    since = round_since(round_)
    # An owned call holds its respondents' unsent drafts; nobody but the respondent reads one.
    responses = (
        round_.responses.exclude(status="draft").select_related("llo_entity", "llo_entity__marketplace_profile")
    ).order_by("-submission_date", "source_row")

    # One row per ORGANISATION, not per submission. Four organisations sent the
    # 2025 CHC form twice — the same body, days or months apart, under slightly
    # different spellings of its own name — and listing each submission made
    # them look like separate applicants. Unmatched submissions are never
    # collapsed: two of them being the same organisation is exactly the
    # question nobody has answered yet.
    seen: dict[int, dict] = {}
    out = []
    phone_qids = home_country.phone_question_ids(round_.questions)
    for response in responses:
        org = response.llo_entity
        if org is not None and org.pk in seen:
            seen[org.pk]["submissions"] += 1
            continue
        profile = getattr(org, "marketplace_profile", None) if org else None
        started = first_service.get(org.name) if org is not None else None
        if response.match_state == SolicitationResponse.MATCH_UNMATCHED:
            outcome = "unresolved"
        elif started is None:
            outcome = "never"
        elif since is None or _as_date(started) >= since:
            outcome = "after"
        else:
            outcome = "before"
        row = {
            "response": response,
            "org": org,
            "name": (org.name if org else response.org_name) or "(organization name not given)",
            "country": (profile.countries[0] if profile and profile.countries else response.country_as_submitted),
            # Every country it works in, and the one it is based in: the round
            # table, the country goal and the country counts all use the latter.
            "countries": _countries_named(profile, response),
            **_home(profile, response, phone_qids),
            "outcome": outcome,
            "started": started,
            "submissions": 1,
        }
        if org is not None:
            seen[org.pk] = row
        out.append(row)
    return out


_OUTCOME_RANK = {"pick": 0, "backup": 1, "waitlist": 2, "pass": 3, "": 4}


def _review_sort_key(review) -> str:
    """Text that sorts pick, backup, waitlist, pass, then unreviewed; best score first within each."""
    if review is None:
        return "5-999"
    return f"{_OUTCOME_RANK.get(review.outcome, 4)}-{999 - (review.score or 0):03d}"


def _effective_scores(review) -> dict:
    """A review's score per criterion. One that adds to the AI's keeps the AI's where it set none."""
    if review is None:
        return {}
    scores = dict(review.criteria_scores or {})
    if review.stance == "adds" and review.based_on is not None:
        scores = {**(review.based_on.criteria_scores or {}), **scores}
    return scores


def _effective_flags(review) -> list[str]:
    """A review's flags as defined flags, the AI's included when it adds to the AI's review.

    Free-text flags written before the list existed read as the flag they meant
    (`vocabulary.LEGACY_FLAGS`); one that matches nothing is kept as written.
    """
    from connect_labs.solicitations import vocabulary

    if review is None:
        return []
    flags = list(review.based_on.flags or []) if review.stance == "adds" and review.based_on is not None else []
    flags += list(review.flags or [])
    return list(dict.fromkeys(vocabulary.flag_key(f) or str(f) for f in flags))


def review_status(
    round_: Solicitation, applicants: list[dict], version: str | None = None, kind: str | None = None
) -> dict:
    """Where each applicant stands in review, and how far the round has got.

    `kind="ai"` reads the AI's reviews alone, as the Review tab's AI Review and
    AI Analysis steps do: there a person's review would hide the very scores
    being judged. By default every review counts, a person's first.

    A person's review outranks the AI's: an applicant shows the outcome of its
    latest human review when it has one, else the AI's, marked as unchecked.
    Sets `a["review"]` on each applicant to {outcome, label, by_person, people,
    has_ai, score, sort}, and once any review exists re-orders `applicants`
    picks first.
    """
    from connect_labs.solicitations.local_models import REVIEW_AI, SolicitationReview

    by_response: dict[int, list] = {}
    if version and version != round_.rubric_version:
        # An earlier version: the reviews scored on it, standing or since replaced.
        reviews = SolicitationReview.all_versions.filter(
            response__solicitation=round_, provenance__rubric_version=version
        ).select_related("based_on")
    else:
        reviews = SolicitationReview.objects.filter(response__solicitation=round_).select_related("based_on")
    if kind:
        reviews = reviews.filter(kind=kind)
    for review in reviews.order_by("review_date", "pk"):
        by_response.setdefault(review.response_id, []).append(review)
    counts = {"people": 0, "ai_only": 0, "none": 0, "outcomes": {}, "next_pk": None}
    for a in applicants:
        reviews = by_response.get(a["response"].pk, [])
        people = [r for r in reviews if r.kind != REVIEW_AI]
        ai = [r for r in reviews if r.kind == REVIEW_AI]
        lead = (people or ai or [None])[-1]
        a["review"] = {
            "outcome": lead.outcome if lead else "",
            "label": lead.get_outcome_display() if lead and lead.outcome else "",
            "by_person": bool(people),
            "people": len(people),
            "has_ai": bool(ai),
            "score": lead.score if lead else None,
            # Sorts pick, backup, waitlist, pass, then unreviewed; best score first within each.
            "sort": _review_sort_key(lead),
            "criteria_scores": _effective_scores(lead),
            "flags": _effective_flags(lead),
            # The criteria version it scored against, so a page can say when
            # the round's criteria have moved on since.
            "rubric_version": str((lead.provenance or {}).get("rubric_version") or "") if lead else "",
        }
        if people:
            counts["people"] += 1
        elif ai:
            counts["ai_only"] += 1
        else:
            counts["none"] += 1
        if lead and lead.outcome:
            counts["outcomes"][lead.outcome] = counts["outcomes"].get(lead.outcome, 0) + 1
    # Once anything is reviewed the list is a shortlist: picks first, best score
    # first. Sorted in place, so the round page, "Next to check" and the
    # response page's previous/next all walk the same order.
    if by_response:
        applicants.sort(key=lambda a: a["review"]["sort"])
    counts["next_pk"] = next((a["response"].pk for a in applicants if not a["review"]["by_person"]), None)
    return counts


def round_opened(round_: Solicitation):
    """When the round started taking applications: published, else its first submission."""
    if round_.published_on:
        return round_.published_on
    first = round_.responses.exclude(submission_date=None).order_by("submission_date").first()
    return _as_date(first.submission_date) if first else None


def round_mix(round_: Solicitation, applicants: list[dict]) -> dict:
    """Who among a round's applicants was new to the network, and where they work.

    Returning means there is evidence the organisation was in the network before
    the round opened: it answered an earlier round, the directory dates its
    joining earlier, or it was already delivering on Connect. Anything else is
    new, including every submission nobody has matched yet: an organisation the
    directory cannot place is not one it already knew.

    Countries count organisations, not submissions, and an organisation that
    works in two countries counts in both, so the counts can sum past the total.
    """
    opened = round_opened(round_)
    org_ids = [a["org"].pk for a in applicants if a["org"] is not None]
    earlier = set()
    if opened is not None and org_ids:
        earlier = set(
            SolicitationResponse.objects.directory_rounds()
            .filter(llo_entity_id__in=org_ids, submission_date__date__lt=opened)
            .exclude(solicitation=round_)
            .values_list("llo_entity_id", flat=True)
        )

    returning = 0
    countries: dict[str, int] = {}
    for a in applicants:
        org = a["org"]
        profile = getattr(org, "marketplace_profile", None) if org else None
        if org is not None and opened is not None:
            joined = profile.joined_at if profile else None
            if (
                org.pk in earlier
                or (joined is not None and joined < opened)
                or (a["started"] is not None and _as_date(a["started"]) < opened)
            ):
                returning += 1
        country = a.get("home_country") or "Not stated"
        countries[country] = countries.get(country, 0) + 1

    priority = list(round_.priority_countries or [])
    rank = {name: i for i, name in enumerate(priority)}
    # Priorities first, most applicants first (ties in the order the funders
    # gave them), and shown even at zero: a priority nobody applied from is
    # the finding, not a gap to hide.
    first = sorted(((name, countries.get(name, 0)) for name in priority), key=lambda kv: -kv[1])
    rest = sorted(
        ((k, v) for k, v in countries.items() if k not in rank),
        key=lambda kv: (kv[0] == "Not stated", -kv[1], kv[0]),
    )
    return {
        "new": len(applicants) - returning,
        "returning": returning,
        "country_count": len([c for c in countries if c != "Not stated"]),
        "priority": first,
        "priority_applicants": sum(count for _, count in first),
        # Most applicants first; "Not stated" last whatever its size.
        "countries": rest,
    }


def _home(profile, response, phone_qids: list[str], answers: dict | None = None) -> dict:
    """The country an applicant is based in, and how that was decided (`home_country`).

    `answers` holds the phone answers when the caller read only those, not the whole submission.
    """
    from connect_labs.solicitations.answers import answer_text

    answers = (response.responses or {}) if answers is None else answers
    named = _countries_named(profile, response)
    # The first number that dials a country it works in: a head-office number
    # abroad must not hide a local one given in the next question.
    phones = [answer_text(answers.get(q)) for q in phone_qids]
    phone = next((p for p in phones if home_country.dialled_country(p) in named), "")
    country, basis = home_country.home_country(named, profile, phone)
    return {"home_country": country, "home_basis": basis, "home_basis_text": home_country.BASIS_TEXT.get(basis, "")}


def _countries_named(profile, response) -> list[str]:
    """Where an applicant works: the directory's word for it, else what it wrote on the form."""
    if profile and profile.countries:
        return list(profile.countries)
    from connect_labs.marketplace import countries as country_names

    names, _ = country_names.parse_cell(response.country_as_submitted or "")
    return names


def _as_date(value):
    return value.date() if hasattr(value, "date") else value


def submission_trend(round_: Solicitation, buckets: int = 26) -> list[dict]:
    """When this round's submissions actually arrived.

    A round reads as one event and is not: the 2025 CHC round took submissions
    from February to September. The shape of that — a burst on announcement, a
    tail, a second burst when somebody re-shared it — is the thing a total
    cannot show.

    Bucketed by week, or by day when the whole round ran inside three weeks,
    because thirty bars of one submission each says less than seven of four.
    """
    priority = set(round_.priority_countries or [])
    # (date, in a priority country). With no priorities nothing is, and the
    # chart stays the single series it always was.
    phone_qids = home_country.phone_question_ids(round_.questions)

    def based_in_priority(r, phones: dict) -> bool:
        profile = getattr(r.llo_entity, "marketplace_profile", None) if r.llo_entity else None
        return _home(profile, r, phone_qids, phones)["home_country"] in priority

    # The dates need no answers, and where an applicant is based needs only its phone numbers:
    # the answers whole are the largest column on the page, and `round_applicants` has read them already.
    responses = round_.responses.exclude(submission_date=None)
    if priority:
        phones = {f"_phone_{i}": KeyTransform(qid, "responses") for i, qid in enumerate(phone_qids)}
        arrivals = sorted(
            (
                _as_date(r.submission_date),
                based_in_priority(r, {qid: getattr(r, name) for name, qid in zip(phones, phone_qids)}),
            )
            for r in responses.select_related("llo_entity", "llo_entity__marketplace_profile")
            .defer("responses")
            .annotate(**phones)
        )
    else:
        arrivals = sorted((_as_date(d), False) for d in responses.values_list("submission_date", flat=True))
    dates = [d for d, _ in arrivals]
    if len(dates) < 2:
        return []

    first, last = dates[0], dates[-1]
    span = (last - first).days
    step = 1 if span <= 21 else 7
    edges = []
    cursor = first
    while cursor <= last and len(edges) < 400:
        edges.append(cursor)
        cursor += datetime.timedelta(days=step)

    counts = [0] * len(edges)
    in_priority = [0] * len(edges)
    for value, is_priority in arrivals:
        index = min((value - first).days // step, len(edges) - 1)
        counts[index] += 1
        in_priority[index] += is_priority

    peak = max(counts) or 1
    return [
        {
            "start": edge,
            "count": count,
            "priority": hit,
            # Percentage rather than pixels: the bar is drawn by the template
            # and has to survive whatever width the column ends up being. The
            # priority share is of the BAR, so the two segments stack to `pct`.
            "pct": round(count * 100 / peak, 1),
            "priority_pct": round(hit * 100 / count, 1) if count else 0,
            "days": step,
        }
        for edge, count, hit in zip(edges, counts, in_priority)
    ]


def unreadable_rounds():
    """Rounds labs could not open. Not the same as rounds nobody applied to."""
    return Solicitation.objects.directory_rounds().exclude(sa_access_state=ACCESS_OK).order_by("title")


def map_points(rows, delivering: set[str]) -> list[dict]:
    """The organisations as points on the globe: one dot per organisation, at
    its head office.

    This map answers "where are our partners". Where an organisation works, or
    could work, is a different question: ``OrgProfile.operating_areas`` holds
    it, and it belongs on a map of its own. Drawn here, one organisation that
    listed eight countries of operation became eight hollow rings.

    Precision travels with every point, because the sources behind it are not
    equivalent: a town is a pin, a region is a district, a country is a whole
    country. The globe draws them differently and the legend says so -- a map
    that hides the difference draws a rooftop from the word "Nigeria".
    """
    points = []
    for row in rows:
        profile = getattr(row, "marketplace_profile", None)
        if profile is None or profile.lat is None or profile.lon is None:
            continue
        points.append(
            {
                "name": row.name,
                "short": row.short_name or row.name,
                "slug": row.slug,
                "lat": profile.lat,
                "lon": profile.lon,
                "precision": profile.location_precision or "country",
                "place": profile.location_label or "",
                "iso3": profile.country_iso3 or "",
                "delivering": row.name in delivering,
                "contacts": row.contact_count,
                "applications": row.application_count,
            }
        )
    return points


def facet_rail(facets: dict, selected: dict, querydict) -> list[dict]:
    """The facet rail: every value, its size, and the URL that toggles it.

    The toggle URL is built here rather than in the template because it has to
    PRESERVE the rest of the query — a facet that silently dropped the search
    box or the segment when clicked would be worse than no facet at all — and
    because a checked value's link must REMOVE it, which is not something a
    template can express.
    """
    # Two program dimensions rather than one, because they answer different
    # questions and the gap between them is the interesting one: an
    # organisation that has APPLIED to a program it has never DELIVERED is
    # exactly who a round is looking for.
    sections = [
        ("country", "Country", facets["countries"], selected["countries"], None),
        (
            "delivered",
            "Has delivered",
            facets["delivered"],
            selected["delivered"],
            "label",
        ),
        ("applied", "Has applied for", facets["applied"], selected["applied"], "label"),
    ]

    out = []
    for param, title, values, chosen, label_key in sections:
        rows = []
        for entry in values:
            value = entry["value"]
            on = value in chosen
            params = querydict.copy()
            current = [v for v in params.getlist(param) if v]
            params.setlist(param, [v for v in current if v != value] if on else current + [value])
            rows.append(
                {
                    "value": value,
                    "label": entry.get(label_key) if label_key else value,
                    "count": entry["count"],
                    "selected": on,
                    "url": "?" + params.urlencode(),
                }
            )
        # One link that ticks every value, or clears them all once every
        # value is ticked. Built like the rows' links, so it keeps the rest
        # of the query too.
        values_here = [entry["value"] for entry in values]
        every = bool(values_here) and all(v in chosen for v in values_here)
        params = querydict.copy()
        if every:
            params.setlist(param, [])
        else:
            current = [v for v in params.getlist(param) if v]
            params.setlist(param, current + [v for v in values_here if v not in current])
        out.append(
            {
                "param": param,
                "title": title,
                "rows": rows,
                "chosen": len(chosen),
                "all_selected": every,
                "toggle_all_url": "?" + params.urlencode(),
            }
        )
    return out


def all_rows_with_rounds(readable=None):
    """Every organisation in the network, its profile and its rounds, in ONE trip.

    Only the rounds in `readable` (round pks, `access.readable_round_ids`) are
    fetched and counted, so what an organisation applied to -- its programs,
    its rounds, whether it came back -- shows only to people who may read
    those submissions. A page always passes it; None (every round) is for
    code that shows no one anything.

    The network page filters the same population five ways — the list, each of
    the three facet dimensions, and the globe. Re-running the query for each is
    five round-trips for one page, and at a few hundred organisations the whole
    population is smaller than a single page of most tables. So it is fetched
    once and sliced in Python, which turns four queries and three aggregates
    into one query and some list comprehensions.

    If this registry ever reaches the tens of thousands, this is the decision to
    revisit: the fix then is to push filtering back into SQL and paginate, not
    to fetch more rows into memory.
    """
    responses = (
        SolicitationResponse.objects.directory_rounds()
        .select_related("solicitation")
        .order_by("-solicitation__published_on")
    )
    # Responses to owned calls are confidential to their owner; only directory
    # rounds are counted here (the prefetch above is filtered the same way).
    directory = Q(solicitation_responses__solicitation__source=SOURCE_DIRECTORY)
    if readable is not None:
        responses = responses.filter(solicitation_id__in=readable)
        directory &= Q(solicitation_responses__solicitation_id__in=readable)
    return list(
        network_orgs(readable)
        .select_related("marketplace_profile")
        .prefetch_related(Prefetch("solicitation_responses", queryset=responses))
        .annotate(
            contact_count=Count("contacts", distinct=True),
            application_count=Count("solicitation_responses", filter=directory, distinct=True),
            # Distinct ROUNDS, not submissions. An organisation that sent the
            # same round's form twice has not "come back for another round",
            # which is what the segment below claims of it.
            rounds_applied=Count("solicitation_responses__solicitation", filter=directory, distinct=True),
            last_applied=Max("solicitation_responses__submission_date", filter=directory),
        )
        .order_by("name")
    )


def applied_programs_of(org, readable=None) -> set[str]:
    """The delivery types this organisation has applied to work on.

    Reads the prefetch. An untagged round contributes nothing rather than an
    empty-string facet — "we have not decided what program this round is" is
    not a program anybody can filter on. `readable` (round pks) drops rounds
    the viewer may not read; None trusts a prefetch already filtered by them.
    """
    return {
        r.solicitation.delivery_type
        for r in org.solicitation_responses.all()
        if r.solicitation.source == SOURCE_DIRECTORY
        and (readable is None or r.solicitation_id in readable)
        and programs.is_program(r.solicitation.delivery_type)
    }


def matches(
    org,
    *,
    query="",
    countries=(),
    delivered=(),
    applied=(),
    rounds=(),
    delivered_by_name=None,
) -> bool:
    """Whether one organisation survives the facet filters.

    Values WITHIN a dimension are an OR and dimensions are an AND, because that
    is what "Uganda or Malawi, and delivers KMC" means to the person ticking
    them.

    Country stays a substring match because the sheet's country cell is free
    text ("Congo, the Democratic Republic of the"). Programs are matched
    exactly: they are Connect's own slugs, not prose, and a substring rule over
    a controlled vocabulary only invents false positives. ``rounds`` keeps the
    organisations that answered one of those rounds (a round page's map link).
    """
    profile = getattr(org, "marketplace_profile", None)

    if query:
        needle = query.lower()
        if needle not in org.name.lower() and needle not in (org.short_name or "").lower():
            return False
    if countries:
        have = [c.lower() for c in ((profile.countries if profile else None) or [])]
        if not any(any(v.lower() in c for c in have) for v in countries):
            return False
    if delivered:
        by_name = delivered_programs_by_org_name() if delivered_by_name is None else delivered_by_name
        if not (by_name.get(org.name, set()) & set(delivered)):
            return False
    if applied and not (applied_programs_of(org) & set(applied)):
        return False
    if rounds and not (rounds_of(org) & set(rounds)):
        return False
    return True


def rounds_of(org) -> set[str]:
    """The slugs of the rounds this organisation answered.

    Reads the prefetch (`all_rows_with_rounds`), which holds only the rounds the
    viewer may read, so a round filter never reveals who answered someone
    else's round.
    """
    return {r.solicitation.slug for r in org.solicitation_responses.all()}


def supply_tenders_open() -> int:
    """Tenders open to all suppliers on the public supply marketplace (/supply/market/)."""
    from connect_labs.supply_chain.models import Tender

    return Tender.objects.filter(status="open", visibility="public").count()


def _median(values: list[float]):
    ordered = sorted(values)
    if not ordered:
        return None
    middle = len(ordered) // 2
    return ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2


def _mean(values: list[float]):
    return sum(values) / len(values) if values else None


def round_scores(round_: Solicitation, applicants: list[dict], criteria: list | None = None) -> dict:
    """How a round's applicants scored, criterion by criterion. Call after `review_status`.

    Each criterion carries how many applicants were scored on it, the mean and
    median, how the scores spread over 1-10, and the mean for those picked or
    kept as backups against everyone else: a criterion whose two means sit
    together is not what decided the slate. Every figure is the lead review's
    (a person's, else the AI's), the same one the round page shows.
    """
    from connect_labs.solicitations import vocabulary

    shortlisted = set(vocabulary.SHORTLIST)
    rubric = (round_.evaluation_criteria if criteria is None else criteria) or []
    criteria = []
    for c in rubric:
        scored = [
            (a, float(a["review"]["criteria_scores"][c["id"]]))
            for a in applicants
            if isinstance(a["review"]["criteria_scores"].get(c["id"]), (int, float))
        ]
        values = [v for _, v in scored]
        buckets = [0] * 10
        for v in values:
            buckets[min(max(int(round(v)), 1), 10) - 1] += 1
        tallest = max(buckets) or 1
        kept = [v for a, v in scored if a["review"]["outcome"] in shortlisted]
        rest = [v for a, v in scored if a["review"]["outcome"] not in shortlisted]
        criteria.append(
            {
                "id": c["id"],
                "name": c["name"],
                "weight": c.get("weight") or 0,
                "scoring_guide": c.get("scoring_guide") or "",
                "scored": len(values),
                "mean": _mean(values),
                "median": _median(values),
                "spread": [
                    {"score": i + 1, "count": n, "pct": round(100 * n / tallest)} for i, n in enumerate(buckets)
                ],
                "kept_mean": _mean(kept),
                "rest_mean": _mean(rest),
                "gap": (_mean(kept) - _mean(rest)) if kept and rest else None,
            }
        )
    totals = [a["review"]["score"] for a in applicants if a["review"]["score"] is not None]
    outcomes = {key: 0 for key in ("pick", "backup", "waitlist", "pass", "undecided")}
    flags: dict[str, int] = {}
    versions: dict[str, int] = {}
    for a in applicants:
        outcomes[a["review"]["outcome"] if a["review"]["outcome"] in outcomes else "undecided"] += 1
        for flag in a["review"]["flags"]:
            flags[str(flag)] = flags.get(str(flag), 0) + 1
        if a["review"]["outcome"] or a["review"]["score"] is not None:
            version = a["review"]["rubric_version"] or "unrecorded"
            versions[version] = versions.get(version, 0) + 1
    return {
        "criteria": criteria,
        "scored": len(totals),
        "total_mean": _mean(totals),
        "total_median": _median(totals),
        "outcomes": outcomes,
        "flags": sorted(flags.items(), key=lambda item: (-item[1], item[0])),
        "versions": sorted(versions.items()),
        "current_version": round_.rubric_version or "",
        "stale": sum(n for v, n in versions.items() if v not in (round_.rubric_version or "", "unrecorded")),
        "older_versions": ", ".join(
            sorted(v for v in versions if v not in (round_.rubric_version or "", "unrecorded"))
        ),
        "unrecorded": versions.get("unrecorded", 0),
    }


def compare_versions(earlier: list[dict], later: list[dict], earlier_scores: dict, later_scores: dict) -> dict:
    """What changed between two criteria versions of one round.

    `earlier` and `later` are the same applicants read at each version
    (`review_status(..., version=)`); the scores are each version's
    `round_scores`. Says whose recommendation moved, by how much each overall
    score moved, and, criterion by criterion, how the two versions separate the
    shortlist from everyone else.
    """
    from connect_labs.solicitations import vocabulary

    before = {a["response"].pk: a["review"] for a in earlier}
    moved, shifts = [], []
    for a in later:
        old, new = before.get(a["response"].pk), a["review"]
        if old is None:
            continue
        if old["score"] is not None and new["score"] is not None:
            shifts.append(new["score"] - old["score"])
        if old["outcome"] != new["outcome"]:
            moved.append(
                {
                    "applicant": a,
                    "from": vocabulary.outcome_label(old["outcome"]),
                    "to": vocabulary.outcome_label(new["outcome"]),
                    "from_key": old["outcome"],
                    "to_key": new["outcome"],
                    "score_from": old["score"],
                    "score_to": new["score"],
                }
            )
    rank = {"pick": 0, "backup": 1, "waitlist": 2, "pass": 3, "": 4}
    moved.sort(key=lambda m: (rank.get(m["to_key"], 4), rank.get(m["from_key"], 4)))
    earlier_by_id = {c["id"]: c for c in earlier_scores["criteria"]}
    criteria = []
    for c in later_scores["criteria"]:
        old = earlier_by_id.get(c["id"])
        criteria.append(
            {
                "id": c["id"],
                "name": c["name"],
                "weight_from": old["weight"] if old else None,
                "weight_to": c["weight"],
                "gap_from": old["gap"] if old else None,
                "gap_to": c["gap"],
                "mean_from": old["mean"] if old else None,
                "mean_to": c["mean"],
            }
        )
    return {
        "moved": moved,
        "compared": len(shifts),
        "mean_shift": _mean(shifts),
        "criteria": criteria,
        "dropped": [
            c for c in earlier_scores["criteria"] if c["id"] not in {x["id"] for x in later_scores["criteria"]}
        ],
    }


def version_number(version: str) -> int:
    """v12 -> 12: versions sort by number, not by when their row was written (an archived v1 comes later)."""
    digits = "".join(ch for ch in str(version) if ch.isdigit())
    return int(digits) if digits else 0


_LEGACY_RULES_HEADING = re.compile(r"^Outcome rules:[ \t]*$", re.MULTILINE)


def outcome_rules_of(basis: str, outcome_rules: str = "") -> tuple[str, str]:
    """A version's basis and its outcome rules, read apart: (basis, rules).

    Versions written since `RubricVersion.outcome_rules` keep the rules there.
    Earlier ones carried them at the end of the basis under a line "Outcome
    rules:"; that tail is read off as the rules so every version shows them in
    the same place.
    """
    basis = basis or ""
    if (outcome_rules or "").strip():
        return basis.strip(), outcome_rules.strip()
    match = _LEGACY_RULES_HEADING.search(basis)
    if not match:
        return basis.strip(), ""
    return basis[: match.start()].strip(), basis[match.end() :].strip()


def version_history(round_: Solicitation) -> list[dict]:
    """Every criteria version of a round, oldest first, with how many reviews were scored on each."""
    from connect_labs.solicitations.local_models import REVIEW_AI, SolicitationReview

    counts: dict[str, dict] = {}
    rows = SolicitationReview.all_versions.filter(response__solicitation=round_).values_list("provenance", "kind")
    for provenance, kind in rows:
        version = str((provenance or {}).get("rubric_version") or "")
        tally = counts.setdefault(version, {"ai": 0, "people": 0})
        tally["ai" if kind == REVIEW_AI else "people"] += 1
    out = []
    for record in sorted(
        round_.rubric_versions.select_related("created_by", "observations_by"),
        key=lambda r: version_number(r.version),
    ):
        tally = counts.get(record.version, {"ai": 0, "people": 0})
        basis, rules = outcome_rules_of(record.basis, record.outcome_rules)
        out.append(
            {
                "version": record.version,
                "number": record.version.lstrip("v"),
                "current": record.version == round_.rubric_version,
                "created_at": record.created_at,
                "created_by": record.created_by.username if record.created_by_id else "",
                "criteria": record.criteria,
                "basis": record.basis,
                # The basis without the rules, and the rules apart, however the version stored them.
                "basis_text": basis,
                "outcome_rules": rules,
                "observations": record.observations,
                "observations_compared_with": record.observations_compared_with,
                "observations_by": record.observations_by.username if record.observations_by_id else "",
                "observations_at": record.observations_at,
                "ai_reviews": tally["ai"],
                "person_reviews": tally["people"],
            }
        )
    return out


def scores_at(
    round_: Solicitation, version: str | None = None, first_service: dict | None = None, kind: str | None = None
):
    """The round's applicants and scores as read at one criteria version (the current one by default).

    Returns (applicants, reviewed, summary, criteria). At an earlier version the
    criteria are that version's and each applicant's lead review is the one
    scored on it.
    """
    current = not version or version == round_.rubric_version
    record = None if current else round_.rubric_versions.filter(version=version).first()
    criteria = round_.evaluation_criteria if current or record is None else record.criteria
    applicants = round_applicants(
        round_,
        first_service if first_service is not None else first_service_by_org_name(),
    )
    reviewed = review_status(round_, applicants, None if current else version, kind)
    return applicants, reviewed, round_scores(round_, applicants, criteria), criteria


def compare_at(
    round_: Solicitation, earlier: str, later: str, first_service: dict | None = None, kind: str | None = None
) -> dict:
    """`compare_versions` for two versions of one round, by name (`kind="ai"`: the AI's reviews alone)."""
    first_service = first_service if first_service is not None else first_service_by_org_name()
    old_applicants, _, old_scores, _ = scores_at(round_, earlier, first_service, kind)
    new_applicants, _, new_scores, _ = scores_at(round_, later, first_service, kind)
    return {
        "earlier": earlier,
        "later": later,
        **compare_versions(old_applicants, new_applicants, old_scores, new_scores),
    }


def review_progress(round_: Solicitation, applicants: list[dict]) -> dict:
    """How far a round's review has got, on its CURRENT criteria, whatever version a page is showing.

    What the Review tab's step bar reads: how many applicants have a standing AI
    review scored on the current version, and how many a person has checked.
    Counted per applicant row (one per organisation), as the round page counts.
    """
    from connect_labs.solicitations.local_models import REVIEW_AI, SolicitationReview

    pks = {a["response"].pk for a in applicants}
    standing = SolicitationReview.objects.filter(response_id__in=pks).values_list("response_id", "kind", "provenance")
    ai_current, people = set(), set()
    for response_id, kind, provenance in standing:
        if kind == REVIEW_AI:
            # A call whose criteria were never versioned (an owned call's, set on the call) has one
            # version only, so every standing AI review is on it.
            if not round_.rubric_version or (
                str((provenance or {}).get("rubric_version") or "") == round_.rubric_version
            ):
                ai_current.add(response_id)
        else:
            people.add(response_id)
    return {
        "applicants": len(pks),
        "ai_on_current": len(ai_current),
        "people_checked": len(people),
    }


_STANCE_WORDS = {
    "agrees": "agrees with {whose}",
    "adds": "added to {whose}",
    "amended": "copied and edited {whose}",
    "disagrees": "disagrees with {whose}",
}


def _stance_text(review) -> str:
    """How a person's review relates to the one it started from, in words: "agrees with the AI"."""
    from connect_labs.solicitations.local_models import REVIEW_AI

    if not review.stance or review.based_on is None:
        return "own review"
    whose = "the AI" if review.based_on.kind == REVIEW_AI else f"{review.based_on.reviewer_username}'s review"
    if review.stance == "agrees" or review.stance == "disagrees":
        return _STANCE_WORDS[review.stance].format(whose=whose)
    return _STANCE_WORDS.get(review.stance, "{whose}").format(
        whose="the AI's review" if review.based_on.kind == REVIEW_AI else whose
    )


def _effective_outcome(review) -> str:
    """A review's outcome: its own, or the one it agrees with or adds to when it set none."""
    if review.outcome:
        return review.outcome
    if review.stance in ("agrees", "adds") and review.based_on is not None:
        return review.based_on.outcome or ""
    return ""


def human_review_rows(round_: Solicitation, applicants: list[dict]) -> tuple[list[dict], dict]:
    """Each applicant's AI review beside the people's, and how the people responded to the AI.

    Returns (rows, counts). A row carries the standing AI review (outcome,
    score, the criteria version it was scored on) and every standing person's
    review (who, their stance on the review they started from, their outcome,
    their version). `counts` tallies applicants checked and stances taken, for
    the figures above the list, and how often a person landed on the AI's
    outcome: `compared` people's reviews with an outcome beside an AI outcome
    (the AI review they started from, else the applicant's standing one), of
    which `same_outcome` match. Rows keep `applicants`' order.
    """
    from connect_labs.solicitations import vocabulary
    from connect_labs.solicitations.local_models import REVIEW_AI, SolicitationReview

    pks = [a["response"].pk for a in applicants]
    by_response: dict[int, list] = {}
    for review in (
        SolicitationReview.objects.filter(response_id__in=pks)
        .select_related("reviewer", "based_on")
        .order_by("review_date", "pk")
    ):
        by_response.setdefault(review.response_id, []).append(review)

    def version_of(review) -> str:
        return str((review.provenance or {}).get("rubric_version") or "")

    counts = {
        "checked": 0,
        "agrees": 0,
        "adds": 0,
        "amended": 0,
        "disagrees": 0,
        "own": 0,
        "reviewers": set(),
        "compared": 0,
        "same_outcome": 0,
    }
    rows = []
    for a in applicants:
        reviews = by_response.get(a["response"].pk, [])
        ai = [r for r in reviews if r.kind == REVIEW_AI]
        people = [r for r in reviews if r.kind != REVIEW_AI]
        lead_ai = ai[-1] if ai else None
        if people:
            counts["checked"] += 1
        for r in people:
            counts[r.stance if r.stance in counts else "own"] += 1
            counts["reviewers"].add(r.reviewer_username)
            against = r.based_on if r.based_on is not None and r.based_on.kind == REVIEW_AI else lead_ai
            theirs = _effective_outcome(r)
            if theirs and against is not None and against.outcome:
                counts["compared"] += 1
                counts["same_outcome"] += theirs == against.outcome
        rows.append(
            {
                "applicant": a,
                "ai": (
                    {
                        "id": lead_ai.pk,
                        "outcome": lead_ai.outcome,
                        "label": vocabulary.outcome_label(lead_ai.outcome) if lead_ai.outcome else "",
                        "score": lead_ai.score,
                        "version": version_of(lead_ai),
                        "stale": bool(round_.rubric_version) and version_of(lead_ai) != round_.rubric_version,
                    }
                    if lead_ai
                    else None
                ),
                "people": [
                    {
                        "who": r.reviewer_username,
                        "stance": r.stance,
                        "stance_text": _stance_text(r),
                        "outcome": _effective_outcome(r),
                        "label": vocabulary.outcome_label(_effective_outcome(r)) if _effective_outcome(r) else "",
                        "version": version_of(r),
                        "stale": bool(round_.rubric_version) and version_of(r) not in ("", round_.rubric_version),
                    }
                    for r in people
                ],
            }
        )
    counts["reviewers"] = len(counts["reviewers"])
    counts["agreement"] = round(100 * counts["same_outcome"] / counts["compared"]) if counts["compared"] else None
    return rows, counts
