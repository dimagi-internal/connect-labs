// The pure parts of the stances panel: the stated range, a place's source spread and the stances line.
import { describe, it, expect } from 'vitest';
import { readFileSync } from 'node:fs';

globalThis.window = globalThis.window || globalThis;
for (const f of ['./ui.js', './stances.js']) {
  // eslint-disable-next-line no-eval
  eval(readFileSync(new URL(f, import.meta.url), 'utf8'));
}
const S = window.EffStances;

describe('rangeText', () => {
  it('writes the two ends in the format of the point', () => {
    expect(S.rangeText({ low: 5.33, high: 18 })).toBe('range 5.3x to 18.0x');
    expect(S.rangeText({ low: 640, high: 1440 }, String)).toBe(
      'range 640 to 1440',
    );
  });
  it('says nothing where there is no range', () => {
    expect(S.rangeText(null)).toBe('');
  });
});

describe('spreadLines', () => {
  it('gives the result under each source, naming the release', () => {
    const row = {
      source_spread: [
        {
          source: 'default',
          short: 'UN IGME',
          release: 'UN IGME / CA CODE 2024',
          value: 157.7,
          multiple: 9.93,
          exact: true,
        },
        {
          source: 'ihme',
          short: 'IHME GBD',
          release: 'IHME GBD 2023',
          value: 44.9,
          multiple: 4.84,
          exact: true,
        },
      ],
    };
    expect(S.spreadLines(row)).toEqual([
      'UN IGME: 157.7 → 9.9x',
      'IHME GBD (IHME GBD 2023): 44.9 → 4.8x',
    ]);
    expect(S.spreadLines({})).toEqual([]);
  });
});

describe('used', () => {
  it('lists the stances a scenario takes, or says it takes the models as published', () => {
    expect(S.used({ stances: { used: ['Funging: Harmonised at 1.0'] } })).toBe(
      'Stances: Funging: Harmonised at 1.0',
    );
    expect(S.used({ stances: { used: [] } })).toBe(
      'Stances: the models as published',
    );
  });
});

describe('effectText', () => {
  it('gives each option its effect on each model, or says it is per place', () => {
    const st = {
      effects: {
        mbw: [
          { option: 'model', multiple: 14.6, change_pct: 0 },
          { option: '1', multiple: 7.3, change_pct: -50 },
          { option: 'richmond', multiple: null, per_place: true },
        ],
      },
    };
    expect(S.effectText(st, '1')).toBe('MBW -50%');
    expect(S.effectText(st, 'richmond')).toBe('MBW per place');
    expect(S.effectText(st, 'model')).toBe('');
  });
});
