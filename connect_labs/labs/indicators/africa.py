"""The African country set, the few countries beyond it, and where they come from.

Kept as an explicit list rather than derived from whatever happens to be loaded,
so "all of Africa" means the same thing every run and a country missing from the
map is visibly a gap rather than silently absent.

54 UN member states plus Western Sahara. Island states are included: they are
small, but excluding them would be a choice nobody made deliberately.

Two sets, kept apart on purpose:

* ``AFRICA`` / ``ISO_CODES`` -- the default. Every page, loader and tool that
  says "Africa" or "all countries" when no country is named means exactly these.
* ``SCOPE`` / ``SCOPE_CODES`` -- what Labs will *answer for* when a country is
  named: Africa plus ``BEYOND_AFRICA``. An explicit ``iso=IND`` is honoured; a
  blank one still means Africa, so adding a country here never silently grows a
  continental total.
"""

from __future__ import annotations

AFRICA: dict[str, str] = {
    "DZA": "Algeria",
    "AGO": "Angola",
    "BEN": "Benin",
    "BWA": "Botswana",
    "BFA": "Burkina Faso",
    "BDI": "Burundi",
    "CPV": "Cabo Verde",
    "CMR": "Cameroon",
    "CAF": "Central African Republic",
    "TCD": "Chad",
    "COM": "Comoros",
    "COG": "Congo",
    "COD": "Democratic Republic of the Congo",
    "DJI": "Djibouti",
    "EGY": "Egypt",
    "GNQ": "Equatorial Guinea",
    "ERI": "Eritrea",
    "SWZ": "Eswatini",
    "ETH": "Ethiopia",
    "GAB": "Gabon",
    "GMB": "Gambia",
    "GHA": "Ghana",
    "GIN": "Guinea",
    "GNB": "Guinea-Bissau",
    "CIV": "Côte d'Ivoire",
    "KEN": "Kenya",
    "LSO": "Lesotho",
    "LBR": "Liberia",
    "LBY": "Libya",
    "MDG": "Madagascar",
    "MWI": "Malawi",
    "MLI": "Mali",
    "MRT": "Mauritania",
    "MUS": "Mauritius",
    "MAR": "Morocco",
    "MOZ": "Mozambique",
    "NAM": "Namibia",
    "NER": "Niger",
    "NGA": "Nigeria",
    "RWA": "Rwanda",
    "STP": "Sao Tome and Principe",
    "SEN": "Senegal",
    "SYC": "Seychelles",
    "SLE": "Sierra Leone",
    "SOM": "Somalia",
    "ZAF": "South Africa",
    "SSD": "South Sudan",
    "SDN": "Sudan",
    "TZA": "Tanzania",
    "TGO": "Togo",
    "TUN": "Tunisia",
    "UGA": "Uganda",
    "ESH": "Western Sahara",
    "ZMB": "Zambia",
    "ZWE": "Zimbabwe",
}

ISO_CODES = sorted(AFRICA)

#: Countries outside Africa that Labs carries data for, and why each is here.
#: Not part of any default: they are reached only by naming them (``iso=IND``,
#: ``iso_codes=["IND"]``, ``--iso IND``). Every loader that takes ``--iso`` loads
#: them the same way as an African country.
#:
#: India and Pakistan: two of the 12 priority countries of the Community Health
#: RFI 2026, where the CEA pages need people counts (children under 5, births,
#: low-birthweight births) and child mortality (Jon Jackson, 2 Dec 2026).
BEYOND_AFRICA: dict[str, str] = {
    "IND": "India",
    "PAK": "Pakistan",
}

#: Every country Labs answers for when one is named: Africa plus the above.
SCOPE: dict[str, str] = {**AFRICA, **BEYOND_AFRICA}
SCOPE_CODES = sorted(SCOPE)

#: UN M49 geographic subregion of every country above, as the code UNICEF's
#: SDMX warehouse uses for that subregion's aggregate. Stated rather than
#: fetched for the same reason as the country list: M49 is a published
#: standard that changes rarely, and a lookup that silently lost a country
#: would drop it from every regional fallback without saying so.
#:
#: Used where a country publishes no national estimate of its own and the
#: regional aggregate is the best available figure -- see
#: sources/unicef_lbw.py. M49 subregions rather than UNICEF's reporting
#: regions because they are finer (five African subregions against two
#: UNICEF regions that split the continent roughly in half) and because every
#: country belongs to exactly one.
M49_SUBREGION: dict[str, str] = {
    **dict.fromkeys(("DZA", "EGY", "LBY", "MAR", "SDN", "TUN", "ESH"), "UNSDG_NORTHAFR"),
    **dict.fromkeys(
        (
            "BDI",
            "COM",
            "DJI",
            "ERI",
            "ETH",
            "KEN",
            "MDG",
            "MWI",
            "MUS",
            "MOZ",
            "RWA",
            "SYC",
            "SOM",
            "SSD",
            "TZA",
            "UGA",
            "ZMB",
            "ZWE",
        ),
        "UNSDG_EASTERNAFR",
    ),
    **dict.fromkeys(("AGO", "CMR", "CAF", "TCD", "COG", "COD", "GNQ", "GAB", "STP"), "UNSDG_MIDDLEAFR"),
    **dict.fromkeys(("BWA", "SWZ", "LSO", "NAM", "ZAF"), "UNSDG_SOUTHERNAFR"),
    **dict.fromkeys(
        (
            "BEN",
            "BFA",
            "CPV",
            "CIV",
            "GMB",
            "GHA",
            "GIN",
            "GNB",
            "LBR",
            "MLI",
            "MRT",
            "NER",
            "NGA",
            "SEN",
            "SLE",
            "TGO",
        ),
        "UNSDG_WESTERNAFR",
    ),
}


#: The same, for the countries beyond Africa, so ``M49_SUBREGION`` stays exactly
#: Africa's five subregions. Southern Asia is ``UNSDG_SOUTHASIA`` in UNICEF's
#: warehouse. It is load-bearing: India has a national low-birthweight estimate,
#: but the UNICEF-WHO series publishes none for Pakistan (checked 2 Dec 2026, the
#: query ``PAK.NT_BW_LBW`` returns "No data"), so Pakistan takes the Southern Asia
#: aggregate and is flagged as a regional proxy, as an African country would be.
M49_SUBREGION_BEYOND_AFRICA: dict[str, str] = dict.fromkeys(BEYOND_AFRICA, "UNSDG_SOUTHASIA")


def name_for(iso_code: str) -> str:
    return SCOPE.get(iso_code.upper(), iso_code.upper())


def in_scope(iso_code: str) -> bool:
    """Whether Labs answers for this country when it is named (Africa or ``BEYOND_AFRICA``)."""
    return iso_code.upper() in SCOPE


def is_african(iso_code: str) -> bool:
    return iso_code.upper() in AFRICA
