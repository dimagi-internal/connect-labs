/**
 * Maps in the player: reading locations and boundaries out of a case list, and the pure parts of
 * drawing them (clusters, bounds, tile layers). No Leaflet here — the map itself is `mapview.tsx`,
 * loaded only when a map is shown, so the player bundle doesn't grow. Unit-tested (geo.test.js).
 *
 * Which column is what — the phone's rules (commcare-android `gis/EntityMapUtils.kt`), as far as
 * Formplayer's case list response carries them:
 *
 * - **Location**: the first column whose template form is `address` — Formplayer's
 *   `styles[i].displayFormat === "Address"` (commcare-core `Style`), the same test HQ Web Apps'
 *   case-list map uses. The value is "lat lon [alt acc]"; only lat and lon are read.
 * - **Popup**: the first `address-popup` column (`displayFormat "AddressPopup"`), as HQ shows it.
 * - **Boundary**: the phone's `geo_boundary` form (and `geo_boundary_color_hex` for its colour).
 *   Formplayer drops those forms (`Style` has no case for them: `displayFormat` is null), so the
 *   column is recognised by its content instead — every non-empty value a "lat lon lat lon …" ring
 *   (the phone's format, and Connect's `bounding_box` case property) or a WKT polygon (Connect's
 *   `bounding_box_wkt`) — preferring a header that says so. A colour column likewise: every value
 *   a `#RRGGBB` / `#AARRGGBB` colour.
 * - A list with no `address` column but a column headed like a location ("GPS", "Location",
 *   "Centroid", …) whose every value is a point is mapped from that column too.
 */

export type LatLon = [number, number];
/** A polygon: its outer ring, then any holes. Each ring is closed (last point = first). */
export type Polygon = LatLon[];
export type Rings = Polygon[];

export interface MapFields {
  location: number | null;
  popup: number | null;
  boundary: number | null;
  color: number | null;
}

export interface MapMarker {
  id: string;
  lat: number;
  lon: number;
  title: string;
  subtitle: string;
  color?: string;
}

export interface MapArea {
  id: string;
  /** One entry per polygon (a MULTIPOLYGON has several); each is [outer ring, ...holes]. */
  polygons: Rings[];
  color: string;
  title: string;
  subtitle: string;
  label?: string;
}

const NUM = /^[-+]?(\d+(\.\d*)?|\.\d+)([eE][-+]?\d+)?$/;

function inRange(lat: number, lon: number): boolean {
  return (
    Number.isFinite(lat) &&
    Number.isFinite(lon) &&
    Math.abs(lat) <= 90 &&
    Math.abs(lon) <= 180
  );
}

function numbers(text: string): number[] | null {
  const parts = text
    .trim()
    .split(/[\s,]+/)
    .filter(Boolean);
  if (!parts.length || !parts.every((p) => NUM.test(p))) return null;
  return parts.map(Number);
}

/** "lat lon [alt acc]" (a CommCare geopoint) → [lat, lon]; null for anything else, or 0 0. */
export function parsePoint(value: unknown): LatLon | null {
  if (typeof value !== 'string' || !value.trim()) return null;
  const n = numbers(value);
  if (!n || n.length < 2 || n.length > 4) return null;
  const [lat, lon] = n;
  if (!inRange(lat, lon) || (lat === 0 && lon === 0)) return null;
  return [lat, lon];
}

function closeRing(ring: LatLon[]): LatLon[] | null {
  const pts = ring.slice();
  const [f, l] = [pts[0], pts[pts.length - 1]];
  if (f[0] !== l[0] || f[1] !== l[1]) pts.push([f[0], f[1]]);
  return pts.length >= 4 ? pts : null; // at least three distinct vertices, closed
}

/**
 * The phone's boundary format and Connect's `bounding_box`: "lat1 lon1 lat2 lon2 …", at least
 * three vertices (`PolygonUtils.createPolygon`), closed if it isn't already.
 */
export function parseRing(value: unknown): LatLon[] | null {
  if (typeof value !== 'string') return null;
  const n = numbers(value);
  if (!n || n.length < 6 || n.length % 2) return null;
  const ring: LatLon[] = [];
  for (let i = 0; i < n.length; i += 2) {
    if (!inRange(n[i], n[i + 1])) return null;
    ring.push([n[i], n[i + 1]]);
  }
  return closeRing(ring);
}

/** WKT "lon lat" pairs ("x y", "x y z") in one ring's text → a closed [lat, lon] ring. */
function wktRing(text: string): LatLon[] | null {
  const ring: LatLon[] = [];
  for (const pair of text.split(',')) {
    const n = numbers(pair.replace(/,/g, ' '));
    if (!n || n.length < 2 || n.length > 4) return null;
    const [lon, lat] = n;
    if (!inRange(lat, lon)) return null;
    ring.push([lat, lon]);
  }
  return ring.length ? closeRing(ring) : null;
}

/** The parenthesised groups at the top level of `text` (which starts inside the outer "("). */
function groups(text: string): string[] | null {
  const out: string[] = [];
  let depth = 0;
  let start = -1;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (c === '(') {
      if (depth === 0) start = i + 1;
      depth++;
    } else if (c === ')') {
      depth--;
      if (depth < 0) return null;
      if (depth === 0) out.push(text.slice(start, i));
    }
  }
  return depth === 0 ? out : null;
}

/** WKT POLYGON / MULTIPOLYGON (Connect's `bounding_box_wkt`) → polygons of [lat, lon] rings. */
export function parseWkt(value: unknown): Rings[] | null {
  if (typeof value !== 'string') return null;
  const m =
    /^\s*(?:SRID=\d+;\s*)?(MULTIPOLYGON|POLYGON)\s*(?:Z|M|ZM)?\s*\((.*)\)\s*$/is.exec(
      value,
    );
  if (!m) return null;
  const kind = m[1].toUpperCase();
  const toRings = (body: string): Rings | null => {
    const parts = groups(body);
    if (!parts || !parts.length) return null;
    const rings: Rings = [];
    for (const p of parts) {
      const r = wktRing(p);
      if (!r) return null;
      rings.push(r);
    }
    return rings;
  };
  if (kind === 'POLYGON') {
    const rings = toRings(m[2]);
    return rings ? [rings] : null;
  }
  const polys = groups(m[2]);
  if (!polys || !polys.length) return null;
  const out: Rings[] = [];
  for (const p of polys) {
    const rings = toRings(p);
    if (!rings) return null;
    out.push(rings);
  }
  return out;
}

/** A boundary value in either format → polygons, or null. */
export function parseBoundary(value: unknown): Rings[] | null {
  const wkt = parseWkt(value);
  if (wkt) return wkt;
  const ring = parseRing(value);
  return ring ? [[ring]] : null;
}

/** "#RRGGBB" or Android's "#AARRGGBB" → "#rrggbb"; null otherwise. */
export function parseColor(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  const m = /^\s*#?([0-9a-f]{6}|[0-9a-f]{8})\s*$/i.exec(value);
  if (!m) return null;
  const hex = m[1].toLowerCase();
  return `#${hex.length === 8 ? hex.slice(2) : hex}`;
}

interface ListLike {
  headers?: string[];
  styles?: Array<{ displayFormat?: string | null } | null>;
  entities?: Array<{ id: string; data: unknown[] }>;
}

const BOUNDARY_HEADER = /boundar|bounding|polygon|outline|shape|area/i;
const COLOR_HEADER = /colou?r/i;
const LOCATION_HEADER =
  /\b(gps|location|centroid|coordinates?|geo ?point|lat(itude)?[ /,]*lon)/i;

/** Of the columns, the one every non-empty value of which `test` accepts (preferring `header`). */
function columnWhere(
  list: ListLike,
  test: (v: unknown) => boolean,
  header: RegExp,
  skip: Array<number | null>,
): number | null {
  const entities = list.entities || [];
  const width = Math.max(
    list.headers?.length || 0,
    ...entities.map((e) => e.data?.length || 0),
  );
  const candidates: number[] = [];
  for (let i = 0; i < width; i++) {
    if (skip.includes(i)) continue;
    let seen = 0;
    let ok = true;
    for (const e of entities) {
      const v = e.data?.[i];
      if (v === null || v === undefined || String(v).trim() === '') continue;
      seen++;
      if (!test(v)) {
        ok = false;
        break;
      }
    }
    if (ok && seen > 0) candidates.push(i);
  }
  const named = candidates.find((i) => header.test(list.headers?.[i] || ''));
  return named ?? candidates[0] ?? null;
}

/** Which columns of a case list hold a location, its popup, a boundary and its colour. */
export function mapFields(list: ListLike): MapFields {
  const styles = list.styles || [];
  const fmt = (i: number) => styles[i]?.displayFormat || null;
  let location: number | null = null;
  let popup: number | null = null;
  styles.forEach((_, i) => {
    if (location === null && fmt(i) === 'Address') location = i;
    if (popup === null && fmt(i) === 'AddressPopup') popup = i;
  });
  const boundary = columnWhere(
    list,
    (v) => parseBoundary(v) !== null,
    BOUNDARY_HEADER,
    [location, popup],
  );
  const color = columnWhere(list, (v) => parseColor(v) !== null, COLOR_HEADER, [
    location,
    popup,
    boundary,
  ]);
  if (location === null) {
    const guess = columnWhere(
      list,
      (v) => parsePoint(v) !== null,
      LOCATION_HEADER,
      [popup, boundary, color],
    );
    if (guess !== null && LOCATION_HEADER.test(list.headers?.[guess] || ''))
      location = guess;
  }
  return { location, popup, boundary, color };
}

/** Whether the list can be shown on a map at all (the List / Map toggle appears). */
export function hasMap(fields: MapFields): boolean {
  return fields.location !== null || fields.boundary !== null;
}

function text(v: unknown): string {
  if (v === null || v === undefined || typeof v === 'object') return '';
  return String(v).trim();
}

export const DEFAULT_AREA_COLOR = '#4f46e5';

/**
 * Markers and areas for a case list: a marker per case with a location, an area per case with a
 * boundary. Title and subtitle are the first two shown columns (the phone's marker title and
 * snippet); a popup column, if any, is the subtitle instead.
 */
export function buildFeatures(
  list: ListLike,
  fields: MapFields,
  shown: number[],
): { markers: MapMarker[]; areas: MapArea[] } {
  const markers: MapMarker[] = [];
  const areas: MapArea[] = [];
  const columns = shown.filter(
    (i) => i !== fields.location && i !== fields.boundary && i !== fields.color,
  );
  for (const e of list.entities || []) {
    const data = e.data || [];
    const title = text(data[columns[0]]) || 'Case';
    const subtitle =
      fields.popup !== null
        ? text(data[fields.popup])
        : columns
            .slice(1, 3)
            .map((i) => text(data[i]))
            .filter(Boolean)
            .join(' · ');
    const color = fields.color !== null ? parseColor(data[fields.color]) : null;
    if (fields.location !== null) {
      const p = parsePoint(data[fields.location]);
      if (p)
        markers.push({
          id: e.id,
          lat: p[0],
          lon: p[1],
          title,
          subtitle,
          ...(color ? { color } : {}),
        });
    }
    if (fields.boundary !== null) {
      const polygons = parseBoundary(data[fields.boundary]);
      if (polygons)
        areas.push({
          id: e.id,
          polygons,
          color: color || DEFAULT_AREA_COLOR,
          title,
          subtitle,
        });
    }
  }
  return { markers, areas };
}

/** The mean of a polygon's outer ring (closing point excluded): where the phone puts its marker. */
export function ringCenter(ring: LatLon[]): LatLon {
  const pts =
    ring.length > 1 &&
    ring[0][0] === ring[ring.length - 1][0] &&
    ring[0][1] === ring[ring.length - 1][1]
      ? ring.slice(0, -1)
      : ring;
  const lat = pts.reduce((s, p) => s + p[0], 0) / pts.length;
  const lon = pts.reduce((s, p) => s + p[1], 0) / pts.length;
  return [lat, lon];
}

/** [[south, west], [north, east]] around every point given; null when there are none. */
export function boundsOf(points: LatLon[]): [LatLon, LatLon] | null {
  if (!points.length) return null;
  let [s, w, n, e] = [90, 180, -90, -180];
  for (const [lat, lon] of points) {
    s = Math.min(s, lat);
    n = Math.max(n, lat);
    w = Math.min(w, lon);
    e = Math.max(e, lon);
  }
  return [
    [s, w],
    [n, e],
  ];
}

export function featurePoints(
  markers: MapMarker[],
  areas: MapArea[],
): LatLon[] {
  const pts: LatLon[] = markers.map((m) => [m.lat, m.lon]);
  for (const a of areas) for (const poly of a.polygons) pts.push(...poly[0]);
  return pts;
}

/** Web Mercator pixel position at a zoom level (256 px tiles). */
export function project(
  lat: number,
  lon: number,
  zoom: number,
): [number, number] {
  const scale = 256 * 2 ** zoom;
  const s = Math.sin(
    (Math.max(-85.0511, Math.min(85.0511, lat)) * Math.PI) / 180,
  );
  return [
    ((lon + 180) / 360) * scale,
    (0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI)) * scale,
  ];
}

export interface Cluster {
  lat: number;
  lon: number;
  ids: string[];
}

/** Below this many markers nothing is clustered. */
export const CLUSTER_MIN = 25;

/**
 * Markers grouped into clusters for a zoom level: a grid of `cellPx` screen pixels, each cell with
 * more than one marker becomes one cluster at their mean position. Single markers stay markers.
 */
export function clusterMarkers(
  markers: MapMarker[],
  zoom: number,
  cellPx = 64,
): { singles: MapMarker[]; clusters: Cluster[] } {
  if (markers.length < CLUSTER_MIN) return { singles: markers, clusters: [] };
  const cells = new Map<string, MapMarker[]>();
  for (const m of markers) {
    const [x, y] = project(m.lat, m.lon, zoom);
    const k = `${Math.floor(x / cellPx)}:${Math.floor(y / cellPx)}`;
    const cell = cells.get(k);
    if (cell) cell.push(m);
    else cells.set(k, [m]);
  }
  const singles: MapMarker[] = [];
  const clusters: Cluster[] = [];
  for (const cell of cells.values()) {
    if (cell.length === 1) singles.push(cell[0]);
    else
      clusters.push({
        lat: cell.reduce((s, m) => s + m.lat, 0) / cell.length,
        lon: cell.reduce((s, m) => s + m.lon, 0) / cell.length,
        ids: cell.map((m) => m.id),
      });
  }
  return { singles, clusters };
}

// ---------------------------------------------------------------------------
// Tiles
// ---------------------------------------------------------------------------

export interface TileLayer {
  name: string;
  url: string;
  attribution: string;
  tileSize: number;
  zoomOffset: number;
  maxZoom: number;
}

const MAPBOX_ATTRIBUTION =
  '© <a href="https://www.mapbox.com/about/maps/">Mapbox</a> © <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>';

/**
 * The base layers: Mapbox streets and satellite (raster tiles, as HQ Web Apps' map) when labs has
 * a Mapbox token — a public `pk.` token every labs map page already ships — else OpenStreetMap's
 * own tiles, map only.
 */
export function tileLayers(mapboxToken?: string | null): TileLayer[] {
  const token = (mapboxToken || '').trim();
  if (token) {
    const style = (id: string) =>
      `https://api.mapbox.com/styles/v1/mapbox/${id}/tiles/512/{z}/{x}/{y}@2x?access_token=${encodeURIComponent(token)}`;
    return [
      {
        name: 'Map',
        url: style('streets-v12'),
        attribution: MAPBOX_ATTRIBUTION,
        tileSize: 512,
        zoomOffset: -1,
        maxZoom: 20,
      },
      {
        name: 'Satellite',
        url: style('satellite-streets-v12'),
        attribution: MAPBOX_ATTRIBUTION,
        tileSize: 512,
        zoomOffset: -1,
        maxZoom: 20,
      },
    ];
  }
  return [
    {
      name: 'Map',
      url: 'https://tile.openstreetmap.org/{z}/{x}/{y}.png',
      attribution:
        '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
      tileSize: 256,
      zoomOffset: 0,
      maxZoom: 19,
    },
  ];
}

// ---------------------------------------------------------------------------
// The List / Map toggle
// ---------------------------------------------------------------------------

export const VIEW_KEY = 'cw-case-view';
export type CaseView = 'list' | 'map';

/** The view a case list opens in: the list unless this device last chose the map (and one exists). */
export function initialView(
  available: boolean,
  stored: string | null,
): CaseView {
  return available && stored === 'map' ? 'map' : 'list';
}

export function storedView(): string | null {
  try {
    return window.localStorage.getItem(VIEW_KEY);
  } catch {
    return null;
  }
}

export function storeView(view: CaseView): void {
  try {
    window.localStorage.setItem(VIEW_KEY, view);
  } catch {
    /* private mode: not remembered */
  }
}

// ---------------------------------------------------------------------------
// A geopoint picked on a map
// ---------------------------------------------------------------------------

/**
 * The answer for a point placed on the map: [lat, lon, altitude, accuracy]. The phone
 * (`GeoPointMapActivity`) records a map-picked point with accuracy 10 and leaves the altitude as it
 * was (0 for a new point), so the app's own accuracy checks see what they would on Android.
 */
export const PICKED_ACCURACY = 10;

export function pickedAnswer(lat: number, lon: number, altitude = 0): number[] {
  const round = (n: number, d: number) => Number(n.toFixed(d));
  return [
    round(lat, 7),
    round(lon, 7),
    round(altitude || 0, 2),
    PICKED_ACCURACY,
  ];
}

/** A geopoint answer's altitude (third value), or 0. */
export function answerAltitude(answer: unknown): number {
  const parts = Array.isArray(answer)
    ? answer.map(Number)
    : typeof answer === 'string'
      ? answer.trim().split(/\s+/).map(Number)
      : [];
  return Number.isFinite(parts[2]) ? parts[2] : 0;
}

// ---------------------------------------------------------------------------
// Connect work areas (`work-area` cases; commcare-connect microplanning)
// ---------------------------------------------------------------------------

export const WORK_AREA_STATUSES: Record<
  string,
  { label: string; color: string }
> = {
  NOT_VISITED: { label: 'Not visited', color: '#2563eb' },
  VISITED: { label: 'Visited', color: '#d97706' },
  EXPECTED_VISIT_REACHED: { label: 'Visits complete', color: '#16a34a' },
  REQUEST_FOR_INACCESSIBLE: {
    label: 'Inaccessible (requested)',
    color: '#ea580c',
  },
  INACCESSIBLE: { label: 'Inaccessible', color: '#dc2626' },
  EXCLUDED: { label: 'Excluded', color: '#64748b' },
  UNASSIGNED: { label: 'Unassigned', color: '#94a3b8' },
};

export function workAreaStatus(status: unknown): {
  label: string;
  color: string;
} {
  const key = String(status || '').toUpperCase();
  return (
    WORK_AREA_STATUSES[key] || {
      label: key ? key.replace(/_/g, ' ').toLowerCase() : 'Unknown',
      color: '#64748b',
    }
  );
}
