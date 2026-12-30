"""The Connect Marketplace.

A marketplace has two sides, and the first version of this app only had one.
The organisations are the supply; the EOI and RFP rounds they answer are the
demand, and a directory showing only the first reads as an internal filter over
a spreadsheet — which is what it was.

So: a home that states the network and what is open, a page per round showing
who answered it and what became of them, and the network itself, filterable and
drawn on the same globe the wall display uses.

Login-gated throughout. Submission text is what an organisation wrote about
itself while applying for work; it is not public, and there is no anonymous
view of it. Signed in is not enough either: who answered a round, and what they
said, shows only to members of the organisation that ran it (and platform
support) -- `access.can_read_round_responses`. Everyone else sees the call and
how many answered it.
"""

from __future__ import annotations

import datetime
from collections import Counter
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from connect_labs.audit_trail.models import Action
from connect_labs.audit_trail.service import record as audit_record
from connect_labs.labs import canopy_panel
from connect_labs.labs.chrome import page_chrome
from connect_labs.labs.models import LabsOrg
from connect_labs.marketplace import (
    applications_export,
    credibility,
    followup,
    followup_responses,
    goals,
    intake,
    programs,
    quality,
    queries,
    screen,
)
from connect_labs.solicitations import access, past_calls, vocabulary
from connect_labs.solicitations.answers import answer_blocks
from connect_labs.solicitations.local_models import Solicitation, SolicitationResponse

# Nothing in the marketplace is scoped by the labs context selector, and on a
# phone it was the largest thing on the screen. The Pulse widget takes its
# place: the figures these pages quote are Pulse's own.
MARKETPLACE_CHROME = page_chrome(labs_context=False, pulse_widget=True)


def _controls(request) -> dict:
    """The filter controls as the person set them."""
    return {
        "q": request.GET.get("q", "").strip(),
        "countries": [v for v in request.GET.getlist("country") if v.strip()],
        "delivered": [v for v in request.GET.getlist("delivered") if v.strip()],
        "applied": [v for v in request.GET.getlist("applied") if v.strip()],
        # Who answered a round: set by the round page's map link, not the rail.
        "rounds": [v for v in request.GET.getlist("round") if v.strip()],
        "segment": request.GET.get("segment", "all").strip() or "all",
    }


def _round_filter(request, slugs) -> dict | None:
    """The rounds the page is narrowed to, named, with a link back to everyone.

    Only rounds the viewer may read are named; any other slug matches no one,
    because the population holds only readable rounds' submissions.
    """
    if not slugs:
        return None
    rounds = Solicitation.objects.directory_rounds().filter(slug__in=slugs, pk__in=access.readable_round_ids(request))
    params = request.GET.copy()
    params.setlist("round", [])
    return {
        "rounds": list(rounds.order_by("title")),
        "clear_url": "?" + params.urlencode(),
    }


def _population(request) -> dict:
    """Everything the network page needs, from one fetch.

    The page filters the same population five ways — the list, each of the
    three facet dimensions, and the globe — and re-querying for each was four
    round-trips plus three aggregates to draw one page. At a few hundred
    organisations the whole population is smaller than a page of most tables,
    so it is fetched once here and sliced in memory.

    `scope_excluding` is what makes a faceted rail work: each dimension is
    counted with its OWN filter dropped and every other applied, otherwise
    choosing Uganda removes Malawi from the country list and a second value can
    never be added.
    """
    selected = _controls(request)
    everyone = queries.all_rows_with_rounds(access.readable_round_ids(request))
    delivering = queries.delivering_names()
    delivered_by_name = queries.delivered_programs_by_org_name()

    def scope_excluding(dimension=None):
        return [
            org
            for org in everyone
            if queries.matches(
                org,
                query=selected["q"],
                countries=() if dimension == "country" else selected["countries"],
                delivered=() if dimension == "delivered" else selected["delivered"],
                applied=() if dimension == "applied" else selected["applied"],
                rounds=selected["rounds"],
                delivered_by_name=delivered_by_name,
            )
        ]

    scope = scope_excluding()
    shown = [org for org in scope if queries.in_segment(org, selected["segment"], delivering)]

    return {
        "rows": shown,
        "scope": scope,
        "scope_excluding": scope_excluding,
        "everyone": everyone,
        "delivering": delivering,
        "delivered_by_name": delivered_by_name,
        "selected": selected,
    }


# Typefaces on trial for the marketplace: ?font=<key> sets the page in one,
# and /marketplace/fonts/ shows them side by side. An allowlist, because the
# family name is written into the page's CSS. (key, Google family, one line.)
FONT_CANDIDATES = (
    (
        "inter",
        "Inter",
        "Neutral and precise. The safest choice, and the most common one.",
    ),
    (
        "dm-sans",
        "DM Sans",
        "Low contrast and slightly geometric. Calm, compact numbers.",
    ),
    (
        "plus-jakarta",
        "Plus Jakarta Sans",
        "Modern and warm, with a little flair in the capitals.",
    ),
    (
        "figtree",
        "Figtree",
        "Clean and friendly with round shapes. Easy on dense cards.",
    ),
    ("ibm-plex", "IBM Plex Sans", "Engineered and serious. Reads like infrastructure."),
    (
        "instrument",
        "Instrument Sans",
        "Narrow and crisp. Fits more on a line without shrinking.",
    ),
    ("public-sans", "Public Sans", "Government-grade neutral. Plain and very legible."),
    ("outfit", "Outfit", "Geometric and soft. More brand, less spreadsheet."),
    ("sora", "Sora", "Wide and technical, with a strong presence in headings."),
    ("lexend", "Lexend", "Built for readability. Generous spacing, very open."),
    (
        "source-sans",
        "Source Sans 3",
        "Humanist and efficient. Good in long, dense text.",
    ),
    ("nunito-sans", "Nunito Sans", "Rounded and approachable, the softest of the set."),
)
# Manrope and Geist were tried first and passed over; they stay usable by key.
TRIAL_FONTS = {
    "manrope": "Manrope",
    "geist": "Geist",
    **{key: family for key, family, _ in FONT_CANDIDATES},
}


@login_required
@MARKETPLACE_CHROME
def fonts(request):
    """Every candidate typeface side by side, each on a slice of this page."""
    faces = [
        {
            "key": "",
            "family": "Work Sans",
            "note": "The current font. Wide and friendly, but loose at small sizes.",
        }
    ]
    faces += [{"key": key, "family": family, "note": note} for key, family, note in FONT_CANDIDATES]
    families = "&".join(f"family={f['family'].replace(' ', '+')}:wght@400;500;600;700" for f in faces)
    return render(request, "marketplace/fonts.html", {"faces": faces, "families": families})


@MARKETPLACE_CHROME
def home(request):
    """The marketplace: every kind of work on Connect, by program.

    The landing page used to be a list of rounds, which answered a question
    almost nobody arrives with. What the work IS comes first; the rounds are
    the drill-down from it, one click away.

    Spent and services are Pulse's own figures, so this page and the Pulse wall
    cannot quote different numbers for the same program.

    Public. A visitor who is not signed in sees the programs, what is delivered
    and what is open; the money, the applicant counts and the links into the
    network are for a signed-in person (the template checks).
    """
    from connect_labs.pulse import costs

    view = costs.parse_view(request.GET.get("costs"))
    font = request.GET.get("font", "")
    cards = queries.program_cards(view)
    by_state = {key: [] for key, _, _ in queries.STATES}
    for card in cards:
        by_state[card["state"]].append(card)
    sections = [
        {"key": key, "title": title, "why": why, "cards": by_state[key]}
        for key, title, why in queries.STATES
        if by_state[key]
    ]
    return render(
        request,
        "marketplace/programs.html",
        {
            "sections": sections,
            "costs_view": view,
            # A typeface trial (?font=<key>) — anything unlisted is the house face.
            "font": font if font in TRIAL_FONTS else "",
            "font_family": TRIAL_FONTS.get(font, ""),
            "network": queries.network_totals(),
            "open_round_count": queries.open_rounds().count(),
            # The suppliers' side of the marketplace: tenders a buyer is asking
            # suppliers to quote on now, as the public market lists them.
            "supply_tender_count": queries.supply_tenders_open(),
            "totals": {
                "programs": len(cards),
                "spent": queries._money(sum(c["spent"] for c in cards)),
                "fixed": queries._money(sum(c["fixed"] for c in cards)),
                "fixed_raw": sum(c["fixed"] for c in cards),
                "remaining": queries._money(sum(c["remaining"] for c in cards)),
                "services": sum(c["services"] for c in cards),
                "applied": len(
                    set(
                        SolicitationResponse.objects.directory_rounds()
                        .exclude(llo_entity=None)
                        .exclude(solicitation__delivery_type="")
                        .values_list("llo_entity_id", flat=True)
                    )
                ),
            },
        },
    )


@login_required
@MARKETPLACE_CHROME
def network(request):
    """The organizations, filterable, with the globe showing what is in scope."""
    state = _population(request)
    rows = state["rows"]
    delivering = state["delivering"]
    counts = queries.segment_counts(state["scope"], delivering)

    delivered_by_name = state["delivered_by_name"]
    listed = [
        {
            "org": org,
            "profile": getattr(org, "marketplace_profile", None),
            "delivering": org.name in delivering,
            # What this organisation has run, and what it has asked to run.
            # The FLW count that used to sit here was self-reported on a form
            # and written as "20-100 FLWs", "Medium" and "50-80 sampling sites
            # capacity" as often as a number, so it could be displayed but
            # never compared or sorted.
            "delivered": programs.chips(delivered_by_name.get(org.name, ())),
            "applied": programs.chips(queries.applied_programs_of(org)),
        }
        for org in rows
    ]

    segments = [
        {
            "key": key,
            "label": label,
            "why": why,
            "count": counts[key],
            "selected": key == state["selected"]["segment"],
        }
        for key, label, why in queries.SEGMENTS
    ]

    return render(
        request,
        "marketplace/network.html",
        {
            "listed": listed,
            "segments": segments,
            "rail": queries.facet_rail(
                {
                    "countries": queries.facet_counts(state["scope_excluding"]("country"), delivering)["countries"],
                    "delivered": queries.facet_counts(state["scope_excluding"]("delivered"), delivering)["delivered"],
                    "applied": queries.facet_counts(state["scope_excluding"]("applied"), delivering)["applied"],
                },
                state["selected"],
                request.GET,
            ),
            "selected": state["selected"],
            "shown": len(rows),
            "total": len(state["everyone"]),
            "why": next((s["why"] for s in segments if s["selected"]), ""),
            "any_facet": bool(
                state["selected"]["countries"] or state["selected"]["delivered"] or state["selected"]["applied"]
            ),
            "round_filter": _round_filter(request, state["selected"]["rounds"]),
            "mapbox_token": getattr(settings, "MAPBOX_TOKEN", "") or "",
            # In the page rather than fetched after it: the globe draws from
            # the same population this render already holds, and a second
            # request recomputed all of it to say the same thing.
            "points": queries.map_points(rows, delivering),
            "unreadable": queries.unreadable_rounds(),
            # The agent panel is told WHICH organisations are on screen and how
            # the visitor narrowed to them — never the rows, which it reads for
            # itself through `marketplace_orgs_get`.
            "canopy_panel": canopy_panel.panel(
                request,
                reads=canopy_panel.NO_VISIT_DATA,  # the org directory
                resource="labs-marketplace://orgs",
                backing_tool="marketplace_orgs_get",
                visible_ids=[row["org"].slug for row in listed],
                filters={k: v for k, v in state["selected"].items() if v},
                path=request.path,
            ),
        },
    )


@login_required
def network_points(request):
    """The organisations in scope, as points for the globe.

    Its own endpoint rather than markup, so changing a filter moves the map
    without reloading the page or re-rendering every row.
    """
    state = _population(request)
    return JsonResponse({"points": queries.map_points(state["rows"], state["delivering"])})


def rounds(request):
    """The old list of rounds: now the table view of Calls for partners, which lists every call."""
    return redirect(reverse("solicitations:public_list") + "?view=table")


def _outcome_figures(counts, undecided):
    """The four recommendations and the undecided, with their counts: the figures both of a round's pages show.

    `pct` is each one's share of the whole, for the Overview's review bar.
    """
    figures = [{"key": key, **meaning, "count": counts.get(key, 0)} for key, meaning in vocabulary.OUTCOMES.items()]
    figures.append({"key": "", **vocabulary.NO_OUTCOME, "count": undecided})
    total = sum(f["count"] for f in figures)
    for f in figures:
        f["pct"] = round(100 * f["count"] / total, 1) if total else 0
    return figures


# What the round page's AI-review button sends to the canopy agent. The agent
# reads which round from the page state; these words only have to say what is
# wanted, in terms its review skills describe ("AI-review a marketplace EOI
# round"; "write the round's evaluation criteria"). Kept here, not in a
# template, so a test can pin them.
AI_REVIEW_ASK = (
    "Run the AI review of this EOI round on its current criteria version: score every response, calibrate across "
    "the pool, and write the AI reviews, the AI Observations and the summary report, for me to confirm."
)
CRITERIA_ASK = (
    "This EOI round has no evaluation criteria yet. Propose criteria for it from its responses, "
    "for me to approve, so the AI review can start."
)


# What the Review tab's "Revise the criteria" button sends: the person's own
# words are appended (round_review.js, data-ask-input). A revision is always a
# new version, proposed for approval, and scored again before it is judged.
_COMPARE_AFTER = " so the AI Analysis can compare it with the current version"
REVISE_ASK = (
    "Revise this EOI round's evaluation criteria as a new version, for me to approve, "
    f"then score every response on it{_COMPARE_AFTER}. The change:"
)
# A round that shows its current version alone has no comparison to score towards.
REVISE_ASK_CURRENT_ONLY = REVISE_ASK.replace(_COMPARE_AFTER, "")


# What AI Analysis' "Discuss and act on these" sends: acting on the AI Observations is a
# conversation in the panel, ending in a new criteria version the person confirms and then
# a run on it. The page itself only shows what was saved.
DISCUSS_ASK = (
    "Let's discuss the AI Observations on this EOI round's current criteria version and decide what to change. "
    "Go through them with me; when we agree on a change, propose it as a new criteria version for me to confirm, "
    "then offer to run the AI review on it."
)


_COMPARE_WORDS = "against the version before it (or on their own for a first version)"
OBSERVE_ASK = (
    "Write the AI Observations for this EOI round's criteria version shown on this page: read its AI scores "
    f"{_COMPARE_WORDS}, say what stands out (criteria that "
    "did not separate applicants, scores that track answer length, recommendations that moved and why, rules "
    "that placed nobody), each with the change to the criteria it suggests, and save them on that version for "
    "me to approve."
)
# A round that shows its current version alone: its observations must not bring an earlier one back.
OBSERVE_ASK_CURRENT_ONLY = OBSERVE_ASK.replace(_COMPARE_WORDS, "on their own, with no mention of earlier versions")


def _ai_review_button(round_):
    """The label, hint and words for the round page's AI-review button."""
    if not access.is_directory_round(round_):
        # An owned call's button runs the Labs AI review itself (`solicitations/ai_review.py`), not the assistant.
        return {
            "ai_review_label": "Start AI review",
            "ai_review_hint": (
                "Runs the Labs AI review: labs' model scores every submitted response on this call's criteria "
                "and saves an AI review of each. Responses it has already reviewed are left as they are; "
                "people's reviews always stay."
            ),
            "ai_review_ask": "",
        }
    if round_.evaluation_criteria:
        return {
            "ai_review_label": "Start AI review",
            "ai_review_hint": (
                "Asks the assistant to score every response on this round's criteria and write an AI review "
                "of each here, plus a shortlist report. Earlier AI reviews are replaced; people's reviews stay."
            ),
            "ai_review_ask": AI_REVIEW_ASK,
        }
    return {
        "ai_review_label": "Propose criteria",
        "ai_review_hint": (
            "This round has no evaluation criteria yet. Asks the assistant to propose them from the "
            "responses, for you to approve, before the AI review can start."
        ),
        "ai_review_ask": CRITERIA_ASK,
    }


def _screen_rows(rows: list[dict], result: str) -> list[dict]:
    """The table's rows with this Screen result only; all of them when none is chosen."""
    if not result:
        return rows
    return [a for a in rows if (a.get("screen") or {}).get("result") == result]


def _table_rows(params, applicants: list[dict], *, followup_on: bool, received_on: bool) -> tuple[list[dict], dict]:
    """The rows "Who applied" lists under these filters, and the filters themselves ("" where not on).

    The form filter is by the follow-up an applicant answered; the language, by the form it applied on.
    The page and its export both choose rows here, so the file holds what was on screen.
    """
    filters = {
        "form": params.get("form", "") if received_on else "",
        "french": params.get("french", "") if followup_on else "",
        "screen": params.get("screen", "") if any("screen" in a for a in applicants) else "",
        "credible": params.get("credible", "") if any("credibility" in a for a in applicants) else "",
    }
    rows = followup_responses.filter_rows(applicants, filters["form"]) if received_on else applicants
    rows = followup.filter_rows(rows, filters["french"]) if followup_on else rows
    rows = credibility.filter_rows(rows, filters["credible"])
    return _screen_rows(rows, filters["screen"]), filters


@login_required
@MARKETPLACE_CHROME
def round_detail(request, slug):
    """One round: who answered it, what it asked, and what became of them."""
    round_ = get_object_or_404(queries.rounds_with_counts().select_related("owner_org"), slug=slug)
    # Who applied, when, and what became of each is the submissions talking:
    # only the round's owner reads it. Anyone else gets the call and the count.
    can_read = access.can_read_round_responses(request, round_)
    applicants = queries.round_applicants(round_, queries.first_service_by_org_name()) if can_read else []
    trend = queries.submission_trend(round_) if can_read else []
    mix = queries.round_mix(round_, applicants) if can_read else {}
    reviewed = queries.review_status(round_, applicants) if can_read else {}
    # The CHP RFI's own columns: what follow-up form was sent and when, and the language it applied in.
    followup_on = can_read and followup.applies_to(round_.slug)
    if followup_on:
        followup.attach(round_, applicants)
    # Answers to the round's follow-up forms: added to the applicants they link to, never counted.
    received_on = can_read and bool(round_.followup_forms)
    if received_on:
        followup_responses.attach(round_, applicants)
    # After review_status: a goal reads each applicant's latest review score.
    round_goals = goals.progress(round_, applicants) if can_read else None
    if round_goals is not None:
        round_goals["can_decide_screen"] = access.can_set_round_criteria(request, round_)
    screen_on = any("screen" in a for a in applicants)
    # Capability and Quality, on a round that reads credible from them: attached by `goals.progress`.
    credible_on = any("credibility" in a for a in applicants)
    table_rows, filters = _table_rows(request.GET, applicants, followup_on=followup_on, received_on=received_on)
    return render(
        request,
        "marketplace/round.html",
        {
            "round": round_,
            "goals": round_goals,
            "can_read": can_read,
            "intake_warnings": intake.report(round_)["warnings"] if can_read else [],
            "applicants": applicants,
            "table_rows": table_rows,
            # Every applicant is drawn and these are the ones not hidden, so the page filters in place.
            "shown_pks": {a["response"].pk for a in table_rows},
            "screen_on": screen_on,
            "screen_filter": filters["screen"],
            "screen_counts": screen.counts(applicants) if screen_on else {},
            "credible_on": credible_on,
            "credible_filter": filters["credible"],
            "credible_states": credibility.state_counts(applicants) if credible_on else [],
            "credible_rule": credibility.rule(credibility.rubric_of(round_)) if credible_on else "",
            "followup_on": followup_on,
            "received_on": received_on,
            # Applied and answered a follow-up form: one per organisation, however many forms it sent.
            "full_applications": sum(1 for a in applicants if a["followups"]) if received_on else 0,
            "followups_not_linked": followup_responses.not_linked(round_) if received_on else [],
            # Organization, country, recommendation; the CHP RFI's three in place of "Delivery on Connect".
            "table_cols": 3
            + (3 if followup_on else 1)
            + (1 if received_on else 0)
            + (1 if screen_on else 0)
            + (1 if credible_on else 0),
            "followup_forms": followup_responses.form_counts(applicants) if received_on else [],
            "sent_not_linked": followup.not_linked(round_) if followup_on else [],
            "form_filter": filters["form"],
            "french_filter": filters["french"],
            "trend": trend,
            "span_end": trend[-1]["start"] + datetime.timedelta(days=trend[-1]["days"] - 1) if trend else None,
            "since": queries.round_since(round_),
            # Split deliberately: "started after this round" is the number
            # somebody wants when they ask what a round produced, and lumping
            # it together with organisations that were already delivering
            # answers a different question while looking like that one.
            "after_count": sum(1 for a in applicants if a["outcome"] == "after"),
            "before_count": sum(1 for a in applicants if a["outcome"] == "before"),
            "never_count": sum(1 for a in applicants if a["outcome"] == "never"),
            "unresolved_count": sum(1 for a in applicants if a["outcome"] == "unresolved"),
            "mix": mix,
            "reviewed": reviewed,
            "review_urls": _review_urls(round_),
            **_ai_review_button(round_),
            # The header both of the round's pages share.
            "outcomes": _outcome_figures(
                reviewed.get("outcomes", {}),
                len(applicants) - sum(reviewed.get("outcomes", {}).values()),
            ),
            "country_count": mix.get("country_count", 0),
            # Its public page on Solicitations, open or finished: anyone can
            # read that one, so it is the link to send.
            "public_call_url": (
                reverse("solicitations:past_detail", args=[round_.slug]) if past_calls.is_public_round(round_) else ""
            ),
            # This round, and the organisations that answered it. Naming the
            # round in the resource is what makes "draft an email for each of
            # these orgs to submit to THIS EOI" answerable without the visitor
            # having to say which one they are looking at.
            "canopy_panel": canopy_panel.panel(
                request,
                reads=canopy_panel.NO_VISIT_DATA,  # the org directory
                resource=f"labs-marketplace://rounds/{round_.slug}",
                backing_tool="marketplace_rounds_list",
                visible_ids=[a["org"].slug for a in applicants if a.get("org")],
                filters={"round": round_.slug},
                path=request.path,
            ),
        },
    )


@login_required
@require_POST
def round_applications_export(request, slug):
    """Download "Who applied" as Excel: the applicants on screen, with every submission and answer.

    Takes the page's own filters, and from its search box (which narrows the
    rows in the browser) the submissions left showing, as `rows`. A POST because
    that list can be longer than an address may be.
    """
    round_ = get_object_or_404(queries.rounds_with_counts().select_related("owner_org"), slug=slug)
    if not access.can_read_round_responses(request, round_):
        raise Http404("No such round")
    applicants = queries.round_applicants(round_, queries.first_service_by_org_name())
    queries.review_status(round_, applicants)
    followup_on = followup.applies_to(round_.slug)
    if followup_on:
        followup.attach(round_, applicants)
    received_on = bool(round_.followup_forms)
    if received_on:
        followup_responses.attach(round_, applicants)
    screen.attach(round_, applicants)
    credibility.attach(round_, applicants)

    rows, filters = _table_rows(request.POST, applicants, followup_on=followup_on, received_on=received_on)
    said = []
    # Only a value the page knows: any other form or language narrows nothing (`followup_responses.filter_rows`).
    received = {c["key"]: c["label"] for c in followup_responses.form_counts(applicants)} if received_on else {}
    if filters["form"] in received or filters["form"] == "none":
        said.append(f"Follow-up received: {received.get(filters['form'], 'none')}")
    if filters["french"] in ("yes", "no"):
        said.append(f"Language: {'French' if filters['french'] == 'yes' else 'English'}")
    if filters["screen"]:
        said.append(f"Screen: {screen.LABELS.get(filters['screen'], filters['screen'])}")
    if filters["credible"] in credibility.STATES:
        said.append(f"Credibility: {credibility.STATES[filters['credible']]}")
    if "rows" in request.POST:
        showing = {int(pk) for pk in request.POST["rows"].split(",") if pk.isdecimal()}
        # An organisation is found by any of its submissions: an import since the page was drawn can
        # have added a newer one, which is then the one it is listed with.
        orgs = set(round_.responses.filter(pk__in=showing).values_list("llo_entity_id", flat=True))
        rows = [a for a in rows if a["response"].pk in showing or (a["org"] is not None and a["org"].pk in orgs)]
        said.append(f"Search: {request.POST.get('search', '').strip()[:200]}")

    content, count = applications_export.workbook(
        round_,
        rows,
        filters=said,
        link=lambda r: request.build_absolute_uri(reverse("solicitations:response_detail", args=[r.pk])),
    )
    audit_record(
        Action.EXPORT,
        resource_type="marketplace_round_applications",
        resource_id=round_.slug,
        record_count=count,
        metadata={"organizations": len(rows), "filters": {k: v for k, v in filters.items() if v}},
    )
    response = HttpResponse(content, content_type=applications_export.CONTENT_TYPE)
    filename = f"{round_.slug}-applications-{timezone.localdate():%Y-%m-%d}.xlsx"
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


# A score's band and shade: green 7-10, amber 4-6, red 1-3. Colour deepens
# toward the ends of the scale (10 and 1) and stays pale in the middle, so the
# strongest and weakest cells draw the eye, not the middling ones.
_SHADES = {
    1: ("#f87171", "#450a0a"),
    2: ("#fca5a5", "#7f1d1d"),
    3: ("#fecaca", "#991b1b"),
    4: ("#fde68a", "#78350f"),
    5: ("#fef3c7", "#92400e"),
    6: ("#fefce8", "#854d0e"),
    7: ("#bbf7d0", "#14532d"),
    8: ("#86efac", "#14532d"),
    9: ("#4ade80", "#052e16"),
    10: ("#22c55e", "#052e16"),
}


def score_shade(score) -> str:
    """Inline style for a 1-10 score; empty when there is none."""
    if not isinstance(score, (int, float)):
        return ""
    background, text = _SHADES[min(max(int(round(score)), 1), 10)]
    return f"background: {background}; color: {text}"


def _score_cell(score) -> dict:
    return {
        "score": score if isinstance(score, (int, float)) else None,
        "style": score_shade(score),
    }


def _outcome_chip(key: str) -> str:
    """The classes of an outcome's chip, the same on every page."""
    return {
        "pick": "bg-green-100 text-green-800",
        "backup": "bg-teal-100 text-teal-800",
        "waitlist": "bg-amber-50 text-amber-800",
        "pass": "bg-gray-100 text-gray-600",
    }.get(key, "bg-white text-gray-400 border border-brand-border-light")


def _flag_chips(keys: list[str]) -> list[dict]:
    """Each flag with the label and definition a reader sees."""
    return [
        {
            "key": key,
            **vocabulary.FLAGS.get(key, {"label": key, "definition": "Not one of the defined flags."}),
        }
        for key in keys
    ]


@login_required
@require_POST
def round_summary(request, slug):
    """Link the round to its written summary, by hand: what `marketplace_round_summary_set` does for an agent."""
    from django.core.exceptions import PermissionDenied, ValidationError

    from connect_labs.solicitations.data_access import SolicitationsDataAccess

    back = request.POST.get("next") or reverse("marketplace:round", args=[slug])
    if not url_has_allowed_host_and_scheme(back, allowed_hosts={request.get_host()}):
        back = reverse("marketplace:round", args=[slug])
    try:
        SolicitationsDataAccess(request=request).set_round_summary(slug, request.POST.get("summary_url", ""))
    except Solicitation.DoesNotExist as e:
        raise Http404("No such round") from e
    except PermissionDenied as e:
        raise Http404("No such round") from e
    except ValidationError:
        messages.error(request, "That is not an https link. Paste the summary's full address.")
    return redirect(back)


@login_required
@require_POST
def screen_decide(request, pk):
    """A person passes or fails one applicant's Screen, by hand: what `marketplace_round_screen_decide` does."""
    from django.core.exceptions import PermissionDenied

    from connect_labs.solicitations.data_access import SolicitationsDataAccess

    response = SolicitationResponse.objects.filter(pk=pk).select_related("solicitation").first()
    if response is None:
        raise Http404("No such submission")
    try:
        SolicitationsDataAccess(request=request).decide_screen(
            pk, request.POST.get("result", ""), request.POST.get("why", "")
        )
    except (SolicitationResponse.DoesNotExist, PermissionDenied) as e:
        raise Http404("No such submission") from e
    except ValueError as e:
        messages.error(request, str(e))
    return redirect(reverse("marketplace:round", args=[response.solicitation.slug]))


@login_required
@require_POST
def round_version_delete(request, slug, version):
    """Delete an earlier criteria version and every review scored on it, by hand."""
    from django.core.exceptions import PermissionDenied, ValidationError

    from connect_labs.solicitations.data_access import SolicitationsDataAccess
    from connect_labs.solicitations.local_models import RubricVersion

    try:
        result = SolicitationsDataAccess(request=request).delete_round_version(slug, version)
    except (
        Solicitation.DoesNotExist,
        RubricVersion.DoesNotExist,
        PermissionDenied,
    ) as e:
        raise Http404("No such version") from e
    except ValidationError as e:
        messages.error(request, " ".join(e.messages))
    else:
        messages.success(
            request,
            f"Deleted criteria version {version.lstrip('v')} and the {result['reviews_deleted']} "
            f"review{'s' if result['reviews_deleted'] != 1 else ''} scored on it.",
        )
    return redirect("marketplace:round_review_step", slug=slug, step="criteria")


def round_scores(request, slug):
    """The old Scores page: now the Review tab's AI Review step (or AI Analysis, for a comparison).

    Kept so links already sent, and anything bookmarked, still land on the same
    figures; the query string (`version`, `compare`) carries over.
    """
    step = "ai-analysis" if "compare" in request.GET else "ai-review"
    round_ = get_object_or_404(Solicitation.objects.directory_rounds(), slug=slug)
    return redirect(_review_url(round_, step, request.GET), permanent=True)


# The only query parameters a Review step reads; a redirect carries these and nothing else.
_REVIEW_PARAMS = ("version", "compare")


def _step_url(round_, step: str) -> str:
    """A Review step's address: a directory round's under the marketplace, an owned call's under its call."""
    if access.is_directory_round(round_):
        return reverse("marketplace:round_review_step", args=[round_.slug, step])
    return reverse("solicitations:review_step", args=[round_.public_id, step])


def _review_url(round_, step: str, params) -> str:
    """A Review step's address, keeping only the `version` and `compare` a step reads."""
    from urllib.parse import urlencode

    url = _step_url(round_, step)
    kept = {key: params[key] for key in _REVIEW_PARAMS if key in params}
    return f"{url}?{urlencode(kept)}" if kept else url


def _review_urls(round_) -> dict:
    """Every address the Review tab's templates link to, for either kind of call.

    A directory round's Overview is its marketplace page; an owned call's is its
    responses page. Only a directory round has a network map, criteria versions to
    delete, and an organisation page per applicant.
    """
    from connect_labs.marketplace import review_steps

    is_round = access.is_directory_round(round_)
    urls = {step.key.replace("-", "_"): _step_url(round_, step.key) for step in review_steps.BY_KEY.values()}
    if is_round:
        urls.update(
            {
                "is_round": True,
                "overview": reverse("marketplace:round", args=[round_.slug]),
                "review": reverse("marketplace:round_review", args=[round_.slug]),
                "summary": reverse("marketplace:round_summary", args=[round_.slug]),
                "map": f"{reverse('marketplace:network')}?round={round_.slug}",
            }
        )
    else:
        urls.update(
            {
                "is_round": False,
                # The call as applicants see it: the responses page it used to open on is retired.
                "overview": reverse("solicitations:public_detail", args=[round_.public_id]) + "?view=public",
                "review": reverse("solicitations:review_tab", args=[round_.public_id]),
                "summary": reverse("solicitations:review_summary", args=[round_.public_id]),
                "map": "",
            }
        )
    return urls


def _applicant_hrefs(round_, applicants) -> None:
    """Where each applicant's row opens: the response with its reviews, in this Review tab's terms."""
    for a in applicants:
        a["href"] = a["response"].review_page_path


@login_required
@MARKETPLACE_CHROME
def round_review(request, slug, step=""):
    """A directory round's Review tab: one step of criteria -> AI review -> AI analysis -> human review."""
    round_ = get_object_or_404(queries.rounds_with_counts().select_related("owner_org"), slug=slug)
    # The review is the submissions read and judged: the owner's only. To
    # anyone else these pages do not exist, as a submission does not.
    if not access.can_read_round_responses(request, round_):
        raise Http404("No such round")
    return review_page(request, round_, step)


@login_required
@MARKETPLACE_CHROME
def call_review(request, pk, step=""):
    """An owned call's Review tab: the same steps, figures and templates as a directory round's.

    Confidential to the call's managers (`access.can_open_review`): anyone else,
    signed in or not, gets a 404, exactly as for a call that does not exist.
    """
    from connect_labs.solicitations.data_access import SolicitationsDataAccess

    call = SolicitationsDataAccess(request=request).get_solicitation_by_id(pk)
    if call is None or not access.can_open_review(request, call):
        raise Http404("No such call")
    if access.is_directory_round(call):
        return redirect(
            _review_url(call, step, request.GET) if step else reverse("marketplace:round_review", args=[call.slug])
        )
    return review_page(request, call, step)


@login_required
@require_POST
def call_review_summary(request, pk):
    """Link an owned call to its written summary: the round's summary link, for a call's managers."""
    from django.core.exceptions import ValidationError

    from connect_labs.solicitations.data_access import SolicitationsDataAccess

    da = SolicitationsDataAccess(request=request)
    call = da.get_solicitation_by_id(pk)
    if call is None or access.is_directory_round(call) or not access.can_open_review(request, call):
        raise Http404("No such call")
    try:
        da.set_round_summary(call.slug, request.POST.get("summary_url", ""))
    except ValidationError:
        messages.error(request, "That is not an https link. Paste the summary's full address.")
    return redirect(_review_url(call, "ai-review", {}))


@login_required
@require_POST
def call_review_run(request, pk):
    """Queue the Labs AI review of an owned call's submitted responses, as the person who pressed the button.

    The same code path as the `solicitation_ai_review_run` MCP tool (`solicitations/ai_review.py`).
    Responses that already have an AI review are skipped unless the form asks to redo them; a
    simulated call's synthetic responses are reviewed as demonstrations, as `access.can_demonstrate` allows.
    """
    from connect_labs.solicitations.data_access import SolicitationsDataAccess
    from connect_labs.solicitations.tasks import run_ai_review

    call = SolicitationsDataAccess(request=request).get_solicitation_by_id(pk)
    if call is None or access.is_directory_round(call) or not access.can_open_review(request, call):
        raise Http404("No such call")
    if not call.evaluation_criteria:
        messages.error(request, "This call has no evaluation criteria to score against yet.")
    else:
        from connect_labs.labs.integrations.connect.oauth import warm_user_organization_data

        # The task checks access on the worker with no session: give it the org data cached (#3583).
        warm_user_organization_data(request.user)
        run_ai_review.delay(request.user.pk, call.pk, demonstration=True, replace=request.POST.get("replace") == "1")
        messages.success(
            request,
            "The Labs AI review has started. Each response's AI review appears here as it is saved: "
            "reload in a minute.",
        )
    return redirect(_review_url(call, "ai-review", {}))


def review_page(request, round_, step=""):
    """The Review tab of a directory round or an owned call; the caller has already been let in.

    The steps, their order, templates and status lines live in
    `marketplace/review_steps.py`; this builds the one context every step
    reads, then draws the shown step's partial under the step bar.
    """
    from connect_labs.marketplace import review_steps

    steps = review_steps.steps_for(round_)
    if step and step not in {s.key for s in steps}:
        if steps is review_steps.SCORED_STEPS and step in ("criteria", "ai-review"):
            # The criteria are at the head of AI Analysis on a round that scores credible on follow-ups.
            return redirect(_review_url(round_, "ai-analysis", request.GET))
        raise Http404("No such step")
    slug = round_.slug
    is_round = access.is_directory_round(round_)

    history = queries.version_history(round_)
    next_version = max([queries.version_number(v["version"]) for v in history] + [0]) + 1
    # A round that scores credible on its follow-ups shows its current criteria alone: no earlier
    # version, no comparison, whatever the address asks for. Earlier versions stay stored.
    current_only = steps is review_steps.SCORED_STEPS
    # How the current version was chosen is told against the one before it, so it goes with it.
    hide_basis = current_only and len(history) > 1
    if current_only:
        history = [v for v in history if v["current"]]
    names = [v["version"] for v in history]
    current_at = names.index(round_.rubric_version) if round_.rubric_version in names else len(names)
    previous = names[current_at - 1] if current_at >= 1 else None
    shown = request.GET.get("version") if request.GET.get("version") in names else round_.rubric_version
    first_service = queries.first_service_by_org_name()
    # The step decides whose reviews it reads: AI Review and AI Analysis judge the
    # AI's scores, so a person's review must not stand in for them there.
    kind = review_steps.BY_KEY[step].reviews if step in review_steps.BY_KEY else None
    applicants, step_reviewed, summary, criteria = queries.scores_at(round_, shown, first_service, kind)
    # The header is the round's, the same on Overview and every step: a person's review first, else the AI's.
    if kind:
        _, reviewed, header_summary, _ = queries.scores_at(round_, shown, first_service)
    else:
        reviewed, header_summary = step_reviewed, summary
    _applicant_hrefs(round_, applicants)
    progress = queries.review_progress(round_, applicants)
    progress["next_version"] = next_version

    ctx = {
        "round": round_,
        "progress": progress,
        "previous_version": previous,
        "history": history,
    }
    rubric = credibility.rubric_of(round_)
    if rubric:
        credibility.attach(round_, applicants, rubric)
        ctx["credibility_summary"] = credibility.summary(applicants)
    if not step:
        return redirect(_review_url(round_, review_steps.default_step(ctx).key, request.GET))
    current = review_steps.BY_KEY[step]

    compare_with = None
    asked = request.GET.get("compare")
    if current.key == "ai-analysis":
        if asked is None:
            # Opens on what the last revision did: the shown version against the one before it.
            at = names.index(shown) if shown in names else -1
            compare_with = names[at - 1] if at >= 1 else None
        elif asked in names and asked != shown:
            compare_with = asked
    comparison = None
    if compare_with:
        first, second = sorted([compare_with, shown], key=names.index)
        # The AI's scores alone, as the step reads them: a person's review must not stand in for them.
        comparison = queries.compare_at(round_, first, second, first_service, kind)
        _applicant_hrefs(round_, [m["applicant"] for m in comparison["moved"]])
        for move in comparison["moved"]:
            move["from_style"], move["to_style"] = (
                _outcome_chip(move["from_key"]),
                _outcome_chip(move["to_key"]),
            )
    for a in applicants:
        a["cells"] = [_score_cell(a["review"]["criteria_scores"].get(c["id"])) for c in summary["criteria"]]
        a["flag_chips"] = _flag_chips(a["review"]["flags"])
    # Shades are the page's: the figures stay as `marketplace_round_scores` returns them.
    criteria_rows = [
        {
            **c,
            "mean_style": score_shade(c["mean"]),
            "spread": [{**b, "colour": _SHADES[b["score"]][0] if b["count"] else "#f3f4f6"} for b in c["spread"]],
        }
        for c in summary["criteria"]
    ]
    # Alphabetical, except that the round's priority countries come first.
    priority_rank = {name: i for i, name in enumerate(round_.priority_countries or [])}
    countries = sorted(
        Counter(a["country"] for a in applicants if a["country"]).items(),
        key=lambda kv: (priority_rank.get(kv[0], len(priority_rank)), kv[0]),
    )
    shown_record = next((v for v in history if v["version"] == shown), None)
    if shown_record:
        shown_basis, shown_rules = shown_record["basis_text"], shown_record["outcome_rules"]
    else:
        # A round whose criteria predate kept versions: the round's own basis.
        shown_basis, shown_rules = queries.outcome_rules_of(round_.criteria_basis)
    if hide_basis:
        shown_basis = ""
    if current_only and shown_record and shown_record["observations_compared_with"]:
        # Written against an earlier version: withheld here (they stay stored) until some are written on their own.
        shown_record = {**shown_record, "observations": "", "observations_compared_with": ""}
    ctx.update(
        {
            "step": current,
            "applicants": applicants,
            "reviewed": reviewed,
            "step_reviewed": step_reviewed,
            "summary": summary,
            "shown_criteria": criteria or [],
            # How the shown version was arrived at, and its outcome rules apart from that.
            "shown_basis": shown_basis,
            "shown_outcome_rules": shown_rules,
            "shown_record": shown_record,
            "observe_ask": OBSERVE_ASK_CURRENT_ONLY if current_only else OBSERVE_ASK,
            "discuss_ask": DISCUSS_ASK,
            "shown_version": shown,
            "is_current": shown == round_.rubric_version,
            "compare_with": compare_with,
            "comparison": comparison,
            "criteria_rows": criteria_rows,
            "countries": countries,
            # Only the kinds of review some applicant has: an option that matches nobody is noise.
            "review_options": [
                {"value": value, "label": label, "count": step_reviewed[key]}
                for value, label, key in (
                    ("person", "A person", "people"),
                    ("ai", "The AI only", "ai_only"),
                    ("none", "Not reviewed", "none"),
                )
                if step_reviewed[key]
            ],
            "flag_counts": [
                {**chip, "count": count}
                for chip, (_, count) in zip(_flag_chips([k for k, _ in summary["flags"]]), summary["flags"])
            ],
            "outcomes": _outcome_figures(header_summary["outcomes"], header_summary["outcomes"]["undecided"]),
            # The step's own recommendations, for its filter: the AI's on AI Review.
            "step_outcomes": _outcome_figures(summary["outcomes"], summary["outcomes"]["undecided"]),
            # Counted as the round page counts it, so the shared header agrees on both.
            "country_count": queries.round_mix(round_, applicants)["country_count"],
            "can_read": True,
            "flag_vocabulary": list(vocabulary.FLAGS.items()),
            # The same shades for the figures the filter recomputes in the page.
            "shade_scale": {str(score): list(shade) for score, shade in _SHADES.items()},
            "set_by_people": sum(1 for a in applicants if a["review"]["by_person"] and a["review"]["outcome"]),
            "can_edit": access.can_set_round_criteria(request, round_),
            # The summary link is the round's owner's to set, and an owned call's managers'.
            "can_link_summary": access.can_set_round_criteria(request, round_) or not is_round,
            "review_urls": _review_urls(round_),
            "is_round": is_round,
            # The Labs AI review runs from the AI Review step on an owned call (`call_review_run`).
            "ai_review_run_url": "" if is_round else reverse("solicitations:review_run", args=[round_.public_id]),
            "just_created": request.GET.get("created") == "1" and not is_round,
            "public_url": (
                "" if is_round else reverse("solicitations:public_detail", args=[round_.public_id]) + "?view=public"
            ),
            "next_href": next((a["href"] for a in applicants if a["response"].pk == reviewed["next_pk"]), ""),
            **_ai_review_button(round_),
            "revise_ask": REVISE_ASK_CURRENT_ONLY if current_only else REVISE_ASK,
        }
    )
    if current.key == "human-review":
        rows, counts = queries.human_review_rows(round_, applicants)
        caller = access.caller_for(request)
        for row in rows:
            # Agree with the AI, or override it with a reason: each saved as the person's own
            # review (kind human), based on the AI's, which stays as it was.
            row["can_review"] = access.can_review(caller, row["applicant"]["response"])
            review_url = row["applicant"]["response"].review_form_path
            if row["ai"]:
                row["ai"]["chip"] = _outcome_chip(row["ai"]["outcome"])
                row["agree_url"] = f"{review_url}?from={row['ai']['id']}&stance=agrees"
                row["override_url"] = f"{review_url}?from={row['ai']['id']}&stance=disagrees"
            for person in row["people"]:
                person["chip"] = _outcome_chip(person["outcome"])
        ctx.update({"human_rows": rows, "human_counts": counts})
    if current.key == "credible":
        ctx.update(_credible_context(request, round_, applicants, rubric))
    # On a round that scores credible on follow-ups, the AI's criteria head AI Analysis.
    ctx["criteria_in_analysis"] = current_only
    if current.extra:
        ctx.update(current.extra(ctx))
    ctx["steps"] = review_steps.tab_bar(ctx, current)
    # The same figures an agent reads through `marketplace_round_scores`.
    ctx["canopy_panel"] = canopy_panel.panel(
        request,
        reads=canopy_panel.NO_VISIT_DATA,  # the org directory
        resource=(
            f"labs-marketplace://rounds/{slug}/review/{current.key}"
            if is_round
            else f"labs-solicitations://calls/{round_.public_id}/review/{current.key}"
        ),
        backing_tool="marketplace_round_scores",
        visible_ids=(
            [a["org"].slug for a in applicants if a.get("org")]
            if is_round
            else [str(a["response"].pk) for a in applicants]
        ),
        filters={"round": slug},
        path=request.path,
    )
    return render(request, "marketplace/round_review.html", ctx)


def _credible_filters(round_, applicants, rubric):
    """The Credible step's filter options: the focus programs and the countries applicants are based in."""
    goals = round_.goals or {}
    labels = {p["key"]: p["label"] for p in goals.get("programs", [])}
    eligible = [a for a in applicants if a["credibility"]["eligible"]]
    countries = Counter(a.get("home_country") or "" for a in eligible)
    return {
        "programs": [{"key": k, "label": labels.get(k, k.upper())} for k in goals.get("focus", [])],
        "countries": [
            {"name": name, "count": n} for name, n in sorted(countries.items(), key=lambda kv: (-kv[1], kv[0])) if name
        ],
        "labels": labels,
    }


def _credible_rows(request_params, round_, applicants, rubric):
    """The rows the Credible step shows for these filters, and the filters as read."""
    if (round_.goals or {}).get("screen") and not any("screen" in a for a in applicants):
        screen.attach(round_, applicants)
    filters = credibility.filters_from(request_params)
    for a in applicants:
        a["counts_for"] = goals.programs_counted(round_, a)
    return credibility.table(applicants, filters, lambda a: a["counts_for"]), filters


def _credible_sorts(filters: dict) -> dict:
    """Each sortable heading of the Credible table: whether it is the sort now, and the link a click follows.

    A click on the column sorted on reverses it; on another, sorts by it in that column's own first direction.
    """
    now, direction = credibility.sorted_by(filters)
    kept = {k: v for k, v in filters.items() if v and k not in ("sort", "dir")}
    sorts = {}
    for key, first in credibility.SORTS.items():
        to = ("asc" if direction == "desc" else "desc") if key == now else first
        sorts[key] = {
            "dir": direction if key == now else "",
            "next": to,
            "href": "?" + urlencode({**kept, "sort": key, "dir": to}) + "#credible-applicants",
        }
    return sorts


def _credible_context(request, round_, applicants, rubric) -> dict:
    """What the Credible step draws: the rubric, the filtered table, the distinctive properties."""
    rows, filters = _credible_rows(request.GET, round_, applicants, rubric)
    options = _credible_filters(round_, applicants, rubric)
    for a in rows:
        a["counts_for_labels"] = [options["labels"].get(k, k.upper()) for k in a["counts_for"]]
    return {
        "rubric": rubric,
        "rubric_scores": [{"key": key, "label": label, **rubric[key]} for key, label in credibility.SCORES],
        "credible_rule": credibility.rule(rubric),
        "credible_rows": rows,
        "credible_filters": filters,
        "credible_options": options,
        "credible_filtered": any(filters[k] for k in filters if k not in ("sort", "dir")),
        "credible_sorts": _credible_sorts(filters),
        "credible_export_url": reverse("marketplace:round_credible_export", args=[round_.slug])
        + ("?" + urlencode({k: v for k, v in filters.items() if v}) if any(filters.values()) else ""),
        "credible_run_url": reverse("marketplace:round_credible_run", args=[round_.slug]),
        "can_score": access.can_set_round_criteria(request, round_),
        "distinctive": credibility.properties(applicants, rubric),
    }


@login_required
def round_credible_export(request, slug):
    """Download the Credible step's table as Excel, as filtered on the page: every part, why, and their words."""
    round_ = get_object_or_404(queries.rounds_with_counts().select_related("owner_org"), slug=slug)
    if not access.can_read_round_responses(request, round_):
        raise Http404("No such round")
    rubric = credibility.rubric_of(round_)
    if not rubric:
        raise Http404("This round does not score credible on follow-ups")
    applicants = queries.round_applicants(round_, queries.first_service_by_org_name())
    credibility.attach(round_, applicants, rubric)
    rows, filters = _credible_rows(request.GET, round_, applicants, rubric)
    labels = _credible_filters(round_, applicants, rubric)["labels"]
    said = [
        f"{name}: {labels.get(filters[key], filters[key]) if key == 'program' else filters[key]}"
        for key, name in (
            ("q", "Search"),
            ("credible", "Credible"),
            ("short", "Short on"),
            ("program", "Counts for"),
            ("country", "Country"),
        )
        if filters[key]
    ]
    content = credibility.workbook(
        round_,
        rubric,
        rows,
        said,
        lambda a: a["counts_for"],
        link=lambda r: request.build_absolute_uri(reverse("solicitations:response_detail", args=[r.pk])),
    )
    audit_record(
        Action.EXPORT,
        resource_type="marketplace_round_credible",
        resource_id=round_.slug,
        record_count=len(rows),
        metadata={"filters": {k: v for k, v in filters.items() if v}},
    )
    response = HttpResponse(content, content_type=credibility.CONTENT_TYPE)
    filename = f"{round_.slug}-credible-{timezone.localdate():%Y-%m-%d}.xlsx"
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


@login_required
@require_POST
def round_credible_run(request, slug):
    """Queue the Capability and Quality reading of every follow-up applicant not yet scored.

    Runs as the person who pressed it, through `credibility.run`, as the MCP tool does.
    """
    from connect_labs.marketplace.tasks import run_credibility

    round_ = get_object_or_404(Solicitation, slug=slug)
    if not access.can_set_round_criteria(request, round_) or not credibility.rubric_of(round_):
        raise Http404("No such round")
    from connect_labs.labs.integrations.connect.oauth import warm_user_organization_data

    # The task checks access on the worker with no session: give it the org data cached (#3583).
    warm_user_organization_data(request.user)
    run_credibility.delay(request.user.pk, round_.pk, replace=request.POST.get("replace") == "1")
    messages.success(
        request,
        "Scoring has started. Each applicant's Capability and Quality appear here as they are saved: "
        "reload in a few minutes.",
    )
    return redirect(_step_url(round_, "credible"))


@login_required
@MARKETPLACE_CHROME
def organisation(request, slug):
    org = get_object_or_404(LabsOrg.objects.select_related("marketplace_profile"), slug=slug)
    # Only the rounds this viewer may read: an application history is the
    # organisation's submissions, and those belong to whoever ran each round.
    responses = list(
        org.solicitation_responses.directory_rounds()
        .filter(solicitation_id__in=access.readable_round_ids(request))
        .select_related("solicitation")
        .order_by("-submission_date")
    )

    # Join each question to its answer here rather than in the template: the
    # question list belongs to the round and the answers to the submission, and
    # a template filter reaching into a dict by key would hide that join. The
    # answers read as the form asked them (`solicitations.answers`).
    for response in responses:
        response.answer_blocks = answer_blocks(
            past_calls.form_questions(response.solicitation, response),
            response.responses or {},
            answered_only=True,
        )

    from connect_labs.pulse.models import PulseOpportunity

    # Resolved the same way pulse decides an organisation is delivering, so the
    # badge and this panel cannot contradict each other.
    slugs = {s.slug for s in org.connect_slugs.all()}
    if org.connect_organization_slug:
        slugs.add(org.connect_organization_slug)
    slugs |= queries.workspace_slugs_by_org_name().get(org.name, set())

    opportunities = (
        PulseOpportunity.objects.filter(org_slug__in=slugs).order_by("-lifetime_visit_count")
        if slugs
        else PulseOpportunity.objects.none()
    )

    # Where it says it works: admin areas set by its members or through a geography link
    # (solicitations/geography.py). Drawn read-only; members get a link to change them.
    from connect_labs.solicitations import geography, service_areas
    from connect_labs.solicitations.views import _area_picker

    org_service_areas = geography.org_areas(org)

    return render(
        request,
        "marketplace/organisation.html",
        {
            "org": org,
            "service_area_names": service_areas.describe(org_service_areas),
            "service_area_picker": (
                _area_picker(request, "org-areas", initial=org_service_areas) if org_service_areas else None
            ),
            "can_edit_service_areas": access.can_manage_org(request, org),
            "profile": getattr(org, "marketplace_profile", None),
            "contacts": org.contacts.all(),
            "responses": responses,
            "connect_slugs": org.connect_slugs.all(),
            "opportunities": opportunities,
            "delivering": org.name in queries.delivering_names(),
            # Delivered comes off the opportunities already fetched above, so
            # the panel and the badge cannot disagree about what this
            # organisation runs.
            "delivered_programs": programs.chips(o.service_slug for o in opportunities),
            "applied_programs": programs.chips(
                r.solicitation.delivery_type for r in responses if programs.is_program(r.solicitation.delivery_type)
            ),
            "visits": sum(o.lifetime_visit_count for o in opportunities),
            # Calls for partners this organisation owns and lists publicly:
            # the header links to its solicitations page when there are any.
            "listed_calls": (
                Solicitation.objects.calls().filter(owner_org=org, listed=True).exclude(status="draft").count()
            ),
        },
    )


@login_required
@MARKETPLACE_CHROME
def unmatched(request):
    """Submissions no rule could safely attribute — the review queue.

    They are here rather than guessed at because a misattributed submission puts
    one organisation's words on another organisation's record, where they will
    be read as that organisation's own.
    """
    from connect_labs.marketplace.directory import DIRECTORY_ID, RESPONSE_MAPPING_TAB

    readable = access.readable_round_ids(request)
    rows = (
        SolicitationResponse.objects.directory_rounds()
        .filter(solicitation_id__in=readable)
        .filter(match_state=SolicitationResponse.MATCH_UNMATCHED)
        .select_related("solicitation")
        .order_by("solicitation__slug", "source_row")
    )
    return render(
        request,
        "marketplace/unmatched.html",
        {
            "rows": rows,
            "two_countries": quality.same_name_two_countries(readable),
            "mapping_tab": RESPONSE_MAPPING_TAB,
            "directory_url": f"https://docs.google.com/spreadsheets/d/{DIRECTORY_ID}/edit",
            "decided_count": SolicitationResponse.objects.directory_rounds()
            .filter(solicitation_id__in=readable)
            .filter(
                match_state__in=[
                    SolicitationResponse.MATCH_HUMAN,
                    SolicitationResponse.MATCH_SEPARATED,
                    SolicitationResponse.MATCH_NOT_LLO,
                ]
            )
            .count(),
        },
    )
