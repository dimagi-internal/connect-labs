/* A partner's page for one microplan: the map, the comments and the answer.
   Page context comes from #pr-config (partner_review.public_plan and LinkedPlan.state).
   Every change is one POST to the page's own URL, which answers with the new state. */
(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const config = JSON.parse($('pr-config').textContent);
  const { plan, preview, reasons } = config;
  let state = config.state;
  // What the comment form is about: {kind: 'area'|'worker'|'place', ...} or null.
  let pick = null;
  let placing = false;
  // What was typed survives a re-draw of the form (another tap, a failed save).
  const draft = { reason: '', note: '' };

  const NAME_KEY = 'connect-plan-review-name';
  let myName = '';
  try {
    myName = localStorage.getItem(NAME_KEY) || '';
  } catch (e) {
    /* storage is blocked: the name is typed again */
  }

  const areas = new Map(plan.areas.map((a) => [a.id, a]));
  const workers = new Map(plan.workers.map((w) => [w.name, w]));
  const num = (n) => Number(n || 0).toLocaleString('en');
  const plural = (n, one, many) => `${num(n)} ${n === 1 ? one : many}`;
  const day = (iso) =>
    new Date(iso).toLocaleDateString('en-GB', {
      day: 'numeric',
      month: 'short',
      year: 'numeric',
    });

  // Neighbours in the list are far apart on the wheel; lightness alternates too.
  const colours = new Map(
    [...workers.keys()].map((name, i) => [
      name,
      `hsl(${Math.round((i * 137.5 + 210) % 360)}, 78%, ${
        [52, 42, 62][i % 3]
      }%)`,
    ]),
  );
  const colourOf = (name) => colours.get(name) || '#8b91a5';

  // Build elements with text, never HTML: names and notes are typed by people.
  function el(tag, props, ...children) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (k === 'on')
        Object.entries(v).forEach(([e, f]) => node.addEventListener(e, f));
      else if (k === 'style') Object.assign(node.style, v);
      else if (k in node && k !== 'list') node[k] = v;
      else node.setAttribute(k, v);
    }
    children.flat().forEach((c) => {
      if (c !== null && c !== undefined && c !== false) node.append(c);
    });
    return node;
  }
  const dot = (name) =>
    el('span', { className: 'pr-dot', style: { background: colourOf(name) } });

  // ---- map ------------------------------------------------------------------

  const STYLES = {
    satellite: 'mapbox://styles/mapbox/satellite-streets-v12',
    streets: 'mapbox://styles/mapbox/light-v11',
  };
  window.MAPBOX_TOKEN = config.mapbox_token;

  const feature = (geometry, properties, id) => ({
    type: 'Feature',
    id,
    geometry,
    properties,
  });
  const collection = (features) => ({ type: 'FeatureCollection', features });
  const drawn = plan.areas.filter((a) => a.centroid.length === 2);

  const areaShapes = collection(
    drawn.map((a, i) =>
      feature(
        a.geometry,
        {
          id: a.id,
          worker: a.worker,
          colour: a.left_out ? '#8b91a5' : colourOf(a.worker),
        },
        i,
      ),
    ),
  );
  // From far out a work area is smaller than a pixel, so it is drawn as a dot there.
  const areaDots = collection(
    areaShapes.features.map((f, i) =>
      feature(
        { type: 'Point', coordinates: drawn[i].centroid },
        f.properties,
        i,
      ),
    ),
  );

  function ringPoints(geometry) {
    const out = [];
    const walk = (c) =>
      typeof c[0] === 'number' ? out.push([c[0], c[1]]) : c.forEach(walk);
    if (geometry && geometry.coordinates) walk(geometry.coordinates);
    return out;
  }
  // Convex hull (monotone chain) around everything one worker is given.
  function hull(points) {
    const p = points.slice().sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    if (p.length < 3) return null;
    const cross = (o, a, b) =>
      (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
    const half = (list) => {
      const h = [];
      list.forEach((q) => {
        while (h.length >= 2 && cross(h[h.length - 2], h[h.length - 1], q) <= 0)
          h.pop();
        h.push(q);
      });
      h.pop();
      return h;
    };
    const ring = half(p).concat(half(p.slice().reverse()));
    return ring.length < 3 ? null : ring.concat([ring[0]]);
  }
  const territories = collection(
    [...workers.keys()].flatMap((name) => {
      const ring = hull(
        drawn
          .filter((a) => a.worker === name && !a.left_out)
          .flatMap((a) => ringPoints(a.geometry)),
      );
      return ring
        ? [
            feature(
              { type: 'Polygon', coordinates: [ring] },
              { worker: name, colour: colourOf(name) },
            ),
          ]
        : [];
    }),
  );
  const labels = collection(
    territories.features.map((f) => {
      const ring = f.geometry.coordinates[0].slice(1);
      const mean = (i) => ring.reduce((s, c) => s + c[i], 0) / ring.length;
      return feature(
        { type: 'Point', coordinates: [mean(0), mean(1)] },
        f.properties,
      );
    }),
  );
  const commentPoints = () =>
    collection(
      state.comments
        .map((c, i) => ({ c, n: i + 1 }))
        .filter(({ c }) => c.lon !== null && c.lat !== null)
        .map(({ c, n }) =>
          feature(
            { type: 'Point', coordinates: [c.lon, c.lat] },
            { n: String(n), id: c.id, answered: c.answered },
          ),
        ),
    );

  const map = ConnectMap.createMap($('pr-map'), {
    style: STYLES.satellite,
    center: drawn.length ? drawn[0].centroid : [0, 0],
    zoom: 9,
  });
  const mapWorks = ConnectMap.isAvailable(map);
  let satellite = true;

  function focusFilters() {
    const worker = pick && pick.worker;
    const area = pick && pick.kind === 'area' ? pick.target : '';
    if (!mapWorks || !map.getLayer('area-fill')) return;
    const dim = (on, off) =>
      worker ? ['case', ['==', ['get', 'worker'], worker], on, off] : on;
    map.setPaintProperty(
      'area-fill',
      'fill-opacity',
      dim(satellite ? 0.55 : 0.6, 0.22),
    );
    map.setPaintProperty('area-dot', 'circle-opacity', dim(0.95, 0.35));
    map.setPaintProperty('area-dot', 'circle-stroke-opacity', dim(1, 0.3));
    map.setPaintProperty(
      'land-fill',
      'fill-opacity',
      dim(satellite ? 0.2 : 0.12, 0.04),
    );
    map.setPaintProperty('land-line', 'line-opacity', dim(0.9, 0.25));
    map.setFilter('area-picked', ['==', ['get', 'id'], area]);
    map
      .getSource('here')
      .setData(
        collection(
          pick && pick.kind === 'place'
            ? [
                feature(
                  { type: 'Point', coordinates: [pick.lon, pick.lat] },
                  {},
                ),
              ]
            : [],
        ),
      );
  }

  function draw() {
    const add = (id, data) => map.addSource(id, { type: 'geojson', data });
    add('land', territories);
    add('areas', areaShapes);
    add('dots', areaDots);
    add('labels', labels);
    add('comments', commentPoints());
    add('here', collection([]));
    const colour = ['get', 'colour'];
    const layer = (id, type, source, paint, more) =>
      map.addLayer(Object.assign({ id, type, source, paint }, more));
    layer('land-fill', 'fill', 'land', { 'fill-color': colour });
    layer('land-line', 'line', 'land', {
      'line-color': colour,
      'line-width': 1.6,
    });
    layer(
      'area-dot',
      'circle',
      'dots',
      {
        'circle-color': colour,
        'circle-radius': ['interpolate', ['linear'], ['zoom'], 8, 1.8, 12, 3.2],
        'circle-stroke-color': '#fff',
        'circle-stroke-width': 0.6,
      },
      { maxzoom: 11.8 },
    );
    layer(
      'area-fill',
      'fill',
      'areas',
      { 'fill-color': colour },
      { minzoom: 11.8 },
    );
    layer(
      'area-line',
      'line',
      'areas',
      {
        'line-color': satellite ? '#ffffff' : colour,
        'line-width': 1,
        'line-opacity': 0.8,
      },
      { minzoom: 12.5 },
    );
    layer(
      'area-picked',
      'line',
      'areas',
      { 'line-color': '#ffd21f', 'line-width': 4 },
      { filter: ['==', ['get', 'id'], ''] },
    );
    layer(
      'worker-name',
      'symbol',
      'labels',
      {
        'text-color': '#16006d',
        'text-halo-color': '#fff',
        'text-halo-width': 1.8,
      },
      {
        layout: {
          'text-field': ['get', 'worker'],
          'text-size': 12,
          'text-font': ['DIN Pro Bold', 'Arial Unicode MS Bold'],
        },
      },
    );
    layer('comment-dot', 'circle', 'comments', {
      'circle-color': ['case', ['get', 'answered'], '#8b91a5', '#d5342a'],
      'circle-radius': 11,
      'circle-stroke-color': '#fff',
      'circle-stroke-width': 2,
    });
    layer(
      'comment-n',
      'symbol',
      'comments',
      { 'text-color': '#fff' },
      {
        layout: {
          'text-field': ['get', 'n'],
          'text-size': 12,
          'text-font': ['DIN Pro Bold', 'Arial Unicode MS Bold'],
          'text-allow-overlap': true,
          'text-ignore-placement': true,
        },
      },
    );
    layer('here-dot', 'circle', 'here', {
      'circle-color': '#ffd21f',
      'circle-radius': 9,
      'circle-stroke-color': '#16006d',
      'circle-stroke-width': 3,
    });
    focusFilters();
  }

  const calm = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  function fit(points, maxZoom) {
    if (!mapWorks || !points.length) return;
    const b = points.reduce(
      (x, c) => x.extend(c),
      new mapboxgl.LngLatBounds(points[0], points[0]),
    );
    map.fitBounds(b, {
      padding: { top: 64, bottom: 40, left: 40, right: 40 },
      maxZoom: maxZoom || 15.5,
      duration: calm ? 0 : 700,
    });
  }
  const pointsOf = (list) => list.flatMap((a) => ringPoints(a.geometry));
  const whole = () => fit(pointsOf(drawn.filter((a) => !a.left_out)));

  if (mapWorks) {
    map.addControl(
      new mapboxgl.NavigationControl({ showCompass: false }),
      'top-right',
    );
    // Runs for the first style and again whenever the background is switched.
    map.on('style.load', draw);
    map.jumpTo(
      map.cameraForBounds(
        pointsOf(drawn.filter((a) => !a.left_out)).reduce(
          (b, c) => b.extend(c),
          new mapboxgl.LngLatBounds(),
        ),
        { padding: { top: 64, bottom: 40, left: 40, right: 40 } },
      ) || {},
    );
    // A finger is wider than a work area: look a little around the tap.
    const near = (point, layers) => {
      const r = 6;
      const box = [
        [point.x - r, point.y - r],
        [point.x + r, point.y + r],
      ];
      return map.queryRenderedFeatures(box, {
        layers: layers.filter((l) => map.getLayer(l)),
      })[0];
    };
    map.on('click', (e) => {
      if (placing) {
        setPlacing(false);
        select({ kind: 'place', lon: e.lngLat.lng, lat: e.lngLat.lat });
        return;
      }
      const note = near(e.point, ['comment-dot']);
      if (note) {
        showComment(
          state.comments.find((c) => c.id === note.properties.id),
          true,
        );
        return;
      }
      const area = near(e.point, ['area-dot', 'area-fill']);
      if (area) {
        selectArea(area.properties.id);
        return;
      }
      const land = near(e.point, ['land-fill']);
      if (land) selectWorker(land.properties.worker);
      else select(null);
    });
    map.on('mousemove', (e) => {
      const over =
        !placing &&
        near(e.point, ['comment-dot', 'area-dot', 'area-fill', 'land-fill']);
      map.getCanvas().style.cursor = placing
        ? 'crosshair'
        : over
          ? 'pointer'
          : '';
    });
  }

  document.querySelectorAll('.pr-seg button').forEach((b) =>
    b.addEventListener('click', () => {
      document
        .querySelectorAll('.pr-seg button')
        .forEach((o) => o.classList.toggle('is-on', o === b));
      satellite = b.dataset.style === 'satellite';
      map.setStyle(STYLES[b.dataset.style]);
    }),
  );
  $('pr-whole').addEventListener('click', () => {
    select(null);
    whole();
  });

  function setPlacing(on) {
    placing = on;
    const note = $('pr-map-note');
    note.hidden = !on;
    note.textContent = 'Tap the place where families are missing';
    if (on && window.innerWidth <= 860)
      window.scrollTo({ top: 0, behavior: calm ? 'auto' : 'smooth' });
  }

  // ---- picking a place ---------------------------------------------------------

  function selectArea(id) {
    const a = areas.get(id);
    if (a) select({ kind: 'area', target: id, worker: a.worker });
  }
  function selectWorker(name) {
    if (workers.has(name))
      select({ kind: 'worker', target: name, worker: name });
  }
  function select(next) {
    pick = next;
    if (next && next.kind === 'place' && !draft.reason)
      draft.reason = 'families_missing';
    renderPick();
    renderWorkers();
    focusFilters();
  }

  function keepDraft() {
    const note = $('pr-note');
    if (note) draft.note = note.value;
    const name = $('pr-name');
    if (name) rememberName(name.value);
  }
  function rememberName(value) {
    myName = value.trim();
    try {
      localStorage.setItem(NAME_KEY, myName);
    } catch (e) {
      /* see above */
    }
  }

  function describePick() {
    if (pick.kind === 'place') return ['A place outside the plan', ''];
    if (pick.kind === 'worker') {
      const w = workers.get(pick.target);
      const parts = [
        plural(w.work_areas, 'work area', 'work areas'),
        plural(w.settlements, 'settlement', 'settlements'),
        plural(w.visits, 'visit', 'visits'),
      ];
      let more = '';
      if (w.visits_per_day !== null && w.visits_per_day !== undefined)
        more = ` About ${w.visits_per_day} visits a day.`;
      if (w.walk_km_per_day)
        more += ` Walking on a full day: about ${w.walk_km_per_day}\u00a0km.`;
      return [`All of ${w.name}’s area`, `${parts.join(', ')}.${more}`];
    }
    const a = areas.get(pick.target);
    return [
      a.left_out ? 'Left out of the plan' : 'One work area',
      `${plural(a.buildings, 'building', 'buildings')}, ${plural(
        a.visits,
        'visit',
        'visits',
      )}.${a.worker && !a.left_out ? ` Worker ${a.worker.replace(/^Worker /, '')}.` : ''}`,
    ];
  }

  function renderPick() {
    keepDraft();
    const box = $('pr-pick');
    box.replaceChildren();
    if (!pick) {
      if (!state.open) {
        box.hidden = true;
        return;
      }
      box.hidden = false;
      box.append(
        el('h2', {}, 'Something wrong with a place?'),
        el('p', {}, 'Tap it on the map, then say what is wrong.'),
        el(
          'button',
          {
            type: 'button',
            className: 'pr-btn',
            on: { click: () => setPlacing(true) },
          },
          'Families missing? Mark the spot',
        ),
      );
      return;
    }
    box.hidden = false;
    const [title, text] = describePick();
    box.append(
      el(
        'div',
        { className: 'pr-card-top' },
        pick.worker && dot(pick.worker),
        el('h2', {}, title),
        el(
          'button',
          {
            type: 'button',
            className: 'pr-x',
            on: { click: () => select(null) },
          },
          'Close',
        ),
      ),
    );
    if (text) box.append(el('p', {}, text));
    if (pick.kind !== 'place' && pick.worker) {
      const from = pick.kind === 'area' ? pick.target : pick.area;
      if (from) {
        const tab = (label, on, go) =>
          el(
            'button',
            { type: 'button', className: on ? 'is-on' : '', on: { click: go } },
            label,
          );
        box.append(
          el(
            'div',
            { className: 'pr-scope' },
            tab('This work area', pick.kind === 'area', () => selectArea(from)),
            tab(`All of ${pick.worker}’s area`, pick.kind === 'worker', () =>
              select({
                kind: 'worker',
                target: pick.worker,
                worker: pick.worker,
                area: from,
              }),
            ),
          ),
        );
      }
    }
    if (!state.open) return;
    const send = el(
      'button',
      { type: 'submit', className: 'pr-btn pr-btn-main' },
      'Add comment',
    );
    const error = el('p', { className: 'pr-error', role: 'alert' });
    box.append(
      el(
        'form',
        {
          on: {
            submit: async (e) => {
              e.preventDefault();
              keepDraft();
              error.textContent = '';
              send.disabled = true;
              const problem = await post({
                action: 'comment',
                kind: pick.kind,
                target: pick.target,
                lon: pick.lon,
                lat: pick.lat,
                reason: draft.reason,
                note: draft.note,
                name: myName,
              });
              send.disabled = false;
              if (problem) {
                error.textContent = problem;
                return;
              }
              draft.reason = '';
              draft.note = '';
              if ($('pr-note')) $('pr-note').value = '';
              select(null);
            },
          },
        },
        el(
          'fieldset',
          { className: 'pr-reasons' },
          el('legend', {}, 'What is wrong here?'),
          reasons.map((r) =>
            el(
              'label',
              {},
              el('input', {
                type: 'radio',
                name: 'reason',
                value: r.key,
                checked: draft.reason === r.key,
                on: { change: () => (draft.reason = r.key) },
              }),
              el('span', {}, r.label),
            ),
          ),
        ),
        el(
          'label',
          { className: 'pr-field' },
          'More detail (if it helps)',
          el('textarea', {
            id: 'pr-note',
            rows: 2,
            maxLength: 1000,
            value: draft.note,
          }),
        ),
        el(
          'label',
          { className: 'pr-field' },
          'Your name',
          el('input', {
            id: 'pr-name',
            type: 'text',
            maxLength: 120,
            autocomplete: 'name',
            value: myName,
          }),
        ),
        error,
        send,
      ),
    );
    box.scrollIntoView({
      block: 'nearest',
      behavior: calm ? 'auto' : 'smooth',
    });
  }

  // ---- the rest of the panel ----------------------------------------------------

  function middle(field) {
    const v = plan.workers
      .map((w) => w[field])
      .filter((x) => typeof x === 'number')
      .sort((a, b) => a - b);
    return v.length ? v[Math.floor(v.length / 2)] : null;
  }

  function renderHead() {
    const t = plan.totals;
    const figure = (n, label) =>
      el('div', {}, el('dt', {}, label), el('dd', {}, num(n)));
    $('pr-figures').replaceChildren(
      ...(workers.size ? [figure(workers.size, 'workers')] : []),
      figure(t.visits, 'visits'),
      figure(t.settlements, 'settlements'),
      figure(t.work_areas, 'work areas'),
    );
    const visits = middle('visits_per_day');
    const walk = middle('walk_km_per_day');
    $('pr-typical').textContent =
      visits === null
        ? ''
        : `Each worker: about ${Math.round(visits)} visits a day for ${
            plan.campaign_days
          } working days${
            walk ? `, and about ${walk}\u00a0km of walking on a full day` : ''
          }.`;
    $('pr-lead').textContent = workers.size
      ? 'Each colour is one worker’s area. Does it look right?'
      : 'Do these work areas look right to you?';
  }

  function renderWorkers() {
    const box = $('pr-workers');
    box.hidden = !workers.size;
    box.querySelector('summary').textContent = `Workers (${workers.size})`;
    box.querySelector('div').replaceChildren(
      ...plan.workers.map((w) =>
        el(
          'button',
          {
            type: 'button',
            className: pick && pick.worker === w.name ? 'is-on' : '',
            on: {
              click: () => {
                selectWorker(w.name);
                fit(
                  pointsOf(
                    drawn.filter((a) => a.worker === w.name && !a.left_out),
                  ),
                );
              },
            },
          },
          dot(w.name),
          w.name,
        ),
      ),
    );
  }

  function whereText(c) {
    if (c.kind === 'place') return 'A place outside the plan';
    if (c.kind === 'worker') return `All of ${c.target}’s area`;
    const a = areas.get(c.target);
    if (!a) return 'A work area no longer in the plan';
    return a.worker ? `A work area of ${a.worker}` : 'A work area';
  }

  function showComment(c, fromMap) {
    if (!c) return;
    const row = document.querySelector(`#pr-list li[data-id="${c.id}"]`);
    if (row && fromMap) row.scrollIntoView({ block: 'center' });
    if (fromMap) return;
    if (c.kind === 'worker')
      fit(pointsOf(drawn.filter((a) => a.worker === c.target)));
    else if (mapWorks && c.lon !== null)
      map.easeTo({
        center: [c.lon, c.lat],
        zoom: Math.max(map.getZoom(), 14),
        duration: calm ? 0 : 700,
      });
    if (window.innerWidth <= 860)
      window.scrollTo({ top: 0, behavior: calm ? 'auto' : 'smooth' });
  }

  function renderComments() {
    const list = state.comments;
    $('pr-count').textContent = list.length ? `(${list.length})` : '';
    $('pr-list').replaceChildren(
      ...(list.length
        ? list
            .map((c, i) =>
              el(
                'li',
                {
                  className: c.answered ? 'is-answered' : '',
                  'data-id': String(c.id),
                },
                el(
                  'button',
                  {
                    type: 'button',
                    className: 'pr-c-go',
                    on: { click: () => showComment(c) },
                  },
                  el('span', { className: 'pr-c-n' }, String(i + 1)),
                  el(
                    'span',
                    {},
                    el('b', {}, c.reason_label),
                    ` · ${whereText(c)}`,
                  ),
                ),
                c.note && el('p', { className: 'pr-c-body' }, c.note),
                el(
                  'p',
                  { className: 'pr-c-meta' },
                  `${c.name}, ${day(c.at)}`,
                  state.open &&
                    !preview &&
                    !c.answered &&
                    el(
                      'button',
                      {
                        type: 'button',
                        className: 'pr-x',
                        on: {
                          click: async (e) => {
                            e.target.disabled = true;
                            const problem = await post({
                              action: 'withdraw',
                              id: c.id,
                            });
                            if (problem) e.target.replaceWith(` ${problem}`);
                          },
                        },
                      },
                      'Remove',
                    ),
                ),
              ),
            )
            .reverse()
        : [el('li', { className: 'pr-empty' }, 'None yet.')]),
    );
    const source = mapWorks && map.getSource('comments');
    if (source) source.setData(commentPoints());
  }

  function renderAnswer() {
    const box = $('pr-banner');
    box.replaceChildren();
    const d = state.decision;
    $('pr-actions').hidden = !state.open;
    if (d) {
      const approved = d.decision === 'approve';
      const again = state.open && !approved;
      box.append(
        el(
          'div',
          { className: `pr-banner${approved ? '' : ' is-changes'}` },
          el(
            'b',
            {},
            approved
              ? `Approved by ${d.name}, ${day(d.at)}`
              : `${d.name} asked for changes, ${day(d.at)}`,
          ),
          d.note && el('p', {}, `“${d.note}”`),
          el(
            'p',
            {},
            approved
              ? 'Thank you. There is nothing more to do here.'
              : again
                ? 'The plan has been sent back to you. Please check it again.'
                : 'The planning team has your comments. This link will show the plan again when it is ready.',
          ),
        ),
      );
    } else if (!state.open) {
      box.append(
        el(
          'div',
          { className: 'pr-banner is-closed' },
          'This plan is not open for comments at the moment.',
        ),
      );
    }
  }

  function render() {
    renderAnswer();
    renderPick();
    renderWorkers();
    renderComments();
  }

  // ---- saving -------------------------------------------------------------------

  // Returns null when saved, else a sentence to show.
  async function post(body) {
    if (preview) return 'This is a preview, so nothing is saved.';
    try {
      const r = await fetch(window.location.pathname, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRFToken': $('pr-csrf').value,
        },
        body: JSON.stringify(body),
      });
      const type = r.headers.get('content-type') || '';
      if (!type.includes('json'))
        return r.status === 404 || r.status === 429
          ? 'This link can no longer be used. Ask whoever sent it for a new one.'
          : 'That could not be saved. Open the page again and retry.';
      const data = await r.json();
      if (data.status !== 'ok')
        return data.detail || 'That could not be saved. Try again.';
      state = data.state;
      render();
      return null;
    } catch (e) {
      return 'No connection. Your comment is still here: try again.';
    }
  }

  const dialog = $('pr-dialog');
  let answering = null;
  function ask(decision) {
    keepDraft();
    answering = decision;
    const waiting = state.comments.filter((c) => !c.answered).length;
    const comments = `${plural(waiting, 'comment goes', 'comments go')} with it.`;
    const approve = decision === 'approve';
    $('pr-dialog-title').textContent = approve
      ? 'Approve this plan?'
      : 'Ask for changes?';
    $('pr-dialog-text').textContent = approve
      ? `You are saying it can be used as it is.${
          waiting ? ` Your ${comments}` : ''
        }`
      : waiting
        ? `The plan goes back to the planning team. Your ${comments}`
        : 'The plan goes back to the planning team. Say what should change.';
    $('pr-dialog-note-label').textContent =
      approve || waiting ? 'Anything to add?' : 'What should change?';
    $('pr-dialog-send').textContent = approve ? 'Approve' : 'Send';
    $('pr-dialog-name').value = myName;
    $('pr-dialog-error').textContent = '';
    dialog.showModal();
  }
  $('pr-approve').addEventListener('click', () => ask('approve'));
  $('pr-changes').addEventListener('click', () => ask('changes'));
  $('pr-dialog-cancel').addEventListener('click', () => dialog.close());
  $('pr-dialog-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    rememberName($('pr-dialog-name').value);
    if ($('pr-name')) $('pr-name').value = myName;
    const send = $('pr-dialog-send');
    send.disabled = true;
    const problem = await post({
      action: 'decide',
      decision: answering,
      name: myName,
      note: $('pr-dialog-note').value,
      revision: plan.revision,
    });
    send.disabled = false;
    if (problem) {
      $('pr-dialog-error').textContent = problem;
      return;
    }
    $('pr-dialog-note').value = '';
    dialog.close();
    document.querySelector('.pr-scroll').scrollTop = 0;
  });

  $('pr-workers').open = workers.size > 0 && workers.size <= 8;
  renderHead();
  render();
})();
