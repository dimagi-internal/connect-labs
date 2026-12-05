"""The Aiki surface's words (``connect_web/aiki_strings.py``) in its templates.

    {% load aiki_tags %}
    {% ak "hero.start" %}                       a line in the request's language
    {% ak "next.start_for" n=3 name=f.name %}   with its {placeholders} filled (values escaped)
    {% akn "hero.days_left" day.days_remaining %}   a count: "1 day left" / "4 days left"
    {% ak_date some_date "long" %}              a date in words ("long" | "day" | "short")
    {% ak_lang %}                               the language code, for <html lang>
    {% ak_other_language as other %}            the switch: other.code / .label / .url / .aria

The language is `aiki_strings.language_for(request)`; a template without a request speaks English.
"""

from __future__ import annotations

from datetime import date, datetime

from django import template
from django.utils.dateparse import parse_date, parse_datetime

from connect_labs.connect_web import aiki_strings

register = template.Library()


def _lang(context) -> str:
    return aiki_strings.language_for(context.get("request"))


@register.simple_tag(takes_context=True)
def ak(context, key: str, **values):
    return aiki_strings.html(_lang(context), key, **values)


@register.simple_tag(takes_context=True)
def akn(context, key: str, count, **values):
    try:
        n = int(count)
    except (TypeError, ValueError):
        n = 0
    values.setdefault("n", count)
    return aiki_strings.html(_lang(context), key, n, **values)


def _day(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "")
    moment = parse_datetime(text)
    return moment.date() if moment else parse_date(text[:10])


@register.simple_tag(takes_context=True)
def ak_date(context, value, form: str = "long") -> str:
    if not value:
        return ""
    day = _day(value)
    return aiki_strings.written_date(day, _lang(context), form) if day else str(value)


@register.simple_tag(takes_context=True)
def ak_lang(context) -> str:
    return _lang(context)


@register.simple_tag(takes_context=True)
def ak_other_language(context) -> dict:
    """The language switch: the other language, named in itself, and this page with ``?lang=``."""
    request = context.get("request")
    current = _lang(context)
    code = next(c for c in aiki_strings.LANGUAGES if c != current)
    label = aiki_strings.LANGUAGES[code]
    url = "?lang=" + code
    if request is not None:
        query = request.GET.copy()
        query[aiki_strings.PARAM] = code
        url = f"{request.path}?{query.urlencode()}"
    return {
        "code": code,
        "label": label,
        "url": url,
        "aria": aiki_strings.text(current, "lang.switch", language=label),
    }
