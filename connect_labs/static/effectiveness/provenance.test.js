// What a scenario is and where its numbers come from: the words, without the DOM.
import { describe, it, expect } from 'vitest';
import { readFileSync } from 'node:fs';

globalThis.window = globalThis.window || globalThis;
for (const f of ['./ui.js', './provenance.js']) {
  // eslint-disable-next-line no-eval
  eval(readFileSync(new URL(f, import.meta.url), 'utf8'));
}
const P = window.EffProvenance;

const D = {
  models_url: '/labs/cea/models/',
  model_version: { label: 'Live models', commit: '3f012ac70d8b' },
  models: {
    kc: {
      label: 'Kangaroo Care',
      inputs: [
        {
          key: 'cost',
          label: 'Cost per small baby',
          value: '60.0',
          format: '"$"#,##0.00',
          group: 'cost',
          where: "Connect's 2026 price",
        },
        {
          key: 'effect',
          label: 'Fall in newborn deaths',
          value: '0.2',
          format: '0.0%',
          group: 'effectiveness',
          where: 'Two trials',
        },
        {
          key: 'post_ref',
          label: 'Baseline risk',
          value: '0.13',
          format: '0.0%',
          group: 'baseline',
          where: 'Connect data',
        },
        {
          key: 'iv',
          label: 'Internal validity',
          value: '0.8',
          format: '0.00',
          group: 'effectiveness',
          where: 'GiveWell',
        },
        {
          key: 'funging',
          label: 'Funging',
          value: '1',
          format: '0.000',
          group: 'counterfactual',
          where: 'GiveWell',
        },
      ],
    },
    chc: { label: 'Connect Child Health Campaign', inputs: [] },
  },
  counts: {
    short: 'WorldPop 2020–22',
    people: 'People: WorldPop.',
    births: 'Births: derived.',
    lbw: 'Low-birthweight births: UNICEF-WHO.',
    by_model: {
      kc: {
        measure: 'births_lbw',
        label: 'Annual low-birthweight births',
        noun: 'low-birthweight newborns',
      },
    },
  },
};

const r = {
  grain: 'country',
  selection: { countries: 2, places: 2 },
  models: [
    {
      model: 'kc',
      overrides: { cost: 45 },
      dials: { reach: 50, effect: 100 },
      judgement: { baseline: 'UN estimate (IGME 2024)' },
      // Benin's input is a published figure, so the judgement names the baseline
      rows: [
        {
          name: 'Benin',
          country: 'Benin',
          regional_proxy: false,
          baseline_inputs: [
            {
              key: 'post_ref',
              value: 0.13,
              source: 'igme',
              release: 'connect-cea-models 1.0',
              method: 'latest',
              how: "the model's 13%",
            },
          ],
          source_bracket: {
            text: '10.3x using the UN estimate (IGME 2024). Another published estimate gives 8.1x.',
          },
        },
        {
          name: 'Somalia',
          country: 'Somalia',
          regional_proxy: true,
          births_off: true,
          births_vs_wpp: 0.8,
          baseline_inputs: [],
        },
      ],
    },
  ],
};

describe('facts', () => {
  const described = {
    ...r,
    description: {
      programmes: [{ key: 'kc', name: 'Kangaroo Care' }],
      programmes_text: 'Kangaroo Care',
      places: {
        countries: ['Benin', 'Somalia'],
        count: 2,
        places: null,
        grain_text: 'whole countries',
      },
      areas: [
        {
          key: 'baseline',
          title: 'Baseline',
          reads: [
            {
              label: 'Mortality',
              value: 'UN estimate (IGME 2024) (the models’ own)',
            },
            { label: 'Baseline risk', value: '13.0%, the same everywhere' },
            {
              label: 'Kangaroo Care risk by place',
              value: 'The model’s 13% everywhere',
              model_value: 'Scaled to the place (Labs)',
            },
          ],
        },
        { key: 'other', title: 'Other assumptions', reads: [] },
      ],
      plan: {
        changes: [{ label: 'Target', value: '1,000,000 people' }],
      },
    },
  };
  it('names the programme, the countries, the grain, each CEA area and the models', () => {
    const f = Object.fromEntries(P.facts(described, D));
    expect(f.Programme).toBe('Kangaroo Care');
    expect(f.Countries).toBe('2: Benin, Somalia');
    expect(f.Places).toBe('whole countries');
    expect(f.Baseline).toBe(
      'Mortality: UN estimate (IGME 2024) (the models’ own); Baseline risk: 13.0%, the same everywhere; ' +
        'Kangaroo Care risk by place: The model’s 13% everywhere (model: Scaled to the place (Labs))',
    );
    expect('Other assumptions' in f).toBe(false); // nothing to say there
    expect(f.Plan).toBe('Target: 1,000,000 people');
    expect(f.Models).toBe('Live models (connect-cea-models @ 3f012ac)');
  });
  it('names the regions a country was narrowed to, as every page names a place set', () => {
    const f = Object.fromEntries(
      P.facts(
        {
          ...described,
          selection: {
            ...(described.selection || {}),
            places_asked: {
              text: 'Nigeria: Kano, Kaduna',
              regions: [{ id: 'NGA:a' }, { id: 'NGA:b' }],
            },
          },
          description: {
            ...described.description,
            places: {
              ...described.description.places,
              countries: [],
              count: 1,
            },
          },
        },
        D,
      ),
    );
    expect(f.Countries).toBe('1: Nigeria: Kano, Kaduna');
  });
  it('falls back to the rows when an answer carries no description', () => {
    const f = Object.fromEntries(P.facts(r, D));
    expect(f.Programme).toBe('Kangaroo Care');
    expect(f.Countries).toBe('2: Benin, Somalia');
  });
  it('says the full programme name, never its code or "Connect …"', () => {
    expect(
      P.programmes({ models: [{ model: 'chc' }, { model: 'kc' }] }, D),
    ).toEqual(['Child Health Campaign', 'Kangaroo Care']);
  });
});

describe('the baseline in words', () => {
  it("says the model's own figure when every place uses it, not a source it does not use", () => {
    const off = JSON.parse(JSON.stringify(r));
    off.models[0].rows[0].baseline_inputs[0].method = 'model';
    off.models[0].rows[0].baseline_inputs[0].how =
      "the model's 13% (risk by place off)";
    expect(P.summaryLine(off, D)).toContain(
      "Mortality: the model's 13% (risk by place off)",
    );
  });
});

describe('the panel', () => {
  it('sums itself up in one line', () => {
    expect(P.summaryLine(r, D)).toBe(
      'Mortality: UN estimate (IGME 2024); programme assumptions: the models’ own, 1 changed in this scenario; counts: WorldPop 2020–22',
    );
  });
  it("lists the programme's deciding assumptions with value, this scenario's change and source", () => {
    const a = P.assumptions(r, D, 'kc');
    expect(a.map((x) => x[0])).toEqual([
      'Cost per small baby',
      'Fall in newborn deaths',
      'Baseline risk',
      'Internal validity',
    ]);
    expect(a[0]).toEqual([
      'Cost per small baby',
      '$60.00',
      '$45.00',
      "Connect's 2026 price",
    ]);
    expect(a[2][1]).toBe('13.0%');
  });
  it('gives every baseline input behind each place, and the bracket of other estimates', () => {
    expect(P.placeInputs(r, D)).toEqual([
      [
        'Benin',
        'Baseline risk',
        '13.0%',
        'igme',
        'connect-cea-models 1.0',
        'latest',
        "the model's 13%",
      ],
    ]);
    expect(P.brackets(r)).toEqual([
      [
        'Benin',
        '10.3x using the UN estimate (IGME 2024). Another published estimate gives 8.1x.',
      ],
    ]);
  });
  it('says where the counts come from and which places are less sure', () => {
    const n = P.countNotes(r, D);
    expect(n).toContain('Low-birthweight births: UNICEF-WHO.');
    expect(n.join(' ')).toContain(
      'regional low-birthweight rate (no national one): Somalia',
    );
    expect(n.join(' ')).toContain('Somalia (80% of the UN’s)');
  });
});
