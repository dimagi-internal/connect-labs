// The pure parts of the chosen-inputs panel: the stated range, a place's source spread and the inputs-changed line.
import { describe, it, expect } from 'vitest';
import { readFileSync } from 'node:fs';

globalThis.window = globalThis.window || globalThis;
for (const f of ['./ui.js', './choices.js']) {
  // eslint-disable-next-line no-eval
  eval(readFileSync(new URL(f, import.meta.url), 'utf8'));
}
const S = window.EffChoices;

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
  it('gives the result under each source, naming the release, its interval and what is kept out', () => {
    const row = {
      source_spread: [
        {
          source: 'igme',
          short: 'UN IGME',
          release: 'UN IGME / CA CODE 2024',
          values: { deaths: 157.7 },
          value: 157.7,
          multiple: 9.93,
          exact: true,
        },
        {
          source: 'gbd',
          short: 'IHME GBD 2023',
          release: 'IHME GBD 2023',
          values: { deaths: 44.859 },
          value: 44.859,
          multiple: 4.84,
          multiple_low: 3.7,
          multiple_high: 6.9,
          exact: true,
        },
        {
          source: 'givewell',
          short: 'GiveWell',
          release: 'GiveWell ORS and zinc model (IHME GBD 2019)',
          values: { deaths: 395.5 },
          value: 395.5,
          multiple: 20.46,
          superseded: true,
          exact: true,
        },
      ],
    };
    expect(S.spreadLines(row)).toEqual([
      'UN IGME (UN IGME / CA CODE 2024): 157.7 → 9.9x',
      'IHME GBD 2023: 44.9 → 4.8x (3.7x to 6.9x)',
      'GiveWell (GiveWell ORS and zinc model (IHME GBD 2019)): 395.5 → 20.5x · superseded, not in the range',
    ]);
    expect(S.spreadLines({})).toEqual([]);
  });

  it('names each part of a matched pair', () => {
    const row = {
      source_spread: [
        {
          source: 'gbd',
          short: 'IHME GBD 2023',
          release: 'IHME GBD 2023',
          values: { nmr: 28.47, imr: 50.392 },
          multiple: 18.79,
        },
      ],
    };
    expect(S.spreadLines(row)).toEqual([
      'IHME GBD 2023: nmr 28.5, imr 50.4 → 18.8x',
    ]);
  });
});

describe('bracketText and baselinePatch', () => {
  it('reads the bracket line a row carries', () => {
    const text =
      '9.9x using the UN estimate (IGME 2024). Other published estimates give 4.8x to 9.3x.';
    expect(S.bracketText({ source_bracket: { text } })).toBe(text);
    expect(S.bracketText({})).toBe('');
  });

  it('sets every baseline key or clears it, and drops an old source key', () => {
    expect(
      S.baselinePatch({
        params: { baseline_method: 'average', sources: 'igme,gbd' },
      }),
    ).toEqual({
      baseline_method: 'average',
      sources: 'igme,gbd',
      baseline_year: null,
      source: null,
    });
    expect(S.baselinePatch({ params: {} })).toEqual({
      baseline_method: null,
      sources: null,
      baseline_year: null,
      source: null,
    });
  });
});

describe('used', () => {
  it('lists the chosen inputs a scenario changes, or says it takes the models as published', () => {
    expect(S.used({ choices: { used: ['Funging: Harmonised at 1.0'] } })).toBe(
      'Inputs changed: Funging: Harmonised at 1.0',
    );
    expect(S.used({ choices: { used: [] } })).toBe(
      'Inputs: the models as published',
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

describe('optionText', () => {
  it("marks the model's own as the default and an adopted alternative as changing nothing", () => {
    const stance = {
      default: 'model',
      options: [
        { key: 'model', label: "The model's own (12.6%)" },
        { key: 'all6', label: 'All 6 trials, 16%' },
        { key: 'home', label: 'Home-based trials, 12.6%', same_as_model: true },
      ],
      effects: { mbw: [{ option: 'all6', multiple: 19.7, change_pct: 27 }] },
    };
    expect(S.optionText(stance, stance.options[0])).toBe(
      "The model's own (12.6%) (default)",
    );
    expect(S.optionText(stance, stance.options[2])).toBe(
      'Home-based trials, 12.6% · the model now uses this',
    );
    expect(S.optionText(stance, stance.options[1])).toContain(
      'All 6 trials, 16%',
    );
  });
});
