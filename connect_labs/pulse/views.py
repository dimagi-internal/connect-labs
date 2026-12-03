"""Page views for Pulse.

Three entry points matching the three delivery modes: an authenticated index,
an authenticated display (kiosk / presenter), and a public token-scoped link.

The public view is deliberately the only unauthenticated surface in the app,
and it is read-only. It exposes no Connect credentials and no drill-through to
raw records.
"""

from __future__ import annotations

import secrets

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views import View

from connect_labs.labs.chrome import NOT_USED, page_chrome
from connect_labs.marketplace.directory import DIRECTORY_ID
from connect_labs.pulse.models import (
    PulseOppGroup,
    PulseOpportunity,
    PulsePublicToken,
    PulseReport,
    PulseScalar,
)

# The LLO Directory, which the partner import reads. Linked from the index so
# a partner showing as a slug can be fixed where its identity actually lives.
DIRECTORY_URL = f"https://docs.google.com/spreadsheets/d/{DIRECTORY_ID}/edit"

# Registered layouts. A layout is an arrangement of cards; adding one is a
# template plus an entry here, which is the point of the card/layout split.
LAYOUTS = {
    "nightmap": {
        "label": "Night map",
        "blurb": "Services ignite as points of light. The geography draws itself out of the work.",
    },
    "mission": {
        "label": "Mission control",
        "blurb": "Dense multi-panel telemetry — everything at once.",
    },
    "financial": {
        "label": "Financial view",
        "blurb": "Funds flow: committed, accrued, paid, invoiced.",
    },
}

DEFAULT_LAYOUT = "nightmap"


def _display_context(layout: str, *, public: bool, show_partner_names: bool = True) -> dict:
    from django.conf import settings

    scope = PulseScalar.objects.filter(key="scope").first()
    return {
        # Real basemap via the shared ConnectMap module, so the map carries
        # coastlines and country borders instead of asking a viewer to infer
        # geography from dots alone.
        "mapbox_token": getattr(settings, "MAPBOX_TOKEN", "") or "",
        "layout": layout,
        "layout_meta": LAYOUTS.get(layout, LAYOUTS[DEFAULT_LAYOUT]),
        "layouts": LAYOUTS,
        "is_public": public,
        "show_partner_names": show_partner_names,
        "scope": scope.value if scope else {},
        "opportunity_count": PulseOpportunity.objects.count(),
    }


# Pulse spans every programme it mirrors, never the labs context (labs/chrome.py).
CONTEXT_NOT_USED = method_decorator(page_chrome(labs_context=NOT_USED), name="dispatch")


@CONTEXT_NOT_USED
class PulseIndexView(LoginRequiredMixin, View):
    """Layout picker plus ingest status and link management.

    Links are created and revoked here rather than from a shell. Handing someone
    an unauthenticated URL to production delivery data is the riskiest thing
    this app does, and it belongs somewhere that can show, at the moment of
    doing it, what the link exposes and how to take it back.
    """

    def post(self, request):
        action = request.POST.get("action", "")

        if action == "create":
            layout = request.POST.get("layout", DEFAULT_LAYOUT)
            if layout not in LAYOUTS:
                messages.error(request, f"Unknown layout {layout!r}.")
                return redirect("pulse:index")
            token = mint_public_token(
                request.user,
                label=request.POST.get("label", "").strip(),
                layout=layout,
                # Absent checkbox means names are shown, which is the more
                # disclosing branch -- so it is stated back in the message
                # rather than left to be discovered.
                show_partner_names=not request.POST.get("anonymise_partners"),
            )
            if token.show_partner_names:
                messages.warning(
                    request,
                    f"Created a {LAYOUTS[layout]['label']} link. Anyone with the URL sees partner "
                    "organisation names, their delivery volumes and per-service rates. No "
                    "beneficiary or worker identities. Use “Anonymise partners” to withhold names.",
                )
            else:
                messages.success(request, f"Created a {LAYOUTS[layout]['label']} link with partner names withheld.")

        elif action == "revoke":
            n = PulsePublicToken.objects.filter(token=request.POST.get("token", ""), revoked=False).update(
                revoked=True
            )
            messages.success(
                request,
                (
                    "Link revoked — that URL now 404s, indistinguishably from one that never existed."
                    if n
                    else "That link was already revoked."
                ),
            )

        elif action == "partner_names":
            show = request.POST.get("show") == "on"
            n = PulsePublicToken.objects.filter(token=request.POST.get("token", ""), revoked=False).update(
                show_partner_names=show
            )
            if n:
                messages.success(
                    request,
                    (
                        "Link now names partner organisations."
                        if show
                        else "Partner names withheld on that link — it now shows descriptors instead."
                    ),
                )
            else:
                messages.error(request, "No live link with that token.")

        else:
            messages.error(request, "Unknown action.")

        # Redirect after POST so a refresh cannot mint a second link.
        return redirect("pulse:index")

    def get(self, request):
        from connect_labs.pulse.api import _ingest_state

        return render(
            request,
            "pulse/index.html",
            {
                "layouts": LAYOUTS,
                "directory_url": DIRECTORY_URL,
                "ingest": _ingest_state(),
                "scope": (PulseScalar.objects.filter(key="scope").first() or PulseScalar(value={})).value,
                "tokens": PulsePublicToken.objects.filter(revoked=False).order_by("-created_at")[:20],
                # Every real engagement, ordered the way the display menus
                # order things: running first, then by lifetime volume. Test
                # scaffolding is excluded by the same two rules the partner
                # menu uses -- drop opportunities under a test program, and
                # drop ones whose own name is scaffolding -- because a funder
                # picking "[TEST 02] ..." out of this list is a bad moment.
                "dossier_opps": self._dossier_opps(),
            },
        )

    @staticmethod
    def _dossier_opps() -> list:
        from connect_labs.pulse.models import PulseProgram
        from connect_labs.pulse.normalize import looks_like_test
        from connect_labs.pulse.partner_names import resolve as resolve_partner

        test_pids = set(PulseProgram.objects.filter(is_test=True).values_list("program_id", flat=True))
        partner_of: dict = {}
        rows = []
        for o in (
            PulseOpportunity.objects.filter(is_test=False)
            .order_by("-is_active", "-lifetime_visit_count")
            .values("opportunity_id", "name", "is_active", "lifetime_visit_count", "program_id", "org_slug")
        ):
            if o["program_id"] in test_pids or looks_like_test(o["name"]):
                continue
            slug = o["org_slug"] or ""
            if slug not in partner_of:
                partner_of[slug] = resolve_partner(slug)
            partner = partner_of[slug]
            o["partner_short"] = partner["short"] or partner["parent"] or slug
            # Searchable identity: the opp is findable by anything someone
            # knows it by -- its name, its partner's short or full name, the
            # Connect workspace slug, or the bare id. "pride" finding nothing
            # while PRIDE ran two engagements is the failure this prevents.
            o["search"] = " ".join(
                filter(None, [o["name"], slug, partner["short"], partner["parent"], str(o["opportunity_id"])])
            ).lower()
            rows.append(o)
        rows = _one_row_per_engagement(rows)
        for row in rows:
            key = row["opportunity_id"]
            row["url"] = (
                reverse("pulse:opp_group", args=[key]) if isinstance(key, str) else reverse("pulse:opp", args=[key])
            )
        return rows


def _one_row_per_engagement(rows: list) -> list:
    """Offer an engagement once, not once per cohort Connect made for it.

    The cohorts' own names and ids stay in ``search``, so someone who knows a
    piece of work as "[14TRS]" still finds the engagement it belongs to --
    which is the only place its figures are now reported.
    """
    from connect_labs.pulse import groups

    if not groups.any_groups():
        return rows

    out: list = []
    lead_of: dict = {}
    for row in rows:
        key = groups.key_for(row["opportunity_id"])
        if key == row["opportunity_id"]:
            out.append(row)
            continue
        lead = lead_of.get(key)
        if lead is None:
            lead = dict(row)
            lead["opportunity_id"] = key
            lead["name"] = groups.name_of(key) or str(key)
            lead["search"] = f"{lead['name'].lower()} {row['search']}"
            lead_of[key] = lead
            out.append(lead)
            continue
        lead["lifetime_visit_count"] += row["lifetime_visit_count"] or 0
        lead["is_active"] = bool(lead["is_active"]) or bool(row["is_active"])
        lead["search"] = f"{lead['search']} {row['search']}"
    return out


class PulseDisplayView(LoginRequiredMixin, View):
    def get(self, request, layout=DEFAULT_LAYOUT):
        if layout not in LAYOUTS:
            raise Http404("Unknown layout")
        context = _display_context(layout, public=False)
        # Webcam hand-gesture control (static/pulse/gestures.js): a demo toy,
        # opt-in by URL only, and deliberately absent from the public view.
        context["gestures"] = request.GET.get("gestures") == "1"
        return render(request, "pulse/display.html", context)


class PulseOppGroupView(LoginRequiredMixin, View):
    """An engagement's page: the same dossier, over every cohort in it.

    Renders the opportunity template -- everything quantitative arrives from
    ``/api/opp/``, which takes the group's slug exactly where it takes an
    opportunity id, so one page serves both and cannot drift.
    """

    def get(self, request, slug: str):
        from django.conf import settings

        group = PulseOppGroup.objects.filter(slug=slug).first()
        if group is None:
            raise Http404("No such engagement")
        return render(
            request,
            "pulse/opp.html",
            {
                "opp_id": group.slug,
                "opp_name": group.name,
                # Not "Opportunity <id>": this engagement is several of them,
                # and the cohorts are listed further down the page.
                "opp_label": "Engagement",
                "mapbox_token": getattr(settings, "MAPBOX_TOKEN", "") or "",
            },
        )


class PulseOppView(LoginRequiredMixin, View):
    """The opportunity dossier: one engagement's full record, on one page.

    Server-renders only the identity (name, id); everything quantitative comes
    from ``/api/opp/`` so the page opens instantly and the data arrives keyed
    on the indexed opportunity_id. Authenticated-only -- the dossier names the
    partner and itemises money, which no public link is entitled to.
    """

    def get(self, request, opp_id: int):
        from django.conf import settings

        opp = PulseOpportunity.objects.filter(opportunity_id=opp_id).first()
        if opp is None:
            raise Http404("No such opportunity")
        if opp.group_id is not None:
            # This cohort's figures are reported as part of its engagement, so
            # a bookmarked cohort lands where its work is actually counted.
            return redirect("pulse:opp_group", slug=opp.group.slug)
        return render(
            request,
            "pulse/opp.html",
            {
                "opp_id": opp.opportunity_id,
                "opp_name": opp.name or f"Opportunity {opp.opportunity_id}",
                "mapbox_token": getattr(settings, "MAPBOX_TOKEN", "") or "",
            },
        )


class PulsePublicView(View):
    """Unauthenticated, token-scoped, revocable.

    Tokens are individually scoped so a link given to one funder can be killed
    without breaking anyone else's — a single shared public URL would be a
    one-way door.
    """

    def get(self, request, token):
        row = PulsePublicToken.objects.filter(token=token).first()
        if row is None or not row.is_usable:
            # Same response for unknown and revoked, so a revoked link cannot be
            # distinguished from a wrong guess.
            raise Http404("No such display")

        PulsePublicToken.objects.filter(pk=row.pk).update(last_viewed_at=timezone.now(), view_count=row.view_count + 1)

        context = _display_context(row.layout_slug, public=True, show_partner_names=row.show_partner_names)
        context["public_token"] = row.token
        response = render(request, "pulse/display.html", context)
        # Labs already serves Disallow: / — belt and braces for a public URL.
        response["X-Robots-Tag"] = "noindex, nofollow"
        return response


def _report_scope(report: PulseReport, costs_view: str | None = None):
    """Resolve a report's stored scope through the live API's own resolver.

    Deliberately routed through ``_program_scope`` rather than reimplemented:
    the report and the dashboard must agree about what "this program, this
    window" selects, and the only way to guarantee that is one resolver.
    """
    from connect_labs.pulse.api import _program_scope

    class _Req:
        # `_program_scope` reads request.GET and, for partner scoping, consults
        # `_partner_names_allowed`. A report carries its own disclosure setting,
        # so it answers that question itself rather than borrowing a session's.
        GET = {}
        pulse_partner_names_allowed = True

    req = _Req()
    req.GET = dict(report.scope_params())
    if costs_view == "spread":
        req.GET["costs"] = "spread"
    req.pulse_partner_names_allowed = report.show_partner_names
    return _program_scope(req)


@CONTEXT_NOT_USED
class PulseReportListView(LoginRequiredMixin, View):
    """Index of donor reports, and the place new ones are started."""

    def get(self, request):
        from connect_labs.pulse import reports as reports_module

        return render(
            request,
            "pulse/report_list.html",
            {
                "reports": PulseReport.objects.filter(revoked=False)[:50],
                "programs": reports_module.programs_for_picker(),
            },
        )

    def post(self, request):
        from connect_labs.pulse import reports as reports_module

        program_id = (request.POST.get("program") or "").strip()
        report = PulseReport.objects.create(
            slug=secrets.token_urlsafe(18),
            title=(request.POST.get("title") or "").strip() or "Untitled report",
            program_id=int(program_id) if program_id.isdigit() else None,
            deliverables=reports_module.default_deliverables(),
            created_by=request.user,
        )
        messages.success(request, "Report created. Fill in what Pulse can't compute.")
        return redirect("pulse:report_edit", slug=report.slug)


@CONTEXT_NOT_USED
class PulseReportEditView(LoginRequiredMixin, View):
    """The editor: derived figures shown read-only, manual copy editable."""

    def _get_report(self, slug) -> PulseReport:
        report = PulseReport.objects.filter(slug=slug, revoked=False).first()
        if report is None:
            raise Http404("No such report")
        return report

    def get(self, request, slug):
        from django.conf import settings

        from connect_labs.pulse import reports as reports_module

        report = self._get_report(slug)
        context = reports_module.compute(report, _report_scope(report))
        context.update(
            {
                "programs": reports_module.programs_for_picker(),
                "basis_choices": PulseReport.BASIS_CHOICES,
                "retention_days": getattr(settings, "PULSE_EVENT_RETENTION_DAYS", 30),
            }
        )
        return render(request, "pulse/report_edit.html", context)

    def post(self, request, slug):
        report = self._get_report(slug)

        if request.POST.get("action") == "revoke":
            report.revoked = True
            report.save(update_fields=["revoked", "updated_at"])
            messages.success(request, "Report revoked — its share link now 404s.")
            return redirect("pulse:report_list")

        for f in ("eyebrow", "title", "prepared_for", "gift_line", "org_slug", "service_slug"):
            setattr(report, f, (request.POST.get(f) or "").strip())
        for f in ("intro", "where_we_worked", "partner_funding", "footnote", "photo_caption"):
            setattr(report, f, (request.POST.get(f) or "").strip())

        for f in ("program_id", "opportunity_id"):
            raw = (request.POST.get(f) or "").strip()
            setattr(report, f, int(raw) if raw.isdigit() else None)
        for f in ("window_start", "window_end"):
            setattr(report, f, (request.POST.get(f) or "").strip() or None)

        report.show_partner_names = bool(request.POST.get("show_partner_names"))
        report.site_chips = [c.strip() for c in (request.POST.get("site_chips") or "").split(",") if c.strip()]
        report.deliverables = _deliverables_from_post(request.POST)

        if request.FILES.get("photo"):
            report.photo = request.FILES["photo"]

        report.save()
        messages.success(request, "Saved.")
        return redirect("pulse:report_edit", slug=report.slug)


def _deliverables_from_post(post) -> list[dict]:
    """Rebuild the deliverable list from the editor's parallel field arrays.

    Rows with no label are dropped rather than saved blank: an empty tile on a
    donor report reads as a number nobody bothered to fill in.
    """
    labels = post.getlist("d_label")
    descriptions = post.getlist("d_description")
    bases = post.getlist("d_basis")
    multipliers = post.getlist("d_multiplier")
    overrides = post.getlist("d_override")
    emphases = set(post.getlist("d_emphasis"))

    rows = []
    for i, label in enumerate(labels):
        label = (label or "").strip()
        if not label:
            continue

        def at(seq, idx=i, default=""):
            return (seq[idx] if idx < len(seq) else default) or default

        try:
            multiplier = float(at(multipliers, default="1") or 1)
        except (TypeError, ValueError):
            multiplier = 1.0
        override_raw = at(overrides).strip()

        rows.append(
            {
                "label": label,
                "description": at(descriptions).strip(),
                "basis": at(bases, default=PulseReport.BASIS_SERVICES),
                "multiplier": multiplier,
                "override": override_raw or None,
                "emphasis": str(i) in emphases,
            }
        )
    return rows


class PulseReportView(View):
    """The report itself — web page and print surface in one.

    Unauthenticated and slug-scoped, matching ``PulsePublicView``: a donor
    report exists to be sent to a donor. Revoking is the same one-way switch,
    and a revoked report is indistinguishable from one that never existed.
    """

    def get(self, request, slug):
        from connect_labs.pulse import reports as reports_module

        report = PulseReport.objects.filter(slug=slug).first()
        if report is None or not report.is_usable:
            raise Http404("No such report")

        # Fixed costs are shown beside per-service pay unless the link asks for
        # them to be spread in (`?costs=spread`) -- the same choice as the wall.
        context = reports_module.compute(report, _report_scope(report, request.GET.get("costs")))
        context["is_print_surface"] = True
        response = render(request, "pulse/report.html", context)
        response["X-Robots-Tag"] = "noindex, nofollow"
        return response


def mint_public_token(user, *, label: str = "", layout: str = DEFAULT_LAYOUT, show_partner_names: bool = True):
    return PulsePublicToken.objects.create(
        token=secrets.token_urlsafe(24),
        label=label,
        layout_slug=layout,
        show_partner_names=show_partner_names,
        created_by=user,
    )


class PulseNetworkView(LoginRequiredMixin, View):
    """The partner network: how it grew, and where it is.

    A different question from the rest of Pulse, which is about work happening
    now. This is about who is in the network at all — including the majority who
    have never delivered, and who therefore appear nowhere else in the product.
    """

    def get(self, request):
        from django.conf import settings

        return render(
            request,
            "pulse/network.html",
            {"mapbox_token": getattr(settings, "MAPBOX_TOKEN", "") or ""},
        )


class PulseWhereView(LoginRequiredMixin, View):
    """Where we work: proven delivery by admin area (pulse/where.py).

    Login only, because the table names delivery partners and their volumes per
    area; the read endpoints behind it refuse an anonymous caller for the same
    reason.
    """

    def get(self, request):
        from django.conf import settings

        return render(
            request,
            "pulse/where.html",
            {"mapbox_token": getattr(settings, "MAPBOX_TOKEN", "") or ""},
        )


class PulseConnectivityView(LoginRequiredMixin, View):
    """Which workers have signal while they work, where, and at what hour."""

    def get(self, request):
        from django.conf import settings

        return render(
            request,
            "pulse/connectivity.html",
            {"mapbox_token": getattr(settings, "MAPBOX_TOKEN", "") or ""},
        )


@CONTEXT_NOT_USED
class PulseCostsView(LoginRequiredMixin, View):
    """Cost data worth fixing: what labs corrected, and what needs a person.

    ``?format=csv`` downloads the same list, for sending to whoever holds the
    answers.
    """

    def get(self, request):
        import csv
        from collections import OrderedDict

        from django.http import HttpResponse

        from connect_labs.pulse import costs

        issues = costs.cost_issues()
        if request.GET.get("format") == "csv":
            response = HttpResponse(content_type="text/csv")
            response["Content-Disposition"] = 'attachment; filename="pulse-cost-issues.csv"'
            writer = csv.writer(response)
            cols = [
                "who",
                "title",
                "opportunity_id",
                "opportunity",
                "org_slug",
                "service",
                "invoice",
                "amount_usd",
                "detail",
            ]
            writer.writerow(cols)
            for row in issues:
                writer.writerow([row[c] if row[c] is not None else "" for c in cols])
            return response

        by_opp = costs.opportunity_costs()
        groups: OrderedDict[str, dict] = OrderedDict()
        for row in issues:
            g = groups.setdefault(row["kind"], {"title": row["title"], "who": row["who"], "rows": [], "usd": 0})
            g["rows"].append(row)
            g["usd"] += row["amount_usd"] or 0
        totals = {
            "per_service": sum((c.per_service_usd for c in by_opp.values()), costs.ZERO),
            "fixed": sum((c.fixed_usd for c in by_opp.values()), costs.ZERO),
            "unallocated": costs.unallocated(by_opp),
            "fixed_opps": sum(1 for c in by_opp.values() if c.fixed_usd),
            "person": sum(1 for r in issues if r["who"] == costs.WHO_PERSON),
            "auto": sum(1 for r in issues if r["who"] == costs.WHO_AUTO),
        }
        return render(request, "pulse/costs.html", {"groups": groups.values(), "totals": totals})


@CONTEXT_NOT_USED
class PulseReconstructedView(LoginRequiredMixin, View):
    """The reconstructed invoices: what Connect would hold had every payment gone through it.

    Built from the costs ledger sheet (``pulse.ledger``); one row per opportunity and kind, each
    with what it is for. ``?format=csv`` downloads them in Connect's
    invoice shape, the form they would be written back in.
    """

    def get(self, request):
        import csv

        from django.http import HttpResponse

        from connect_labs.pulse import ledger
        from connect_labs.pulse.models import PulseOpportunity, PulseReconstructedInvoice

        invoices = list(PulseReconstructedInvoice.objects.all())
        names = dict(
            PulseOpportunity.objects.filter(opportunity_id__in={i.opportunity_id for i in invoices}).values_list(
                "opportunity_id", "name"
            )
        )
        orgs = dict(
            PulseOpportunity.objects.filter(opportunity_id__in={i.opportunity_id for i in invoices}).values_list(
                "opportunity_id", "org_slug"
            )
        )
        if request.GET.get("format") == "csv":
            response = HttpResponse(content_type="text/csv")
            response["Content-Disposition"] = 'attachment; filename="reconstructed-invoices.csv"'
            writer = csv.writer(response)
            cols = ["invoice_number", "opportunity_id", "opportunity", "org_slug", "kind", "service_delivery",
                    "amount_usd", "date", "start_date", "end_date", "title", "description", "counted",
                    "excluded_reason", "pushed_invoice_number"]  # fmt: skip
            writer.writerow(cols)
            for i in invoices:
                writer.writerow([i.invoice_number, i.opportunity_id, names.get(i.opportunity_id, ""),
                                 orgs.get(i.opportunity_id, ""), i.kind, i.service_delivery, i.amount_usd,
                                 i.date or "", i.start_date or "", i.end_date or "", i.title, i.description,
                                 i.counted, i.excluded_reason, i.pushed_invoice_number])  # fmt: skip
            return response
        from connect_labs.pulse import costs

        by_opp: dict[int, list] = {}
        for inv in invoices:
            by_opp.setdefault(inv.opportunity_id, []).append(inv)
        cost_of = costs.opportunity_costs(list(by_opp))
        rows = []
        for oid, invs in by_opp.items():
            c = cost_of.get(oid)
            recorded = c.recorded_usd if c else 0
            llo = sum((i.amount_usd for i in invs if i.counted and i.kind == PulseReconstructedInvoice.LLO_PAYMENT), 0)
            direct = sum(
                (i.amount_usd for i in invs if i.counted and i.kind == PulseReconstructedInvoice.DIRECT_COST), 0
            )
            implied = recorded + llo + direct
            reached = max((int(i.basis.get("reached") or 0) for i in invs), default=0)
            rows.append({
                "id": oid, "name": names.get(oid, ""), "org_slug": orgs.get(oid, ""), "invoices": invs,
                "recorded": recorded, "llo": llo, "direct": direct, "implied": implied, "change": implied - recorded,
                "change_pct": (implied - recorded) / recorded * 100 if recorded else None, "reached": reached,
                "pp_recorded": recorded / reached if reached else None,
                "pp_implied": implied / reached if reached else None,
            })  # fmt: skip
        rows.sort(key=lambda r: -r["change"])
        sid = ledger.sheet_id()
        context = {
            "rows": rows,
            "totals": {
                "recorded": sum((r["recorded"] for r in rows), 0),
                "llo": sum((r["llo"] for r in rows), 0),
                "direct": sum((r["direct"] for r in rows), 0),
                "implied": sum((r["implied"] for r in rows), 0),
                "opportunities": len(rows),
                "excluded": sum(1 for i in invoices if not i.counted),
                "invoices": len(invoices),
            },
            "sheet_url": ledger.sheet_url(sid) if sid else None,
        }
        return render(request, "pulse/reconstructed.html", context)
