"""The surface Dimagi staff configure per opportunity or per person (surfaces.py, labs Settings ``connect_web``)."""

import pytest
from canopy_sdk.testing.built_once import built_once
from django.urls import reverse

from connect_labs.connect_web import mcp_tools, service, surfaces
from connect_labs.labs.access.scopes import Caller
from connect_labs.mcp.tool_registry import MCPToolError
from connect_labs.scope_config import service as config
from connect_labs.scope_config.models import ScopeConfig
from connect_labs.scope_config.namespaces import get_namespace
from connect_labs.scope_config.scopes import Scope

from . import fakes

pytestmark = pytest.mark.django_db

OPP = fakes.OPP_UUID
OPP_ID = str(fakes.opportunity()["id"])


@pytest.fixture
def mocked(monkeypatch):
    monkeypatch.setattr(
        service,
        "list_opportunities",
        lambda s: [{"opp": fakes.opportunity(), **service.summary_of(fakes.opportunity())}],
    )
    monkeypatch.setattr(service, "get_opportunity", lambda s, oid: fakes.opportunity())


@built_once
def acting(client, staff, pool_worker):
    client.force_login(staff)
    service.check_out(staff, pool_worker)
    return client


def _set(scope_type, key, surface):
    ScopeConfig.objects.update_or_create(
        scope_type=scope_type, scope_key=key, namespace=surfaces.NAMESPACE_KEY, defaults={"data": {"surface": surface}}
    )


def test_the_namespace_is_registered_for_opportunities_and_people():
    namespace = get_namespace("connect_web")
    assert namespace.layers == {"opportunity", "user"}
    assert namespace.schema["properties"]["surface"]["enum"] == list(surfaces.SURFACES)


def test_an_opportunitys_surface_draws_its_page_the_home_list_and_the_inbox(acting, mocked):
    _set("opportunity", OPP_ID, "aiki")
    page = acting.get(reverse("connect_web:opportunity", args=[OPP]))
    assert page.context["surface"] == "aiki"
    assert page.templates[0].name == "connect_web/aiki/opportunity.html"
    # No opportunity in the URL: the worker's first active opportunity with one decides.
    assert acting.get(reverse("connect_web:opportunities")).context["surface"] == "aiki"
    assert acting.get(reverse("connect_web:inbox")).context["surface"] == "aiki"
    # Nothing was remembered: it is configuration, not a session choice.
    assert surfaces.SESSION_KEY not in acting.session


def test_no_configuration_is_the_default(acting, mocked):
    assert acting.get(reverse("connect_web:opportunity", args=[OPP])).context["surface"] == "connect-default"


def test_a_persons_own_surface_wins_over_the_opportunitys(acting, mocked, staff):
    _set("opportunity", OPP_ID, "aiki")
    _set("user", staff.username, "connect-default")
    assert acting.get(reverse("connect_web:opportunity", args=[OPP])).context["surface"] == "connect-default"


def test_the_url_still_overrides_and_connect_default_can_be_pinned(acting, mocked):
    _set("opportunity", OPP_ID, "aiki")
    acting.get(reverse("connect_web:opportunities") + "?surface=connect-default")
    assert acting.session[surfaces.SESSION_KEY] == "connect-default"
    assert acting.get(reverse("connect_web:opportunity", args=[OPP])).context["surface"] == "connect-default"
    acting.get(reverse("connect_web:opportunities") + "?surface=default")  # forget the choice
    assert acting.get(reverse("connect_web:opportunity", args=[OPP])).context["surface"] == "aiki"


def test_a_stored_surface_that_no_longer_exists_is_ignored(acting, mocked):
    _set("opportunity", OPP_ID, "retired-surface")
    assert acting.get(reverse("connect_web:opportunity", args=[OPP])).context["surface"] == "connect-default"


def test_a_failed_read_draws_the_default(acting, monkeypatch):
    def boom(_session):
        raise RuntimeError("Connect is down")

    monkeypatch.setattr(service, "list_opportunities", boom)
    monkeypatch.setattr(service, "get_opportunity", lambda s, oid: boom(s))
    request = acting.get(reverse("connect_web:workers")).wsgi_request
    assert surfaces.configured_surface(request) is None


def test_only_dimagi_staff_may_change_it(outsider, staff):
    with pytest.raises(config.Forbidden, match="Only Dimagi staff"):
        config.update("connect_web", Scope.of("user", outsider.username), {"surface": "aiki"}, Caller(user=outsider))
    got = config.update("connect_web", Scope.of("user", staff.username), {"surface": "aiki"}, Caller(user=staff))
    assert got["value"] == {"surface": "aiki"}


def test_an_unknown_surface_is_refused(staff):
    with pytest.raises(config.Invalid):
        config.update("connect_web", Scope.of("user", staff.username), {"surface": "nope"}, Caller(user=staff))


def test_the_mcp_tool_sets_and_clears_an_opportunitys_surface(staff, monkeypatch):
    staff.is_staff = True
    staff.save()
    monkeypatch.setattr("connect_labs.mcp.tools.scope_config.require_connect_token", lambda user: "token")
    monkeypatch.setattr(config, "tree_for", lambda caller: {})
    got = mcp_tools.connect_web_surface_set(staff, "aiki", opportunity_id=int(OPP_ID))
    assert got["surface"] == "aiki" and got["own"] == {"surface": "aiki"}
    assert ScopeConfig.objects.get(scope_type="opportunity", scope_key=OPP_ID).changes.first().via == (
        "mcp:connect_web_surface_set"
    )
    cleared = mcp_tools.connect_web_surface_set(staff, "", opportunity_id=int(OPP_ID))
    assert cleared["surface"] == "connect-default" and cleared["own"] == {}


def test_the_mcp_tool_needs_exactly_one_target(staff):
    with pytest.raises(MCPToolError):
        mcp_tools.connect_web_surface_set(staff, "aiki")
    with pytest.raises(MCPToolError):
        mcp_tools.connect_web_surface_set(staff, "aiki", opportunity_id=1, username="x")


def test_settings_shows_the_surface_as_a_choice(client, staff):
    staff.is_staff = True
    staff.save()
    client.force_login(staff)
    body = client.get(f"/labs/settings/user/{staff.username}/").content.decode()
    assert 'data-testid="settings-fields-connect_web"' in body
    assert '<option value="aiki"' in body


def test_the_mcp_tool_refreshes_a_stale_org_tree_once_for_a_new_opportunity(staff, monkeypatch):
    # labs keeps a person's org tree for an hour; a just-created opportunity is refused until it is re-read.
    calls, refreshed = [], []

    def update(namespace, scope, patch, caller, **kw):
        calls.append(scope)
        if not refreshed:
            raise config.Forbidden("opportunity 2556 is not accessible to your account")
        return {"scope": {"type": scope.type, "key": scope.key}, "value": patch, "data": patch, "version": 1}

    monkeypatch.setattr(config, "update", update)
    monkeypatch.setattr("connect_labs.mcp.tools.scope_config.require_connect_token", lambda user: "token")
    monkeypatch.setattr(mcp_tools, "_refresh_org_data", lambda user: refreshed.append(user))
    got = mcp_tools.connect_web_surface_set(staff, "aiki", opportunity_id=2556)
    assert got["surface"] == "aiki" and len(calls) == 2 and refreshed == [staff]


def test_a_refusal_after_the_refresh_is_still_a_refusal(staff, monkeypatch):
    def update(*args, **kw):
        raise config.Forbidden("not yours")

    monkeypatch.setattr(config, "update", update)
    monkeypatch.setattr("connect_labs.mcp.tools.scope_config.require_connect_token", lambda user: "token")
    monkeypatch.setattr(mcp_tools, "_refresh_org_data", lambda user: None)
    with pytest.raises(MCPToolError) as exc:
        mcp_tools.connect_web_surface_set(staff, "aiki", opportunity_id=2556)
    assert exc.value.code == "PERMISSION_DENIED"
