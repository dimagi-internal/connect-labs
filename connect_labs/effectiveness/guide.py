"""The CEA Guide page: how to use the CEA pages, how GiveWell thinks about cost-effectiveness, and what the words mean.

Plain words for a reader new to the models (owner, 2026-12-09). The concepts and the glossary follow the model owner's
own cost-effectiveness tool, so a reader meets the same explanations in both; the steps are Labs' own pages.
"""

from __future__ import annotations

GIVEWELL = "https://www.givewell.org/how-we-work/our-criteria/cost-effectiveness"

#: (page, what it is for), in the order of the tabs.
STEPS = (
    (
        "CEA models",
        "Pick a programme and read its result: how much good a dollar does, compared with GiveWell's benchmark. It is "
        "the published model until you change an input. Change any input and every page shows your scenario, with the "
        "published figure beside it and a bar at the top saying how many changes you made.",
    ),
    ("Rank countries", "Every country in order for one programme, and the most each could cost."),
    ("What matters most", "Which inputs move the answer most, at their low and high cases."),
    ("Compare programs", "The programmes side by side in one country."),
    (
        "Deploy funding",
        "Enter a yearly budget and see where it goes: the best results are funded first, across programmes and "
        "countries, within limits you set.",
    ),
    (
        "Implementations",
        "Every delivered opportunity, valued with the models at what it actually cost and where it worked. Each "
        "figure that differs from the published model is shown beside the model's.",
    ),
    (
        "Market size",
        "What it would cost to reach everyone in the places you choose, and where the models say it is worth it.",
    ),
    ("Workspace", "The same scenario on a map: click a country to open its card."),
    (
        "Scenario groups",
        "Save a scenario, put the scenarios that answer one question side by side, and see what moved since they were "
        "saved. A scenario is for exploring only: validate its figures before you share them.",
    ),
    ("Health indicators", "The health figures for any place, behind the models' country figures."),
    ("Investigation tracker", "Every programme the CEA team is looking at, in tiers, with its range."),
    (
        "Changes and feedback",
        "Each model's published version, whether Labs matches its live Sheet, and every point raised on the models.",
    ),
    ("Inputs and sources", "Every input, where it comes from and how it has changed."),
)

#: (idea, explanation, link or "", link text or "").
CONCEPTS = (
    (
        "The question",
        "GiveWell estimates how much good a programme does per dollar, so that very different programmes can be "
        'compared. It calls cost-effectiveness "the single most important input" in judging a programme, but does not '
        "decide on that alone.",
        GIVEWELL,
        "GiveWell on cost-effectiveness",
    ),
    (
        "One unit for all kinds of good",
        "To compare a life saved with higher income, GiveWell gives each outcome a value. Doubling one person's "
        "consumption for a year counts as 1. Saving a newborn counts as 84, and saving a five-year-old as 134. These "
        "are called moral weights.",
        GIVEWELL + "/moral-weights",
        "GiveWell's moral weights",
    ),
    (
        "The benchmark and the bar",
        "GiveWell compares programmes with a benchmark. A programme at 10x does about 10 times as much good per "
        "dollar. As of May 2026 its bar for funding is 6x.",
        GIVEWELL + "/cost-effectiveness-models",
        "GiveWell's cost-effectiveness analyses",
    ),
    (
        "Allowing for weak evidence",
        "A programme may not work as well in practice as it did in a study. The models reduce the benefit to allow "
        "for how strong the study was and how far it applies elsewhere: the discount and validity inputs.",
        "",
        "",
    ),
    (
        "What would have happened anyway",
        "If someone else would have paid for a programme, a new dollar does less good. The models allow for this "
        "with the inputs called funging and leveraging.",
        "",
        "",
    ),
    (
        "How far to trust the numbers",
        'GiveWell calls its own numbers "extremely rough" and warns against taking them literally. Treat a result as '
        "a guide: 18x and 6x are very different, but 6.1x and 5.9x are not.",
        GIVEWELL + "/cost-effectiveness-models",
        "GiveWell's cost-effectiveness analyses",
    ),
)

#: (heading, ((word, meaning), ...)).
WORDS = (
    (
        "The result",
        (
            (
                "Cost-effective",
                "How much good a programme does for each dollar spent. A programme can be cheap and do little, or "
                "costly and do a lot. This looks at both together.",
            ),
            (
                "GiveWell",
                "An independent organisation that estimates how much good charities do per dollar. These models "
                "follow its published methods.",
            ),
            (
                "Benchmark",
                "GiveWell's yardstick for comparing programmes. One unit of value is the value of doubling what one "
                "person living on $2.15 a day can consume, for a year. The benchmark is 0.003 of those units per "
                "dollar.",
            ),
            (
                "10x (a multiple)",
                "A dollar here does about 10 times as much good as a dollar at GiveWell's benchmark. Higher is "
                "better.",
            ),
            ("The bar", "The multiple a programme must reach to be funded. GiveWell's was 6x in May 2026."),
            (
                "Total cost",
                "Everything spent per child, mother or baby: supplies, local partner costs and the Connect platform "
                "fee.",
            ),
        ),
    ),
    (
        "Scenarios",
        (
            ("Published model", "The model as released on its public Sheet, with nothing changed."),
            (
                "Scenario",
                "The published model with one or more of your own changes. It is for exploring only, and its figures "
                "should be validated before they are shared.",
            ),
            (
                "Saved scenario",
                "A scenario kept under its maker's name. It opens in its own view, with who made it and when.",
            ),
            ("Low and high", "A cautious and a hopeful estimate for a figure nobody knows exactly, from the model."),
        ),
    ),
    (
        "Places and people",
        (
            ("Frontline worker (FLW)", "A local worker who visits families and delivers the programme."),
            (
                "Eligible people",
                "Everyone who could be helped in a place: children under five for CHC, babies born in a year for "
                "MBW, and small babies born in a year for KC.",
            ),
            ("People reached", "The number of people the programme serves, given the share of eligible people."),
            (
                "Treatments",
                "The number of times people are served in a year. With two campaigns, each child counts twice.",
            ),
        ),
    ),
    (
        "Health terms",
        (
            (
                "ORS and zinc",
                "Oral rehydration salts and zinc, a cheap treatment that stops children dying from diarrhoea.",
            ),
            ("Vitamin A", "A dose given every six months that lowers a child's risk of dying."),
            ("Deworming", "A tablet that clears intestinal worms. The benefit is higher income later in life."),
            (
                "Breastfed only",
                "A baby under six months given breast milk and nothing else. Often called exclusive breastfeeding.",
            ),
            ("Newborn deaths", "Deaths in the first 28 days of life, per 1,000 babies born alive."),
            ("Infant deaths", "Deaths before the first birthday, per 1,000 babies born alive."),
            (
                "Kangaroo care",
                "Holding a small baby skin to skin on the parent's chest, for warmth, feeding and care.",
            ),
            ("Small babies", "Babies born weighing less than 2,500 grams."),
        ),
    ),
)
