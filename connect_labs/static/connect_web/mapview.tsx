/**
 * The player's maps, on Leaflet. Loaded on demand (`maps.tsx` imports this module with `import()`),
 * so Leaflet and its CSS are a separate chunk that only a screen showing a map downloads.
 *
 * Why Leaflet (not mapbox-gl, which labs' dashboards use): ~40 KB gzipped against ~450 KB, no
 * WebGL (a low-end phone without it still gets a map), raster tiles a phone's browser caches, and
 * no blob: workers for the CSP to allow. HQ Web Apps' case-list map is Leaflet too, on the same
 * Mapbox raster tiles. Everything that isn't drawing is in `geo.ts` and unit-tested there.
 */

import L from 'leaflet';
import 'leaflet/dist/leaflet.css';
import React, { useEffect, useRef } from 'react';

import {
  boundsOf,
  clusterMarkers,
  featurePoints,
  project,
  ringCenter,
} from './geo';
import type { LatLon, MapArea, MapMarker, TileLayer } from './geo';

export interface Fix {
  lat: number;
  lon: number;
  accuracy: number | null;
  altitude?: number | null;
}

/**
 * How a surface draws its maps: the pins, clusters, selection, the worker's own position, the area
 * labels and the map's frame. `DEFAULT_LOOK` is connect-default's (unchanged); Aiki passes its own
 * (aiki/AikiMaps.tsx). Only colours, sizes and class names: what is drawn and how it behaves is
 * the same for every surface.
 */
export interface MapLook {
  /** A case's pin when it has no colour of its own. */
  pin: string;
  /** The selected pin and the selected area's outline. */
  selected: string;
  /** The geopoint picker's pin. */
  pickPin: string;
  pinSize: number;
  selectedPinSize: number;
  /** `pinIcon`'s SVG for a pin of `color` and `size` (px). */
  pinSvg: (color: string, size: number) => string;
  /** The cluster bubble's inline style (count, size), the count drawn inside it. */
  clusterStyle: (size: number) => string;
  fixStroke: string;
  fixFill: string;
  /** The class of an area's permanent name label (a Leaflet tooltip). */
  labelClass: string;
  /** The map's frame (the element Leaflet draws into); the caller adds its height. */
  frameClass: string;
}

const DEFAULT_PIN_SVG = (color: string, size: number) =>
  `<svg viewBox="0 0 24 24" width="${size}" height="${size}" aria-hidden="true"><path d="M12 2C7.6 2 4 5.5 4 9.9c0 5.6 7 11.6 7.3 11.9.4.3 1 .3 1.4 0 .3-.3 7.3-6.3 7.3-11.9C20 5.5 16.4 2 12 2z" fill="${color}" stroke="#fff" stroke-width="1.5"/><circle cx="12" cy="10" r="3" fill="#fff"/></svg>`;

/** connect-default's maps (the look they have always had). */
export const DEFAULT_LOOK: MapLook = {
  pin: '#4338ca',
  selected: '#1e1b4b',
  pickPin: '#dc2626',
  pinSize: 26,
  selectedPinSize: 34,
  pinSvg: DEFAULT_PIN_SVG,
  clusterStyle: (size) =>
    `display:flex;width:${size}px;height:${size}px;align-items:center;justify-content:center;border-radius:9999px;background:rgba(67,56,202,.9);color:#fff;font:600 13px system-ui,sans-serif;box-shadow:0 0 0 4px rgba(67,56,202,.25)`,
  fixStroke: '#2563eb',
  fixFill: '#3b82f6',
  labelClass: 'cw-map-label',
  frameClass: 'relative z-0 w-full overflow-hidden rounded-xl bg-slate-200',
};

function baseLayers(map: L.Map, tiles: TileLayer[]): void {
  const layers: Record<string, L.TileLayer> = {};
  tiles.forEach((t, i) => {
    const layer = L.tileLayer(t.url, {
      attribution: t.attribution,
      tileSize: t.tileSize,
      zoomOffset: t.zoomOffset,
      maxZoom: t.maxZoom,
      crossOrigin: true,
    });
    layers[t.name] = layer;
    if (i === 0) layer.addTo(map);
  });
  if (tiles.length > 1)
    L.control.layers(layers, undefined, { position: 'topright' }).addTo(map);
}

function newMap(el: HTMLElement, tiles: TileLayer[]): L.Map {
  ensureStyles();
  const map = L.map(el, {
    zoomControl: true,
    attributionControl: true,
    // Start somewhere neutral; every map fits itself to what it shows straight away.
    center: [10, 15],
    zoom: 3,
    tapTolerance: 20,
  });
  map.attributionControl.setPrefix(false);
  baseLayers(map, tiles);
  return map;
}

function escapeHtml(s: string): string {
  return s.replace(
    /[&<>"']/g,
    (c) =>
      ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[
        c
      ] as string,
  );
}

/** A work area's name is drawn on it only once the area is wide enough on screen to hold it. */
function labelFits(a: MapArea, zoom: number): boolean {
  const b = boundsOf(a.polygons[0][0]);
  if (!b) return false;
  const [x1] = project(b[0][0], b[0][1], zoom);
  const [x2] = project(b[1][0], b[1][1], zoom);
  return x2 - x1 >= 7 * a.label!.length + 12;
}

const STYLE_ID = 'cw-map-style';

/** The few styles the maps add to Leaflet's (labels on areas, pins without Leaflet's box). */
function ensureStyles(): void {
  if (document.getElementById(STYLE_ID)) return;
  const style = document.createElement('style');
  style.id = STYLE_ID;
  style.textContent = [
    '.leaflet-tooltip.cw-map-label{background:rgba(255,255,255,.8);border:0;border-radius:4px;box-shadow:none;padding:0 4px;font:600 11px/16px system-ui,sans-serif;color:#1e293b}',
    '.leaflet-tooltip.cw-map-label:before{display:none}',
    '.cw-map-pin,.cw-map-cluster{background:none;border:0}',
  ].join('\n');
  document.head.appendChild(style);
}

function pinIcon(
  color: string,
  selected: boolean,
  look: MapLook = DEFAULT_LOOK,
): L.DivIcon {
  const size = selected ? look.selectedPinSize : look.pinSize;
  return L.divIcon({
    className: 'cw-map-pin',
    iconSize: [size, size],
    iconAnchor: [size / 2, size],
    html: look.pinSvg(color, size),
  });
}

function clusterIcon(count: number, look: MapLook = DEFAULT_LOOK): L.DivIcon {
  const size = count < 10 ? 34 : count < 100 ? 40 : 46;
  return L.divIcon({
    className: 'cw-map-cluster',
    iconSize: [size, size],
    html: `<span style="${look.clusterStyle(size)}">${count}</span>`,
  });
}

/** The worker's own position: a blue dot and, when known, the accuracy circle around it. */
function drawFix(
  layer: L.LayerGroup,
  fix: Fix | null,
  look: MapLook = DEFAULT_LOOK,
): void {
  layer.clearLayers();
  if (!fix) return;
  if (fix.accuracy && fix.accuracy > 0)
    L.circle([fix.lat, fix.lon], {
      radius: fix.accuracy,
      color: look.fixStroke,
      weight: 1,
      fillColor: look.fixFill,
      fillOpacity: 0.12,
      interactive: false,
    }).addTo(layer);
  L.circleMarker([fix.lat, fix.lon], {
    radius: 7,
    color: '#fff',
    weight: 2,
    fillColor: look.fixStroke,
    fillOpacity: 1,
    interactive: false,
  }).addTo(layer);
}

/**
 * Cases on a map: a pin per located case (clustered when there are many), a polygon per boundary,
 * the worker's position. Tapping a pin or an area selects that case (`onSelect`); the screen shows
 * the selected case under the map, where "Open" does what tapping its card does.
 */
export function FeatureMap({
  markers,
  areas,
  selectedId,
  onSelect,
  tiles,
  fix,
  showLabels = false,
  className = '',
  look = DEFAULT_LOOK,
  clusterTitle = (n: number) => `${n} cases here: zoom in`,
  clusterAlt = (n: number) => `${n} cases`,
}: {
  markers: MapMarker[];
  areas: MapArea[];
  selectedId: string | null;
  onSelect: (id: string) => void;
  tiles: TileLayer[];
  fix: Fix | null;
  showLabels?: boolean;
  className?: string;
  look?: MapLook;
  /** A cluster's tooltip and alt text, for `n` cases (a surface's own words). */
  clusterTitle?: (n: number) => string;
  clusterAlt?: (n: number) => string;
}) {
  const el = useRef<HTMLDivElement>(null);
  const map = useRef<L.Map | null>(null);
  const featureLayer = useRef<L.LayerGroup | null>(null);
  const fixLayer = useRef<L.LayerGroup | null>(null);
  const select = useRef(onSelect);
  select.current = onSelect;
  const fitted = useRef('');

  useEffect(() => {
    if (!el.current) return;
    const m = newMap(el.current, tiles);
    map.current = m;
    featureLayer.current = L.layerGroup().addTo(m);
    fixLayer.current = L.layerGroup().addTo(m);
    return () => {
      m.remove();
      map.current = null;
    };
  }, [tiles]);

  // Draw (and redraw on zoom, for the clusters) the areas and pins.
  useEffect(() => {
    const m = map.current;
    const layer = featureLayer.current;
    if (!m || !layer) return;
    const draw = () => {
      layer.clearLayers();
      for (const a of areas) {
        const selected = a.id === selectedId;
        const shape = L.polygon(
          a.polygons.map((rings) => rings.map((r) => r as L.LatLngTuple[])),
          {
            color: selected ? look.selected : a.color,
            weight: selected ? 4 : 2,
            fillColor: a.color,
            fillOpacity: selected ? 0.4 : 0.25,
          },
        );
        shape.on('click', () => select.current(a.id));
        shape.addTo(layer);
        if (showLabels && a.label && labelFits(a, m.getZoom())) {
          const center = ringCenter(a.polygons[0][0]);
          L.tooltip({
            permanent: true,
            direction: 'center',
            className: look.labelClass,
            interactive: false,
          })
            .setLatLng(center as L.LatLngTuple)
            .setContent(escapeHtml(a.label))
            .addTo(layer);
        }
      }
      const { singles, clusters } = clusterMarkers(markers, m.getZoom());
      for (const c of clusters) {
        const marker = L.marker([c.lat, c.lon], {
          icon: clusterIcon(c.ids.length, look),
          keyboard: true,
          title: clusterTitle(c.ids.length),
          alt: clusterAlt(c.ids.length),
        });
        marker.on('click', () => {
          const pts = markers
            .filter((mk) => c.ids.includes(mk.id))
            .map((mk) => [mk.lat, mk.lon] as LatLon);
          const b = boundsOf(pts);
          if (b) m.fitBounds(b, { padding: [40, 40], maxZoom: 18 });
        });
        marker.addTo(layer);
      }
      for (const mk of singles) {
        const selected = mk.id === selectedId;
        const marker = L.marker([mk.lat, mk.lon], {
          icon: pinIcon(
            selected ? look.selected : mk.color || look.pin,
            selected,
            look,
          ),
          keyboard: true,
          title: mk.title,
          alt: mk.title,
          zIndexOffset: selected ? 1000 : 0,
        });
        marker.on('click', () => select.current(mk.id));
        marker.addTo(layer);
      }
    };
    m.on('zoomend', draw);
    // Fit once per set of features (not on every selection); clusters and labels are drawn for
    // the zoom the fit lands on.
    const key = `${markers.map((x) => x.id).join(',')}|${areas.map((x) => x.id).join(',')}`;
    if (fitted.current !== key) {
      fitted.current = key;
      const pts = featurePoints(markers, areas);
      const b = boundsOf(pts);
      if (b) m.fitBounds(b, { padding: [32, 32], maxZoom: 16, animate: false });
    }
    draw();
    return () => {
      m.off('zoomend', draw);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- the cluster words are copy, not data
  }, [markers, areas, selectedId, showLabels, tiles, look]);

  useEffect(() => {
    if (fixLayer.current) drawFix(fixLayer.current, fix, look);
  }, [fix, tiles, look]);

  return (
    <div
      ref={el}
      className={`${look.frameClass} ${className}`}
      data-testid="cw-map"
    />
  );
}

/**
 * A geopoint placed on a map: tap to put the point, drag it to move it. The current GPS fix shows
 * as a blue dot with its accuracy circle. `onMove` is called with each new position; the question
 * decides when to save it.
 */
export function PointPickerMap({
  point,
  fix,
  onMove,
  tiles,
  recenter,
  look = DEFAULT_LOOK,
  className = 'h-72',
  pinTitle = 'The point: drag to move it',
  pinAlt = 'The chosen point',
}: {
  point: LatLon | null;
  fix: Fix | null;
  onMove: (lat: number, lon: number) => void;
  tiles: TileLayer[];
  /** Changes whenever the map should centre on the fix ("Use my location" pressed). */
  recenter: number;
  look?: MapLook;
  /** The frame's height (and any class of the surface's own). */
  className?: string;
  /** The pin's tooltip and alt text. */
  pinTitle?: string;
  pinAlt?: string;
}) {
  const el = useRef<HTMLDivElement>(null);
  const map = useRef<L.Map | null>(null);
  const pin = useRef<L.Marker | null>(null);
  const fixLayer = useRef<L.LayerGroup | null>(null);
  const move = useRef(onMove);
  move.current = onMove;
  const centred = useRef(false);

  useEffect(() => {
    if (!el.current) return;
    const m = newMap(el.current, tiles);
    map.current = m;
    fixLayer.current = L.layerGroup().addTo(m);
    m.on('click', (e: L.LeafletMouseEvent) =>
      move.current(e.latlng.lat, e.latlng.lng),
    );
    return () => {
      m.remove();
      map.current = null;
      pin.current = null;
    };
  }, [tiles]);

  useEffect(() => {
    const m = map.current;
    if (!m) return;
    if (!point) {
      pin.current?.remove();
      pin.current = null;
      return;
    }
    if (!pin.current) {
      pin.current = L.marker(point as L.LatLngTuple, {
        icon: pinIcon(look.pickPin, true, look),
        draggable: true,
        keyboard: true,
        title: pinTitle,
        alt: pinAlt,
        autoPan: true,
      }).addTo(m);
      pin.current.on('dragend', () => {
        const ll = pin.current!.getLatLng();
        move.current(ll.lat, ll.lng);
      });
    } else pin.current.setLatLng(point as L.LatLngTuple);
    if (!centred.current) {
      centred.current = true;
      m.setView(point as L.LatLngTuple, Math.max(m.getZoom(), 17));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- the pin is drawn once, in its look
  }, [point, tiles]);

  const lastRecenter = useRef(recenter);
  useEffect(() => {
    const m = map.current;
    if (fixLayer.current) drawFix(fixLayer.current, fix, look);
    if (!m || !fix) return;
    // The view moves to the fix only for the first fix (no point yet) or after "Use my location"
    // was pressed, once — never while the worker is placing the point by hand.
    if (!centred.current || recenter !== lastRecenter.current) {
      centred.current = true;
      lastRecenter.current = recenter;
      m.setView([fix.lat, fix.lon], Math.max(m.getZoom(), 17));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- a look is fixed for a surface
  }, [fix, recenter, tiles]);

  return (
    <div
      ref={el}
      className={`${look.frameClass} ${className}`}
      data-testid="cw-point-map"
    />
  );
}

export default { FeatureMap, PointPickerMap };
