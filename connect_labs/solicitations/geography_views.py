"""Geography pages: where an organisation works, and the links that set it without a login.

* ``/solicitations/g/<token>/`` -- the page behind a geography link. It
  authenticates nobody: the token stands in for a login (see `geography.py`). It
  shows one map, the existing service-area picker, and saves the areas picked
  to the link's target: an organisation's service areas or a call's area limits.
* ``/solicitations/g/<token>/boundaries/...`` -- the boundary endpoints the picker
  reads (viewport, levels, areas, geometry, places, tree, match), behind the same token instead
  of a login. They serve public geography only; nothing about the link's target.
* ``/solicitations/o/<org>/areas/`` -- an organisation's members (and support):
  set its service areas on the map, and issue or revoke links for them.
* ``/solicitations/<call>/area-links/`` -- a call's managers: issue or revoke links
  that set its area limits. The limits themselves are edited on the call's edit page.
* ``/solicitations/area-links/`` -- Dimagi staff (`geography.may_ask_many`): choose many directory
  organisations (by name, country, EOI round, or those that have not said where
  they work) and make a link for each, as a table or a CSV, or open an email to
  their contacts that gives each person their own link when it is sent.
* ``/solicitations/who-works-where/`` -- Dimagi staff: choose a place, and see how
  many organisations say they work there today, and which.

A raw token is shown once, on the response to the request that issued it, never
in a redirect: a Location header and the next page's URL would put it in browser
history and access logs.
"""

from __future__ import annotations

import json

from django.contrib import messages
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache

from connect_labs.audit_trail.context import get_audit_context
from connect_labs.labs.area_picker import boundary_urls
from connect_labs.labs.presentation import is_present_mode
from connect_labs.microplans import views as microplans_views
from connect_labs.microplans.core import iso
from connect_labs.solicitations import access, geography, service_areas, targeting
from connect_labs.solicitations.geography_models import KIND_CALL, GeographyLink
from connect_labs.solicitations.views import (
    SignedInPage,
    _area_picker,
    _org_or_404,
    _posted_reach,
    _solicitation_or_404,
)

BAD_TOKEN_LIMIT = 30
BAD_TOKEN_WINDOW = 10 * 60
# Generous for a person, low enough that a leaked link cannot be hammered.
SAVE_LIMIT = 30
SAVE_WINDOW = 60 * 60
# The load balancer appends the address it saw, so its entry is the rightmost one.
_TRUSTED_PROXY_HOPS = 1


def _client_address(request) -> str:
    forwarded = [part.strip() for part in request.headers.get("x-forwarded-for", "").split(",") if part.strip()]
    if len(forwarded) >= _TRUSTED_PROXY_HOPS:
        return forwarded[-_TRUSTED_PROXY_HOPS]
    return request.META.get("REMOTE_ADDR", "") or "unknown"


def _count(key, window) -> int:
    if cache.add(key, 1, window):
        return 1
    try:
        return cache.incr(key)
    except ValueError:
        cache.set(key, 1, window)
        return 1


def _private(response):
    """Headers for a page whose URL is a credential (same rules as a Supply update link)."""
    response["X-Robots-Tag"] = "noindex, nofollow"
    # same-origin, not no-referrer: under no-referrer a form POST's Origin is "null"
    # and Django's CSRF check refuses every save (supply_chain/update_links/views.py).
    response["Referrer-Policy"] = "same-origin"
    response["Cache-Control"] = "no-store"
    return response


def _not_valid(request, status=404):
    # The same bytes for every failure, so a guesser learns nothing from the difference.
    return _private(render(request, "solicitations/geography_link_invalid.html", status=status))


class _LinkGate(View):
    """Find the usable link for the token in the URL, or answer with the one refusal."""

    def dispatch(self, request, *args, **kwargs):
        audit = get_audit_context()
        if audit is not None:
            # The audit trail is append-only: record the route, never the credential.
            audit.path = reverse("solicitations:geography_link", kwargs={"token": "redacted"})
        address = _client_address(request)
        if (cache.get(f"solicitations:geo-link:bad:{address}") or 0) >= BAD_TOKEN_LIMIT:
            return _not_valid(request, status=429)
        token = kwargs.pop("token", None)
        link = geography.find_usable_link(token)
        if link is None:
            _count(f"solicitations:geo-link:bad:{address}", BAD_TOKEN_WINDOW)
            return _not_valid(request)
        self.link, self.token = link, token
        return self.handle(request, *args, **kwargs)

    def handle(self, request, *args, **kwargs):
        return View.dispatch(self, request, *args, **kwargs)


def _org_reach(stored) -> dict:
    """An organisation's "how easy is each place to reach" question: required on every page that asks it."""
    return {"name": "reach", "stored": stored or [], "required": True}


def _need_for(call):
    """The call's map of need, drawn and ranked, or None (`map_views.service.need_layer`)."""
    from connect_labs.map_views.service import need_layer

    return need_layer(call.need_map) if call is not None else None


def _grading_context(*, call, now, initial, vocab, programme_key, picker, need) -> dict:
    """What the "where could you run this" page needs, whoever is looking at it: the person asked, or a preview."""
    grades = {g["key"]: g for g in vocab["grades"]}
    previous = {
        row.key: {
            "grade": row.grade,
            "grade_label": grades.get(row.grade, {}).get("label", row.grade),
            "note": row.note,
            "name": row.name,
        }
        for row in (now.areas.all() if now else ())
    }
    if need:
        picker["layers"] = [need["picker_layer"]]
        # Open at the level the need is given for, so what is shaded is what can be picked.
        picker["level"] = max((r["level"] or 0 for r in need["ranking"]["rows"]), default=0) or None
        # And on the country it is given for, so need is in view before anything is typed.
        picker["start_countries"] = need["countries"]
    one_country = need["countries"][0] if need and len(need["countries"]) == 1 else ""
    if one_country:
        # Need is for one country, so the page asks about that one: no country to choose, no level to pick by.
        picker["one_country"] = one_country
    return {
        "call": call,
        "need": need,
        "need_top": need["ranking"]["rows"][:8] if need else [],
        "one_country": _country_name(one_country) if one_country else "",
        # What the map's areas are called in the instruction.
        "place_word": {1: "region", 2: "district"}.get(picker["level"], "place") if one_country else "",
        "programme_label": targeting.programme_label(programme_key, vocab),
        "any_programme": not programme_key,
        "picker": picker,
        "tg_config": {
            "grades": [{k: g[k] for k in ("key", "label", "colour")} for g in vocab["grades"]],
            "previous": previous,
            "submitted_at": f"{now.submitted_at:%-d %b %Y}" if now else "",
            "picker_id": "geo",
            "picker_input": "geo-areas-input",
            "output": "tg-graded-input",
            "mount": "tg-grades",
            "submit": "tg-save",
            "initial": service_areas.without_geometry(initial),
            # {area key: {rank, value, colour}}: each picked place says how it ranks on the call's need map.
            "need": (
                {
                    k: {"rank": r["rank"], "value": r["value"], "colour": r["colour"], "name": r["name"]}
                    for k, r in need["by_key"].items()
                }
                if need
                else {}
            ),
            "need_label": need["ranking"]["value_label"] if need else "",
            "need_of": need["ranking"]["of"] if need else 0,
            "places_only": bool(need),
            "compact": bool(one_country),
        },
    }


def _link_picker(request, token, *, initial, country_first, reach=None):
    urls = {
        name: reverse(f"solicitations:geography_link_{name}", kwargs={"token": token})
        for name in ("viewport", "levels", "areas", "geometry", "places", "tree", "match")
    }
    return _area_picker(
        request,
        "geo",
        initial=initial,
        input_id="geo-areas-input",
        urls=urls,
        empty_text="Nothing picked yet.",
        country_first=country_first,
        reach=reach,
    )


@method_decorator(never_cache, name="dispatch")
class GeographyLinkPage(_LinkGate):
    template_name = "solicitations/geography_link.html"

    def _page(self, request, *, areas, saved=False, error="", status=200, posted_reach=None):
        is_org = self.link.kind != KIND_CALL
        stored = []
        if is_org:
            record = geography.org_areas_record(self.link.org)
            stored = posted_reach if posted_reach is not None else (list(record.reach or []) if record else [])
        context = {
            "link": self.link,
            "is_call": not is_org,
            "target_name": self.link.target_name,
            "areas": areas,
            "area_names": service_areas.describe(areas),
            "reach_count": len(stored) if is_org else 0,
            "picker": _link_picker(
                request,
                self.token,
                initial=areas,
                country_first=is_org,
                reach=_org_reach(stored) if is_org else None,
            ),
            "saved": saved,
            "error": error,
        }
        return _private(render(request, self.template_name, context, status=status))

    def get(self, request):
        if self.link.targeting:
            return self._targeting_page(request, programme=self._programme(request.GET))
        return self._page(request, areas=geography.current_areas(self.link))

    # -- a targeting link: graded areas for one programme ----------------------------

    def _programme(self, data) -> str | None:
        """The programme this page is for: the link's own, else the one chosen; None until one is."""
        if self.link.programme:
            return self.link.programme
        chosen = (data.get("programme") or "").strip().lower()
        known = {p["key"] for p in targeting.vocabulary()["programmes"]}
        return chosen if chosen in known or chosen == "any" else None

    def _targeting_page(self, request, *, programme, saved=None, error="", posted=None, name="", status=200):
        from connect_labs.solicitations.targeting_models import ANY_PROGRAMME

        vocab = targeting.vocabulary()
        org = self.link.org
        context = {"link": self.link, "target_name": org.name, "vocab": vocab, "error": error, "saved": saved}
        if programme is None:
            context["choose_programme"] = True
            return _private(render(request, "solicitations/targeting_link.html", context, status=status))
        key = ANY_PROGRAMME if programme == "any" else programme
        call, synthetic = self.link.answers, self.link.synthetic
        now = targeting.current(org, key, synthetic=synthetic)
        history = list(targeting.history(org, key, synthetic=synthetic))
        if call is not None:
            # A call's link shows what was said to that call, not what the organisation told anyone else.
            history = [s for s in history if s.solicitation_id == call.pk]
            now = history[0] if history else None
        initial = posted if posted is not None else [row.area for row in now.areas.all()] if now else []
        context.update(
            {
                "programme": programme,
                "fixed_programme": bool(self.link.programme),
                "current": now,
                "history": [
                    {
                        "sub": targeting.serialize(sub, areas=False),
                        "changes": targeting.compare(sub.supersedes, sub) if sub.supersedes_id else None,
                    }
                    for sub in history[:6]
                ],
                "submitted_by_name": name or (now.submitted_by_name if now else ""),
                **_grading_context(
                    call=call,
                    now=now,
                    initial=initial,
                    vocab=vocab,
                    programme_key=key,
                    picker=_link_picker(request, self.token, initial=initial, country_first=True),
                    need=_need_for(call),
                ),
            }
        )
        return _private(render(request, "solicitations/targeting_link.html", context, status=status))

    def _targeting_post(self, request):
        programme = self._programme(request.POST)
        if programme is None:
            return self._targeting_page(request, programme=None, error="Choose a programme first.", status=400)
        from connect_labs.solicitations.targeting_models import ANY_PROGRAMME

        raw = request.POST.get("graded", "")
        name = (request.POST.get("submitted_by_name") or "").strip()
        try:
            graded = json.loads(raw) if raw else []
            sub = geography.save_targeting_through_link(
                self.link,
                graded,
                programme=ANY_PROGRAMME if programme == "any" else programme,
                submitted_by_name=name,
                note=request.POST.get("note", ""),
            )
        except (ValidationError, json.JSONDecodeError) as exc:
            message = (
                " ".join(m for msgs in exc.message_dict.values() for m in msgs)
                if isinstance(exc, ValidationError) and hasattr(exc, "message_dict")
                else "Grade every area you picked, then save."
            )
            return self._targeting_page(request, programme=programme, error=message, name=name, status=400)
        except PermissionDenied:
            return _not_valid(request)
        return self._targeting_page(request, programme=programme, saved=sub, name=name)

    def post(self, request):
        too_many = _count(f"solicitations:geo-link:save:{self.link.pk}", SAVE_WINDOW) > SAVE_LIMIT
        if self.link.targeting:
            if too_many:
                return self._targeting_page(
                    request,
                    programme=self._programme(request.POST),
                    error="Too many saves through this link in the last hour. Try again later.",
                    status=429,
                )
            return self._targeting_post(request)
        if too_many:
            return self._page(
                request,
                areas=geography.current_areas(self.link),
                error="Too many saves through this link in the last hour. Try again later.",
                status=429,
            )
        raw = request.POST.get("areas", "")
        reach_raw = request.POST.get("reach", "")
        try:
            areas = geography.save_through_link(self.link, raw, reach_raw, require_reach=self.link.kind != KIND_CALL)
        except ValidationError as exc:
            message = " ".join(m for msgs in exc.message_dict.values() for m in msgs)
            return self._page(
                request,
                areas=service_areas_or_current(self.link, raw),
                error=message,
                status=400,
                posted_reach=_posted_reach(reach_raw),
            )
        except PermissionDenied:
            return _not_valid(request)
        self.link.refresh_from_db()
        return self._page(request, areas=areas, saved=True)


def service_areas_or_current(link, raw) -> list[dict]:
    """What to redraw after a refused save: what was posted if it still resolves, else what is stored."""
    try:
        areas = service_areas.normalise(raw, field="areas", country_only=link.kind != KIND_CALL)
        return areas or geography.current_areas(link)
    except ValidationError:
        return geography.current_areas(link)


def _boundary_view(target):
    """A boundary endpoint behind a link's token instead of a login (public geography only)."""

    # `_LinkGate.dispatch` comes first in the MRO and hands straight to View.dispatch,
    # so `target`'s LoginRequiredMixin never runs: the token has stood in for it.
    class LinkBoundary(_LinkGate, target):
        pass

    LinkBoundary.__name__ = f"Link{target.__name__}"
    return method_decorator(never_cache, name="dispatch")(LinkBoundary)


LinkBoundaryViewportView = _boundary_view(microplans_views.BoundaryViewportView)
LinkBoundaryLevelsView = _boundary_view(microplans_views.BoundaryLevelsView)
LinkBoundaryAreasView = _boundary_view(microplans_views.BoundaryAreasView)
LinkBoundaryGeometryView = _boundary_view(microplans_views.BoundaryGeometryView)
LinkBoundaryPlacesView = _boundary_view(microplans_views.BoundaryPlacesView)
LinkBoundaryTreeView = _boundary_view(microplans_views.BoundaryTreeView)
LinkBoundaryMatchView = _boundary_view(microplans_views.BoundaryMatchView)


# -- signed-in pages ----------------------------------------------------------------


def _issue_or_revoke(view, request, *, org=None, solicitation=None):
    """The links half of both manage pages. Returns (new_link, new_url) for an issue, else (None, None)."""
    caller = view.da().caller
    action = request.POST.get("action")
    if action == "issue":
        link, raw = geography.issue_link(
            caller,
            org=org,
            solicitation=solicitation,
            label=request.POST.get("label", ""),
            days=request.POST.get("days") or None,
            user=request.user,
        )
        return link, geography.link_url(request, raw)
    if action == "revoke":
        qs = geography.links_for(org=org, solicitation=solicitation)
        link = qs.filter(pk=request.POST.get("link_id")).first()
        if link is None:
            raise Http404("Link not found")
        geography.revoke_link(caller, link, user=request.user)
        messages.success(request, f"Revoked the link ending …{link.token_hint}.")
    return None, None


class OrgAreasView(SignedInPage):
    """Where an organisation works: its members set it on the map and hand out links to set it."""

    template_name = "solicitations/org_areas.html"

    def _org(self, slug):
        org = _org_or_404(slug)
        access.require(
            access.can_manage_org(self.da().caller, org),
            f"Only members of {org.name} (or platform support) can set where it works.",
        )
        return org

    def _render(
        self, request, org, *, new_link=None, new_url=None, error="", posted=None, posted_reach=None, status=200
    ):
        record = geography.org_areas_record(org)
        areas = posted if posted is not None else (list(record.areas) if record else [])
        stored = posted_reach if posted_reach is not None else (list(record.reach or []) if record else [])
        ctx = self.get_context_data(
            org=org,
            record=record,
            areas=areas,
            area_names=service_areas.describe(areas),
            picker=_area_picker(
                request,
                "org",
                initial=areas,
                input_id="org-areas-input",
                empty_text="Nothing picked yet.",
                country_first=True,
                reach=_org_reach(stored),
            ),
            links=list(geography.links_for(org=org)),
            new_link=new_link,
            new_url=new_url,
            error=error,
            max_days=geography.MAX_DAYS,
            default_days=geography.DEFAULT_DAYS,
        )
        return _private(self.render_to_response(ctx, status=status))

    def get(self, request, org_slug):
        return self._render(request, self._org(org_slug))

    def post(self, request, org_slug):
        org = self._org(org_slug)
        try:
            if request.POST.get("action") == "save":
                geography.set_org_areas(
                    self.da().caller,
                    org,
                    request.POST.get("areas", ""),
                    user=request.user,
                    reach_raw=request.POST.get("reach", ""),
                    require_reach=True,
                )
                messages.success(request, f"Saved where {org.name} works.")
                return redirect("solicitations:org_areas", org_slug=org.slug)
            new_link, new_url = _issue_or_revoke(self, request, org=org)
        except ValidationError as exc:
            message = " ".join(m for msgs in exc.message_dict.values() for m in msgs)
            if request.POST.get("action") != "save":
                return self._render(request, org, error=message, status=400)
            # A refused save keeps what was picked and rated, so nothing has to be done again.
            try:
                posted = service_areas.normalise(request.POST.get("areas", ""), field="areas", country_only=True)
            except ValidationError:
                posted = None
            return self._render(
                request,
                org,
                error=message,
                posted=posted or None,
                posted_reach=_posted_reach(request.POST.get("reach", "")),
                status=400,
            )
        if new_link is None:
            return redirect("solicitations:org_areas", org_slug=org.slug)
        return self._render(request, org, new_link=new_link, new_url=new_url)


class CallAreaLinksView(SignedInPage):
    """Links that let someone set one call's area limits without signing in."""

    template_name = "solicitations/call_area_links.html"

    def _call(self, pk):
        solicitation = _solicitation_or_404(self.da(), pk)
        access.require(
            access.can_manage(self.da().caller, solicitation),
            "Only the organisation that owns this call (or platform support) can change it.",
        )
        return solicitation

    def _render(self, request, solicitation, *, new_link=None, new_url=None, error="", status=200):
        limits = list(solicitation.service_area_limits or [])
        ctx = self.get_context_data(
            solicitation=solicitation,
            uses_plans=service_areas.area_mode(solicitation) == service_areas.AREA_MODE_PLANS,
            limit_names=service_areas.describe(limits),
            picker=_area_picker(request, "limits", initial=limits, empty_text="Anywhere: no limits set."),
            links=list(geography.links_for(solicitation=solicitation)),
            new_link=new_link,
            new_url=new_url,
            error=error,
            max_days=geography.MAX_DAYS,
            default_days=geography.DEFAULT_DAYS,
        )
        return _private(self.render_to_response(ctx, status=status))

    def get(self, request, pk):
        return self._render(request, self._call(pk))

    def post(self, request, pk):
        solicitation = self._call(pk)
        try:
            new_link, new_url = _issue_or_revoke(self, request, solicitation=solicitation)
        except ValidationError as exc:
            message = " ".join(m for msgs in exc.message_dict.values() for m in msgs)
            return self._render(request, solicitation, error=message, status=400)
        if new_link is None:
            return redirect("solicitations:call_area_links", pk=solicitation.public_id)
        return self._render(request, solicitation, new_link=new_link, new_url=new_url)


class BulkAreaLinksView(SignedInPage):
    """Links for many organisations at once: on the page, as a CSV, or in an email to their contacts."""

    template_name = "solicitations/bulk_area_links.html"

    def _require(self):
        access.require(
            geography.may_ask_many(self.da().caller),
            "Only Dimagi staff can make links for many organisations at once.",
        )

    def _filters(self, source):
        return {
            "q": (source.get("q") or "").strip(),
            "country": (source.get("country") or "").strip(),
            "round_slug": (source.get("round") or "").strip(),
            "missing_only": source.get("missing") in ("1", "on", "true"),
        }

    def _render(self, request, filters, *, results=None, error="", selected=(), status=200):
        from connect_labs.solicitations.local_models import Solicitation

        ctx = self.get_context_data(
            orgs=geography.directory_orgs(**filters),
            filters=filters,
            rounds=list(Solicitation.objects.directory_rounds().order_by("-pk").only("slug", "title")),
            results=results,
            error=error,
            selected=set(selected),
            max_days=geography.MAX_DAYS,
            default_days=geography.DEFAULT_DAYS,
        )
        return _private(self.render_to_response(ctx, status=status))

    def get(self, request):
        self._require()
        return self._render(request, self._filters(request.GET))

    def post(self, request):
        self._require()
        filters = self._filters(request.POST)
        slugs = [s for s in request.POST.getlist("org") if s]
        action = request.POST.get("action")
        try:
            if not slugs:
                raise ValidationError({"org": "Tick at least one organisation."})
            days = request.POST.get("days") or None
            if action == "email":
                from connect_labs.communications import service as comms

                communication = comms.create_draft(
                    request, "solicitations.geography_links", params={"org_slugs": slugs, "days": days}
                )
                return redirect("communications:detail", pk=communication.pk)
            orgs = [o for o in geography.directory_orgs() if o.slug in set(slugs)]
            if len(orgs) != len(set(slugs)):
                raise ValidationError({"org": "Some of the ticked organisations are not in the directory."})
            results = geography.issue_links_for(
                self.da().caller,
                orgs,
                days=days,
                label=request.POST.get("label", "") or "made for many organisations",
                user=request.user,
                request=request,
            )
        except ValidationError as exc:
            message = " ".join(m for msgs in exc.message_dict.values() for m in msgs)
            return self._render(request, filters, error=message, selected=slugs, status=400)
        if action == "csv":
            return _private(_links_csv(results))
        return self._render(request, filters, results=results, selected=slugs)


class WhoWorksWhereView(SignedInPage):
    """Which organisations say they work in a place today, for answering a funder's question."""

    template_name = "solicitations/who_works_where.html"
    #: A local name can stand for a dozen districts ("West Nile"); more than this is a country.
    MAX_PLACES = 25

    def get(self, request):
        access.require(
            geography.may_ask_many(self.da().caller), "Only Dimagi staff can see which organisations work where."
        )
        raw = request.GET.get("place") or ""
        places, error = [], ""
        if raw:
            try:
                places = service_areas.normalise(raw, field="place")
                if len(places) > self.MAX_PLACES:
                    raise ValidationError({"place": f"Choose at most {self.MAX_PLACES} places at once."})
            except ValidationError as exc:
                places, error = [], " ".join(m for msgs in exc.message_dict.values() for m in msgs)
        answer = geography.who_works_where(places) if places else None
        include_country = request.GET.get("country_wide") == "1"
        rows = []
        if answer:
            found = answer["works"] + (answer["whole_country"] if include_country else [])
            rows = [
                {
                    "org": r["org"],
                    "said": ", ".join(service_areas.in_words(a, wider=r.get("wider", False)) for a in r["areas"]),
                }
                for r in found
            ]
            rows.sort(key=lambda r: r["org"].name.lower())
        ctx = self.get_context_data(
            places=places,
            place_name=(request.GET.get("name") or "").strip()[:120] if len(places) > 1 else "",
            country_name=_country_name(places[0]["country"]) if places else "",
            raw_place=raw if places else "",
            answer=answer,
            rows=rows,
            include_country=include_country,
            error=error,
            search={
                "urls": {"places": boundary_urls()["places"]},
                "countries": iso.all_countries(),
            },
        )
        return _private(self.render_to_response(ctx, status=400 if error else 200))


def _country_name(iso3: str) -> str:
    return iso.country_name(iso3) or iso3


def _links_csv(results):
    import csv

    from django.http import HttpResponse

    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="geography-links.csv"'
    writer = csv.writer(response)
    writer.writerow(["organisation", "slug", "link", "expires", "contact_emails"])
    for row in results:
        org = row["org"]
        emails = "; ".join(c.email for c in org.contacts.all() if c.email)
        writer.writerow([org.name, org.slug, row["url"], row["link"].expires_at.date().isoformat(), emails])
    return response


__all__ = [
    "BulkAreaLinksView",
    "GeographyLink",
    "GeographyLinkPage",
    "LinkBoundaryViewportView",
    "LinkBoundaryLevelsView",
    "LinkBoundaryAreasView",
    "LinkBoundaryGeometryView",
    "LinkBoundaryPlacesView",
    "LinkBoundaryTreeView",
    "LinkBoundaryMatchView",
    "WhoWorksWhereView",
    "OrgAreasView",
    "CallAreaLinksView",
    "AreaAnswersView",
    "AreaAnswerFormView",
]


class _CallAnswersPage(SignedInPage):
    """A page about where the organisations answering a call said they could work.

    For whoever manages the call and for Dimagi staff; each organisation's grades only
    for a reader who may see them (`targeting.may_read`).
    """

    def _call(self, pk):
        call = _solicitation_or_404(self.da(), pk)
        caller = self.da().caller
        access.require(
            access.can_manage(caller, call) or geography.may_ask_many(caller),
            "Only the organisation that owns this call, platform support or Dimagi staff can see these answers.",
        )
        return call

    def _answers(self, call, request):
        """The answers to show: real ones, or the simulated ones when asked for or when there are no others."""
        caller = self.da().caller
        subs = [s for s in targeting.for_call(call) if targeting.may_read(caller, s.org)]
        real = [s for s in subs if not s.synthetic]
        if request.GET.get("synthetic") == "1" or not real:
            return [s for s in subs if s.synthetic], True
        return real, False


class AreaAnswersView(_CallAnswersPage):
    """Every organisation's answer to a call: places by need, organisations across, a grade in each cell."""

    template_name = "solicitations/area_answers.html"
    #: One organisation could work in a place, two, or three or more -> its colour on the map.
    COULD_WORK_COLOURS = ("#a7d7c5", "#4fae8f", "#0f766e")

    def get(self, request, pk):
        call = self._call(pk)
        subs, synthetic = self._answers(call, request)
        need = _need_for(call)
        table = targeting.answers_table(subs, need)
        for org in table["orgs"]:
            # The page says once that it is simulated, so a column need not say it again.
            org.column_name = org.name.replace("(simulated)", "").strip() if synthetic else org.name
        colours = self.COULD_WORK_COLOURS
        ready_layer = {
            "id": "ready",
            "visible": True,
            "opacity": 0.75,
            "line": 1,
            "line_colour": "#374151",
            "areas": [
                {
                    "geometry": r["geometry"],
                    "colour": colours[min(r["could_work"], len(colours)) - 1],
                    "name": r["name"],
                    "tip": f"{r['could_work']} organisation{'' if r['could_work'] == 1 else 's'} could work here",
                }
                for r in table["rows"]
                if r["geometry"]
            ],
        }
        picker = _area_picker(request, "answers", empty_text="")
        picker["layers"] = [{**need["picker_layer"], "visible": False}] if need else []
        picker["layers"].append(ready_layer)
        ctx = self.get_context_data(
            call=call,
            table=table,
            need=need,
            synthetic=synthetic,
            grades=targeting.vocabulary()["grades"],
            ready_legend=[
                {"colour": c, "label": f"{n} or more" if n == len(colours) else str(n)}
                for n, c in enumerate(colours, start=1)
            ],
            picker=picker,
            present_mode=is_present_mode(request),
        )
        return _private(self.render_to_response(ctx))


class AreaAnswerFormView(_CallAnswersPage):
    """The page an organisation fills in for a call, as it sees it, opened signed in. Nothing here can be saved.

    ``?org=<slug>`` shows it with that organisation's answer; without one it is empty.
    """

    template_name = "solicitations/targeting_link.html"

    def get(self, request, pk):
        from connect_labs.solicitations.targeting_models import ANY_PROGRAMME

        call = self._call(pk)
        now, org = None, None
        if request.GET.get("org"):
            org = _org_or_404(request.GET["org"])
            access.require(targeting.may_read(self.da().caller, org), "You can't see this organisation's grades.")
            subs, _ = self._answers(call, request)
            now = next((s for s in subs if s.org_id == org.pk), None)
        vocab = targeting.vocabulary()
        programme = now.programme if now else (request.GET.get("programme") or "").strip().lower()
        if programme not in {p["key"] for p in vocab["programmes"]}:
            programme = ANY_PROGRAMME
        initial = [row.area for row in now.areas.all()] if now else []
        ctx = self.get_context_data(
            preview=True,
            target_name=org.name if org else "The organisation's name",
            fixed_programme=True,
            programme=programme or "any",
            submitted_by_name=now.submitted_by_name if now else "",
            present_mode=is_present_mode(request),
            **_grading_context(
                call=call,
                now=now,
                initial=initial,
                vocab=vocab,
                programme_key=programme,
                picker=_area_picker(
                    request,
                    "geo",
                    initial=initial,
                    input_id="geo-areas-input",
                    empty_text="Nothing picked yet.",
                    country_first=True,
                ),
                need=_need_for(call),
            ),
        )
        return _private(self.render_to_response(ctx))


class TargetingMapView(SignedInPage):
    """Where organisations say they can work for a programme, graded, on one map (the shared AreaPicker).

    ``?orgs=a,b`` (slugs) or ``?solicitation=<id>`` (its respondents); ``programme`` (default every one);
    ``synthetic=1`` reads the simulated chain. Each area is painted its grade's colour; below the map,
    each organisation's areas and what changed since its previous submission. Only organisations the
    person may read appear (grades such as "unsafe" are sensitive).
    """

    template_name = "solicitations/targeting_map.html"
    MAX_ORGS = 40

    def get(self, request):
        from connect_labs.solicitations.targeting_models import ANY_PROGRAMME

        caller = self.da().caller
        vocab = targeting.vocabulary()
        grades = {g["key"]: g for g in vocab["grades"]}
        raw_programme = (request.GET.get("programme") or "").strip().lower()
        programme = None if not raw_programme else (ANY_PROGRAMME if raw_programme == "any" else raw_programme)
        synthetic = request.GET.get("synthetic") == "1"
        shown = set(request.GET.getlist("grade")) or set(grades)

        solicitation, orgs = None, None
        if request.GET.get("solicitation"):
            solicitation = _solicitation_or_404(self.da(), request.GET["solicitation"])
        else:
            slugs = [s.strip() for s in (request.GET.get("orgs") or "").split(",") if s.strip()][: self.MAX_ORGS]
            orgs = [_org_or_404(s) for s in slugs]
        subs = []
        if solicitation is not None or orgs:
            subs = [
                s
                for s in targeting.current_views(
                    orgs=orgs, programme=programme, solicitation=solicitation, synthetic=synthetic
                )
                if targeting.may_read(caller, s.org)
            ]
        if orgs and not subs and not any(targeting.may_read(caller, o) for o in orgs):
            access.require(
                False, "Only an organisation's members, platform support or Dimagi staff can see its grades."
            )

        areas, blocks, counts = [], [], {}
        for sub in subs:
            rows = []
            for row in sub.areas.all():
                grade = grades.get(row.grade, {})
                counts[row.grade] = counts.get(row.grade, 0) + 1
                rows.append({"row": row, "grade": grade})
                if row.grade in shown and row.area.get("geometry"):
                    areas.append({**row.area, "colour": grade.get("colour"), "name": f"{sub.org.name}: {row.name}"})
            rows.sort(key=lambda r: (r["grade"].get("rank", 99), r["row"].name))
            blocks.append(
                {
                    "sub": sub,
                    "programme_label": targeting.programme_label(sub.programme, vocab),
                    "rows": rows,
                    "changes": targeting.compare(sub.supersedes, sub) if sub.supersedes_id else None,
                    "previous": sub.supersedes,
                }
            )
        legend = [{**g, "count": counts.get(g["key"], 0), "shown": g["key"] in shown} for g in vocab["grades"]]
        ctx = self.get_context_data(
            vocab=vocab,
            legend=legend,
            blocks=blocks,
            solicitation=solicitation,
            orgs_param=request.GET.get("orgs", ""),
            programme=raw_programme,
            synthetic=synthetic,
            picker=_area_picker(request, "targeting", initial=areas, empty_text="No graded areas to show."),
        )
        return _private(self.render_to_response(ctx))
