/*
 * A saved map view's layer panel (templates/map_views/map_view.html): a checkbox per
 * layer shows or hides it on the shared AreaPicker (AreaPicker.maps.mapview), and the
 * address keeps up (?layers=a,b), so a deck can link to exactly what is on screen.
 */
(function (global) {
  'use strict';

  // The address for a set of layers switched on, keeping every other parameter.
  function withLayers(href, ids) {
    const url = new URL(href);
    url.searchParams.set('layers', ids.join(','));
    return url.toString();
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
      const ids = shownIds(root);
      if (global.history && global.history.replaceState)
        global.history.replaceState(
          null,
          '',
          withLayers(global.location.href, ids),
        );
      const print = root.querySelector('[data-mv-print]');
      if (print) {
        const url = new URL(withLayers(global.location.href, ids));
        url.searchParams.set('present', '1');
        print.setAttribute('href', url.pathname + url.search);
      }
    });
  }

  global.MapView = { withLayers, shownIds };
  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading')
      document.addEventListener('DOMContentLoaded', start);
    else start();
  }
})(typeof window !== 'undefined' ? window : globalThis);
