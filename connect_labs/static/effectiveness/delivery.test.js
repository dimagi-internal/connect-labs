// Delivery outputs in words: whole counts of workers, and a budget plan that says what it spent and what stopped it.
import { describe, it, expect } from 'vitest';
import { readFileSync } from 'node:fs';

globalThis.window = globalThis.window || globalThis;
for (const f of ['./ui.js', './delivery.js']) {
  // eslint-disable-next-line no-eval
  eval(readFileSync(new URL(f, import.meta.url), 'utf8'));
}
const D = window.EffDelivery;

const d = {
  places: 1,
  reached: 17512129,
  flws: 14594,
  flws_all: 29188,
  llos: 117,
  flw_months: 58376,
  people_5y: 35024258,
  people_10y: 56914419.25,
  usd_year: 64e6,
  usd_5y: 320e6,
  usd_10y: 640e6,
};

describe('count', () => {
  it('writes workers in full, not rounded to thousands', () => {
    expect(D.count(14594)).toBe('14,594');
    expect(D.count(null)).toBe('–');
  });
});

describe('tileTexts', () => {
  it('gives FLWs, LLOs, people and dollars over years', () => {
    const t = D.tileTexts(d);
    expect(t.map((x) => x[0])).toEqual(['14,594', '117', '56.9M', '$640M']);
    expect(t[0][1]).toContain('29,188 across all rounds');
    expect(t[2][1]).toContain('35.0M over 5');
    expect(t[3][1]).toContain('$64.0M a year');
  });
  it('speaks of rounds only for a scenario with the Child Health Campaign in it', () => {
    expect(D.tileTexts(d, ['chc'])[0][1]).toContain(
      'Child Health Campaign: in a round',
    );
    const kc = D.tileTexts({ ...d, flws_all: d.flws }, ['kc'])[0][1];
    expect(kc).not.toMatch(/CHC|round/);
    expect(kc).toContain('FLWs needed');
  });
  it('has nothing to say with nothing reached', () => {
    expect(D.tileTexts({ places: 0 })).toEqual([]);
    expect(D.tileTexts(null)).toEqual([]);
  });
});

describe('llos', () => {
  it('sets what a country needs beside what the LLO Directory lists', () => {
    expect(
      D.llos({ delivery: d, llo_directory: { listed: 121, used: 21 } }),
    ).toBe(
      '117 LLOs needed · 121 listed in the LLO Directory, 21 have used Connect',
    );
    expect(D.llos({ delivery: d, llo_directory: null })).toContain(
      'none listed',
    );
  });
});

describe('budgetText', () => {
  const p = (binds, unspent) => ({
    totals: { people: 2e7 },
    budget: { usd: 1e8, spent: 1e8 - unspent, unspent, binds },
  });
  it('says what the budget bought', () => {
    expect(D.budgetText(p('budget', 0), 'children under 5')).toBe(
      'Spend $100M a year: it reaches 20.0M children under 5, spending $100M.',
    );
  });
  it('says when the places or a people target stopped it first', () => {
    expect(D.budgetText(p('capacity', 4e7), 'births')).toContain(
      '$40.0M is left unspent',
    );
    expect(D.budgetText(p('target', 4e7), 'births')).toContain(
      'people target is met first',
    );
    expect(D.budgetText({ totals: {} }, 'x')).toBe('');
  });
});
