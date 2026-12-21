// @vitest-environment happy-dom
// How easy each place is to reach (area_reach.js): a picked place is rated as itself, a
// whole country region by region, ratings survive picker changes, and a required form
// does not submit while a place is unrated (a draft still does).
import { describe, it, expect, beforeEach } from 'vitest';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

// eslint-disable-next-line no-eval
(0, eval)(
  readFileSync(
    join(process.cwd(), 'connect_labs/static/labs/area_reach.js'),
    'utf8',
  ),
);
const R = window.AreaReach;

const place = (id, name, level = 2, country = 'SOM') => ({
  name,
  level,
  source: 'labs',
  country,
  ref: { boundary_id: id },
});
const SOMALIA = {
  ...place('country:SOM', 'Somalia', 0),
  no_detail: true,
};
const REGIONS = [place('r-bay', 'Bay', 1), place('r-gedo', 'Gedo', 1)];
const RATINGS = [
  { key: 'easy', label: 'Easy', hint: 'We are based here.' },
  { key: 'moderate', label: 'Moderate', hint: 'Now and then.' },
  { key: 'hard', label: 'Hard', hint: 'Never, or a barrier.' },
];

function mountPage({
  required = true,
  initial = {},
  getJson = () => Promise.resolve({ regions: REGIONS }),
} = {}) {
  document.body.innerHTML = `
    <form id="f">
      <input type="hidden" id="picked" value="">
      <div id="mount"></div>
      <input type="hidden" id="out" name="reach" value="">
      <button type="submit" name="submit" id="send">Save</button>
      <button type="submit" name="save_draft" id="draft">Save draft</button>
    </form>`;
  const picked = document.getElementById('picked');
  const api = R.create({
    pickerInput: picked,
    mount: document.getElementById('mount'),
    output: document.getElementById('out'),
    reach: { ratings: RATINGS, initial, required },
    treeUrl: '/tree/',
    countryNames: { SOM: 'Somalia', UGA: 'Uganda' },
    getJson,
  });
  const pick = (list) => {
    picked.value = JSON.stringify(list);
    picked.dispatchEvent(new Event('change'));
  };
  return { api, pick };
}

const flush = () => new Promise((r) => setTimeout(r, 0));
const out = () => JSON.parse(document.getElementById('out').value);
const rows = () =>
  [...document.querySelectorAll('[data-testid="reach-row"]')].map(
    (li) => li.dataset.key,
  );
function choose(key, rating) {
  document
    .querySelector(
      `[data-key="${key}"] [data-testid="reach-choice"][data-reach="${rating}"]`,
    )
    .click();
}
function submitWith(id) {
  const form = document.getElementById('f');
  const ev = new Event('submit', { cancelable: true });
  ev.submitter = document.getElementById(id);
  form.dispatchEvent(ev);
  return ev.defaultPrevented;
}

describe('which places are rated', () => {
  it('rates a picked place as itself, grouped by country', () => {
    const groups = R.groups(
      [place('d-1', 'Baidoa'), place('d-2', 'Kampala', 2, 'UGA')],
      {},
      { SOM: 'Somalia', UGA: 'Uganda' },
    );
    expect(groups.map((g) => [g.name, g.rows.map((r) => r.key)])).toEqual([
      ['Somalia', ['d-1']],
      ['Uganda', ['d-2']],
    ]);
  });

  it('rates a whole country by its regions once they load', () => {
    expect(R.groups([SOMALIA], { SOM: 'loading' })[0].loading).toBe(true);
    const [g] = R.groups([SOMALIA], { SOM: REGIONS });
    expect(g.whole).toBe(true);
    expect(g.rows.map((r) => r.key)).toEqual(['r-bay', 'r-gedo']);
  });

  it('rates the country itself only when it has no regions', () => {
    const [g] = R.groups([SOMALIA], { SOM: [] });
    expect(g.rows.map((r) => r.key)).toEqual(['country:SOM']);
  });

  it('does not rate a country whose regions failed to load', () => {
    const [g] = R.groups([SOMALIA], { SOM: 'failed' });
    expect(g.failed).toBe(true);
    expect(g.rows).toEqual([]);
  });
});

describe('the list on the page', () => {
  beforeEach(() => {
    document.body.innerHTML = '';
  });

  it('shows the meanings, and posts only rated places', () => {
    const { pick } = mountPage();
    pick([place('d-1', 'Baidoa'), place('d-2', 'Dinsoor')]);
    expect(
      document.querySelector('[data-testid="reach-meanings"]').textContent,
    ).toContain('We are based here.');
    expect(rows()).toEqual(['d-1', 'd-2']);
    choose('d-1', 'hard');
    expect(out()).toEqual([{ key: 'd-1', reach: 'hard' }]);
    expect(
      document.querySelector('[data-testid="reach-count"]').textContent,
    ).toBe('1 of 2 rated');
  });

  it('lists a whole country region by region, with a set-all', async () => {
    const { pick } = mountPage();
    pick([SOMALIA]);
    await flush();
    expect(rows()).toEqual(['r-bay', 'r-gedo']);
    document
      .querySelector('[data-testid="reach-all"][data-reach="moderate"]')
      .click();
    expect(out()).toEqual([
      { key: 'r-bay', reach: 'moderate' },
      { key: 'r-gedo', reach: 'moderate' },
    ]);
  });

  it('keeps a rating across picker changes, and starts from what was said', () => {
    const { pick } = mountPage({ initial: { 'd-2': 'easy' } });
    pick([place('d-1', 'Baidoa'), place('d-2', 'Dinsoor')]);
    choose('d-1', 'moderate');
    pick([place('d-1', 'Baidoa')]);
    pick([place('d-1', 'Baidoa'), place('d-2', 'Dinsoor')]);
    expect(out()).toEqual([
      { key: 'd-1', reach: 'moderate' },
      { key: 'd-2', reach: 'easy' },
    ]);
  });

  it('holds a required form until every place is rated, but not a draft', () => {
    const { pick } = mountPage();
    pick([place('d-1', 'Baidoa'), place('d-2', 'Dinsoor')]);
    choose('d-1', 'easy');
    expect(submitWith('send')).toBe(true);
    expect(
      document.querySelector('[data-testid="reach-error"]').textContent,
    ).toContain('Dinsoor');
    expect(submitWith('draft')).toBe(false);
    choose('d-2', 'hard');
    expect(document.querySelector('[data-testid="reach-error"]')).toBeNull();
    expect(submitWith('send')).toBe(false);
  });

  it('does not hold a form that does not require it', () => {
    const { pick } = mountPage({ required: false });
    pick([place('d-1', 'Baidoa')]);
    expect(submitWith('send')).toBe(false);
  });

  it('holds the form when regions fail to load, and loads them on "Try again"', async () => {
    let fail = true;
    const { pick } = mountPage({
      getJson: () =>
        fail
          ? Promise.reject(new Error('503'))
          : Promise.resolve({ regions: REGIONS }),
    });
    pick([SOMALIA]);
    await flush();
    expect(rows()).toEqual([]);
    expect(submitWith('send')).toBe(true);
    fail = false;
    document.querySelector('[data-testid="reach-retry"]').click();
    await flush();
    expect(rows()).toEqual(['r-bay', 'r-gedo']);
  });

  it('keeps keyboard focus on the choice just made', () => {
    const { pick } = mountPage();
    pick([place('d-1', 'Baidoa'), place('d-2', 'Dinsoor')]);
    const sel =
      '[data-key="d-2"] [data-testid="reach-choice"][data-reach="hard"]';
    document.querySelector(sel).focus();
    document.querySelector(sel).click();
    expect(document.activeElement).toBe(document.querySelector(sel));
    expect(document.activeElement.getAttribute('aria-pressed')).toBe('true');
  });
});
