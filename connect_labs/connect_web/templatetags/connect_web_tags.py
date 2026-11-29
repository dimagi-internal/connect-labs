"""Template filters for Connect Web's pages."""

from __future__ import annotations

from datetime import time, timezone

from django import template
from django.utils.dateparse import parse_date, parse_datetime

register = template.Library()


@register.filter
def when(value) -> str:
    """Connect's ISO timestamps as a person reads them: "29 Nov 2026, 00:06 UTC", or "1 Nov 2026"
    for a date (or a midnight, as Connect stamps a payment). Anything unparseable is shown as is."""
    if not value:
        return ""
    text = str(value)
    moment = parse_datetime(text)
    if moment is None:
        day = parse_date(text)
        return f"{day.day} {day:%b %Y}" if day else text
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc)
    if moment.time() == time(0, 0):
        return f"{moment.day} {moment:%b %Y}"
    suffix = " UTC" if moment.tzinfo is not None else ""
    return f"{moment.day} {moment:%b %Y}, {moment:%H:%M}{suffix}"
