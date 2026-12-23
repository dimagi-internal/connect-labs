/*
 * Labs' area picker (window.AreaPicker): name places as whole countries or the
 * regions within them, and show a set of places the same way everywhere.
 *
 * Two forms, one value and one way of naming it:
 *
 *   - The MAP (AreaPicker.create with mapEl): whole countries or admin areas at
 *     any level beneath them, on one map. Used by solicitations and the
 *     marketplace: a call's owner naming the areas the work must be inside, a
 *     respondent naming where they would work, an organisation's areas, and
 *     read-only maps of any of them (no urls). Described below.
 *   - The LIST (AreaPicker.create with mode: 'list'): a country search and,
 *     once a country is chosen, a checklist of its regions (urls.regions). Used
 *     by the cost-effectiveness scenarios, whose regions are the boundary set
 *     their figures are sized on (geoBoundaries ADM1), not the map's.
 *
 *   The value either one gives: { countries: [ISO3], regions: [{id, iso3, name}] }
 *   (AreaPicker.normalise): a country with regions chosen is those regions, not
 *   also the whole country. AreaPicker.chips(value, {names}) / chipsText /
 *   renderChips(el, value, opts) DISPLAY a set read-only, in the words
 *   effectiveness/place_set.py writes: "Kenya; Nigeria: Kano, Kaduna +2 more".
 *
 *   AreaPicker.create({
 *     mode: 'list', el,             // the element it draws into
 *     countries: [{alpha3, name}],  // the countries that may be chosen (the scope)
 *     regions: true,                // whether regions may be chosen within a country
 *     urls: { regions },            // GET ?iso=NGA -> {regions: [{id, iso3, name}]}
 *     value: {countries, regions},  // where it starts
 *     limit: 4, allText: 'All of Africa',
 *     onChange: (value) => {},      // the normalised value
 *   })  ->  { value(), set(value) }
 *
 * The MAP form, in full (window.SolServiceAreaPicker is the same object, kept
 * for its first callers):
 *
 * The person chooses the LEVEL they pick at (Country, Level 1, Level 2...: the
 * same neutral words everywhere, since every country names its tiers its own
 * way, and as many levels as the country in view has), and that one switch
 * decides what the map outlines,
 * what a click selects and what the search finds. Clicking an area picks it;
 * clicking it again drops it. Any number of areas, at mixed levels, may be
 * picked; the server drops one already inside another.
 *
 *   - Countries (level 0) are drawn from Mapbox's country tiles, so the whole
 *     world is clickable without fetching an outline. The server resolves a
 *     picked country's outline itself (Overture, by its code).
 *   - Levels 1+ reuse the microplans boundary layer wholesale
 *     (MicroplansAdminBoundaries), always on, asked for one level at a time;
 *     its search box mounts in this picker's toolbar. Its layers card is not
 *     shown: the boundaries are simply there.
 *
 * With urls.places, urls.tree and urls.match the picker also has AreaFinder's search of
 * every level, checklist and pasted list (area_finder.js, drawn in searchEl, treeEl and
 * pasteEl). The map then needs no search of its own.
 *
 * The hidden input carries descriptors only. The server resolves each area's
 * geometry and is the judge of "inside the limits" (solicitations/
 * service_areas.py); the check here is a courtesy.
 *
 *   AreaPicker.create({
 *     wrap, mapEl, listEl, toolsEl, input,  // elements (wrap is position:relative)
 *     token, csrf,
 *     searchEl, treeEl, pasteEl,            // where AreaFinder draws, when its urls are given
 *     urls: { viewport, areas, geometry, levels, places, tree, match },  // omit for a read-only map
 *     initial: [area],              // stored areas (with geometry; `colour` paints one its own colour)
 *     limits: [area],               // the call's limits, drawn dashed
 *     minLevel: 0,                  // coarsest level allowed (0 = whole countries)
 *     level: 0,                     // the level the map starts on
 *     countries: [{alpha2, alpha3, name}],
 *     levelLabels: { default: {0: 'Country', 1: '...'}, NGA: {1: 'State', ...} },
 *     emptyText: 'No areas picked yet.',
 *     onChange: (count, value) => {},  // value as AreaPicker.normalise gives it
 *     onPicked: (areas) => {},      // every pick as a descriptor + geometry (null until fetched)
 *     map, panel,                   // a host's own mapboxgl.Map and MicroplansMapPanel (no mapEl/token)
 *     layers: [{id, visible, opacity, line,  // named layers: the whole of a read-only map (map_views), or a
 *                                   // backdrop under a picker's picks (a call's need map). Each is drawn on
 *               areas: [{geometry, colour, name, tip}], points: [{lon, lat, colour, name, tip}]}],
 *                                   // its own source, toggled with setLayerVisible(id, on); hover shows `tip`
 *     countryFirst: false,          // ask which countries, then where in each: area_countries.js,
 *     countriesEl, headEl, nextEl, remindEl,  // drawn in these, beside AreaFinder's
 *     startCountries: ['SOM'],      // countryFirst, nothing picked yet: the countries already added
 *     oneCountry: 'SOM',            // countryFirst, about this country alone (and any in `initial`): no box to
 *                                   // choose countries, no level switch, no boundaries panel; toolsEl holds
 *                                   // one status line
 *   })
 *
 *   AreaPicker.insideAny(geometry, limits)  // true | false | null (can't tell)
 */
(function (global) {
  'use strict';

  const PICK = '#7c3aed';
  const LIMIT = '#0f766e';

  // ---- geometry helpers (pure; unit-tested) --------------------------------
  function rings(geometry) {
    if (!geometry) return [];
    if (geometry.type === 'Polygon') return [geometry.coordinates];
    if (geometry.type === 'MultiPolygon') return geometry.coordinates;
    return [];
  }
  function inRing(pt, ring) {
    let inside = false;
    for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
      const xi = ring[i][0],
        yi = ring[i][1],
        xj = ring[j][0],
        yj = ring[j][1];
      if (
        yi > pt[1] !== yj > pt[1] &&
        pt[0] < ((xj - xi) * (pt[1] - yi)) / (yj - yi) + xi
      )
        inside = !inside;
    }
    return inside;
  }
  function inGeometry(pt, geometry) {
    return rings(geometry).some(
      (poly) =>
        poly.length &&
        inRing(pt, poly[0]) &&
        !poly.slice(1).some((hole) => inRing(pt, hole)),
    );
  }
  // Area-weighted centroid of the largest polygon's outer ring.
  function centroid(geometry) {
    let best = null,
      bestArea = 0;
    rings(geometry).forEach((poly) => {
      const ring = poly[0] || [];
      let a = 0,
        cx = 0,
        cy = 0;
      for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
        const f = ring[j][0] * ring[i][1] - ring[i][0] * ring[j][1];
        a += f;
        cx += (ring[j][0] + ring[i][0]) * f;
        cy += (ring[j][1] + ring[i][1]) * f;
      }
      if (Math.abs(a) > bestArea) {
        bestArea = Math.abs(a);
        best = [cx / (3 * a), cy / (3 * a)];
      }
    });
    return best;
  }
  // Whether an area lies inside any limit: tested at its centroid, when the
  // centroid is inside the area itself. null when that can't be decided here
  // (an odd shape): the server decides.
  function insideAny(geometry, limits) {
    if (!limits || !limits.length) return true;
    const c = centroid(geometry);
    if (!c || !inGeometry(c, geometry)) return null;
    return limits.some((l) => inGeometry(c, l.geometry));
  }

  function levelLabel(labels, level, country) {
    const byCountry = (labels && labels[country]) || {};
    const fallback = (labels && labels.default) || {};
    return (
      byCountry[level] ||
      fallback[level] ||
      (Number(level) === 0 ? 'Country' : 'Level ' + level)
    );
  }
  function featureCollection(items) {
    return {
      type: 'FeatureCollection',
      features: (items || [])
        .filter((a) => a && a.geometry)
        .map((a) => ({
          type: 'Feature',
          geometry: a.geometry,
          // A picked area may carry its own colour (a targeting grade); else the picker's.
          properties: a.colour ? { colour: a.colour } : {},
        })),
    };
  }
  // One map layer (a saved map view's) as a FeatureCollection: its areas' outlines and
  // its points, each feature carrying its colour, name and hover text.
  function layerCollection(layer) {
    const props = (a) => ({
      colour: a.colour || PICK,
      name: a.name || '',
      tip: a.tip || '',
    });
    const features = [];
    ((layer && layer.areas) || []).forEach((a) => {
      if (a && a.geometry)
        features.push({
          type: 'Feature',
          geometry: a.geometry,
          properties: props(a),
        });
    });
    ((layer && layer.points) || []).forEach((p) => {
      const lon = Number(p && p.lon),
        lat = Number(p && p.lat);
      if (
        !p ||
        !isFinite(lon) ||
        !isFinite(lat) ||
        p.lon == null ||
        p.lat == null
      )
        return;
      features.push({
        type: 'Feature',
        geometry: { type: 'Point', coordinates: [lon, lat] },
        properties: props(p),
      });
    });
    return { type: 'FeatureCollection', features };
  }
  // A whole country as an area descriptor. Its identity is its code, so a pick
  // made on the map and the stored area compare equal (service_areas.area_key).
  function countryDesc(alpha3, alpha2, name) {
    const key = 'country:' + alpha3;
    return {
      key,
      name: name || alpha3,
      level: 0,
      source: 'overture',
      country: alpha3,
      region: '',
      parent_name: '',
      ref: { boundary_id: key, alpha2: alpha2 || '', subtype: 'country' },
    };
  }
  // The key the map knows a stored area by. Overture's areas were stored without one
  // of their own, as source + region + name; the map calls the same area by its kind.
  const OVERTURE_KINDS = { 1: 'region', 2: 'county', 3: 'locality' };
  function mapKey(area) {
    const ref = area.ref || {};
    if (ref.boundary_id) return String(ref.boundary_id);
    const kind = ref.subtype || OVERTURE_KINDS[Number(area.level)];
    if (area.source === 'overture' && Number(area.level) > 0 && kind)
      return kind + ':' + (area.region || ref.region || '') + ':' + area.name;
    return area.key || '';
  }
  // [west, south, east, north] of any GeoJSON coordinates (nested arrays).
  function bounds(coords, acc) {
    acc = acc || [180, 90, -180, -90];
    if (!coords || !coords.length) return acc;
    if (typeof coords[0] === 'number') {
      acc[0] = Math.min(acc[0], coords[0]);
      acc[1] = Math.min(acc[1], coords[1]);
      acc[2] = Math.max(acc[2], coords[0]);
      acc[3] = Math.max(acc[3], coords[1]);
      return acc;
    }
    coords.forEach((c) => bounds(c, acc));
    return acc;
  }
  // Countries whose name matches a typed query, best (prefix) matches first.
  function matchCountries(countries, q, limit) {
    q = (q || '').trim().toLowerCase();
    if (!q) return [];
    const starts = [],
      contains = [];
    (countries || []).forEach((c) => {
      const n = (c.name || '').toLowerCase();
      if (n.startsWith(q) || (c.alpha3 || '').toLowerCase() === q)
        starts.push(c);
      else if (n.includes(q)) contains.push(c);
    });
    return starts.concat(contains).slice(0, limit || 8);
  }

  // Mapbox's own country polygons: one per country in the "US" worldview.
  const COUNTRY_TILES = 'mapbox://mapbox.country-boundaries-v1';
  const COUNTRY_LAYER = 'country_boundaries';
  const WORLDVIEW = [
    'any',
    ['==', 'all', ['get', 'worldview']],
    ['in', 'US', ['get', 'worldview']],
  ];
  const ISO3 = ['get', 'iso_3166_1_alpha_3'];

  //: The most areas one answer may hold (solicitations/service_areas.py MAX_AREAS).
  const MAX_AREAS = 200;

  // ---- the map picker -------------------------------------------------------
  function createMap(opts) {
    const urls = opts.urls || null;
    const readOnly = !urls;
    const limits = opts.limits || [];
    const labels = opts.levelLabels || {};
    const listEl = opts.listEl || null;
    const toolsEl = opts.toolsEl || null;
    const input = opts.input || null;
    const onChange = opts.onChange || function () {};
    const countries = opts.countries || [];
    // The coarsest level the person may pick at (0 = a whole country), and the
    // finer levels of the country in view: countries differ in depth, so they
    // are asked of the server per country (urls.levels), [1, 2, 3] until known.
    const minLevel = Number(opts.minLevel) || 0;
    let subLevels = [1, 2, 3];
    const levelsByCountry = new Map();
    // Countries first: the map picks a country until one is open, then places in it.
    let step = null;
    let flight = 0; // the latest move to a country: an older one's answer is too late
    const countryFirst = !!(
      opts.countryFirst &&
      opts.countriesEl &&
      global.AreaCountries
    );
    const oneCountry = (countryFirst && opts.oneCountry) || '';
    // The countries it covers, when they are not the person's to choose.
    const covers = oneCountry
      ? Array.from(
          new Set(
            [oneCountry].concat((opts.initial || []).map((a) => a.country)),
          ),
        ).filter(Boolean)
      : [];
    function levels() {
      if (countryFirst)
        return step && step.current()
          ? subLevels.filter((l) => l >= Math.max(1, minLevel))
          : [0];
      return (minLevel === 0 ? [0] : []).concat(
        subLevels.filter((l) => l >= Math.max(1, minLevel)),
      );
    }
    let level =
      levels().indexOf(Number(opts.level)) !== -1
        ? Number(opts.level)
        : levels()[0];
    const M = global.Microplans;
    const esc =
      (M && M.esc) ||
      ((s) =>
        String(s == null ? '' : s).replace(
          /[&<>"']/g,
          (c) => '&#' + c.charCodeAt(0) + ';',
        ));

    // Named layers: id -> {layer, visible}. On a read-only map (a saved map view) they
    // ARE the map (`layerDefs`: it frames them, and has no list). Under a picker they are a
    // backdrop, such as a call's map of need: drawn below the picks, which stay the map's subject.
    const drawnLayers = Array.isArray(opts.layers) ? opts.layers : null;
    const layerDefs = readOnly ? drawnLayers : null;
    const layerState = new Map();
    (drawnLayers || []).forEach((l) => {
      if (l && l.id)
        layerState.set(String(l.id), {
          layer: l,
          visible: l.visible !== false,
        });
    });
    // key -> { desc, geometry }
    const selected = new Map();
    (opts.initial || []).forEach((a) => {
      const key = a && mapKey(a);
      if (countryFirst && a && a.no_detail) return; // which country, not all of it
      if (key) selected.set(key, { desc: a, geometry: a.geometry });
    });
    let finder = null;
    const hasFinder = !!(
      urls &&
      urls.places &&
      urls.tree &&
      urls.match &&
      global.AreaFinder &&
      opts.searchEl
    );
    const pickedCountries = () =>
      Array.from(selected.values())
        .map((v) => v.desc || {})
        .filter((d) => Number(d.level) === 0)
        .map((d) => d.country);

    let map = null;
    let adminLayer = null;
    let hoverText = '';

    // The country a sub-national level searches and draws: the call's, else the
    // one under the middle of the map, else the last country picked.
    function centreCountry() {
      if (!map || !map.getLayer('sap-country-fill')) return null;
      try {
        const hit = map.queryRenderedFeatures(map.project(map.getCenter()), {
          layers: ['sap-country-fill'],
        })[0];
        return (hit && hit.properties.iso_3166_1_alpha_3) || null;
      } catch (e) {
        return null;
      }
    }
    function country() {
      if (oneCountry) return (step && step.current()) || oneCountry;
      if (limits[0] && limits[0].country)
        return (step && step.current()) || limits[0].country;
      const c = centreCountry();
      if (c) return c;
      if (step && step.current()) return step.current();
      const picked = pickedCountries();
      if (picked.length) return picked[picked.length - 1];
      const first = (selected.values().next().value || {}).desc;
      return (first && first.country) || null;
    }
    // "Country", "Level 1", "Level 2"...: every country has its own words for
    // its tiers, so the map uses the same neutral ones everywhere.
    function label(lvl) {
      return levelLabel(labels, lvl, null);
    }
    // Ask which levels the country in view has, once per country.
    let levelsFor = null;
    async function refreshLevels() {
      const iso = country();
      if (!iso || iso === levelsFor || !urls || !urls.levels) return;
      levelsFor = iso;
      let found = levelsByCountry.get(iso);
      if (!found) {
        try {
          const r = await fetch(
            urls.levels + '?iso=' + encodeURIComponent(iso),
            { credentials: 'same-origin' },
          );
          const d = await r.json();
          found = d && d.status === 'ok' ? d.levels || [] : null;
        } catch (e) {
          found = null;
        }
        if (!found) {
          // Keep what we have, and forget we asked, so the next move asks again
          // (without this a failed request left the levels stuck for the country).
          if (levelsFor === iso) levelsFor = null;
          return;
        }
        levelsByCountry.set(iso, found);
      }
      if (iso !== country()) return; // the map moved on meanwhile
      subLevels = found.length ? found : [1, 2, 3];
      const now = levels();
      if (now.indexOf(level) === -1) {
        // This country stops above the level in use: drop to its deepest.
        const coarser = now.filter((l) => l < level);
        setLevel(coarser.length ? coarser[coarser.length - 1] : now[0]);
      }
      renderLevels();
    }

    function writeInput() {
      if (!input) return;
      const out = [];
      selected.forEach((v, key) => {
        const d = v.desc || {};
        out.push({
          name: d.name,
          level: d.level,
          source: d.source,
          country: d.country,
          region: d.region || '',
          parent_name: d.parent_name || '',
          // The map's key, so what is saved is the same area when it comes back.
          ref: { ...(d.ref || {}), boundary_id: key },
        });
      });
      (step ? step.missing() : []).forEach((iso) => {
        const c = countries.find((x) => x.alpha3 === iso) || {};
        out.push({ ...countryDesc(iso, c.alpha2, c.name), no_detail: true });
      });
      const next = JSON.stringify(out);
      const changed = next !== input.value;
      input.value = next;
      // For a page that builds on the picked list (targeting_grades.js grades each area).
      if (changed && typeof Event === 'function')
        input.dispatchEvent(new Event('change'));
    }

    function renderList(message) {
      if (!listEl || layerDefs) return; // a layered map has its own legend
      listEl.innerHTML = '';
      if (message) {
        const warn = document.createElement('p');
        warn.className = 'text-sm text-red-600 mb-2';
        warn.setAttribute('role', 'alert');
        warn.textContent = message;
        listEl.appendChild(warn);
      }
      if (!selected.size && !(step && step.missing().length)) {
        if (readOnly) return; // a map of the call's own areas: nothing was meant to be picked
        const p = document.createElement('p');
        p.className = 'text-sm text-gray-500';
        p.textContent = opts.emptyText || 'No areas picked yet.';
        listEl.appendChild(p);
        return;
      }
      if (!readOnly) renderCount();
      if (step) renderByCountry();
      else listEl.appendChild(chipList(Array.from(selected)));
    }
    // Every country together, for a last look before it is sent.
    function renderByCountry() {
      const bare = step.missing();
      // With any a call no longer covers, so they can be seen and dropped.
      const isos = new Set(step.list());
      selected.forEach((v) => isos.add((v.desc || {}).country));
      isos.forEach((iso) => {
        const mine = Array.from(selected).filter(
          ([, v]) => (v.desc || {}).country === iso,
        );
        if (!mine.length && bare.indexOf(iso) === -1) return;
        const group = document.createElement('div');
        group.className = 'mb-3';
        group.setAttribute('data-testid', 'sap-list-country');
        const name = document.createElement('p');
        name.className = 'text-sm font-medium text-gray-900 mb-1';
        name.textContent = step.nameOf(iso);
        group.appendChild(name);
        if (mine.length) group.appendChild(chipList(mine));
        else {
          const none = document.createElement('p');
          none.className = 'text-sm text-amber-800';
          none.textContent = 'No places added yet.';
          group.appendChild(none);
        }
        listEl.appendChild(group);
      });
    }
    function chipList(entries) {
      const ul = document.createElement('ul');
      ul.className = 'flex flex-wrap gap-2';
      entries.forEach(([id, v]) => {
        const d = v.desc || {};
        const li = document.createElement('li');
        li.className =
          'inline-flex items-center gap-1.5 rounded-full border border-purple-200 bg-purple-50 px-3 py-1 text-sm';
        li.innerHTML =
          '<span class="font-medium text-gray-900">' +
          esc(d.name) +
          '</span><span class="text-xs text-purple-700">' +
          esc(d.level_label || levelLabel(labels, d.level, d.country)) +
          '</span>' +
          (d.parent_name
            ? '<span class="text-xs text-gray-500">' +
              esc(d.parent_name) +
              '</span>'
            : '');
        if (!readOnly) {
          const x = document.createElement('button');
          x.type = 'button';
          x.className = 'ml-1 text-gray-400 hover:text-red-600 leading-none';
          x.setAttribute('aria-label', 'Remove ' + (d.name || 'area'));
          x.textContent = '×';
          x.addEventListener('click', () => remove(id));
          li.appendChild(x);
        }
        ul.appendChild(li);
      });
      return ul;
    }

    function renderCount() {
      const n = document.createElement('p');
      n.className = 'text-sm font-medium text-gray-700 mb-2';
      n.setAttribute('data-testid', 'sap-count');
      n.textContent =
        selected.size +
        (selected.size === 1 ? ' place added' : ' places added');
      if (selected.size) listEl.appendChild(n);
      // A country with no places is sent too, so it counts towards the most that can be.
      const sent = selected.size + (step ? step.missing().length : 0);
      if (sent <= MAX_AREAS) return;
      const over = document.createElement('p');
      over.className = 'text-sm text-red-600 mb-2';
      over.setAttribute('role', 'alert');
      over.textContent =
        'You can save at most ' +
        MAX_AREAS +
        ' places. Add a whole region instead of every district in it.';
      listEl.appendChild(over);
    }

    function drawPicked() {
      if (!map) return;
      if (map.getSource('sap-picked')) {
        // Countries are filled from the country tiles below; this draws the rest.
        const items = [];
        selected.forEach((v) => {
          if (Number((v.desc || {}).level) !== 0)
            items.push({ geometry: v.geometry, colour: (v.desc || {}).colour });
        });
        map.getSource('sap-picked').setData(featureCollection(items));
      }
      if (map.getLayer('sap-country-picked'))
        map.setFilter('sap-country-picked', [
          'all',
          WORLDVIEW,
          ['in', ISO3, ['literal', pickedCountries()]],
        ]);
    }
    function remove(id) {
      if (!selected.has(id)) return;
      const lvl = Number((selected.get(id).desc || {}).level);
      if (lvl !== 0 && adminLayer && adminLayer.removeArea)
        adminLayer.removeArea(id);
      selected.delete(id);
      changed();
    }
    function changed(message) {
      if (step) step.refresh(); // first: the input and the list are by its countries
      writeInput();
      renderList(message);
      drawPicked();
      renderStatus();
      if (finder) finder.refresh();
      if (finder && step) finder.loadAhead(step.list());
      onChange(selected.size, value());
      if (opts.onPicked) opts.onPicked(picked());
    }
    // Every picked area as a descriptor with its outline (null while it is fetched):
    // for a host that acts on the picks itself (microplans' "add wards from map").
    function picked() {
      return Array.from(selected.entries()).map(([key, v]) => ({
        ...v.desc,
        key,
        geometry: v.geometry || null,
      }));
    }

    // ---- picks named in a list, not clicked on the map -------------------------
    // Their outlines are fetched after, a few at a time: the pick counts at once, and is
    // drawn (and checked against a call's limits) when its outline arrives.
    const waiting = [];
    let fetching = 0;
    function changePicks(add, removeKeys) {
      (removeKeys || []).forEach((key) => {
        if (!selected.has(key)) return;
        selected.delete(key); // first, so the map layer's own callback finds it gone
        if (adminLayer) adminLayer.removeArea(key);
      });
      (add || []).forEach((place) => {
        if (!place || !place.key || selected.has(place.key)) return;
        const desc = { ...place };
        delete desc.path;
        delete desc.also;
        selected.set(desc.key, { desc, geometry: null });
        if (Number(desc.level) === 0) return;
        if (adminLayer)
          adminLayer.restore([{ ...desc, boundary_id: desc.key }]);
        waiting.push(desc);
      });
      changed();
      nextOutline();
    }
    function nextOutline() {
      while (fetching < 4 && waiting.length) {
        const desc = waiting.shift();
        if (!selected.has(desc.key)) continue;
        fetching += 1;
        outline(desc).finally(() => {
          fetching -= 1;
          nextOutline();
        });
      }
    }
    async function outline(desc) {
      let geometry = null;
      try {
        const r = await fetch(urls.geometry, {
          method: 'POST',
          credentials: 'same-origin',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': opts.csrf || '',
          },
          body: JSON.stringify({ area: desc }),
        });
        geometry = (await r.json()).geometry || null;
      } catch (e) {
        geometry = null; // not drawn; the server finds its outline again on save
      }
      const held = selected.get(desc.key);
      if (held && geometry) {
        if (insideAny(geometry, limits) === false) {
          selected.delete(desc.key);
          if (adminLayer) adminLayer.removeArea(desc.key);
          changed(outsideText(desc));
        } else {
          held.geometry = geometry;
          drawPicked();
          if (opts.onPicked) opts.onPicked(picked());
        }
      }
      if (awaited.delete(desc.key) && !awaited.size) frame();
    }
    const outsideText = (desc) =>
      (desc.name || 'That area') +
      ' is outside the areas this call covers. Pick an area inside the dashed outline.';
    // The places just named, framed together once they can be drawn.
    const awaited = new Set();
    let framing = [];
    function show(places) {
      if (!map) return;
      const areas = places.filter((p) => Number(p.level) !== 0);
      framing = areas.map((p) => p.key);
      awaited.clear();
      if (!areas.length) {
        if (places.length) zoomToCountry(places[0].country);
        return;
      }
      deepen(Math.min(...areas.map((p) => Number(p.level))));
      framing.forEach((key) => {
        if ((selected.get(key) || { geometry: true }).geometry === null)
          awaited.add(key);
      });
      if (!awaited.size) frame();
    }
    function frame() {
      let box = null;
      framing.forEach((key) => {
        const g = (selected.get(key) || {}).geometry;
        if (g) box = bounds(g.coordinates, box);
      });
      if (!map || !box || box[0] > box[2]) return;
      map.fitBounds(
        [
          [box[0], box[1]],
          [box[2], box[3]],
        ],
        { padding: 40, duration: 600, maxZoom: 9 },
      );
    }
    // Outline the level being named, so the map offers the places beside it.
    function deepen(lvl) {
      if (level === 0 && levels().indexOf(lvl) !== -1) setLevel(lvl, true);
    }
    function value() {
      return fromAreas(
        Array.from(selected.entries()).map(([id, v]) => ({
          ...(v.desc || {}),
          key: id,
        })),
      );
    }

    // ---- toolbar: the level switch and the search -------------------------
    let levelBar = null,
      countrySearch = null,
      countryResults = null,
      countryBox = null,
      navHost = null,
      areaNav = null,
      statusEl = null;
    function renderLevels() {
      if (!levelBar) return;
      const all = levels();
      levelBar.parentNode.hidden = all.length < 2;
      levelBar.innerHTML = '';
      all.forEach((lvl) => {
        const on = lvl === level;
        const b = document.createElement('button');
        b.type = 'button';
        b.dataset.level = String(lvl);
        b.setAttribute('role', 'radio');
        b.setAttribute('aria-checked', on ? 'true' : 'false');
        b.textContent = label(lvl);
        b.className =
          'px-3 py-1.5 text-sm font-medium transition-colors ' +
          (on
            ? 'bg-brand-deep-purple text-white'
            : 'bg-white text-gray-700 hover:bg-gray-50');
        b.addEventListener('click', () => setLevel(lvl));
        levelBar.appendChild(b);
      });
    }
    function renderStatus() {
      if (!statusEl) return;
      const n = selected.size;
      if (oneCountry) {
        const places = n + (n === 1 ? ' place' : ' places');
        statusEl.textContent =
          hoverText ||
          (n > MAX_AREAS
            ? 'You can save at most ' +
              MAX_AREAS +
              ' places. Add a whole region instead of every district in it.'
            : n
              ? places + ' added.'
              : 'No places added yet.');
        return;
      }
      if (countryFirst && level === 0) {
        statusEl.textContent =
          hoverText || 'Click a country on the map to add it.';
        return;
      }
      const what = level === 0 ? 'a country' : 'an area';
      statusEl.textContent =
        hoverText ||
        (n && !step ? n + ' picked. ' : '') + // by country, its button has the count
          'Click ' +
          what +
          ' on the map to pick it, and again to drop it.';
    }
    function buildToolbar() {
      if (readOnly || !toolsEl) return;
      toolsEl.innerHTML = '';
      const row = document.createElement('div');
      row.className = 'flex flex-wrap items-start gap-x-4 gap-y-2';
      if (!oneCountry) {
        const group = document.createElement('div');
        group.className = 'flex items-center gap-2';
        group.innerHTML =
          '<span class="text-sm font-medium text-gray-700">Pick by</span>';
        levelBar = document.createElement('div');
        levelBar.setAttribute('role', 'radiogroup');
        levelBar.setAttribute('aria-label', 'Pick areas by');
        levelBar.setAttribute('data-testid', 'sap-levels');
        levelBar.className =
          'inline-flex flex-wrap rounded-lg border border-gray-300 overflow-hidden divide-x divide-gray-300';
        group.appendChild(levelBar);
        row.appendChild(group);
      }
      toolsEl.appendChild(row);
      // The search lives in the map's own panel, like every other labs map, and
      // the panel looks the same at every level: one search box, for countries
      // while picking countries and for areas below that. Built here, mounted
      // in the Boundaries row's body once the map is up.
      countryBox = document.createElement('div');
      if (minLevel === 0 && !hasFinder) {
        countrySearch = document.createElement('input');
        countrySearch.type = 'search';
        countrySearch.className = 'base-input text-xs w-full';
        countrySearch.placeholder = 'Search for a country…';
        countrySearch.setAttribute('data-testid', 'sap-country-search');
        countrySearch.setAttribute('aria-label', 'Search for a country');
        countryResults = document.createElement('div');
        countryResults.className =
          'mt-1 max-h-40 overflow-y-auto bg-white border border-gray-200 rounded';
        countryResults.hidden = true;
        countrySearch.addEventListener('input', renderCountryResults);
        countrySearch.addEventListener('keydown', (e) => {
          if (e.key !== 'Enter') return;
          e.preventDefault(); // never submit the form from the search box
          const first = matchCountries(countries, countrySearch.value, 1)[0];
          if (first) pickFromSearch(first);
        });
        countryBox.appendChild(countrySearch);
        countryBox.appendChild(countryResults);
      }
      // The boundary layer's own area search + results land in areaNav.
      navHost = document.createElement('div');
      navHost.className = 'sap-nav';
      areaNav = document.createElement('div');
      navHost.appendChild(countryBox);
      navHost.appendChild(areaNav);
      statusEl = document.createElement('p');
      statusEl.className =
        'text-xs text-gray-500' + (oneCountry ? '' : ' mt-2');
      statusEl.setAttribute('aria-live', 'polite');
      toolsEl.appendChild(statusEl);
      renderLevels();
      renderStatus();
    }
    function renderCountryResults() {
      const hits = matchCountries(countries, countrySearch.value, 8);
      countryResults.innerHTML = '';
      countryResults.hidden = !hits.length;
      const picked = pickedCountries();
      hits.forEach((c) => {
        const b = document.createElement('button');
        b.type = 'button';
        b.className =
          'flex w-full items-center justify-between gap-2 px-2 py-1 text-left text-xs hover:bg-purple-50';
        b.innerHTML =
          '<span>' +
          esc(c.name) +
          '</span>' +
          (picked.indexOf(c.alpha3) !== -1
            ? '<span class="text-xs text-purple-700">picked · click to drop</span>'
            : '');
        b.addEventListener('click', () => pickFromSearch(c));
        countryResults.appendChild(b);
      });
    }
    function pickFromSearch(c) {
      toggleCountry(countryDesc(c.alpha3, c.alpha2, c.name));
      countrySearch.value = '';
      countryResults.hidden = true;
      flyToCountry(c);
    }
    function showSearchFor() {
      if (hasFinder && areaNav) {
        // One search box, above the map: the layer keeps only its messages here.
        const own = areaNav.querySelector('.mp-ab-search');
        if (own) own.hidden = true;
      }
      // Same panel at every level; only what its search box looks up changes.
      if (countryBox) countryBox.hidden = level !== 0 || !countrySearch;
      if (countryResults && level !== 0) countryResults.hidden = true;
      if (areaNav) {
        areaNav.hidden = level === 0;
        const q = areaNav.querySelector('.mp-ab-search');
        if (q) q.placeholder = 'Search ' + label(level) + ' areas by name…';
      }
    }

    // ---- picking ------------------------------------------------------------
    function toggleCountry(desc) {
      if (step) {
        step.add([desc.country]);
        return;
      }
      if (selected.has(desc.key)) {
        selected.delete(desc.key);
      } else {
        selected.set(desc.key, { desc, geometry: null });
      }
      changed();
    }
    // `stay`: the caller moves the map itself.
    function setLevel(lvl, stay) {
      if (lvl === level || levels().indexOf(lvl) === -1) return;
      const wasCountry = level === 0;
      level = lvl;
      renderLevels();
      showSearchFor();
      hoverText = '';
      renderStatus();
      if (!map) return;
      paintCountries();
      if (!adminLayer) return;
      if (level === 0) {
        adminLayer.disable();
        return;
      }
      // From the world view into a country: go to the country just picked (else
      // the one in view) first, so there are boundaries to pick from.
      if (!stay && wasCountry && map.getZoom() < 4)
        zoomToCountry(pickedCountries().slice(-1)[0] || country());
      if (adminLayer.isOn()) adminLayer.refresh();
      else adminLayer.enable();
    }

    writeInput();
    renderList();
    buildToolbar();
    if (!readOnly) refreshLevels(); // a call's limits name the country up front
    if (hasFinder) finder = createFinder();
    if (finder && countryFirst) createStep();

    function createFinder() {
      const first = (selected.values().next().value || {}).desc || {};
      return global.AreaFinder.create({
        searchEl: opts.searchEl,
        treeEl: opts.treeEl,
        pasteEl: opts.pasteEl,
        urls,
        csrf: opts.csrf,
        countries,
        country: (limits[0] && limits[0].country) || first.country || '',
        countryFirst,
        only: covers,
        addCountries: (isos) => step.add(isos, true),
        added: () => (step ? step.list() : []),
        minLevel,
        limits,
        // Zoomed out, the middle of the map is no country in particular.
        inView: () => (map && map.getZoom() >= 4 ? centreCountry() : null),
        picks: { has: (key) => selected.has(key), change: changePicks },
        onCountry: (iso) => {
          if (!map) return;
          deepen(1);
          zoomToCountry(iso);
        },
        onShow: show,
      });
    }
    function createStep() {
      const named = (areas) =>
        Array.from(new Set((areas || []).map((a) => a.country)));
      step = global.AreaCountries.create({
        el: opts.countriesEl,
        headEl: opts.headEl,
        nextEl: opts.nextEl,
        remindEl: opts.remindEl,
        countries,
        start: oneCountry
          ? covers
          : limits.length
            ? named(limits)
            : (opts.initial || []).length
              ? named(opts.initial)
              : opts.startCountries || [],
        fixed: limits.length > 0 || !!oneCountry,
        placesUrl: urls.places,
        input,
        picks: {
          all: () => Array.from(selected, ([key, v]) => ({ ...v.desc, key })),
        },
        onOpen: openCountry,
        onFill: finder.showList,
        onPlace: (hit) => {
          const places = hit.group ? hit.places : [hit];
          changePicks(places, []);
          show(places);
        },
        onRemove: (iso) =>
          changePicks(
            [],
            Array.from(selected)
              .filter(([, v]) => (v.desc || {}).country === iso)
              .map(([key]) => key),
          ),
        onChange: () => changed(),
      });
      changed();
    }
    function openCountry(iso, quiet) {
      flight += 1;
      finder.setCountry(iso, true);
      if (levels().indexOf(level) === -1) {
        // Countries come first, so the level asked for could not be used until now.
        const asked = levels().indexOf(Number(opts.level)) !== -1;
        setLevel(asked ? Number(opts.level) : levels()[0], true);
      }
      refreshLevels();
      if (map && iso && !quiet) zoomToCountry(iso);
    }

    // The list and the search work without the map, so a page need not wait for Mapbox
    // (labs/_mapbox_async.html): the map is drawn when it arrives.
    if (opts.map) {
      // A host that owns its map (and its panel) hands it over: the picker draws on it.
      map = opts.map;
      if (map.isStyleLoaded && map.isStyleLoaded()) drawMap();
      else map.once('load', drawMap);
    } else if (opts.mapEl && opts.token) {
      if (global.mapboxgl) startMap();
      else if (global.mapboxReady) {
        mapNote('Loading the map…');
        global.mapboxReady.then((ok) => {
          mapNote('');
          if (ok) startMap();
          else
            mapNote(
              readOnly
                ? 'The map did not load.'
                : 'The map did not load. You can still add places without it.',
            );
        });
      }
    }
    function mapNote(text) {
      opts.mapEl.innerHTML = '';
      if (!text) return;
      const p = document.createElement('p');
      p.className =
        'h-full flex items-center justify-center p-4 text-sm text-gray-500 bg-gray-50';
      p.setAttribute('role', 'status');
      p.textContent = text;
      opts.mapEl.appendChild(p);
    }
    function startMap() {
      mapboxgl.accessToken = opts.token;
      try {
        map = new mapboxgl.Map({
          container: opts.mapEl,
          style: 'mapbox://styles/mapbox/light-v11',
          // Flat, not Mapbox v3's default globe: picking areas means reading borders
          // side by side, and the globe curves the edges of the view away (owner,
          // 2026-12-02). The same choice as the indicators and CEA maps.
          projection: 'mercator',
          center: [15, 5],
          zoom: 2,
        });
      } catch (e) {
        return; // no WebGL: the list still works
      }
      map.addControl(
        new mapboxgl.NavigationControl({ showCompass: false }),
        'bottom-left',
      );
      // The map can be dragged taller or shorter: keep the canvas filling it.
      if (global.ResizeObserver && opts.wrap)
        new ResizeObserver(() => map.resize()).observe(opts.wrap);
      map.on('load', drawMap);
    }

    function zoomToCountry(a3) {
      if (!a3) return;
      let box = null;
      try {
        map
          .querySourceFeatures('sap-countries', {
            sourceLayer: COUNTRY_LAYER,
            filter: ['==', ISO3, a3],
          })
          .forEach((f) => {
            box = bounds(f.geometry && f.geometry.coordinates, box);
          });
      } catch (e) {
        box = null;
      }
      if (box && box[0] <= box[2]) {
        map.fitBounds(
          [
            [box[0], box[1]],
            [box[2], box[3]],
          ],
          { padding: 32, duration: 600 },
        );
        return;
      }
      const c = countries.find((x) => x.alpha3 === a3);
      if (c) flyToCountry(c);
    }
    async function flyToCountry(c) {
      const mine = ++flight;
      try {
        const r = await fetch(
          'https://api.mapbox.com/geocoding/v5/mapbox.places/' +
            encodeURIComponent(c.name) +
            '.json?types=country&limit=1&country=' +
            encodeURIComponent((c.alpha2 || '').toLowerCase()) +
            '&access_token=' +
            encodeURIComponent(opts.token),
        );
        const f = ((await r.json()).features || [])[0];
        if (f && f.bbox && mine === flight)
          map.fitBounds(
            [
              [f.bbox[0], f.bbox[1]],
              [f.bbox[2], f.bbox[3]],
            ],
            { padding: 24, duration: 600 },
          );
      } catch (e) {
        /* the person pans there */
      }
    }

    function fit() {
      if (layerDefs) return fitLayers();
      const here = step && step.current();
      const items = limits.length
        ? limits
        : Array.from(selected.values())
            .filter(
              (v) => v.geometry && (!here || (v.desc || {}).country === here),
            )
            .map((v) => ({ geometry: v.geometry }));
      // Nothing picked: the shaded country is what there is to look at.
      if (!items.length && oneCountry && layerState.size) return fitLayers();
      if (!items.length && here) zoomToCountry(here);
      if (!items.length || !M || !M.fitTo) return;
      try {
        M.fitTo(map, featureCollection(items), {
          padding: 32,
          maxZoom: 9,
          duration: 0,
        });
      } catch (e) {
        /* unusable geometry: framing is a nicety */
      }
    }

    // Countries are outlined at every level, and clickable at level 0.
    function paintCountries() {
      if (!map.getLayer('sap-country-line')) return;
      const picking = level === 0 && !readOnly;
      map.setPaintProperty(
        'sap-country-line',
        'line-color',
        picking ? PICK : '#6b7280',
      );
      map.setPaintProperty(
        'sap-country-line',
        'line-width',
        picking ? 1.2 : 0.8,
      );
      // Below the country level, a picked country is a backdrop for the areas in it.
      map.setPaintProperty(
        'sap-country-picked',
        'fill-opacity',
        level === 0 ? 0.25 : 0.1,
      );
      if (!picking)
        map.setFilter('sap-country-hover', ['==', ISO3, '__none__']);
    }
    function addCountries() {
      map.addSource('sap-countries', { type: 'vector', url: COUNTRY_TILES });
      map.addLayer({
        id: 'sap-country-fill',
        type: 'fill',
        source: 'sap-countries',
        'source-layer': COUNTRY_LAYER,
        filter: WORLDVIEW,
        paint: { 'fill-color': PICK, 'fill-opacity': 0 },
      });
      map.addLayer({
        id: 'sap-country-hover',
        type: 'fill',
        source: 'sap-countries',
        'source-layer': COUNTRY_LAYER,
        filter: ['==', ISO3, '__none__'],
        paint: { 'fill-color': PICK, 'fill-opacity': 0.12 },
      });
      map.addLayer({
        id: 'sap-country-picked',
        type: 'fill',
        source: 'sap-countries',
        'source-layer': COUNTRY_LAYER,
        filter: ['==', ISO3, '__none__'],
        paint: { 'fill-color': PICK, 'fill-opacity': 0.25 },
      });
      map.addLayer({
        id: 'sap-country-line',
        type: 'line',
        source: 'sap-countries',
        'source-layer': COUNTRY_LAYER,
        filter: WORLDVIEW,
        paint: { 'line-color': '#6b7280', 'line-width': 0.8 },
      });
      paintCountries();
      if (readOnly) return;
      map.on('mousemove', 'sap-country-fill', (e) => {
        if (level !== 0 || !e.features.length) return;
        const p = e.features[0].properties;
        map.getCanvas().style.cursor = 'pointer';
        map.setFilter('sap-country-hover', ['==', ISO3, p.iso_3166_1_alpha_3]);
        const on = selected.has('country:' + p.iso_3166_1_alpha_3);
        hoverText =
          (p.name_en || p.name) +
          (step
            ? ': click to add it.'
            : on
              ? ': picked. Click to drop it.'
              : ': click to pick it.');
        renderStatus();
      });
      map.on('mouseleave', 'sap-country-fill', () => {
        if (level !== 0) return;
        map.getCanvas().style.cursor = '';
        map.setFilter('sap-country-hover', ['==', ISO3, '__none__']);
        hoverText = '';
        renderStatus();
      });
      map.on('click', 'sap-country-fill', (e) => {
        if (level !== 0 || !e.features.length) return;
        const p = e.features[0].properties;
        toggleCountry(
          countryDesc(p.iso_3166_1_alpha_3, p.iso_3166_1, p.name_en || p.name),
        );
        hoverText = '';
        renderStatus();
      });
      // The levels on offer follow the country in view (some have two, some four).
      map.on('moveend', refreshLevels);
      map.once('idle', refreshLevels);
    }

    // ---- a layered, read-only map (a saved map view) ---------------------------
    const layerIds = (id) =>
      ['fill', 'line', 'point'].map((k) => 'sap-layer-' + id + '-' + k);
    function drawLayers() {
      let popup = null;
      layerState.forEach((st, id) => {
        const l = st.layer;
        const src = 'sap-layer-' + id;
        map.addSource(src, { type: 'geojson', data: layerCollection(l) });
        const [fillId, lineId, pointId] = layerIds(id);
        const vis = st.visible ? 'visible' : 'none';
        const opacity = l.opacity == null ? 0.45 : Number(l.opacity);
        map.addLayer({
          id: fillId,
          type: 'fill',
          source: src,
          filter: ['!=', ['geometry-type'], 'Point'],
          layout: { visibility: vis },
          paint: { 'fill-color': ['get', 'colour'], 'fill-opacity': opacity },
        });
        map.addLayer({
          id: lineId,
          type: 'line',
          source: src,
          filter: ['!=', ['geometry-type'], 'Point'],
          layout: { visibility: vis },
          paint: {
            'line-color': l.line_colour || ['get', 'colour'],
            'line-width': l.line == null ? 1.2 : Number(l.line),
          },
        });
        map.addLayer({
          id: pointId,
          type: 'circle',
          source: src,
          filter: ['==', ['geometry-type'], 'Point'],
          layout: { visibility: vis },
          paint: {
            'circle-color': ['get', 'colour'],
            'circle-radius': 5,
            'circle-stroke-color': '#ffffff',
            'circle-stroke-width': 1,
          },
        });
        if (!global.mapboxgl || !global.mapboxgl.Popup) return;
        [fillId, pointId].forEach((lid) => {
          map.on('mousemove', lid, (e) => {
            // The topmost visible layer under the pointer speaks.
            const hits = map.queryRenderedFeatures(e.point, {
              layers: visibleHitLayers(),
            });
            const f = hits[0];
            if (!f) return;
            const p = f.properties || {};
            if (!popup)
              popup = new mapboxgl.Popup({
                closeButton: false,
                closeOnClick: false,
                maxWidth: '22rem',
              });
            popup
              .setLngLat(e.lngLat)
              .setHTML(
                '<div class="text-xs"><div class="font-semibold">' +
                  esc(p.name) +
                  '</div>' +
                  (p.tip
                    ? '<div class="text-gray-600 whitespace-pre-line">' +
                      esc(p.tip) +
                      '</div>'
                    : '') +
                  '</div>',
              )
              .addTo(map);
            map.getCanvas().style.cursor = 'default';
          });
          map.on('mouseleave', lid, () => {
            if (popup) popup.remove();
          });
        });
      });
    }
    function visibleHitLayers() {
      const out = [];
      Array.from(layerState.entries())
        .reverse()
        .forEach(([id, st]) => {
          if (!st.visible) return;
          const [fillId, , pointId] = layerIds(id);
          out.push(pointId, fillId);
        });
      return out.filter((lid) => map.getLayer(lid));
    }
    function setLayerVisible(id, on) {
      const st = layerState.get(String(id));
      if (!st) return false;
      st.visible = !!on;
      if (map && map.getLayer && map.getLayer(layerIds(id)[0]))
        layerIds(id).forEach((lid) =>
          map.setLayoutProperty(
            lid,
            'visibility',
            st.visible ? 'visible' : 'none',
          ),
        );
      return true;
    }
    function fitLayers() {
      const shown = Array.from(layerState.values()).filter((st) => st.visible);
      const pick = (shown.length ? shown : Array.from(layerState.values())).map(
        (st) => st.layer,
      );
      const features = [];
      pick.forEach((l) => features.push(...layerCollection(l).features));
      if (!features.length || !M || !M.fitTo) return;
      try {
        M.fitTo(
          map,
          { type: 'FeatureCollection', features },
          { padding: 24, maxZoom: 9, duration: 0 },
        );
      } catch (e) {
        /* unusable geometry: framing is a nicety */
      }
    }

    function drawMap() {
      addCountries();
      map.addSource('sap-limits', {
        type: 'geojson',
        data: featureCollection(limits),
      });
      map.addLayer({
        id: 'sap-limits-fill',
        type: 'fill',
        source: 'sap-limits',
        paint: { 'fill-color': LIMIT, 'fill-opacity': 0.06 },
      });
      map.addLayer({
        id: 'sap-limits-line',
        type: 'line',
        source: 'sap-limits',
        paint: {
          'line-color': LIMIT,
          'line-width': 2.2,
          'line-dasharray': [2, 1.5],
        },
      });
      map.addSource('sap-picked', {
        type: 'geojson',
        data: featureCollection([]),
      });
      map.addLayer({
        id: 'sap-picked-fill',
        type: 'fill',
        source: 'sap-picked',
        paint: {
          'fill-color': ['coalesce', ['get', 'colour'], PICK],
          'fill-opacity': 0.3,
        },
      });
      map.addLayer({
        id: 'sap-picked-line',
        type: 'line',
        source: 'sap-picked',
        paint: {
          'line-color': ['coalesce', ['get', 'colour'], PICK],
          'line-width': 1.6,
        },
      });
      drawPicked();
      if (drawnLayers) drawLayers();
      if (!readOnly && drawnLayers) {
        // A backdrop goes under what the person picks.
        ['sap-picked-fill', 'sap-picked-line'].forEach((id) =>
          map.moveLayer(id),
        );
        // Two fills mix into a third colour: a pick is an outline here, so the shade stays readable.
        map.setPaintProperty('sap-picked-fill', 'fill-opacity', 0);
        map.setPaintProperty('sap-picked-line', 'line-width', 4);
        // White under the grade's colour, so it reads on any shade.
        map.addLayer(
          {
            id: 'sap-picked-case',
            type: 'line',
            source: 'sap-picked',
            paint: { 'line-color': '#ffffff', 'line-width': 8 },
          },
          'sap-picked-line',
        );
      }
      fit();

      if (
        readOnly ||
        !global.MicroplansMapPanel ||
        !global.MicroplansAdminBoundaries
      )
        return;
      // The boundary layer adds its outlines later, above ours: keep the call's
      // dashed limits on top once they arrive, or they hide under them.
      let limitsOnTop = !limits.length;
      let picksOnTop = !drawnLayers;
      map.on('sourcedata', (e) => {
        if (e.sourceId !== 'mp-admin' || !map.getLayer('mp-admin-line')) return;
        if (oneCountry) quietBoundaries();
        if (!picksOnTop) {
          // On a shaded map a pick is only its outline: it goes above theirs.
          ['sap-picked-case', 'sap-picked-line'].forEach((id) =>
            map.moveLayer(id),
          );
          picksOnTop = true;
        }
        if (limitsOnTop) return;
        map.moveLayer('sap-limits-line');
        limitsOnTop = true;
      });
      // The shade is the subject and a pick is its grade's outline: every other boundary is a thin grey line.
      let quiet = false;
      function quietBoundaries() {
        if (quiet || !map.getLayer('mp-admin-sel-line')) return;
        quiet = true;
        map.setPaintProperty('mp-admin-line', 'line-color', '#6b7280');
        map.setPaintProperty('mp-admin-line', 'line-width', 0.6);
        map.setPaintProperty('mp-admin-hover', 'line-color', '#111827');
        map.setPaintProperty('mp-admin-fill-hover', 'fill-color', '#111827');
        map.setPaintProperty('mp-admin-fill-hover', 'fill-opacity', 0.08);
        map.setPaintProperty('mp-admin-sel-fill', 'fill-opacity', 0);
        map.setPaintProperty('mp-admin-sel-line', 'line-opacity', 0);
      }
      // The map's panel, as on the other labs maps: the Boundaries row and its
      // search. Picking areas needs the boundaries drawn, so the row has no
      // on/off switch, and no Source dropdown: the server draws each level from
      // a source that has it (Niger's Level 2 is Overture's, not Enriched).
      const panel =
        opts.panel ||
        MicroplansMapPanel.create({
          map,
          mount: oneCountry ? document.createElement('div') : opts.wrap,
          tabs: ['layers'],
        });
      adminLayer = MicroplansAdminBoundaries.register({
        panel,
        map,
        csrf: opts.csrf,
        navHost: areaNav,
        fixed: true,
        sourcePicker: false,
        urls: {
          viewport: urls.viewport,
          geometry: urls.geometry,
          areas: urls.areas,
        },
        getCountryIso: country,
        getLevel: () => (level > 0 ? level : null),
        isAreaPhase: () => level > 0,
        onHover: (desc) => {
          hoverText = desc
            ? desc.name +
              (oneCountry
                ? ''
                : ' (' + levelLabel(labels, desc.level, desc.country) + ')') +
              (selected.has(desc.key)
                ? ': picked. Click to drop it.'
                : ': click to pick it.')
            : '';
          renderStatus();
        },
        onAreaAdd: (id, geometry, desc) => {
          if (insideAny(geometry, limits) === false) {
            // Not inside the call's areas: undo the layer's pick and say why.
            setTimeout(() => adminLayer && adminLayer.removeArea(id), 0);
            changed(outsideText(desc));
            return;
          }
          selected.set(id, { desc, geometry });
          changed();
          // Panned into another country: the list follows the map.
          if (step && desc.country) step.open(desc.country, true);
        },
        onAreaRemove: (id) => {
          if (!selected.has(id)) return;
          selected.delete(id);
          changed();
        },
      });
      if (adminLayer.restore) {
        adminLayer.restore(
          Array.from(selected.entries())
            .filter(([, v]) => Number((v.desc || {}).level) !== 0)
            .map(([id, v]) => ({
              ...v.desc,
              boundary_id: id,
              geometry: v.geometry,
            })),
        );
      }
      if (adminLayer.layer && navHost) adminLayer.layer.setBody(navHost);
      showSearchFor();
      if (level > 0) adminLayer.enable();
    }

    return {
      count: () => selected.size,
      value,
      picked,
      remove, // drop one pick by its key, for a page that lists the picks itself
      // Paint picked areas by key ({key: '#hex'}), or by a function (desc, key) -> '#hex' | null,
      // e.g. by the grade each was given.
      colour(byKey) {
        selected.forEach((v, key) => {
          const hex =
            typeof byKey === 'function'
              ? byKey(v.desc || {}, key)
              : byKey && byKey[key];
          if (hex) v.desc = { ...v.desc, colour: hex };
          else if (v.desc && v.desc.colour) {
            const { colour, ...rest } = v.desc;
            v.desc = rest;
          }
        });
        drawPicked();
      },
      map: () => map,
      level: () => level,
      setLevel,
      // A layered map's layers: show or hide one, and which are shown.
      setLayerVisible,
      visibleLayers: () =>
        Array.from(layerState.entries())
          .filter(([, st]) => st.visible)
          .map(([id]) => id),
      fitLayers: () => map && layerDefs && fitLayers(),
    };
  }

  // ---- the value: whole countries and regions --------------------------------
  const ISO3_RE = /^[A-Z]{3}$/;
  //: The most names a place set is written out with before "+N more" (place_set.LIMIT).
  const CHIPS_LIMIT = 4;
  //: No countries and no regions (place_set.ALL_TEXT): the default scope.
  const ALL_TEXT = 'All of Africa';

  // A region's id as a link carries it: 'ISO3:<boundary id>', the country upper-cased.
  function regionId(id, iso3) {
    id = String(id == null ? '' : id).trim();
    if (!id) return '';
    const at = id.indexOf(':');
    if (at === 3 && ISO3_RE.test(id.slice(0, 3).toUpperCase()))
      return id.slice(0, 3).toUpperCase() + id.slice(3);
    return iso3 ? String(iso3).toUpperCase() + ':' + id : '';
  }

  // { countries: [ISO3], regions: [{id, iso3, name}] } from what a caller has: that shape, a list or comma string
  // of ISO3 codes, or nothing. Codes upper-cased and kept once, in the order given; a region needs a country; a
  // country with regions chosen is those regions and not also the whole country.
  function normalise(value) {
    if (value == null) value = {};
    if (typeof value === 'string' || Array.isArray(value))
      value = { countries: value };
    let cs = value.countries || [];
    if (typeof cs === 'string') cs = cs.split(/[\s,]+/);
    const regions = [];
    const seen = {};
    (value.regions || []).forEach((r) => {
      if (typeof r === 'string') r = { id: r };
      if (!r) return;
      const id = regionId(r.id, r.iso3);
      if (!id || seen[id]) return;
      seen[id] = true;
      regions.push({ id, iso3: id.slice(0, 3), name: r.name || '' });
    });
    const narrowed = regions.map((r) => r.iso3);
    const countries = [];
    cs.forEach((c) => {
      c = String(c == null ? '' : c)
        .trim()
        .toUpperCase();
      if (
        ISO3_RE.test(c) &&
        countries.indexOf(c) < 0 &&
        narrowed.indexOf(c) < 0
      )
        countries.push(c);
    });
    return { countries, regions };
  }

  // The map's picked areas as a value: a level-0 area is a whole country, any other a region (the map's own id).
  function fromAreas(areas) {
    const countries = [],
      regions = [];
    (areas || []).forEach((a) => {
      if (!a) return;
      const iso3 = String(a.country || '').toUpperCase();
      if (Number(a.level) === 0) countries.push(iso3);
      else
        regions.push({
          id: regionId((a.ref && a.ref.boundary_id) || a.key, iso3),
          iso3,
          name: a.name || '',
        });
    });
    return normalise({ countries, regions });
  }

  // A place set, read-only, as parts and one line (place_set.summary says the same):
  // { countries: [{iso3, name}], groups: [{iso3, name, regions: [{id, name}]}], hidden, all, text }.
  // opts: names ({ISO3: name}) or countries ([{alpha3, name}]), limit, allText.
  function chips(value, opts) {
    opts = opts || {};
    const v = normalise(value);
    const names = Object.assign({}, opts.names || {});
    (opts.countries || []).forEach((c) => {
      if (c && c.alpha3 && !names[c.alpha3]) names[c.alpha3] = c.name;
    });
    const nameOf = (iso) => names[iso] || iso;
    const limit = opts.limit == null ? CHIPS_LIMIT : opts.limit;
    const order = [];
    const byIso = {};
    v.regions.forEach((r) => {
      if (!byIso[r.iso3]) {
        byIso[r.iso3] = [];
        order.push(r.iso3);
      }
      byIso[r.iso3].push(r);
    });
    let shown = 0,
      hidden = 0;
    const parts = [];
    const countries = [];
    v.countries.forEach((iso) => {
      if (shown < limit) {
        countries.push({ iso3: iso, name: nameOf(iso) });
        parts.push(nameOf(iso));
        shown++;
      } else hidden++;
    });
    const groups = [];
    order.forEach((iso) => {
      const written = [];
      byIso[iso].forEach((r) => {
        if (shown < limit) {
          written.push({ id: r.id, name: r.name || r.id.slice(4) });
          shown++;
        } else hidden++;
      });
      if (written.length) {
        groups.push({ iso3: iso, name: nameOf(iso), regions: written });
        parts.push(nameOf(iso) + ': ' + written.map((r) => r.name).join(', '));
      }
    });
    const all = !v.countries.length && !v.regions.length;
    let text = parts.length ? parts.join('; ') : opts.allText || ALL_TEXT;
    if (hidden) text += ' +' + hidden + ' more';
    return { countries, groups, hidden, all, text };
  }
  function chipsText(value, opts) {
    return chips(value, opts).text;
  }

  const CHIP_CSS =
    'display:inline-flex;align-items:center;gap:4px;border-radius:999px;border:1px solid #ddd6fe;' +
    'background:#f5f3ff;padding:2px 10px;font-size:13px;line-height:1.5;color:#1f2937;';
  const MUTED_CHIP_CSS =
    'display:inline-flex;align-items:center;border-radius:999px;border:1px solid #e5e7eb;' +
    'background:#f9fafb;padding:2px 10px;font-size:13px;line-height:1.5;color:#6b7280;';
  function chipEl(css, kids, title) {
    const el = document.createElement('span');
    el.setAttribute('style', css);
    if (title) el.title = title;
    kids.forEach((k) =>
      el.appendChild(typeof k === 'string' ? document.createTextNode(k) : k),
    );
    return el;
  }
  function strong(text) {
    const b = document.createElement('b');
    b.style.fontWeight = '600';
    b.textContent = text;
    return b;
  }
  // Draw a place set read-only into `el`, as chips: one per whole country, one per country with regions
  // ("Nigeria: Kano, Kaduna"), then "+N more"; the whole line in the title. Same opts as `chips`.
  function renderChips(el, value, opts) {
    if (!el) return null;
    const c = chips(value, opts);
    el.innerHTML = '';
    const row = document.createElement('span');
    row.setAttribute('data-testid', 'area-chips');
    row.setAttribute(
      'style',
      'display:inline-flex;flex-wrap:wrap;gap:6px;align-items:center;',
    );
    row.title = c.text;
    if (c.all) row.appendChild(chipEl(MUTED_CHIP_CSS, [c.text]));
    c.countries.forEach((x) => row.appendChild(chipEl(CHIP_CSS, [x.name])));
    c.groups.forEach((g) =>
      row.appendChild(
        chipEl(CHIP_CSS, [
          strong(g.name + ':'),
          ' ' + g.regions.map((r) => r.name).join(', '),
        ]),
      ),
    );
    if (c.hidden)
      row.appendChild(chipEl(MUTED_CHIP_CSS, ['+' + c.hidden + ' more']));
    el.appendChild(row);
    return c;
  }

  // ---- the list picker ------------------------------------------------------
  // A country search, and for a chosen country a checklist of its regions (urls.regions). No map: its regions are
  // whatever boundary set the caller sizes on, which need not be the map's.
  function createList(opts) {
    const root = opts.el;
    const countries = opts.countries || [];
    const allowRegions =
      opts.regions !== false && !!(opts.urls && opts.urls.regions);
    const onChange = opts.onChange || function () {};
    let value = normalise(opts.value);
    const regionsByCountry = {};
    let open = null; // the country whose regions are showing
    const nameOf = (iso) => {
      const c = countries.find((x) => x.alpha3 === iso);
      return (c && c.name) || iso;
    };
    const esc = (s) =>
      String(s == null ? '' : s).replace(
        /[&<>"']/g,
        (ch) => '&#' + ch.charCodeAt(0) + ';',
      );
    if (!root) return { value: () => value, set() {} };

    root.innerHTML = '';
    root.setAttribute('data-testid', 'area-picker');
    const picked = document.createElement('div');
    picked.setAttribute('data-testid', 'ap-picked');
    picked.setAttribute(
      'style',
      'display:flex;flex-wrap:wrap;gap:6px;margin:0 0 6px;',
    );
    const search = document.createElement('input');
    search.type = 'search';
    search.placeholder = 'Add a country…';
    search.setAttribute('aria-label', 'Search for a country');
    search.setAttribute('data-testid', 'ap-country-search');
    search.setAttribute('style', 'width:100%;');
    const results = document.createElement('div');
    results.setAttribute('data-testid', 'ap-country-results');
    results.setAttribute(
      'style',
      'max-height:12rem;overflow-y:auto;border:1px solid #e5e7eb;border-radius:6px;margin-top:4px;background:#fff;',
    );
    results.hidden = true;
    const panel = document.createElement('div');
    panel.setAttribute('data-testid', 'ap-regions');
    panel.setAttribute(
      'style',
      'border:1px solid #e5e7eb;border-radius:6px;margin-top:6px;padding:8px;background:#fff;',
    );
    panel.hidden = true;
    root.appendChild(picked);
    root.appendChild(search);
    root.appendChild(results);
    root.appendChild(panel);

    function changed() {
      value = normalise(value);
      drawPicked();
      if (open) drawPanel();
      onChange(normalise(value));
    }
    function setWhole(iso) {
      value.regions = value.regions.filter((r) => r.iso3 !== iso);
      if (value.countries.indexOf(iso) < 0) value.countries.push(iso);
      changed();
    }
    function dropCountry(iso) {
      value.countries = value.countries.filter((c) => c !== iso);
      value.regions = value.regions.filter((r) => r.iso3 !== iso);
      if (open === iso) closePanel();
      changed();
    }
    function toggleRegion(r, on) {
      const has = value.regions.some((x) => x.id === r.id);
      if (on && !has)
        value.regions.push({ id: r.id, iso3: r.iso3, name: r.name });
      if (!on && has)
        value.regions = value.regions.filter((x) => x.id !== r.id);
      changed();
    }
    function button(text, testid, on, css) {
      const b = document.createElement('button');
      b.type = 'button';
      b.textContent = text;
      if (testid) b.setAttribute('data-testid', testid);
      b.setAttribute(
        'style',
        css ||
          'border:0;background:none;padding:0 2px;cursor:pointer;color:#6b7280;font-size:13px;',
      );
      b.addEventListener('click', on);
      return b;
    }

    function drawPicked() {
      picked.innerHTML = '';
      const v = normalise(value);
      if (!v.countries.length && !v.regions.length) {
        const p = chipEl(MUTED_CHIP_CSS, [opts.allText || ALL_TEXT]);
        p.setAttribute('data-testid', 'ap-empty');
        picked.appendChild(p);
        return;
      }
      v.countries.forEach((iso) => {
        const kids = [nameOf(iso)];
        if (allowRegions)
          kids.push(
            button('regions…', 'ap-open-regions', () => openPanel(iso), null),
          );
        kids.push(button('×', 'ap-remove', () => dropCountry(iso), null));
        const chip = chipEl(
          CHIP_CSS,
          kids,
          nameOf(iso) + ', the whole country',
        );
        chip.setAttribute('data-testid', 'ap-chip');
        chip.lastChild.setAttribute('aria-label', 'Remove ' + nameOf(iso));
        picked.appendChild(chip);
      });
      const order = [];
      v.regions.forEach((r) => {
        if (order.indexOf(r.iso3) < 0) order.push(r.iso3);
      });
      order.forEach((iso) => {
        // the regions as inline text (no flex gap), so the commas sit where they belong: "Kano ×, Kaduna ×"
        const names = document.createElement('span');
        v.regions
          .filter((r) => r.iso3 === iso)
          .forEach((r, i) => {
            if (i) names.appendChild(document.createTextNode(', '));
            names.appendChild(document.createTextNode(r.name || r.id.slice(4)));
            const x = button('×', 'ap-remove-region', () =>
              toggleRegion(r, false),
            );
            x.setAttribute('aria-label', 'Remove ' + (r.name || r.id));
            names.appendChild(x);
          });
        const kids = [strong(nameOf(iso) + ':'), names];
        kids.push(button('edit', 'ap-open-regions', () => openPanel(iso)));
        const chip = chipEl(CHIP_CSS, kids);
        chip.setAttribute('data-testid', 'ap-chip');
        picked.appendChild(chip);
      });
    }

    function drawResults() {
      const hits = matchCountries(countries, search.value, 8);
      results.innerHTML = '';
      results.hidden = !hits.length;
      const v = normalise(value);
      hits.forEach((c) => {
        const row = document.createElement('div');
        row.setAttribute('data-testid', 'ap-country-option');
        row.setAttribute(
          'style',
          'display:flex;align-items:center;justify-content:space-between;gap:8px;padding:4px 8px;font-size:13px;',
        );
        const has =
          v.countries.indexOf(c.alpha3) >= 0 ||
          v.regions.some((r) => r.iso3 === c.alpha3);
        row.innerHTML =
          '<span>' +
          esc(c.name) +
          (has ? ' <small style="color:#6d28d9">(chosen)</small>' : '') +
          '</span>';
        const acts = document.createElement('span');
        acts.appendChild(
          button(
            'Whole country',
            'ap-pick-whole',
            () => {
              setWhole(c.alpha3);
              search.value = '';
              results.hidden = true;
            },
            'border:1px solid #d1d5db;border-radius:6px;background:#fff;padding:1px 8px;cursor:pointer;font-size:12px;',
          ),
        );
        if (allowRegions)
          acts.appendChild(
            button(
              'Choose regions',
              'ap-pick-regions',
              () => {
                search.value = '';
                results.hidden = true;
                openPanel(c.alpha3);
              },
              'border:1px solid #d1d5db;border-radius:6px;background:#fff;padding:1px 8px;cursor:pointer;font-size:12px;margin-left:4px;',
            ),
          );
        row.appendChild(acts);
        results.appendChild(row);
      });
    }
    search.addEventListener('input', drawResults);
    search.addEventListener('keydown', (e) => {
      if (e.key !== 'Enter') return;
      e.preventDefault();
      const first = matchCountries(countries, search.value, 1)[0];
      if (first) {
        setWhole(first.alpha3);
        search.value = '';
        results.hidden = true;
      }
    });

    let filter = null;
    function closePanel() {
      open = null;
      panel.hidden = true;
      panel.innerHTML = '';
      filter = null;
    }
    async function openPanel(iso) {
      open = iso;
      panel.hidden = false;
      filter = null;
      panel.innerHTML =
        '<p style="margin:0;font-size:13px;color:#6b7280">Loading the regions of ' +
        esc(nameOf(iso)) +
        '…</p>';
      if (!regionsByCountry[iso]) {
        try {
          const r = await fetch(
            opts.urls.regions + '?iso=' + encodeURIComponent(iso),
            { credentials: 'same-origin' },
          );
          const d = await r.json();
          if (!r.ok) throw new Error(d.error || 'failed');
          regionsByCountry[iso] = d.regions || [];
        } catch (e) {
          if (open === iso)
            panel.innerHTML =
              '<p style="margin:0;font-size:13px;color:#b91c1c">The regions of ' +
              esc(nameOf(iso)) +
              ' could not be loaded. Try again.</p>';
          return;
        }
      }
      if (open === iso) drawPanel();
    }
    function drawPanel() {
      const iso = open;
      const all = regionsByCountry[iso];
      if (!all) return;
      const q = filter ? filter.value : '';
      const keepFocus = filter && document.activeElement === filter;
      panel.innerHTML = '';
      const head = document.createElement('div');
      head.setAttribute(
        'style',
        'display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:6px;font-size:13px;',
      );
      const chosen = value.regions.filter((r) => r.iso3 === iso).length;
      head.innerHTML =
        '<b>' +
        esc(nameOf(iso)) +
        '</b><span style="color:#6b7280">' +
        (chosen
          ? chosen + ' of ' + all.length + ' regions'
          : value.countries.indexOf(iso) >= 0
            ? 'the whole country'
            : 'none chosen') +
        '</span>';
      const acts = document.createElement('span');
      acts.appendChild(
        button(
          'Whole country',
          'ap-whole',
          () => setWhole(iso),
          'border:1px solid #d1d5db;border-radius:6px;background:#fff;padding:1px 8px;cursor:pointer;font-size:12px;',
        ),
      );
      acts.appendChild(
        button(
          'Done',
          'ap-done',
          closePanel,
          'border:1px solid #d1d5db;border-radius:6px;background:#fff;padding:1px 8px;cursor:pointer;font-size:12px;margin-left:4px;',
        ),
      );
      head.appendChild(acts);
      panel.appendChild(head);
      filter = document.createElement('input');
      filter.type = 'search';
      filter.placeholder = 'Search the regions of ' + nameOf(iso) + '…';
      filter.setAttribute('data-testid', 'ap-region-search');
      filter.setAttribute('aria-label', 'Search the regions of ' + nameOf(iso));
      filter.setAttribute('style', 'width:100%;margin-bottom:4px;');
      filter.value = q;
      filter.addEventListener('input', drawPanel);
      filter.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') e.preventDefault();
      });
      panel.appendChild(filter);
      const list = document.createElement('div');
      list.setAttribute('style', 'max-height:14rem;overflow-y:auto;');
      const needle = q.trim().toLowerCase();
      all
        .filter(
          (r) => !needle || (r.name || '').toLowerCase().indexOf(needle) >= 0,
        )
        .forEach((r) => {
          const lab = document.createElement('label');
          lab.setAttribute('data-testid', 'ap-region-option');
          lab.setAttribute(
            'style',
            'display:flex;align-items:center;gap:6px;font-size:13px;padding:1px 0;',
          );
          const box = document.createElement('input');
          box.type = 'checkbox';
          box.checked = value.regions.some((x) => x.id === r.id);
          box.addEventListener('change', () => toggleRegion(r, box.checked));
          lab.appendChild(box);
          lab.appendChild(document.createTextNode(r.name));
          list.appendChild(lab);
        });
      panel.appendChild(list);
      if (keepFocus) {
        filter.focus();
        filter.setSelectionRange(q.length, q.length);
      }
    }

    drawPicked();
    return {
      value: () => normalise(value),
      set(v) {
        value = normalise(v);
        drawPicked();
        if (open) drawPanel();
      },
      openRegions: openPanel,
    };
  }

  // A picker: the list when asked for (mode: 'list'), else the map.
  function create(opts) {
    return opts && opts.mode === 'list' ? createList(opts) : createMap(opts);
  }

  // Start every map the page declares (_area_picker.html renders a
  // <script id="sap-config-<id>"> per map).
  // The maps boot started, by their config id (_area_picker.html's picker.id).
  const maps = {};
  function boot() {
    if (typeof document === 'undefined') return;
    document.querySelectorAll('script[id^="sap-config-"]').forEach((el) => {
      if (el.dataset.started) return;
      el.dataset.started = '1';
      let cfg;
      try {
        cfg = JSON.parse(el.textContent || '{}');
      } catch (e) {
        return;
      }
      const byId = (suffix) =>
        document.getElementById('sap-' + cfg.id + '-' + suffix);
      maps[cfg.id] = createMap({
        wrap: byId('wrap'),
        mapEl: byId('map'),
        listEl: byId('list'),
        toolsEl: byId('tools'),
        searchEl: byId('search'),
        treeEl: byId('tree'),
        pasteEl: byId('paste'),
        countryFirst: cfg.country_first,
        startCountries: cfg.start_countries,
        oneCountry: cfg.one_country,
        countriesEl: byId('countries'),
        headEl: byId('where'),
        nextEl: byId('next'),
        remindEl: byId('remind'),
        input: cfg.input_id ? document.getElementById(cfg.input_id) : null,
        token: cfg.token,
        csrf: cfg.csrf,
        urls: cfg.urls || null,
        initial: cfg.initial,
        limits: cfg.limits,
        country: cfg.country,
        levelLabels: cfg.level_labels,
        emptyText: cfg.empty_text,
        countries: cfg.countries,
        minLevel: cfg.min_level,
        level: cfg.level,
        layers: cfg.layers,
      });
    });
  }
  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading')
      document.addEventListener('DOMContentLoaded', boot);
    else boot();
  }

  const AreaPicker = {
    create,
    createMap,
    createList,
    boot,
    maps,
    normalise,
    fromAreas,
    chips,
    chipsText,
    renderChips,
    LIMIT: CHIPS_LIMIT,
    ALL_TEXT,
    insideAny,
    centroid,
    inGeometry,
    countryDesc,
    mapKey,
    matchCountries,
    bounds,
    layerCollection,
  };
  global.AreaPicker = AreaPicker;
  // The name the solicitations pages first knew it by: the same object.
  global.SolServiceAreaPicker = AreaPicker;
})(typeof window !== 'undefined' ? window : globalThis);
