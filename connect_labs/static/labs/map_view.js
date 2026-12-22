/*
 * A saved map view's layer panel (templates/map_views/map_view.html): a checkbox per
 * layer shows or hides it on the shared AreaPicker (AreaPicker.maps.mapview), and the
 * address keeps up (?layers=a,b), so a deck can link to exactly what is on screen.
 * ?at=lat,lng,zoom opens the map there, and moving the map writes it: a microplan's work
 * areas are 25-50 m across, so at a whole country's zoom they cannot be seen at all.
 * ?day=2026-12-07 shows a microplans layer's coverage at the end of that day.
 */
(function (global) {
  'use strict';

  // The address for a set of layers switched on, keeping every other parameter.
  function withLayers(href, ids) {
    const url = new URL(href);
    url.searchParams.set('layers', ids.join(','));
    return url.toString();
  }

  // Where to open: {lat, lng, zoom} from ?at=, or null when it is absent or not a place.
  function readAt(href) {
    const raw = new URL(href).searchParams.get('at');
    const n = (raw || '').split(',').map((x) => (x.trim() ? Number(x) : NaN));
    if (n.length !== 3 || !n.every(Number.isFinite)) return null;
    const [lat, lng, zoom] = n;
    if (Math.abs(lat) > 85 || Math.abs(lng) > 180 || zoom < 0 || zoom > 22)
      return null;
    return { lat, lng, zoom };
  }

  function withAt(href, at) {
    const url = new URL(href);
    url.searchParams.set(
      'at',
      [at.lat.toFixed(5), at.lng.toFixed(5), at.zoom.toFixed(1)].join(','),
    );
    return url.toString();
  }

  // The same view on another day of a microplans layer's coverage.
  function withDay(href, day) {
    const url = new URL(href);
    url.searchParams.set('day', day);
    return url.pathname + url.search;
  }

  function shownIds(root) {
    return Array.from(root.querySelectorAll('[data-mv-toggle]'))
      .filter((el) => el.checked)
      .map((el) => el.getAttribute('data-mv-toggle'));
  }

  function start() {
    const root = document.querySelector('[data-testid="map-view"]');
    if (!root) return;
    root.addEventListener('change', (e) => {
      const box = e.target.closest && e.target.closest('[data-mv-toggle]');
      if (!box) return;
      const picker = global.AreaPicker && global.AreaPicker.maps.mapview;
      if (picker && picker.setLayerVisible)
        picker.setLayerVisible(box.getAttribute('data-mv-toggle'), box.checked);
      address(root, withLayers(global.location.href, shownIds(root)));
    });
    follow(root, readAt(global.location.href), 0);
  }

  // The address, and the screenshot link that carries the same layers and place.
  function address(root, href) {
    if (global.history && global.history.replaceState)
      global.history.replaceState(null, '', href);
    const print = root.querySelector('[data-mv-print]');
    if (print) {
      const url = new URL(href);
      url.searchParams.set('present', '1');
      print.setAttribute('href', url.pathname + url.search);
    }
    // Stepping to another day keeps the layers and the place on screen now.
    root.querySelectorAll('[data-mv-day]').forEach((el) => {
      el.setAttribute('href', withDay(href, el.getAttribute('data-mv-day')));
    });
  }

  // The picker makes its map after this script runs, then frames its layers: wait for that
  // to settle, go to ?at=, and from then on keep the address on what the person moves to.
  function follow(root, at, tries) {
    const picker = global.AreaPicker && global.AreaPicker.maps.mapview;
    const map = picker && picker.map && picker.map();
    if (!map) {
      if (tries < 100) setTimeout(() => follow(root, at, tries + 1), 100);
      return;
    }
    if (at)
      map.once('idle', () =>
        map.jumpTo({ center: [at.lng, at.lat], zoom: at.zoom }),
      );
    map.on('moveend', (e) => {
      if (!e.originalEvent) return; // the page's own framing, not the person
      const c = map.getCenter();
      const here = { lat: c.lat, lng: c.lng, zoom: map.getZoom() };
      address(root, withAt(global.location.href, here));
    });
  }

  global.MapView = { withLayers, readAt, withAt, withDay, shownIds };
  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading')
      document.addEventListener('DOMContentLoaded', start);
    else start();
  }
})(typeof window !== 'undefined' ? window : globalThis);
