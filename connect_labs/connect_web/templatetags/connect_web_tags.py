"""Template filters for Connect Web's pages."""

from __future__ import annotations

from datetime import time, timezone
from decimal import Decimal, InvalidOperation

from django import template
from django.utils.dateparse import parse_date, parse_datetime
from django.utils.html import format_html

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
