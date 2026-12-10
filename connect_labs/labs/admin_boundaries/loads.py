"""The admin-boundary loads, as plain functions with explicit parameters.

Each was a management command's ``handle``; the commands are now thin wrappers over these
(``management/commands/load_*.py``), and ``labs/data_loads/registry.py`` names them for the
``data_load_run`` MCP tool. Every one is idempotent -- a layer is replaced (the one it
replaces kept as history where the model keeps history), never duplicated -- so a load
interrupted by a deploy can run again from the start.

* :func:`load_geoboundaries` -- geoBoundaries (CC BY 4.0), per country and level.
* :func:`load_geopode_from_drive` -- GeoPoDe ZIPs named in ``fixtures/geopode_sources.json``.
* :func:`load_grid3` -- GRID3's layers at their latest release (``grid3.py``).
* :func:`load_ward_populations` -- per-ward populations onto Nigeria's ward rows.
* :func:`load_hdx_cod` -- an OCHA COD-AB dataset from HDX as the ``hdx`` source.

Each returns a JSON-safe summary and reports progress through ``log``.
"""

from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from collections import defaultdict
from pathlib import Path
from urllib.parse import urlparse

import httpx
from django.contrib.gis.geos import GEOSGeometry, MultiPolygon, Polygon

from connect_labs.labs.admin_boundaries.models import AdminBoundary
from connect_labs.labs.data_loads import DataLoadError, InvalidParams, Log, null_log

FIXTURES = Path(__file__).resolve().parent / "fixtures"

# ---------------------------------------------------------------------------
# geoBoundaries
# ---------------------------------------------------------------------------

GEOBOUNDARIES_DEFAULT_LEVELS = [0, 1, 2]  # country, state/province, district


def load_geoboundaries(
    iso_codes: list[str],
    levels: list[int] | None = None,
    clear: bool = False,
    dry_run: bool = False,
    log: Log = null_log,
) -> dict:
    """Load geoBoundaries' layers for each country at ``levels`` (default 0, 1, 2).

    ``clear`` retires the country's existing geoBoundaries rows first (kept as history).
    ``dry_run`` counts what is there and would be replaced; it fetches and writes nothing.
    """
    from connect_labs.labs.admin_boundaries.services import GeoBoundariesLoader

    iso_codes = [c.upper() for c in iso_codes]
    if not iso_codes:
        raise InvalidParams("name at least one country")
    levels = list(levels) if levels is not None else list(GEOBOUNDARIES_DEFAULT_LEVELS)
    out: dict = {"countries": {}, "levels": levels, "clear": clear, "dry_run": dry_run, "total_loaded": 0}

    if dry_run:
        for iso in iso_codes:
            existing = {
                f"adm{level}": AdminBoundary.objects.filter(iso_code=iso, admin_level=level).count()
                for level in levels
            }
            log(f"[{iso}] would replace {existing}")
            out["countries"][iso] = {"existing": existing}
        return out

    loader = GeoBoundariesLoader()
    for iso in iso_codes:
        log(f"[{iso}] processing")
        result = loader.load_country(iso_code=iso, levels=levels, clear=clear, on_progress=log)
        out["total_loaded"] += result.total_loaded
        out["countries"][iso] = {
            "loaded": result.total_loaded,
            "retired": result.cleared,
            "levels": {
                f"adm{lr.level}": (lr.count if lr.success else {"error": lr.error or lr.message})
                for lr in result.levels
            },
        }
    log(f"complete: loaded {out['total_loaded']} boundaries")
    return out


# ---------------------------------------------------------------------------
# GeoPoDe, from the canonical Drive folder
# ---------------------------------------------------------------------------

GEOPODE_MANIFEST = FIXTURES / "geopode_sources.json"


def geopode_manifest(path: str | Path | None = None) -> dict[str, dict]:
    """The manifest's countries by ISO-3 (the canonical code, e.g. the DRC file under ``COD``)."""
    manifest = json.loads(Path(path or GEOPODE_MANIFEST).read_text())
    return {c["iso"].upper(): c for c in manifest.get("countries", [])}


def load_geopode_from_drive(
    iso_codes: list[str] | None = None,
    all_countries: bool = False,
    clear: bool = True,
    dry_run: bool = False,
    manifest_path: str | Path | None = None,
    log: Log = null_log,
) -> dict:
    """Download each named country's GeoPoDe ZIP from the shared Drive folder and load it.

    Exactly one of ``iso_codes`` / ``all_countries``. ``clear`` (the default) replaces the
    country's GeoPoDe rows; off, it appends. Needs ``LABS_SYNTHETIC_GDRIVE_SA_KEY`` (the
    labs Drive service account), which the deployed container has. ``manifest_path`` is
    for the management command's ``--manifest`` only; nothing remote can name a file.
    """
    by_iso = geopode_manifest(manifest_path)
    if bool(iso_codes) == bool(all_countries):
        raise InvalidParams("name countries (iso_codes) or all of them (all), not both and not neither")
    if all_countries:
        selected = list(by_iso.values())
    else:
        wanted = [c.strip().upper() for c in iso_codes if c.strip()]
        missing = [w for w in wanted if w not in by_iso]
        if missing:
            raise InvalidParams(
                f"Not in the GeoPoDe manifest: {', '.join(missing)}. Known: {', '.join(sorted(by_iso))}"
            )
        selected = [by_iso[w] for w in wanted]

    log(f"selected {len(selected)} country(ies): {', '.join(c['iso'] for c in selected)}")
    out: dict = {"countries": {}, "clear": clear, "dry_run": dry_run, "total_loaded": 0}
    if dry_run:
        for c in selected:
            log(f"[dry-run] {c['iso']} <- drive {c['drive_file_id']} (provider {c.get('provider')})")
            out["countries"][c["iso"].upper()] = {"drive_file_id": c["drive_file_id"], "provider": c.get("provider")}
        return out

    # Imported here so a dry run works without Drive credentials or the heavy loader.
    from connect_labs.labs.admin_boundaries.services import GeoPoDELoader
    from connect_labs.labs.synthetic.gdrive import DriveAuthError, DriveClient

    try:
        client = DriveClient()
    except DriveAuthError as e:
        raise DataLoadError(f"{e} Set LABS_SYNTHETIC_GDRIVE_SA_KEY to the connect-labs service account key.") from e

    for c in selected:
        iso, fid = c["iso"].upper(), c["drive_file_id"]
        log(f"{iso}: downloading {fid}")
        try:
            content = client.download_file(fid)
        except Exception as e:  # noqa: BLE001 -- one country must not stop the rest
            log(f"{iso}: download failed: {e}")
            out["countries"][iso] = {"error": f"download failed: {e}"}
            continue
        result = GeoPoDELoader().load_from_zip(
            io.BytesIO(content),
            clear=clear,
            filename=f"GeoPoDe_{iso}_Geometry.zip",
            iso_override=iso,
            on_progress=lambda msg: None,
        )
        out["total_loaded"] += result.total_loaded
        log(f"{iso}: {'OK' if result.success else 'FAILED'} loaded {result.total_loaded} boundaries")
        out["countries"][iso] = {
            "ok": result.success,
            "loaded": result.total_loaded,
            "levels": {f"adm{lr.level}": ({"error": lr.error} if lr.error else lr.count) for lr in result.levels},
        }
    log(f"done: {out['total_loaded']} boundaries loaded across {len(selected)} country(ies)")
    return out


# ---------------------------------------------------------------------------
# GRID3
# ---------------------------------------------------------------------------


def load_grid3(
    datasets: list[str] | None = None, all_datasets: bool = False, dry_run: bool = False, log: Log = null_log
) -> dict:
    """Load GRID3 layers at their latest release; earlier releases are kept as history.

    After a level 3, ``link_level3_parents --iso <ISO>`` links it so the picker can drill in.
    """
    from connect_labs.labs.admin_boundaries import grid3

    keys = list(grid3.DATASETS) if all_datasets else list(datasets or [])
    unknown = [k for k in keys if k not in grid3.DATASETS]
    if unknown or not keys:
        raise InvalidParams(f"name GRID3 datasets or all; unknown: {unknown}. Known: {', '.join(grid3.DATASETS)}")
    results = []
    for key in keys:
        result = grid3.load(grid3.DATASETS[key], dry_run=dry_run)
        log(json.dumps(result, default=str))
        results.append(result)
    return {"datasets": results, "dry_run": dry_run}


# ---------------------------------------------------------------------------
# Nigeria's per-ward populations
# ---------------------------------------------------------------------------

WARD_POPULATIONS = FIXTURES / "ward_populations_national.csv"
WARD_POPULATION_COLUMNS = [
    "worldpop_total",
    "worldpop_u5",
    "meta_total",
    "meta_u5",
    "grid3_v3_total",
    "grid3_v3_u5",
    "geopode_total",
    "geopode_u5",
]


def _norm(s: str) -> str:
    """Loose key for name matching: lowercase, strip everything but a-z0-9 ("Jama'a" == "jamaa")."""
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def load_ward_populations(dry_run: bool = False, path: str | Path | None = None, log: Log = null_log) -> dict:
    """Attach multi-source per-ward populations (``extra.populations``) to Nigeria's ward rows.

    Reads the bundled CSV (~9,300 wards across all 37 states, keyed by ward_code) and stores
    each source's numbers on every geopode/grid3 NGA level-3 boundary it matches: by
    ``extra.own_code`` first, then by (state, lga, ward) name, and last by (state, ward) only
    where that ward name is unique in its state. The fixture's parent chain (state > lga) is
    stamped too, but only where it has both, so an existing chain is never blanked. ``path``
    is for the management command's ``--path`` only.

    Sources: WorldPop and Meta (zonal stats over their rasters on GRID3's ward polygons),
    GRID3's own v3.0 grid, and GeoPoDe's ward table joined by name.
    """
    path = Path(path or WARD_POPULATIONS)
    by_code: dict[str, dict] = {}
    # (state, lga, ward): matching on ward name alone (or (state, ward)) collides, because the
    # same ward or LGA name recurs across Nigeria's LGAs and states.
    by_full: dict[tuple[str, str, str], dict] = {}
    by_state_ward_candidates: dict[tuple[str, str], list[dict]] = defaultdict(list)
    with open(path, newline="") as fh:
        for row in csv.DictReader(fh):
            code = (row.get("ward_code") or "").strip()
            pops = {}
            for col in WARD_POPULATION_COLUMNS:
                try:
                    pops[col] = round(float(row[col]), 1)
                except (TypeError, ValueError, KeyError):
                    pass
            state = (row.get("state") or "").strip()
            lga = (row.get("lga") or "").strip()
            rec = {"pops": pops, "state": state, "lga": lga}
            if code:
                by_code[code] = rec
            nk_state, nk_lga, nk_ward = _norm(state), _norm(lga), _norm(row.get("ward"))
            if nk_ward and nk_lga:
                by_full[(nk_state, nk_lga, nk_ward)] = rec
            if nk_ward:
                by_state_ward_candidates[(nk_state, nk_ward)].append(rec)
    # Ambiguous (state, ward) names are dropped rather than risk the wrong ward's numbers.
    by_state_ward = {k: v[0] for k, v in by_state_ward_candidates.items() if len(v) == 1}
    log(f"loaded {len(by_code)} ward populations from {path.name}")

    boundaries = list(AdminBoundary.objects.filter(iso_code="NGA", admin_level=3, source__in=["geopode", "grid3"]))
    matched, by_full_matched, by_state_ward_matched, updates = 0, 0, 0, []
    for b in boundaries:
        extra = b.extra or {}
        code = str(extra.get("own_code") or "").strip()
        rec = by_code.get(code)
        if not rec:
            parent_names = extra.get("parent_names") or {}
            state, lga = parent_names.get("state"), parent_names.get("lga")
            rec = by_full.get((_norm(state), _norm(lga), _norm(b.name)))
            if rec:
                by_full_matched += 1
            else:
                rec = by_state_ward.get((_norm(state), _norm(b.name)))
                if rec:
                    by_state_ward_matched += 1
        if not rec:
            continue
        matched += 1
        extra = {**extra, "populations": dict(rec["pops"])}
        if rec.get("state") and rec.get("lga"):
            extra["parent_names"] = {"state": rec["state"], "lga": rec["lga"]}
        b.extra = extra
        updates.append(b)

    out = {
        "wards_in_fixture": len(by_code),
        "boundaries": len(boundaries),
        "matched": matched,
        "matched_by_state_lga_ward": by_full_matched,
        "matched_by_state_ward": by_state_ward_matched,
        "dry_run": dry_run,
        "updated": 0,
    }
    log(
        f"matched {matched} of {len(boundaries)} geopode/grid3 NGA ward rows ({by_full_matched} via "
        f"state+lga+ward, {by_state_ward_matched} via unambiguous state+ward)"
    )
    if dry_run:
        log("dry run: no writes")
        return out
    AdminBoundary.objects.bulk_update(updates, ["extra"], batch_size=500)
    out["updated"] = len(updates)
    log(f"updated extra.populations on {len(updates)} boundaries")
    return out


# ---------------------------------------------------------------------------
# OCHA COD-AB from HDX
# ---------------------------------------------------------------------------
#
# COD-AB ("common operational dataset, administrative boundaries") is the authoritative
# subnational set a country's OCHA office publishes with the national statistics office. The
# dataset page lists a zip of one GeoJSON per level (``<iso3>_admin1.geojson`` ...); this reads
# the zip's download URL from HDX's own dataset API (so no resource URL is written down here)
# and leaves every other source's rows alone (indicator values point at them).
#
# Niger was the first: ``cod-ab-ner`` gives 8 regions, 67 departments and 266 communes, where
# the geoBoundaries layer merged Tahoua with Agadez and Zinder with Diffa. Somalia's
# (``cod-ab-som``) has 18 regions and 91 districts and no level 3. Uganda (2026-12-09):
# ``cod-ab-uga`` at levels 3 and 4, superseding geoboundaries, replaced 137 counties (2020) with
# COD-AB's 203 and added its 1,520 sub-counties.

HDX_API = "https://data.humdata.org/api/3/action/package_show"
HDX_LEVELS = (1, 2, 3, 4)
HDX_PROVIDER = "OCHA / national statistics office (COD-AB)"


def zip_url(package: dict) -> str:
    """The GeoJSON zip's download URL from an HDX dataset record; only HDX's own host is followed."""
    for resource in package.get("resources", []):
        if str(resource.get("name", "")).lower().endswith("geojson.zip"):
            url = resource.get("url", "")
            if urlparse(url).hostname == "data.humdata.org":
                return url
    raise DataLoadError("the dataset has no GeoJSON zip resource on data.humdata.org")


def _multi(geometry: dict) -> MultiPolygon | None:
    geom = GEOSGeometry(json.dumps(geometry))
    if isinstance(geom, Polygon):
        return MultiPolygon(geom)
    return geom if isinstance(geom, MultiPolygon) else None


def build_rows(zip_bytes: bytes, iso3: str, source_url: str, dataset: str, only_level=None) -> list[AdminBoundary]:
    """``AdminBoundary`` rows (unsaved) for the levels of a COD-AB zip.

    With ``only_level`` just those levels are read, each linked to the level above only when
    that level is read too: it is for a country whose levels above already come from another
    source (the picker blends sources, so a second copy would list every region twice), and
    ``link_level3_parents`` then links the shallowest. Where the zip has only the edge-matched
    file (``_admin3_em``, Mauritania), that one is read.

    Otherwise a country's set stops at its own deepest level, so the levels loaded are 1 and
    then each next one the zip has, until the first it lacks. Level 1 is required, and a
    deeper level after a missing one is refused: its parents would point at rows never loaded.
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
                    raise DataLoadError(f"{prefix}_admin{level}.geojson is not in the zip")
                rows.extend(_level_rows(zf, member, level, iso3, source_url, dataset, linked=(level - 1) in only))
            return rows
        present = [level for level in HDX_LEVELS if f"{prefix}_admin{level}.geojson" in names]
        if 1 not in present:
            raise DataLoadError(f"{prefix}_admin1.geojson is not in the zip")
        if present != list(HDX_LEVELS[: len(present)]):
            missing = next(level for level in HDX_LEVELS if level not in present)
            raise DataLoadError(f"{prefix}_admin{missing}.geojson is not in the zip, but a deeper level is")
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
                    "provider": HDX_PROVIDER,
                    "dataset": dataset,
                    "place_code": pcode,
                    "parent_names": parents,
                    "version": props.get("version"),
                    "valid_on": str(props.get("valid_on") or ""),
                },
            )
        )
    return rows


def load_hdx_cod(
    iso_code: str,
    dataset: str,
    dry_run: bool = False,
    only_levels: list[int] | None = None,
    supersede_source: str | None = None,
    log: Log = null_log,
) -> dict:
    """Load an OCHA COD-AB dataset from HDX as the ``hdx`` source.

    Each load is a release: rows carry ``version`` (the dataset's last-modified date on HDX),
    and the layer they replace is kept as history (``AdminBoundary.replace_layer``).
    ``only_levels`` reads just those levels; ``supersede_source`` retires another source's
    layer at the loaded levels, so a country keeps one layer per level.
    """
    iso3 = iso_code.upper()
    if supersede_source == AdminBoundary.Source.HDX:
        raise InvalidParams("supersede_source names another source; hdx's own earlier release is kept by itself")
    with httpx.Client(follow_redirects=True, timeout=120) as http:
        package = http.get(HDX_API, params={"id": dataset}).raise_for_status().json()["result"]
        url = zip_url(package)
        rows = build_rows(http.get(url).raise_for_status().content, iso3, url, dataset, only_level=only_levels)
    counts = {lv: sum(1 for r in rows if r.admin_level == lv) for lv in HDX_LEVELS}
    log(f"{iso3} {package.get('title', dataset)}: {counts}")
    out: dict = {
        "iso_code": iso3,
        "dataset": dataset,
        "title": package.get("title", dataset),
        "counts": {f"adm{lv}": n for lv, n in counts.items()},
        "dry_run": dry_run,
        "levels": {},
    }
    if dry_run:
        return out
    version = str(package.get("last_modified") or package.get("metadata_modified") or "")[:10]
    out["version"] = version
    for level in sorted({r.admin_level for r in rows}):
        layer = [r for r in rows if r.admin_level == level]
        written = AdminBoundary.replace_layer(iso3, level, AdminBoundary.Source.HDX, layer, version=version)
        retired_other = 0
        if supersede_source:
            retired_other = AdminBoundary.retire(
                AdminBoundary.objects.filter(iso_code=iso3, admin_level=level, source=supersede_source)
            )
        log(
            f"ADM{level}: {written['created']} loaded (release {version}), {written['retired']} earlier hdx rows kept "
            f"as history, {written['replaced']} same-release rows replaced, {retired_other} "
            f"{supersede_source or 'other-source'} rows retired"
        )
        out["levels"][f"adm{level}"] = {**written, "retired_other_source": retired_other}
    return out
