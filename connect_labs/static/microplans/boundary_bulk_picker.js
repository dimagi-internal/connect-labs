/*
 * BoundaryBulkPicker — pick MULTIPLE admin boundaries on a map and create one
 * boundary-only ward-plan per selection, filed into a study (group).
 *
 * Reuses the existing standalone pieces wholesale — it does NOT re-implement map
 * interaction:
 *   - AreaPicker (labs/area_picker.js), labs' one area picker, on this page's map:
 *     search at every level, the country checklist, a pasted list, clicking
 *     (it hosts MicroplansAdminBoundaries itself); reports picks via onPicked.
 *   - MicroplansServiceDelivery (one-or-more opps' delivery points, visual context).
 *   - MicroplansMapPanel (the Layers/Inspect registry both layers mount into).
 *
 * It owns only: the selected-boundary set (geometry + admin labels for the POST),
 * a small footer ("N wards selected" + "Create N plans"), and the bulk POST.
 *
 * Host contract:
 *   BoundaryBulkPicker.create({
 *     map,              // a mapboxgl.Map (host-owned)
 *     panel,            // a MicroplansMapPanel instance (host-owned)
 *     mount,            // element to render the footer into
 *     csrf,             // CSRF token string
 *     sdPickerEl,       // the #sd-picker element (Alpine multi-opp picker) or null
 *     pickerEls: { wrap, list, tools, search, tree, paste },  // where the picker draws
 *     token, countries, levelLabels, level,                   // as AreaPicker takes them
 *     urls: {
 *       bulk_create,                       // POST target
 *       viewport, levels, areas, geometry, places, tree, match, // the picker's boundary urls
 *       sd_preview, sd_pipelines, sd_derive// service-delivery layer urls (optional)
 *     },
 *     getCountryIso,    // () => iso|null (optional; helps boundary fetch)
 *     onCreated,        // (plan_ids) => {}  host navigates back to the study
 *   }) -> controller { destroy(), selectedCount() }
 *
 * Designed to be embeddable: it takes an existing map + panel + mount, so the same
 * surface can later be dropped into a tabbed UI alongside the single-plan editor.
 */
(function (global) {
  'use strict';

  function create(opts) {
    const map = opts.map;
    const panel = opts.panel;
    const mount = opts.mount;
    const csrf = opts.csrf || '';
    const urls = opts.urls || {};
    const onCreated = opts.onCreated || function () {};
    const getCountryIso = opts.getCountryIso || (() => null);

    // boundaryId -> { name, lga, state, geometry, boundary_id }
    const selected = new Map();

    // ---- footer UI ----------------------------------------------------------
    const bar = document.createElement('div');
    bar.className = 'bbp-bar';
    bar.innerHTML =
      '<div class="bbp-count" data-testid="bbp-count">No wards selected</div>' +
      '<button type="button" class="bbp-create button button-sm primary-dark" ' +
      'data-testid="bbp-create" disabled>Create plans</button>' +
      '<div class="bbp-status" data-testid="bbp-status"></div>';
    mount.appendChild(bar);
    const countEl = bar.querySelector('.bbp-count');
    const createBtn = bar.querySelector('.bbp-create');
    const statusEl = bar.querySelector('.bbp-status');

    function labelsFromDesc(desc) {
      // desc carries {level, name, parent_name} (see admin_boundaries_layer.js).
      const d = desc || {};
      const name = String(d.name || '').trim() || 'Untitled ward';
      const lvl = Number(d.level || 0);
      const parent = String(d.parent_name || '').trim();
      // A ward is typically the most granular unit; its parent is the LGA. State is
      // derived server-side from the geometry when blank, so we leave it empty.
      const lga = lvl >= 3 ? parent || name : name;
      return { name, lga, state: '' };
    }

    function refresh() {
      const n = selected.size;
      countEl.textContent =
        n === 0
          ? 'No wards selected'
          : n + ' ward' + (n === 1 ? '' : 's') + ' selected';
      createBtn.disabled = n === 0 || pending > 0;
      if (pending)
        statusEl.textContent =
          'Fetching ' + pending + ' outline' + (pending === 1 ? '' : 's') + '…';
      else if (/^Fetching/.test(statusEl.textContent))
        statusEl.textContent = '';
      createBtn.textContent =
        n === 0
          ? 'Create plans'
          : 'Create ' + n + ' plan' + (n === 1 ? '' : 's');
    }

    // ---- the picking: labs' one area picker (labs/area_picker.js) -------------
    // The same picker as every other labs page that names areas: search at every
    // level, a checklist of the country's regions, a pasted list, and clicking on
    // the map. It draws on this page's own map and panel; this file keeps only the
    // selection it reports and the "Create N plans" bar.
    let picker = null;
    let pending = 0;
    function fromPicker(areas) {
      selected.clear();
      pending = 0;
      (areas || []).forEach((a) => {
        if (Number(a.level || 0) === 0) return; // a whole country is not a ward
        if (!a.geometry) {
          pending += 1;
          return;
        }
        const { name, lga, state } = labelsFromDesc(a);
        const boundaryId = String((a.ref && a.ref.boundary_id) || a.key);
        selected.set(boundaryId, {
          name,
          lga,
          state,
          geometry: a.geometry,
          boundary_id: boundaryId,
        });
      });
      refresh();
    }
    if (global.AreaPicker && urls.viewport && opts.pickerEls) {
      const el = opts.pickerEls;
      picker = global.AreaPicker.createMap({
        map: map,
        panel: panel,
        token: opts.token || '',
        csrf: csrf,
        wrap: el.wrap || null,
        listEl: el.list || null,
        toolsEl: el.tools || null,
        searchEl: el.search || null,
        treeEl: el.tree || null,
        pasteEl: el.paste || null,
        urls: {
          viewport: urls.viewport,
          levels: urls.levels,
          areas: urls.areas,
          geometry: urls.geometry,
          places: urls.places,
          tree: urls.tree,
          match: urls.match,
        },
        country: getCountryIso(),
        countries: opts.countries || [],
        levelLabels: opts.levelLabels || {},
        // Wards and their like: never a whole country.
        minLevel: 1,
        level: opts.level || 3,
        emptyText: 'No wards picked yet.',
        onPicked: fromPicker,
      });
    }

    if (
      global.MicroplansServiceDelivery &&
      opts.sdPickerEl &&
      urls.sd_preview
    ) {
      global.MicroplansServiceDelivery.register({
        panel: panel,
        map: map,
        csrf: csrf,
        pickerEl: opts.sdPickerEl,
        urls: {
          preview: urls.sd_preview,
          pipelines: urls.sd_pipelines,
          derive: urls.sd_derive,
        },
        // Visual context only on this surface — a derived boundary is not wired to a
        // draw control here; the planner picks admin boundaries directly.
        onBoundary: () => {},
      });
    }

    // ---- create ------------------------------------------------------------
    async function createPlans() {
      if (!selected.size) return;
      createBtn.disabled = true;
      statusEl.textContent = 'Creating ' + selected.size + ' plan(s)…';
      const boundaries = Array.from(selected.values());
      try {
        const resp = await fetch(urls.bulk_create, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf },
          body: JSON.stringify({ boundaries }),
        });
        const data = await resp.json();
        if (!resp.ok || data.status !== 'ok') {
          statusEl.textContent =
            (data && data.detail) || 'Could not create the plans.';
          createBtn.disabled = false;
          return;
        }
        statusEl.textContent =
          'Created ' + (data.plan_ids || []).length + ' plan(s).';
        onCreated(data.plan_ids || []);
      } catch (e) {
        statusEl.textContent = 'Network error creating plans.';
        createBtn.disabled = false;
      }
    }
    createBtn.addEventListener('click', createPlans);

    refresh();

    return {
      selectedCount: () => selected.size,
      destroy() {
        createBtn.removeEventListener('click', createPlans);
        if (bar.parentNode) bar.parentNode.removeChild(bar);
        // The picker draws on the host's map, which the host tears down.
        picker = null;
      },
    };
  }

  global.BoundaryBulkPicker = { create };
})(window);
