/**
 * The map screens around the (lazily loaded) Leaflet maps of `mapview.tsx`: the case list's map
 * view, the geopoint question's map picker, and the Deliver tab's "My work areas". What decides
 * what is drawn is `geo.ts` (pure, unit-tested); this module is the React around it.
 */

import React, {
  Suspense,
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';

import {
  buildFeatures,
  pickedAnswer,
  tileLayers,
  workAreaStatus,
  WORK_AREA_STATUSES,
} from './geo';
import type {
  LatLon,
  MapArea,
  MapFields,
  MapMarker,
  Rings,
  TileLayer,
} from './geo';
import { openCaseUrl, workAreasApiUrl } from './api';
import type { Fix } from './mapview';
import type { EntityList } from './state';

/** The Leaflet maps, loaded on first use (a chunk of their own). Exported for other surfaces. */
export const FeatureMap = React.lazy(() =>
  import(/* webpackChunkName: "connect-web-map" */ './mapview').then((m) => ({
    default: m.FeatureMap,
  })),
);
export const PointPickerMap = React.lazy(() =>
  import(/* webpackChunkName: "connect-web-map" */ './mapview').then((m) => ({
    default: m.PointPickerMap,
  })),
);

/** The base layers every map on the page uses (from the page's Mapbox token, if any). */
export const TilesContext = createContext<TileLayer[]>(tileLayers(null));

export function useTiles(token?: string | null): TileLayer[] {
  return useMemo(() => tileLayers(token), [token]);
}

function MapFallback({ className = 'h-72' }: { className?: string }) {
  return (
    <div
      className={`flex w-full items-center justify-center rounded-xl bg-slate-100 text-sm text-slate-500 ${className}`}
      aria-busy="true"
    >
      <i className="fa-solid fa-map mr-2" aria-hidden="true" /> Loading the map…
    </div>
  );
}

/** Contains a failed chunk load (offline, a deploy in between) to the map, not the whole player. */
export class MapBoundary extends React.Component<
  {
    children: React.ReactNode;
    /** What shows instead of the map when it couldn't load (a surface's own). */
    failed?: React.ReactNode;
  },
  { failed: boolean }
> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  render() {
    if (this.state.failed)
      return (
        this.props.failed ?? (
          <p
            className="rounded-xl border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900"
            role="alert"
          >
            The map couldn't be loaded. Check the connection and reload the
            page; the list still works.
          </p>
        )
      );
    return this.props.children;
  }
}

/** What `useFix` says when the position can't be had (a surface may word it its own way). */
export interface FixWords {
  unsupported: string;
  denied: string;
  notYet: string;
}

const FIX_WORDS: FixWords = {
  unsupported: "This browser can't share its location.",
  denied:
    'Location permission was refused. Allow it in the browser settings to see where you are.',
  notYet: "Your location couldn't be found yet.",
};

/** The browser's position while `active`: a watch, ended when inactive or unmounted. */
export function useFix(
  active: boolean,
  words: FixWords = FIX_WORDS,
): { fix: Fix | null; error: string } {
  const [fix, setFix] = useState<Fix | null>(null);
  const [error, setError] = useState('');
  const said = useRef(words);
  said.current = words;
  useEffect(() => {
    if (!active) return;
    if (typeof navigator === 'undefined' || !('geolocation' in navigator)) {
      setError(said.current.unsupported);
      return;
    }
    setError('');
    const id = navigator.geolocation.watchPosition(
      (pos) =>
        setFix({
          lat: pos.coords.latitude,
          lon: pos.coords.longitude,
          accuracy: pos.coords.accuracy ?? null,
          altitude: pos.coords.altitude ?? null,
        }),
      (err) =>
        setError(
          err.code === err.PERMISSION_DENIED
            ? said.current.denied
            : said.current.notYet,
        ),
      { enableHighAccuracy: true, timeout: 30000, maximumAge: 10000 },
    );
    return () => navigator.geolocation.clearWatch(id);
  }, [active]);
  return { fix, error };
}

function LocateButton({
  active,
  onClick,
  label = 'My location',
}: {
  active: boolean;
  onClick: () => void;
  label?: string;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={active}
      className={`inline-flex min-h-11 items-center gap-2 rounded-xl border px-3 text-sm font-semibold ${active ? 'border-blue-300 bg-blue-50 text-blue-800' : 'border-slate-300 bg-white text-slate-700'}`}
    >
      <i className="fa-solid fa-location-crosshairs" aria-hidden="true" />
      {label}
    </button>
  );
}

// ---------------------------------------------------------------------------
// The case list's map view
// ---------------------------------------------------------------------------

/** The cases most a map shows (Formplayer's largest page). */
export const MAP_CASES = 100;

/**
 * The case list map's data, shared by every surface's map view: the list's first `MAP_CASES`
 * cases (loaded with the same search when the list has more than one page), what of them is on
 * the map, and how many. `failedText` is said when the load fails without a message of its own.
 */
export function useCaseMap(
  list: EntityList,
  fields: MapFields,
  shown: number[],
  loadAll: () => Promise<EntityList>,
  failedText = "The cases couldn't be loaded for the map.",
): {
  all: EntityList | null;
  failed: string;
  features: { markers: MapMarker[]; areas: MapArea[] };
  total: number;
  located: Set<string>;
} {
  const [all, setAll] = useState<EntityList | null>(
    (list.pageCount ?? 0) > 1 ? null : list,
  );
  const [failed, setFailed] = useState('');
  const load = useRef(loadAll);
  load.current = loadAll;
  const failedWords = useRef(failedText);
  failedWords.current = failedText;

  useEffect(() => {
    if ((list.pageCount ?? 0) <= 1) {
      setAll(list);
      return;
    }
    let live = true;
    setAll(null);
    setFailed('');
    load
      .current()
      .then((l) => live && setAll(l))
      .catch((e) => live && setFailed((e && e.message) || failedWords.current));
    return () => {
      live = false;
    };
  }, [list]);

  const features = useMemo(
    () =>
      all
        ? buildFeatures(all, fields, shown)
        : { markers: [] as MapMarker[], areas: [] as MapArea[] },
    [all, fields, shown],
  );
  const total = all?.entities?.length ?? 0;
  const located = new Set([
    ...features.markers.map((m) => m.id),
    ...features.areas.map((a) => a.id),
  ]);
  return { all, failed, features, total, located };
}

export function CaseMapPanel({
  list,
  fields,
  shown,
  headers,
  loadAll,
  onOpen,
  busy,
}: {
  list: EntityList;
  fields: MapFields;
  shown: number[];
  headers: string[];
  /** The list's first `MAP_CASES` cases (same search), for a list of more than one page. */
  loadAll: () => Promise<EntityList>;
  onOpen: (caseId: string) => void;
  busy: boolean;
}) {
  const tiles = useContext(TilesContext);
  const { all, failed, features, total, located } = useCaseMap(
    list,
    fields,
    shown,
    loadAll,
  );
  const [selected, setSelected] = useState<string | null>(null);
  const [locating, setLocating] = useState(false);
  const { fix, error: fixError } = useFix(locating);
  const entity = selected
    ? (all?.entities || []).find((e) => e.id === selected)
    : undefined;
  const cols = shown.filter(
    (i) => i !== fields.location && i !== fields.boundary && i !== fields.color,
  );
  const cell = (v: unknown) =>
    v === null || v === undefined || typeof v === 'object' ? '' : String(v);

  return (
    <div className="space-y-2" data-testid="cw-case-map">
      {failed ? (
        <p
          className="rounded-xl border border-red-200 bg-red-50 p-3 text-sm text-red-900"
          role="alert"
        >
          {failed}
        </p>
      ) : !all ? (
        <MapFallback className="h-[60vh] min-h-80" />
      ) : (
        <MapBoundary>
          <Suspense fallback={<MapFallback className="h-[60vh] min-h-80" />}>
            <FeatureMap
              markers={features.markers}
              areas={features.areas}
              selectedId={selected}
              onSelect={setSelected}
              tiles={tiles}
              fix={fix}
              className="h-[60vh] min-h-80"
            />
          </Suspense>
        </MapBoundary>
      )}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm text-slate-600" aria-live="polite">
          {all
            ? `${located.size} of ${total} case${total === 1 ? '' : 's'} on the map${(all.pageCount ?? 0) > 1 ? ` (the first ${MAP_CASES}; search to narrow)` : ''}.`
            : 'Loading cases…'}
        </p>
        <LocateButton
          active={locating}
          onClick={() => setLocating((v) => !v)}
        />
      </div>
      {fixError && locating && (
        <p className="text-sm text-amber-800" role="status">
          {fixError}
        </p>
      )}
      {entity && (
        <div
          className="rounded-xl bg-white p-4 shadow-sm ring-2 ring-indigo-600"
          data-testid="cw-map-selected"
        >
          <div className="flex items-start justify-between gap-2">
            <p className="min-w-0 text-base font-semibold">
              {cell(entity.data?.[cols[0]]) || 'Case'}
            </p>
            <button
              type="button"
              onClick={() => setSelected(null)}
              aria-label="Close"
              className="-m-2 h-11 w-11 shrink-0 text-slate-500"
            >
              <i className="fa-solid fa-xmark" aria-hidden="true" />
            </button>
          </div>
          {cols.length > 1 && (
            <dl className="mt-1 grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-sm">
              {cols.slice(1).map((c) =>
                cell(entity.data?.[c]) ? (
                  <React.Fragment key={c}>
                    <dt className="text-slate-500">{headers[c]}</dt>
                    <dd className="min-w-0 truncate text-slate-800">
                      {cell(entity.data?.[c])}
                    </dd>
                  </React.Fragment>
                ) : null,
              )}
            </dl>
          )}
          <button
            type="button"
            disabled={busy}
            onClick={() => onOpen(entity.id)}
            className="mt-3 min-h-12 w-full rounded-xl bg-indigo-700 px-4 font-semibold text-white disabled:opacity-60"
            data-testid="cw-map-open"
          >
            Open{' '}
            <i className="fa-solid fa-arrow-right ml-1" aria-hidden="true" />
          </button>
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// The geopoint question's map
// ---------------------------------------------------------------------------

/**
 * Place the point on a map (tap, or drag the pin), with the GPS fix and its accuracy circle shown.
 * "Use this point" saves it the way the phone's map picker does (`geo.pickedAnswer`: accuracy 10).
 */
/**
 * The geopoint map picker's state, shared by every surface's picker: the point (tap or drag), the
 * live GPS fix, and "move to my GPS" (puts the point on the fix and centres the map on it).
 */
export function usePointPicker(
  initial: LatLon | null,
  words?: FixWords,
): {
  point: LatLon | null;
  setPoint: (p: LatLon) => void;
  recenter: number;
  fix: Fix | null;
  error: string;
  toFix: () => void;
} {
  const [point, setPoint] = useState<LatLon | null>(initial);
  const [recenter, setRecenter] = useState(0);
  const { fix, error } = useFix(true, words);
  const toFix = useCallback(() => {
    if (fix) setPoint([fix.lat, fix.lon]);
    setRecenter((n) => n + 1);
  }, [fix]);
  return { point, setPoint, recenter, fix, error, toFix };
}

export function GeoMapPicker({
  initial,
  altitude,
  onUse,
  onCancel,
  busy,
}: {
  initial: LatLon | null;
  altitude: number;
  onUse: (answer: number[]) => void;
  onCancel: () => void;
  busy: boolean;
}) {
  const tiles = useContext(TilesContext);
  const {
    point,
    setPoint,
    recenter,
    fix,
    error,
    toFix: useFixHere,
  } = usePointPicker(initial);
  return (
    <div className="space-y-2" data-testid="cw-geo-map">
      <p className="text-sm text-slate-600">
        Tap the map to place the point, or drag the red pin.
      </p>
      <MapBoundary>
        <Suspense fallback={<MapFallback />}>
          <PointPickerMap
            point={point}
            fix={fix}
            onMove={(lat, lon) => setPoint([lat, lon])}
            tiles={tiles}
            recenter={recenter}
          />
        </Suspense>
      </MapBoundary>
      <p className="text-xs text-slate-500" aria-live="polite">
        {fix
          ? `Your GPS: ±${Math.round(fix.accuracy || 0)} m.`
          : error || 'Finding your GPS position…'}
        {point && ` Point: ${point[0].toFixed(6)}, ${point[1].toFixed(6)}.`}
      </p>
      <button
        type="button"
        disabled={!point || busy}
        onClick={() =>
          point && onUse(pickedAnswer(point[0], point[1], altitude))
        }
        className="min-h-12 w-full rounded-xl bg-indigo-700 px-4 font-semibold text-white disabled:opacity-50"
        data-testid="cw-geo-map-use"
      >
        Use this point
      </button>
      <div className="flex items-center justify-between gap-2">
        <LocateButton
          active={false}
          onClick={useFixHere}
          label="Move to my GPS"
        />
        <button
          type="button"
          onClick={onCancel}
          className="min-h-11 px-3 text-sm font-medium text-slate-600 underline"
        >
          Cancel
        </button>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// "My work areas" (the Deliver tab)
// ---------------------------------------------------------------------------

export interface WorkArea {
  case_id: string;
  name: string;
  status: string;
  centroid: LatLon | null;
  polygons: Rings[];
  expected_visit_count: number | null;
  building_count: number | null;
  ward?: string;
  lga?: string;
  state?: string;
  group?: string;
}

/** A work area status's name and colour (`geo.workAreaStatus`, or a surface's own). */
export type StatusLook = (status: unknown) => { label: string; color: string };

/** Work areas as map features: a polygon coloured by status, labelled at its centre (or a pin). */
export function workAreaFeatures(
  areas: WorkArea[],
  statusOf: StatusLook = workAreaStatus,
): {
  markers: MapMarker[];
  areas: MapArea[];
} {
  const markers: MapMarker[] = [];
  const shapes: MapArea[] = [];
  for (const a of areas) {
    const { label, color } = statusOf(a.status);
    if (a.polygons && a.polygons.length)
      shapes.push({
        id: a.case_id,
        polygons: a.polygons,
        color,
        title: a.name,
        subtitle: label,
        label: a.name,
      });
    else if (a.centroid)
      markers.push({
        id: a.case_id,
        lat: a.centroid[0],
        lon: a.centroid[1],
        title: a.name,
        subtitle: label,
        color,
      });
  }
  return { markers, areas: shapes };
}

/** How many areas are in each status, in the order the legend shows them. */
export function statusCounts(
  areas: WorkArea[],
  statusOf: StatusLook = workAreaStatus,
): Array<{
  status: string;
  label: string;
  color: string;
  count: number;
}> {
  const counts = new Map<string, number>();
  for (const a of areas) {
    const k = String(a.status || '').toUpperCase();
    counts.set(k, (counts.get(k) || 0) + 1);
  }
  const order = Object.keys(WORK_AREA_STATUSES);
  return [...counts.entries()]
    .sort(
      ([a], [b]) => (order.indexOf(a) + 1 || 99) - (order.indexOf(b) + 1 || 99),
    )
    .map(([status, count]) => ({ status, count, ...statusOf(status) }));
}

/** What a work-areas load says when it fails without a message of its own. */
export interface WorkAreaWords {
  failed: string;
  wrong: string;
}

const WORK_AREA_WORDS: WorkAreaWords = {
  failed: "Your work areas couldn't be loaded.",
  wrong: 'Something went wrong.',
};

/** The worker's work areas for an opportunity (null while loading), shared by every surface. */
export function useWorkAreas(
  opportunityId: string,
  words: WorkAreaWords = WORK_AREA_WORDS,
): { data: WorkArea[] | null; error: string } {
  // The URL is built from a fixed route (api.ts), never taken from the page.
  const url = workAreasApiUrl(opportunityId);
  const [data, setData] = useState<WorkArea[] | null>(null);
  const [error, setError] = useState('');
  const said = useRef(words);
  said.current = words;
  useEffect(() => {
    let live = true;
    fetch(url, {
      credentials: 'same-origin',
      headers: { Accept: 'application/json' },
    })
      .then(async (r) => {
        const body = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(body?.error?.message || said.current.failed);
        if (live)
          setData(Array.isArray(body.work_areas) ? body.work_areas : []);
      })
      .catch((e) => live && setError(e.message || said.current.wrong));
    return () => {
      live = false;
    };
  }, [url]);
  return { data, error };
}

export function WorkAreasHome({ opportunityId }: { opportunityId: string }) {
  // Both URLs are built from fixed routes (api.ts), never taken from the page.
  const { data, error } = useWorkAreas(opportunityId);
  const [selected, setSelected] = useState<string | null>(null);
  const [locating, setLocating] = useState(false);
  const [view, setView] = useState<'map' | 'list'>('map');
  const { fix } = useFix(locating);
  const tiles = useContext(TilesContext);

  const features = useMemo(() => workAreaFeatures(data || []), [data]);
  if (error)
    return (
      <p
        className="rounded-xl border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900"
        role="status"
      >
        {error}
      </p>
    );
  if (data === null)
    return (
      <p className="sr-only" aria-live="polite">
        Looking for your work areas…
      </p>
    );
  if (!data.length) return null; // no microplanning: nothing to show
  const area = data.find((a) => a.case_id === selected);
  const counts = statusCounts(data);
  const caseUrl = (id: string) => openCaseUrl(opportunityId, id);
  return (
    <section className="space-y-2" data-testid="cw-work-areas">
      <div className="flex items-center justify-between gap-2">
        <h2 className="text-base font-semibold">My work areas</h2>
        <div
          role="group"
          aria-label="Show work areas as"
          className="inline-flex rounded-lg bg-slate-100 p-0.5"
        >
          {(['map', 'list'] as const).map((v) => (
            <button
              key={v}
              type="button"
              aria-pressed={view === v}
              onClick={() => setView(v)}
              className={`min-h-10 rounded-md px-3 text-sm font-medium ${view === v ? 'bg-white text-indigo-800 shadow-sm' : 'text-slate-600'}`}
            >
              {v === 'map' ? 'Map' : 'List'}
            </button>
          ))}
        </div>
      </div>
      <ul className="flex flex-wrap gap-1.5" aria-label="Work areas by status">
        {counts.map((c) => (
          <li
            key={c.status}
            className="inline-flex items-center gap-1.5 rounded-full bg-white px-2.5 py-1 text-xs font-medium text-slate-700 shadow-sm"
          >
            <span
              className="h-2.5 w-2.5 rounded-full"
              style={{ background: c.color }}
              aria-hidden="true"
            />
            {c.label}: {c.count}
          </li>
        ))}
      </ul>
      {view === 'map' ? (
        <>
          <MapBoundary>
            <Suspense fallback={<MapFallback className="h-80" />}>
              <FeatureMap
                markers={features.markers}
                areas={features.areas}
                selectedId={selected}
                onSelect={setSelected}
                tiles={tiles}
                fix={fix}
                showLabels
                className="h-80"
              />
            </Suspense>
          </MapBoundary>
          <div className="flex justify-end">
            <LocateButton
              active={locating}
              onClick={() => setLocating((v) => !v)}
            />
          </div>
          {area && (
            <WorkAreaCard
              area={area}
              href={caseUrl(area.case_id)}
              onClose={() => setSelected(null)}
            />
          )}
        </>
      ) : (
        <ul className="space-y-2">
          {data.map((a) => (
            <li key={a.case_id}>
              <WorkAreaCard area={a} href={caseUrl(a.case_id)} />
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function WorkAreaCard({
  area,
  href,
  onClose,
}: {
  area: WorkArea;
  href: string;
  onClose?: () => void;
}) {
  const status = workAreaStatus(area.status);
  const where = [area.ward, area.lga, area.state].filter(Boolean).join(', ');
  return (
    <div
      className={`rounded-xl bg-white p-4 shadow-sm ${onClose ? 'ring-2 ring-indigo-600' : ''}`}
      data-testid="cw-work-area"
    >
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <p className="truncate text-base font-semibold">{area.name}</p>
          {where && <p className="truncate text-xs text-slate-500">{where}</p>}
        </div>
        <span
          className="inline-flex shrink-0 items-center gap-1.5 rounded-full px-2 py-0.5 text-xs font-semibold text-white"
          style={{ background: status.color }}
        >
          {status.label}
        </span>
        {onClose && (
          <button
            type="button"
            onClick={onClose}
            aria-label="Close"
            className="-m-2 h-11 w-11 shrink-0 text-slate-500"
          >
            <i className="fa-solid fa-xmark" aria-hidden="true" />
          </button>
        )}
      </div>
      <dl className="mt-2 grid grid-cols-2 gap-2 text-sm">
        <div>
          <dt className="text-xs text-slate-500">Expected visits</dt>
          <dd className="font-semibold">{area.expected_visit_count ?? '—'}</dd>
        </div>
        <div>
          <dt className="text-xs text-slate-500">Buildings</dt>
          <dd className="font-semibold">{area.building_count ?? '—'}</dd>
        </div>
      </dl>
      <a
        href={href}
        className="mt-3 inline-flex min-h-12 w-full items-center justify-center gap-2 rounded-xl bg-indigo-700 px-4 font-semibold text-white"
        data-testid="cw-work-area-open"
      >
        Open in the app{' '}
        <i className="fa-solid fa-arrow-right" aria-hidden="true" />
      </a>
    </div>
  );
}
