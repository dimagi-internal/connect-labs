"""Aggregate IHME LBD rasters onto geoBoundaries ADM0-2 (the boundaries Labs owns), population-weighted.

Weights come from LBD's own layers (count / rate = the population that produced them, per cell), as
connect_labs/labs/indicators/sources/malaria_atlas.py does with MAP. Lower and upper are the same weighted
mean of the lower and upper rasters (cell intervals are not independent, so this is a conservative interval).

usage: python -I lbd_aggregate.py <ras_dir> <gb_dir> <out_csv>
"""

import csv
import glob
import json
import sys

import numpy as np
import rasterio
import rasterio.features
import rasterio.windows
import shapely.geometry

RAS, GB, OUT = sys.argv[1:4]
ONLY = set(sys.argv[4].split(",")) if len(sys.argv) > 4 else None  # indicators to run (default: all)


def tif(folder, year=None, band_year=None):
    files = sorted(glob.glob(f"{RAS}/{folder}/*.[Tt][Ii][Ff]"))
    if year is not None:
        files = [f for f in files if f"_{year}_Y" in f]
    assert len(files) == 1, (folder, year, files)
    return files[0]


U = "IHME_LMICS_U5M_2000_2017_"
# indicator -> (value rasters mean/lower/upper, weight = count/rate, scale, year, how the weight is made)
SPECS = {
    "nmr": dict(
        v=[tif(U + f"Q_NEONATAL_{x}") for x in ("MEAN", "LOWER", "UPPER")],
        band=18,
        cnt=tif(U + "D_NEONATAL_MEAN"),
        rate=tif(U + "Q_NEONATAL_MEAN"),
        scale=1000,
        year=2017,
    ),
    "imr": dict(
        v=[tif(U + f"Q_INFANT_{x}") for x in ("MEAN", "LOWER", "UPPER")],
        band=18,
        cnt=tif(U + "D_INFANT_MEAN"),
        rate=tif(U + "Q_INFANT_MEAN"),
        scale=1000,
        year=2017,
    ),
    "u5mr": dict(
        v=[tif(U + f"Q_UNDER5_{x}") for x in ("MEAN", "LOWER", "UPPER")],
        band=18,
        cnt=tif(U + "D_UNDER5_MEAN"),
        rate=tif(U + "Q_UNDER5_MEAN"),
        scale=1000,
        year=2017,
    ),
    "ors_coverage": dict(
        v=[tif(f"IHME_LMIC_ORT_2000_2017_ORS_PERCENT_{x}", 2017) for x in ("MEAN", "LOWER", "UPPER")],
        band=1,
        cnt=tif(U + "D_UNDER5_MEAN"),
        rate=tif(U + "Q_UNDER5_MEAN"),
        cnt_band=18,
        scale=1,
        year=2017,
    ),
    # weighted by births, as IHME's own admin tables are (its ORS count layer is rounded to whole children, so
    # sparse cells carry no weight and the mean ran 2 points low against IHME's Nigeria states)
    # per 1,000 children a year in the raster; Labs holds per 100,000
    "u5_diarrhoea_mortality": dict(
        v=[tif(f"IHME_AFRICA_DIARRHEA_2000_2015_MORT_RT_{x}", 2015) for x in ("MEAN", "LOWER", "UPPER")],
        band=1,
        cnt=tif("IHME_AFRICA_DIARRHEA_2000_2015_MORT_CT_MEAN", 2015),
        rate=tif("IHME_AFRICA_DIARRHEA_2000_2015_MORT_RT_MEAN", 2015),
        rate_scale=0.001,
        scale=100,
        year=2015,
    ),
    # Global 2000-2019 release (IHME cloud share linked from the GHDx record's info sheet): band 20 is 2019, a rate
    # per child a year, so x 100,000. No count layer: weighted by births, as breastfeeding is. Its Nigeria, Pakistan
    # and Philippines files carry the prevalence values in the mortality layer (a release defect), so Nigeria keeps
    # the Africa 2015 layer (see the README).
    "u5_diarrhoea_mortality_2019": dict(
        v=[tif(f"IHME_GLOBAL_DIARRHEA_2000_2019_MORT_RT_A1_S3_{x}") for x in ("MEAN", "LOWER", "UPPER")],
        band=20,
        cnt=tif(U + "D_UNDER5_MEAN"),
        rate=tif(U + "Q_UNDER5_MEAN"),
        cnt_band=18,
        scale=100_000,
        year=2019,
    ),
    # no count layer: weighted by births (LBD's under-five deaths over its probability of death, 2017)
    "exclusive_breastfeeding": dict(
        v=[tif(f"IHME_AFRICA_EBF_2000_2017_PREV_{x}", 2017) for x in ("MEAN", "LOWER", "UPPER")],
        band=1,
        cnt=tif(U + "D_UNDER5_MEAN"),
        rate=tif(U + "Q_UNDER5_MEAN"),
        cnt_band=18,
        scale=1,
        year=2017,
    ),
}

HANDLES = {}


def src(path):
    if path not in HANDLES:
        HANDLES[path] = rasterio.open(path)
    return HANDLES[path]


def read(path, band, bounds):
    """The raster's cells over ``bounds`` (on its own grid), NaN where nodata, and the window's transform."""
    r = src(path)
    w = rasterio.windows.from_bounds(*bounds, transform=r.transform).round_offsets().round_lengths()
    a = r.read(band, window=w, boundless=True, fill_value=np.nan, masked=False).astype("float64")
    a[(a < -1e30) | (a == r.nodata)] = np.nan
    return a, r.window_transform(w)


def country_bounds(geoms):
    xs = [g.bounds for g in geoms]
    minx, miny = min(x[0] for x in xs), min(x[1] for x in xs)
    maxx, maxy = max(x[2] for x in xs), max(x[3] for x in xs)
    # snap to the shared 1/24-degree grid so every layer's window covers the same cells
    f = 24
    return (np.floor(minx * f) / f, np.floor(miny * f) / f, np.ceil(maxx * f) / f, np.ceil(maxy * f) / f)


rows = []
isos = sorted({p.split("/")[-1].split("_")[0] for p in glob.glob(f"{GB}/*_ADM0.geojson")})
for iso in isos:
    feats = []
    for lvl in (0, 1, 2):
        try:
            g = json.load(open(f"{GB}/{iso}_ADM{lvl}.geojson"))
        except FileNotFoundError:
            continue
        for f in g["features"]:
            geom = shapely.geometry.shape(f["geometry"])
            if not geom.is_valid:
                geom = geom.buffer(0)
            feats.append((lvl, f["properties"].get("shapeID"), f["properties"].get("shapeName"), geom))
    if not feats:
        continue
    bounds = country_bounds([x[3] for x in feats if x[0] == 0] or [x[3] for x in feats])
    for ind, s in SPECS.items():
        if ONLY and ind not in ONLY:
            continue
        vals = [read(p, s["band"], bounds)[0] for p in s["v"]]
        cnt, transform = read(s["cnt"], s.get("cnt_band", s["band"]), bounds)
        rate, _ = read(s["rate"], s.get("cnt_band", s["band"]), bounds)
        with np.errstate(divide="ignore", invalid="ignore"):
            weight = cnt / (rate * s.get("rate_scale", 1.0))
        weight[~np.isfinite(weight) | (weight < 0)] = 0.0
        shape = vals[0].shape
        if any(v.shape != shape for v in vals) or weight.shape != shape:
            print("grid mismatch", iso, ind, [v.shape for v in vals], weight.shape, file=sys.stderr)
            continue
        for lvl, sid, name, geom in feats:
            mask = rasterio.features.geometry_mask([geom], shape, transform, invert=True, all_touched=False)
            if not mask.any():
                mask = rasterio.features.geometry_mask([geom], shape, transform, invert=True, all_touched=True)
            ok = mask & np.isfinite(vals[0]) & (weight > 0)
            if not ok.any():
                continue
            w = weight[ok]
            out = [float(np.sum(v[ok] * w) / np.sum(w)) * s["scale"] for v in vals]
            lo, hi = sorted(out[1:])
            rows.append(
                [
                    iso,
                    lvl,
                    sid,
                    name,
                    ind,
                    s["year"],
                    round(out[0], 4),
                    round(lo, 4),
                    round(hi, 4),
                    int(ok.sum()),
                    round(float(w.sum()), 1),
                ]
            )
    print(iso, len(feats), file=sys.stderr, flush=True)

with open(OUT, "w", newline="") as f:
    wr = csv.writer(f)
    wr.writerow(
        [
            "iso3",
            "admin_level",
            "shape_id",
            "shape_name",
            "indicator",
            "year",
            "value",
            "lower",
            "upper",
            "cells",
            "weight",
        ]
    )
    wr.writerows(rows)
print("rows", len(rows), file=sys.stderr)
