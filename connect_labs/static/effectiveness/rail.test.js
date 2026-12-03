// @vitest-environment happy-dom
// The settings rail (./rail.js) and the summary above it (./provenance.js drawSummary): the rail's sections are the
// server's (effectiveness/tests/rail_contract.json is every page's describe.rail(page), held to it by test_rail.py),
// every setting in any of them
// has a control, a line of the summary leads to its control, and the places are the shared area picker's.
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

function load(path) {
  // eslint-disable-next-line no-eval
  window.eval(readFileSync(new URL(path, import.meta.url), 'utf8'));
}
for (const f of [
  './ui.js',
  './scenario.js',
  './stances.js',
  './dials.js',
  './provenance.js',
  './rail.js',
])
  load(f);

const HERE = dirname(fileURLToPath(import.meta.url));
// every page's rail ({market, implementation}); Market size's is the one these tests draw
const RAILS = JSON.parse(
  readFileSync(
    join(HERE, '../../effectiveness/tests/rail_contract.json'),
    'utf8',
  ),
);
const RAIL = RAILS.market;

const input = (key, label, group, value) => ({
  key,
  label,
  group,
  value,
  format: '0.0%',
  where: 'a source',
});

function data() {
  return {
    rail: RAIL,
    models_url: '/labs/cea/models/',
    state: {
      models: ['mbw'],
      indicator: 'all',
      threshold: null,
      iso: 'NGA',
      regions: [],
      bar: 1,
      grain: 'country',
      dials: {
        mbw: { extra: 0, effect: 100, reach: 100 },
        kc: { extra: 0, effect: 100, reach: 50 },
      },
      overrides: {},
    },
    bar: 1,
    models: {
      mbw: {
        label: 'Mum and Baby Wellness',
        noun: 'mother and baby pairs',
        inputs: [
          input('nmr', 'Newborn mortality', 'baseline', 0.02),
          input('ebf', 'Exclusive breastfeeding', 'counterfactual', 0.4),
          input('diarr_red', 'Fall in diarrhoea', 'effectiveness', 0.16),
          input('cost', 'Cost', 'cost', 10),
        ],
      },
      kc: {
        label: 'Kangaroo Care',
        noun: 'small babies',
        inputs: [input('post_ref', 'Baseline risk', 'baseline', 0.13)],
      },
    },
    indicators: [
      { key: 'all', label: 'Everywhere', threshold: null },
      { key: 'nmr', label: 'Newborn deaths', threshold: 20 },
    ],
    dials: [
      { key: 'extra', label: 'Extra cost', unit: '$', default: 0 },
      { key: 'effect', label: 'Effect', unit: '%', default: 100 },
      { key: 'reach', label: 'Reach', unit: '%', default: 100 },
    ],
    dial_defaults: {
      mbw: { extra: 0, effect: 100, reach: 100 },
      kc: { extra: 0, effect: 100, reach: 50 },
    },
    caps: [
      { key: 'max_conflict', label: 'Conflict', unit: '%', hint: 'A ceiling.' },
    ],
    place_risk: {
      kc: { input: 'post_ref', label: 'newborn mortality' },
    },
    grains: ['country', 'territory'],
    area_picker: {
      countries: [{ alpha3: 'NGA', name: 'Nigeria' }],
      regions_url: '/labs/cea/market/regions/',
      all_text: 'All of Africa',
    },
    description: { areas: [], plan: { changes: [] }, summary: {} },
  };
}

// What an answer carries for the rail: its judgement calls and its description.
const STANCES = {
  stances: [
    'confidence',
    'mbw_effect',
    'later',
    'gap',
    'funging',
    'kc_place_risk',
  ].map((key) => ({
    key,
    link_key: key === 'kc_place_risk' ? 'place_risk' : 'st.' + key,
    label: key,
    what: '',
    in_play: key !== 'kc_place_risk',
    options: [
      { key: 'a', label: 'A' },
      { key: 'b', label: 'B' },
    ],
    default: 'a',
    current: key === 'mbw_effect' ? 'b' : 'a',
    changed: key === 'mbw_effect',
    raised: '',
    decided: '',
    effects: {},
  })),
  repeat_enrol: { link_key: 'st.repeat_enrol', value: 0.5, default: 0.5 },
  baseline: {
    choices: [{ key: 'latest', label: 'Most recent', params: {} }],
    current: 'latest',
    label: 'Most recent',
    method: 'latest',
    inputs: { mbw: 'nmr' },
    default: true,
  },
  range: { link_key: 'range', pct: 20, default: 20 },
  used: [],
};
const DESCRIPTION = {
  programmes: [{ key: 'mbw', name: 'Mum and Baby Wellness' }],
  programmes_text: 'Mum and Baby Wellness',
  places: {
    countries: ['Nigeria'],
    count: 1,
    text: '1 country · whole countries',
  },
  summary: { changed: 2 },
  areas: [
    { key: 'baseline', title: 'Baseline', changed: 0, reads: [] },
    { key: 'counterfactual', title: 'Counterfactual', changed: 0, reads: [] },
    {
      key: 'effectiveness',
      title: 'Effectiveness',
      hint: 'How much the programme changes it',
      changed: 2,
      reads: [
        {
          label: 'MBW effect size: which trials',
          value: 'Home-based trials, 12.6%',
          model_value: 'All 6 trials, 16%',
          changed: true,
          control: 'st.mbw_effect',
        },
        {
          label: 'Effect',
          value: '80% of the model’s',
          model_value: '100%',
          changed: true,
          control: 'mbw_effect',
        },
      ],
    },
    {
      key: 'cost',
      title: 'Cost',
      changed: 0,
      reads: [
        {
          label: 'Cost',
          value: '$10.00 per mother and baby pair, all visits',
          model_value: null,
          changed: false,
        },
      ],
    },
    { key: 'other', title: 'Other assumptions', changed: 0, reads: [] },
  ],
  plan: { title: 'Plan', changes: [] },
};
const answer = () => ({
  models: [{ model: 'mbw', overrides: {}, rows: [] }],
  stances: STANCES,
  description: DESCRIPTION,
});

let picker;
beforeEach(() => {
  document.body.innerHTML = '<div id="sum"></div><div id="controls"></div>';
  picker = null;
  // Labs' shared picker, as the page loads it: the rail hands it the scenario's places and takes its changes.
  window.AreaPicker = {
    create: vi.fn((opts) => {
      picker = opts;
      return { value: () => opts.value };
    }),
    renderChips: vi.fn((el, value) => {
      el.textContent = (value.countries || []).join(', ');
    }),
  };
  window.history.replaceState(null, '', '/labs/cea/workspace/');
});

function setup() {
  const D = data();
  const scn = window.EffScenario.create(D);
  const rail = window.EffRail.mount(
    document.getElementById('controls'),
    scn,
    D,
  );
  return { D, scn, rail };
}

describe('the rail is the server’s areas', () => {
  it('has a control for every setting the server places in a section, on every page', () => {
    for (const sec of Object.values(RAILS).flat())
      for (const key of sec.settings)
        expect(key in window.EffRail.CONTROL_OF, key).toBe(true);
  });

  it('draws one section per area, in the server’s order, titled and hinted as the server says', () => {
    setup();
    const secs = [...document.querySelectorAll('details.area')];
    expect(secs.map((s) => s.dataset.area)).toEqual(RAIL.map((s) => s.key));
    expect(secs.map((s) => s.querySelector('.area-title').textContent)).toEqual(
      RAIL.map((s) => s.title),
    );
    expect(secs[2].querySelector('.area-hint').textContent).toBe(RAIL[2].hint);
  });

  it('puts each control in the section of its area and nowhere else', () => {
    const { rail } = setup();
    rail.draw(answer());
    const where = (sel) => [
      ...new Set(
        [...document.querySelectorAll(sel)].map(
          (el) => el.closest('details.area').dataset.area,
        ),
      ),
    ];
    expect(where('[data-control="models"]')).toEqual(['programmes']);
    expect(where('[data-control="iso"]')).toEqual(['places']);
    expect(where('[data-control="indicator"]')).toEqual(['places']);
    expect(where('[data-control="grain"]')).toEqual(['places']);
    expect(where('[data-control="baseline_method"]')).toEqual(['baseline']);
    expect(where('[data-control="trust"]')).toEqual(['baseline']);
    expect(where('[data-control="st.funging"]')).toEqual(['counterfactual']);
    expect(where('[data-control="i.mbw.ebf"]')).toEqual(['counterfactual']);
    expect(where('[data-control="mbw_effect"]')).toEqual(['effectiveness']);
    expect(where('[data-control="st.mbw_effect"]')).toEqual(['effectiveness']);
    expect(where('[data-control="st.confidence"]')).toEqual(['effectiveness']);
    expect(where('[data-control="mbw_extra"]')).toEqual(['cost']);
    expect(where('[data-control="mbw_reach"]')).toEqual(['cost']);
    expect(where('[data-control="cost_basis"]')).toEqual(['cost']);
    expect(where('[data-control="bar"]')).toEqual(['other']);
    expect(where('[data-control="range"]')).toEqual(['other']);
    expect(where('[data-control="target"]')).toEqual(['plan']);
    expect(where('[data-control="max_conflict"]')).toEqual(['plan']);
    // the effect dial comes before the judgement calls of its area
    const eff = document.querySelector(
      '[data-area="effectiveness"] .rail-body',
    );
    expect(eff.firstElementChild.dataset.slot).toBe('dial:effect');
  });

  it('badges each section with what the answer’s description says it changes', () => {
    const { rail } = setup();
    rail.draw(answer());
    const badge = (k) => document.querySelector(`[data-area="${k}"] .badge`);
    expect(badge('effectiveness').textContent).toBe('2 changed from the model');
    expect(badge('cost').hidden).toBe(true);
    expect(
      document.querySelector('[data-testid="rail-status"]').textContent,
    ).toContain('2 settings differ from the models as published');
  });
});

describe('the summary leads to the controls', () => {
  it('opens the area and focuses the control a changed value is set by', () => {
    const { D, scn, rail } = setup();
    rail.draw(answer());
    const sum = document.getElementById('sum');
    window.EffProvenance.drawSummary(sum, answer(), D, {
      places: scn.places(),
      onPick: rail.focus,
    });
    // no controls in the summary: only links to them
    expect(sum.querySelectorAll('input, select').length).toBe(0);
    const eff = document.querySelector(
      'details.area[data-area="effectiveness"]',
    );
    eff.removeAttribute('open');
    const read = [...sum.querySelectorAll('.read.chg')].find((b) =>
      b.textContent.startsWith('Effect:'),
    );
    expect(read.textContent).toBe('Effect: 80% of the model’s (model: 100%)');
    read.click();
    expect(eff.open).toBe(true);
    expect(document.activeElement.getAttribute('data-control')).toBe(
      'mbw_effect',
    );
    // a line's title opens its area at its first control
    sum.querySelector('.area-link[data-area="cost"]').click();
    expect(document.querySelector('details.area[data-area="cost"]').open).toBe(
      true,
    );
    expect(document.activeElement.getAttribute('data-control')).toBe(
      'mbw_extra',
    );
  });

  it('says an unchanged value plainly and a change beside the model’s, highlighted', () => {
    const { D, scn } = setup();
    const sum = document.getElementById('sum');
    window.EffProvenance.drawSummary(sum, answer(), D, {
      places: scn.places(),
    });
    const cost = sum.querySelector('.line[data-area="cost"]');
    expect(cost.textContent).toBe(
      'Cost: $10.00 per mother and baby pair, all visits',
    );
    expect(cost.querySelector('.chg')).toBeNull();
    const eff = sum.querySelector('.line[data-area="effectiveness"]');
    expect(eff.querySelectorAll('.read.chg b').length).toBe(2);
    expect(eff.textContent).toContain(
      'MBW effect size: which trials: Home-based trials, 12.6% (model: All 6 trials, 16%)',
    );
    expect(sum.textContent).not.toMatch(/\(model\)|\(model [^:]/);
  });

  it('names the places with the area picker’s chips', () => {
    const { D, scn } = setup();
    window.EffProvenance.drawSummary(
      document.getElementById('sum'),
      answer(),
      D,
      { places: scn.places() },
    );
    expect(window.AreaPicker.renderChips).toHaveBeenCalled();
    expect(window.AreaPicker.renderChips.mock.calls[0][1]).toEqual({
      countries: ['NGA'],
      regions: [],
    });
  });

  it('keeps a sources disclosure open across answers', () => {
    const { D, scn } = setup();
    const sum = document.getElementById('sum');
    const draw = () =>
      window.EffProvenance.drawSummary(sum, answer(), D, {
        places: scn.places(),
      });
    draw();
    sum.querySelector('details.src[data-area="effectiveness"]').open = true;
    draw();
    expect(
      sum.querySelector('details.src[data-area="effectiveness"]').open,
    ).toBe(true);
  });
});

describe('places come from the shared area picker', () => {
  it('hands the picker the scenario’s places and writes its choice to the scenario and the link', () => {
    const { scn } = setup();
    expect(picker.mode).toBe('list');
    expect(picker.value).toEqual({ countries: ['NGA'], regions: [] });
    picker.onChange({
      countries: ['NER'],
      regions: [{ id: 'NGA:abc', iso3: 'NGA', name: 'Kano' }],
    });
    expect(scn.state.iso).toBe('NER');
    expect(scn.state.regions).toEqual([
      { id: 'NGA:abc', iso3: 'NGA', name: 'Kano' },
    ]);
    const p = scn.params();
    expect(p.get('iso')).toBe('NER');
    expect(p.get('regions')).toBe('NGA:abc');
  });
});

describe('what the agent changes shows in the rail', () => {
  it('redraws the controls from the scenario after scn.apply (page_changeScenario)', () => {
    const { scn, rail } = setup();
    rail.draw(answer());
    scn.apply({ mbw_reach: 40, trust: 60, iso: 'TCD', 'i.mbw.ebf': 0.5 });
    expect(document.querySelector('[data-control="mbw_reach"]').value).toBe(
      '40',
    );
    expect(document.querySelector('[data-control="trust"]').value).toBe('60');
    expect(picker.value).toEqual({ countries: ['TCD'], regions: [] });
    const ebf = document.querySelector('[data-control="i.mbw.ebf"]');
    expect(ebf.value).toBe('0.5');
    expect(ebf.closest('details.mi').open).toBe(true);
  });

  it('switches a judgement call through scn.apply by its link key', () => {
    const { scn, rail } = setup();
    rail.draw(answer());
    const spy = vi.spyOn(scn, 'apply');
    const sel = document.querySelector('[data-control="st.gap"]');
    sel.value = 'b';
    sel.dispatchEvent(new Event('change'));
    expect(spy).toHaveBeenCalledWith({ 'st.gap': 'b' });
  });
});
