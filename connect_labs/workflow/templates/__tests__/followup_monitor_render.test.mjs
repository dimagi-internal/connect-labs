// The follow-up monitor render (followup_monitor_render.js): a saved run draws the
// monitor frozen in view.state.monitor and never fetches; a live run fetches the
// monitor's JSON. Compiled as the runner does, rendered through a minimal fake React.

import { test } from 'node:test';
import assert from 'node:assert';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import vm from 'node:vm';
import { transformSync } from '@babel/core';

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = readFileSync(
  join(HERE, '..', 'followup_monitor_render.js'),
  'utf8',
);

function load(fetchLog) {
  const React = {
    createElement(type, props, ...children) {
      return { type, props: Object.assign({}, props, { children }) };
    },
    useState(init) {
      return [typeof init === 'function' ? init() : init, () => {}];
    },
    useEffect(fn) {
      fn();
    },
    Fragment: 'Fragment',
  };
  const code = transformSync(SRC, {
    presets: [['@babel/preset-react', { runtime: 'classic' }]],
    babelrc: false,
    configFile: false,
  }).code;
  const sandbox = {
    React,
    console,
    fetch: (url) => {
      fetchLog.push(url);
      return new Promise(() => {});
    },
  };
  vm.createContext(sandbox);
  vm.runInContext(code, sandbox);
  return sandbox;
}

function text(node) {
  if (node === null || node === undefined || typeof node === 'boolean')
    return '';
  if (Array.isArray(node)) return node.map(text).join('');
  if (typeof node !== 'object') return String(node);
  if (typeof node.type === 'function') return text(node.type(node.props));
  return text(node.props && node.props.children);
}

const MONITOR = {
  plan: { id: 14001, name: 'RUTF follow-up (simulation)' },
  recurring: true,
  monitor: {
    total: { visited: 106, assigned: 207, completion: 0.51 },
    firm: null,
  },
  groups: [
    {
      group: 'treated',
      label: 'Treated',
      blurb: '',
      visited: 20,
      assigned: 35,
      completion: 0.57,
      headline: [],
    },
  ],
  reach: [],
  months: [
    {
      number: 1,
      visited: 106,
      assigned: 207,
      lqas: [
        {
          group: 'treated',
          indicator: 'received RUTF',
          yes: 17,
          n: 19,
          decision_rule: 13,
          status: 'pass',
        },
      ],
    },
  ],
  backchecks: { drawn: 6, revisited: 5, enumerators: [] },
  rolling_batches: [1],
  urls: { monitor: '/m/', review: '/r/' },
  cadence: 'week',
  connect_pages: {
    survey: [
      {
        label: 'Upload and assign work areas (survey opportunity 2554)',
        url: '/labs/workflow/connect/opportunity-page/?opportunity_id=2554&page=work_areas',
      },
    ],
    backcheck: [],
  },
  map_wards: {
    type: 'FeatureCollection',
    features: [
      {
        type: 'Feature',
        geometry: {
          type: 'Polygon',
          coordinates: [
            [
              [13.0, 11.8],
              [13.02, 11.8],
              [13.02, 11.82],
              [13.0, 11.8],
            ],
          ],
        },
        properties: { ward: 'Mairi', arm: 'intervention' },
      },
    ],
  },
  fieldwork: {
    period_label: 'Week',
    as_of: '2026-11-24',
    daily: [
      {
        date: '2026-11-23',
        weekday: 'Mon',
        attempted: 20,
        completed: 18,
        refused: 1,
        not_home: 1,
        not_found: 0,
        planned: 24,
        cumulative_completed: 18,
        cumulative_planned: 24,
        response_rate: 0.9,
        median_minutes: 27,
        short_share: 0.05,
        gps_away_share: 0.1,
        dont_know_share: 0.02,
      },
      {
        date: '2026-11-24',
        weekday: 'Tue',
        attempted: 22,
        completed: 20,
        refused: 0,
        not_home: 2,
        not_found: 0,
        planned: 24,
        cumulative_completed: 38,
        cumulative_planned: 48,
        response_rate: 0.91,
        median_minutes: 26,
        short_share: 0.1,
        gps_away_share: 0.05,
        dont_know_share: 0.01,
      },
    ],
    weekly: [
      {
        week: 1,
        from: '2026-11-23',
        to: '2026-11-29',
        attempted: 42,
        completed: 38,
        planned: 48,
        refused: 1,
        not_home: 3,
        not_found: 0,
        response_rate: 0.9,
        cumulative_completed: 38,
        cumulative_planned: 48,
      },
    ],
    groups: [
      {
        group: 'treated',
        label: 'Treated',
        assigned: 20,
        to_go: 5,
        attempted: 15,
        completed: 14,
        not_home: 1,
        refused: 0,
        not_found: 0,
        response_rate: 0.93,
      },
    ],
    attrition: {
      pairs: [
        {
          label: 'Intervention ward vs comparison ward',
          points: 8.1,
          flag: true,
        },
      ],
      review_over_points: 6.3,
      source: 'WWC',
    },
    enumerators: [
      {
        enumerator: 'sim-enumerator-4',
        attempted: 12,
        completed: 12,
        per_day: 6,
        median_minutes: 11,
        short_share: 0.5,
        gps_away_share: 0.4,
        dont_know_share: 0,
        nonresponse_share: 0,
        backcheck_n: 3,
        backcheck_disagreement: 0.33,
        flags: [
          'interviews short vs peers',
          'back checks disagree on over 10%',
        ],
      },
    ],
    quality: {
      enum_speed_outlier: {
        label: 'Speeding outliers (short interviews)',
        unit: 'count',
        value: 1,
        passed: false,
      },
    },
    map: {
      points: [
        {
          id: 'HH-0001',
          lat: 11.81,
          lon: 13.01,
          group: 'treated',
          status: 'visited',
          enumerator: 'sim-enumerator-4',
          planned: '2026-11-23',
          visited: '2026-11-23',
        },
        {
          id: 'HH-0002',
          lat: 11.812,
          lon: 13.012,
          group: 'treated',
          status: 'to_go',
          enumerator: 'sim-enumerator-4',
          planned: '2026-11-25',
          visited: null,
        },
      ],
    },
    distance: {
      planned: [
        {
          enumerator: 'sim-enumerator-4',
          day: 1,
          date: '2026-11-23',
          households: ['HH-0001'],
          route_km: 11.2,
          max_hop_km: 1.4,
          hours: 6.5,
          status: 'flag',
          path: [[13.01, 11.81]],
        },
      ],
      actual: [
        {
          enumerator: 'sim-enumerator-4',
          date: '2026-11-23',
          visits: 1,
          route_km: 0.2,
          max_hop_km: 0.1,
          hours: 1,
          status: 'ok',
        },
      ],
      thresholds: {
        route_km_review: 8,
        route_km_flag: 10,
        hop_km_flag: 1,
        hours_flag: 6,
        speed_kmh: 4,
        interview_min: 30,
        overhead_min: 10,
      },
      source: 'ACE research note',
      planned_flagged: 1,
      actual_flagged: 0,
    },
    backchecks: { drawn: 4, revisited: 3, share_drawn: 0.1 },
    totals: { assigned: 48, attempted: 42, completed: 38, to_go: 6 },
  },
};

test('a saved run draws the frozen monitor and reads nothing', () => {
  const log = [];
  const M = load(log);
  const out = M.WorkflowUI({
    definition: { config: {} },
    instance: { program_id: 10242, snapshot: { name: 'W3 D5' } },
    scope: {},
    view: {
      isCompleted: true,
      asOf: '2026-11-27T12:00:00Z',
      state: {
        plan_id: 14001,
        monitor: MONITOR,
        frozen_at: '2026-12-09T01:00:00Z',
      },
    },
  });
  const t = text(out);
  assert.ok(t.includes('Saved run: W3 D5'));
  assert.ok(t.includes('Interviews completed against the work plan'));
  assert.ok(t.includes('received RUTF'));
  assert.ok(t.includes('Weekly pass/fail'));
  assert.ok(t.includes('Walking distance per enumerator per day'));
  assert.ok(t.includes('Manage the work in Connect'));
  assert.ok(t.includes('Differential non-response'));
  assert.ok(t.includes('back checks disagree on over 10%'));
  // A saved run is frozen: no actions on it.
  assert.ok(!t.includes('Fieldwork actions'));
  assert.deepStrictEqual(log, []);
});

test('a closed study shows the final dataset and its analysis as two sections', () => {
  const log = [];
  const M = load(log);
  const analysis = JSON.parse(
    readFileSync(join(HERE, 'fixtures', 'followup_analysis.json'), 'utf8'),
  );
  const out = M.WorkflowUI({
    definition: { config: {} },
    instance: { program_id: 10242, snapshot: { name: 'Step 19' } },
    scope: {},
    view: {
      isCompleted: true,
      state: {
        plan_id: 14010,
        monitor: Object.assign({}, MONITOR, { analysis }),
      },
    },
  });
  const t = text(out);
  assert.ok(t.includes('The final dataset'));
  assert.ok(t.includes('Analysis of the final dataset'));
  assert.ok(t.includes('Estimates by group'));
  assert.ok(t.includes("The programme's records against what households say"));
  assert.ok(t.includes('Download the dataset (CSV)'));
  // A difference on a handful of answers gets no row.
  assert.ok(!t.includes('Recovered (of those treated)0%'));
});

test('a live run reads the monitor JSON for its plan', () => {
  const log = [];
  const M = load(log);
  const out = M.WorkflowUI({
    definition: { config: {} },
    instance: { program_id: 10242 },
    scope: {},
    view: { isCompleted: false, state: { plan_id: 14001 } },
  });
  assert.deepStrictEqual(log, [
    '/microplans/program/10242/plan/14001/followup/monitor/data/',
  ]);
  assert.ok(text(out).includes('Reading the monitor'));
});
