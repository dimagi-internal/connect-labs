"""Aiki's interface words in English and Hausa (aiki_strings.py, templatetags/aiki_tags.py): every
Hausa line has an English one, a missing line falls back to English, the browser's copy is current,
every key a template or script uses exists, and the pages speak Hausa when asked, remembered, or
when the phone's own language is Hausa. connect-default is never translated."""

import re
from datetime import date
from pathlib import Path

import pytest
from django.template import Context, Template
from django.test import RequestFactory
from django.urls import reverse

from connect_labs.connect_web import aiki_strings, worker_day

from .test_worker_day import OPP, aiki  # noqa: F401  (the Aiki page fixture)

ROOT = Path(aiki_strings.__file__).resolve().parents[1]
STRINGS_JSON = ROOT / "static" / "connect_web" / "aiki" / "strings.json"


def _base(key: str) -> str:
    return key.rsplit(".", 1)[0] if key.endswith((".one", ".other")) else key


def test_every_hausa_line_has_an_english_line():
    en, ha = aiki_strings.TABLES["en"], aiki_strings.TABLES["ha"]
    assert ha, "the Hausa table is empty"
    assert set(ha) <= set(en), sorted(set(ha) - set(en))


def test_every_key_is_written_once_and_english_is_never_empty():
    keys = [k for k, _, _ in aiki_strings.STRINGS]
    assert len(keys) == len(set(keys))
    assert all(en for _, en, _ in aiki_strings.STRINGS)


def test_hausa_keeps_every_placeholder_of_the_english_line():
    for key, en, ha in aiki_strings.STRINGS:
        if ha:
            assert set(re.findall(r"\{(\w+)\}", ha)) == set(re.findall(r"\{(\w+)\}", en)), key


def test_hausa_keeps_product_names_and_currency_untranslated():
    for key, en, ha in aiki_strings.STRINGS:
        for name in ("Connect", "CommCare", "Aiki", "NGN", "GPS"):
            if ha and name in en:
                assert name in ha, (key, name)


def test_a_missing_line_falls_back_to_english_then_to_the_key(monkeypatch):
    tables = {"en": {"only.en": "Only English", "x.other": "{n} things"}, "ha": {}}
    monkeypatch.setattr(aiki_strings, "TABLES", tables)
    assert aiki_strings.text("ha", "only.en") == "Only English"
    assert aiki_strings.text("ha", "x", 3) == "3 things"
    assert aiki_strings.text("ha", "no.such.key") == "no.such.key"
    assert aiki_strings.text("fr", "only.en") == "Only English"


def test_counts_pick_one_or_other_and_hausa_needs_only_other():
    assert aiki_strings.text("en", "hero.days_left", 1) == "1 day left"
    assert aiki_strings.text("en", "hero.days_left", 4) == "4 days left"
    assert aiki_strings.text("ha", "hero.days_left", 1) == "Saura kwana 1"
    assert aiki_strings.text("ha", "hero.days_left", 4) == "Saura kwana 4"


def test_values_are_escaped_and_the_lines_own_markup_kept():
    html = aiki_strings.html("en", "offer.earn_up_to", amount="<script>x</script>")
    assert html == "Earn up to <b>&lt;script&gt;x&lt;/script&gt;</b>"
    assert aiki_strings.text("en", "next.start", name="x") == "Start visit {n}"  # a gap stays visible


def test_the_browser_copy_is_current():
    assert (
        STRINGS_JSON.read_text() == aiki_strings.tables_json()
    ), "regenerate: python -m connect_labs.connect_web.aiki_strings > " + str(STRINGS_JSON.relative_to(ROOT.parent))


def test_every_key_the_templates_and_scripts_use_exists():
    have = {_base(k) for k in aiki_strings.TABLES["en"]} | set(aiki_strings.TABLES["en"])
    used = set()
    for path in (ROOT / "templates" / "connect_web" / "aiki").glob("*.html"):
        used |= set(re.findall(r'\{% akn? "([a-z_.]+)"', path.read_text()))
    for path in (ROOT / "static" / "connect_web" / "aiki").glob("*.ts*"):
        text = path.read_text()
        for key in re.findall(r"\bt[n]?\(\s*'([a-z_.]+)'", text):
            used.add(key)
        for key in re.findall(r"\bt[n]?\(\s*`([a-z_.]+)\$\{k\}([a-z_.]*)`", text):
            used |= {key[0] + kind + key[1] for kind in ("visit", "lesson")}
    assert used, "found no keys: the patterns above are stale"
    assert not used - have, sorted(used - have)


def test_dates_in_words():
    day = date(2026, 12, 4)
    assert aiki_strings.written_date(day, "en", "long") == "December 4, 2026"
    assert aiki_strings.written_date(day, "ha", "long") == "4 ga Disamba, 2026"
    assert aiki_strings.written_date(day, "en", "day") == "Friday 4 December"
    assert aiki_strings.written_date(day, "ha", "day") == "Jumma'a, 4 ga Disamba"


def test_worker_day_speaks_hausa_when_asked():
    today = date(2026, 12, 4)
    assert worker_day.relative_day("2026-12-03", today, lang="ha") == "jiya"
    assert worker_day.relative_day("2026-12-01", today, lang="ha") == "kwana 3 da suka wuce"
    assert worker_day.relative_day("2026-11-01", today, lang="ha") == "a ranar 1 ga Nuwamba"
    assert worker_day.relative_day("2026-11-01", today) == "on 1 Nov"
    assert worker_day.state_label("pending", "ha") == "Ana jiran dubawa"
    rules = worker_day.pay_rules({"currency": "NGN", "payment_units": [{"amount": 1500, "max_daily": 10}]}, lang="ha")
    assert rules == [{"name": "Ziyara", "amount_text": "NGN 1,500", "limits": "10 a rana"}]


# ---------------------------------------------------------------------------
# Which language a request gets
# ---------------------------------------------------------------------------


class _Session(dict):
    pass


def _request(path="/connect-web/", accept="", session=None):
    request = RequestFactory().get(path, HTTP_ACCEPT_LANGUAGE=accept)
    request.session = _Session(session or {})
    return request


@pytest.mark.parametrize(
    "path, accept, session, lang",
    [
        ("/", "", None, "en"),
        ("/?lang=ha", "", None, "ha"),
        ("/?lang=en", "ha", None, "en"),
        ("/?lang=fr", "ha-NG,ha;q=0.9", None, "ha"),
        ("/", "", {aiki_strings.SESSION_KEY: "ha"}, "ha"),
        ("/", "ha-NG,ha;q=0.9,en;q=0.8", None, "ha"),
        ("/", "fr-FR,en;q=0.8,ha;q=0.7", None, "en"),
        ("/", "en;q=0.5,ha;q=0.9", None, "ha"),
        ("/", "fr", None, "en"),
    ],
)
def test_language_for(path, accept, session, lang):
    assert aiki_strings.language_for(_request(path, accept, session)) == lang


def test_lang_param_is_remembered_and_an_unknown_one_forgets():
    request = _request("/?lang=ha")
    aiki_strings.remember(request)
    assert request.session[aiki_strings.SESSION_KEY] == "ha"
    request = _request("/?lang=xx", session={aiki_strings.SESSION_KEY: "ha"})
    aiki_strings.remember(request)
    assert aiki_strings.SESSION_KEY not in request.session


def test_template_tags_and_the_switch():
    template = Template(
        '{% load aiki_tags %}<html lang="{% ak_lang %}">{% ak "hero.start" %}|{% akn "hero.days_left" 2 %}|'
        '{% ak "next.start_for" n=2 name=who %}|{% ak_other_language as other %}{{ other.label }} {{ other.url }}'
    )
    html = template.render(
        Context({"request": _request("/connect-web/opportunities/?view=visits&lang=ha"), "who": "<A>"})
    )
    assert html.startswith('<html lang="ha">Fara ziyara|Saura kwana 2|Fara ziyara ta 2 ga &lt;A&gt;|')
    assert html.endswith("English /connect-web/opportunities/?view=visits&amp;lang=en")
    english = template.render(Context({"request": _request("/connect-web/"), "who": "Bala"}))
    assert english.startswith('<html lang="en">Start a visit|2 days left|Start visit 2 for Bala|')
    assert "Hausa /connect-web/?lang=ha" in english


# ---------------------------------------------------------------------------
# The pages
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_aiki_today_in_hausa_with_the_switch_and_english_by_default(aiki):  # noqa: F811
    english = aiki.get(reverse("connect_web:opportunities")).content.decode()
    assert '<html lang="en">' in english and "Start a visit" in english
    assert 'data-testid="ak-lang"' in english and "?lang=ha" in english

    hausa = aiki.get(reverse("connect_web:opportunities") + "?lang=ha").content.decode()
    assert '<html lang="ha">' in hausa
    assert "Fara ziyara" in hausa and "Ziyarori na gaba" in hausa and "Biyan kuɗinku" in hausa
    assert "Start a visit" not in hausa
    # Remembered for the session: the next page is Hausa too, until English is asked for.
    assert '<html lang="ha">' in aiki.get(reverse("connect_web:opportunities") + "?view=visits").content.decode()
    assert '<html lang="ha">' in aiki.get(reverse("connect_web:opportunity", args=[OPP])).content.decode()
    assert '<html lang="en">' in aiki.get(reverse("connect_web:opportunities") + "?lang=en").content.decode()


@pytest.mark.django_db
def test_aiki_follows_the_phones_language(aiki):  # noqa: F811
    html = aiki.get(reverse("connect_web:opportunities"), HTTP_ACCEPT_LANGUAGE="ha-NG,ha;q=0.9").content.decode()
    assert '<html lang="ha">' in html and "Fara ziyara" in html


@pytest.mark.django_db
def test_connect_default_is_never_translated(aiki):  # noqa: F811
    html = aiki.get(reverse("connect_web:opportunities") + "?surface=default&lang=ha").content.decode()
    assert "ak-lang" not in html and "Fara ziyara" not in html and "Ziyarori" not in html
