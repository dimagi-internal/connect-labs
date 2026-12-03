// @vitest-environment happy-dom
// The area picker on a page: the list form a scenario chooses its places with, and the chips that show a place set.
// (The map form and the pure helpers are tested in area_picker.test.mjs.)
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

// Read from the repository root (where `npm test` runs).
// eslint-disable-next-line no-eval
eval(
  readFileSync(
    join(process.cwd(), 'connect_labs/static/labs/area_picker.js'),
    'utf8',
  ),
);
const P = window.AreaPicker;

const COUNTRIES = [
  { alpha3: 'KEN', name: 'Kenya' },
  { alpha3: 'NGA', name: 'Nigeria' },
  { alpha3: 'NER', name: 'Niger' },
];
const REGIONS = {
  NGA: [
    { id: 'NGA:KD', iso3: 'NGA', name: 'Kaduna' },
    { id: 'NGA:KN', iso3: 'NGA', name: 'Kano' },
    { id: 'NGA:LA', iso3: 'NGA', name: 'Lagos' },
  ],
};
const flush = () => new Promise((r) => setTimeout(r, 0));
const q = (root, id) => root.querySelector('[data-testid="' + id + '"]');
const qa = (root, id) =>
  Array.from(root.querySelectorAll('[data-testid="' + id + '"]'));

function picker(value) {
  const el = document.createElement('div');
  document.body.appendChild(el);
  const changes = [];
  const p = P.create({
    mode: 'list',
    el,
    countries: COUNTRIES,
    regions: true,
    urls: { regions: '/regions/' },
    value,
    onChange: (v) => changes.push(v),
  });
  return { el, p, changes };
}

function type(input, text) {
  input.value = text;
  input.dispatchEvent(new Event('input'));
}

beforeEach(() => {
  document.body.innerHTML = '';
  globalThis.fetch = vi.fn(async (url) => {
    const iso = new URL(url, 'http://x').searchParams.get('iso');
    return { ok: true, json: async () => ({ regions: REGIONS[iso] || [] }) };
  });
});

describe('the list picker', () => {
  it('starts from a value and says all of Africa when it is empty', () => {
    const { el, p } = picker();
    expect(q(el, 'ap-empty').textContent).toBe('All of Africa');
    expect(p.value()).toEqual({ countries: [], regions: [] });
  });

  it('adds a whole country from the search', () => {
    const { el, changes } = picker();
    type(q(el, 'ap-country-search'), 'nig');
    const options = qa(el, 'ap-country-option');
    // in the order the countries were given (the server sends them by name)
    expect(options.map((o) => o.textContent.split('Whole')[0])).toEqual([
      'Nigeria',
      'Niger',
    ]);
    q(options[0], 'ap-pick-whole').click();
    expect(changes.pop()).toEqual({ countries: ['NGA'], regions: [] });
  });

  it('narrows a country to the regions ticked, and back to the whole country', async () => {
    const { el, p, changes } = picker({ countries: ['KEN', 'NGA'] });
    q(qa(el, 'ap-chip')[1], 'ap-open-regions').click();
    await flush();
    await flush();
    expect(globalThis.fetch).toHaveBeenCalledWith(
      '/regions/?iso=NGA',
      expect.anything(),
    );
    const boxes = () =>
      qa(el, 'ap-region-option').map((l) => l.querySelector('input'));
    boxes()[1].click(); // Kano
    boxes()[0].click(); // Kaduna
    expect(changes.pop()).toEqual({
      countries: ['KEN'],
      regions: [
        { id: 'NGA:KN', iso3: 'NGA', name: 'Kano' },
        { id: 'NGA:KD', iso3: 'NGA', name: 'Kaduna' },
      ],
    });
    // the chips say it the way every page does
    expect(P.chipsText(p.value(), { countries: COUNTRIES })).toBe(
      'Kenya; Nigeria: Kano, Kaduna',
    );
    // the region search filters the list
    type(q(el, 'ap-region-search'), 'la');
    expect(qa(el, 'ap-region-option').map((l) => l.textContent)).toEqual([
      'Lagos',
    ]);
    q(el, 'ap-whole').click();
    expect(changes.pop()).toEqual({ countries: ['KEN', 'NGA'], regions: [] });
  });

  it('drops a region and a country with their own buttons', () => {
    const { el, changes } = picker({
      countries: ['KEN'],
      regions: [{ id: 'NGA:KN', iso3: 'NGA', name: 'Kano' }],
    });
    q(el, 'ap-remove-region').click();
    expect(changes.pop()).toEqual({ countries: ['KEN'], regions: [] });
    q(el, 'ap-remove').click();
    expect(changes.pop()).toEqual({ countries: [], regions: [] });
  });
});

describe('the chips', () => {
  it('draw one chip per whole country, one per country with regions, then how many more', () => {
    const el = document.createElement('div');
    const got = P.renderChips(
      el,
      {
        countries: ['KEN', 'NER'],
        regions: [
          { id: 'NGA:KN', name: 'Kano' },
          { id: 'NGA:KD', name: 'Kaduna' },
          { id: 'NGA:LA', name: 'Lagos' },
        ],
      },
      { countries: COUNTRIES },
    );
    const chips = Array.from(
      el.querySelector('[data-testid="area-chips"]').children,
    ).map((c) => c.textContent);
    expect(chips).toEqual([
      'Kenya',
      'Niger',
      'Nigeria: Kano, Kaduna',
      '+1 more',
    ]);
    expect(got.text).toBe('Kenya; Niger; Nigeria: Kano, Kaduna +1 more');
    expect(el.querySelector('[data-testid="area-chips"]').title).toBe(got.text);
  });
});
