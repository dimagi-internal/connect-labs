// The pure parts of the results view: how a place is named and its risk explained, and how rows become places.
import { describe, it, expect } from 'vitest';
import { readFileSync } from 'node:fs';

globalThis.window = globalThis.window || globalThis;
for (const f of ['./ui.js', './marketview.js']) {
  // eslint-disable-next-line no-eval
  eval(readFileSync(new URL(f, import.meta.url), 'utf8'));
}
const MV = window.EffMarketView;

const row = (o) => ({
  key: 'k',
  name: 'Kano',
  country: 'Nigeria',
  market_usd: 100,
  planned: 0,
  multiple: 10,
  clears_bar: true,
  partial: false,
  risk_basis: 'place',
  measure: 40,
  measure_country: 30,
  measure_how: 'Kano, igme_subnational 2021',
  far_from_country: false,
  ...o,
});

describe('mult and pct', () => {
  it('give one decimal, so 10.3x and 15.5x are not both "10x"', () => {
    expect(MV.mult(10.3)).toBe('10.3x');
    expect(MV.mult(15.47)).toBe('15.5x');
    expect(MV.mult(null)).toBe('–');
  });
  it('write a share as a percent', () => {
    expect(MV.pct(0.1768)).toBe('17.7%');
    expect(MV.pct(0.5, 0)).toBe('50%');
    expect(MV.pct(null)).toBe('–');
  });
});

describe('placeLabel', () => {
  it('names a territory with its country and a country once', () => {
    expect(MV.placeLabel({ name: 'Kano', country: 'Nigeria' })).toBe(
      'Kano, Nigeria',
    );
    expect(MV.placeLabel({ name: 'Nigeria', country: 'Nigeria' })).toBe(
      'Nigeria',
    );
  });
});

describe('riskTitle', () => {
  it("says whose figure it is, its country's beside it and where it came from", () => {
    const t = MV.riskTitle(row());
    expect(t).toContain('40.0');
    expect(t).toContain('its country: 30.0');
    expect(t).toContain('igme_subnational 2021');
    expect(t).not.toContain('check the source');
  });
  it("tells a reader to check the source when the figure is far from its country's", () => {
    expect(
      MV.riskTitle(row({ far_from_country: true, measure: 70 })),
    ).toContain('check the source');
  });
  it("says the model's own figure was used when the place had none", () => {
    expect(MV.riskTitle(row({ risk_basis: 'model' }))).toContain(
      "the model's own figure",
    );
  });
});

describe('regions below the threshold', () => {
  const x = row({ name: 'Lagos', below_threshold: true, chosen_on: 69.04 });
  const r = {
    selection: { threshold: 80 },
    models: [
      { model: 'chc', rows: [row()], below_threshold: [x] },
      { model: 'kc', rows: [row()] },
    ],
  };
  it('are read from each programme that has some', () => {
    expect(MV.belowThreshold(r)).toEqual([{ m: 'chc', x }]);
  });
  it('say they are in no total, with their figure and the cutoff', () => {
    expect(MV.belowLabel(x, r)).toBe(
      ' (below the cutoff, not in the totals: 69.0 against 80)',
    );
  });
  it('are not counted when places are added up', () => {
    expect(Object.keys(MV.byPlace(r))).toEqual(['k']);
  });
});

describe('regions with no survey figure', () => {
  const gap = (over) => ({
    country: 'Cameroon',
    regions: 1,
    of: 10,
    counted: true,
    uncounted: [],
    ...over,
  });
  it('are marked on their own row', () => {
    expect(MV.unsurveyedLabel(row({ sized_at: 'unsurveyed_region' }))).toBe(
      " (no survey figure: country's figures)",
    );
    expect(MV.unsurveyedLabel(row())).toBe('');
  });
  it('are said to be counted when they are', () => {
    expect(MV.surveyGaps({ without_survey: [gap()] })).toEqual([
      "Regions with no survey figure are counted at their country's figures: Cameroon (1 of 10).",
    ]);
  });
  it('warn that a total is too low when they are not', () => {
    const lines = MV.surveyGaps({
      without_survey: [gap({ counted: false, uncounted: ['South-West'] })],
    });
    expect(lines).toHaveLength(1);
    expect(lines[0]).toContain('Incomplete');
    expect(lines[0]).toContain('Cameroon (1 of 10)');
  });
  it('say nothing when there are none', () => {
    expect(MV.surveyGaps({})).toEqual([]);
  });
});

describe('byPlace', () => {
  const result = {
    models: [
      {
        model: 'chc',
        noun: 'children',
        rows: [row({ key: 'a', market_usd: 100, multiple: 8, planned: 5 })],
      },
      {
        model: 'kc',
        noun: 'newborns',
        rows: [
          row({
            key: 'a',
            market_usd: 50,
            multiple: 12,
            clears_bar: false,
            planned: 7,
          }),
          row({ key: 'b', market_usd: null, multiple: null }),
        ],
      },
    ],
  };
  it('adds a place up across programmes: market and plan together, the best multiple and who gives it', () => {
    const a = MV.byPlace(result).a;
    expect(a.market_usd).toBe(150);
    expect(a.planned).toBe(12);
    expect(a.best).toEqual({ model: 'kc', multiple: 12 });
    expect(a.clears).toBe(true);
    expect(a.rows).toHaveLength(2);
  });
  it('leaves a place with no figures without a market or a best', () => {
    const b = MV.byPlace(result).b;
    expect(b.market_usd).toBeNull();
    expect(b.best).toBeNull();
  });
});

describe('coverageCaption', () => {
  it('counts the countries asked for when some were named, not 55 African ones', () => {
    const r = {
      link: { iso: 'NER,IND,PAK' },
      selection: { countries: 3, africa_total: 55 },
    };
    expect(MV.coverageCaption(r)).toBe(
      'of the 3 countries asked for have data',
    );
  });
  it('counts a country named by its regions as asked for, once', () => {
    const r = {
      link: { iso: 'KEN', regions: 'NGA:a,NGA:b' },
      selection: { countries: 2, africa_total: 55 },
    };
    expect(MV.coverageCaption(r)).toBe(
      'of the 2 countries asked for have data',
    );
  });
  it('speaks of Africa only when no country was named', () => {
    expect(
      MV.coverageCaption({
        link: {},
        selection: { countries: 40, africa_total: 55 },
      }),
    ).toBe('of 55 African countries have data');
  });
});

describe('sources', () => {
  const spread = [
    { source: 'igme', multiple: 9.7 },
    { source: 'gbd', multiple: 6.4 },
    { source: 'givewell', multiple: 12, superseded: true },
    { source: 'who_ghe', multiple: 10.2, shown_only: true },
  ];
  it('puts the UN and the IHME result side by side, with the lower, and leaves the other figures out', () => {
    expect(MV.sources({ source_spread: spread })).toMatchObject({
      un: 9.7,
      ihme: 6.4,
      lowest: 6.4,
    });
  });
  it('gives the one it has when a place has only one, and nothing when it has none', () => {
    expect(MV.sources({ source_spread: [spread[0]] })).toMatchObject({
      un: 9.7,
      ihme: null,
      lowest: 9.7,
    });
    expect(MV.sources({})).toMatchObject({
      un: null,
      ihme: null,
      lowest: null,
    });
  });
});

describe('sourceHeading', () => {
  const at = (un, ihme) => ({
    source_spread: [
      { source: 'igme', multiple: 9, year: un },
      { source: 'gbd', multiple: 7, year: ihme },
    ],
  });
  it("names a source's data year, so a reader knows how old each figure is", () => {
    expect(MV.sourceHeading('UN', 'un', [at(2024, 2023)])).toBe('UN 2024');
    expect(MV.sourceHeading('IHME', 'ihme', [at(2024, 2023)])).toBe(
      'IHME 2023',
    );
  });
  it('gives the span when the rows differ, and the bare name when none has a year', () => {
    expect(MV.sourceHeading('UN', 'un', [at(2024, 2023), at(2021, 2023)])).toBe(
      'UN 2021 to 2024',
    );
    expect(MV.sourceHeading('UN', 'un', [{}])).toBe('UN');
  });
});
