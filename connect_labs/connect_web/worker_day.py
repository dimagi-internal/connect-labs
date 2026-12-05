"""The worker's day, read from the same Connect data the pages already fetch: the Aiki surface's numbers.

Pure functions over `service.opportunity_detail` / `service.list_opportunities` output (no calls,
no state), so the Aiki pages (templates/connect_web/aiki/) can say who to visit next, how each
visit went and what the worker has earned, in plain words:

* `families`: a worker's visits grouped by the family (beneficiary) they were for, with the
  family's last visit and the visit that comes next;
* `earnings`: earned, paid, waiting to be confirmed and still owed, each payment and a per-visit
  ledger;
* `pay_rules`: "how pay works", from the opportunity's payment units;
* `pick_focus`: which claimed opportunity the Today screen is about.

**Families.** Connect's delivery ``entity_id`` is the id the deliver app's form computes for the
beneficiary, not the CommCare case id (checked read-only on prod, opportunity 2547, 2026-12-04:
the registration's entity is ``Aminu8031040130`` and its follow-ups
``Aminu8031040130-1-<uuid>`` / ``Aminu8031040130-Additional-<uuid>``, while the Home Visits case
list's case ids are plain uuids). So a family is the entity id up to its first ``-``, and a visit
cannot deep-link the player to its case (the pages open the deliver app instead). Entities without
that shape fall back to the entity name before " – Visit".
"""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from django.utils import timezone

from . import aiki_strings

#: How each Connect visit status reads to a worker (in English; `state_label` for the worker's
#: language, keys ``state.<status>`` in aiki_strings.py), and its chip tone (ok / wait / bad).
STATES = {
    "approved": ("Approved", "ok"),
    "pending": ("Waiting for review", "wait"),
    "rejected": ("Needs fixing", "bad"),
    "over_limit": ("Over the limit", "bad"),
    "duplicate": ("Duplicate", "bad"),
}
_NAME_SPLIT = re.compile(r"\s+[–—-]\s+")
_VISIT_NO = re.compile(r"\bvisit\s*(\d+)\b", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Small readers
# ---------------------------------------------------------------------------


def _decimal(value) -> Decimal:
    try:
        return Decimal(str(value if value not in (None, "") else 0))
    except (InvalidOperation, ValueError):
        return Decimal(0)


def money(amount, currency: str | None = "") -> str:
    """``NGN 9,000`` / ``USD 2.50``: the currency first (as a worker says it), thousands grouped,
    no ``.00``."""
    value = _decimal(amount)
    text = f"{value:,.0f}" if value == value.to_integral_value() else f"{value:,.2f}"
    return f"{currency} {text}".strip() if currency else text


def _moment(value) -> datetime | date | None:
    text = str(value or "")
    if not text:
        return None
    try:
        if "T" in text:
            moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
            return timezone.localtime(moment) if timezone.is_aware(moment) else moment
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def local_date(value) -> date | None:
    moment = _moment(value)
    return moment.date() if isinstance(moment, datetime) else moment


def relative_day(value, today: date | None = None, lang: str = aiki_strings.DEFAULT) -> str:
    """``today`` / ``yesterday`` / ``3 days ago`` / ``on 4 Nov`` (a week or more back), in `lang`."""
    day = local_date(value)
    if day is None:
        return ""
    today = today or timezone.localdate()
    days = (today - day).days
    if days <= 0:
        return aiki_strings.text(lang, "day.today")
    if days == 1:
        return aiki_strings.text(lang, "day.yesterday")
    if days < 7:
        return aiki_strings.text(lang, "day.days_ago", n=days)
    if lang == aiki_strings.DEFAULT:
        return f"on {day.day} {day:%b}"
    return aiki_strings.text(lang, "day.on", day=day.day, month=aiki_strings.MONTHS[lang][day.month - 1])


def state_label(state: str, lang: str = aiki_strings.DEFAULT) -> str:
    """A visit status in the worker's words (an unknown one as Connect names it)."""
    if state in STATES:
        return aiki_strings.text(lang, f"state.{state}")
    return state.replace("_", " ").capitalize()


def state_of(delivery: dict) -> str:
    return str(delivery.get("status") or "pending").lower()


def reason_of(delivery: dict) -> str:
    """Why a visit has its status: Connect's reason, else its flags' descriptions."""
    if delivery.get("reason"):
        return str(delivery["reason"])
    flags = delivery.get("flags") or {}
    if isinstance(flags, dict):
        return ", ".join(str(reason or slug) for slug, reason in flags.items())
    return ", ".join(str(f) for f in flags)


def unit_for(delivery: dict, units: list[dict]) -> dict | None:
    """The payment unit a visit counts towards (the same matching as views._delivery_unit_key:
    ``deliver_unit_slug_id`` → ``payment_unit_id``, else ``deliver_unit_slug`` → ``id``, else the name)."""
    for unit in units:
        if delivery.get("deliver_unit_slug_id") and str(delivery["deliver_unit_slug_id"]) == str(
            unit.get("payment_unit_id")
        ):
            return unit
        if delivery.get("deliver_unit_slug") is not None and str(delivery["deliver_unit_slug"]) == str(unit.get("id")):
            return unit
        if delivery.get("deliver_unit_name") and delivery.get("deliver_unit_name") == unit.get("name"):
            return unit
    return None


def family_key(delivery: dict) -> str:
    entity = str(delivery.get("entity_id") or "").strip()
    if entity:
        return entity.split("-", 1)[0]
    return family_name(delivery).lower()


def family_name(delivery: dict, lang: str = aiki_strings.DEFAULT) -> str:
    name = str(delivery.get("entity_name") or "").strip()
    return _NAME_SPLIT.split(name, maxsplit=1)[0] if name else aiki_strings.text(lang, "visit.unnamed")


def visit_number(delivery: dict) -> int | None:
    match = _VISIT_NO.search(str(delivery.get("entity_name") or ""))
    return int(match.group(1)) if match else None


def ring_dash(done: int, total: int | None, radius: float) -> float:
    """The filled length of an SVG progress ring of `radius` (stroke-dasharray)."""
    if not total:
        return 0.0
    return round(2 * 3.14159265 * radius * min(1.0, max(0, done) / total), 2)


# ---------------------------------------------------------------------------
# Families
# ---------------------------------------------------------------------------


def visit_row(
    delivery: dict, units: list[dict], currency: str = "", today: date | None = None, lang: str = aiki_strings.DEFAULT
) -> dict:
    state = state_of(delivery)
    tone = STATES.get(state, ("", "wait"))[1]
    label = state_label(state, lang)
    unit = unit_for(delivery, units) or {}
    number = visit_number(delivery)
    unit_name = unit.get("name") or delivery.get("deliver_unit_name") or aiki_strings.text(lang, "visit.default")
    return {
        "id": delivery.get("id"),
        "name": str(delivery.get("entity_name") or family_name(delivery, lang)),
        "title": aiki_strings.text(lang, "visit.numbered", n=number) if number else unit_name,
        "unit": unit_name,
        "date": delivery.get("visit_date"),
        "when": relative_day(delivery.get("visit_date"), today, lang),
        "state": state,
        "state_label": label,
        "tone": tone,
        "reason": reason_of(delivery),
        "amount": unit.get("amount"),
        "amount_text": money(unit["amount"], currency) if unit.get("amount") not in (None, "") else "",
    }


def families(
    deliveries: list[dict],
    units: list[dict],
    currency: str = "",
    today: date | None = None,
    lang: str = aiki_strings.DEFAULT,
) -> list[dict]:
    """The worker's families, the one waiting longest for a visit first.

    Each: ``name``, ``visits`` (newest first, as `visit_row`), ``last_when``, ``next_label``
    ("Visit 4 next"), and counts ``approved`` / ``waiting`` / ``needs_fix``.
    """
    today = today or timezone.localdate()
    grouped: dict[str, list[dict]] = {}
    for d in deliveries:
        if isinstance(d, dict):
            grouped.setdefault(family_key(d), []).append(d)
    out = []
    for key, rows in grouped.items():
        rows = sorted(rows, key=lambda d: str(d.get("visit_date") or ""), reverse=True)
        visits = [visit_row(d, units, currency, today, lang) for d in rows]
        # A registration (no "Visit n" in its name) names the family best; else the newest visit's name.
        registration = next((d for d in rows if visit_number(d) is None), None)
        name = family_name(registration or rows[0], lang)
        done = [visit_number(d) for d in rows if state_of(d) not in ("rejected", "duplicate")]
        next_n = max((n for n in done if n), default=0) + 1
        last = rows[0].get("visit_date")
        out.append(
            {
                "key": key,
                "name": name,
                "initial": name[:1].upper(),
                "visits": visits,
                "last_date": last,
                "last_when": relative_day(last, today, lang),
                "visited_today": local_date(last) == today,
                "next_number": next_n,
                "next_label": aiki_strings.text(lang, "visit.next", n=next_n),
                "approved": sum(1 for v in visits if v["state"] == "approved"),
                "waiting": sum(1 for v in visits if v["tone"] == "wait"),
                "needs_fix": sum(1 for v in visits if v["tone"] == "bad"),
            }
        )
    # Longest since the last visit first; a family seen today goes to the end of the day's list.
    out.sort(key=lambda f: (str(f["last_date"] or ""), f["name"]))
    return out


def visit_counts(deliveries: list[dict]) -> dict:
    counts = {"approved": 0, "waiting": 0, "needs_fix": 0}
    for d in deliveries:
        tone = STATES.get(state_of(d), ("", "wait"))[1]
        counts["approved" if tone == "ok" else "waiting" if tone == "wait" else "needs_fix"] += 1
    return counts


# ---------------------------------------------------------------------------
# Earnings
# ---------------------------------------------------------------------------


def earnings(detail: dict, today: date | None = None, lang: str = aiki_strings.DEFAULT) -> dict:
    """The worker's statement for one claimed opportunity.

    ``earned`` is Connect's ``payment_accrued`` (what approved visits are worth); ``paid`` the
    payments the organisation has sent; ``to_confirm`` those the worker has not yet said arrived;
    ``owed`` what is earned but not yet sent; ``pending_value`` what visits waiting for review
    would add if approved.
    """
    opp = detail["opp"]
    currency = opp.get("currency") or ""
    units = opp.get("payment_units") or []
    delivery = detail.get("delivery") or {}
    earned = _decimal(delivery.get("payment_accrued"))
    payments = []
    for p in detail.get("payments") or []:
        payments.append(
            {
                **p,
                "amount_text": money(p.get("amount"), currency),
                "paid_when": relative_day(p.get("date_paid"), today, lang),
            }
        )
    paid = sum((_decimal(p.get("amount")) for p in payments), Decimal(0))
    confirmed = sum((_decimal(p.get("amount")) for p in payments if p.get("state") == "confirmed"), Decimal(0))
    waiting = [p for p in payments if p.get("state") == "unconfirmed"]
    to_confirm = sum((_decimal(p.get("amount")) for p in waiting), Decimal(0))
    ledger = [visit_row(d, units, currency, today, lang) for d in detail.get("deliveries") or []]
    pending_value = sum((_decimal(v["amount"]) for v in ledger if v["tone"] == "wait"), Decimal(0))
    owed = max(Decimal(0), earned - paid)
    return {
        "currency": currency,
        "earned": earned,
        "earned_text": money(earned, currency),
        "paid_text": money(paid, currency),
        "confirmed_text": money(confirmed, currency),
        "to_confirm": to_confirm,
        "to_confirm_text": money(to_confirm, currency),
        "owed": owed,
        "owed_text": money(owed, currency),
        "pending_value": pending_value,
        "pending_value_text": money(pending_value, currency),
        "paid_pct": min(100, round(100 * paid / earned)) if earned > 0 else 0,
        "payments": payments,
        "waiting_payments": waiting,
        "ledger": ledger,
    }


def pay_rules(opp: dict, lang: str = aiki_strings.DEFAULT) -> list[dict]:
    """ "How pay works": one line per payment unit (what it pays, and its limits)."""
    currency = opp.get("currency") or ""
    rules = []
    for unit in opp.get("payment_units") or []:
        limits = []
        if unit.get("max_total"):
            limits.append(aiki_strings.text(lang, "rules.up_to_all", n=unit["max_total"]))
        if unit.get("max_daily"):
            limits.append(aiki_strings.text(lang, "rules.a_day", n=unit["max_daily"]))
        rules.append(
            {
                "name": unit.get("name") or aiki_strings.text(lang, "visit.default"),
                "amount_text": money(unit.get("amount"), currency),
                "limits": ", ".join(limits),
            }
        )
    return rules


# ---------------------------------------------------------------------------
# Which opportunity Today is about
# ---------------------------------------------------------------------------


def last_active(detail: dict) -> str:
    """When the worker last did something in this opportunity: the newest visit, else the claim."""
    visits = [str(d.get("visit_date") or "") for d in detail.get("deliveries") or []]
    claim = (detail.get("opp") or {}).get("claim") or {}
    return max([*visits, str(claim.get("date_claimed") or "")], default="")


def pick_focus(details: list[dict], wanted: str | None = None) -> dict | None:
    """The claimed opportunity Today shows: the one asked for (``?opp=`` or remembered), else the
    most recently active (`last_active`)."""
    if not details:
        return None
    if wanted:
        for d in details:
            if str(d["opp"].get("opportunity_id")) == str(wanted):
                return d
    return max(details, key=last_active)


# ---------------------------------------------------------------------------
# Quick questions (the Aiki assistant's chips)
# ---------------------------------------------------------------------------

#: The session key of the claimed opportunity the Aiki pages are about (views.py sets it).
AIKI_FOCUS_KEY = "connect_web_aiki_focus"
#: At most this many questions come from the worker's state (the page adds generic ones after them).
MAX_ASKS = 4


def _short_name(opp: dict) -> str:
    return str(opp.get("short_description") or opp.get("name") or "this job").strip()[:40]


def quick_asks(
    items: list[dict], focus: dict | None = None, today: date | None = None, lang: str = aiki_strings.DEFAULT
) -> list[str]:
    """The questions the worker is most likely to have now, from what the Today page already reads.

    `items` are `service.list_opportunities` rows; `focus` the claimed opportunity in view
    (`service.opportunity_detail`), or None. In order: the next family's visit, a payment to
    confirm or still owed, a visit to fix, learning not finished; at most `MAX_ASKS`. Empty when
    nothing stands out: the page then shows its generic questions (static/connect_web/aiki/logic.ts
    `chipsFor`, which also adds what the conversation itself raises, e.g. stock running low).
    """
    asks: list[str] = []
    if focus is not None and focus.get("claimed"):
        opp = focus["opp"]
        fams = families(
            focus.get("deliveries") or [], opp.get("payment_units") or [], opp.get("currency") or "", today, lang
        )
        upcoming = [f for f in fams if not f["visited_today"]] or fams
        if upcoming:
            nxt = upcoming[0]
            asks.append(aiki_strings.text(lang, "ask.check_visit", name=nxt["name"], n=nxt["next_number"]))
            asks.append(aiki_strings.text(lang, "ask.how_is", name=nxt["name"]))
        pay = earnings(focus, today, lang)
        if pay["waiting_payments"]:
            asks.append(aiki_strings.text(lang, "ask.when_arrive", amount=pay["waiting_payments"][0]["amount_text"]))
        elif pay["owed"] > 0:
            asks.append(aiki_strings.text(lang, "ask.when_owed", amount=pay["owed_text"]))
        bad = next((v for f in fams for v in f["visits"] if v["tone"] == "bad"), None)
        if bad:
            name = family_name({"entity_name": bad["name"]}, lang)
            asks.append(aiki_strings.text(lang, "ask.why_fix", name=name, visit=bad["title"].lower()))
    for item in items:
        opp = item.get("opp") or {}
        if opp.get("claim") or item.get("finished") or item.get("stage") != "learn":
            continue
        if item.get("is_new"):
            asks.append(aiki_strings.text(lang, "ask.start_learning", name=_short_name(opp)))
        else:
            asks.append(aiki_strings.text(lang, "ask.left_learn", name=_short_name(opp)))
        break
    return asks[:MAX_ASKS]


def focus_item(items: list[dict], wanted: str | None = None) -> dict | None:
    """The claimed list item the assistant's questions are about: the one Today is about
    (`AIKI_FOCUS_KEY`), else the most recently claimed. No Connect call."""
    claimed = [i for i in items if (i.get("opp") or {}).get("claim") and not i.get("finished")]
    if not claimed:
        return None
    for item in claimed:
        if wanted and str(item["opp"].get("opportunity_id")) == str(wanted):
            return item
    return max(claimed, key=lambda i: str((i["opp"].get("claim") or {}).get("date_claimed") or ""))
