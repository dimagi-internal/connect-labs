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
      key: 'choices',
      short: 'scenario inputs applied',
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
  history.replaceState(null, '', '/labs/cea/groups/4/');
});

// A table with `n` column groups, each country valued in every one.
const wide = (n) => {
  const t = table();
  const cols = [];
  for (let i = 0; i < n; i++)
    cols.push({
      key: 's' + i + '.chc',
      label: 'CHC — ' + i,
      programme: 'Child Health Campaign',
      noun: 'children under 5',
      notes: [],
    });
  t.columns = cols;
  t.rows.forEach((r) => {
    r.cells = {};
    cols.forEach((c) => (r.cells[c.key] = cell()));
  });
  t.totals = {};
  return t;
};

// Pretend the scroll box is laid out: its content `inner` px wide in `outer` px, scrolled `left`.
const laidOut = (box, inner, outer, left) => {
  Object.defineProperty(box, 'scrollWidth', {
    value: inner,
    configurable: true,
  });
  Object.defineProperty(box, 'clientWidth', {
    value: outer,
    configurable: true,
  });
  box.scrollLeft = left;
};

describe('the by-country table', () => {
  it('heads a column group per scenario and marks the chosen inputs on its heading', () => {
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
      '2. below the bar: Below the bar: under 6x.',
    );
  });

  it('shows a dash with its footnote where a scenario has no figure for a country', () => {
    B.draw(el, table());
    const gap = el.querySelector('tr[data-iso3="NER"] td.gap');
    expect(gap.getAttribute('colspan')).toBe('4');
    expect(gap.textContent).toBe('—4');
  });

  it('names the best column, its full name on hover', () => {
    B.draw(el, table());
    const nga = el.querySelector('tr[data-iso3="NGA"]');
    expect(el.querySelector('th.best').textContent).toBe('Best');
    expect(nga.querySelector('td.best').textContent).toBe(
      'MBW — with 30 Nov changes 13.0x',
    );
    expect(nga.querySelector('td.best').title).toBe(
      'MBW — with 30 Nov changes: 13.0x',
    );
  });

  it('marks the country’s own notes on its name, with no notes column off to the side', () => {
    B.draw(el, table());
    const name = el.querySelector('tr[data-iso3="NER"] td.ctry');
    expect(name.querySelector('a').textContent).toBe('Niger');
    expect(name.querySelector('sup.fn').textContent).toBe('5');
    expect(name.querySelector('sup span').title).toBe(
      '5. sized at country level: Sized at country level.',
    );
    expect(el.querySelector('td.notes')).toBeNull();
    expect(
      [...el.querySelectorAll('thead th')].map((t) => t.textContent),
    ).not.toContain('Notes');
  });

  it('with alternatives of a programme, reads the highest multiple and its programme, each programme’s on hover', () => {
    const t = table();
    t.alternatives = true;
    t.best_heading = 'Highest multiple';
    t.rows[0].best.short = 'MBW (30 Nov)';
    t.rows[0].best_per_programme = [
      { code: 'CHC', short: 'CHC', multiple: 9 },
      { code: 'MBW', short: 'MBW (30 Nov)', multiple: 13 },
    ];
    B.draw(el, t);
    expect(el.querySelector('th.best').textContent).toBe('Highest multiple');
    const best = el.querySelector('tr[data-iso3="NGA"] td.best');
    expect(best.textContent).toBe('MBW (30 Nov) 13.0x');
    expect(best.title).toBe(
      'MBW — with 30 Nov changes: 13.0x\nHighest per programme: CHC 9.0x; MBW (30 Nov) 13.0x',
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

  it('shows each distinct note once and at most four, the rest as +N listing them all', () => {
    const t = table();
    t.notes = [1, 2, 3, 4, 5, 6, 7].map((n) => ({
      n,
      key: 'input_fallback',
      short: 'a model input is a fallback',
      text: 'Input ' + n + '.',
    }));
    t.rows[0].cells['s22.chc'].notes = [1, 2, 2, 3, 4, 5, 6, 7, 1];
    B.draw(el, t);
    const sup = el.querySelector('tr[data-iso3="NGA"] td.mult sup');
    expect(sup.textContent).toBe('1,2,3,4,+3');
    const more = sup.querySelector('.fn-more');
    expect(more.dataset.notes).toBe('5,6,7');
    expect(more.title.split('\n')).toHaveLength(7);
    expect(more.title.split('\n')[6]).toBe(
      '7. a model input is a fallback: Input 7.',
    );
  });

  it('leaves no footnote unmarked: every note listed is pointed to from the table', () => {
    const t = table();
    B.draw(el, t);
    const listed = [
      ...el.querySelectorAll('[data-testid="by-country-notes"] li'),
    ].map((li) => String(li.value));
    const marked = new Set(
      [...el.querySelectorAll('sup.fn [data-note]')].map((s) => s.dataset.note),
    );
    el.querySelectorAll('sup.fn [data-notes]').forEach((s) =>
      s.dataset.notes.split(',').forEach((n) => marked.add(n)),
    );
    expect(listed.filter((n) => !marked.has(n))).toEqual([]);
  });

  it('lists notes in full for another table (Implementations) the same way', () => {
    const ol = B.noteList(table().notes, 'impl-notes-list');
    expect(ol.dataset.testid).toBe('impl-notes-list');
    expect(ol.querySelectorAll('li')[4].textContent).toBe(
      '5. Sized at country level.',
    );
  });

  it('has no best column when there is one programme', () => {
    const t = table();
    t.columns = t.columns.slice(0, 1);
    B.draw(el, t);
    expect(el.querySelector('td.best')).toBeNull();
  });
});

describe('compact and full', () => {
  const headings = () =>
    [...el.querySelectorAll('thead tr:nth-child(2) th')].map(
      (t) => t.textContent,
    );

  it('opens full when there are three column groups or fewer', () => {
    const got = B.draw(el, wide(3));
    expect(got.compact).toBe(false);
    expect(headings().slice(0, 4)).toEqual([
      'Multiple',
      'People (children under 5)',
      'Cost a year',
      'Deaths averted',
    ]);
    expect(
      el
        .querySelector('[data-testid="by-country-full"]')
        .getAttribute('aria-pressed'),
    ).toBe('true');
  });

  it('opens compact above three: per scenario only the multiple and the deaths averted', () => {
    const got = B.draw(el, wide(5));
    expect(got.compact).toBe(true);
    expect(headings()).toEqual(
      Array(5).fill(['Multiple', 'Deaths averted']).flat(),
    );
    expect(el.querySelector('th.grp').getAttribute('colspan')).toBe('2');
    const nga = el.querySelector('tr[data-iso3="NGA"]');
    expect(nga.querySelectorAll('td.n')).toHaveLength(10);
    expect(nga.textContent).not.toContain('$12.0M');
    expect(el.querySelector('table').className).toContain('compact');
    // a missing country spans the two columns, not four
    const t = wide(5);
    t.rows[1].cells['s0.chc'] = { missing: true, notes: [4] };
    B.draw(el, t);
    expect(
      el.querySelector('tr[data-iso3="NER"] td.gap').getAttribute('colspan'),
    ).toBe('2');
  });

  it('switches to full on a click and keeps the choice in the address, other parameters kept', () => {
    history.replaceState(null, '', '/labs/cea/workspace/?scenario=22#by');
    B.draw(el, wide(5));
    el.querySelector('[data-testid="by-country-full"]').click();
    expect(location.search).toBe('?scenario=22&bc=full');
    expect(location.hash).toBe('#by');
    expect(headings()).toHaveLength(20);
    expect(
      el
        .querySelector('[data-testid="by-country-full"]')
        .getAttribute('aria-pressed'),
    ).toBe('true');
    // drawn again (a new answer, a reload): the address wins over the width
    B.draw(el, wide(5));
    expect(headings()).toHaveLength(20);
    el.querySelector('[data-testid="by-country-compact"]').click();
    expect(location.search).toBe('?scenario=22&bc=compact');
    B.draw(el, wide(2));
    expect(headings()).toEqual([
      'Multiple',
      'Deaths averted',
      'Multiple',
      'Deaths averted',
    ]);
  });

  it('keeps the view when re-sorted', () => {
    B.draw(el, wide(5));
    el.querySelector('[data-testid="by-country-full"]').click();
    const pick = el.querySelector('[data-testid="by-country-sort"]');
    pick.value = 'deaths';
    pick.dispatchEvent(new Event('change'));
    expect(headings()).toHaveLength(20);
  });

  it('reads the choice from a search string', () => {
    expect(B.compactOf(wide(1), '?bc=compact')).toBe(true);
    expect(B.compactOf(wide(9), '?bc=full')).toBe(false);
    expect(B.compactOf(wide(4), '?bc=nonsense')).toBe(true);
    expect(B.compactOf(wide(3), '')).toBe(false);
  });
});

describe('a table wider than its box', () => {
  it('scrolls in its own box with the country column and the header pinned', () => {
    B.draw(el, wide(5));
    const box = el.querySelector('[data-testid="by-country-scroll"]');
    expect(box.classList.contains('bc-scroll')).toBe(true);
    expect(box.contains(el.querySelector('table'))).toBe(true);
    // the cells the stylesheet pins: the country in every row, the totals' labels and the heading
    expect(el.querySelectorAll('tbody td.ctry')).toHaveLength(2);
    expect(el.querySelectorAll('tfoot th.ctry')).toHaveLength(2);
    expect(el.querySelector('thead th.ctry').textContent).toBe('Country');
  });

  it('shows the hint and a shadow on the side that has more', () => {
    const got = B.draw(el, wide(5));
    const hint = el.querySelector('[data-testid="by-country-scroll-hint"]');
    expect(hint.hidden).toBe(true); // nothing laid out yet: nothing beyond the box
    laidOut(got.box, 2000, 1000, 0);
    expect(B.edges(got.wrap, got.box, hint)).toEqual({
      more: true,
      left: false,
      right: true,
    });
    expect(hint.hidden).toBe(false);
    expect(got.wrap.className).toContain('more-right');
    laidOut(got.box, 2000, 1000, 400);
    got.box.dispatchEvent(new Event('scroll'));
    expect(got.wrap.classList.contains('more-left')).toBe(true);
    expect(got.wrap.classList.contains('more-right')).toBe(true);
    laidOut(got.box, 2000, 1000, 1000);
    got.box.dispatchEvent(new Event('scroll'));
    expect(got.wrap.classList.contains('more-right')).toBe(false);
    laidOut(got.box, 900, 1000, 0);
    B.edges(got.wrap, got.box, hint);
    expect(hint.hidden).toBe(true);
  });
});

describe('what every column shares', () => {
  it('is said once above the table', () => {
    const t = table();
    t.caption =
      'Both columns run under: Baseline: Blend of published estimates (UN IGME, IHME GBD 2023).';
    B.draw(el, t);
    expect(
      el.querySelector('[data-testid="by-country-caption"]').textContent,
    ).toBe(t.caption);
    B.draw(el, table());
    expect(el.querySelector('[data-testid="by-country-caption"]')).toBeNull();
  });
});
