(function () {
  // Django context injected by review.html via window.MP_REVIEW —
  // keeps template vars in the template; this stays plain, lintable JS.
  const CFG = window.MP_REVIEW || {};
  const TOKEN = CFG.mapbox_token;
  const CSRF = CFG.csrf_token;
  // Country (alpha-3) to seed the boundary layer/search on a cold new-plan page,
  // derived server-side from the program's footprint ("" when unknown → the layer
  // auto-detects from whatever boundaries load once the user navigates).
  const OPP_COUNTRY_ISO = CFG.map_country_iso;
  // Plan-scoped URLs. `let` (not const) because create-in-place adopts the new
  // plan's URLs after a fresh Generate plan, without a page reload.
  let PLAN_URL = CFG.plan_url;
  let EDIT_URL = CFG.edit_url;
  const AREA_TARGETS_URL = CFG.area_targets_url;
  let AREA_POPS = {}; // {ward: {source: number}} — to seed per-ward visit targets
  let AREA_TARGETS = {}; // {ward: total_expected_visits} the user has applied
  let CSV_URL = CFG.csv_url;
  const COMPARE_URL = CFG.compare_url;
  let FOOTPRINTS_URL = CFG.footprints_url;
  const PREVIEW_FOOTPRINTS_URL = CFG.preview_footprints_url;
  let REGROUP_URL = CFG.regroup_url;
  let REASSIGN_URL = CFG.reassign_url;
  let REGENERATE_URL = CFG.regenerate_url;
  const PREVIEW_COVERAGE_URL = CFG.preview_coverage_url;
  const PREVIEW_FRAME_URL = CFG.preview_frame_url;
  const COMPARABILITY_URL = CFG.arm_comparability_url;
  const COMPARE_SURROUNDING_URL = CFG.compare_surrounding_url;
  // Sampling-mode state (two-arm rooftop study). Declared early so the
  // service-delivery derive-boundary handler can tag derived polys to the arm.
  let mpMode = 'coverage'; // "coverage" | "sampling" | "followup"
  // Sampling and the follow-up study both pick wards into two study arms.
  const isTwoArm = () => mpMode === 'sampling' || mpMode === 'followup';
  const FOLLOWUP_GENERATE_URL = CFG.followup_generate_url;
  let currentArm = 'intervention'; // "intervention" | "comparison"
  let lastSample = null; // { pins, hulls } from the most recent Generate
  const ARM_COLOR = { intervention: '#10b981', comparison: '#3b82f6' };
  const COUNTRIES_URL = CFG.countries_url;
  const BOUNDARY_VIEWPORT_URL = CFG.boundary_viewport_url;
  const SD_PREVIEW_URL = CFG.preview_service_delivery_url;
  const SD_PIPELINES_URL = CFG.service_delivery_pipelines_url;
  const DERIVE_BOUNDARY_URL = CFG.derive_boundary_url;
  const ADMIN_AREAS_URL = CFG.admin_areas_url;
  const ADMIN_AREA_GEOMETRY_URL = CFG.admin_area_geometry_url;
  const POPULATION_BY_NAME_URL = CFG.population_by_name_url;
  const CREATE_PLAN_URL = CFG.create_plan_url;
  // When the editor is opened from a group page (?group=<id>), the created plan
  // files into that group — see ProgramCreatePlanView's group_id handling.
  const GROUP_ID = new URLSearchParams(location.search).get('group');
  const PROGRAM_URL = CFG.program_url;
  // `let`: create-in-place sets this to the new plan's id after Generate plan.
  let PLAN_ID = CFG.plan_id;
  // No plan yet → many widgets are absent from the DOM. Guarded everywhere.
  const compareLink = document.getElementById('compare-link');
  if (compareLink) compareLink.href = COMPARE_URL;
  const $ = (id) => document.getElementById(id);

  // Connect-import auto-fill. Picking an admin boundary carries its canonical
  // level (1=state, 2=LGA/county, 3=ward) + parent_name, so we can fill the
  // LGA/State the Connect CSV requires instead of making the user retype them.
  // Only fills BLANK fields (never clobbers a manual edit), and finally makes
  // the plan-name "auto-fill from picked area" real.
  function _setIfEmpty(id, val) {
    const el = $(id);
    if (el && !String(el.value || '').trim() && val) el.value = val;
  }
  // `desc` is the admin-boundary descriptor from admin_boundaries_layer.js:
  // { name, level (canonical 1/2/3), parent_name, source, ... }.
  function autofillFromBoundary(desc) {
    const d = desc || {};
    const lvl = Number(d.level || 0);
    const name = String(d.name || '').trim();
    const parent = String(d.parent_name || '').trim();
    if (lvl === 1) {
      _setIfEmpty('inp-plan-state', name);
    } else if (lvl === 2) {
      _setIfEmpty('inp-plan-region', name);
      _setIfEmpty('inp-plan-state', parent);
    } else if (lvl >= 3) {
      _setIfEmpty('inp-plan-region', parent || name);
    }
    _setIfEmpty('inp-plan-name', name || parent);
    updateConnectImportSummary();
  }
  function updateConnectImportSummary() {
    const r = String($('inp-plan-region')?.value || '').trim();
    const s = String($('inp-plan-state')?.value || '').trim();
    const el = $('ci-summary');
    if (el)
      el.textContent =
        r || s ? [r, s].filter(Boolean).join(' · ') : 'auto-filled from area';
  }
  ['inp-plan-region', 'inp-plan-state'].forEach((id) => {
    const el = $(id);
    if (el) el.addEventListener('input', updateConnectImportSummary);
  });

  Microplans.setCsrf(CSRF);
  const post = (url, body, opts) =>
    Microplans.post(url, body, Object.assign({ csrf: CSRF }, opts || {}));
  // The new-plan page shares this template with the per-plan review page;
  // many widgets (table, KPIs, dim sidebar) aren't rendered until a plan
  // exists. `on(id, evt, fn)` no-ops when the element is missing so all the
  // existing listener attachments stay one-liners without explicit guards.
  function on(id, evt, fn) {
    const el = $(id);
    if (el) el.addEventListener(evt, fn);
  }
  // Escape user-controlled values before innerHTML interpolation (group, worker,
  // reason are LLO-typed and could carry HTML).
  const esc = Microplans.esc;

  // Sample-details rail (per-arm stats / rationale / source counts / comparability)
  // lives in static/microplans/review/sample_details.js.
  const _sd = window.MPReview.sampleDetails({
    $: $,
    esc: esc,
    ARM_COLOR: ARM_COLOR,
    COMPARABILITY_URL: COMPARABILITY_URL,
    CSRF: CSRF,
  });
  const renderSourceCounts = _sd.renderSourceCounts;
  const renderArmStats = _sd.renderArmStats;
  const renderRationale = _sd.renderRationale;
  const updateComparability = _sd.updateComparability;

  let WAS = []; // current work areas (raw plan rows)
  const selected = new Set(); // selected wa ids
  let activeDim = null; // string | null — current click-to-filter value
  let colorDim = 'worker'; // "worker" | "group" — drives map color + sidebar
  const DIM_FIELD = { worker: 'opportunity_access', group: 'work_area_group' };

  // ---- color per assignment key (CHW name or group) -----------------------
  // Golden-angle HSL hash → adjacent territories visually distinct without a
  // palette lookup. Connect-gis uses the same trick on group_id.
  const colorFor = Microplans.colorFor;
  // The aggregation key: depends on which dimension the user is coloring by.
  function keyOf(w) {
    return (w[DIM_FIELD[colorDim]] || '').trim();
  }

  // ---- map (best-effort; needs WebGL) ----
  let map = null,
    mapReady = false;
  if (TOKEN) {
    mapboxgl.accessToken = TOKEN;
    try {
      map = new mapboxgl.Map({
        container: 'review-map',
        style: 'mapbox://styles/mapbox/satellite-streets-v12',
        center: [CFG.map_center_lng, CFG.map_center_lat],
        zoom: CFG.map_zoom,
      });
      map.on('load', () => {
        mapReady = true;
        refreshMap();
        drawSamplingOverlay();
        // Overlay the plan's boundary outlines once the map is ready (render() may
        // have run before the map loaded).
        if (lastPlanData) drawPlanBoundaries(lastPlanData);
      });
    } catch (e) {
      /* headless / no webgl */
    }
  }
  // Work-area fill/outline + opacity paint now lives in the shared PlanLayers
  // component (static/maps/plan_layers.js); fc() still builds the per-feature data.
  function fc() {
    // Pre-compute BOTH worker and group colors per feature so the fill and
    // outline encode different dimensions simultaneously. Whichever colorDim
    // is active becomes the fill; the OTHER one becomes the outline (bolder
    // stroke), so the user sees both at once.
    return {
      type: 'FeatureCollection',
      features: WAS.filter((w) => w.geometry).map((w) => {
        const workerColor = colorFor((w.opportunity_access || '').trim());
        const groupColor = colorFor((w.work_area_group || '').trim());
        const fill = colorDim === 'worker' ? workerColor : groupColor;
        const outline = colorDim === 'worker' ? groupColor : workerColor;
        return {
          type: 'Feature',
          id: w.id,
          geometry: w.geometry,
          properties: {
            id: w.id,
            status: w.status,
            group: w.work_area_group || '',
            worker: w.opportunity_access || '',
            fill,
            outline,
          },
        };
      }),
    };
  }
  // ---- hover tooltip on cells (cell ID, worker, group, counts, status) ----
  // ---- work-area inspector (replaces the old cursor-following Mapbox popup) ----
  // Hover = a light preview (work area only); plain click = pin the full
  // inspector (work area AND its group); Shift/⌘-click multi-selects work areas
  // and pins a BULK panel (count + aggregates + bulk actions). All render into
  // the map panel's Inspect tab — nothing floats over the map. `pinnedInspectFn`
  // (a thunk → html|node) survives hover so mouseout reverts to the pinned view.
  let pinnedInspectFn = null;
  let hoverWAId = null;
  const kvRow = (k, v) =>
    `<div style="display:flex;justify-content:space-between;gap:.6rem;padding:2px 0"><span style="color:#8a90a0">${k}</span><span style="font-weight:600;text-align:right">${v}</span></div>`;
  function groupStats(groupName) {
    if (!groupName) return null;
    const members = WAS.filter(
      (x) => (x.work_area_group || '').trim() === groupName,
    );
    if (!members.length) return null;
    const workers = Array.from(
      new Set(
        members.map((x) => (x.opportunity_access || '').trim()).filter(Boolean),
      ),
    );
    return {
      count: members.length,
      buildings: members.reduce((s, x) => s + (x.building_count || 0), 0),
      visits: members.reduce((s, x) => s + (x.expected_visit_count || 0), 0),
      workers,
    };
  }
  function waInspectHTML(w, includeGroup) {
    const worker = (w.opportunity_access || '').trim();
    const groupName = (w.work_area_group || '').trim();
    const status = (w.status || 'active').toLowerCase();
    const excluded = w.status === 'EXCLUDED';
    const workerHTML = worker
      ? esc(worker)
      : "<i style='color:#9ca3af'>unassigned</i>";
    const reason =
      excluded && w.excluded_reason
        ? `<div style="color:#dc2626;margin-top:3px">${esc(
            w.excluded_reason,
          )}</div>`
        : '';
    let html = `<div style="font-size:.72rem;line-height:1.45">
      <div style="font-weight:700;font-family:ui-monospace,monospace;margin-bottom:4px">${esc(
        w.id,
      )}</div>
      ${kvRow('worker', workerHTML)}
      ${kvRow('group', groupName ? esc(groupName) : '—')}
      ${kvRow('buildings', (w.building_count || 0).toLocaleString())}
      ${kvRow(
        'expected visits',
        (w.expected_visit_count || 0).toLocaleString(),
      )}
      ${kvRow(
        'status',
        `<span style="color:${excluded ? '#dc2626' : '#16a34a'}">${esc(
          status,
        )}</span>`,
      )}
      ${reason}`;
    const gs = includeGroup ? groupStats(groupName) : null;
    if (gs) {
      html += `<div style="margin-top:8px;padding-top:7px;border-top:1px solid #eceef1">
        <div style="font-weight:700;margin-bottom:4px">${esc(
          groupName,
        )} <span style="color:#9ca3af;font-weight:500">· its group</span></div>
        ${kvRow('work areas', gs.count)}
        ${kvRow('buildings', gs.buildings.toLocaleString())}
        ${kvRow('expected visits', gs.visits.toLocaleString())}
        ${kvRow(
          'worker' + (gs.workers.length > 1 ? 's' : ''),
          gs.workers.length ? esc(gs.workers.join(', ')) : '—',
        )}
      </div>`;
    }
    return html + '</div>';
  }
  function inspectWA(id, pin) {
    if (!mapPanel) return;
    const w = WAS.find((x) => x.id === id);
    if (!w) return;
    if (pin) pinnedInspectFn = () => waInspectHTML(w, true); // pin the single WA+group view
    mapPanel.setInspect(waInspectHTML(w, pin)); // switches to the Inspect tab
  }
  // Bulk panel for a multi-selection (Shift/⌘-click). Aggregates + bulk actions
  // that reuse the same edit() endpoint as the rail's "Bulk (selected)" section.
  function bulkInspectNode(ids) {
    const members = WAS.filter((w) => ids.includes(w.id));
    const buildings = members.reduce((s, w) => s + (w.building_count || 0), 0);
    const visits = members.reduce(
      (s, w) => s + (w.expected_visit_count || 0),
      0,
    );
    const groups = new Set(
      members.map((w) => (w.work_area_group || '').trim()).filter(Boolean),
    ).size;
    const workers = new Set(
      members.map((w) => (w.opportunity_access || '').trim()).filter(Boolean),
    ).size;
    const cell = (v, k) =>
      `<div style="background:#f7f8fb;border:1px solid #eceef1;border-radius:6px;padding:.4rem .5rem"><div style="font-weight:700;font-size:.85rem">${v}</div><div style="font-size:.58rem;color:#8a90a0;text-transform:uppercase;letter-spacing:.04em">${k}</div></div>`;
    const wrap = document.createElement('div');
    wrap.style.fontSize = '.72rem';
    wrap.innerHTML = `
      <div style="display:flex;align-items:center;gap:.5rem;margin-bottom:.45rem">
        <span style="font-weight:800;font-size:1rem;color:#2d36b3">${
          ids.length
        }</span>
        <span style="font-weight:600;color:#555">work areas selected</span>
      </div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:.4rem;margin-bottom:.35rem">${cell(
        buildings.toLocaleString(),
        'buildings',
      )}${cell(visits.toLocaleString(), 'expected visits')}</div>
      <div style="display:flex;justify-content:space-between;padding:2px 0"><span style="color:#8a90a0">groups spanned</span><b>${groups}</b></div>
      <div style="display:flex;justify-content:space-between;padding:2px 0"><span style="color:#8a90a0">workers spanned</span><b>${workers}</b></div>
      <div class="bulk-acts" style="display:grid;gap:.35rem;margin-top:.55rem"></div>`;
    const acts = wrap.querySelector('.bulk-acts');
    const mkBtn = (label, fn, danger) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.textContent = label;
      b.style.cssText = `font:700 11px/1 inherit;padding:.5rem;border-radius:6px;cursor:pointer;border:1px solid ${
        danger ? '#f3c08a' : '#cdd2f5'
      };color:${danger ? '#b45309' : '#3843d0'};background:${
        danger ? '#fff8f0' : '#fff'
      }`;
      b.addEventListener('click', fn);
      acts.appendChild(b);
    };
    mkBtn(`Reassign ${ids.length} → worker…`, () => {
      const w = prompt('Assign the selected work areas to which worker?');
      if (w)
        edit({ action: 'reassign', wa_ids: [...ids], opportunity_access: w });
    });
    mkBtn(`Move ${ids.length} → group…`, () => {
      const g = prompt('Move the selected work areas to which group?');
      if (g) edit({ action: 'regroup', wa_ids: [...ids], work_area_group: g });
    });
    mkBtn(
      `Exclude ${ids.length} work areas`,
      () => {
        const r = prompt(`Reason for excluding ${ids.length} work areas?`);
        if (r !== null)
          edit({ action: 'exclude', wa_ids: [...ids], reason: r });
      },
      true,
    );
    return wrap;
  }
  // Reflect the current selection in the Inspect tab: single → WA+group, many → bulk.
  function syncInspectToSelection(lastId) {
    if (!mapPanel) return;
    if (selected.size > 1) {
      pinnedInspectFn = () => bulkInspectNode([...selected]);
      mapPanel.setInspect(bulkInspectNode([...selected]));
    } else {
      inspectWA(selected.size === 1 ? [...selected][0] : lastId, true);
    }
  }
  function revertInspect() {
    if (!mapPanel) return;
    if (pinnedInspectFn) mapPanel.setInspect(pinnedInspectFn());
    else mapPanel.clearInspect();
  }

  // Dissolve a set of grid cells into their boundary edges via edge-cancellation:
  // an interior edge is shared by two cells (appears twice) → dropped; a boundary
  // edge appears once → kept. Result is the WAG's outer contour for adjacent cells
  // and full cell boundaries for cells that stand alone. No geometry lib needed —
  // the coverage cells are a uniform grid so shared edges have identical coords.
  function boundaryEdgesFC(members) {
    const count = new Map();
    const seg = new Map();
    const r = (n) => n.toFixed(7);
    const key = (a, b) => {
      const p = r(a[0]) + ',' + r(a[1]);
      const q = r(b[0]) + ',' + r(b[1]);
      return p < q ? p + '|' + q : q + '|' + p;
    };
    const edge = (a, b) => {
      const k = key(a, b);
      count.set(k, (count.get(k) || 0) + 1);
      if (!seg.has(k)) seg.set(k, [a, b]);
    };
    const ring = (coords) => {
      for (let i = 0; i + 1 < coords.length; i++)
        edge(coords[i], coords[i + 1]);
    };
    members.forEach((w) => {
      const g = w.geometry;
      if (!g) return;
      if (g.type === 'Polygon') g.coordinates.forEach(ring);
      else if (g.type === 'MultiPolygon')
        g.coordinates.forEach((poly) => poly.forEach(ring));
    });
    const features = [];
    count.forEach((c, k) => {
      if (c === 1)
        features.push({
          type: 'Feature',
          geometry: { type: 'LineString', coordinates: seg.get(k) },
          properties: {},
        });
    });
    return { type: 'FeatureCollection', features };
  }
  // Bold the border of the WAG of the single selected work area (its cell stays
  // highlighted via feature-state). Cleared when 0 or >1 cells are selected.
  function updateWagOutline() {
    if (!map || !mapReady) return;
    const src = map.getSource('wag-outline');
    if (!src) return;
    let fcOut = { type: 'FeatureCollection', features: [] };
    if (selected.size === 1) {
      const w = WAS.find((x) => x.id === [...selected][0]);
      const grp = w && (w.work_area_group || '');
      if (grp) {
        const members = WAS.filter(
          (x) => x.geometry && (x.work_area_group || '') === grp,
        );
        fcOut = boundaryEdgesFC(members);
      }
    }
    src.setData(fcOut);
  }

  function refreshMap(opts) {
    if (!map || !mapReady) return;
    const data = fc();
    // Work-area territories via the shared PlanLayers component (same paint the
    // monitoring render uses). Selection + hover interactivity is review-only and
    // wired once, on first creation.
    const firstTime = !map.getLayer('wa-fill');
    window.PlanLayers.workAreas(map, { data: data });
    if (firstTime) {
      // Bold WAG-border overlay (on top of the work-area layers): a dark casing under
      // a white line so it reads on any fill colour or satellite imagery.
      map.addSource('wag-outline', {
        type: 'geojson',
        data: { type: 'FeatureCollection', features: [] },
      });
      map.addLayer({
        id: 'wag-outline-casing',
        type: 'line',
        source: 'wag-outline',
        paint: {
          'line-color': '#0b1020',
          'line-width': 5,
          'line-opacity': 0.9,
        },
      });
      map.addLayer({
        id: 'wag-outline-line',
        type: 'line',
        source: 'wag-outline',
        paint: {
          'line-color': '#ffffff',
          'line-width': 2.5,
          'line-opacity': 0.95,
        },
      });
      // Plain click selects just this work area (pins its WA+group inspector).
      // Shift/⌘/Ctrl-click adds/removes it from the selection and, once more than
      // one is selected, pins the bulk panel. Hover previews a single work area
      // (no group); mouseout reverts to whatever is pinned (single or bulk).
      map.on('click', 'wa-fill', (e) => {
        if (map.getContainer().classList.contains('mp-drawing')) return;
        const id = e.features[0].properties.id;
        const oe = e.originalEvent || {};
        if (oe.shiftKey || oe.metaKey || oe.ctrlKey) {
          if (selected.has(id)) selected.delete(id);
          else selected.add(id);
        } else {
          selected.clear();
          selected.add(id);
        }
        renderTable();
        setSelState();
        syncInspectToSelection(id);
      });
      map.on('mouseenter', 'wa-fill', () => {
        map.getCanvas().style.cursor = 'pointer';
      });
      map.on('mouseleave', 'wa-fill', () => {
        map.getCanvas().style.cursor = '';
        hoverWAId = null;
        revertInspect();
      });
      map.on('mousemove', 'wa-fill', (e) => {
        if (map.getContainer().classList.contains('mp-drawing')) return;
        const f = e.features[0];
        if (!f) return;
        if (f.properties.id === hoverWAId) return; // only rebuild when the cell changes
        hoverWAId = f.properties.id;
        inspectWA(hoverWAId, false);
      });
    }
    // Only re-fit the viewport on first load, or when a caller explicitly asks
    // (e.g. Regenerate, where the area's geometry may have moved somewhere new).
    // Everyday edits (reassign/move/exclude/regroup/reassign-workers/save-targets)
    // must never yank the map away from whatever the user was looking at.
    if (firstTime || (opts && opts.fit)) {
      Microplans.fitTo(map, data, { maxZoom: 16, animate: false, duration: 0 });
    }
  }
  function setSelState() {
    if (!map || !mapReady) return;
    const field = DIM_FIELD[colorDim];
    WAS.forEach((w) => {
      map.setFeatureState(
        { source: 'wa', id: w.id },
        {
          sel: selected.has(w.id),
          dim: activeDim !== null && (w[field] || '') !== activeDim,
        },
      );
    });
    updateWagOutline(); // bold the selected WA's WAG border
  }

  // ---- map Layers/Inspector panel + footprints layer ----
  // The panel (microplans/map_panel.js) owns the overlay toggles; footprints is
  // its first registered layer. Admin boundaries + service delivery register
  // here too (follow-up). `__mpPanel` is exposed for those + debugging.
  let mapPanel = null,
    fpLayer = null,
    footprintsLoaded = false,
    footprintsOn = false,
    adminBoundaries = null;
  const setStatus = (t) => {
    const s = $('status');
    if (s) s.textContent = t;
  };
  // Building-footprints overlay lives in static/microplans/review/footprints.js.
  // Live state via ctx accessors; static deps (URLs / csrf / collectAreas / setStatus) by value.
  const _fp = window.MPReview.footprints({
    get map() {
      return map;
    },
    get mapReady() {
      return mapReady;
    },
    get fpLayer() {
      return fpLayer;
    },
    get planRevision() {
      return planRevision;
    },
    set footprintsLoaded(v) {
      footprintsLoaded = v;
    },
    FOOTPRINTS_URL: FOOTPRINTS_URL,
    PREVIEW_FOOTPRINTS_URL: PREVIEW_FOOTPRINTS_URL,
    CSRF: CSRF,
    collectAreas: collectAreas,
    setStatus: setStatus,
  });
  const loadFootprints = _fp.loadFootprints;
  const setFootprintsVisible = _fp.setFootprintsVisible;
  const reloadFootprintsDebounced = Microplans.debounce(loadFootprints, 600);
  // The picked wards to re-list in the boundary rail on load. Stashed because the
  // admin-boundary layer and the plan payload arrive in an undefined order — restore
  // fires from whichever lands last (on plan load; again right after the admin layer
  // registers), so the rail repopulates regardless of the race. Declared HERE, above
  // the map-panel block that calls tryRestoreBoundaryRail(), so it isn't in the TDZ.
  let pendingBoundaryRestore = null;
  function tryRestoreBoundaryRail() {
    if (
      adminBoundaries &&
      pendingBoundaryRestore &&
      pendingBoundaryRestore.length
    )
      adminBoundaries.restore(pendingBoundaryRestore);
  }
  if (map && window.MicroplansMapPanel && $('map-panel-mount')) {
    mapPanel = MicroplansMapPanel.create({ map, mount: $('map-panel-mount') });
    fpLayer = mapPanel.registerLayer({
      id: 'footprints',
      label: 'Building footprints',
      color: '#f59e0b',
      meta: '',
      onToggle: async (isOn, layer) => {
        footprintsOn = isOn;
        if (isOn) {
          const ok = await loadFootprints();
          if (!ok) {
            layer.setEnabled(false, false);
            footprintsOn = false;
            return;
          }
        }
        setFootprintsVisible(isOn);
      },
    });
    window.__mpPanel = mapPanel;

    // Service-delivery layer — re-homed from the (removed) setup page. Registers
    // into the panel, driven by the shared multi-select opportunity picker; a
    // derived boundary lands in the MapboxDraw area layer (`draw`, lazy).
    if (window.MicroplansServiceDelivery && $('sd-picker') && SD_PREVIEW_URL) {
      MicroplansServiceDelivery.register({
        panel: mapPanel,
        map,
        csrf: CSRF,
        pickerEl: $('sd-picker'),
        deriveHost: $('area-draw'),
        urls: {
          preview: SD_PREVIEW_URL,
          pipelines: SD_PIPELINES_URL,
          derive: DERIVE_BOUNDARY_URL,
        },
        onBoundary: (feature) => {
          const geom = feature.geometry;
          const polys =
            geom.type === 'MultiPolygon'
              ? geom.coordinates.map((c) => ({
                  type: 'Polygon',
                  coordinates: c,
                }))
              : [geom];
          // In sampling mode a derived boundary belongs to the active study arm.
          polys.forEach((g) => {
            if (draw)
              draw.add({
                type: 'Feature',
                geometry: g,
                properties: isTwoArm() ? { arm: currentArm } : {},
              });
          });
          Microplans.fitTo(map, feature);
          if (typeof setAreaInput === 'function') setAreaInput('draw');
        },
      });
    }

    // Admin "Boundaries" layer — render the boundaries we have for the region as
    // outlines; smallest-wins inspect; in the area phase Shift/⌘-click (or a search
    // result) adds the boundary's full geometry to the MapboxDraw area layer.
    if (window.MicroplansAdminBoundaries && BOUNDARY_VIEWPORT_URL) {
      const adminDrawIds = {}; // boundary_id -> [draw feature ids]
      function adminAddGeometry(boundaryId, geom, arm, desc) {
        if (!draw) return;
        // In sampling mode each picked boundary belongs to a study arm (set via the
        // per-boundary pill in the rail). Tag the draw feature so collectArmAreas +
        // the sample paint read it; coverage mode carries no arm.
        const props = isTwoArm() ? { arm: arm || 'intervention' } : {};
        // Tag the draw feature with its source boundary id so the below-map
        // planning table's per-row ✕ can remove it via adminBoundaries.removeArea.
        props.boundaryId = boundaryId;
        // Tag with the source ward/LGA/state so coverage can attribute each work
        // area to its ward (CSV + per-area metrics). LGA = immediate parent, state =
        // the one above it in the "… › State › LGA" chain (country dropped).
        if (desc) {
          const chain = String(desc.parent_name || '')
            .split('›')
            .map((s) => s.trim())
            .filter(Boolean);
          props.ward = desc.name || '';
          // Prefer the structured names (correct by construction); fall back to the
          // positional parent-name chain only when they're absent (older sources).
          props.lga = desc.lga || (chain.length ? chain[chain.length - 1] : '');
          props.state =
            desc.state || (chain.length >= 2 ? chain[chain.length - 2] : '');
          // Country (alpha-3) so the planning table's column headers can use that
          // country's admin vocabulary (State/LGA/Ward vs County/Sub-county/…).
          if (desc.country) props.country = desc.country;
          // Per-source populations, so the post-creation per-area visit table can
          // auto-fill expected-visit targets from a chosen population source.
          if (desc.populations) props.populations = desc.populations;
        }
        const polys =
          geom.type === 'MultiPolygon'
            ? geom.coordinates.map((c) => ({ type: 'Polygon', coordinates: c }))
            : [geom];
        adminDrawIds[boundaryId] = [];
        polys.forEach((g) => {
          const ids = draw.add({
            type: 'Feature',
            geometry: g,
            properties: { ...props },
          });
          (ids || []).forEach((id) => adminDrawIds[boundaryId].push(id));
        });
        if (typeof refreshAreaStats === 'function') refreshAreaStats();
      }
      // Re-tag a picked boundary's draw feature(s) when its arm pill changes, so the
      // next Generate samples it under the right arm.
      function adminSetArm(boundaryId, arm) {
        if (!draw || !isTwoArm()) return;
        (adminDrawIds[boundaryId] || []).forEach((id) => {
          try {
            draw.setFeatureProperty(id, 'arm', arm);
          } catch (_) {}
        });
      }
      function adminRemoveGeometry(boundaryId) {
        if (draw && adminDrawIds[boundaryId])
          draw.delete(adminDrawIds[boundaryId]);
        delete adminDrawIds[boundaryId];
        if (typeof refreshAreaStats === 'function') refreshAreaStats();
      }
      adminBoundaries = MicroplansAdminBoundaries.register({
        panel: mapPanel,
        map,
        csrf: CSRF,
        controlsHost: document.getElementById('area-admin'),
        urls: {
          viewport: BOUNDARY_VIEWPORT_URL,
          geometry: ADMIN_AREA_GEOMETRY_URL,
          areas: ADMIN_AREAS_URL,
          compareSurrounding: COMPARE_SURROUNDING_URL,
        },
        // Surrounding-ward control finder renders its ranked results below the map.
        comparePanel: document.getElementById('surrounding-compare'),
        getSamplingConfig: () => samplingConfig(),
        getCountryIso: () =>
          (typeof OPP_COUNTRY_ISO !== 'undefined' && OPP_COUNTRY_ISO) || null,
        isAreaPhase: () => {
          const d = document.querySelector('details.area-def');
          return !!(d && d.open);
        },
        onAreaAdd: (boundaryId, geometry, feature, arm) => {
          adminAddGeometry(boundaryId, geometry, arm, feature);
          autofillFromBoundary(feature);
          recordWardPopulation(boundaryId, feature);
        },
        onAreaRemove: (boundaryId) => {
          adminRemoveGeometry(boundaryId);
          forgetWardPopulation(boundaryId);
        },
        onArmChange: (boundaryId, arm) => adminSetArm(boundaryId, arm),
        armEnabled: () => isTwoArm(),
      });
      // Boundaries layer: ON for a fresh plan (pick wards + click-select straight
      // away); OFF once the plan has work areas, so the map shows ONLY the selected
      // wards' outlines (the plan-boundaries overlay), not every ward in view — you
      // can't edit boundaries post-creation anyway. Defer to style-load: toggling
      // adds/removes map layers, which THROWS if the style isn't ready yet (and would
      // halt the rest of init, killing every rail button).
      if (adminBoundaries) {
        const created = Array.isArray(WAS) && WAS.length > 0;
        const applyBoundaryState = () => {
          try {
            if (!PLAN_ID) adminBoundaries.enable();
            else if (created) adminBoundaries.disable();
          } catch (e) {
            /* style not ready / layer race — non-fatal */
          }
        };
        if (map.isStyleLoaded && map.isStyleLoaded()) applyBoundaryState();
        else map.once('load', applyBoundaryState);
      }
      // The plan may have loaded its wards before this layer registered — now that
      // adminBoundaries exists, repopulate the rail (no-op if nothing pending).
      tryRestoreBoundaryRail();
    }
  }

  // ---- render ----
  // Optimistic-concurrency token. Every plan payload (load + each save response)
  // carries the current `revision`; we echo it back on the next save so the
  // server can 409 if someone else changed the plan in between.
  let planRevision = null;
  // A 409 = the plan changed in another tab/session since we loaded it; saving
  // would clobber the newer state. Warn and reload to the latest.
  function handleConflict(resp, data, setMsg) {
    if (resp.status !== 409) return false;
    setMsg(
      (data && data.detail ? data.detail + ' ' : '') +
        'Reloading to the latest…',
    );
    setTimeout(() => location.reload(), 2000);
    return true;
  }
  // Celery-offloaded mutations (regroup/reassign/regenerate) surface the same
  // conflict as a completed task result {status:"conflict"} rather than a 409.
  function conflictResult(data, setMsg) {
    if (!data || data.status !== 'conflict') return false;
    setMsg((data.detail ? data.detail + ' ' : '') + 'Reloading to the latest…');
    setTimeout(() => location.reload(), 2000);
    return true;
  }
  let lastPlanData = null;
  // #7: the create button is enabled only once ≥1 area shows in the planning table
  // AND building counts have been fetched ("Update table"). On an existing plan the
  // button is "Regenerate", left enabled.
  function syncCreateEnabled() {
    const btn = $('btn-apply-area');
    if (!btn) return;
    if (planExists()) {
      btn.disabled = false;
      return;
    }
    btn.disabled = !(planningRows().length > 0 && !!SETUP_COUNTS);
  }
  // review/partner_panels.js saved something on this plan: carry its new version on.
  window.addEventListener('microplans:revision', (e) => {
    planRevision = e.detail.revision;
  });
  function render(data, opts) {
    if (data && data.revision !== undefined) planRevision = data.revision;
    window.dispatchEvent(
      new CustomEvent('microplans:plan', {
        detail: { revision: planRevision, mode: data && data.mode },
      }),
    );
    WAS = data.work_areas || [];
    if (data && data.area_populations) AREA_POPS = data.area_populations;
    if (data && data.area_targets) AREA_TARGETS = data.area_targets;
    lastPlanData = data; // for the map-load retry of the boundary overlay
    // Purely informational — WA Revisit's Phase 3 hand-off tags every plan it
    // creates via run_meta.source (core/handoff.py:create_plan_from_locked_run).
    // No other review-page behavior branches on this; it's additive labeling
    // only, per this app's zero-footprint architecture constraint.
    const banner = $('mopup-mode-banner');
    if (banner) {
      const isMopup = !!(
        data &&
        data.run_meta &&
        data.run_meta.source === 'chc_mopup'
      );
      banner.classList.toggle('hidden', !isMopup);
      if (isMopup)
        banner.textContent =
          '↻ ' +
          (data.run_meta.round === 'r2' ? 'WA Revisit R2' : 'WA Revisit') +
          ' plan (run #' +
          data.run_meta.mopup_run_id +
          ')';
    }
    renderSummary(data.summary || {});
    renderKpis(data.kpis || {});
    renderTable();
    renderVisitsTable();
    renderSetupTable(); // keep the planning table filled after create/regenerate
    refreshMap(opts); // opts.fit re-centers the map — only pass it when the
    // geometry itself may have moved (e.g. Regenerate); everyday edits omit it
    // so the viewport stays put (see refreshMap).
    // Keep the plan's boundary outlines on the map on every render (create,
    // regenerate, save, filter) — not just the sampling-overlay path.
    drawPlanBoundaries(data);
    setSelState();
    syncPlanTools();
    syncCreateEnabled();
    // A pinned single/bulk Inspect panel (from a prior click/shift-click) shows a
    // snapshot taken at click time — without this, it stays stale after an edit
    // (e.g. "Move to group…") even though WAS/the map already reflect the change.
    revertInspect();
  }

  // Grey-out: grouping / assignment / bulk / export all act on a plan's work areas,
  // so they stay visible-but-disabled (and the hint shows) until work areas exist —
  // i.e. until Generate plan has run — then enable. Driven off WAS.
  function syncPlanTools() {
    const hasWAs = Array.isArray(WAS) && WAS.length > 0;
    [
      'btn-regroup',
      'btn-reassign',
      'bulk-exclude',
      'bulk-regroup',
      'bulk-reassign',
      'btn-export',
      'btn-apply-filters',
    ].forEach((id) => {
      const el = $(id);
      if (el) el.disabled = !hasWAs;
    });
    [
      'group-strategy-card',
      'assign-workers-card',
      'bulk-card',
      'filter-card',
      'visits-card',
    ].forEach((id) => {
      const el = $(id);
      if (el) {
        el.classList.toggle('opacity-50', !hasWAs);
        el.classList.toggle('pointer-events-none', !hasWAs);
      }
    });
    const hint = $('plan-tools-hint');
    if (hint) hint.classList.toggle('hidden', hasWAs);
    if (typeof previewFilters === 'function') previewFilters();
  }

  // --- sampling overlay replay (load / create-in-place / regenerate) -----------
  // A saved sampling plan stores its ward boundaries (input_areas) + selected-PSU
  // hulls + per-arm stats. Replaying them makes a reopened plan look exactly like
  // the just-created one. Deferred to map-ready (the plan fetch may resolve first).
  let pendingSampling = null;
  // Persistent outline overlay of the plan's input areas (the picked/drawn ward
  // boundaries), so a CREATED plan keeps showing its boundaries on top of the work
  // areas. Outline-only (fillOpacity 0) so the work-area fills stay visible. Applies
  // to coverage AND sampling; sampling additionally re-adds them to the draw surface.
  function drawPlanBoundaries(d) {
    if (!map || !mapReady || !(window.ConnectMap && window.ConnectMap.boundary))
      return;
    const inputs = Array.isArray(d && d.input_areas) ? d.input_areas : [];
    const feats = inputs
      .filter((a) => a && a.geometry)
      .map((a, i) => ({
        type: 'Feature',
        geometry: a.geometry,
        properties: { ward: a.ward || a.name || `Area ${i + 1}` },
      }));
    if (window.ConnectMap.remove)
      window.ConnectMap.remove(map, ['plan-boundaries']);
    if (!feats.length) return;
    window.ConnectMap.boundary(
      map,
      'plan-boundaries',
      { type: 'FeatureCollection', features: feats },
      {
        mutedColor: '#7c3aed',
        fillOpacity: 0,
        lineWidth: 2.5,
        label: false, // ward names already show in the planning table; keep the map clean
      },
    );
  }
  function drawSamplingOverlay() {
    const d = pendingSampling;
    if (!d || !map || !mapReady || !draw) return;
    pendingSampling = null;
    // Show the plan's boundary outlines for every mode (coverage included).
    drawPlanBoundaries(d);
    if (d.mode !== 'sampling' && d.mode !== 'followup') return;
    // Re-add the picked ward boundaries to the draw surface so they're visible AND
    // collectArmAreas (Regenerate) can read them back.
    const inputs = Array.isArray(d.input_areas) ? d.input_areas : [];
    if (inputs.length) {
      try {
        draw.deleteAll();
        inputs.forEach((a) => {
          const g = a && a.geometry;
          if (!g) return;
          const polys =
            g.type === 'MultiPolygon'
              ? g.coordinates.map((c) => ({ type: 'Polygon', coordinates: c }))
              : [g];
          polys.forEach((poly) =>
            draw.add({
              type: 'Feature',
              geometry: poly,
              properties: { arm: a.arm || 'intervention' },
            }),
          );
        });
        if (typeof refreshAreaStats === 'function') refreshAreaStats();
        // Rehydrate the left-rail boundary list so a reopened plan shows its picked
        // wards (name + arm pill) like during creation. Rail-only — the draw
        // features added above already render the wards on the map. The admin layer
        // may not be registered yet, so stash + try (it also fires post-register).
        pendingBoundaryRestore = inputs;
        tryRestoreBoundaryRail();
      } catch (_) {
        /* draw not ready — map-load will retry */
      }
    }
    // Redraw the selected-PSU hulls + restore Sample details. No pins: the work
    // areas already represent the surveyed houses (keeps created == opened).
    const hulls = d.psu_hulls || { type: 'FeatureCollection', features: [] };
    if (hulls.features && hulls.features.length) {
      renderSample({
        hulls,
        pins: { type: 'FeatureCollection', features: [] },
        stats: d.sampling_stats || [],
      });
    }
  }

  // Apply a plan payload (from load, create-in-place, or regenerate): forms + work
  // areas + KPIs, then the sampling overlay, then tool enablement — one path so the
  // three entry points can never diverge.
  function applyPlanData(d) {
    prefillSetupForm(d);
    render(d);
    pendingSampling = d;
    drawSamplingOverlay();
    renderFollowup(d);
  }

  // ---- follow-up study ---------------------------------------------------------
  // Per-group counts + the two downloads (the firm's blinded list, the owner's key).
  // The plan payload never carries the key itself, only the counts.
  const FOLLOWUP_GROUPS = [
    ['treated', 'Treated', 'Referred for treatment at screening'],
    ['screened_not_treated', 'Screened, not treated', 'Sampled across workers'],
    [
      'intervention_area',
      'Intervention rooftops',
      'Area sample, intervention ward',
    ],
    ['comparison_area', 'Comparison rooftops', 'Area sample, comparison ward'],
  ];
  let FOLLOWUP_FIRM_URL = CFG.followup_firm_url;
  let FOLLOWUP_KEY_URL = CFG.followup_key_url;
  function renderFollowup(d) {
    const box = $('followup-readout');
    if (!box) return;
    const fu = d && d.mode === 'followup' ? d.followup : null;
    if (fu) {
      if (fu.opportunity_id && $('fu-opportunity'))
        $('fu-opportunity').value = fu.opportunity_id;
      if (fu.referred_path && $('fu-referred-path'))
        $('fu-referred-path').value = fu.referred_path;
      const c = fu.config || {};
      if (c.treated_census_max != null && $('fu-treated-max'))
        $('fu-treated-max').value = c.treated_census_max;
      if (c.not_treated_n != null && $('fu-not-treated-n'))
        $('fu-not-treated-n').value = c.not_treated_n;
      // The rooftop settings the study was drawn with, so a regenerate keeps them.
      const fc = fu.frame_config || {};
      const setVal = (id, v) => {
        if (v != null && $(id)) $(id).value = v;
      };
      setVal('cfg-target-clusters', fc.target_clusters);
      setVal('cfg-primary', fc.primary_per_psu);
      setVal('cfg-alternate', fc.alternates_per_psu);
      setVal('cfg-bands', fc.size_balance_bands);
      setVal('cfg-min-confidence', fc.min_confidence);
      setVal('cfg-area-min', fc.area_min_m2);
      setVal('cfg-area-max', fc.area_max_m2);
      if (Array.isArray(fc.sources))
        document
          .querySelectorAll('.src-cb')
          .forEach((cb) => (cb.checked = fc.sources.includes(cb.value)));
    }
    const summary = fu && fu.summary;
    box.classList.toggle('hidden', !summary);
    if (!summary) return;
    const byGroup = summary.by_group || {};
    const fmt = (n) => Number(n || 0).toLocaleString();
    $('followup-total').textContent = `${fmt(summary.total)} households`;
    $('followup-groups').innerHTML = FOLLOWUP_GROUPS.map(
      ([k, label, hint]) =>
        `<div class="fu-group" data-group="${esc(k)}"><div class="l">${esc(
          label,
        )}</div><div class="n">${esc(fmt(byGroup[k]))}</div><div class="d">${esc(
          hint,
        )}</div></div>`,
    ).join('');
    const f = summary.frame || {};
    const dropped = (f.dropped || {}).outside_intervention_ward || 0;
    const noGps = (f.dropped || {}).no_gps || 0;
    $('followup-frame').textContent =
      `Opportunity ${fu.opportunity_id}: ${fmt(f.screened_in_ward)} children screened inside the ` +
      `intervention ward, ${fmt(f.referred_in_ward)} referred. ` +
      `${fmt(dropped)} screened elsewhere and ${fmt(noGps)} without GPS are left out.`;
    // An area group that drew fewer rooftops than planned says so, and why.
    const shortBox = $('followup-area-shortfall');
    if (shortBox) {
      const notes = (f.area_samples || []).filter((a) => a && a.note);
      shortBox.innerHTML = notes
        .map((a) => `<p data-group="${esc(a.group)}">${esc(a.note)}</p>`)
        .join('');
      shortBox.classList.toggle('hidden', !notes.length);
    }
    const urls = d.urls || {};
    if (urls.followup_firm) FOLLOWUP_FIRM_URL = urls.followup_firm;
    if (urls.followup_key) FOLLOWUP_KEY_URL = urls.followup_key;
    if ($('followup-firm-link'))
      $('followup-firm-link').href = FOLLOWUP_FIRM_URL || '#';
    if ($('followup-key-link'))
      $('followup-key-link').href = FOLLOWUP_KEY_URL || '#';
    renderFollowupBatches(fu);
  }

  // A recurring study: one row per monthly batch, with its two files once issued.
  function followupBatchUrl(kind, number, which) {
    const tpl = CFG.followup_batch_url_template || '';
    return tpl
      .replace('KIND', kind)
      .replace('999999', String(number))
      .replace('WHICH', which);
  }
  function renderFollowupBatches(fu) {
    const box = $('followup-batches');
    if (!box) return;
    const rec = fu && fu.recurring;
    const batches = (rec && rec.batches) || [];
    box.classList.toggle('hidden', !batches.length);
    if (!batches.length) return;
    // Under a confirmed plan every household goes to Connect at once, so each file is there already.
    const planned = (rec.full_plan && rec.full_plan.batches) || {};
    const weekly = (rec.config || {}).cadence === 'week';
    const rows = batches
      .map((b) => {
        const files =
          b.issued_at || planned[b.number]
            ? `<a class="underline" href="${esc(
                followupBatchUrl('batch', b.number, 'work_areas'),
              )}" download>Connect work areas</a> · <a class="underline" href="${esc(
                followupBatchUrl('batch', b.number, 'households'),
              )}" download>list</a>`
            : '<span class="text-gray-400">not planned yet</span>';
        return `<tr><td class="pr-2">Batch ${esc(b.number)} <span class="text-gray-400">(Q${esc(
          b.quarter,
        )}·${esc(b.batch)})</span></td><td class="pr-2">${esc(
          b.households,
        )} households</td><td>${files}</td></tr>`;
      })
      .join('');
    const draws = ((rec && rec.backcheck_draws) || [])
      .map(
        (d) =>
          `<tr><td class="pr-2">Back checks ${esc(d.draw)}</td><td class="pr-2">${esc(
            d.rows,
          )} households</td><td><a class="underline" href="${esc(
            followupBatchUrl('backcheck', d.draw, 'work_areas'),
          )}" download>Connect work areas</a> · <a class="underline" href="${esc(
            followupBatchUrl('backcheck', d.draw, 'organisation'),
          )}" download>list for the organisation</a></td></tr>`,
      )
      .join('');
    box.innerHTML =
      `<div class="font-semibold text-gray-700 uppercase tracking-wide mb-1">${
        weekly ? 'Weekly' : 'Monthly'
      } batches</div>` + `<table>${rows}${draws}</table>`;
  }

  // Defaults for a new study: the RUTF outcome field, and ?opportunity= from the link.
  (function initFollowupForm() {
    const cfg = $('followup-config');
    if (!cfg) return;
    if ($('fu-referred-path') && !$('fu-referred-path').value)
      $('fu-referred-path').value = cfg.dataset.defaultReferredPath || '';
    if (
      $('fu-opportunity') &&
      !$('fu-opportunity').value &&
      cfg.dataset.defaultOpportunity
    )
      $('fu-opportunity').value = cfg.dataset.defaultOpportunity;
  })();
  function chip(label, value, hint) {
    // A KPI tile: small uppercase label (with an info icon carrying the full
    // explanation as a native tooltip — same dotted-underline pattern as the
    // sample-config hints above the map) over a large display-font figure.
    return `<div class="border border-gray-200 rounded-lg px-3 py-2 bg-white">
      <div class="text-[9.5px] uppercase tracking-wide text-gray-400 font-semibold">${esc(
        label,
      )}${
        hint
          ? ` <span class="kpi-info" title="${esc(hint)}">&#9432;</span>`
          : ''
      }</div>
      <div class="text-[18px] font-extrabold tracking-tight text-gray-900 tabular-nums" style="font-family:'Bricolage Grotesque','Work Sans',sans-serif">${esc(
        value,
      )}</div></div>`;
  }
  function renderKpis(k) {
    lastKpis = k; // so a breakdown-table sort click can re-render without a re-fetch
    const p = k.plan || {};
    const balLabel = p.has_population ? 'Pop imbalance' : 'Bldg imbalance';
    const balVal = p.has_population
      ? p.pop_imbalance_pct
      : p.building_imbalance_pct;
    // The KPI strip only exists once the plan-review DOM is present. During
    // create-in-place (Generate plan on a fresh /new/ page) renderKpis can fire
    // before that DOM is adopted — no-op rather than throw (which would surface a
    // spurious "Failed" even though the plan was created fine).
    const strip = $('kpi-strip');
    if (!strip) return;
    strip.innerHTML = [
      chip(
        'Worst travel',
        (p.max_spread_km ?? 0) + ' km',
        'The single longest distance between any two work areas within the same group — the worst-case walk in the whole plan (not an average).',
      ),
      chip(
        'Mean travel',
        (p.mean_spread_km ?? 0) + ' km',
        'The average of that same "longest distance within a group" measure, across every group (±' +
          (p.std_spread_km ?? 0) +
          ' std deviation).',
      ),
      chip(
        balLabel,
        balVal == null ? '—' : balVal + ' %',
        '(biggest group’s total − smallest group’s total) ÷ average group total × 100 — how lopsided group sizes are relative to the average. Over 100% means the size gap between your biggest and smallest group exceeds the average group size itself.',
      ),
      chip(
        p.has_population ? 'Pop std' : 'Bldg std',
        (p.has_population ? p.pop_std : p.building_std) ?? '—',
        'Standard deviation of ' +
          (p.has_population ? 'population' : 'building') +
          ' totals across groups — same idea as imbalance (how uneven group sizes are), but in raw ' +
          (p.has_population ? 'people' : 'buildings') +
          ', and less swayed by a single extreme group.',
      ),
      // This number is the share of the ward's buildings that survived EXCLUSION —
      // it says nothing about how many get visited. On a coverage plan those are the
      // same thing, so "Coverage" is right. On a sampling plan they are opposites: a
      // sample deliberately visits a fraction of the frame, and a "Coverage 100 %"
      // chip beside a few hundred sampled rooftops reads as "we visit every
      // household". Same number, honest name.
      isTwoArm()
        ? chip(
            'Frame retained',
            (k.coverage_pct ?? 100) + ' %',
            'Share of the ward’s buildings kept in the sampling FRAME after exclusions — the population the sample is drawn from. This is not survey coverage: a sample visits a subset of this frame by design.',
          )
        : chip(
            'Coverage',
            (k.coverage_pct ?? 100) + ' %',
            'Share of all buildings in the ward that made it into the active plan: active buildings ÷ (active + excluded buildings) × 100.',
          ),
      chip(
        'Excluded',
        (k.excluded ? k.excluded.count : 0) + ' areas',
        'Work areas explicitly marked Excluded — dropped from every other metric on this panel. (' +
          (k.excluded ? k.excluded.buildings : 0) +
          ' buildings sit in those excluded areas.)',
      ),
      // A follow-up study's "groups" are just its wards: no chip for them.
      mpMode === 'followup' && k.dimension !== 'worker'
        ? ''
        : chip(
            k.dimension === 'worker' ? 'Workers' : 'Groups',
            p.territory_count ?? 0,
            k.dimension === 'worker'
              ? 'Number of distinct workers with assigned work areas.'
              : 'Number of distinct work-area groups (WAGs). Switches to counting workers once any are assigned.',
          ),
    ].join('');
    const flwDim = $('flw-dim');
    if (flwDim)
      flwDim.textContent = k.dimension === 'worker' ? 'Worker' : 'Group';
    // Section heading follows the dimension too: groups until workers are assigned.
    const flwTitle = $('flw-section-title');
    if (flwTitle)
      flwTitle.textContent =
        k.dimension === 'worker'
          ? 'Per-worker breakdown'
          : 'Per-group breakdown';
    const showPop = !!p.has_population;
    const flwPopCol = $('flw-pop-col');
    if (flwPopCol) flwPopCol.style.display = showPop ? '' : 'none';
    const flwBody = $('flw-body');
    if (!flwBody) return;
    const territories = (k.territories || []).slice();
    const flwGetter = FLW_SORT_GETTERS[flwSortKey] || FLW_SORT_GETTERS.name;
    territories.sort((a, b) => {
      const va = flwGetter(a),
        vb = flwGetter(b);
      if (va < vb) return -1 * flwSortDir;
      if (va > vb) return 1 * flwSortDir;
      return 0;
    });
    flwBody.innerHTML = territories
      .map(
        (t) =>
          `<tr class="border-b"><td class="p-1.5 font-medium">${esc(
            t.name,
          )}</td>
        <td class="p-1.5">${t.work_areas}</td>
        <td class="p-1.5">${(t.buildings || 0).toLocaleString()}</td>
        ${
          showPop
            ? `<td class="p-1.5">${
                t.population ? t.population.toLocaleString() : '—'
              }</td>`
            : ''
        }
        <td class="p-1.5">${(t.expected_visits || 0).toLocaleString()}</td>
        <td class="p-1.5">${t.spread_km}</td></tr>`,
      )
      .join('');
    // Sort indicators on the breakdown table's head (mirrors the WA table).
    document.querySelectorAll('.flw-th').forEach((th) => {
      const active = th.dataset.flwSort === flwSortKey;
      th.classList.toggle('is-sorted', active);
      const ind = th.querySelector('.sort-ind');
      if (ind) ind.textContent = active ? (flwSortDir === 1 ? '↑' : '↓') : '';
    });
  }
  function renderSummary(s) {
    const row = (label, val) =>
      `<div class="flex justify-between"><dt class="text-gray-500">${label}</dt><dd class="font-medium">${val}</dd></div>`;
    let html =
      row('Active areas', s.active ?? 0) +
      row('Excluded', s.excluded ?? 0) +
      row('Buildings (active)', (s.buildings_active ?? 0).toLocaleString()) +
      row('Expected visits', (s.expected_visits_active ?? 0).toLocaleString());
    // Per-ward breakdown when the plan spans more than one distinct area (#10).
    const areas = Object.values(s.by_area || {});
    if (areas.length > 1) {
      areas.sort((a, b) => b.work_areas - a.work_areas);
      html +=
        `<div class="mt-2 pt-2 border-t border-gray-100"><div class="text-[10px] uppercase tracking-wide text-gray-400 mb-1">By ward</div>` +
        areas
          .map(
            (a) =>
              `<div class="flex justify-between gap-2 text-[11px]"><span class="text-gray-600 truncate" title="${esc(
                a.ward,
              )}${a.lga ? ' — ' + esc(a.lga) : ''}">${esc(a.ward)}</span>` +
              `<span class="text-gray-500 tabular-nums shrink-0">${
                a.work_areas
              } WA · ${a.buildings.toLocaleString()} bld · ${a.expected_visits.toLocaleString()} v</span></div>`,
          )
          .join('') +
        `</div>`;
    }
    // The summary/metrics DOM is absent until a plan exists (create-in-place on a
    // fresh /new/ page renders before its first paint), so guard the write.
    const summaryEl = $('summary');
    if (summaryEl) summaryEl.innerHTML = html;
    renderDimSidebar(s);
  }
  function renderDimSidebar(s) {
    // The dim sidebar DOM is absent until a plan exists (create-in-place renders
    // before its first paint on a fresh /new/ page), so guard the writes.
    const byDim = $('by-dim');
    if (!byDim) return;
    // Sidebar contents follow the active dimension (worker | group).
    const bucket = (colorDim === 'worker' ? s.by_worker : s.by_group) || {};
    // Don't list the synthetic "(unassigned)" bucket — empty key is the visual.
    const rows = Object.keys(bucket)
      .filter((k) => k && k !== '(unassigned)')
      .sort((a, b) => bucket[b].work_areas - bucket[a].work_areas);
    if (!rows.length) {
      byDim.innerHTML = `<span class="text-gray-400 text-xs">no ${
        colorDim === 'worker' ? 'workers assigned' : 'groups defined'
      }</span>`;
    } else {
      byDim.innerHTML = rows
        .map((name) => {
          const cls =
            'worker-row text-xs ' + (activeDim === name ? 'is-active' : '');
          return `<div class="${cls}" data-dim="${esc(name)}">
          <span class="sw" style="background:${colorFor(name)}"></span>
          <span class="nm">${esc(name)}</span>
          <span class="ct">${bucket[name].work_areas} · ${bucket[
            name
          ].buildings.toLocaleString()}</span>
        </div>`;
        })
        .join('');
    }
    const dimClear = $('dim-clear');
    if (dimClear) dimClear.classList.toggle('hidden', activeDim === null);
  }
  // ---- sort + collapse state for the work-area table ----
  let sortKey = 'work_area_group'; // start grouped by group name
  let sortDir = 1; // 1 = asc, -1 = desc
  const collapsedGroups = new Set();
  const SORT_GETTERS = {
    id: (w) => String(w.id || ''),
    work_area_group: (w) => String(w.work_area_group || ''),
    opportunity_access: (w) => String(w.opportunity_access || ''),
    building_count: (w) => Number(w.building_count || 0),
    expected_visit_count: (w) => Number(w.expected_visit_count || 0),
    status: (w) => String(w.status || ''),
  };

  // ---- sort state for the per-group/per-worker breakdown table ----
  let flwSortKey = 'name';
  let flwSortDir = 1;
  let lastKpis = null; // re-render on a new sort click without re-fetching
  const FLW_SORT_GETTERS = {
    name: (t) => String(t.name || ''),
    work_areas: (t) => Number(t.work_areas || 0),
    buildings: (t) => Number(t.buildings || 0),
    population: (t) => Number(t.population || 0),
    expected_visits: (t) => Number(t.expected_visits || 0),
    spread_km: (t) => Number(t.spread_km || 0),
  };

  // In the planning phase every active area is "UNASSIGNED" — the execution
  // default that flips to VISITED once Connect runs the plan. Shown next to an
  // assigned worker the raw word reads as "no worker", so render it as the
  // planning-phase "Planned" (muted); execution states pass through verbatim.
  function statusLabel(status) {
    const s = String(status || 'UNASSIGNED');
    if (s === 'UNASSIGNED') return '<span class="text-gray-400">Planned</span>';
    return esc(s);
  }

  function _cellRow(w) {
    const excluded = w.status === 'EXCLUDED';
    const id = esc(w.id);
    const field = DIM_FIELD[colorDim];
    const isHl = activeDim !== null && (w[field] || '') === activeDim;
    const tr = document.createElement('tr');
    tr.className =
      'wa-row border-b ' +
      (excluded ? 'excluded ' : '') +
      (selected.has(w.id) ? 'sel ' : '') +
      (isHl ? 'hl-worker ' : '');
    tr.innerHTML = `
      <td class="p-2"><input type="checkbox" class="rowsel" data-id="${id}" ${
        selected.has(w.id) ? 'checked' : ''
      }></td>
      <td class="p-2"><input class="cell-input rounded border-gray-200 text-xs" data-act="regroup" data-field="work_area_group" data-id="${id}" value="${esc(
        w.work_area_group || '',
      )}"></td>
      <td class="p-2 font-mono text-xs">${id}</td>
      <td class="p-2"><input class="cell-input rounded border-gray-200 text-xs" data-act="reassign" data-field="opportunity_access" data-id="${id}" value="${esc(
        w.opportunity_access || '',
      )}"></td>
      <td class="p-2">${(w.building_count ?? 0).toLocaleString()}</td>
      <td class="p-2"><input type="number" class="cell-input rounded border-gray-200 text-xs" data-act="resize" data-field="expected_visit_count" data-id="${id}" value="${
        w.expected_visit_count ?? 0
      }"></td>
      <td class="p-2 text-xs">${
        excluded
          ? `<span class="text-gray-500" title="${esc(
              w.excluded_reason || '',
            )}">Excluded</span>`
          : statusLabel(w.status)
      }</td>
      <td class="p-2">${
        excluded
          ? `<button class="text-xs text-brand-cornflower-blue" data-restore="${id}">restore</button>`
          : `<button class="text-xs text-red-600" data-exclude="${id}">exclude</button>`
      }</td>`;
    return tr;
  }

  function _groupHeaderRow(name, items) {
    const buildings = items.reduce((s, w) => s + (w.building_count || 0), 0);
    const visits = items.reduce((s, w) => s + (w.expected_visit_count || 0), 0);
    const workers = Array.from(
      new Set(items.map((w) => w.opportunity_access).filter(Boolean)),
    );
    const workerTxt =
      workers.length === 0
        ? '—'
        : workers.length === 1
          ? esc(workers[0])
          : `${workers.length} workers`;
    const collapsed = collapsedGroups.has(name);
    const selInGroup = items.reduce(
      (n, w) => n + (selected.has(w.id) ? 1 : 0),
      0,
    );
    const allSelected = selInGroup === items.length && items.length > 0;
    const noneSelected = selInGroup === 0;
    // Color swatch ties the row to the map's group fill color (same `colorFor`).
    const swatch = colorFor(name);
    const tr = document.createElement('tr');
    tr.className = 'wa-group-hdr' + (collapsed ? ' is-collapsed' : '');
    tr.dataset.groupToggle = name;
    // Lay the group summary out in per-column cells so each figure lines up
    // directly under its header (Work area / Worker / Buildings / Expected
    // visits / Status) — same column widths as the detail rows below it.
    tr.innerHTML = `
      <td class="p-2">
        <label class="ghdr-check" title="${
          allSelected ? 'Deselect all in group' : 'Select all in group'
        }">
          <input type="checkbox" class="grp-sel" data-group-sel="${esc(
            name,
          )}" ${allSelected ? 'checked' : ''}>
        </label>
        <span class="chev">${collapsed ? '▶' : '▼'}</span>
      </td>
      <td class="p-2">
        <span class="gn-sw" style="background:${swatch}"></span>
        <span class="gn">${esc(name)}</span>
      </td>
      <td class="p-2 meta">${items.length} work areas</td>
      <td class="p-2 meta">${workerTxt}</td>
      <td class="p-2 meta">${buildings.toLocaleString()}</td>
      <td class="p-2 meta">${visits.toLocaleString()}</td>
      <td class="p-2 meta">${noneSelected ? '' : `${selInGroup} selected`}</td>
      <td class="p-2"></td>`;
    // .indeterminate isn't a serializable attribute; set it after construct.
    const cb = tr.querySelector('.grp-sel');
    if (cb) cb.indeterminate = !allSelected && !noneSelected;
    return tr;
  }

  function renderTable() {
    const body = $('wa-body');
    // Absent until a plan exists (create-in-place renders before the table DOM is
    // present on a fresh /new/ page) — bail rather than throw on null.innerHTML.
    if (!body) return;
    body.innerHTML = '';
    const field = DIM_FIELD[colorDim];
    let rows = WAS.slice();
    if (activeDim !== null)
      rows = rows.filter((w) => (w[field] || '') === activeDim);
    // Sort rows by the active column.
    const getter = SORT_GETTERS[sortKey] || SORT_GETTERS.id;
    rows.sort((a, b) => {
      const va = getter(a),
        vb = getter(b);
      if (va < vb) return -1 * sortDir;
      if (va > vb) return 1 * sortDir;
      return 0;
    });
    // Bucket into groups preserving the sorted within-group order.
    const groups = new Map();
    rows.forEach((w) => {
      const g = w.work_area_group || '(no group)';
      if (!groups.has(g)) groups.set(g, []);
      groups.get(g).push(w);
    });
    // Group header ordering follows the Group column sort direction; otherwise
    // alphabetical so the layout is stable across other sorts.
    const dir = sortKey === 'work_area_group' ? sortDir : 1;
    const groupOrder = Array.from(groups.keys()).sort((a, b) =>
      a < b ? -dir : a > b ? dir : 0,
    );
    groupOrder.forEach((name) => {
      const items = groups.get(name);
      body.appendChild(_groupHeaderRow(name, items));
      if (collapsedGroups.has(name)) return;
      items.forEach((w) => body.appendChild(_cellRow(w)));
    });
    // Sort indicators on the table head.
    document.querySelectorAll('.wa-th').forEach((th) => {
      const active = th.dataset.sort === sortKey;
      th.classList.toggle('is-sorted', active);
      const ind = th.querySelector('.sort-ind');
      if (ind) ind.textContent = active ? (sortDir === 1 ? '↑' : '↓') : '';
    });
    const selCount = $('sel-count');
    if (selCount) selCount.textContent = `${selected.size} selected`;
  }

  // ---- column sort: click toggles asc/desc, clicking a new column starts asc.
  document.querySelectorAll('.wa-th').forEach((th) => {
    th.addEventListener('click', () => {
      const k = th.dataset.sort;
      if (sortKey === k) sortDir = -sortDir;
      else {
        sortKey = k;
        sortDir = 1;
      }
      renderTable();
    });
  });
  // Same pattern for the per-group/per-worker breakdown table.
  document.querySelectorAll('.flw-th').forEach((th) => {
    th.addEventListener('click', () => {
      const k = th.dataset.flwSort;
      if (flwSortKey === k) flwSortDir = -flwSortDir;
      else {
        flwSortKey = k;
        flwSortDir = 1;
      }
      if (lastKpis) renderKpis(lastKpis);
    });
  });

  // Select/deselect every cell whose work_area_group matches `name`.
  // Partial state (some-but-not-all selected) promotes to all-selected first
  // — matches how a click on a tri-state checkbox resolves the `indeterminate`
  // visual into a definite checked.
  function toggleGroupSelect(name) {
    const cellsInGroup = WAS.filter((w) => (w.work_area_group || '') === name);
    if (!cellsInGroup.length) return;
    const allOn = cellsInGroup.every((w) => selected.has(w.id));
    cellsInGroup.forEach((w) => {
      if (allOn) selected.delete(w.id);
      else selected.add(w.id);
    });
    renderTable();
    setSelState();
  }
  function toggleGroupCollapse(name) {
    if (collapsedGroups.has(name)) collapsedGroups.delete(name);
    else collapsedGroups.add(name);
    renderTable();
  }

  // ---- dimension filter (worker | group) ----
  function setActiveDim(name) {
    activeDim = name === activeDim ? null : name;
    renderDimSidebar(lastSummary);
    renderTable();
    setSelState();
  }
  function setColorDim(d) {
    colorDim = d;
    activeDim = null; // clear filter when switching dimensions
    $('dim-worker').classList.toggle('is-on', d === 'worker');
    $('dim-group').classList.toggle('is-on', d === 'group');
    $('dim-label').textContent = d === 'worker' ? 'Workers' : 'Groups';
    $('dim-label2').textContent = d === 'worker' ? 'worker' : 'group';
    // Legend reflects which dim is in the fill vs the outline.
    const fillLbl = $('legend-fill-dim'),
      outLbl = $('legend-outline-dim');
    if (fillLbl) fillLbl.textContent = d;
    if (outLbl) outLbl.textContent = d === 'worker' ? 'group' : 'worker';
    // Recompute per-feature fill + outline colors and push to the source.
    if (map && mapReady) {
      const src = map.getSource('wa');
      if (src) src.setData(fc());
    }
    renderDimSidebar(lastSummary);
    renderTable();
    setSelState();
  }
  let lastSummary = {};
  const origRenderSummary = renderSummary;
  renderSummary = function (s) {
    lastSummary = s;
    origRenderSummary(s);
  };
  on('by-dim', 'click', (e) => {
    const row = e.target.closest('.worker-row');
    if (!row) return;
    setActiveDim(row.dataset.dim);
  });
  on('dim-clear', 'click', () => {
    activeDim = null;
    renderDimSidebar(lastSummary);
    renderTable();
    setSelState();
  });
  on('dim-worker', 'click', () => setColorDim('worker'));
  on('dim-group', 'click', () => setColorDim('group'));

  // ---- edits ----
  async function edit(body) {
    $('status').textContent = 'Saving…';
    try {
      const resp = await post(
        EDIT_URL,
        Object.assign({ revision: planRevision }, body),
      );
      const data = await resp.json();
      if (handleConflict(resp, data, (m) => ($('status').textContent = m)))
        return;
      if (!resp.ok || data.status !== 'ok') {
        $('status').textContent = data.detail || 'HTTP ' + resp.status;
        return;
      }
      $('status').textContent = 'Saved.';
      render(data);
    } catch (e) {
      $('status').textContent = 'Failed: ' + e;
    }
  }
  function toggleSelect(id) {
    if (selected.has(id)) selected.delete(id);
    else selected.add(id);
    renderTable();
    setSelState();
  }

  // table interactions (delegated)
  on('wa-body', 'click', (e) => {
    const ex = e.target.closest('[data-exclude]');
    const rs = e.target.closest('[data-restore]');
    if (ex) {
      const reason = prompt('Reason for excluding this work area?');
      if (reason !== null)
        edit({ action: 'exclude', wa_id: ex.dataset.exclude, reason });
      return;
    }
    if (rs) {
      edit({ action: 'unexclude', wa_id: rs.dataset.restore });
      return;
    }
    const cb = e.target.closest('.rowsel');
    if (cb) {
      toggleSelect(cb.dataset.id);
      return;
    }
    // Click on a group header row → toggle collapse for that group.
    // Group-header checkbox: select/deselect all cells in this group. Sits
    // inside [data-group-toggle], so catch it FIRST and stop the bubble so the
    // collapse handler below doesn't also fire.
    const gsel = e.target.closest('[data-group-sel]');
    if (gsel) {
      e.stopPropagation();
      toggleGroupSelect(gsel.dataset.groupSel);
      return;
    }
    // Click on the group NAME specifically → filter the map + table to this
    // group, same as clicking a row in the Workers/Groups sidebar list. Also
    // sits inside [data-group-toggle], so it's caught first (before the
    // collapse-toggle fallback below) and doesn't also collapse the row.
    const gn = e.target.closest('.gn');
    if (gn) {
      const gnHdr = gn.closest('[data-group-toggle]');
      if (gnHdr) {
        if (colorDim !== 'group') setColorDim('group');
        setActiveDim(gnHdr.dataset.groupToggle);
      }
      return;
    }
    // Click on any other part of the group header row → toggle collapse.
    const hdr = e.target.closest('[data-group-toggle]');
    if (hdr) {
      toggleGroupCollapse(hdr.dataset.groupToggle);
    }
  });
  on('wa-body', 'change', (e) => {
    const inp = e.target.closest('[data-act]');
    if (!inp) return;
    const body = { action: inp.dataset.act, wa_id: inp.dataset.id };
    body[inp.dataset.field] =
      inp.dataset.act === 'resize' ? +inp.value : inp.value;
    edit(body);
  });
  on('sel-all', 'change', (e) => {
    selected.clear();
    if (e.target.checked) WAS.forEach((w) => selected.add(w.id));
    renderTable();
    setSelState();
  });

  // Collapse / expand every group at once — a 1444-row plan reads as ~N group
  // summary rows (each carrying its worker + counts) when collapsed.
  on('toggle-collapse-all', 'click', () => {
    const names = new Set(
      (WAS || []).map((w) => w.work_area_group || '(no group)'),
    );
    const anyExpanded = [...names].some((n) => !collapsedGroups.has(n));
    if (anyExpanded) {
      names.forEach((n) => collapsedGroups.add(n));
    } else {
      collapsedGroups.clear();
    }
    const btn = $('toggle-collapse-all');
    if (btn)
      btn.textContent = anyExpanded
        ? 'Expand all groups'
        : 'Collapse all groups';
    renderTable();
  });

  // bulk
  on('bulk-exclude', 'click', () => {
    if (!selected.size) return;
    const reason = prompt(`Reason for excluding ${selected.size} work areas?`);
    if (reason !== null)
      edit({ action: 'exclude', wa_ids: [...selected], reason });
  });
  on('bulk-regroup', 'click', () => {
    if (selected.size && $('bulk-group').value)
      edit({
        action: 'regroup',
        wa_ids: [...selected],
        work_area_group: $('bulk-group').value,
      });
  });
  on('bulk-reassign', 'click', () => {
    if (selected.size)
      edit({
        action: 'reassign',
        wa_ids: [...selected],
        opportunity_access: $('bulk-worker').value,
      });
  });

  // export
  // ---- Phase-1: re-group cells ----
  on('grp-strategy', 'change', () => {
    const s = $('grp-strategy').value;
    // barrier_aware is walkable clusters + barrier cuts, so it uses the same
    // target/max/min/buffer/reach inputs (exactly like walkable clusters).
    $('grp-bfs-params').classList.toggle(
      'hidden',
      s !== 'bfs_adjacency' && s !== 'barrier_aware',
    );
    $('grp-topup-note')?.classList.toggle(
      'hidden',
      s !== 'bfs_adjacency' && s !== 'barrier_aware',
    );
    $('grp-bbox-params').classList.toggle('hidden', s !== 'bbox');
    $('grp-balanced-params')?.classList.toggle('hidden', s !== 'balanced');
    $('grp-barrier-note')?.classList.toggle('hidden', s !== 'barrier_aware');
  });
  on('btn-regroup', 'click', async () => {
    if (!REGROUP_URL) {
      $('status').textContent = 'Regroup URL not available.';
      return;
    }
    const strategy = $('grp-strategy').value;
    const body = { strategy };
    if (strategy === 'bfs_adjacency' || strategy === 'barrier_aware') {
      body.target_buildings = +$('grp-target-buildings').value;
      body.max_buildings = +$('grp-max-buildings').value;
      body.buffer_distance_m = +$('grp-buffer-m').value;
      body.min_buildings = +$('grp-min-buildings').value;
      body.max_reach_m = +$('grp-reach-m').value;
    } else if (strategy === 'balanced') {
      body.n_groups = +$('grp-n-groups').value;
    } else {
      body.target_size = +$('grp-target-size').value;
    }
    $('btn-regroup').disabled = true;
    $('status').textContent = `Re-grouping (${strategy})…`;
    const t0 = performance.now();
    try {
      body.revision = planRevision;
      // Offloaded to Celery (BFS grouping over all cells) — enqueue + poll.
      const data = await Microplans.enqueueAndPoll(REGROUP_URL, body, {
        csrf: CSRF,
        onProgress: (m) => ($('status').textContent = m),
      });
      if (conflictResult(data, (m) => ($('status').textContent = m))) return;
      if (data.status !== 'ok') {
        $('status').textContent = data.detail || 'Re-group failed.';
      } else {
        const dt = ((performance.now() - t0) / 1000).toFixed(1);
        // Count distinct groups from the new work_areas response.
        const groups = new Set(
          (data.work_areas || []).map((w) => w.work_area_group),
        );
        $('status').textContent =
          `Re-grouped into ${groups.size} groups in ${dt}s.`;
        // Switch the map color dimension to Group so the new layout is
        // immediately visible. setColorDim also re-renders sidebar + table.
        setColorDim('group');
        render(data);
        // The form now matches the applied state; restamp baseline so the
        // Apply button greys back out until the user changes something again.
        grpBaseline = snapshotGrp();
      }
    } catch (e) {
      $('status').textContent = 'Re-group failed: ' + e;
    } finally {
      syncApplyButtons();
    }
  });

  // ---- Phase-2: re-assign CHWs ----
  on('asg-strategy', 'change', () => {
    const s = $('asg-strategy').value;
    $('asg-restarts-wrap').classList.toggle('hidden', s !== 'minimax_spread');
  });
  on('btn-reassign', 'click', async () => {
    if (!REASSIGN_URL) {
      $('status').textContent = 'Reassign URL not available.';
      return;
    }
    const strategy = $('asg-strategy').value;
    const workers = ($('asg-workers').value || '').trim();
    if (!workers) {
      $('status').textContent = 'Enter at least one worker name.';
      return;
    }
    const body = { strategy, workers };
    if (strategy === 'minimax_spread') body.restarts = +$('asg-restarts').value;
    $('btn-reassign').disabled = true;
    $('status').textContent = `Re-assigning (${strategy})…`;
    const t0 = performance.now();
    try {
      body.revision = planRevision;
      // Offloaded to Celery (minimax assignment over all groups) — enqueue + poll.
      const data = await Microplans.enqueueAndPoll(REASSIGN_URL, body, {
        csrf: CSRF,
        onProgress: (m) => ($('status').textContent = m),
      });
      if (conflictResult(data, (m) => ($('status').textContent = m))) return;
      if (data.status !== 'ok') {
        $('status').textContent = data.detail || 'Re-assign failed.';
      } else {
        const dt = ((performance.now() - t0) / 1000).toFixed(1);
        const assigned = new Set(
          (data.work_areas || [])
            .map((w) => w.opportunity_access)
            .filter(Boolean),
        );
        $('status').textContent =
          `Assigned to ${assigned.size} CHWs in ${dt}s.`;
        // Switch the map color dimension to Worker so the new assignment is visible.
        setColorDim('worker');
        render(data);
        asgBaseline = snapshotAsg();
      }
    } catch (e) {
      $('status').textContent = 'Re-assign failed: ' + e;
    } finally {
      syncApplyButtons();
    }
  });

  on('btn-export', 'click', async () => {
    // The CSV's Expected Visit Count / Target Population columns come from the
    // last-SAVED area targets, not whatever's currently typed in "U5 for calc" —
    // warn before exporting numbers that don't match what's on screen.
    if (targetsDirty()) {
      const proceed = confirm(
        'You have an unsaved "U5 for calc" edit. The CSV will use the last-saved Expected Visit Count / Target Population, not this pending change.\n\nClick Cancel to save it first ("Update table"), or OK to download anyway.',
      );
      if (!proceed) return;
    }
    const resp = await post(CSV_URL, {});
    if (!resp.ok) {
      $('status').textContent = 'Export failed.';
      return;
    }
    const blob = await resp.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `microplan_plan${PLAN_ID}.csv`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    // Connect's importer rejects rows with a blank LGA/State. The server flags
    // that here so we can warn rather than let the upload fail downstream.
    if (resp.headers.get('X-Microplan-Connect-Ready') === 'false') {
      const missing = resp.headers.get('X-Microplan-Missing') || 'LGA/State';
      $('status').textContent =
        `Downloaded — but Connect needs ${missing}. Set ${missing} on the plan, then re-download before importing.`;
    } else {
      $('status').textContent = 'Downloaded Connect-ready CSV.';
    }
  });

  // ---- map resize (drag the handle on the bottom edge) ----
  (() => {
    const pane = $('map-pane'),
      handle = $('map-resizer');
    if (!pane || !handle) return;
    let startY = 0,
      startHeight = 0;
    const onMove = (e) => {
      const dy = e.clientY - startY;
      const h = Math.max(
        160,
        Math.min(window.innerHeight - 200, startHeight + dy),
      );
      pane.style.height = h + 'px';
      if (map) map.resize();
    };
    const onUp = () => {
      document.removeEventListener('mousemove', onMove);
      document.removeEventListener('mouseup', onUp);
      document.body.style.cursor = '';
      document.body.style.userSelect = '';
    };
    handle.addEventListener('mousedown', (e) => {
      startY = e.clientY;
      startHeight = pane.getBoundingClientRect().height;
      document.addEventListener('mousemove', onMove);
      document.addEventListener('mouseup', onUp);
      document.body.style.cursor = 'row-resize';
      document.body.style.userSelect = 'none';
      e.preventDefault();
    });
  })();

  // ---- pre-fill the sidebar form from the plan's stored config ----
  // So opening an existing plan shows the SAME params that produced its
  // current grouping/assignment — the user can see "what was used" by just
  // reading the form, and re-apply with one click after tweaking anything.
  function prefillSetupForm(data) {
    // Restore the saved plan's mode so the editor shows its real tools (a sampling
    // plan must load with the sampling controls + PSU grouping, not coverage's).
    if (data.mode) setMode(data.mode);
    const g = data.grouping || {};
    const a = data.assignment || {};
    if (g.strategy) {
      $('grp-strategy').value = g.strategy;
      $('grp-strategy').dispatchEvent(new Event('change'));
    }
    // g.max_buildings is legacy (pre-2026-07) for target_buildings — a plan saved
    // before the target/max/min split only has it, so fall back to it here too.
    if (g.target_buildings || g.max_buildings)
      $('grp-target-buildings').value = g.target_buildings || g.max_buildings;
    if (g.max_buildings) $('grp-max-buildings').value = g.max_buildings;
    if (g.buffer_distance_m) $('grp-buffer-m').value = g.buffer_distance_m;
    if (g.min_buildings) $('grp-min-buildings').value = g.min_buildings;
    if (g.max_reach_m) $('grp-reach-m').value = g.max_reach_m;
    if (g.target_size) $('grp-target-size').value = g.target_size;
    if (g.n_groups) $('grp-n-groups').value = g.n_groups;
    if (a.strategy) {
      $('asg-strategy').value = a.strategy;
      $('asg-strategy').dispatchEvent(new Event('change'));
    }
    if (a.workers) {
      const w = Array.isArray(a.workers)
        ? a.workers.join('\n')
        : String(a.workers);
      $('asg-workers').value = w;
    }
    if (a.restarts) $('asg-restarts').value = a.restarts;
    // Pre-fill the cell-size from the first work area's properties.cell_size_m
    // (coverage frame stores it on every feature). So the Area definition
    // section shows the size used to generate the current layout.
    const was = data.work_areas || [];
    const cellSize =
      was.length && was[0].properties && was[0].properties.cell_size_m;
    if (cellSize) setCellSize(cellSize, true);
    // Stamp baselines so Apply buttons grey out until something actually
    // changes. If the plan had nothing stored for that phase, baseline stays
    // null → button is enabled for the first-ever apply.
    grpBaseline = Object.keys(g).length ? snapshotGrp() : null;
    asgBaseline = Object.keys(a).length ? snapshotAsg() : null;
    syncApplyButtons();
  }

  // ---- Apply-button dirty tracking: grey the button when the current form
  // matches the last-applied config, so a no-op Apply can't masquerade as
  // work done. Re-enable as soon as anything in the section is edited.
  let grpBaseline = null;
  let asgBaseline = null;
  const GRP_FIELDS = [
    'grp-strategy',
    'grp-target-buildings',
    'grp-max-buildings',
    'grp-buffer-m',
    'grp-min-buildings',
    'grp-reach-m',
    'grp-target-size',
    'grp-n-groups',
  ];
  const ASG_FIELDS = ['asg-strategy', 'asg-workers', 'asg-restarts'];
  function snapshotFields(ids) {
    return ids.map((id) => ($(id) ? String($(id).value) : '')).join('|');
  }
  function snapshotGrp() {
    return snapshotFields(GRP_FIELDS);
  }
  function snapshotAsg() {
    return snapshotFields(ASG_FIELDS);
  }
  function syncApplyButtons() {
    if (!PLAN_ID) return; // no plan yet: action buttons stay disabled (set in template)
    const gb = $('btn-regroup');
    if (gb) gb.disabled = grpBaseline !== null && snapshotGrp() === grpBaseline;
    const ab = $('btn-reassign');
    if (ab) {
      const noWorkers = !($('asg-workers').value || '').trim();
      ab.disabled =
        noWorkers || (asgBaseline !== null && snapshotAsg() === asgBaseline);
    }
  }
  GRP_FIELDS.forEach((id) => {
    const el = $(id);
    if (el) {
      el.addEventListener('input', syncApplyButtons);
      el.addEventListener('change', syncApplyButtons);
    }
  });
  ASG_FIELDS.forEach((id) => {
    const el = $(id);
    if (el) {
      el.addEventListener('input', syncApplyButtons);
      el.addEventListener('change', syncApplyButtons);
    }
  });

  // ----------------------------------------------------------------------
  //  Area definition (Edit area & work area size) — destructive regenerate flow.
  //  Adds a MapboxDraw control to the existing map so the LLO can draw a new
  //  boundary; offers admin-area picker + pin-and-radius as alternatives;
  //  Apply geographic frame posts to /plan/<id>/regenerate/ and re-renders.
  // ----------------------------------------------------------------------
  let draw = null;
  let areaInput = 'admin'; // "draw" | "admin" | "pin" — Boundaries is the default
  let circleAreas = []; // [{circle:{lon,lat,radius_m}}]
  let dropPinArmed = false;
  let cellSizeM = 100;

  // Read-only display mode: renders draw features (picked admin boundaries,
  // SD-derived + freehand polygons) but wires NO click/drag handlers, so a ward
  // boundary can't be accidentally reshaped or translated. We park the control in
  // this mode by default and only enter draw_polygon while the LLO is actively
  // drawing a freehand area (returning to 'static' on draw.create). Collection
  // (draw.getAll) and rail x-delete (draw.delete) work in any mode.
  const StaticDrawMode = {
    onSetup() {
      this.setActionableState();
      return {};
    },
    toDisplayFeatures(state, geojson, display) {
      display(geojson);
    },
  };

  // draw_polygon with an undo: onSetup keeps the in-progress state (and the draw
  // context, to re-render) so the Undo button / Ctrl+Z can drop the last vertex.
  let drawingState = null;
  let drawingCtx = null;
  // Built when the control is (inside setupAreaDef's try), so a missing draw
  // plugin still only disables drawing rather than the whole page.
  const makeDrawPolygonMode = (base) =>
    Object.assign({}, base, {
      onSetup(opts) {
        const state = base.onSetup.call(this, opts);
        drawingState = state;
        drawingCtx = this._ctx;
        return state;
      },
      onStop(state) {
        if (drawingState === state) drawingState = null;
        return base.onStop.call(this, state);
      },
      onKeyUp(state, e) {
        if ((e.ctrlKey || e.metaKey) && e.keyCode === 90) {
          undoLastVertex();
          return;
        }
        return base.onKeyUp.call(this, state, e);
      },
    });
  function undoLastVertex() {
    const st = drawingState;
    if (!st || !st.polygon || st.currentVertexPosition < 1) return;
    // The ring is [placed vertices..., cursor point]; removing the last placed
    // vertex leaves the cursor point at the new currentVertexPosition.
    st.polygon.removeCoordinate(`0.${st.currentVertexPosition - 1}`);
    st.currentVertexPosition -= 1;
    try {
      drawingCtx.store.render();
    } catch (_) {}
  }

  // Select-to-delete: click a drawn shape or picked ward to select it (no drag,
  // no reshape), then trash / Delete removes it the same way the table's x does,
  // so a ward pick also clears from the Boundaries layer.
  const PickMode = {
    onSetup() {
      this.clearSelectedFeatures();
      this.setActionableState({ trash: true });
      return {};
    },
    onClick(state, e) {
      const was = this.getSelectedIds();
      const t = e.featureTarget;
      const id =
        t && t.properties && t.properties.meta === 'feature'
          ? t.properties.id
          : null;
      this.clearSelectedFeatures();
      if (id) this.setSelected([id]);
      was.concat(id ? [id] : []).forEach((fid) => this.doRender(fid));
    },
    onTap(state, e) {
      this.onClick(state, e);
    },
    onKeyUp(state, e) {
      if (e.keyCode === 27) this.changeMode('static');
    },
    onTrash() {
      const ids = this.getSelectedIds();
      if (ids.length) setTimeout(() => deleteDrawFeatures(ids), 0);
    },
    onStop() {
      this.clearSelectedFeatures();
    },
    toDisplayFeatures(state, geojson, display) {
      geojson.properties.active = this.isSelected(geojson.properties.id)
        ? 'true'
        : 'false';
      display(geojson);
    },
  };
  function deleteDrawFeatures(ids) {
    if (!draw) return;
    const keys = new Set();
    ids.forEach((id) => {
      const f = draw.get(id);
      if (!f) return;
      const b = f.properties && f.properties.boundaryId;
      keys.add(b ? 'bnd:' + b : 'draw:' + id);
    });
    keys.forEach((k) => deleteSetupRow(k));
  }

  function setupAreaDef() {
    if (!map) return;
    // MapboxDraw is added top-right; works alongside the existing wa-fill /
    // wa-line layers because those layers are below the draw layer ordering.
    try {
      draw = new MapboxDraw({
        displayControlsDefault: false,
        controls: { polygon: true, trash: true },
        // Default to the read-only mode so picked boundaries aren't editable; the
        // polygon control still switches into draw_polygon on demand.
        defaultMode: 'static',
        modes: Object.assign({}, MapboxDraw.modes, {
          static: StaticDrawMode,
          draw_polygon: makeDrawPolygonMode(MapboxDraw.modes.draw_polygon),
          pick: PickMode,
        }),
        styles: [
          {
            id: 'gl-draw-polygon-fill',
            type: 'fill',
            filter: ['all', ['==', '$type', 'Polygon']],
            paint: { 'fill-color': '#10b981', 'fill-opacity': 0.15 },
          },
          {
            id: 'gl-draw-polygon-stroke',
            type: 'line',
            filter: ['all', ['==', '$type', 'Polygon']],
            paint: { 'line-color': '#10b981', 'line-width': 2 },
          },
          // The shape picked for deletion in Select mode.
          {
            id: 'gl-draw-polygon-fill-picked',
            type: 'fill',
            filter: [
              'all',
              ['==', '$type', 'Polygon'],
              ['==', 'mode', 'pick'],
              ['==', 'active', 'true'],
            ],
            paint: { 'fill-color': '#ef4444', 'fill-opacity': 0.3 },
          },
          {
            id: 'gl-draw-polygon-stroke-picked',
            type: 'line',
            filter: [
              'all',
              ['==', '$type', 'Polygon'],
              ['==', 'mode', 'pick'],
              ['==', 'active', 'true'],
            ],
            paint: { 'line-color': '#ef4444', 'line-width': 3 },
          },
          {
            id: 'gl-draw-vertex',
            type: 'circle',
            filter: ['all', ['==', 'meta', 'vertex'], ['==', '$type', 'Point']],
            paint: {
              'circle-radius': 4,
              'circle-color': '#fff',
              'circle-stroke-color': '#111',
              'circle-stroke-width': 1,
            },
          },
        ],
      });
      // Top-left: top-right sits under the Layers/Inspect panel, which hid the
      // polygon + trash buttons.
      map.addControl(draw, 'top-left');
      addDrawButtons();
      map.on('draw.create', refreshAreaStats);
      map.on('draw.update', refreshAreaStats);
      map.on('draw.delete', refreshAreaStats);
      // Once a freehand polygon is finished, drop back to the read-only mode so it
      // (and every picked boundary) can't be dragged/reshaped by a stray click.
      // Deferred: draw.create fires from inside draw_polygon's onStop, and a
      // changeMode there stops draw_polygon again, which fires draw.create again
      // until the stack overflows and the mode is stuck in draw_polygon.
      map.on('draw.create', () => {
        setTimeout(() => {
          if (draw && draw.getMode() !== 'static') draw.changeMode('static');
          syncDrawingState();
        }, 0);
      });
      // Programmatic changeMode is silent, so callers that switch modes also
      // call syncDrawingState() themselves.
      map.on('draw.modechange', syncDrawingState);
    } catch (e) {
      /* draw plugin unavailable — fall back gracefully */
    }
  }

  // While a polygon is being drawn, tag the map container so the crosshair wins
  // over the hand cursor that the boundary / work-area hover handlers set inline,
  // and so their click handlers stand aside (a vertex click must not also
  // select the ward under it).
  // Select mode carries mp-drawing too (so boundary / work-area clicks and hovers
  // stand aside there as well) plus mp-picking, which swaps the crosshair for a
  // pointer.
  function syncDrawingState() {
    const mode = draw ? draw.getMode() : null;
    const isDrawing = () =>
      !!draw && ['draw_polygon', 'pick'].includes(draw.getMode());
    const el = map.getContainer();
    el.classList.toggle('mp-picking', mode === 'pick');
    if (drawBtns.pick)
      drawBtns.pick.classList.toggle('active', mode === 'pick');
    if (drawBtns.undo) drawBtns.undo.disabled = mode !== 'draw_polygon';
    if (isDrawing()) {
      el.classList.add('mp-drawing');
      return;
    }
    // Clear on the next tick: the click that closes the polygon is still being
    // dispatched to the boundary / work-area click handlers, and they must see it.
    setTimeout(() => {
      if (!isDrawing()) el.classList.remove('mp-drawing');
    }, 0);
  }

  // Select + Undo buttons, appended to the draw control's own button group so
  // they sit with the polygon + trash buttons.
  const drawBtns = {};
  function addDrawButtons() {
    const group = map
      .getContainer()
      .querySelector('.mapbox-gl-draw_polygon')?.parentElement;
    if (!group) return;
    const mk = (cls, title, onClick) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = `mapbox-gl-draw_ctrl-draw-btn ${cls}`;
      b.title = title;
      b.setAttribute('aria-label', title);
      b.addEventListener('click', onClick);
      group.appendChild(b);
      return b;
    };
    drawBtns.pick = mk(
      'mp-draw-pick',
      'Select a shape, then press the bin (or Delete) to remove it',
      () => {
        draw.changeMode(draw.getMode() === 'pick' ? 'static' : 'pick');
        syncDrawingState();
      },
    );
    drawBtns.undo = mk(
      'mp-draw-undo',
      'Undo the last point (Ctrl+Z)',
      undoLastVertex,
    );
    drawBtns.undo.disabled = true;
  }

  // The rail's "Draw" tab drops straight into polygon drawing; leaving it
  // abandons an unfinished polygon and returns to the read-only mode.
  function setPolygonDrawing(on) {
    if (!draw) return;
    try {
      const mode = draw.getMode();
      if (on && mode !== 'draw_polygon') draw.changeMode('draw_polygon');
      else if (!on && (mode === 'draw_polygon' || mode === 'pick'))
        draw.changeMode('static');
    } catch (e) {
      /* draw not ready — leave the mode as it is */
    }
    syncDrawingState();
  }

  function setAreaInput(i) {
    areaInput = i;
    [
      ['draw', 'btn-area-draw', 'area-draw'],
      ['admin', 'btn-area-admin', 'area-admin'],
      ['pin', 'btn-area-pin', 'area-pin'],
      ['upload', 'btn-area-upload', 'area-upload'],
    ].forEach(([k, btnId, panelId]) => {
      $(btnId)?.classList.toggle('is-on', k === i);
      $(panelId)?.classList.toggle('hidden', k !== i);
    });
    if (i !== 'pin') disarmPin();
    if (i !== 'draw') setPolygonDrawing(false);
  }
  // Only the button arms drawing: the service-delivery trace also lands on this
  // tab (setAreaInput('draw')) and must not start a polygon.
  $('btn-area-draw').addEventListener('click', () => {
    setAreaInput('draw');
    setPolygonDrawing(true);
  });
  $('btn-area-upload')?.addEventListener('click', () => setAreaInput('upload'));
  // "Boundaries" mode = reveal the boundary controls in the rail (#area-admin) and
  // turn on the map layer (lines + click-to-select). Controls live in the rail now.
  $('btn-area-admin').addEventListener('click', () => {
    setAreaInput('admin');
    if (adminBoundaries) adminBoundaries.enable();
  });
  $('btn-area-pin').addEventListener('click', () => setAreaInput('pin'));

  // ---- cell-size chips (same pattern as setup.html) ----
  function setCellSize(m, fromChip) {
    cellSizeM = Math.max(10, +m || 100);
    document
      .querySelectorAll('#cellsize-chips .chip')
      .forEach((c) =>
        c.classList.toggle('is-on', +c.dataset.cellsize === cellSizeM),
      );
    if (fromChip) $('cfg-cellsize').value = cellSizeM;
    if (typeof LS !== 'undefined') LS.set(LS_CELL, String(cellSizeM));
  }
  document
    .querySelectorAll('#cellsize-chips .chip')
    .forEach((c) =>
      c.addEventListener('click', () => setCellSize(+c.dataset.cellsize, true)),
    );
  $('cfg-cellsize').addEventListener('input', () =>
    setCellSize(+$('cfg-cellsize').value, false),
  );

  // Admin-area selection now lives in the "Boundaries" map-panel layer
  // (admin_boundaries_layer.js): outline render, source picker, name search, and
  // Shift/⌘-click area-select. It calls back into the draw control via the
  // onAreaAdd / onAreaRemove handlers wired where the layer is registered above.

  // ---- pin + radius ----
  function disarmPin() {
    dropPinArmed = false;
    map.getCanvas().style.cursor = '';
    $('btn-drop-pin').classList.remove('seg-on');
  }
  $('btn-drop-pin').addEventListener('click', () => {
    dropPinArmed = !dropPinArmed;
    $('btn-drop-pin').classList.toggle('seg-on', dropPinArmed);
    map.getCanvas().style.cursor = dropPinArmed ? 'crosshair' : '';
    $('pin-status').textContent = dropPinArmed
      ? 'Click the map to place the pin.'
      : '';
  });
  map.on('click', (e) => {
    if (!dropPinArmed) return;
    const r = Math.max(20, +$('inp-pin-radius').value || 500);
    circleAreas.push({
      circle: { lon: e.lngLat.lng, lat: e.lngLat.lat, radius_m: r },
    });
    $('pin-status').textContent = `${circleAreas.length} pin area(s).`;
    refreshAreaStats();
  });

  // ---- stats (count + approx area) ----
  function polyArea(g) {
    if (!g || g.type !== 'Polygon') return 0;
    const R = 6378137,
      toRad = (d) => (d * Math.PI) / 180,
      coords = g.coordinates[0];
    let total = 0;
    for (let i = 0; i < coords.length; i++) {
      const [lon1, lat1] = coords[i],
        [lon2, lat2] = coords[(i + 1) % coords.length];
      total +=
        (toRad(lon2) - toRad(lon1)) *
        (2 + Math.sin(toRad(lat1)) + Math.sin(toRad(lat2)));
    }
    return Math.abs((total * R * R) / 2);
  }
  function refreshAreaStats() {
    const drawn = draw ? draw.getAll().features : [];
    const total = drawn.length + circleAreas.length;
    let areaM2 = 0;
    drawn.forEach((f) => {
      try {
        areaM2 += polyArea(f.geometry);
      } catch (e) {}
    });
    circleAreas.forEach((c) => {
      areaM2 += Math.PI * c.circle.radius_m * c.circle.radius_m;
    });
    $('stat-areas-drawn').textContent = total;
    $('stat-area-km2').textContent = areaM2
      ? (areaM2 / 1e6).toFixed(2) + ' km²'
      : '—';
    // Boundaries changed → refresh the building footprints for the new area.
    if (footprintsOn && !FOOTPRINTS_URL) reloadFootprintsDebounced();
    // Rebuild the setup planning table (name/pop columns free; counts go stale).
    if (typeof onSetupAreasChanged === 'function') onSetupAreasChanged();
  }

  // ---- collect + apply geographic frame ----
  function collectAreas() {
    const polys = (draw ? draw.getAll().features : []).map((f) => ({
      geometry: f.geometry,
    }));
    return polys.concat(circleAreas);
  }
  on('btn-apply-area', 'click', async () => {
    // Named areas (ward when picked, "Area N" when drawn) so each work area is
    // attributed to the row the planning table shows — and so the U5-for-calc
    // targets key to the same ward the frame stamps on the cells.
    const areas = setupAreas();
    if (!areas.length) {
      $('apply-area-status').textContent =
        'Define an area first (draw / admin / pin).';
      return;
    }
    const areaTargets = collectSetupTargets();
    // Existing plan: confirm before destroying. New plan: just go.
    if (PLAN_ID) {
      if (!REGENERATE_URL) {
        $('apply-area-status').textContent = 'Regenerate URL not available.';
        return;
      }
      if (
        !confirm(
          'Regenerate work areas? CHW assignments and per-area edits will be wiped.',
        )
      )
        return;
    } else {
      if (!CREATE_PLAN_URL) {
        $('apply-area-status').textContent = 'Create URL not available.';
        return;
      }
    }
    $('btn-apply-area').disabled = true;
    $('apply-area-status').textContent = 'Previewing work areas…';
    try {
      // Generation runs on the Celery worker (cold Overture fetch is tens of
      // seconds) — enqueue then poll, surfacing progress on the status line.
      const prev = await Microplans.enqueueAndPoll(
        PREVIEW_COVERAGE_URL,
        { areas, config: coverageConfig() },
        {
          csrf: CSRF,
          onProgress: (m) => {
            $('apply-area-status').textContent = m;
          },
        },
      );
      if (prev.status !== 'ok') {
        $('apply-area-status').textContent = prev.detail || 'preview failed';
        return;
      }
      renderCoverageReadout(prev.stats);
      const n = prev.areas.features.length;
      $('apply-area-status').textContent = `Generating ${n} work areas…`;
      // Grouping fields only exist when there's a plan UI on the page (review
      // mode); on new-plan mode the backend falls back to its defaults.
      const grpStrategy = $('grp-strategy');
      const grpTarget = $('grp-target-buildings');
      const grpMax = $('grp-max-buildings');
      const grpBuf = $('grp-buffer-m');
      const grpMin = $('grp-min-buildings');
      const grpReach = $('grp-reach-m');
      const grouping = grpStrategy
        ? {
            strategy: grpStrategy.value,
            target_buildings: +grpTarget.value,
            max_buildings: +grpMax.value,
            buffer_distance_m: +grpBuf.value,
            min_buildings: +grpMin.value,
            max_reach_m: +grpReach.value,
            n_groups: +$('grp-n-groups').value || null,
          }
        : {};
      if (PLAN_ID) {
        // Offloaded to Celery (re-materialize + BFS grouping over all cells) — enqueue + poll.
        const data = await Microplans.enqueueAndPoll(
          REGENERATE_URL,
          {
            mode: 'coverage',
            coverage_areas: prev.areas,
            input_areas: areas,
            grouping,
            area_targets: areaTargets,
            revision: planRevision,
          },
          {
            csrf: CSRF,
            onProgress: (m) => ($('apply-area-status').textContent = m),
          },
        );
        if (
          conflictResult(data, (m) => ($('apply-area-status').textContent = m))
        )
          return;
        if (data.status !== 'ok') {
          $('apply-area-status').textContent =
            data.detail || 'Regenerate failed.';
          return;
        }
        $('apply-area-status').textContent =
          `Regenerated ${data.work_areas.length} work areas.`;
        if (draw) draw.deleteAll();
        circleAreas = [];
        refreshAreaStats();
        prefillSetupForm(data);
        // Regenerate can rebuild from an entirely new area definition, so (unlike
        // a plain edit) the viewport should follow the new geometry.
        render(data, { fit: true });
        // Work areas changed — the building overlay (if shown) is now stale and
        // would misalign. render() already restamped planRevision, so re-fetching
        // gets the new layout's footprints (and misses the old HTTP cache entry).
        if (footprintsLoaded) loadFootprints();
      } else {
        // New plan: name + region from the inputs (fall back to picked area's
        // label or a sensible default). The server requires at least one of
        // name/region to be non-empty.
        const name = ($('inp-plan-name').value || '').trim();
        const region = ($('inp-plan-region').value || '').trim();
        const state = ($('inp-plan-state')?.value || '').trim();
        if (!name && !region) {
          $('apply-area-status').textContent =
            'Give the plan a name (or region label) first.';
          return;
        }
        // lga/state captured here so the Connect-import CSV export is upload-ready
        // (Connect requires both non-empty). lga defaults to region server-side.
        const resp = await post(CREATE_PLAN_URL, {
          name,
          region,
          lga: region,
          state,
          mode: 'coverage',
          coverage_areas: prev.areas,
          input_areas: areas,
          grouping,
          area_targets: areaTargets,
          group_id: GROUP_ID || undefined,
        });
        const data = await resp.json();
        if (!resp.ok || data.status !== 'ok') {
          $('apply-area-status').textContent =
            data.detail || 'HTTP ' + resp.status;
          return;
        }
        // Navigate to the new plan's review URL. The base URL is the
        // back-to-program link's parent + "plan/<id>/review/".
        window.location = PROGRAM_URL + 'plan/' + data.plan_id + '/review/';
      }
    } catch (e) {
      $('apply-area-status').textContent = 'Apply failed: ' + e;
    } finally {
      $('btn-apply-area').disabled = false;
    }
  });

  // initial load — only fetch the plan when one exists.
  if (PLAN_URL) {
    fetch(PLAN_URL)
      .then((r) => r.json())
      .then((d) => {
        if (d.status === 'ok') {
          // Keep the original order so work-area layers stay BELOW the draw control:
          // render (wa-fill/wa-line) → setupAreaDef (draw on top) → overlay (re-adds
          // the ward boundaries into draw + redraws the PSU hulls).
          prefillSetupForm(d);
          render(d);
          setupAreaDef();
          pendingSampling = d;
          drawSamplingOverlay();
          renderFollowup(d);
        } else {
          const s = $('status');
          if (s) s.textContent = d.detail || 'load failed';
          setupAreaDef();
        }
      })
      .catch((e) => {
        const s = $('status');
        if (s) s.textContent = 'load failed: ' + e;
      });
  } else {
    // No plan yet: init the area-definition surface; tools start disabled.
    setupAreaDef();
    syncPlanTools();
  }

  // ---- sampling mode (two-arm rooftop study) -------------------------------
  // Reuses the existing draw surface + the offloaded preview_frame engine. Each
  // drawn/derived polygon is tagged to a study arm; Generate runs the rooftop
  // sampling (PPS PSUs → primary/alternate pins) per arm and renders both.
  function setMode(m) {
    mpMode = m;
    // A follow-up study is a two-arm rooftop sample plus the programme's own records,
    // so it shows everything sampling shows, and its own settings + Generate button.
    const fu = m === 'followup';
    const samp = m === 'sampling' || fu;
    $('btn-mode-coverage')?.classList.toggle('is-on', !samp);
    $('btn-mode-sampling')?.classList.toggle('is-on', m === 'sampling');
    $('btn-mode-followup')?.classList.toggle('is-on', fu);
    $('coverage-config')?.classList.toggle('hidden', samp);
    $('sampling-config')?.classList.toggle('hidden', !samp);
    $('followup-config')?.classList.toggle('hidden', !fu);
    // Work-area groups are a planning tool; a follow-up study's are only its wards.
    $('flw-section')?.classList.toggle('hidden', fu);
    $('dim-section')?.classList.toggle('hidden', fu);
    [
      'btn-generate-sample',
      'generate-plan-hint',
      'generate-sample-status',
    ].forEach((id) => $(id)?.classList.toggle('hidden', fu));
    // Coverage commits on "Create plan / Apply"; sampling previews on "Generate".
    $('btn-apply-area')?.classList.toggle('hidden', samp);
    // Sampling groups are the PSUs from generation — geometric auto-grouping is a
    // coverage tool, so swap it for the PSU note in sampling mode. (Assign workers
    // + Bulk regroup stay available for both.)
    $('group-strategy-card')?.classList.toggle('hidden', samp);
    $('sampling-group-note')?.classList.toggle('hidden', !samp);
    // Post-creation exclusion filters are a coverage concept (grid cells).
    $('filter-card')?.classList.toggle('hidden', samp);
    $('visits-card')?.classList.toggle('hidden', samp);
    // The below-map planning table is a coverage concept (per-ward visit targets).
    $('setup-plan-card')?.classList.toggle('hidden', samp);
    // The Create-work-areas card (cell size + create) is coverage-only; sampling
    // commits via the Generate button inside the data-sources card.
    $('create-workareas-card')?.classList.toggle('hidden', samp);
    // Show/hide the per-boundary arm pills as we enter/leave two-arm sampling.
    try {
      adminBoundaries?.renderSelected?.();
    } catch (_) {}
  }
  on('btn-mode-coverage', 'click', () => setMode('coverage'));
  on('btn-mode-sampling', 'click', () => setMode('sampling'));
  on('btn-mode-followup', 'click', () => setMode('followup'));
  // Post-creation exclusion filters: live preview as inputs change, persist on Apply.
  [
    'flt-min-roof',
    'flt-max-roof',
    'flt-exclude-isolated',
    'flt-isolation-dist',
  ].forEach((id) => on(id, 'input', previewFilters));
  on('btn-apply-filters', 'click', applyFilters);
  // Per-ward expected-visit targets: auto-fill from a source, then Apply.
  on('visits-pop-source', 'change', (e) =>
    autofillVisitsFromSource(e.target.value),
  );
  on('btn-apply-visits', 'click', applyVisitTargets);
  // Clicking the suggestion fills the population field with the picked wards' total,
  // overriding whatever's there (the user asked for this number explicitly).
  on('cfg-pop-suggest', 'click', () => {
    const inp = $('cfg-population');
    const btn = $('cfg-pop-suggest');
    if (inp && btn && btn.dataset.pop) inp.value = btn.dataset.pop;
  });
  // Changing the population source re-totals the picked wards for that source.
  on('cfg-pop-source', 'change', () => {
    const inp = $('cfg-population');
    if (inp) inp.value = ''; // let the new source's total pre-fill
    refreshPopulationSuggestion();
  });

  function setArm(a) {
    currentArm = a;
    $('btn-arm-intervention')?.classList.toggle('is-on', a === 'intervention');
    $('btn-arm-comparison')?.classList.toggle('is-on', a === 'comparison');
  }
  on('btn-arm-intervention', 'click', () => setArm('intervention'));
  on('btn-arm-comparison', 'click', () => setArm('comparison'));

  // Tag freshly user-drawn polygons with the active arm (derived ones are tagged
  // at draw.add above).
  if (map) {
    map.on('draw.create', (e) => {
      if (!isTwoArm() || !draw) return;
      (e.features || []).forEach((f) => {
        try {
          draw.setFeatureProperty(f.id, 'arm', currentArm);
        } catch (_) {}
      });
    });
  }

  function collectArmAreas() {
    const feats = draw ? draw.getAll().features : [];
    const drawn = feats
      .filter(
        (f) =>
          f.geometry &&
          (f.geometry.type === 'Polygon' || f.geometry.type === 'MultiPolygon'),
      )
      .map((f) => ({
        arm: (f.properties && f.properties.arm) || 'intervention',
        geometry: f.geometry,
        // Per-area identity (set when added from a boundary pick) so coverage can
        // attribute each work area to its ward; drawn shapes have none → area_N.
        ward: (f.properties && f.properties.ward) || '',
        lga: (f.properties && f.properties.lga) || '',
        state: (f.properties && f.properties.state) || '',
        populations: (f.properties && f.properties.populations) || null,
      }));
    // Uploaded boundary polygons (#11) are areas too, tagged from their properties.
    return drawn.concat(uploadedAreas);
  }

  // ---- Uploaded boundary file (#11) ----------------------------------------
  // Parse a GeoJSON of ward/area polygons client-side into plan areas; each polygon
  // carries ward/LGA/state read from common property names. Shown as a map overlay.
  let uploadedAreas = [];
  // Checks `keys` in PRIORITY order (not the feature's own property order —
  // GeoJSON property order is arbitrary/export-dependent) and skips a key that's
  // present but blank, falling through to the next candidate.
  function _firstProp(p, keys) {
    const lower = {};
    Object.keys(p || {}).forEach((k) => {
      lower[k.toLowerCase()] = p[k];
    });
    for (const k of keys) {
      const v = lower[k];
      if (v != null && String(v).trim() !== '') return String(v).trim();
    }
    return '';
  }
  // Common property-naming conventions across ward-boundary exports: GRID3's
  // own format (wardname/lganame/statename), and the ADM1/2/3_EN convention
  // used by geoBoundaries/HDX/OCHA COD-style files.
  const WARD_KEYS = [
    'wardname',
    'ward',
    'ward_name',
    'adm3_en',
    'adm3name',
    'name',
  ];
  const LGA_KEYS = ['lganame', 'lga', 'lga_name', 'adm2_en', 'adm2name'];
  const STATE_KEYS = [
    'statename',
    'state',
    'state_name',
    'adm1_en',
    'adm1name',
  ];
  function handleBoundaryUpload(file) {
    const st = $('area-upload-status');
    const reader = new FileReader();
    reader.onload = async () => {
      let fc;
      try {
        fc = JSON.parse(reader.result);
      } catch (e) {
        if (st) st.textContent = 'Could not parse file as JSON.';
        return;
      }
      const feats =
        (fc && fc.features) || (fc && fc.type === 'Feature' ? [fc] : []);
      uploadedAreas = feats
        .filter((f) => f.geometry && /Polygon/.test(f.geometry.type))
        .map((f) => {
          const p = f.properties || {};
          return {
            arm: 'intervention',
            geometry: f.geometry,
            ward: _firstProp(p, WARD_KEYS),
            lga: _firstProp(p, LGA_KEYS),
            state: _firstProp(p, STATE_KEYS),
            populations: null,
          };
        });
      if (st)
        st.textContent = uploadedAreas.length
          ? `${uploadedAreas.length} area(s) loaded — they'll be used when you Create work areas.`
          : 'No polygon features found in the file.';
      $('area-upload-clear')?.classList.toggle('hidden', !uploadedAreas.length);
      if (adminBoundaries && adminBoundaries.setUploadIndicator)
        adminBoundaries.setUploadIndicator(uploadedAreas.length > 0);
      drawUploadedOverlay();
      if (typeof refreshAreaStats === 'function') refreshAreaStats();
      await fillUploadedPopulations();
    };
    reader.readAsText(file);
  }
  // The upload only carries ward/LGA/state NAMES, not an AdminBoundary id, so
  // populations aren't attached at parse time (unlike a picked ward, which
  // carries its source boundary's population bag). Best-effort resolve each
  // by name (state+LGA+ward, or a uniquely-resolving state+ward — see
  // resolve_population_by_name server-side; ambiguous/unmatched wards are left
  // with no population rather than guessing) so the Population data source
  // dropdown and Avg U5/WA can populate for uploaded areas too.
  async function fillUploadedPopulations() {
    const st = $('area-upload-status');
    if (!POPULATION_BY_NAME_URL || !uploadedAreas.length) return;
    const missingNames = uploadedAreas.filter((a) => !a.ward).length;
    const wards = uploadedAreas.map((a) => ({
      ward: a.ward,
      lga: a.lga,
      state: a.state,
    }));
    try {
      const resp = await post(POPULATION_BY_NAME_URL, { wards });
      const data = await resp.json();
      if (!resp.ok || data.status !== 'ok') {
        if (st)
          st.textContent = `${
            uploadedAreas.length
          } area(s) loaded, but the population lookup failed (${
            (data && data.detail) || 'HTTP ' + resp.status
          }).`;
        return;
      }
      const pops = data.populations || [];
      // Index-aligned with the request; guard against the set changing (a
      // second upload / clear) while this was in flight.
      if (pops.length !== uploadedAreas.length) return;
      let matched = 0;
      const unmatchedSamples = [];
      uploadedAreas.forEach((a, i) => {
        if (pops[i]) {
          a.populations = pops[i];
          matched++;
        } else if (unmatchedSamples.length < 3) {
          unmatchedSamples.push(
            `"${a.ward || '(no ward name found)'}"${
              a.lga || a.state
                ? ` [lga="${a.lga}", state="${a.state}"]`
                : ' [no lga/state properties found]'
            }`,
          );
        }
      });
      if (st) {
        st.textContent = `${
          uploadedAreas.length
        } area(s) loaded — population matched for ${matched} of ${
          uploadedAreas.length
        }.${
          missingNames
            ? ` ${missingNames} area(s) had no ward name found in the file's properties.`
            : ''
        }${
          unmatchedSamples.length
            ? ` Unmatched, e.g.: ${unmatchedSamples.join('; ')}`
            : ''
        }`;
      }
      if (typeof refreshAreaStats === 'function') refreshAreaStats();
    } catch (e) {
      if (st)
        st.textContent = `${uploadedAreas.length} area(s) loaded, but the population lookup failed: ${e}`;
    }
  }
  function drawUploadedOverlay() {
    if (!map || !mapReady) return;
    const fc = {
      type: 'FeatureCollection',
      features: uploadedAreas.map((a) => ({
        type: 'Feature',
        geometry: a.geometry,
        properties: {},
      })),
    };
    if (window.ConnectMap && window.ConnectMap.boundary) {
      window.ConnectMap.boundary(map, 'uploaded-areas', fc, {
        color: '#f59e0b',
      });
    }
    if (uploadedAreas.length && window.Microplans && Microplans.fitTo)
      Microplans.fitTo(map, fc, { maxZoom: 12, animate: false, duration: 0 });
  }
  on('area-upload-file', 'change', (e) => {
    const f = e.target.files && e.target.files[0];
    if (f) handleBoundaryUpload(f);
  });
  on('area-upload-clear', 'click', () => {
    uploadedAreas = [];
    $('area-upload-status') && ($('area-upload-status').textContent = '');
    $('area-upload-clear')?.classList.add('hidden');
    if (adminBoundaries && adminBoundaries.setUploadIndicator)
      adminBoundaries.setUploadIndicator(false);
    if (window.ConnectMap && window.ConnectMap.remove)
      window.ConnectMap.remove(map, ['uploaded-areas']);
    if (typeof refreshAreaStats === 'function') refreshAreaStats();
  });

  // Picked wards carry a `population` from their boundary source (e.g. GeoPoDe).
  // We sum it across the selected wards and offer it as a one-click fill for the
  // coverage population field, so visits are driven by real numbers instead of a
  // blind guess. The field stays freely editable (manual override always wins).
  // boundaryId -> { name, pops: {source -> number} }. `pops` merges the boundary's
  // per-source bag (extra.populations) with its GeoPoDe under-5 (the population field).
  const pickedWardPops = new Map();
  // geopode_total/geopode_u5 are GeoPoDe's own ready-made ward-level population
  // table (WorldPop-sourced, tabulated under GeoPoDe's own admin taxonomy) — a real
  // total/under-5 pair, since 2026-07 (load_ward_populations).
  const POP_SOURCE_LABELS = {
    worldpop_u5: 'WorldPop',
    meta_u5: 'Meta',
    grid3_v3_u5: 'GRID3 v3',
    geopode_u5: 'GeoPoDe',
    worldpop_total: 'WorldPop',
    meta_total: 'Meta',
    grid3_v3_total: 'GRID3 v3',
    geopode_total: 'GeoPoDe',
  };
  // Grouped into Under-5 / Total for the dropdown.
  const POP_SOURCE_GROUPS = [
    {
      label: 'Under-5',
      keys: ['worldpop_u5', 'meta_u5', 'grid3_v3_u5', 'geopode_u5'],
    },
    {
      label: 'Total population',
      keys: ['worldpop_total', 'meta_total', 'grid3_v3_total', 'geopode_total'],
    },
  ];
  const POP_SOURCE_ORDER = POP_SOURCE_GROUPS.flatMap((g) => g.keys);

  function recordWardPopulation(boundaryId, feature) {
    const f = feature || {};
    const pops = Object.assign({}, f.populations || {});
    // Last-resort fallback for a boundary whose populations bag is empty (e.g. a
    // ward load_ward_populations couldn't match): use its own scalar population
    // field as a rough total.
    if (
      pops.geopode_total == null &&
      pops.geopode_u5 == null &&
      f.population != null &&
      !isNaN(+f.population)
    )
      pops.geopode_total = +f.population;
    if (Object.keys(pops).length)
      pickedWardPops.set(boundaryId, { name: f.name || '', pops });
    refreshPopulationSuggestion();
  }

  function forgetWardPopulation(boundaryId) {
    pickedWardPops.delete(boundaryId);
    refreshPopulationSuggestion();
  }

  // Sources available across the picked wards, in canonical order.
  function availablePopSources() {
    const seen = new Set();
    pickedWardPops.forEach((r) =>
      Object.keys(r.pops).forEach((k) => seen.add(k)),
    );
    return POP_SOURCE_ORDER.filter((k) => seen.has(k));
  }

  function refreshPopulationSuggestion() {
    const sel = $('cfg-pop-source');
    const btn = $('cfg-pop-suggest');
    if (!sel || !btn) return;
    const avail = availablePopSources();
    // Rebuild the dropdown as Under-5 / Total optgroups (keep the current pick).
    const prev = sel.value;
    const groups = POP_SOURCE_GROUPS.map((g) => {
      const keys = g.keys.filter((k) => avail.includes(k));
      if (!keys.length) return '';
      const opts = keys
        .map((k) => `<option value="${k}">${POP_SOURCE_LABELS[k]}</option>`)
        .join('');
      return `<optgroup label="${g.label}">${opts}</optgroup>`;
    }).join('');
    sel.innerHTML =
      '<option value="">— pick a population source —</option>' + groups;
    if (avail.includes(prev)) sel.value = prev;
    else if (avail.includes('worldpop_u5')) sel.value = 'worldpop_u5'; // prefer a true under-5
    sel.parentElement.style.display = avail.length ? '' : 'none';

    const src = sel.value;
    if (!src) {
      btn.classList.add('hidden');
      return;
    }
    let total = 0;
    let n = 0;
    pickedWardPops.forEach((r) => {
      if (r.pops[src] != null) {
        total += r.pops[src];
        n += 1;
      }
    });
    total = Math.round(total);
    const grp = POP_SOURCE_GROUPS.find((g) => g.keys.includes(src));
    const qualifier = grp ? ` ${grp.label.toLowerCase()}` : '';
    btn.dataset.pop = String(total);
    btn.textContent = `Use ${total.toLocaleString()} — ${
      POP_SOURCE_LABELS[src]
    }${qualifier} across ${n} ward${n === 1 ? '' : 's'}`;
    btn.classList.remove('hidden');
    const inp = $('cfg-population');
    if (inp && !String(inp.value || '').trim()) inp.value = total;
  }

  // ---- Per-ward expected-visit targets (#9/#15) ----------------------------
  // Distinct source wards in the current (non-excluded) plan, in stable order.
  function planWards() {
    const seen = new Map();
    (WAS || []).forEach((w) => {
      if (w.status === 'EXCLUDED') return;
      const p = w.properties || {};
      const ward = (p.ward || '(area)').trim() || '(area)';
      if (!seen.has(ward))
        seen.set(ward, { ward, lga: p.lga || '', state: p.state || '' });
    });
    return [...seen.values()];
  }
  function renderVisitsTable() {
    const tb = $('visits-tbody');
    if (!tb) return;
    const wards = planWards();
    // Source dropdown: only sources present across the wards' populations.
    const sel = $('visits-pop-source');
    const avail = new Set();
    wards.forEach((w) =>
      Object.keys(AREA_POPS[w.ward] || {}).forEach((k) => avail.add(k)),
    );
    if (sel) {
      const prev = sel.value;
      const groups = POP_SOURCE_GROUPS.map((g) => {
        const opts = g.keys
          .filter((k) => avail.has(k))
          .map((k) => `<option value="${k}">${POP_SOURCE_LABELS[k]}</option>`)
          .join('');
        return opts ? `<optgroup label="${g.label}">${opts}</optgroup>` : '';
      }).join('');
      sel.innerHTML =
        '<option value="">— pick a source to auto-fill —</option>' + groups;
      if ([...sel.options].some((o) => o.value === prev)) sel.value = prev;
      sel.parentElement.style.display = avail.size ? '' : 'none';
    }
    tb.innerHTML = wards
      .map((w) => {
        const val =
          AREA_TARGETS[w.ward] != null ? Math.round(AREA_TARGETS[w.ward]) : '';
        return `<tr><td class="pr-1 text-gray-500 truncate">${esc(w.state)}</td>
          <td class="pr-1 text-gray-500 truncate">${esc(w.lga)}</td>
          <td class="pr-1 text-gray-700 truncate" title="${esc(w.ward)}">${esc(
            w.ward,
          )}</td>
          <td><input type="number" min="0" step="1" class="visits-target base-input text-xs" style="width:6rem"
                     data-ward="${esc(w.ward)}" value="${val}"></td></tr>`;
      })
      .join('');
  }
  function autofillVisitsFromSource(src) {
    if (!src) return;
    document.querySelectorAll('#visits-tbody .visits-target').forEach((inp) => {
      const ward = inp.dataset.ward;
      const v = (AREA_POPS[ward] || {})[src];
      if (v != null) inp.value = Math.round(v);
    });
  }
  async function applyVisitTargets() {
    if (!AREA_TARGETS_URL) return;
    const targets = {};
    document.querySelectorAll('#visits-tbody .visits-target').forEach((inp) => {
      const v = parseFloat(inp.value);
      if (!isNaN(v) && v > 0) targets[inp.dataset.ward] = v;
    });
    const st = $('visits-status');
    if (st) st.textContent = 'Saving…';
    try {
      const resp = await post(AREA_TARGETS_URL, {
        targets,
        revision: planRevision,
      });
      const data = await resp.json();
      if (handleConflict(resp, data, (m) => st && (st.textContent = m))) return;
      if (!resp.ok || data.status !== 'ok') {
        if (st) st.textContent = data.detail || 'HTTP ' + resp.status;
        return;
      }
      if (st) st.textContent = 'Expected visits updated.';
      render(data);
    } catch (e) {
      if (st) st.textContent = 'Failed: ' + e;
    }
  }

  // ---- Setup planning table (pre-creation) ---------------------------------
  // One row per selected area: name, source Total/U5, building count, and an
  // editable "U5 for calc" that becomes each ward's expected-visit target at
  // create time. Population columns are free (client-side, from the boundary's
  // population bag); building counts come from an explicit fetch (see below).
  const PROVIDER_FAMILIES = [
    {
      key: 'worldpop',
      label: 'WorldPop',
      total: 'worldpop_total',
      u5: 'worldpop_u5',
    },
    { key: 'meta', label: 'Meta', total: 'meta_total', u5: 'meta_u5' },
    {
      key: 'grid3',
      label: 'GRID3 v3',
      total: 'grid3_v3_total',
      u5: 'grid3_v3_u5',
    },
    {
      key: 'geopode',
      label: 'GeoPoDe',
      total: 'geopode_total',
      u5: 'geopode_u5',
    },
  ];
  // Per-area building counts by provider, keyed to the LAST fetch's area set;
  // reset to null whenever the areas change so a stale layout never shows.
  let SETUP_COUNTS = null;
  // User-typed "U5 for calc" overrides, by area key (name). Survive source
  // switches; only cleared when the user blanks the cell.
  const manualTargets = {};

  // --- persist setup controls across collapse/expand + reloads (localStorage) ---
  // Every config choice (building providers, min-confidence, population source,
  // cell size) is remembered so the page always reflects what you last chose,
  // whether the card is collapsed, expanded, or freshly loaded.
  const LS = {
    get(k) {
      try {
        return window.localStorage.getItem(k);
      } catch (_) {
        return null;
      }
    },
    set(k, v) {
      try {
        if (v == null || v === '') window.localStorage.removeItem(k);
        else window.localStorage.setItem(k, v);
      } catch (_) {
        /* storage unavailable — session-only */
      }
    },
  };
  const LS_SRC = 'mp_cov_sources';
  const LS_CONF = 'mp_cov_minconf';
  const LS_CELL = 'mp_cellsize';
  const LS_POP = 'mp_pop_source';
  let savedPopSource = LS.get(LS_POP) || '';
  function restoreSetupPrefs() {
    // Building providers.
    const savedSrc = LS.get(LS_SRC);
    if (savedSrc) {
      let arr = [];
      try {
        arr = JSON.parse(savedSrc);
      } catch (_) {
        arr = [];
      }
      if (Array.isArray(arr)) {
        document
          .querySelectorAll('.cov-src-cb')
          .forEach((cb) => (cb.checked = arr.includes(cb.value)));
      }
    }
    // Min Google confidence.
    const savedConf = LS.get(LS_CONF);
    if (savedConf != null && $('cfg-cov-min-confidence'))
      $('cfg-cov-min-confidence').value = savedConf;
    // Cell size (also updates the chips + input via setCellSize).
    const savedCell = LS.get(LS_CELL);
    if (savedCell) setCellSize(+savedCell, true);
    // Population source is applied in renderSetupPopSource (needs its options built).
  }

  function famTotal(pops, fam) {
    if (!pops) return null;
    return pops[fam.total] != null ? pops[fam.total] : null;
  }
  function famU5(pops, fam) {
    if (!pops || !fam.u5) return null;
    return pops[fam.u5] != null ? pops[fam.u5] : null;
  }

  // Canonical named area list used by BOTH this table and the coverage create,
  // so a row's identity matches the ward the frame attributes to its cells.
  // ward name when picked from a boundary; "Area N" for drawn/uploaded shapes.
  function setupAreas() {
    const out = [];
    (draw ? draw.getAll().features : [])
      .filter((f) => f.geometry && /Polygon/.test(f.geometry.type))
      .forEach((f) => {
        const p = f.properties || {};
        out.push({
          arm: p.arm || 'intervention',
          geometry: f.geometry,
          ward: String(p.ward || '').trim(),
          lga: String(p.lga || '').trim(),
          state: String(p.state || '').trim(),
          country: String(p.country || '').trim(),
          populations: p.populations || null,
          // Delete handle for the table's ✕: a boundary pick (removed via the
          // admin layer so its map highlight + state clear too), else a plain
          // drawn polygon (removed straight from the draw control).
          _del: p.boundaryId
            ? { kind: 'boundary', id: p.boundaryId }
            : { kind: 'draw', id: f.id },
        });
      });
    (circleAreas || []).forEach((c, idx) =>
      out.push({
        arm: 'intervention',
        circle: c.circle,
        ward: '',
        lga: '',
        state: '',
        populations: null,
        _del: { kind: 'circle', idx },
      }),
    );
    (uploadedAreas || []).forEach((u, idx) =>
      out.push(Object.assign({}, u, { _del: { kind: 'upload', idx } })),
    );
    out.forEach((a, i) => {
      a.name = a.ward || `Area ${i + 1}`; // display name (frame resolves ward||name)
      // Stable, unique per-source-area id — the KEY for attribution/targets/pops so
      // same-named areas are never conflated. A MultiPolygon ward's features all
      // share its boundary id → one area. Drawn/uploaded/pin get their own ids.
      const d = a._del || {};
      a.area_id =
        d.kind === 'boundary'
          ? 'bnd:' + d.id
          : d.kind === 'draw'
            ? 'draw:' + d.id
            : d.kind === 'circle'
              ? 'circle:' + d.idx
              : d.kind === 'upload'
                ? 'upload:' + d.idx
                : 'area_' + (i + 1);
    });
    return out;
  }

  // Is the plan created yet? Post-creation the table summarises the plan's work
  // areas (real # WAs, buildings from the cells); pre-creation it previews the
  // picked boundaries. One table, two data sources.
  function planExists() {
    return !!PLAN_ID && Array.isArray(WAS) && WAS.length > 0;
  }
  // Unified per-source-area rows for the planning table, keyed on the unique
  // area_id (never the ward name), so same-named areas — two "Sabon Gari" wards, or
  // a ward and an LGA that share a name — are always distinct rows. Each row:
  //   {area_id, ward, lga, state, pops, buildings|null, nWAs|null, memberIdx?}
  function planningRows() {
    if (planExists()) {
      // Post-creation: group ALL the plan's work areas by area_id, counting active
      // vs excluded so the table can show # WAs (active) and # excl. WAs.
      const byId = new Map();
      const rows = [];
      (WAS || []).forEach((x) => {
        const p = x.properties || {};
        const aid = String(p.area_id || p.ward || '(area)');
        let r = byId.get(aid);
        if (!r) {
          r = {
            area_id: aid,
            ward: (p.ward || '(area)').trim() || '(area)',
            lga: p.lga || '',
            state: p.state || '',
            pops: AREA_POPS[aid] || {},
            buildings: 0,
            nWAs: 0,
            nExcl: 0,
          };
          byId.set(aid, r);
          rows.push(r);
        }
        if (x.status === 'EXCLUDED') {
          r.nExcl += 1;
        } else {
          r.buildings += x.building_count || 0;
          r.nWAs += 1;
        }
      });
      return rows;
    }
    // Pre-creation: group picked boundaries by area_id (a MultiPolygon ward's
    // features share it → one row; distinct areas stay distinct even if same-named).
    const areas = setupAreas();
    const byKey = new Map();
    const groups = [];
    areas.forEach((a, i) => {
      let g = byKey.get(a.area_id);
      if (!g) {
        g = {
          area_id: a.area_id,
          ward: a.name,
          lga: a.lga || '',
          state: a.state || '',
          country: a.country || '',
          pops: a.populations || {},
          memberIdx: [],
        };
        byKey.set(a.area_id, g);
        groups.push(g);
      }
      g.memberIdx.push(i);
    });
    groups.forEach((g) => {
      const c = g.memberIdx.map((i) => buildingCountFor(i));
      g.buildings = c.some((x) => x == null)
        ? null
        : c.reduce((s, x) => s + x, 0);
      g.nWAs = null; // no work areas until the plan is created
      g.nExcl = null;
    });
    return groups;
  }

  // Population families present across the current rows, in canonical order.
  function availableFamilies() {
    const seen = new Set();
    planningRows().forEach((r) => {
      Object.keys(r.pops || {}).forEach((k) => seen.add(k));
    });
    return PROVIDER_FAMILIES.filter(
      (f) => seen.has(f.total) || (f.u5 && seen.has(f.u5)),
    );
  }

  function checkedBuildingSources() {
    return [...document.querySelectorAll('.cov-src-cb:checked')].map(
      (c) => c.value,
    );
  }
  function buildingCountFor(i) {
    if (!SETUP_COUNTS || !SETUP_COUNTS[i]) return null;
    const sc = SETUP_COUNTS[i].source_counts || {};
    const checked = checkedBuildingSources();
    return checked.reduce((s, prov) => s + (sc[prov] || 0), 0);
  }

  function renderSetupPopSource() {
    const sel = $('setup-pop-source');
    if (!sel) return;
    // Always list every source so the picker is discoverable in the rail; flag
    // the ones no selected area has data for, so "—" columns are self-explaining.
    const avail = new Set(availableFamilies().map((f) => f.key));
    const prev = sel.value;
    sel.innerHTML = PROVIDER_FAMILIES.map((f) => {
      const has = avail.has(f.key);
      return `<option value="${f.key}">${f.label}${
        has ? '' : ' (no data)'
      }</option>`;
    }).join('');
    // Keep the current pick; else the remembered one (across reloads); else the
    // first source that actually has data.
    if (PROVIDER_FAMILIES.some((f) => f.key === prev)) sel.value = prev;
    else if (
      savedPopSource &&
      PROVIDER_FAMILIES.some((f) => f.key === savedPopSource)
    )
      sel.value = savedPopSource;
    else {
      const firstWithData = PROVIDER_FAMILIES.find((f) => avail.has(f.key));
      if (firstWithData) sel.value = firstWithData.key;
    }
    // Hint only when NONE of the selected areas carry any population figures.
    $('setup-pop-source-empty')?.classList.toggle('hidden', avail.size > 0);
  }
  function currentFamily() {
    const key = $('setup-pop-source')?.value;
    return PROVIDER_FAMILIES.find((f) => f.key === key) || null;
  }

  // Per-country admin vocabulary for the table's column headers [level1, level2,
  // level3]. Mirrors the server's COUNTRY_LEVEL_LABELS (display only). Keyed by
  // alpha-3 and alpha-2 since a clicked boundary may carry either.
  const LEVEL_VOCAB = {
    NGA: ['State', 'LGA', 'Ward'],
    NG: ['State', 'LGA', 'Ward'],
    KEN: ['County', 'Sub-county', 'Ward'],
    KE: ['County', 'Sub-county', 'Ward'],
    IND: ['State', 'District', 'Locality'],
    IN: ['State', 'District', 'Locality'],
  };
  const DEFAULT_VOCAB = ['State', 'LGA', 'Ward'];
  function updateSetupHeaders(areas) {
    const c = (areas.find((a) => a.country) || {}).country;
    const v = (c && LEVEL_VOCAB[c.toUpperCase()]) || DEFAULT_VOCAB;
    const th = (id, t) => {
      const el = $(id);
      if (el) el.textContent = t;
    };
    th('setup-th-area', `${v[2]} / area`);
    th('setup-th-lga', v[1]);
    th('setup-th-state', v[0]);
  }

  function renderSetupTable() {
    const tb = $('setup-tbody');
    if (!tb) return;
    renderSetupPopSource();
    const rows = planningRows();
    const created = planExists();
    updateSetupHeaders(rows);
    const empty = $('setup-empty');
    if (empty) empty.classList.toggle('hidden', rows.length > 0);
    // Post-creation the ✕ (remove area) + pre-creation "Update table" building-fetch
    // don't apply (the plan's cells are the source of truth) — hide that button.
    // The post-creation button reuses the same "Update table" label (no separate
    // "Save U5 targets" wording) and only shows up once a U5-for-calc edit is
    // pending — see updateSaveTargetsVisibility(), called after the table rebuilds
    // below (its dirty check reads the freshly-rendered inputs).
    $('btn-setup-counts')?.classList.toggle('hidden', created);
    const fam = currentFamily();
    const num = (v) => (v == null ? '—' : Math.round(v).toLocaleString());
    tb.innerHTML = rows
      .map((r) => {
        const pops = r.pops || {};
        const total = fam ? famTotal(pops, fam) : null;
        const u5 = fam ? famU5(pops, fam) : null;
        const bld = r.buildings;
        const nWAs = r.nWAs;
        const ward = r.ward; // display only
        const aid = r.area_id; // unique key for target/pops/delete — never the name
        // U5-for-calc: manual edit wins; else the saved per-area target (post-create)
        // or the source's U5 (pre-create). Feeds create, or Save U5 targets.
        const base =
          created && AREA_TARGETS[aid] != null
            ? Math.round(AREA_TARGETS[aid])
            : u5 != null
              ? Math.round(u5)
              : '';
        const val = aid in manualTargets ? manualTargets[aid] : base;
        // Avg U5/WA tracks the SAME value driving the calc (manual edit / saved
        // target / source U5) — not always the raw source U5 — so it moves with
        // the "U5 for calc" cell instead of staying frozen at the source number.
        const valNum = parseFloat(val);
        const avg = !isNaN(valNum) && nWAs ? valNum / nWAs : null;
        const delCell = created
          ? '<td class="py-1"></td>'
          : `<td class="py-1 text-right"><button type="button" class="setup-del text-gray-400 hover:text-red-600 px-1"
                data-key="${esc(
                  aid,
                )}" title="Remove this area" aria-label="Remove ${esc(
                  ward,
                )}">✕</button></td>`;
        return `<tr data-n-was="${nWAs == null ? '' : nWAs}">
          <td class="pr-2 py-1 text-gray-700 truncate" title="${esc(
            ward,
          )}">${esc(ward)}</td>
          <td class="pr-2 py-1 text-gray-500 truncate" title="${esc(r.lga)}">${
            r.lga ? esc(r.lga) : '—'
          }</td>
          <td class="pr-2 py-1 text-gray-500 truncate" title="${esc(
            r.state,
          )}">${r.state ? esc(r.state) : '—'}</td>
          <td class="pr-2 py-1 text-right text-gray-600">${num(total)}</td>
          <td class="pr-2 py-1 text-right text-gray-600">${num(u5)}</td>
          <td class="pr-2 py-1 text-right text-gray-600">${
            bld == null ? '—' : bld.toLocaleString()
          }</td>
          <td class="pr-2 py-1 text-right"><input type="number" min="0" step="1"
                class="setup-target base-input text-xs text-right" style="width:5.5rem"
                data-key="${esc(aid)}" data-base="${base}" value="${val}"></td>
          <td class="pr-2 py-1 text-right text-gray-600">${
            nWAs == null ? '—' : nWAs.toLocaleString()
          }</td>
          <td class="pr-2 py-1 text-right text-gray-600">${
            r.nExcl ? r.nExcl.toLocaleString() : '—'
          }</td>
          <td class="pr-2 py-1 text-right text-gray-600 setup-avg">${
            avg == null ? '—' : avg.toFixed(1)
          }</td>
          ${delCell}
        </tr>`;
      })
      .join('');
    updateSaveTargetsVisibility();
  }

  // The post-creation "Update table" button (id btn-setup-save-targets, same
  // label as the pre-creation one — no more "Save U5 targets" wording change)
  // only appears once a "U5 for calc" cell differs from its last-saved target,
  // so it reads as "you have an edit to save" rather than a permanent fixture.
  // Compares the CURRENT rendered inputs against AREA_TARGETS (what the server
  // actually has); blank vs. no-target and equal-after-rounding both count as
  // not dirty (avoids float-rounding false positives).
  function targetsDirty() {
    let dirty = false;
    document.querySelectorAll('#setup-tbody .setup-target').forEach((inp) => {
      const raw = String(inp.value).trim();
      const cur = raw === '' ? null : Math.round(parseFloat(raw));
      const saved =
        AREA_TARGETS[inp.dataset.key] != null
          ? Math.round(AREA_TARGETS[inp.dataset.key])
          : null;
      if (cur !== saved) dirty = true;
    });
    return dirty;
  }
  function updateSaveTargetsVisibility() {
    $('btn-setup-save-targets')?.classList.toggle(
      'hidden',
      !planExists() || !targetsDirty(),
    );
  }

  // Remove every area under a display-name key (a MultiPolygon ward may span
  // several draw features). Boundary picks go through the admin layer so the map
  // highlight + selection state clear; plain shapes/circles/uploads are removed
  // from their own store. refreshAreaStats() then rebuilds the table.
  function deleteSetupRow(key) {
    // key is the row's unique area_id from planningRows().
    const members = setupAreas().filter((a) => a.area_id === key);
    if (!members.length) return;
    const boundaryIds = new Set();
    const drawIds = [];
    const circleIdx = [];
    const uploadIdx = [];
    members.forEach((m) => {
      const d = m._del || {};
      if (d.kind === 'boundary') boundaryIds.add(d.id);
      else if (d.kind === 'draw') drawIds.push(d.id);
      else if (d.kind === 'circle') circleIdx.push(d.idx);
      else if (d.kind === 'upload') uploadIdx.push(d.idx);
    });
    boundaryIds.forEach((id) => {
      try {
        if (adminBoundaries && adminBoundaries.removeArea)
          adminBoundaries.removeArea(id);
      } catch (_) {}
    });
    if (drawIds.length && draw) {
      try {
        draw.delete(drawIds);
      } catch (_) {}
    }
    // Splice highest-index-first so earlier indices stay valid.
    circleIdx.sort((a, b) => b - a).forEach((i) => circleAreas.splice(i, 1));
    if (uploadIdx.length) {
      uploadIdx
        .sort((a, b) => b - a)
        .forEach((i) => uploadedAreas.splice(i, 1));
      if (typeof drawUploadedOverlay === 'function') drawUploadedOverlay();
      $('area-upload-clear')?.classList.toggle('hidden', !uploadedAreas.length);
      if (adminBoundaries && adminBoundaries.setUploadIndicator)
        adminBoundaries.setUploadIndicator(uploadedAreas.length > 0);
    }
    delete manualTargets[key];
    // adminBoundaries.removeArea already triggers refreshAreaStats via onAreaRemove,
    // but call it once more so draw/circle/upload deletions also refresh the table.
    if (typeof refreshAreaStats === 'function') refreshAreaStats();
  }

  // Building counts change the map area set → reset the (now-stale) counts and
  // re-render name/pop columns for free. Called from refreshAreaStats.
  function onSetupAreasChanged() {
    SETUP_COUNTS = null;
    const st = $('setup-counts-status');
    if (st) st.textContent = '';
    renderSetupTable();
    syncCreateEnabled(); // areas changed → counts stale → re-gate create
  }

  async function updateSetupBuildingCounts() {
    const url = CFG.preview_area_stats_url;
    const st = $('setup-counts-status');
    const btn = $('btn-setup-counts');
    const areas = setupAreas();
    if (!url) {
      if (st) st.textContent = 'Building-count endpoint unavailable.';
      return;
    }
    if (!areas.length) {
      if (st) st.textContent = 'Select or draw an area first.';
      return;
    }
    const conf = parseFloat($('cfg-cov-min-confidence')?.value);
    if (btn) btn.disabled = true;
    if (st) st.textContent = 'Fetching building footprints (can take ~30s)…';
    try {
      const result = await Microplans.enqueueAndPoll(
        url,
        { areas, min_confidence: isNaN(conf) ? null : conf },
        {
          csrf: CSRF,
          onProgress: (m) => {
            if (st) st.textContent = m;
          },
        },
      );
      if (result.status !== 'ok') {
        if (st) st.textContent = result.detail || 'Building fetch failed.';
        return;
      }
      // Index-aligned with setupAreas() at fetch time. Guard against a race where
      // the area set changed while fetching by checking the length still matches.
      if ((result.stats || []).length !== setupAreas().length) {
        if (st)
          st.textContent = 'Areas changed during fetch — press update again.';
        return;
      }
      SETUP_COUNTS = result.stats;
      if (st) st.textContent = 'Building counts updated.';
      renderSetupTable();
      syncCreateEnabled(); // counts fetched → create can be enabled
    } catch (e) {
      if (st) st.textContent = 'Failed: ' + e;
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  // {areaKey: u5-for-calc} for every row with a positive value — the manual
  // override if typed, else the auto value from the current source's U5.
  function collectSetupTargets() {
    const targets = {};
    document.querySelectorAll('#setup-tbody .setup-target').forEach((inp) => {
      const v = parseFloat(inp.value);
      if (!isNaN(v) && v > 0) targets[inp.dataset.key] = v;
    });
    return targets;
  }

  // Post-creation: persist edited U5-for-calc values as per-ward visit targets
  // (spread across each ward's retained buildings — the set_area_targets endpoint).
  async function saveSetupTargets() {
    if (!AREA_TARGETS_URL) return;
    const st = $('setup-counts-status');
    if (st) st.textContent = 'Saving…';
    try {
      const resp = await post(AREA_TARGETS_URL, {
        targets: collectSetupTargets(),
        revision: planRevision,
      });
      const data = await resp.json();
      if (handleConflict(resp, data, (m) => st && (st.textContent = m))) return;
      if (!resp.ok || data.status !== 'ok') {
        if (st) st.textContent = data.detail || 'HTTP ' + resp.status;
        return;
      }
      if (st) st.textContent = 'Expected visits updated.';
      render(data); // re-renders the table (incl. Avg U5/WA) from the saved plan
    } catch (e) {
      if (st) st.textContent = 'Failed: ' + e;
    }
  }

  on('setup-pop-source', 'change', (e) => {
    savedPopSource = e.target.value || '';
    LS.set(LS_POP, savedPopSource); // remember across reloads
    renderSetupTable();
  });
  on('btn-setup-counts', 'click', updateSetupBuildingCounts);
  on('btn-setup-save-targets', 'click', saveSetupTargets);
  // Toggling a building provider recomputes the count column locally — no re-fetch.
  document.querySelectorAll('.cov-src-cb').forEach((cb) =>
    cb.addEventListener('change', () => {
      LS.set(LS_SRC, JSON.stringify(checkedBuildingSources())); // remember picks
      if (SETUP_COUNTS) renderSetupTable();
    }),
  );
  // Confidence changes require a re-fetch; flag the counts as stale.
  on('cfg-cov-min-confidence', 'input', () => {
    LS.set(LS_CONF, $('cfg-cov-min-confidence').value || ''); // remember
    if (!SETUP_COUNTS) return;
    SETUP_COUNTS = null;
    const st = $('setup-counts-status');
    if (st)
      st.textContent = 'Confidence changed — press update to refresh counts.';
    renderSetupTable();
  });
  // Track manual "U5 for calc" edits so they survive source switches / re-renders.
  document.getElementById('setup-tbody')?.addEventListener('input', (e) => {
    const inp = e.target.closest('.setup-target');
    if (!inp) return;
    const key = inp.dataset.key;
    if (String(inp.value).trim() === '') delete manualTargets[key];
    else manualTargets[key] = parseFloat(inp.value);
    // Cheap visibility toggle only — NOT a full renderSetupTable(), which would
    // rebuild every <input> and drop focus/cursor position mid-keystroke.
    updateSaveTargetsVisibility();
    // Live-patch this row's Avg U5/WA (same value driving the calc) in place —
    // it should move with the "U5 for calc" edit, not wait for a full re-render.
    const tr = inp.closest('tr');
    const avgCell = tr && tr.querySelector('.setup-avg');
    if (avgCell) {
      const nWAs = parseFloat(tr.dataset.nWas);
      const raw = String(inp.value).trim();
      const v = raw === '' ? parseFloat(inp.dataset.base) : parseFloat(raw);
      avgCell.textContent = !isNaN(v) && nWAs ? (v / nWAs).toFixed(1) : '—';
    }
  });
  // Per-row ✕ removes that area from the plan (delegated so it works after re-render).
  document.getElementById('setup-tbody')?.addEventListener('click', (e) => {
    const btn = e.target.closest('.setup-del');
    if (!btn) return;
    deleteSetupRow(btn.dataset.key);
  });

  // Coverage config: cell size + the two cell-level exclusion filters + an optional
  // population for visit-weighting. Sent to the coverage preview; the backend
  // (CoverageConfig.from_payload) clamps/validates and is the single source of truth
  // for the filter + expected-visit math.
  function coverageConfig() {
    const pop = parseFloat($('cfg-population')?.value);
    const sources = [...document.querySelectorAll('.cov-src-cb:checked')].map(
      (c) => c.value,
    );
    const conf = parseFloat($('cfg-cov-min-confidence')?.value);
    return {
      cell_size_m: cellSizeM,
      // Empty/all-checked → null = every provider (the backend default).
      sources: sources.length && sources.length < 3 ? sources : null,
      min_confidence: isNaN(conf) ? null : conf,
      // Generation produces ALL occupied cells; the exclusion filters are applied
      // AFTER creation (the "Exclude work areas" card) so they can update live.
      population: isNaN(pop) || pop <= 0 ? null : pop,
      // When barrier-aware grouping is picked, warm the road/river cache on the
      // worker during this preview so the follow-up create is fast + non-blocking.
      prefetch_barriers: $('grp-strategy')?.value === 'barrier_aware',
    };
  }

  // ---- Post-creation exclusion filters (#7) --------------------------------
  // Each coverage work area carries properties.roof_area_m2 + .dist_to_multi_m
  // (persisted at creation). A work area is a filter match when its total rooftop
  // area is below the threshold, or it's a lone building too far from any cluster.
  const FILTER_REASON = 'auto-filter';
  function filterParams() {
    const iso = parseFloat($('flt-isolation-dist')?.value);
    return {
      minRoof: parseFloat($('flt-min-roof')?.value || '0') || 0,
      maxRoof: parseFloat($('flt-max-roof')?.value || '0') || 0,
      isoOn: !!$('flt-exclude-isolated')?.checked,
      // No default distance: a blank field means "don't exclude yet", so ticking
      // the box alone keeps the count at its maximum until you set a distance.
      isoDist: isNaN(iso) ? null : iso,
    };
  }
  function matchesExclusion(w, p) {
    const props = w.properties || {};
    const roof = parseFloat(props.roof_area_m2);
    const dist = parseFloat(props.dist_to_multi_m);
    if (p.minRoof > 0 && !isNaN(roof) && roof < p.minRoof) return true;
    if (p.maxRoof > 0 && !isNaN(roof) && roof > p.maxRoof) return true;
    // Isolation only excludes once a distance is actually entered (isoDist != null).
    if (
      p.isoOn &&
      p.isoDist != null &&
      p.isoDist > 0 &&
      w.building_count === 1 &&
      !isNaN(dist) &&
      dist > p.isoDist
    )
      return true;
    return false;
  }
  function previewFilters() {
    const el = $('filter-preview');
    if (!el) return;
    const p = filterParams();
    const n = (WAS || []).filter((w) => matchesExclusion(w, p)).length;
    const total = (WAS || []).length;
    el.textContent = total
      ? `${n} of ${total} work areas would be excluded (${total - n} kept).`
      : '';
  }
  async function applyFilters() {
    const p = filterParams();
    // Cells that should now be excluded vs auto-excluded cells that no longer match
    // (filter loosened) → re-include. Manual exclusions (other reasons) are untouched.
    const toExclude = (WAS || [])
      .filter((w) => w.status !== 'EXCLUDED' && matchesExclusion(w, p))
      .map((w) => w.id);
    const toInclude = (WAS || [])
      .filter(
        (w) =>
          w.status === 'EXCLUDED' &&
          String(w.excluded_reason || '').startsWith(FILTER_REASON) &&
          !matchesExclusion(w, p),
      )
      .map((w) => w.id);
    if (!toExclude.length && !toInclude.length) {
      $('filter-status').textContent = 'No change.';
      return;
    }
    if (toInclude.length)
      await edit({ action: 'unexclude', wa_ids: toInclude });
    if (toExclude.length)
      await edit({
        action: 'exclude',
        wa_ids: toExclude,
        reason: `${FILTER_REASON}: rooftop ${p.minRoof || 0}–${
          p.maxRoof || '∞'
        }m² / isolated`,
      });
    $('filter-status').textContent =
      `Excluded ${toExclude.length}, re-included ${toInclude.length}.`;
  }

  // Summarise the coverage preview's exclusion + visit stats under the controls.
  function renderCoverageReadout(stats) {
    const el = $('coverage-visit-readout');
    if (!el) return;
    const s = (stats && stats[0]) || null;
    if (!s) {
      el.textContent = '';
      return;
    }
    const parts = [`${s.work_areas} work areas`];
    const excluded = (s.removed_small_area || 0) + (s.removed_isolated || 0);
    if (excluded)
      parts.push(
        `${excluded} excluded (${s.removed_small_area || 0} small, ${
          s.removed_isolated || 0
        } isolated)`,
      );
    if (s.people_per_building != null)
      parts.push(`${s.people_per_building} people/building`);
    el.textContent = parts.join(' · ');
  }

  // Canonical sampling defaults injected by the page (microplans/sampling/defaults.py
  // via the {% sampling_defaults_json %} tag) — the single source for empty-input
  // fallbacks, so this file never hardcodes a default that could drift from the engine.
  const SAMPLING_DEFAULTS = (function () {
    try {
      return JSON.parse(
        document.getElementById('sampling-defaults').textContent,
      );
    } catch (e) {
      return {};
    }
  })();

  function samplingConfig() {
    const sources = [...document.querySelectorAll('.src-cb:checked')].map(
      (c) => c.value,
    );
    const conf = parseFloat($('cfg-min-confidence')?.value);
    const SD = SAMPLING_DEFAULTS;
    return {
      target_clusters: parseInt(
        $('cfg-target-clusters')?.value || SD.target_clusters,
        10,
      ),
      primary_per_psu: parseInt(
        $('cfg-primary')?.value || SD.primary_per_psu,
        10,
      ),
      alternates_per_psu: parseInt(
        $('cfg-alternate')?.value || SD.alternates_per_psu,
        10,
      ),
      // Size-stratified PPS bands (0/1 = plain PPS). Sent explicitly now that the UI
      // exposes it; ?? not || so an explicit 0 (plain PPS) isn't overridden.
      size_balance_bands: parseInt(
        $('cfg-bands')?.value ?? SD.size_balance_bands,
        10,
      ),
      sources: sources,
      min_confidence: isNaN(conf) ? null : conf,
      // Footprint-size filter (m²); from_payload clamps to sane bounds.
      area_min_m2: parseFloat($('cfg-area-min')?.value || SD.area_min_m2),
      area_max_m2: parseFloat($('cfg-area-max')?.value || SD.area_max_m2),
    };
  }

  // After a sample, show how many buildings each provider contributed (totalled
  // across arms) next to the source checkboxes, so the next pick is informed.

  function renderSample(result) {
    if (!map || !mapReady) return;
    const hulls = result.hulls ||
      result.hulls_geojson || { type: 'FeatureCollection', features: [] };
    const pins = result.pins ||
      result.pins_geojson || { type: 'FeatureCollection', features: [] };
    lastSample = { pins, hulls, stats: result.stats || [] };
    // PSU hulls + sampled pins via the shared PlanLayers component (same paint the
    // monitoring render uses). Interactivity / fitting stays here.
    window.PlanLayers.hulls(map, { data: hulls });
    window.PlanLayers.pins(map, { data: pins });
    const fitData = pins.features && pins.features.length ? pins : hulls;
    if (fitData.features && fitData.features.length)
      Microplans.fitTo(map, fitData, {
        maxZoom: 16,
        animate: false,
        duration: 0,
      });
    renderArmStats(result.stats || []);
    renderRationale(result.stats || []);
    renderSourceCounts(result.stats || []);
    // Two-arm plan → render the shared comparability panel. One call site here means
    // it shows on page load, after Generate, and after Regenerate alike.
    updateComparability(result.stats || []);
  }

  // One action: draw a fresh random sample AND commit it in a single click — no
  // separate Save step. New plan → create it + open its page; existing plan →
  // rebuild its work areas in place. The draw is non-deterministic (the server
  // reseeds each call), so every "Regenerate plan" yields different PSUs +
  // households. mode="sampling" → the server materializes one tiny work area per
  // pin, with arm stored labs-side, so the shared plan stays blind to arm.
  on('btn-generate-sample', 'click', async () => {
    const statusEl = $('generate-sample-status');
    if (!PREVIEW_FRAME_URL) {
      if (statusEl) statusEl.textContent = 'Sampling endpoint unavailable.';
      return;
    }
    const areas = collectArmAreas();
    if (!areas.length) {
      if (statusEl)
        statusEl.textContent = 'Draw or derive at least one area first.';
      return;
    }
    const btn = $('btn-generate-sample');
    if (btn) btn.disabled = true;
    if (statusEl)
      statusEl.textContent =
        'Sampling… fetching buildings + selecting (this can take ~30s).';
    try {
      // 1. Draw the sample (PSUs + pins) and paint it on the map.
      const result = await Microplans.enqueueAndPoll(
        PREVIEW_FRAME_URL,
        { areas, config: samplingConfig() },
        { csrf: CSRF },
      );
      renderSample(result);
      if (!lastSample || !(lastSample.pins.features || []).length) {
        if (statusEl)
          statusEl.textContent =
            'No buildings sampled — try a larger area or different sources.';
        return;
      }
      // 2. Commit it in the same click.
      if (PLAN_ID) {
        // Existing sampling plan → rebuild its work areas in place from this draw.
        // No confirm: the click IS the action (re-rolling a plan under design).
        if (!REGENERATE_URL) {
          if (statusEl) statusEl.textContent = 'Regenerate URL not available.';
          return;
        }
        if (statusEl) statusEl.textContent = 'Rebuilding work areas…';
        const data = await Microplans.enqueueAndPoll(
          REGENERATE_URL,
          {
            mode: 'sampling',
            pins: lastSample.pins,
            hulls: lastSample.hulls,
            input_areas: areas,
            stats: lastSample.stats,
            grouping: {},
            revision: planRevision,
          },
          {
            csrf: CSRF,
            onProgress: (m) => {
              if (statusEl) statusEl.textContent = m;
            },
          },
        );
        if (
          conflictResult(data, (m) => {
            if (statusEl) statusEl.textContent = m;
          })
        )
          return;
        if (data.status !== 'ok') {
          if (statusEl)
            statusEl.textContent = data.detail || 'Regenerate failed.';
          return;
        }
        applyPlanData(data); // work areas + replayed boundaries/hulls + Sample details
        if (footprintsLoaded) loadFootprints();
        if (statusEl)
          statusEl.textContent = `Rebuilt ${data.work_areas.length} work areas from the new draw.`;
        return;
      }
      // New plan → create it from this draw, then hydrate the page in place (no
      // reload): adopt the new plan's id + URLs, flip the button to "Regenerate
      // plan", and render it exactly like an opened plan.
      if (!CREATE_PLAN_URL) {
        if (statusEl) statusEl.textContent = 'Save unavailable on this page.';
        return;
      }
      const name = ($('inp-plan-name')?.value || '').trim();
      const region = ($('inp-plan-region')?.value || '').trim();
      if (!name && !region) {
        if (statusEl)
          statusEl.textContent = 'Give the plan a name (or region) first.';
        return;
      }
      if (statusEl) statusEl.textContent = 'Creating plan…';
      const resp = await post(CREATE_PLAN_URL, {
        name,
        region,
        lga: region,
        state: ($('inp-plan-state')?.value || '').trim(),
        mode: 'sampling',
        pins: lastSample.pins,
        hulls: lastSample.hulls,
        input_areas: areas,
        stats: lastSample.stats,
        grouping: {},
        group_id: GROUP_ID || undefined,
      });
      const data = await resp.json();
      if (!resp.ok || data.status !== 'ok') {
        if (statusEl)
          statusEl.textContent = data.detail || 'HTTP ' + resp.status;
        return;
      }
      // Adopt the created plan's identity + plan-scoped URLs without navigating.
      PLAN_ID = String(data.plan_id);
      const u = data.urls || {};
      if (u.regenerate) REGENERATE_URL = u.regenerate;
      if (u.plan) PLAN_URL = u.plan;
      if (u.footprints) FOOTPRINTS_URL = u.footprints;
      if (u.regroup) REGROUP_URL = u.regroup;
      if (u.reassign) REASSIGN_URL = u.reassign;
      if (u.csv) CSV_URL = u.csv;
      if (u.edit) EDIT_URL = u.edit;
      if (u.review) {
        try {
          history.pushState({}, '', u.review);
        } catch (_) {}
      }
      const gbtn = $('btn-generate-sample');
      if (gbtn) gbtn.textContent = 'Regenerate plan';
      const ghint = $('generate-plan-hint');
      if (ghint)
        ghint.textContent =
          "Re-rolls a fresh random sample and rebuilds this plan's work areas.";
      applyPlanData(data); // boundaries + hulls + work areas + enabled tools (== opened)
      if (statusEl)
        statusEl.textContent = `Plan created — ${
          (data.work_areas || []).length
        } work areas.`;
    } catch (e) {
      if (statusEl)
        statusEl.textContent = 'Failed: ' + (e && e.message ? e.message : e);
    } finally {
      if (btn) btn.disabled = false;
    }
  });

  // Generate (or regenerate) a follow-up study: the server creates the plan if needed,
  // then reads the opportunity's visits as you, draws the four groups and writes one
  // blinded work area per household. Polls the worker; hydrates the page in place.
  on('btn-generate-followup', 'click', async () => {
    const statusEl = $('generate-followup-status');
    const say = (m) => {
      if (statusEl) statusEl.textContent = m;
    };
    if (!FOLLOWUP_GENERATE_URL)
      return say('Follow-up studies are not available here.');
    const opp = parseInt(($('fu-opportunity')?.value || '').trim(), 10);
    if (!opp) return say('Enter the source opportunity id.');
    const areas = collectArmAreas();
    const arms = new Set(areas.map((a) => a.arm));
    if (!PLAN_ID && !(arms.has('intervention') && arms.has('comparison')))
      return say(
        'Pick an intervention ward and a comparison ward (use the arm pills).',
      );
    const name = ($('inp-plan-name')?.value || '').trim();
    if (!PLAN_ID && !name)
      return say('Give the study a name first (top of this panel).');
    const btn = $('btn-generate-followup');
    if (btn) btn.disabled = true;
    say('Queued… reading visits and buildings can take a minute or two.');
    try {
      const data = await Microplans.enqueueAndPoll(
        FOLLOWUP_GENERATE_URL,
        {
          plan_id: PLAN_ID || undefined,
          name,
          region: ($('inp-plan-region')?.value || '').trim(),
          input_areas: areas.length ? areas : undefined,
          opportunity_id: opp,
          referred_path: ($('fu-referred-path')?.value || '').trim(),
          config: {
            treated_census_max: parseInt(
              $('fu-treated-max')?.value || '500',
              10,
            ),
            not_treated_n: parseInt($('fu-not-treated-n')?.value || '200', 10),
          },
          frame_config: samplingConfig(),
        },
        { csrf: CSRF, onProgress: say, timeoutMs: 600000 },
      );
      if (!data || data.status !== 'ok')
        return say((data && data.detail) || 'Generation failed.');
      if (!PLAN_ID) {
        PLAN_ID = String(data.plan_id);
        const u = data.urls || {};
        if (u.regenerate) REGENERATE_URL = u.regenerate;
        if (u.plan) PLAN_URL = u.plan;
        if (u.footprints) FOOTPRINTS_URL = u.footprints;
        if (u.regroup) REGROUP_URL = u.regroup;
        if (u.reassign) REASSIGN_URL = u.reassign;
        if (u.csv) CSV_URL = u.csv;
        if (u.edit) EDIT_URL = u.edit;
        if (u.review) {
          try {
            history.pushState({}, '', u.review);
          } catch (_) {}
        }
        if (btn) btn.textContent = 'Regenerate study';
      }
      applyPlanData(data);
      const total =
        (data.followup &&
          data.followup.summary &&
          data.followup.summary.total) ||
        0;
      say(`Study ready: ${total.toLocaleString()} households.`);
      $('followup-readout')?.scrollIntoView({
        behavior: 'smooth',
        block: 'start',
      });
    } catch (e) {
      say('Failed: ' + (e && e.message ? e.message : e));
    } finally {
      if (btn) btn.disabled = false;
    }
  });
  // A link to /new/?mode=followup (or ?opportunity=…) opens in follow-up mode.
  if (!PLAN_ID) {
    const qs = new URLSearchParams(location.search);
    if (qs.get('mode') === 'followup' || qs.get('opportunity'))
      setMode('followup');
  }

  // Restore remembered config choices (providers, min-confidence, cell size,
  // population source) so the page reflects your last settings after any reload.
  if (typeof restoreSetupPrefs === 'function') restoreSetupPrefs();
  // Paint the setup planning table's empty state on load (all its state is now
  // initialised); it fills in as areas are drawn/selected via refreshAreaStats.
  if (typeof renderSetupTable === 'function') renderSetupTable();
  syncCreateEnabled(); // start disabled until areas + counts are ready

  window.__review = {
    get was() {
      return WAS;
    },
    get selected() {
      return [...selected];
    },
    edit,
    get activeDim() {
      return activeDim;
    },
    get colorDim() {
      return colorDim;
    },
    get map() {
      return map;
    },
    get panel() {
      return mapPanel;
    },
    // Diagnostic handles for the boundary-rail rehydration path.
    get adminBoundaries() {
      return adminBoundaries;
    },
    get pendingBoundaryRestore() {
      return pendingBoundaryRestore;
    },
    get mode() {
      return mpMode;
    },
    get arm() {
      return currentArm;
    },
    setMode,
    setArm,
    setActiveDim,
    setColorDim,
  };
})();
