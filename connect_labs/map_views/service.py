"""Map views: who may see and change one, and saving one (the page and the MCP atoms both come here)."""

from __future__ import annotations

import re

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.urls import reverse

from connect_labs.utils.dimagi_user import is_dimagi_staff

from . import layers as layers_mod
from . import stored
from .models import VISIBILITIES, VISIBILITY_PRIVATE, MapView

SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{1,79}$")


def may_view(user, view: MapView) -> bool:
    """Signed in; a private view only its owner and Dimagi staff. Internal layers are filtered per reader after."""
    if user is None or not getattr(user, "is_authenticated", False):
        return False
    if view.visibility == VISIBILITY_PRIVATE:
        return view.owner_id == user.pk or is_dimagi_staff(user)
    return True


def may_edit(user, view: MapView) -> bool:
    return bool(user and getattr(user, "is_authenticated", False)) and (
        view.owner_id == user.pk or is_dimagi_staff(user)
    )


def get(user, slug: str) -> MapView:
    view = MapView.objects.filter(slug=slug).first()
    if view is None or not may_view(user, view):
        raise MapView.DoesNotExist(f"No map view {slug}")
    return view


def visible_to(user):
    return [v for v in MapView.objects.all() if may_view(user, v)]


def url(view: MapView, **query) -> str:
    from urllib.parse import urlencode

    base = (getattr(settings, "LABS_PUBLIC_URL", "") or "").rstrip("/")
    path = reverse("map_views:view", args=[view.slug])
    return f"{base}{path}" + (f"?{urlencode(query)}" if query else "")


@transaction.atomic
def save(
    user,
    slug: str,
    *,
    title: str | None = None,
    country: str | None = None,
    description: str | None = None,
    visibility: str | None = None,
    layers=None,
    merge: bool = False,
    remove_layers=(),
) -> tuple[MapView, bool]:
    """Create a map view, or change one the caller may edit. `merge` replaces layers by id and appends new ones."""
    if not user or not getattr(user, "is_authenticated", False):
        raise PermissionDenied("Sign in to save a map view.")
    if not isinstance(slug, str) or not SLUG.match(slug):
        raise ValidationError({"slug": "lower-case letters, digits and hyphens, 2-80 characters"})
    view = MapView.objects.select_for_update().filter(slug=slug).first()
    created = view is None
    if created:
        if not title:
            raise ValidationError({"title": "a new map view needs a title"})
        view = MapView(slug=slug, owner=user)
    elif not may_edit(user, view):
        raise PermissionDenied("Only this map view's owner or Dimagi staff can change it.")
    if title is not None:
        view.title = str(title).strip()[:200]
    if description is not None:
        view.description = str(description).strip()[:4000]
    if country is not None:
        country = str(country).strip().upper()
        if country and not re.match(r"^[A-Z]{3}$", country):
            raise ValidationError({"country": "an ISO alpha-3 code, e.g. SOM"})
        view.country = country
    if visibility is not None:
        if visibility not in dict(VISIBILITIES):
            raise ValidationError({"visibility": f"one of {', '.join(dict(VISIBILITIES))}"})
        view.visibility = visibility
    if layers is not None or remove_layers:
        new = layers_mod.clean_layers(layers or [])
        if merge:
            clean = layers_mod.merge_layers(view.layers or [], new, remove_layers)
        else:
            base = new if layers is not None else (view.layers or [])
            clean = [layer for layer in base if layer["id"] not in set(remove_layers)]
        if len(clean) > layers_mod.MAX_LAYERS:
            raise ValidationError({"layers": f"a map view has at most {layers_mod.MAX_LAYERS} layers"})
        view.layers = clean
    view.updated_by = user
    view.save()
    return view, created


def describe(view: MapView, user, *, geometry: bool = False) -> dict:
    """A view as an MCP result: its layers as saved, with internal ones withheld from a reader who may not see them.

    A layer that names stored indicators carries the figures it would draw now.
    """
    caller = _caller(user)
    out_layers = []
    for layer in view.layers or []:
        if not layers_mod.may_see_layer(layer, caller, user):
            out_layers.append(
                {"id": layer["id"], "kind": layer["kind"], "title": layer["title"], "internal": True, "withheld": True}
            )
            continue
        out_layers.append(stored.with_stored(layer) if geometry else layers_mod.summary(layer))
    return {
        "slug": view.slug,
        "title": view.title,
        "description": view.description,
        "country": view.country,
        "visibility": view.visibility,
        "owner": getattr(view.owner, "username", None),
        "updated_at": view.updated_at.isoformat() if view.updated_at else None,
        "may_edit": may_edit(user, view),
        "layers": out_layers,
        "url": url(view),
        "print_url": url(view, present=1),
    }


def need_layer(ref: str) -> dict | None:
    """The need layer a call names (``"<map slug>:<layer id>"``), drawn and ranked, for the call's own pages.

    Only a choropleth of admin areas that is neither internal nor on a private map: an organisation
    answering a call sees it without a login. None when the reference is blank or no longer fits.
    """
    slug, _, layer_id = (ref or "").partition(":")
    view = MapView.objects.filter(slug=slug).exclude(visibility=VISIBILITY_PRIVATE).first() if layer_id else None
    layer = next((la for la in (view.layers or []) if la.get("id") == layer_id), None) if view else None
    if not layer or layer.get("kind") != "areas" or layer.get("style") != "choropleth" or layer.get("internal"):
        return None
    layer = stored.with_stored(layer)
    drawn = layers_mod._render_areas(layer)
    ranked = layers_mod.ranking(layer)
    return {
        "title": layer["title"],
        "source": drawn["source"],
        "provenance": layer["provenance"],
        "provenance_label": layers_mod.PROVENANCES[layer["provenance"]],
        "legend": drawn["legend"],
        "ranking": ranked,
        "by_key": {r["key"]: r for r in ranked["rows"]},
        "countries": sorted({a["country"] for a in layer["areas"] if a.get("country")}),
        "url": f"{reverse('map_views:view', args=[view.slug])}?layers={layer_id}",
        "picker_layer": {
            "id": "need",
            "visible": True,
            "opacity": layer.get("opacity", drawn["opacity_default"]),
            "line": layer.get("line"),
            "line_colour": layer.get("line_colour"),
            "areas": drawn["areas"],
        },
    }


def _caller(user):
    from connect_labs.solicitations.access import caller_for

    return caller_for(user)
