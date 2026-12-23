"""Storage for targeting indicators.

One fact table. Population, births, mortality rates and fertility all live as
rows in ``IndicatorValue``, distinguished by ``indicator`` and given their
aggregation semantics by ``measures.MEASURES`` rather than by their table.

The deliberate choice here is that ``(indicator, boundary, year, source)`` is
unique but ``(indicator, boundary, year)`` is *not*. Competing estimates for the
same cell coexist as rows and are chosen at query time. That follows the
precedent already set by ``AdminBoundary.extra.populations``, which holds eight
parallel population figures per Nigerian ward from WorldPop, Meta, GRID3 and
GeoPoDe — the sources disagree, and hiding that behind a single canonical number
would be the dishonest option.
"""

from __future__ import annotations

from django.db import models

from connect_labs.labs.admin_boundaries.models import AdminBoundary


class License(models.TextChoices):
    """Licence of the underlying data, carried on the row.

    Kept on the value rather than in a README so that "may we put this in a
    commercially-framed deliverable?" is a query rather than a memory. See
    ``NON_COMMERCIAL`` below.
    """

    CC_BY_4 = "cc-by-4.0", "CC BY 4.0"
    CC_BY_3_IGO = "cc-by-3.0-igo", "CC BY 3.0 IGO"
    CC_BY_3 = "cc-by-3.0", "CC BY 3.0 Unported"
    CC_BY_NC_SA_3_IGO = "cc-by-nc-sa-3.0-igo", "CC BY-NC-SA 3.0 IGO"
    OPEN_API = "open-api", "Open API, no explicit licence"
    # CHIRPS is released without restriction by UCSB's Climate Hazards Center.
    # Distinct from CC BY: there is no attribution *requirement*, though the
    # method string names the source anyway because provenance is the point.
    PUBLIC_DOMAIN = "public-domain", "Public domain"
    # WHO ESPEN's tables carry no licence of their own; its cartography page says "freely available for academic
    # use and other non-commercial use. Redistribution or commercial use is not allowed without prior permission".
    ESPEN_NC = "espen-nc", "WHO ESPEN, non-commercial, no redistribution"
    # WHO's terms for datasets: use and reproduce for public health purposes, never to promote a commercial enterprise.
    WHO_DATA = "who-data", "WHO datasets terms (public health use)"
    # IHME's Free-of-Charge Non-commercial User Agreement, and the owner's decision (Jon, 19 Dec 2026) that Labs uses
    # IHME's LBD estimates for internal testing only: never exported, never presented as cleared for external use.
    IHME_INTERNAL = "ihme-internal", "IHME non-commercial agreement; internal testing only"
    # The publisher says nothing about reuse. Treated as non-commercial until someone has asked them.
    NOT_STATED = "not-stated", "No reuse terms stated by the publisher"
    DERIVED = "derived", "Derived (inherits from inputs)"


#: Licences that forbid commercial use. Values carrying one of these must not
#: reach a commercially-framed surface. IHME's non-commercial agreement would
#: land here too, if we ever licensed it — see the source research. ``NOT_STATED`` is here as a
#: precaution: silence is not permission.
NON_COMMERCIAL = frozenset(
    {
        License.CC_BY_NC_SA_3_IGO,
        License.ESPEN_NC,
        License.WHO_DATA,
        License.IHME_INTERNAL,
        License.NOT_STATED,
    }
)
#: Licences whose values never leave Labs: kept out of the indicator export, the methodology's source list and the
#: published snapshot (``export.py``, ``snapshot.py``).
INTERNAL_ONLY = frozenset({License.IHME_INTERNAL})


class Source(models.TextChoices):
    DHS = "dhs", "DHS Program"
    # The survey's own country figure (breakdown=national), kept apart from the
    # regional rows above so that a region with no survey value of its own is
    # never silently handed the country's. Only the national_survey method and
    # the country-level answer read it. See sources/dhs.py load_national.
    DHS_NATIONAL = "dhs_national", "DHS Program (national)"
    IGME = "igme", "UN IGME (via UNICEF SDMX)"
    WORLDPOP = "worldpop", "WorldPop"
    WORLDPOP_RASTER = "worldpop_raster", "WorldPop (1km grid, UN-adjusted)"
    HAPI = "hapi", "HDX HAPI"
    WORLDBANK = "worldbank", "World Bank (WDI)"
    IGME_SUBNATIONAL = "igme_subnational", "UN IGME (subnational model)"
    DHS_CALIBRATED = "dhs_calibrated", "DHS (re-levelled)"
    MAP = "map", "Malaria Atlas Project"
    MAP_WORLDPOP = "map_worldpop", "MAP accessibility x WorldPop"
    GHSL = "ghsl", "GHS-SMOD (DEGURBA) x WorldPop"
    # UNICEF's subnational SDMX warehouse. Distinct from IGME above, which is
    # also served over UNICEF SDMX: this is the JMP's harmonised pooling of
    # DHS, MICS, MIS and national surveys, and it is the only route to the
    # countries DHS has never surveyed. See sources/unicef_sdmx.py.
    UNICEF_SDMX = "unicef_sdmx", "UNICEF (subnational SDMX)"
    CHIRPS = "chirps", "CHIRPS x WorldPop"
    # The UNICEF-WHO low birthweight estimates, national. Also served over
    # UNICEF SDMX (GLOBAL_DATAFLOW), but a modelled national series rather
    # than the subnational survey pooling above, so it gets its own code.
    UNICEF_LBW = "unicef_lbw", "UNICEF-WHO low birthweight (national)"
    # The same estimates' UN SDG subregional aggregate, applied to a country
    # that has no national estimate of its own. A different CLAIM from the row
    # above -- measured for the region, applied to the country -- and so a
    # different source code, so that no query, policy or reader can mistake
    # one for the other. See sources/unicef_lbw.py.
    UNICEF_LBW_REGIONAL = "unicef_lbw_region", "UNICEF-WHO low birthweight (regional aggregate)"
    # Reported conflict deaths from the UCDP Georeferenced Event Dataset, placed
    # in each boundary by point-in-polygon. See sources/ucdp.py.
    UCDP = "ucdp", "UCDP Georeferenced Event Dataset"
    # The World Bank's Global Subnational Atlas of Poverty: household surveys lined
    # up to a reference year, by region. See sources/gsap.py.
    GSAP = "gsap", "World Bank GSAP (poverty)"
    # The UN's national births, kept only to check our derived births against.
    WPP = "wpp", "UN World Population Prospects"
    # UNICEF's global database, national: each country's DHS, MICS and other national
    # survey figures for the same child-health measures DHS publishes, with the survey
    # named. The DHS Program's API carries DHS only, so a newer MICS was invisible to
    # Labs (Benin's ORS: DHS 2017 22.2%, MICS 2021-22 14.8%). See sources/unicef_national.py.
    UNICEF_SURVEY = "unicef_survey", "UNICEF global database (DHS, MICS, national surveys)"
    # The same warehouse's programme-reported (administrative) figures: vitamin A
    # two-dose coverage. A different claim from a survey, so a different code.
    UNICEF_ADMIN = "unicef_admin", "UNICEF global database (administrative data)"
    # WHO/UNICEF estimates of national immunization coverage, the annual series.
    WUENIC = "wuenic", "WHO/UNICEF immunisation estimates (WUENIC)"
    # UN IGME's cause-of-death estimates (CA CODE): under-five deaths by cause,
    # over UN WPP's under-five population. See sources/igme_cod.py.
    IGME_COD = "igme_cod", "UN IGME / CA CODE causes of death"
    # WHO AFRO's ESPEN: soil-transmitted helminth survey sites (placed by coordinates) and the
    # school-age treatment programme by implementation unit. See sources/espen.py.
    ESPEN = "espen", "WHO ESPEN (NTD surveys and treatment)"
    # WHO's preventive chemotherapy databank: national pre-school deworming as programmes
    # report it. See sources/who_pct.py.
    WHO_PCT = "who_pct", "WHO PCT databank (programme-reported)"
    # IHME's Local Burden of Disease 5 km estimates aggregated on our boundaries. Internal
    # testing only (owner, 19 Dec 2026). See sources/ihme_lbd.py.
    IHME_LBD = "ihme_lbd", "IHME Local Burden of Disease (internal testing only)"
    # FSNAU's expected yearly acute malnutrition cases for Somalia, by district. See sources/fsnau.py.
    FSNAU = "fsnau", "FSNAU / FAO Somalia (acute malnutrition burden)"
    DERIVED = "derived", "Derived"


#: DHS suppresses an estimate resting on fewer than 25 unweighted cases and
#: parenthesises one resting on 25 to 49 — its own published convention for
#: "do not rely on this". We carry the same line rather than inventing one,
#: because a reader who knows DHS already knows what a bracketed figure means.
SMALL_SAMPLE_UNWEIGHTED = 50


class EstimateKind(models.TextChoices):
    """What kind of claim a value is, so a rule choosing among candidates can treat a survey, a model and a
    programme's own report differently (``effectiveness.provenance``)."""

    SURVEY = "survey", "Household or facility survey"
    MODELLED = "modelled", "Modelled estimate"
    ADMIN = "admin", "Programme-reported (administrative) figure"
    ESTIMATE = "estimate", "Official or demographic estimate"
    DERIVED = "derived", "Derived in Labs"


#: Each source's kind of claim, where every row it writes is the same kind; a loader whose rows differ sets
#: ``Row.estimate_kind`` itself (ESPEN: survey prevalence, programme-reported treatment).
KIND_OF_SOURCE: dict[str, str] = {
    Source.DHS: EstimateKind.SURVEY,
    Source.DHS_NATIONAL: EstimateKind.SURVEY,
    Source.UNICEF_SURVEY: EstimateKind.SURVEY,
    Source.ESPEN: EstimateKind.SURVEY,
    Source.UNICEF_SDMX: EstimateKind.ESTIMATE,
    Source.IGME: EstimateKind.MODELLED,
    Source.IGME_SUBNATIONAL: EstimateKind.MODELLED,
    Source.IGME_COD: EstimateKind.MODELLED,
    Source.IHME_LBD: EstimateKind.MODELLED,
    Source.MAP: EstimateKind.MODELLED,
    Source.WUENIC: EstimateKind.ESTIMATE,
    Source.UNICEF_LBW: EstimateKind.MODELLED,
    Source.UNICEF_LBW_REGIONAL: EstimateKind.MODELLED,
    Source.GSAP: EstimateKind.MODELLED,
    Source.UNICEF_ADMIN: EstimateKind.ADMIN,
    Source.WHO_PCT: EstimateKind.ADMIN,
    Source.WORLDPOP: EstimateKind.ESTIMATE,
    Source.WORLDPOP_RASTER: EstimateKind.ESTIMATE,
    Source.HAPI: EstimateKind.ESTIMATE,
    Source.WORLDBANK: EstimateKind.ESTIMATE,
    Source.WPP: EstimateKind.ESTIMATE,
    Source.UCDP: EstimateKind.ESTIMATE,
    Source.FSNAU: EstimateKind.ESTIMATE,
    Source.DHS_CALIBRATED: EstimateKind.DERIVED,
    Source.MAP_WORLDPOP: EstimateKind.DERIVED,
    Source.GHSL: EstimateKind.DERIVED,
    Source.CHIRPS: EstimateKind.DERIVED,
    Source.DERIVED: EstimateKind.DERIVED,
}


def kind_of(source: str, stored: str = "") -> str:
    """A value's kind: as stored, else its source's (rows written before the column existed carry none)."""
    return stored or KIND_OF_SOURCE.get(source, "")


class IndicatorValue(models.Model):
    """A single measured or derived number, for one boundary, in one year."""

    indicator = models.CharField(max_length=40, db_index=True, help_text="Measure code — see measures.MEASURES")
    boundary = models.ForeignKey(
        AdminBoundary,
        on_delete=models.CASCADE,
        related_name="indicator_values",
        help_text="The administrative unit this value describes",
    )
    # Denormalised from boundary so continent-wide queries stay a single table
    # scan. Kept in sync by save(); boundaries do not change identity.
    iso_code = models.CharField(max_length=3, db_index=True)
    admin_level = models.PositiveSmallIntegerField(db_index=True)

    year = models.IntegerField(db_index=True, help_text="Reference year of the estimate")

    value = models.FloatField()
    ci_low = models.FloatField(null=True, blank=True, help_text="Lower bound of the published uncertainty interval")
    ci_high = models.FloatField(null=True, blank=True, help_text="Upper bound of the published uncertainty interval")

    source = models.CharField(max_length=20, choices=Source, db_index=True)
    source_ref = models.CharField(
        max_length=200,
        blank=True,
        help_text="Specific origin — survey code, dataset release, or API dataset name",
    )
    source_url = models.URLField(
        blank=True,
        max_length=500,
        help_text="Where a reader can go to see this figure at its source",
    )
    license_code = models.CharField(max_length=30, choices=License, db_index=True)
    method = models.TextField(
        blank=True,
        help_text="For derived values, the formula and inputs used. Shown verbatim in the methodology panel.",
    )
    # How sure the figure is and what kind of claim it is, first-class rather than in ``extra``, so the CEA's rules
    # (``effectiveness.provenance``) can weigh candidates: a survey's sample, the coverage of the published interval
    # (surveys 95%, IGME 90%), and survey / modelled / programme-reported. Set on every upsert (``sources.base``).
    estimate_kind = models.CharField(max_length=12, choices=EstimateKind, blank=True, default="")
    sample_size = models.PositiveIntegerField(
        null=True, blank=True, help_text="Unweighted number of respondents (or examined) the figure rests on"
    )
    interval_level = models.FloatField(
        null=True, blank=True, help_text="Coverage of the published interval (0.95, 0.90); null with no interval"
    )
    retrieved_at = models.DateTimeField(help_text="When this value was fetched from its source")
    extra = models.JSONField(default=dict, blank=True, help_text="Source-specific metadata kept verbatim")

    class Meta:
        db_table = "labs_indicator_value"
        indexes = [
            models.Index(fields=["indicator", "iso_code", "year"]),
            models.Index(fields=["indicator", "admin_level", "year"]),
            models.Index(fields=["boundary", "indicator"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["indicator", "boundary", "year", "source"],
                name="labs_indicator_value_uniq",
            ),
        ]
        verbose_name = "Indicator value"
        verbose_name_plural = "Indicator values"
        ordering = ["iso_code", "admin_level", "indicator", "-year"]

    def __str__(self):
        return f"{self.indicator}={self.value:g} @ {self.boundary_id} ({self.year}, {self.source})"

    def save(self, *args, **kwargs):
        # Keep the denormalised columns true without making callers remember.
        if self.boundary_id and (not self.iso_code or self.admin_level is None):
            self.iso_code = self.boundary.iso_code
            self.admin_level = self.boundary.admin_level
        return super().save(*args, **kwargs)

    @property
    def is_non_commercial(self) -> bool:
        return self.license_code in NON_COMMERCIAL


class IngestRun(models.Model):
    """One execution of a source loader — what ran, when, and what it wrote.

    Exists so the methodology panel can answer "how fresh is this?" without
    guessing from ``retrieved_at`` scattered across rows.
    """

    source = models.CharField(max_length=20, choices=Source, db_index=True)
    indicator = models.CharField(max_length=40, blank=True, help_text="Blank when a loader writes several")
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    rows_written = models.IntegerField(default=0)
    countries = models.IntegerField(default=0)
    ok = models.BooleanField(default=False)
    detail = models.TextField(blank=True, help_text="Errors, skips, and notes worth keeping")

    class Meta:
        db_table = "labs_indicator_ingest_run"
        ordering = ["-started_at"]

    def __str__(self):
        state = "ok" if self.ok else "failed"
        return f"{self.source}/{self.indicator or 'all'} {state} ({self.rows_written} rows)"


class ResearchNote(models.Model):
    """What we already worked out about an indicator, and how to tell if it still holds.

    Investigating an indicator properly is expensive — which sources exist,
    which of them can answer it, what their licences permit, why the ones we
    rejected were rejected. Doing that again from scratch every time somebody
    asks about malaria is waste. Trusting a note written months ago is worse
    than waste, because the data underneath it moves and a stale conclusion
    reads exactly like a fresh one.

    So a note is not allowed to be only prose. It carries ``checks``: claims
    small enough to re-run against the live database every time the note is
    read. A reader gets the thinking *and* a verdict on whether the thinking
    still describes reality — and when a check has drifted, the note says so
    instead of being quietly wrong.

    ``scanned_at`` records something the checks cannot: when we last went
    looking for sources we do not already know about. Checks tell you whether
    what you found still holds. Only a new scan tells you whether something
    better has appeared since.
    """

    #: How long a full alternative-source scan stays fresh. Six months is
    #: roughly the cadence at which the big providers cut releases — MAP and
    #: WorldPop annually, DHS continuously but in country-sized lumps. Past
    #: this the note still reads, but it says a rescan is due rather than
    #: letting a reader assume the field was swept yesterday.
    SCAN_INTERVAL_DAYS = 180

    indicator = models.CharField(
        max_length=40,
        blank=True,
        db_index=True,
        help_text="Measure code this is about; blank for research that spans indicators",
    )
    topic = models.SlugField(max_length=80, help_text="Short slug — what question this note answers")
    summary = models.CharField(max_length=300, help_text="The conclusion, in one line")
    body = models.TextField(help_text="The reasoning, in markdown. What was tried, what was found, what it means.")

    checks = models.JSONField(
        default=list,
        blank=True,
        help_text="Falsifiable claims, re-run every time the note is read. See research.revalidate.",
    )
    alternatives = models.JSONField(
        default=list,
        blank=True,
        help_text="Sources considered: name, url, licence, verdict, and why it was or was not adopted",
    )
    scanned_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When a FULL alternative-source scan was last run for this indicator",
    )
    author = models.CharField(max_length=120, blank=True, help_text="Who or what wrote this")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "labs_indicator_research"
        constraints = [
            models.UniqueConstraint(fields=["indicator", "topic"], name="labs_indicator_research_uniq"),
        ]
        ordering = ["indicator", "topic"]
        verbose_name = "Research note"

    def __str__(self):
        return f"{self.indicator or 'general'}/{self.topic}"
