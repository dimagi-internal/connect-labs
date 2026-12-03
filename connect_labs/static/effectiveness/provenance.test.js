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
      text: '2 countries · whole countries',
      how: 'the countries named',
    },
    summary: { changed: 1 },
    areas: [
      {
        key: 'baseline',
        title: 'Baseline',
        hint: 'How big the problem is',
        changed: 1,
        reads: [
          {
            label: 'Mortality',
            value: 'UN estimate (IGME 2024) (the models’ own)',
            changed: false,
          },
          {
            label: 'Kangaroo Care risk by place',
            value: 'The model’s 13% everywhere',
            model_value: 'Scaled to the place (Labs)',
            changed: true,
            control: 'place_risk',
          },
        ],
      },
      {
        key: 'counterfactual',
        title: 'Counterfactual',
        hint: 'What happens without the programme',
        changed: 0,
        reads: [{ label: 'Funging', value: '1.000 (model)', changed: false }],
      },
      { key: 'other', title: 'Other assumptions', changed: 0, reads: [] },
    ],
    plan: { title: 'Plan', changes: [] },
  },
};

describe('the summary, by area', () => {
  it('says the programme, the places, then each CEA area; Other and the Plan only when they change something', () => {
    const lines = P.summary(described, D);
    expect(lines.map((l) => l.key)).toEqual([
      'programmes',
      'places',
      'baseline',
      'counterfactual',
    ]);
    expect(lines[0]).toMatchObject({
      title: 'Programme',
      text: 'Kangaroo Care',
    });
    expect(lines[1].text).toBe('2 countries · whole countries');
    expect(lines[2].reads.map((x) => x.label)).toEqual([
      'Mortality',
      'Kangaroo Care risk by place',
    ]);
    const withPlan = JSON.parse(JSON.stringify(described));
    withPlan.description.plan.changes = [
      {
        label: 'Target',
        value: '1,000,000 people',
        changed: true,
        control: 'target',
      },
    ];
    expect(P.summary(withPlan, D).map((l) => l.key)).toContain('plan');
  });
  it('says how places were chosen when it was by burden', () => {
    const by = JSON.parse(JSON.stringify(described));
    by.description.places.how = 'where Newborn deaths is at least 20';
    expect(P.summary(by, D)[1].text).toBe(
      '2 countries · whole countries, chosen where Newborn deaths is at least 20',
    );
  });
  it('says the full programme name, never its code or "Connect …"', () => {
    expect(
      P.programmes({ models: [{ model: 'chc' }, { model: 'kc' }] }, D),
    ).toEqual(['Child Health Campaign', 'Kangaroo Care']);
  });
});

describe("where each area's figures come from", () => {
  it("lists the programme's own assumptions of one area with value, this scenario's change and source", () => {
    expect(P.assumptions(r, D, 'kc', 'effectiveness').map((x) => x[0])).toEqual(
      ['Fall in newborn deaths', 'Internal validity'],
    );
    expect(
      P.assumptions(r, D, 'kc', 'counterfactual').map((x) => x[0]),
    ).toEqual(['Funging']);
    const a = P.assumptions(r, D, 'kc');
    expect(a[0]).toEqual([
      'Cost per small baby',
      '$60.00',
      '$45.00',
      "Connect's 2026 price",
    ]);
    expect(a[2][1]).toBe('13.0%');
    expect(P.sources('other', r, D)).toBe(null);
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
