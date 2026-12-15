// @vitest-environment happy-dom
// The map picker's search, checklist and pasted list (area_finder.js), driven through the picker
// (area_picker.js) with no map, so what is added is what the page's form would save.
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

['area_finder.js', 'area_picker.js'].forEach((name) =>
  // eslint-disable-next-line no-eval
  (0, eval)(
    readFileSync(join(process.cwd(), 'connect_labs/static/labs', name), 'utf8'),
  ),
);
const F = window.AreaFinder;

const area = (key, name, level, extra) => ({
  key,
  name,
  level,
  source: 'labs',
  country: 'UGA',
  region: key,
  parent_name: '',
  ref: { boundary_id: key },
  ...extra,
});
const tree = () => ({
  country: area('country:UGA', 'Uganda', 0),
  regions: [
    {
      ...area('w', 'Western', 1),
      children: [area('mb', 'Mbarara', 2), area('kb', 'Kabale', 2)],
    },
    { ...area('e', 'Eastern', 1), children: [area('ml', 'Mbale', 2)] },
  ],
  loose: [area('x', 'Lake', 2)],
});
const holding = (...keys) => {
  const set = new Set(keys);
  return (key) => set.has(key);
};
const keys = (areas) => areas.map((a) => a.key);

describe('ticking regions and districts', () => {
  const t = tree();
  const [west, east] = t.regions;
  const [mbarara, kabale] = west.children;

  it('shows a region as whole, partly or not ticked', () => {
    expect(F.state(t, west, holding())).toBe('none');
    expect(F.state(t, west, holding('mb'))).toBe('some');
    expect(F.state(t, west, holding('mb', 'kb'))).toBe('all');
    expect(F.state(t, west, holding('w'))).toBe('all');
    expect(F.state(t, kabale, holding('w'))).toBe('all');
    expect(F.state(t, t.country, holding('mb'))).toBe('some');
    expect(F.state(t, east, holding('country:UGA'))).toBe('all');
  });

  it('a whole region replaces the districts ticked in it', () => {
    const c = F.toggle(t, west, holding('mb', 'ml'));
    expect(keys(c.add)).toEqual(['w']);
    expect(c.remove).toEqual(['mb']);
    expect(c.add[0].children).toBeUndefined();
  });

  it('unticking one district of a whole region keeps the others', () => {
    const c = F.toggle(t, mbarara, holding('w'));
    expect(keys(c.add)).toEqual(['kb']);
    expect(c.remove).toEqual(['w']);
  });

  it('unticking one district of a whole country keeps everything else', () => {
    const c = F.toggle(t, mbarara, holding('country:UGA'));
    expect(keys(c.add).sort()).toEqual(['e', 'kb', 'x']);
    expect(c.remove).toEqual(['country:UGA']);
  });

  it('unticking a region whose districts were ticked one by one clears them', () => {
    const c = F.toggle(t, west, holding('mb', 'kb'));
    expect(c).toEqual({ add: [], remove: ['mb', 'kb'] });
  });

  it('a limited call lists only what is inside its limits', () => {
    const within = F.withinLimits(t, [
      { country: 'UGA', level: 2, name: 'Kabale', key: 'kb' },
    ]);
    expect(within.regions.map((r) => r.name)).toEqual(['Western']);
    expect(within.regions[0].children.map((c) => c.name)).toEqual(['Kabale']);
    expect(within.regions[0].closed && within.country.closed).toBe(true);
    // A ward is not in the tree: everything stays and the server decides.
    const ward = [{ country: 'UGA', level: 3, name: 'Ward', key: 'q' }];
    expect(F.withinLimits(t, ward).regions).toHaveLength(2);
  });
});

// ---- on the page ------------------------------------------------------------
const flush = async () => {
  for (let i = 0; i < 6; i++) await new Promise((r) => setTimeout(r, 0));
};
const q = (id) => document.querySelector('[data-testid="' + id + '"]');
const qa = (id) =>
  Array.from(document.querySelectorAll('[data-testid="' + id + '"]'));
const saved = () =>
  JSON.parse(document.getElementById('input').value).map((a) => a.name);
let answers;
let asked;

function page(opts) {
  document.body.innerHTML =
    '<div id="search"></div><div id="tree"></div><div id="tools"></div><div id="paste"></div>' +
    '<div id="list"></div><input type="hidden" id="input">';
  const byId = (id) => document.getElementById(id);
  return window.AreaPicker.create({
    searchEl: byId('search'),
    treeEl: byId('tree'),
    toolsEl: byId('tools'),
    pasteEl: byId('paste'),
    listEl: byId('list'),
    input: byId('input'),
    urls: {
      places: '/places/',
      tree: '/tree/',
      match: '/match/',
      geometry: '/geometry/',
      levels: '/levels/',
    },
    countries: [
      { alpha3: 'NGA', name: 'Nigeria' },
      { alpha3: 'UGA', name: 'Uganda' },
    ],
    ...opts,
  });
}
async function choose(country) {
  const select = q('sap-tree-country');
  select.value = country;
  select.dispatchEvent(new Event('change'));
  await flush();
}
const box = (name) =>
  Array.from(q('sap-tree').querySelectorAll('label')).find(
    (l) => l.textContent === name,
  ).firstChild;
async function typed(text) {
  q('sap-search').value = text;
  q('sap-search').dispatchEvent(new Event('input'));
  await new Promise((r) => setTimeout(r, 300));
  await flush();
}

beforeEach(() => {
  asked = [];
  answers = {
    '/tree/': { status: 'ok', ...tree() },
    '/geometry/': { status: 'ok', geometry: null },
    '/levels/': { status: 'ok', levels: [1, 2] },
  };
  globalThis.fetch = vi.fn(async (url, init) => {
    asked.push([url, init && init.body]);
    const body = answers[url.split('?')[0]];
    return { ok: !body.detail, json: async () => body };
  });
});

describe('the checklist', () => {
  it('ticks a region, then all but one of its districts', async () => {
    page();
    await choose('UGA');
    box('Western').click();
    expect(saved()).toEqual(['Western']);
    const opener = Array.from(q('sap-tree').querySelectorAll('button'))[0];
    expect(opener.getAttribute('aria-label')).toBe('Show districts in Western');
    opener.click();
    expect(box('Kabale').checked).toBe(true);
    box('Mbarara').click();
    expect(saved()).toEqual(['Kabale']);
    expect(box('Western').indeterminate).toBe(true);
    expect(q('sap-count').textContent).toBe('1 place added');
  });

  it('follows a place removed from the list underneath', async () => {
    page();
    await choose('UGA');
    box('Eastern').click();
    document.querySelector('[aria-label="Remove Eastern"]').click();
    expect(box('Eastern').checked).toBe(false);
    expect(saved()).toEqual([]);
  });

  it('opens on the country of the places already saved, by the map’s own key', async () => {
    page({
      initial: [
        {
          name: 'Mbarara',
          level: 2,
          source: 'overture',
          country: 'UGA',
          region: 'UG-W',
          key: 'overture:UG-W:Mbarara',
          ref: { subtype: 'county' },
        },
      ],
    });
    await flush();
    expect(q('sap-tree-country').value).toBe('UGA');
    const [kept] = JSON.parse(document.getElementById('input').value);
    expect(kept.ref.boundary_id).toBe('county:UG-W:Mbarara');
  });

  it('says so when the list cannot be loaded, and tries again', async () => {
    answers['/tree/'] = { status: 'error', detail: 'It failed to load.' };
    page();
    await choose('UGA');
    expect(q('sap-tree').textContent).toContain('It failed to load.');
    answers['/tree/'] = { status: 'ok', ...tree() };
    q('sap-tree').querySelector('button').click();
    await flush();
    expect(q('sap-tree').textContent).toContain('Western');
  });
});

describe('the search', () => {
  it('shows where each place is and other names for it, and adds it', async () => {
    page();
    answers['/places/'] = {
      status: 'ok',
      places: [
        area('mai', 'Maiduguri', 2, {
          country: 'NGA',
          path: 'Nigeria › Borno',
          also: 'MMC',
        }),
      ],
    };
    await typed('mmc');
    const [row] = qa('sap-search-result');
    expect(row.textContent).toContain('Nigeria › Borno · also called MMC');
    row.click();
    expect(saved()).toEqual(['Maiduguri']);
    expect(q('sap-search-results').hidden).toBe(true);
    const stored = JSON.parse(document.getElementById('input').value)[0];
    expect(Object.keys(stored)).not.toContain('path');
  });

  it('adds every place a local name stands for', async () => {
    page();
    answers['/places/'] = {
      status: 'ok',
      places: [
        {
          group: true,
          key: 'group:UGA:x',
          name: 'West Nile',
          country: 'UGA',
          path: 'Uganda',
          places: [area('a', 'Arua', 2), area('y', 'Yumbe', 2)],
        },
      ],
    };
    await typed('west nile');
    expect(qa('sap-search-result')[0].textContent).toContain('2 places');
    qa('sap-search-result')[0].click();
    expect(saved()).toEqual(['Arua', 'Yumbe']);
  });

  it('says when nothing has the name', async () => {
    page();
    answers['/places/'] = { status: 'ok', places: [] };
    await typed('zzzz');
    expect(q('sap-search-results').textContent).toContain('No place found');
  });
});

describe('a pasted list', () => {
  const item = (text, status, places, ticked, note) => ({
    text,
    status,
    places,
    ticked,
    note: note || '',
    group: '',
  });

  async function paste(items, extra) {
    answers['/match/'] = {
      status: 'ok',
      items,
      needs_country: false,
      ...extra,
    };
    q('sap-paste').querySelector('textarea').value = 'a list';
    q('sap-paste').querySelector('button').click();
    await flush();
  }
  const add = () =>
    Array.from(q('sap-paste').querySelectorAll('button'))
      .find((b) => b.textContent === 'Add ticked places')
      .click();

  it('adds only what is ticked, and names what it could not find', async () => {
    page();
    await paste([
      item('Uganda', 'match', [area('country:UGA', 'Uganda', 0)], false),
      item('Mbarara', 'match', [area('mb', 'Mbarara', 2)], true),
      item(
        'Bale',
        'close',
        [area('ml', 'Mbale', 2)],
        false,
        'Did you mean this?',
      ),
      item('selected LGAs', 'none', [], false),
    ]);
    expect(saved()).toEqual([]); // nothing is added before the person says so
    expect(q('sap-paste-ask').textContent).toContain(
      '“Bale”: Did you mean this?',
    );
    const missing =
      '“selected LGAs” didn’t match a place. Search for it, or leave it out.';
    expect(q('sap-paste-unmatched').textContent).toBe(missing);
    add();
    expect(saved()).toEqual(['Mbarara']);
    expect(q('sap-paste-found').textContent).toContain('Added 1 place.');
    expect(q('sap-paste-unmatched').textContent).toBe(missing);
  });

  it('asks which country when the list does not say', async () => {
    page();
    await paste([item('Tamale', 'none', [], false)], { needs_country: true });
    expect(q('sap-paste-found').textContent).toContain(
      'Which country is this?',
    );
  });
});

describe('a call limited to some areas', () => {
  it('refuses a place outside them once its outline is known', async () => {
    const square = (x) => ({
      type: 'Polygon',
      coordinates: [
        [
          [x, 0],
          [x + 1, 0],
          [x + 1, 1],
          [x, 1],
          [x, 0],
        ],
      ],
    });
    answers['/geometry/'] = { status: 'ok', geometry: square(50) };
    page({
      minLevel: 1,
      limits: [area('far', 'Somewhere a ward is', 3, { geometry: square(0) })],
    });
    await flush();
    box('Western').click();
    expect(saved()).toEqual(['Western']);
    await flush();
    expect(saved()).toEqual([]);
    expect(document.getElementById('list').textContent).toContain(
      'Western is outside the areas this call covers',
    );
  });
});

// The map and its boundary layer, stood in for: what they are told, and what a click tells the picker.
describe('with the map', () => {
  it('a place ticked in the list is known to the map, and one clicked on the map is ticked', async () => {
    const layer = {
      restored: [],
      removed: [],
      restore: (items) =>
        layer.restored.push(...items.map((i) => i.boundary_id)),
      removeArea: (key) => layer.removed.push(key),
      enable() {},
      disable() {},
      refresh() {},
      isOn: () => true,
    };
    let hooks;
    window.MicroplansAdminBoundaries = {
      register: (opts) => {
        hooks = opts;
        return layer;
      },
    };
    window.MicroplansMapPanel = { create: () => ({}) };
    const drawn = {};
    class FakeMap {
      on(event, a) {
        if (event === 'load') this.load = a;
      }
      once() {}
      addControl() {}
      resize() {}
      addSource(id) {
        drawn[id] = null;
      }
      getSource(id) {
        return id in drawn
          ? { setData: (d) => (drawn[id] = d.features.length) }
          : undefined;
      }
      addLayer() {}
      getLayer() {}
      getZoom() {
        return 5;
      }
      fitBounds(box) {
        this.framed = box;
      }
    }
    window.mapboxgl = { Map: FakeMap, NavigationControl: class {} };
    globalThis.mapboxgl = window.mapboxgl;
    answers['/geometry/'] = {
      status: 'ok',
      geometry: {
        type: 'Polygon',
        coordinates: [
          [
            [1, 2],
            [3, 2],
            [3, 4],
            [1, 4],
            [1, 2],
          ],
        ],
      },
    };
    try {
      const picker = page({ mapEl: document.createElement('div'), token: 't' });
      picker.map().load();
      await choose('UGA');
      box('Western').click();
      expect(layer.restored).toEqual(['w']);
      await flush();
      expect(drawn['sap-picked']).toBe(1); // drawn once its outline came

      hooks.onAreaAdd(
        'ml',
        { type: 'Polygon', coordinates: [] },
        area('ml', 'Mbale', 2),
      );
      expect(saved()).toEqual(['Western', 'Mbale']);
      expect(box('Eastern').checked).toBe(true); // its only district
      hooks.onAreaRemove('ml');
      expect(box('Eastern').checked).toBe(false);

      box('Western').click();
      expect(layer.removed).toEqual(['w']);
      expect(saved()).toEqual([]);
      expect(hooks.getLevel()).toBe(1); // choosing a country outlines its regions
    } finally {
      delete window.mapboxgl;
      delete globalThis.mapboxgl;
      delete window.MicroplansAdminBoundaries;
      delete window.MicroplansMapPanel;
    }
  });
});
