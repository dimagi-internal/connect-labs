"""A saved, named, layered map: drawn read-only on labs' one area picker (docs/map-views.md)."""

from __future__ import annotations

from django.conf import settings
from django.db import models

VISIBILITY_SIGNED_IN = "signed_in"
VISIBILITY_PRIVATE = "private"
VISIBILITIES = [
    (VISIBILITY_SIGNED_IN, "Anyone signed in to labs"),
    (VISIBILITY_PRIVATE, "Its owner and Dimagi staff"),
]


class MapView(models.Model):
    """One map: a title, a country and its layers (`layers.py` says what a layer may be).

    A layer's own data (an area's category or value, a count) is stored inline as it was
    given; layers that read live labs data (targeting, microplans) store only what to read.
    Internal layers are filtered out per reader at render time, never at save time.
    """

    slug = models.SlugField(max_length=80, unique=True)
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True, default="")
    country = models.CharField(max_length=3, blank=True, default="")
    layers = models.JSONField(default=list, blank=True)
    visibility = models.CharField(max_length=16, choices=VISIBILITIES, default=VISIBILITY_SIGNED_IN)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["title"]

    def __str__(self) -> str:
        return self.title
