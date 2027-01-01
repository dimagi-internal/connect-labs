from canopy_sdk.django import views as canopy_site_views
from canopy_sdk.django.views import jwt_bearer_view
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path, re_path
from django.views import defaults as default_views
from django.views.generic import RedirectView, TemplateView
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView
from oauth2_provider.views import TokenView

from connect_labs.hqdata.web.legacy import hq_legacy_redirect
from connect_labs.labs.indicators import legacy as indicators_legacy
from connect_labs.mcp.admin_views import create_token_browser
from connect_labs.mcp.oauth import MCPAuthorizationView
from connect_labs.mcp.oauth import register_client as mcp_register_client
from connect_labs.messaging.canopy_bridge import webhook as canopy_bridge_webhook
from connect_labs.ops import views as ops_views

from . import views

urlpatterns = [
    # MCP token creation — registered here at the path Django sees after Starlette's
    # Mount("/mcp/admin", ...) strips the prefix, i.e. /create-token/ → this view.
    path("create-token/", create_token_browser, name="mcp_admin_create_token"),
    # Labs no longer serves the marketing site: it lives in its own repo
    # (dimagi-internal/connect-marketing). The root sends you into the labs app,
    # and because LabsOverviewView is login-gated an anonymous visitor is bounced
    # on to LOGIN_URL (/labs/login/) with ?next= set.
    path("", RedirectView.as_view(url="/labs/overview/", query_string=True), name="root"),
    # The ACE Web SPA is served by a separate nginx container; the ALB only
    # routes `/ace/*` to it. A bare `/ace` would fall through here and 404 —
    # catch it and redirect to the slash variant so typed URLs work.
    path("ace", RedirectView.as_view(url="/ace/", permanent=True), name="ace_slash_redirect"),
    path("about/", TemplateView.as_view(template_name="pages/about.html"), name="about"),
    path("health/", views.health_check, name="health_check"),
    path("robots.txt", views.robots_txt, name="robots_txt"),
    path("favicon.ico", views.favicon_ico, name="favicon_ico"),
    path(".well-known/assetlinks.json", views.assetlinks_json, name="assetlinks_json"),
    # canopy's "Fill from the site" reads labs' signed site document here (the canopy
    # SDK's view, canopy_sdk.site.WELL_KNOWN_PATH); it is also at /labs/canopy/site.json.
    path(".well-known/canopy-site.json", canopy_site_views.site_document, name="canopy_site_well_known"),
    # MCP dynamic client registration (RFC 7591): the one endpoint the standard
    # MCP sign-in needs that django-oauth-toolkit does not ship. Listed before the
    # "o/" include so it is matched first.
    path("o/register/", mcp_register_client, name="mcp_oauth_register"),
    # The consent screen, with the MCP-client rules (forced consent, S256 PKCE).
    # Non-MCP applications get the toolkit's behaviour unchanged.
    path("o/authorize/", MCPAuthorizationView.as_view(), name="mcp_oauth_authorize"),
    # The token endpoint, plus the jwt-bearer grant canopy redeems a visitor's
    # ID-JAG with (the canopy SDK; tokens it issues live in its own table, never
    # the toolkit's). Every other grant type goes to the toolkit's own view,
    # unchanged.
    path("o/token/", jwt_bearer_view(TokenView.as_view()), name="mcp_oauth_token"),
    path("o/", include("oauth2_provider.urls", namespace="oauth2_provider")),
    # Labs apps
    path("solicitations/", include("connect_labs.solicitations.urls", namespace="solicitations")),
    path("communications/", include("connect_labs.communications.urls", namespace="communications")),
    # PersonalID calls these as labs' message server: key, delivery, consent, callback (messaging/).
    path("messaging/personalid/", include("connect_labs.messaging.personalid_urls", namespace="messaging_personalid")),
    # Where canopy pushes an agent's reply (S5); the path is a setting so it can be registered in canopy as is.
    path(
        settings.CANOPY_MESSAGING_REPLY_WEBHOOK_PATH.lstrip("/"),
        canopy_bridge_webhook.replies,
        name="canopy_bridge_replies",
    ),
    # The workers surface of labs' canopy host site: its worker tools and staff brief pages
    # (messaging/canopy_bridge). The MCP answers 404 until the bridge is on.
    path("messaging/canopy/", include("connect_labs.messaging.canopy_bridge.urls", namespace="canopy_bridge")),
    path("funder/", include("connect_labs.funder_dashboard.urls", namespace="funder_dashboard")),
    path("tasks/", include("connect_labs.tasks.urls", namespace="tasks")),
    path("audit/", include("connect_labs.audit.urls", namespace="audit")),
    path("microplans/", include("connect_labs.microplans.urls", namespace="microplans")),
    path("wa-revisit/", include("connect_labs.mopup.urls", namespace="mopup")),
    # Back-compat: this app was mounted at /mopup/ before its user-facing rename
    # to "WA Revisit" (the app/URL-namespace internals still say "mopup" --
    # only the path prefix and displayed text changed). Same pattern as the
    # rooftop-surveys -> microplans redirect below.
    path(
        "mopup/<path:subpath>",
        RedirectView.as_view(url="/wa-revisit/%(subpath)s", query_string=True, permanent=False),
        name="mopup_legacy_redirect",
    ),
    # Back-compat: the app was first shipped at /rooftop-surveys/ (a deployed opp may
    # reference it). Redirect the old prefix to the renamed /microplans/.
    path(
        "rooftop-surveys/<path:subpath>",
        RedirectView.as_view(url="/microplans/%(subpath)s", query_string=True, permanent=False),
        name="rooftop_surveys_legacy_redirect",
    ),
    path("mcp/", include("connect_labs.mcp.urls", namespace="mcp")),
    # Other systems framing labs: token endpoint, session start, the frame (embed/).
    path("embed/", include("connect_labs.embed.urls", namespace="embed")),
    # A live stand-in for another system embedding labs, to read and copy (embed_example/).
    path("embed-example/", include("connect_labs.embed_example.urls", namespace="embed_example")),
    path("labs/audit-trail/", include("connect_labs.audit_trail.urls", namespace="audit_trail")),
    path("labs/pulse/", include("connect_labs.pulse.urls", namespace="pulse")),
    path("labs/marketplace/", include("connect_labs.marketplace.urls", namespace="marketplace")),
    path("labs/admin/", include("connect_labs.labs.admin.urls", namespace="labs_admin")),
    path("labs/indicators/", include("connect_labs.labs.indicators.urls", namespace="indicators")),
    # The explorer was /labs/targeting/ until 13 Nov 2026; malaria PMC, retired the same day, lands on Market size.
    path("labs/targeting/pmc/", RedirectView.as_view(pattern_name="cea:market", permanent=False)),
    re_path(r"^labs/targeting/(?P<rest>.*)$", indicators_legacy.moved),
    path("labs/cea/", include("connect_labs.effectiveness.urls", namespace="cea")),
    path("labs/benchmarks/", include("connect_labs.benchmarks.urls", namespace="benchmarks")),
    path("labs/audit-reviews/", include("connect_labs.audit_reviews.urls", namespace="audit_reviews")),
    path("labs/data/", include("connect_labs.labsdata.urls", namespace="labsdata")),
    # Saved layered maps on the shared area picker (map_views/, docs/map-views.md).
    path("labs/maps/", include("connect_labs.map_views.urls", namespace="map_views")),
    # The Inbox: conversations with Connect Workers over PersonalID messaging (messaging/).
    path("labs/messaging/", include("connect_labs.messaging.urls", namespace="messaging")),
    path("labs/workers/", include("connect_labs.workers.urls", namespace="workers")),
    path("connect-web/", include("connect_labs.connect_web.urls", namespace="connect_web")),
    # The SQL explorer became the Data page (labsdata); keep its old address working.
    path("labs/explorer/", RedirectView.as_view(url="/labs/data/", query_string=True, permanent=False)),
    path("labs/", include("connect_labs.labs.urls", namespace="labs")),
    path("ai/", include("connect_labs.ai.urls", namespace="ai")),
    path("commcare/", include("connect_labs.hqdata.web.urls", namespace="hq")),
    # The pages lived at /hq/ before they moved to /commcare/: everything on the old address redirects
    # (bookmarks, links already sent).
    re_path(r"^hq/(?P<rest>.*)$", hq_legacy_redirect),
    path("supply/", include("connect_labs.supply_chain.urls", namespace="supply_chain")),
] + static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

# Django Admin (conditionally include if admin app is installed)
if "django.contrib.admin" in settings.INSTALLED_APPS:
    urlpatterns.insert(0, path(settings.ADMIN_URL, admin.site.urls))

# API URLS
urlpatterns += [
    # Synthetic-opportunity export API — must precede the "api/" router include
    # below, since include() does not backtrack to later patterns on a miss.
    path("api/export/", include("connect_labs.labs.export_api.urls")),
    # Weekly usage per product area (.canopy/product-areas.yaml), counts only: canopy's pull.
    path("api/analytics/area-usage", ops_views.area_usage_view, name="area_usage"),
    # API base url
    path("api/", include("config.api_router")),
    path("api/schema/", SpectacularAPIView.as_view(), name="api-schema"),
    path(
        "api/docs/",
        SpectacularSwaggerView.as_view(url_name="api-schema"),
        name="api-docs",
    ),
]

if settings.DEBUG:
    # This allows the error pages to be debugged during development, just visit
    # these url in browser to see how these error pages look like.
    urlpatterns += [
        path(
            "400/",
            default_views.bad_request,
            kwargs={"exception": Exception("Bad Request!")},
        ),
        path(
            "403/",
            default_views.permission_denied,
            kwargs={"exception": Exception("Permission Denied")},
        ),
        path(
            "404/",
            default_views.page_not_found,
            kwargs={"exception": Exception("Page not Found")},
        ),
        path("500/", default_views.server_error),
    ]
    if "debug_toolbar" in settings.INSTALLED_APPS:
        import debug_toolbar

        urlpatterns = [path("__debug__/", include(debug_toolbar.urls))] + urlpatterns
