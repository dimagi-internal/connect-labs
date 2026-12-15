"""Other names people use for places: what the boundary files do not carry.

People say where they work in the words they use at work: "MMC", "FCT", "West
Nile", "the North East". Each row says what such a name means in the boundary
files' own names, so the place search and the pasted-list matcher
(`place_names`) can find it.

A row names its members, never an id or an outline: a member is looked up in the
country's boundaries when the name is used, and one the boundaries do not have is
left out (Uganda has split districts since some boundary sets were drawn). A row
with one member is another name for that place; one with several is a local name
for a group of places, and choosing it chooses each of them.

Add a row when people use a name the search does not find. Only names with one
settled meaning belong here: a name whose extent is disputed or varies by
speaker does not.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Alias:
    #: The names people use, the one to show first.
    names: tuple[str, ...]
    #: Each member is the names it may carry in the boundary files, best first.
    members: tuple[tuple[str, ...], ...]
    #: The level the members are at (1 region or state, 2 district or LGA).
    level: int
    #: The level-1 area they are in, when a member's name is not unique.
    within: str = ""


def _group(names, members, level):
    return Alias(
        names=tuple(names), members=tuple((m,) if isinstance(m, str) else tuple(m) for m in members), level=level
    )


ALIASES: dict[str, tuple[Alias, ...]] = {
    "NGA": (
        Alias(("MMC", "Maiduguri Metropolitan Council", "Maiduguri Metropolitan"), (("Maiduguri",),), 2, "Borno"),
        Alias(("KMC", "Kano Municipal Council", "Kano Municipal"), (("Kano Municipal", "Kano"),), 2, "Kano"),
        Alias(("FCT", "Abuja", "FCT Abuja", "Abuja FCT"), (("Federal Capital Territory", "Fct", "Abuja"),), 1),
        Alias(
            ("AMAC", "Abuja Municipal", "Abuja Municipal Area Council"),
            (("Abuja Municipal", "Abuja Municipal Area Council", "Municipal Area Council", "AMAC"),),
            2,
        ),
        _group(("BAY states", "BAY"), ("Borno", "Adamawa", "Yobe"), 1),
        _group(
            ("North East", "Northeast", "North Eastern"), ("Adamawa", "Bauchi", "Borno", "Gombe", "Taraba", "Yobe"), 1
        ),
        _group(
            ("North West", "Northwest", "North Western"),
            ("Jigawa", "Kaduna", "Kano", "Katsina", "Kebbi", "Sokoto", "Zamfara"),
            1,
        ),
        _group(
            ("North Central", "Northcentral", "Middle Belt"),
            (
                "Benue",
                "Kogi",
                "Kwara",
                ("Nasarawa", "Nassarawa"),
                "Niger",
                "Plateau",
                ("Federal Capital Territory", "Fct", "Abuja"),
            ),
            1,
        ),
        _group(("South East", "Southeast", "South Eastern"), ("Abia", "Anambra", "Ebonyi", "Enugu", "Imo"), 1),
        _group(("South South", "Southsouth"), ("Akwa Ibom", "Bayelsa", "Cross River", "Delta", "Edo", "Rivers"), 1),
        _group(("South West", "Southwest", "South Western"), ("Ekiti", "Lagos", "Ogun", "Ondo", "Osun", "Oyo"), 1),
    ),
    "UGA": (
        _group(
            ("West Nile", "West Nile region"),
            (
                "Adjumani",
                "Arua",
                "Koboko",
                "Madi-Okollo",
                "Maracha",
                "Moyo",
                "Nebbi",
                "Obongi",
                "Pakwach",
                "Terego",
                "Yumbe",
                "Zombo",
            ),
            2,
        ),
        _group(
            ("Acholi", "Acholi sub-region", "Acholiland"),
            ("Agago", "Amuru", "Gulu", "Kitgum", "Lamwo", "Nwoya", "Omoro", "Pader"),
            2,
        ),
        _group(
            ("Lango", "Lango sub-region"),
            ("Alebtong", "Amolatar", "Apac", "Dokolo", "Kole", "Kwania", "Lira", "Otuke", "Oyam"),
            2,
        ),
        _group(
            ("Karamoja", "Karamoja sub-region"),
            (
                "Abim",
                "Amudat",
                "Kaabong",
                "Karenga",
                "Kotido",
                "Moroto",
                "Nabilatuk",
                "Nakapiripirit",
                "Napak",
            ),
            2,
        ),
    ),
}

#: Countries by the names people use, where the ISO name is not one of them.
COUNTRY_ALIASES: dict[str, str] = {
    "drc": "COD",
    "dr congo": "COD",
    "rdc": "COD",
    "democratic republic of congo": "COD",
    "democratic republic of the congo": "COD",
    "republique democratique du congo": "COD",
    "congo brazzaville": "COG",
    "republic of congo": "COG",
    "republic of the congo": "COG",
    "ivory coast": "CIV",
    "cote divoire": "CIV",
    "car": "CAF",
    "rca": "CAF",
    "tanzania": "TZA",
    "swaziland": "SWZ",
    "cape verde": "CPV",
    "burma": "MMR",
    "laos": "LAO",
    "vietnam": "VNM",
    "syria": "SYR",
    "iran": "IRN",
    "bolivia": "BOL",
    "venezuela": "VEN",
    "palestine": "PSE",
    "gambia": "GMB",
    "the gambia": "GMB",
    "uk": "GBR",
    "united kingdom": "GBR",
    "usa": "USA",
    "united states": "USA",
}
