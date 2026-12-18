import pytest

from connect_labs.effectiveness.tests.helpers import boundary, value


@pytest.fixture
def un_default(monkeypatch):
    """The page's default baseline pinned to the models' own UN figures (``latest`` on ``igme``), for tests of
    something else (place risk, territories) whose fixture states Kano and Lagos GBD also estimates: under the real
    default (``newest``) those take GBD 2023's own figures in place of the fixture's."""
    from connect_labs.effectiveness import sources

    monkeypatch.setattr(sources, "DEFAULT_METHOD", "latest")


def pin_published_nmr(monkeypatch, figures: dict) -> None:
    """The published models' national newborn mortality (``place_risk.national_nmr``) set to ``figures``, for a
    fixture whose database states its own national figure: in production the two are the same series."""
    from connect_labs.effectiveness import place_risk

    monkeypatch.setattr(place_risk, "_published_nmr", lambda iso3: figures.get((iso3 or "").upper()))


@pytest.fixture
def nigeria(db, monkeypatch):
    """A country of two states side by side: Kano (high mortality, low ORS) and Lagos."""
    pin_published_nmr(monkeypatch, {"NGA": 30.0})
    ng = boundary(0, "Nigeria", "NGA", 0, 0, size=2)
    kano = boundary(1, "Kano", "NGA-KN", 0, 0)
    lagos = boundary(1, "Lagos", "NGA-LA", 1, 0)
    # Area mortality is IGME's subnational model, levelled to IGME's national estimate.
    value(ng, "u5mr", 100.0, source="igme")
    value(kano, "u5mr", 150.0, source="igme_subnational")
    value(lagos, "u5mr", 50.0, source="igme_subnational")
    value(kano, "ors_coverage", 20.0)
    value(lagos, "ors_coverage", 60.0)
    value(ng, "nmr", 30.0, source="igme")
    value(kano, "nmr", 40.0, source="igme_subnational")
    return {"ng": ng, "kano": kano, "lagos": lagos}
