"""The one country an applicant is based in.

The forms ask which countries an organisation works in, not where it is based,
and counting it in every country it ticked rewarded ticking everything: an
organisation that works in one province of the DRC counted in four countries.
So each applicant counts once, in the country it is based in, inferred in this
order:

1. the only country it works in, when it names one;
2. its head office, when the directory places that office in a town;
3. the country its contact phone number dials, when that is one it works in;
4. otherwise the first country it named, marked unsure for a reviewer to fix.

The phone number is read here and never shown: only the country it implies.
"""

from __future__ import annotations

import re

from connect_labs.microplans.core import iso as iso_codes

ONLY = "only"
OFFICE = "office"
PHONE = "phone"
UNSURE = "unsure"
NONE = ""

# What each basis means, in the words the page shows.
BASIS_TEXT = {
    ONLY: "the only country it works in",
    OFFICE: "its head office, from the directory",
    PHONE: "its contact phone number",
    UNSURE: "the first country it named; not certain",
}

# Not "mobile": "mobile money" and "mobile data" questions say it too.
_PHONE_QUESTION = re.compile(r"\b(phone|telephone|t[ée]l[ée]phone|whatsapp)\b", re.I)

# International dialling codes for the countries applicants come from. +1 and
# +7 are left out: each is shared by several countries, so they settle nothing.
DIAL_CODES = {
    "20": "EGY", "211": "SSD", "212": "MAR", "213": "DZA", "216": "TUN", "218": "LBY",
    "220": "GMB", "221": "SEN", "222": "MRT", "223": "MLI", "224": "GIN", "225": "CIV",
    "226": "BFA", "227": "NER", "228": "TGO", "229": "BEN", "230": "MUS", "231": "LBR",
    "232": "SLE", "233": "GHA", "234": "NGA", "235": "TCD", "236": "CAF", "237": "CMR",
    "238": "CPV", "239": "STP", "240": "GNQ", "241": "GAB", "242": "COG", "243": "COD",
    "244": "AGO", "245": "GNB", "248": "SYC", "249": "SDN", "250": "RWA", "251": "ETH",
    "252": "SOM", "253": "DJI", "254": "KEN", "255": "TZA", "256": "UGA", "257": "BDI",
    "258": "MOZ", "260": "ZMB", "261": "MDG", "263": "ZWE", "264": "NAM", "265": "MWI",
    "266": "LSO", "267": "BWA", "268": "SWZ", "269": "COM", "27": "ZAF", "291": "ERI",
    "91": "IND", "92": "PAK", "93": "AFG", "94": "LKA", "95": "MMR", "880": "BGD",
    "977": "NPL", "62": "IDN", "63": "PHL", "84": "VNM", "855": "KHM", "856": "LAO",
    "86": "CHN", "90": "TUR", "98": "IRN", "961": "LBN", "962": "JOR", "963": "SYR",
    "964": "IRQ", "966": "SAU", "967": "YEM", "971": "ARE", "509": "HTI", "502": "GTM",
    "503": "SLV", "504": "HND", "505": "NIC", "51": "PER", "52": "MEX", "55": "BRA",
    "57": "COL", "591": "BOL", "593": "ECU", "44": "GBR", "33": "FRA", "32": "BEL",
    "41": "CHE", "49": "DEU", "31": "NLD", "34": "ESP", "39": "ITA", "61": "AUS",
}  # fmt: skip


def phone_question_ids(questions: list[dict]) -> list[str]:
    """The round's contact phone questions, by their wording on either form."""
    return [q["id"] for q in questions or [] if q.get("id") and _PHONE_QUESTION.search(q.get("text", ""))]


def dialled_country(number: str) -> str | None:
    """The country a phone number dials, as a name; None when it cannot say.

    Only a number written internationally is read: "+211 ...", "00211 ...", or
    eleven or more digits that do not start with a 0. A local number ("0912 ...")
    names no country.
    """
    raw = (number or "").strip()
    digits = re.sub(r"\D", "", raw)
    if raw.startswith("+"):
        pass
    elif digits.startswith("00"):
        digits = digits[2:]
    elif digits.startswith("0") or len(digits) < 11:
        return None
    for size in (3, 2):
        iso3 = DIAL_CODES.get(digits[:size])
        if iso3:
            return iso_codes.country_name(iso3)
    return None


def home_country(named: list[str], profile, phone: str = "") -> tuple[str, str]:
    """(country, basis) for one applicant; ("", NONE) when it named nowhere.

    `named` is every country it works in (`queries._countries_named`), `profile`
    its directory profile if it has one, `phone` its contact phone answer.
    """
    if len(named) == 1:
        return named[0], ONLY
    if profile is not None and profile.location_precision == "city" and profile.country_iso3:
        office = iso_codes.country_name(profile.country_iso3)
        if office:
            return office, OFFICE
    dialled = dialled_country(phone)
    if dialled and dialled in named:
        return dialled, PHONE
    if named:
        return named[0], UNSURE
    return "", NONE
