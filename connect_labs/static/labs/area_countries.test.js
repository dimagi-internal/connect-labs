// @vitest-environment happy-dom
// Which countries first, then where in each (area_countries.js), driven through the picker
// (area_picker.js) with no map, so what is added is what the page's form would save.
import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

['area_countries.js', 'area_finder.js', 'area_picker.js'].forEach((name) =>
  // eslint-disable-next-line no-eval
  (0, eval)(
    readFileSync(join(process.cwd(), 'connect_labs/static/labs', name), 'utf8'),
  ),
);

const COUNTRIES = [
  { alpha3: 'CAN', alpha2: 'CA', name: 'Canada' },
  { alpha3: 'COD', alpha2: 'CD', name: 'DR Congo', also: ['drc'] },
  { alpha3: 'NER', alpha2: 'NE', name: 'Niger' },
  { alpha3: 'NGA', alpha2: 'NG', name: 'Nigeria' },
  { alpha3: 'TTO', alpha2: 'TT', name: 'Trinidad and Tobago' },
  { alpha3: 'UGA', alpha2: 'UG', name: 'Uganda' },
];

describe('reading the countries typed', () => {
  const named = (text) =>
    window.AreaCountries.read(text, COUNTRIES).map((p) =>
      p.country ? p.country.alpha3 : p.near.map((c) => c.alpha3 + '?').join(),
    );
  it.each([
    ['Nigeria, Uganda', ['NGA', 'UGA']],
    ['nigeria and uganda', ['NGA', 'UGA']],
    ['Nigeria & DRC; Niger', ['NGA', 'COD', 'NER']],
    ['Nigeria Uganda', ['NGA', 'UGA']],
    ['Trinidad and Tobago', ['TTO']],
    ['Trinidad and Tobago and Uganda', ['TTO', 'UGA']],
    ['Nigeria, ug', ['NGA', 'UGA?']],
    ['Ugnada', ['UGA?']],
    ['Nigera', ['NER?,NGA?']],
    ['Kano', ['']],
  ])('%s', (text, expected) => expect(named(text)).toEqual(expected));

  it.each([
    // text, the country open, [what each piece is, the country it is looked for in]
    ['western Uganda', '', ['@UGA', 'UGA']],
    ['Western Region Uganda', '', ['@UGA', 'UGA']],
    ['Uganda western', '', ['UGA', '@UGA']],
    ['Uganda Kano', '', ['UGA', '@UGA']],
    ['Uganda and western Nigeria', '', ['UGA', '@NGA', 'NGA']],
    ['western and northern Uganda', '', ['@UGA', '@UGA', 'UGA']],
    ['Nigeria Ug', '', ['NGA', 'UGA?@NGA']],
    ['Nigeria western s', '', ['NGA', 'ESH?@NGA']],
    ['western', '', ['ESH?']],
    ['western', 'UGA', ['@UGA']],
    ['western s', 'UGA', ['ESH?']],
    ['Nigeria, western', 'UGA', ['NGA', 'ESH?']],
  ])('%s, with %s open, says where to look', (text, here, expected) => {
    const all = COUNTRIES.concat({ alpha3: 'ESH', name: 'Western Sahara' });
    const open = all.find((c) => c.alpha3 === here);
    const got = window.AreaCountries.read(text, all, open).map((p) =>
      p.country
        ? p.country.alpha3
        : p.near.map((c) => c.alpha3 + '?').join() +
          (p.within ? '@' + p.within.alpha3 : ''),
    );
    expect(got).toEqual(expected);
  });

  it('looks at no more words together than the longest name has', () => {
    const asked = vi.spyOn(String.prototype, 'normalize');
    named(Array(200).fill('zzz').join(' '));
    const times = asked.mock.calls.length;
    asked.mockRestore();
    expect(times).toBeLessThan(1000); // 200 words, up to 3 together
  });
});

const area = (key, name, level, country) => ({
  key,
  name,
  level,
  source: 'labs',
  country,
  region: key,
  parent_name: '',
  ref: { boundary_id: key },
});
const TREES = {
  UGA: {
    country: area('country:UGA', 'Uganda', 0, 'UGA'),
    regions: [
      { ...area('w', 'Western', 1, 'UGA'), children: [] },
      { ...area('e', 'Eastern', 1, 'UGA'), children: [] },
    ],
    loose: [],
  },
  NGA: {
    country: area('country:NGA', 'Nigeria', 0, 'NGA'),
    regions: [{ ...area('kn', 'Kano', 1, 'NGA'), children: [] }],
    loose: [],
  },
};

const flush = async () => {
  for (let i = 0; i < 6; i++) await new Promise((r) => setTimeout(r, 0));
};
const byId = (id) => document.getElementById(id);
const q = (id) => document.querySelector('[data-testid="' + id + '"]');
const qa = (id) =>
  Array.from(document.querySelectorAll('[data-testid="' + id + '"]'));
const saved = () =>
  JSON.parse(byId('input').value).map(
    (a) => a.name + (a.no_detail ? ' (no places)' : ''),
  );
const chips = () =>
  Array.from(q('sap-countries').querySelectorAll('[data-iso]')).map(
    (b) => b.textContent,
  );
const chip = (iso) => q('sap-countries').querySelector(`[data-iso="${iso}"]`);
const box = (name) =>
  Array.from(q('sap-tree').querySelectorAll('label')).find(
    (l) => l.textContent === name,
  ).firstChild;
const offers = () => qa('sap-country-result').map((b) => b.textContent);
let answers;
let sent;

async function type(text, wait) {
  const input = q('sap-country-box');
  input.value = text;
  input.dispatchEvent(new Event('input'));
  if (wait) await new Promise((r) => setTimeout(r, 300));
  await flush();
}
async function press(button) {
  button.click();
  await flush();
}
async function page(opts) {
  document.body.innerHTML =
    '<form id="form"><div id="countries"></div><h3 id="where"></h3><div id="search"></div>' +
    '<div id="tree"></div><div id="paste"></div><div id="tools"></div><div id="next"></div>' +
    '<div id="list"></div><div id="remind"></div><input type="hidden" id="input">' +
    '<button id="draft" type="submit" formnovalidate></button><button id="send" type="submit"></button></form>';
  byId('form').addEventListener('submit', (e) => {
    e.preventDefault();
    sent += 1;
  });
  const picker = window.AreaPicker.create({
    countryFirst: true,
    countriesEl: byId('countries'),
    headEl: byId('where'),
    nextEl: byId('next'),
    remindEl: byId('remind'),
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
    countries: COUNTRIES,
    ...opts,
  });
  await flush();
  return picker;
}
const submit = (by) =>
  byId('form').dispatchEvent(
    Object.assign(new Event('submit', { cancelable: true }), {
      submitter: {
        formNoValidate: by === 'draft',
      },
    }),
  );

beforeEach(() => {
  sent = 0;
  answers = {
    '/geometry/': { status: 'ok', geometry: null },
    '/levels/': { status: 'ok', levels: [1, 2] },
    '/places/': { status: 'ok', places: [] },
  };
  globalThis.fetch = vi.fn(async (url) => {
    const [path, query] = url.split('?');
    const iso = new URLSearchParams(query).get('iso');
    const body =
      path === '/tree/' ? { status: 'ok', ...TREES[iso] } : answers[path];
    return { ok: true, json: async () => body };
  });
});

describe('which countries, then where in each', () => {
  it('two countries typed together are both added, and the first opens', async () => {
    await page();
    await type('Nigeria, Uganda');
    expect(offers()[0]).toBe('Nigeria and UgandaAdd both');
    await press(qa('sap-country-result')[0]);
    expect(chips()).toEqual([
      'Nigeria · needs detail',
      'Uganda · needs detail',
    ]);
    expect(byId('where').textContent).toBe('Where in Nigeria?');
    expect(q('sap-country-box').value).toBe('');
    expect(saved()).toEqual(['Nigeria (no places)', 'Uganda (no places)']);

    box('Kano').click();
    expect(chips()[0]).toBe('Nigeria · 1 place');
    expect(saved()).toEqual(['Kano', 'Uganda (no places)']);
    expect(q('sap-next-country').textContent).toBe('Next: Uganda');
    await press(q('sap-next-country'));
    expect(byId('where').textContent).toBe('Where in Uganda?');
    box('We work across all of Uganda').click();
    expect(chips()[1]).toBe('Uganda · whole country');
    expect(q('sap-next-country')).toBe(null);
    expect(saved()).toEqual(['Kano', 'Uganda']);
    expect(qa('sap-list-country').map((g) => g.firstChild.textContent)).toEqual(
      ['Nigeria', 'Uganda'],
    );
  });

  it('keeps in the box what it has not dealt with, and asks about a misspelling', async () => {
    await page();
    await type('Uganda, Nigerai');
    await press(qa('sap-country-result')[0]);
    expect(chips()).toEqual(['Uganda · needs detail']);
    expect(q('sap-country-box').value).toBe('Nigerai');
    const nigeria = qa('sap-country-result').find((b) =>
      b.textContent.startsWith('Nigeria'),
    );
    expect(nigeria.textContent).toContain('You typed “Nigerai”');
    await press(nigeria);
    expect(chips()).toHaveLength(2);
  });

  it('a place typed where a country was asked for adds both', async () => {
    answers['/places/'].places = [
      { ...area('kn', 'Kano', 1, 'NGA'), path: 'Nigeria' },
    ];
    await page();
    await type('Kano', true);
    expect(offers()).toEqual(['KanoNigeriaAdd']);
    await press(qa('sap-country-result')[0]);
    expect(chips()).toEqual(['Nigeria · 1 place']);
    expect(saved()).toEqual(['Kano']);
  });

  it('a place typed after its country is looked up by itself when the whole is no place', async () => {
    const asked = [];
    const { fetch } = globalThis;
    globalThis.fetch = vi.fn(async (url) => {
      const [path, query] = url.split('?');
      if (path !== '/places/') return fetch(url);
      const text = new URLSearchParams(query).get('q');
      asked.push(text + '/' + new URLSearchParams(query).get('iso'));
      const places =
        text === 'Kano'
          ? [{ ...area('kn', 'Kano', 1, 'NGA'), path: 'Nigeria' }]
          : [];
      return { ok: true, json: async () => ({ status: 'ok', places }) };
    });
    await page();
    await type('Uganda Kano', true);
    expect(asked).toEqual(['Kano Uganda/UGA', 'Kano/UGA']);
    await press(
      qa('sap-country-result').find((b) => b.textContent.startsWith('Kano')),
    );
    expect(chips()).toEqual(['Nigeria · 1 place']);
    expect(q('sap-country-box').value).toBe('Uganda'); // still to be added
  });

  it('"western Uganda" finds the region, and leaves nothing to add', async () => {
    answers['/places/'].places = [
      { ...area('w', 'Western', 1, 'UGA'), path: 'Uganda' },
    ];
    await page({
      countries: COUNTRIES.concat({ alpha3: 'ESH', name: 'Western Sahara' }),
    });
    await type('western Uganda', true);
    expect(offers()).toEqual(['UgandaAdd', 'WesternUgandaAdd']);
    await press(qa('sap-country-result')[1]);
    expect(chips()).toEqual(['Uganda · 1 place']);
    expect(saved()).toEqual(['Western']);
    expect(q('sap-country-box').value).toBe('');
  });

  it('what is left keeps its country', async () => {
    const asked = [];
    const { fetch } = globalThis;
    globalThis.fetch = vi.fn(async (url) => {
      const [path, query] = url.split('?');
      if (path !== '/places/') return fetch(url);
      const name = new URLSearchParams(query).get('q').split(' ')[0];
      asked.push(new URLSearchParams(query).get('q'));
      const places = [{ ...area(name, name, 1, 'UGA'), path: 'Uganda' }];
      return { ok: true, json: async () => ({ status: 'ok', places }) };
    });
    await page({
      countries: COUNTRIES.concat({ alpha3: 'ESH', name: 'Western Sahara' }),
    });
    const pick = (name) =>
      press(
        qa('sap-country-result').find((b) => b.textContent.startsWith(name)),
      );
    await type('western and eastern and northern Uganda, Nigeria', true);
    await pick('northern');
    expect(q('sap-country-box').value).toBe(
      'western Uganda, eastern Uganda, Nigeria',
    );
    await type(q('sap-country-box').value, true);
    expect(offers().join()).not.toContain('Sahara');
    await pick('eastern');
    expect(q('sap-country-box').value).toBe('western Uganda, Nigeria');
    await pick('Nigeria');
    expect(q('sap-country-box').value).toBe('western Uganda');
    await type('western Uganda', true);
    await pick('western');
    expect(q('sap-country-box').value).toBe('');
    expect(chips()).toEqual(['Uganda · 3 places', 'Nigeria · needs detail']);
  });

  it('suggestions closed while a search is out stay closed', async () => {
    answers['/places/'].places = [area('kn', 'Kano', 1, 'NGA')];
    await page();
    await type('Kano');
    document.body.click();
    await new Promise((r) => setTimeout(r, 300));
    await flush();
    expect(q('sap-country-results').hidden).toBe(true);
    expect(qa('sap-country-result')).toHaveLength(0);
  });

  it('says so when nothing is found', async () => {
    await page();
    await type('Xyzzy', true);
    expect(q('sap-country-results').textContent).toContain(
      'No country or place found for “Xyzzy”',
    );
  });

  it('removing a country drops its places, once confirmed', async () => {
    await page({
      initial: [
        area('kn', 'Kano', 1, 'NGA'),
        { ...area('country:UGA', 'Uganda', 0, 'UGA'), no_detail: true },
      ],
    });
    expect(chips()).toEqual(['Nigeria · 1 place', 'Uganda · needs detail']);
    expect(saved()).toEqual(['Kano', 'Uganda (no places)']);
    window.confirm = vi.fn(() => false);
    const x = () => document.querySelector('[aria-label="Remove Nigeria"]');
    await press(x());
    expect(chips()).toHaveLength(2);
    window.confirm = vi.fn(() => true);
    await press(x());
    expect(chips()).toEqual(['Uganda · needs detail']);
    expect(byId('where').textContent).toBe('Where in Uganda?');
    expect(saved()).toEqual(['Uganda (no places)']);
  });

  it('a country alone in a pasted list still needs detail', async () => {
    await page();
    await press(q('sap-paste-toggle'));
    expect(byId('tree').hidden).toBe(true);
    const item = (text, place) => ({
      text,
      status: 'match',
      places: [place],
      ticked: true,
    });
    answers['/match/'] = {
      status: 'ok',
      items: [
        item('Uganda', area('country:UGA', 'Uganda', 0, 'UGA')),
        item('Kano', area('kn', 'Kano', 1, 'NGA')),
      ],
    };
    const text = q('sap-paste').querySelector('textarea');
    text.value = 'Uganda, Kano';
    text.dispatchEvent(new Event('input'));
    const buttons = () => Array.from(q('sap-paste').querySelectorAll('button'));
    await press(buttons()[0]);
    expect(q('sap-paste-found').textContent).toContain('Adds the country.');
    await press(buttons().find((b) => /^Add/.test(b.textContent)));
    expect(chips().sort()).toEqual([
      'Nigeria · 1 place',
      'Uganda · needs detail',
    ]);
    expect(saved().sort()).toEqual(['Kano', 'Uganda (no places)']);
  });

  it('a pasted list is read in every country added', async () => {
    await page();
    await type('Uganda, Nigeria');
    await press(qa('sap-country-result')[0]);
    answers['/match/'] = { status: 'ok', items: [] };
    await press(q('sap-paste-toggle'));
    q('sap-paste').querySelector('textarea').value = 'Kano';
    await press(q('sap-paste').querySelector('button'));
    const [, sentList] = fetch.mock.calls.find(([url]) => url === '/match/');
    expect(JSON.parse(sentList.body)).toEqual({
      text: 'Kano',
      iso: 'UGA',
      also: ['UGA', 'NGA'],
    });
  });

  it('the other countries load behind the one open, each asked for once', async () => {
    const answer = fetch.getMockImplementation();
    const held = {};
    const trees = () =>
      fetch.mock.calls.map(([url]) => url).filter((u) => /^\/tree\//.test(u));
    fetch.mockImplementation(async (url) => {
      if (/^\/tree\//.test(url)) await new Promise((go) => (held[url] = go));
      return answer(url);
    });
    await page();
    await type('Uganda, Nigeria');
    await press(qa('sap-country-result')[0]);
    expect(trees()).toEqual(['/tree/?iso=UGA']); // the one open comes first
    held['/tree/?iso=UGA']();
    await flush();
    expect(trees()).toEqual(['/tree/?iso=UGA', '/tree/?iso=NGA']);
    await press(chip('NGA')); // opened while it is on its way
    expect(q('sap-tree').textContent).toContain(
      'Loading the places in Nigeria',
    );
    held['/tree/?iso=NGA']();
    await flush();
    expect(box('Kano')).toBeTruthy();
    expect(trees()).toHaveLength(2);
  });

  it('a country that did not load in the background is asked for again when opened', async () => {
    const answer = fetch.getMockImplementation();
    let down = true;
    fetch.mockImplementation(async (url) => {
      if (down && url === '/tree/?iso=NGA') throw new Error('down');
      return answer(url);
    });
    await page();
    await type('Uganda, Nigeria');
    await press(qa('sap-country-result')[0]);
    await flush();
    expect(box('Western')).toBeTruthy(); // the one open is untouched
    down = false;
    await press(chip('NGA'));
    expect(box('Kano')).toBeTruthy();
  });

  it('the open country is drawn when the second try in the background works', async () => {
    const answer = fetch.getMockImplementation();
    let tries = 0;
    fetch.mockImplementation(async (url) => {
      if (url === '/tree/?iso=UGA' && !tries++) throw new Error('down');
      return answer(url);
    });
    await page();
    await type('Uganda');
    await press(qa('sap-country-result')[0]);
    await flush();
    expect(tries).toBe(2);
    expect(q('sap-tree').textContent).not.toContain('Try again');
    expect(box('Western')).toBeTruthy();
  });

  it('a pasted list is read again once a country it was read in is removed', async () => {
    await page();
    await type('Uganda, Nigeria');
    await press(qa('sap-country-result')[0]);
    const kano = {
      text: 'Kano',
      status: 'match',
      ticked: true,
      places: [area('kn', 'Kano', 1, 'NGA')],
    };
    answers['/match/'] = { status: 'ok', items: [kano] };
    await press(q('sap-paste-toggle'));
    q('sap-paste').querySelector('textarea').value = 'Kano';
    const find = () => q('sap-paste').querySelector('button');
    const gone = () => document.querySelector('[aria-label="Remove Nigeria"]');
    await press(find());
    expect(q('sap-paste-found').querySelectorAll('input')).toHaveLength(1);
    await press(gone());
    expect(q('sap-paste-found').textContent).toContain('You removed a country');
    expect(q('sap-paste-found').querySelectorAll('input')).toHaveLength(0);

    // The same while the answer is on its way.
    await type('Nigeria');
    await press(qa('sap-country-result')[0]);
    find().click();
    gone().click();
    await flush();
    expect(q('sap-paste-found').textContent).toContain('You removed a country');
    expect(q('sap-paste-found').querySelectorAll('input')).toHaveLength(0);
  });

  it('asks once about a country with no places, and never for a draft', async () => {
    await page();
    await type('Uganda');
    await press(qa('sap-country-result')[0]);
    submit('draft');
    expect(sent).toBe(1);
    submit('send');
    expect(sent).toBe(1);
    expect(q('sap-remind').textContent).toContain(
      'You haven’t said where you work in Uganda',
    );
    byId('form').requestSubmit = () => submit('send');
    Array.from(q('sap-remind').querySelectorAll('button'))[1].click();
    expect(sent).toBe(2);
  });

  it('the reminder follows what is still missing, and opens the list at it', async () => {
    await page();
    await type('Uganda, Nigeria');
    await press(qa('sap-country-result')[0]);
    submit('send');
    expect(q('sap-remind').textContent).toContain('Uganda and Nigeria');
    box('Western').click();
    expect(q('sap-remind').textContent).toContain('work in Nigeria.');
    await press(q('sap-paste-toggle'));
    await press(q('sap-remind').querySelector('button'));
    expect(byId('where').textContent).toBe('Where in Nigeria?');
    expect(byId('tree').hidden).toBe(false);
    expect(byId('search').hidden).toBe(false);
  });

  it('warns when the countries with no places take it over the most that can be sent', async () => {
    await page({
      initial: [
        ...Array.from({ length: 200 }, (_, i) =>
          area('p' + i, 'Place ' + i, 2, 'NGA'),
        ),
        { ...area('country:UGA', 'Uganda', 0, 'UGA'), no_detail: true },
      ],
    });
    expect(q('sap-count').textContent).toBe('200 places added');
    expect(byId('list').textContent).toContain('at most 200');
  });

  it('warns about too many countries when there is no place at all', async () => {
    await page({
      initial: Array.from({ length: 201 }, (_, i) => ({
        // The first is opened, so it is one the page can list.
        ...area('country:' + i, 'Country ' + i, 0, i ? 'C' + i : 'UGA'),
        no_detail: true,
      })),
    });
    expect(q('sap-count')).toBe(null);
    expect(byId('list').textContent).toContain('at most 200');
  });

  it('a limited call sends each country it covers once', async () => {
    const limit = (i, iso) => ({
      ...area('d' + i, 'District ' + i, 2, iso),
      geometry: null,
    });
    await page({
      limits: Array.from({ length: 20 }, (_, i) => limit(i, 'UGA')).concat(
        limit(20, 'NGA'),
      ),
    });
    answers['/match/'] = { status: 'ok', items: [] };
    await press(q('sap-paste-toggle'));
    q('sap-paste').querySelector('textarea').value = 'Kano';
    await press(q('sap-paste').querySelector('button'));
    const [, sentList] = fetch.mock.calls.find(([url]) => url === '/match/');
    expect(JSON.parse(sentList.body).also).toEqual(['UGA', 'NGA']);
  });

  it('a limited call takes nothing from a country it does not cover', async () => {
    const uganda = area('country:UGA', 'Uganda', 0, 'UGA');
    await page({ limits: [{ ...uganda, geometry: null }] });
    answers['/match/'] = {
      status: 'ok',
      items: [
        {
          text: 'Nigeria',
          status: 'match',
          ticked: true,
          places: [area('country:NGA', 'Nigeria', 0, 'NGA')],
        },
      ],
    };
    await press(q('sap-paste-toggle'));
    q('sap-paste').querySelector('textarea').value = 'Nigeria';
    await press(q('sap-paste').querySelector('button'));
    expect(q('sap-paste').querySelectorAll('input')).toHaveLength(0);
    expect(q('sap-paste-unmatched').textContent).toContain('Nigeria');
    expect(chips()).toEqual(['Uganda · no places yet']);
  });

  it('the reminder goes once there is a place', async () => {
    await page();
    await type('Uganda');
    await press(qa('sap-country-result')[0]);
    submit('send');
    box('Western').click();
    expect(q('sap-remind')).toBe(null);
    submit('send');
    expect(sent).toBe(1);
  });

  it("a call's own country opens by itself, with no question", async () => {
    await page({
      minLevel: 1,
      limits: [{ ...area('w', 'Western', 1, 'UGA'), geometry: null }],
    });
    expect(byId('countries').hidden).toBe(true);
    expect(q('sap-country-box')).toBe(null);
    expect(byId('where').textContent).toBe('Where in Uganda?');
    expect(saved()).toEqual([]);
    submit('send');
    expect(sent).toBe(1);
  });
});

describe('about one country (oneCountry)', () => {
  const place = (key, name, country) => ({
    key,
    name,
    level: 2,
    source: 'labs',
    country,
    ref: { boundary_id: key },
  });
  it('asks for no country or level, and shows the list and the paste box together', async () => {
    await page({ oneCountry: 'UGA', startCountries: ['UGA'], level: 2 });
    expect(q('sap-country-box')).toBe(null);
    expect(byId('countries').hidden).toBe(true);
    expect(q('sap-levels')).toBe(null);
    expect(q('sap-paste-toggle')).toBe(null);
    expect(q('sap-paste').hidden).toBe(false);
    expect(q('sap-search').placeholder).toBe('Search in Uganda');
    expect(q('sap-tree').textContent).toContain('Uganda');
    expect(byId('tools').textContent).toBe('No places added yet.');
    expect(JSON.parse(byId('input').value)).toEqual([]);
  });

  it('keeps a saved place in another country, and drops one by its key', async () => {
    const picker = await page({
      oneCountry: 'UGA',
      level: 2,
      initial: [place('u1', 'Gulu', 'UGA'), place('n1', 'Gwale', 'NGA')],
    });
    expect(byId('countries').hidden).toBe(false);
    expect(byId('countries').textContent).toContain('Nigeria');
    expect(byId('tools').textContent).toBe('2 places added.');
    picker.remove('u1');
    expect(JSON.parse(byId('input').value).map((a) => a.name)).toEqual([
      'Gwale',
    ]);
    expect(byId('tools').textContent).toBe('1 place added.');
  });
});

// The map and its boundary layer, stood in for: what they are told, and what a click does.
describe('with the map beside the list', () => {
  const clicks = {};
  let hooks;
  let arrive;
  beforeEach(() => {
    hooks = null;
    const layer = {
      restore() {},
      removeArea() {},
      enable() {},
      disable() {},
      refresh() {},
      isOn: () => true,
    };
    window.MicroplansAdminBoundaries = {
      register: (opts) => {
        hooks = opts;
        return layer;
      },
    };
    window.MicroplansMapPanel = { create: () => ({}) };
    class FakeMap {
      on(event, a, b) {
        if (event === 'load') this.load = a;
        if (event === 'click') clicks[a] = b;
      }
      once() {}
      addControl() {}
      resize() {}
      addSource() {}
      getSource() {
        return { setData() {} };
      }
      addLayer() {}
      getLayer() {}
      setFilter() {}
      setLayoutProperty() {}
      setPaintProperty() {}
      getCanvas() {
        return { style: {} };
      }
      querySourceFeatures() {
        return [];
      }
      getZoom() {
        return 5;
      }
      fitBounds() {}
    }
    arrive = () => {
      window.mapboxgl = { Map: FakeMap, NavigationControl: class {} };
      globalThis.mapboxgl = window.mapboxgl;
    };
  });
  afterEach(() => {
    delete window.mapboxgl;
    delete globalThis.mapboxgl;
    delete window.mapboxReady;
    delete window.MicroplansAdminBoundaries;
    delete window.MicroplansMapPanel;
  });

  it('a country clicked is added and opened, and so is one an area is clicked in', async () => {
    arrive();
    const picker = await page({
      mapEl: document.createElement('div'),
      token: 't',
    });
    picker.map().load();
    await flush();
    expect(q('sap-levels').textContent).toBe('Country');
    clicks['sap-country-fill']({
      features: [
        {
          properties: {
            iso_3166_1_alpha_3: 'UGA',
            iso_3166_1: 'UG',
            name_en: 'Uganda',
          },
        },
      ],
    });
    await flush();
    expect(chips()).toEqual(['Uganda · needs detail']);
    expect(hooks.getLevel()).toBe(1); // now its regions, not countries
    hooks.onAreaAdd(
      'kn',
      { type: 'Polygon', coordinates: [] },
      area('kn', 'Kano', 1, 'NGA'),
    );
    await flush();
    expect(byId('where').textContent).toBe('Where in Nigeria?');
    expect(saved()).toEqual(['Kano', 'Uganda (no places)']);
  });

  it('works before the map is there, and the map then opens on what was added', async () => {
    let done;
    window.mapboxReady = new Promise((go) => (done = go));
    const mapEl = document.createElement('div');
    const picker = await page({ mapEl, token: 't' });
    expect(mapEl.textContent).toBe('Loading the map…');
    await type('Uganda');
    await press(qa('sap-country-result')[0]);
    await press(box('Western'));
    expect(saved()).toEqual(['Western']);

    arrive();
    done(true);
    await flush();
    expect(mapEl.textContent).toBe('');
    picker.map().load();
    await flush();
    expect(hooks.getLevel()).toBe(1);
    expect(hooks.getCountryIso()).toBe('UGA');
    expect(saved()).toEqual(['Western']);
  });

  it('opens a country at the level the page asks for', async () => {
    arrive();
    const picker = await page({
      level: 2,
      mapEl: document.createElement('div'),
      token: 't',
    });
    picker.map().load();
    await flush();
    await type('Uganda');
    await press(qa('sap-country-result')[0]);
    await flush();
    expect(hooks.getLevel()).toBe(2);
  });

  it('starts on the countries the page names, at the level it asks for', async () => {
    arrive();
    const picker = await page({
      startCountries: ['UGA'],
      level: 2,
      mapEl: document.createElement('div'),
      token: 't',
    });
    picker.map().load();
    await flush();
    expect(chips()).toEqual(['Uganda · needs detail']);
    expect(hooks.getCountryIso()).toBe('UGA');
    expect(hooks.getLevel()).toBe(2);
    expect(byId('where').textContent).toBe('Where in Uganda?');
  });

  it('says so when the map cannot be loaded, and the list still works', async () => {
    window.mapboxReady = Promise.resolve(false);
    const mapEl = document.createElement('div');
    await page({ mapEl, token: 't' });
    expect(mapEl.textContent).toContain('You can still add places without it');
    await type('Uganda');
    await press(qa('sap-country-result')[0]);
    expect(chips()).toEqual(['Uganda · needs detail']);
  });
});
