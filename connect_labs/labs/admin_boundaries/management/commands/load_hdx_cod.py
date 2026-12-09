"""Load an OCHA COD-AB dataset from HDX (humanitarian data exchange) as the ``hdx`` boundary source.

COD-AB ("common operational dataset, administrative boundaries") is the authoritative subnational set a
country's OCHA office publishes with the national statistics office. The dataset page lists a zip of one GeoJSON
per level (``<iso3>_admin1.geojson`` ...); this reads the zip's download URL from HDX's own dataset API (so no
resource URL is written down here), upserts levels 1 to 3 as ``source="hdx"`` rows with their place codes and parents,
and leaves every other source's rows alone (indicator values point at them).

Niger is the first: ``load_hdx_cod NER cod-ab-ner`` gives 8 regions, 67 departments and 266 communes, where the
geoBoundaries layer labs held merged Tahoua with Agadez and Zinder with Diffa (6 regions). Somalia's
(``load_hdx_cod SOM cod-ab-som``) has 18 regions and 91 districts and no level 3.

Each load is a release: rows carry ``version`` (the dataset's last-modified date on HDX), and the
layer they replace is kept as history (``AdminBoundary.replace_layer``). ``--only-level`` reads
named levels only (each linked to the level above when that is loaded too), and
``--supersede-source`` retires another source's layer at those levels, so a country keeps one
layer per level. Uganda (2026-12-09): ``load_hdx_cod UGA cod-ab-uga --only-level 3 4
--supersede-source geoboundaries`` replaced geoBoundaries' 137 counties (2020) with COD-AB's 203
and added its 1,520 sub-counties.

Usage:
    python manage.py load_hdx_cod NER cod-ab-ner
    python manage.py load_hdx_cod NER cod-ab-ner --dry-run
    python manage.py load_hdx_cod UGA cod-ab-uga --only-level 3 4 --supersede-source geoboundaries
"""

from __future__ import annotations

import io
import json
import zipfile
from urllib.parse import urlparse

import httpx
from django.contrib.gis.geos import GEOSGeometry, MultiPolygon, Polygon
from django.core.management.base import BaseCommand, CommandError

from connect_labs.labs.admin_boundaries.models import AdminBoundary

HDX_API = "https://data.humdata.org/api/3/action/package_show"
LEVELS = (1, 2, 3, 4)
PROVIDER = "OCHA / national statistics office (COD-AB)"


def zip_url(package: dict) -> str:
    """The GeoJSON zip's download URL from an HDX dataset record; only HDX's own host is followed."""
    for resource in package.get("resources", []):
        if str(resource.get("name", "")).lower().endswith("geojson.zip"):
            url = resource.get("url", "")
            if urlparse(url).hostname == "data.humdata.org":
                return url
    raise CommandError("the dataset has no GeoJSON zip resource on data.humdata.org")


def _multi(geometry: dict) -> MultiPolygon | None:
    geom = GEOSGeometry(json.dumps(geometry))
    if isinstance(geom, Polygon):
        return MultiPolygon(geom)
    return geom if isinstance(geom, MultiPolygon) else None


def build_rows(zip_bytes: bytes, iso3: str, source_url: str, dataset: str, only_level=None) -> list[AdminBoundary]:
    """``AdminBoundary`` rows (unsaved) for levels 1 to 3 of a COD-AB zip.

    With ``only_level`` just that level is read, with no parent link: it is for a country
    whose levels above already come from another source (the picker blends sources, so a
    second copy of those levels would list every region twice). ``link_level3_parents``
    then links the rows to the districts the picker shows. Where the zip has only the
    edge-matched file (``_admin3_em``, Mauritania), that one is read.

    A country's set stops at its own deepest level (Somalia's has regions and
    districts, no level 3), so the levels loaded are 1 and then each next one the
    zip has, until the first it lacks. Level 1 is required, and a deeper level
    after a missing one is refused: its parents would point at rows never loaded.
    """
    prefix = iso3.lower()
    rows: list[AdminBoundary] = []
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        names = set(zf.namelist())
        if only_level is not None:
            only = sorted({only_level} if isinstance(only_level, int) else set(only_level))
            for level in only:
                member = next(
                    (n for n in (f"{prefix}_admin{level}.geojson", f"{prefix}_admin{level}_em.geojson") if n in names),
                    None,
                )
                if member is None:
                    raise CommandError(f"{prefix}_admin{level}.geojson is not in the zip")
                # Linked to the level above only when that level is loaded in the same run.
                rows.extend(_level_rows(zf, member, level, iso3, source_url, dataset, linked=(level - 1) in only))
            return rows
        present = [level for level in LEVELS if f"{prefix}_admin{level}.geojson" in names]
        if 1 not in present:
            raise CommandError(f"{prefix}_admin1.geojson is not in the zip")
        if present != list(LEVELS[: len(present)]):
            missing = next(level for level in LEVELS if level not in present)
            raise CommandError(f"{prefix}_admin{missing}.geojson is not in the zip, but a deeper level is")
        for level in present:
            rows.extend(_level_rows(zf, f"{prefix}_admin{level}.geojson", level, iso3, source_url, dataset))
    return rows


def _level_rows(zf, name, level, iso3, source_url, dataset, linked=True) -> list[AdminBoundary]:
    """One level's rows from one GeoJSON member; ``linked`` sets the parent from the place codes."""
    rows: list[AdminBoundary] = []
    for feature in json.loads(zf.read(name)).get("features", []):
        props, geom = feature.get("properties") or {}, _multi(feature.get("geometry") or {})
        pcode, label = props.get(f"adm{level}_pcode"), props.get(f"adm{level}_name")
        if geom is None or not pcode or not label:
            continue
        parents = {}
        if level >= 2:
            parents["state"] = props.get("adm1_name") or ""
        if level >= 3:
            parents["lga"] = props.get("adm2_name") or ""
        if level >= 4:
            parents["county"] = props.get("adm3_name") or ""
        rows.append(
            AdminBoundary(
                iso_code=iso3,
                admin_level=level,
                name=label,
                boundary_id=f"hdx-{pcode}",
                parent_boundary_id=(f"hdx-{props[f'adm{level - 1}_pcode']}" if linked and level > 1 else ""),
                geometry=geom,
                source=AdminBoundary.Source.HDX,
                source_url=source_url,
                extra={
                    "provider": PROVIDER,
                    "dataset": dataset,
                    "place_code": pcode,
                    "parent_names": parents,
                    "version": props.get("version"),
                    "valid_on": str(props.get("valid_on") or ""),
                },
            )
        )
    return rows


class Command(BaseCommand):
    help = "Load an OCHA COD-AB dataset from HDX as the 'hdx' admin-boundary source (levels 1 to 3)."

    def add_arguments(self, parser):
        parser.add_argument("iso_code", help="ISO 3166-1 alpha-3 code, e.g. NER")
        parser.add_argument("dataset", help="HDX dataset id, e.g. cod-ab-ner")
        parser.add_argument("--dry-run", action="store_true", help="Report what would be loaded; write nothing")
        parser.add_argument(
            "--only-level",
            type=int,
            nargs="+",
            choices=LEVELS,
            help="Load just these levels (the shallowest unlinked: run link_level3_parents)",
        )
        parser.add_argument(
            "--supersede-source",
            help="Retire this source's current layer at the loaded levels (kept as history), e.g. geoboundaries",
        )

    def handle(self, *args, **opts):
        iso3, dataset = opts["iso_code"].upper(), opts["dataset"]
        with httpx.Client(follow_redirects=True, timeout=120) as http:
            package = http.get(HDX_API, params={"id": dataset}).raise_for_status().json()["result"]
            url = zip_url(package)
            rows = build_rows(
                http.get(url).raise_for_status().content, iso3, url, dataset, only_level=opts.get("only_level")
            )
        counts = {lv: sum(1 for r in rows if r.admin_level == lv) for lv in LEVELS}
        self.stdout.write(f"{iso3} {package.get('title', dataset)}: {counts}")
        if opts["dry_run"]:
            return
        version = str(package.get("last_modified") or package.get("metadata_modified") or "")[:10]
        for level in sorted({r.admin_level for r in rows}):
            layer = [r for r in rows if r.admin_level == level]
            out = AdminBoundary.replace_layer(iso3, level, AdminBoundary.Source.HDX, layer, version=version)
            retired_other = 0
            if opts.get("supersede_source"):
                retired_other = AdminBoundary.retire(
                    AdminBoundary.objects.filter(iso_code=iso3, admin_level=level, source=opts["supersede_source"])
                )
            self.stdout.write(
                f"ADM{level}: {out['created']} loaded (release {version}), {out['retired']} earlier hdx rows kept "
                f"as history, {out['replaced']} same-release rows replaced, {retired_other} "
                f"{opts.get('supersede_source') or 'other-source'} rows retired"
            )
