// @vitest-environment happy-dom
// One row per country: the server's table laid out, each figure carrying only its footnote markers.
import { describe, it, expect, beforeEach } from 'vitest';
import { readFileSync } from 'node:fs';

for (const f of ['./ui.js', './bycountry.js']) {
  // eslint-disable-next-line no-eval
  eval(readFileSync(new URL(f, import.meta.url), 'utf8'));
}
const B = window.EffByCountry;

const cell = (o) => ({
  multiple: 9,
  clears: true,
  modelled: true,
  people: 1500000,
  floor: false,
  cost: 12000000,
  deaths: 2400,
  notes: [],
  missing: false,
  ...o,
});

const table = () => ({
  columns: [
    {
      key: 's22.chc',
      label: 'CHC — blend',
      programme: 'Child Health Campaign',
      noun: 'children under 5',
      notes: [],
    },
    {
      key: 's24.mbw',
      label: 'MBW — with 30 Nov changes',
      programme: 'Mother Baby Wellness',
      noun: 'births',
      notes: [3],
    },
  ],
  rows: [
    {
      iso3: 'NGA',
      country: 'Nigeria',
      path: '/labs/cea/countries/NGA/?group=4',
      cells: {
        's22.chc': cell({ notes: [1] }),
        's24.mbw': cell({ multiple: 13 }),
      },
      best: {
        column: 's24.mbw',
        label: 'MBW — with 30 Nov changes',
        multiple: 13,
        clears: true,
      },
      deaths: 2400,
      notes: [],
    },
    {
      iso3: 'NER',
      country: 'Niger',
      path: '/labs/cea/countries/NER/?group=4',
      cells: {
        's22.chc': cell({
          multiple: 5,
          clears: false,
          deaths: 9000,
          notes: [2],
        }),
        's24.mbw': { missing: true, notes: [4] },
      },
      best: {
        column: 's22.chc',
        label: 'CHC — blend',
        multiple: 5,
        clears: false,
      },
      deaths: 9000,
      notes: [5],
    },
  ],
  totals: {
    's22.chc': {
      people: 3e6,
      cost: 2.4e7,
      deaths: 11400,
      multiple: 7.1,
      floor: true,
      clearing: { countries: 1, people: 1.5e6, cost: 1.2e7, deaths: 2400 },
    },
    's24.mbw': null,
  },
  notes: [
    {
      n: 1,
      key: 'input_fallback',
      short: 'a model input is a fallback',
      text: 'CHC input: Deworming: median used.',
    },
    {
      n: 2,
      key: 'below_bar',
      short: 'below the bar',
      text: 'Below the bar: under 6x.',
    },
    {
      n: 3,
      key: 'stances',
      short: 'scenario stances applied',
      text: 'MBW runs under …',
    },
    {
      n: 4,
      key: 'not_in_scenario',
      short: 'not in this scenario',
      text: 'Not among the places of “MBW”.',
    },
    {
      n: 5,
      key: 'sized_nationally',
      short: 'sized at country level',
      text: 'Sized at country level.',
    },
  ],
  table_notes: [],
  sorts: [
    { key: 'multiple', label: 'Best multiple' },
    { key: 'deaths', label: 'Most deaths averted' },
  ],
  bar: 6,
});

let el;
beforeEach(() => {
  document.body.innerHTML = '<div id="t"></div>';
  el = document.getElementById('t');
});

describe('the by-country table', () => {
  it('heads a column group per scenario and marks the stances on its heading', () => {
    B.draw(el, table(), { csvHref: '/x.csv' });
    const groups = [...el.querySelectorAll('th.grp')].map((t) => t.textContent);
    expect(groups).toEqual(['CHC — blend', 'MBW — with 30 Nov changes3']);
    expect(
      el.querySelector('[data-testid="by-country-csv"]').getAttribute('href'),
    ).toBe('/x.csv');
  });

  it('is one row per country, linking to its inputs, best multiple first', () => {
    B.draw(el, table());
    const rows = [...el.querySelectorAll('tbody tr')];
    expect(rows.map((r) => r.dataset.iso3)).toEqual(['NGA', 'NER']);
    expect(rows[0].querySelector('a').getAttribute('href')).toBe(
      '/labs/cea/countries/NGA/?group=4',
    );
  });

  it('colours a multiple by the bar and puts only the markers on a figure', () => {
    B.draw(el, table());
    const niger = el.querySelector('tr[data-iso3="NER"]');
    const m = niger.querySelector('td.mult');
    expect(m.className).toContain('lo');
    expect(m.textContent).toBe('5.0x2');
    expect(m.querySelector('sup span').title).toBe(
      'below the bar: Below the bar: under 6x.',
    );
  });

  it('shows a dash with its footnote where a scenario has no figure for a country', () => {
    B.draw(el, table());
    const gap = el.querySelector('tr[data-iso3="NER"] td.gap');
    expect(gap.getAttribute('colspan')).toBe('4');
    expect(gap.textContent).toBe('—4');
  });

  it('names the best column and lists the country’s own notes', () => {
    B.draw(el, table());
    const nga = el.querySelector('tr[data-iso3="NGA"]');
    expect(nga.querySelector('td.best').textContent).toBe(
      'MBW — with 30 Nov changes (13.0x)',
    );
    expect(el.querySelector('tr[data-iso3="NER"] td.notes').textContent).toBe(
      '5',
    );
  });

  it('adds totals and the part that clears the bar under each column', () => {
    B.draw(el, table());
    const [total, clearing] = el.querySelectorAll('tfoot tr');
    expect(total.textContent).toContain('7.1x');
    expect(total.textContent).toContain('3.0M+');
    expect(clearing.textContent).toContain('Clears the bar (6x)');
    expect(clearing.textContent).toContain('1 country');
  });

  it('lists every note in full under the table, numbered as marked', () => {
    B.draw(el, table());
    const items = [
      ...el.querySelectorAll('[data-testid="by-country-notes"] li'),
    ];
    expect(items.map((li) => li.value)).toEqual([1, 2, 3, 4, 5]);
    expect(items[1].textContent).toBe('2. Below the bar: under 6x.');
    expect(items[1].title).toBe('below the bar');
  });

  it('re-sorts by deaths averted when asked', () => {
    B.draw(el, table());
    const pick = el.querySelector('[data-testid="by-country-sort"]');
    pick.value = 'deaths';
    pick.dispatchEvent(new Event('change'));
    expect(
      [...el.querySelectorAll('tbody tr')].map((r) => r.dataset.iso3),
    ).toEqual(['NER', 'NGA']);
  });

  it('separates several markers on one figure with commas', () => {
    const t = table();
    t.rows[0].cells['s22.chc'].notes = [1, 2, 4];
    B.draw(el, t);
    expect(
      el.querySelector('tr[data-iso3="NGA"] td.mult sup').textContent,
    ).toBe('1,2,4');
  });

  it('has no best column when there is one programme', () => {
    const t = table();
    t.columns = t.columns.slice(0, 1);
    B.draw(el, t);
    expect(el.querySelector('td.best')).toBeNull();
  });
});
