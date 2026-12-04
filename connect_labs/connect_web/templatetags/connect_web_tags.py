"""Template filters for Connect Web's pages."""

from __future__ import annotations

import json
from datetime import time, timezone
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path

from django import template
from django.utils.dateparse import parse_date, parse_datetime
from django.utils.html import format_html
from django.utils.safestring import mark_safe

register = template.Library()


@register.filter
def money(value, currency="") -> str:
    """An amount as the cards show money: "NGN 10,500", or "NGN 12.50" when it has a fraction.

    Takes Connect's numbers, decimals or numeric strings; "" for nothing, and anything that isn't
    a number is shown as is after the currency."""
    if value is None or value == "":
        return ""
    code = str(currency or "").strip()
    try:
        amount = Decimal(str(value).replace(",", "").strip())
    except InvalidOperation:
        amount = None
    if amount is None or not amount.is_finite():
        text = str(value)
    elif amount == amount.to_integral_value():
        text = f"{amount:,.0f}"
    else:
        text = f"{amount:,.2f}"
    return f"{code} {text}" if code else text


@register.filter
def when(value) -> str:
    """Connect's ISO timestamps as a person reads them: "29 Nov 2026, 00:06 UTC", or "1 Nov 2026"
    for a date (or a midnight, as Connect stamps a payment). Anything unparseable is shown as is.

    A zoned time is a ``<time data-cw-local>`` whose text base.html rewrites into the reader's own
    time zone and locale; the UTC text is what shows without JavaScript."""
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
    if moment.tzinfo is None:
        return f"{moment.day} {moment:%b %Y}, {moment:%H:%M}"
    return format_html(
        '<time datetime="{}" data-cw-local>{}</time>',
        moment.isoformat(),
        f"{moment.day} {moment:%b %Y}, {moment:%H:%M} UTC",
    )


# -- The Android surface (templates/connect_web/connect-default/) -------------------------------------

_ICONS_PATH = Path(__file__).resolve().parents[2] / "static" / "connect_web" / "connect-default" / "icons.json"


@lru_cache(maxsize=1)
def _android_icons() -> dict:
    """commcare-android's vector drawables as SVG (static/connect_web/connect-default/icons.json)."""
    return json.loads(_ICONS_PATH.read_text())


@register.simple_tag
def cwa_icon(name: str, size: int = 24, color: str = "", label: str = ""):
    """One of the Android app's icons, inline. ``label`` names it for a screen reader; without
    one it is decorative. Unknown names render nothing (an icon is never worth an error page)."""
    icon = _android_icons().get(name)
    if not icon:
        return ""
    style = f"color:{color}" if color else ""
    aria = format_html('role="img" aria-label="{}"', label) if label else mark_safe('aria-hidden="true"')
    return format_html(
        '<svg class="cwa-icon" viewBox="{}" width="{}" height="{}" style="{}" {} focusable="false">{}</svg>',
        icon["viewBox"],
        size,
        size,
        style,
        aria,
        mark_safe(icon["body"]),  # our own file, converted from the app's drawables
    )


@register.filter
def short_date(value) -> str:
    """A date as the Android app shows it (DateFormat.SHORT, en-US): "4/27/27"."""
    if not value:
        return ""
    text = str(value)
    moment = parse_datetime(text)
    day = moment.date() if moment else parse_date(text[:10])
    if day is None:
        return text
    return f"{day.month}/{day.day}/{day:%y}"


@register.filter
def long_date(value) -> str:
    """A date as the app's payment list shows it (DateFormat.LONG, en-US): "December 4, 2026"."""
    if not value:
        return ""
    text = str(value)
    moment = parse_datetime(text)
    day = moment.date() if moment else parse_date(text[:10])
    return f"{day:%B} {day.day}, {day.year}" if day else text


@register.filter
def app_money(value, currency="") -> str:
    """An amount as the app shows it (ConnectJobRecord.getMoneyString): "9000 NGN"."""
    if value is None or value == "":
        return ""
    try:
        amount = Decimal(str(value).replace(",", "").strip())
    except InvalidOperation:
        return str(value)
    if not amount.is_finite():
        return str(value)
    text = f"{amount:.0f}" if amount == amount.to_integral_value() else f"{amount:.2f}"
    code = str(currency or "").strip()
    return f"{text} {code}" if code else text


@register.filter
def initial(value) -> str:
    text = str(value or "").strip()
    return text[:1].upper()
