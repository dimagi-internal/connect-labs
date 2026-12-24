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

// A study with a batch issued (and maybe assigned) and no visit yet.
function beforeFieldwork(assigned) {
  const m = JSON.parse(JSON.stringify(MONITOR));
  const fw = m.fieldwork;
  fw.as_of = null;
  fw.first_issue = '2026-11-22';
  fw.enumerators = [];
  fw.daily.forEach((d) => {
    d.attempted = d.completed = d.cumulative_completed = 0;
  });
  fw.weekly.forEach((w) => {
    w.attempted = w.completed = w.cumulative_completed = 0;
  });
  fw.map.points.forEach((p) => {
    p.status = 'to_go';
    p.visited = null;
    if (!assigned) p.enumerator = '';
  });
  fw.distance.actual = [];
  if (!assigned) fw.distance.planned = [];
  return m;
}

function drawSaved(monitor) {
  return load([]).WorkflowUI({
    definition: { config: {} },
    instance: { program_id: 10242, snapshot: { name: 'Before' } },
    scope: {},
    view: { isCompleted: true, state: { plan_id: 14001, monitor } },
  });
}

test('before the first visit no planned day is read as a day of missed work', () => {
  const t = text(drawSaved(beforeFieldwork(true)));
  assert.ok(t.includes('No visits yet'));
  assert.ok(t.includes('2 households issued on 22 Nov'));
  assert.ok(t.includes('2 assigned to 1 enumerator'));
  // The last planned day (24 Nov) is neither selected nor counted against.
  assert.ok(!t.includes('24 Nov (Tue)'));
  assert.ok(!t.includes('Done to date'));
  assert.ok(!t.includes('Answers by group so far'));
  // The plan, and who holds it, is what there is to read.
  assert.ok(t.includes('Who visits which household'));
  assert.ok(t.includes('sim-enumerator-4'));
  assert.ok(t.includes('Walking distance per enumerator per day'));
});

test('an issued batch with no work plan says so and draws no empty tables', () => {
  const t = text(drawSaved(beforeFieldwork(false)));
  assert.ok(t.includes('None assigned to an enumerator yet'));
  assert.ok(t.includes('Where the work stands'));
  assert.ok(!t.includes('Interviews completed against the work plan'));
  assert.ok(!t.includes('Walking distance per enumerator per day'));
  assert.ok(!t.includes('Median min'));
});

test('an enumerator with work but no visits yet still has a row', () => {
  const m = JSON.parse(JSON.stringify(MONITOR));
  m.fieldwork.distance.planned.push(
    Object.assign({}, m.fieldwork.distance.planned[0], {
      enumerator: 'zainab',
    }),
  );
  const t = text(drawSaved(m));
  assert.ok(t.includes('zainab'));
  assert.ok(t.includes('24 Nov (Tue)'));
});

// The same study under one confirmed plan of two weeks, the first unlocked.
function planned(over) {
  const m = JSON.parse(JSON.stringify(MONITOR));
  const week = {
    enumerator_days: 19,
    enumerator_days_available: 24,
    flagged_days: 1,
  };
  m.fieldwork.plan = Object.assign(
    {
      confirmed_at: '2026-11-20T09:00:00+00:00',
      enumerators: ['ada', 'bo'],
      households: 188,
      completed: 38,
      attempted: 42,
      first_day: '2026-11-23',
      last_day: '2026-12-05',
      next: 2,
      weeks: [
        Object.assign({}, week, {
          number: 1,
          unlocks: '2026-11-22',
          unlocked_at: '2026-11-22T08:00:00+00:00',
          first_day: '2026-11-23',
          last_day: '2026-11-28',
          households: 94,
          attempted: 42,
          completed: 38,
        }),
        Object.assign({}, week, {
          number: 2,
          unlocks: '2026-11-29',
          unlocked_at: null,
          first_day: '2026-11-30',
          last_day: '2026-12-05',
          households: 94,
          attempted: 0,
          completed: 0,
        }),
      ],
    },
    over,
  );
  m.fieldwork.map.points.push(
    Object.assign({}, m.fieldwork.map.points[0], {
      id: 'HH-0099',
      status: 'locked',
      planned: '2026-11-30',
    }),
  );
  return m;
}

// A live run that has already read ``monitor``, with ``preview`` open.
function drawLive(monitor, preview) {
  const M = load([]);
  M.React.useState = (init) => {
    const v = typeof init === 'function' ? init() : init;
    if (v && typeof v === 'object' && 'loading' in v)
      return [{ loading: false, data: monitor, error: null, n: 0 }, () => {}];
    if (v && typeof v === 'object' && 'busy' in v)
      return [
        { busy: false, preview: preview || null, result: null, error: null },
        () => {},
      ];
    return [v, () => {}];
  };
  return M.WorkflowUI({
    definition: { config: {} },
    instance: { program_id: 10242 },
    scope: {},
    view: { isCompleted: false, state: { plan_id: 14001 } },
  });
}

function find(node, test, out = []) {
  if (Array.isArray(node)) node.forEach((n) => find(n, test, out));
  else if (node && typeof node === 'object') {
    if (test(node)) out.push(node);
    find(node.props && node.props.children, test, out);
  }
  return out;
}

test('a planned study shows each week against the whole plan', () => {
  const t = text(drawSaved(planned()));
  assert.ok(t.includes('38 of 188 interviewed'));
  assert.ok(t.includes('Unlocked 22 Nov'));
  assert.ok(t.includes('Due 29 Nov'));
  assert.ok(t.includes('19 of 24'));
  assert.ok(t.includes('Not unlocked yet'));
  // A study with no confirmed plan has neither the table nor the extra map entry.
  const old = text(drawSaved(MONITOR));
  assert.ok(!old.includes('interviewedOne plan'));
  assert.ok(!old.includes('Not unlocked yet'));
});

test("a locked week is not counted as assigned, nor drawn as somebody's work", () => {
  const m = beforeFieldwork(true);
  const open = m.fieldwork.map.points[0];
  const lock = (id) => Object.assign({}, open, { id, status: 'locked' });
  m.fieldwork.map.points.push(lock('HH-0098'), lock('HH-0099'));
  const circles = (tree) => find(tree, (n) => n.type === 'circle');
  const fillOf = (tree, id) =>
    circles(tree).find((c) => c.key === id || (c.props && c.props.key === id))
      .props.fill;
  const tree = drawSaved(m);
  const t = text(tree);
  assert.ok(t.includes('Who visits which household'));
  assert.ok(t.includes('Not unlocked yet 2'));
  assert.ok(t.includes(open.enumerator + ' 2'));
  assert.equal(fillOf(tree, 'HH-0099'), '#ffffff');
  assert.notEqual(fillOf(tree, open.id), '#ffffff');
  // Before anything is unlocked the map shows whose work each household will be.
  m.fieldwork.map.points.forEach((p) => (p.status = 'locked'));
  const all = drawSaved(m);
  assert.notEqual(fillOf(all, 'HH-0099'), '#ffffff');
  // (The dots' hover text still says so; the legend has no such entry.)
  assert.ok(!/Not unlocked yet \d/.test(text(all)));
});

test('the actions follow where the study is: plan, unlock the next week, or the older way', () => {
  const live = text(drawLive(planned()));
  assert.ok(live.includes('Unlock week 2'));
  assert.ok(!live.includes('Issue the next batch'));
  const all = text(drawLive(planned({ next: null })));
  assert.ok(!all.includes('Unlock week'));
  const older = text(drawLive(MONITOR_ISSUED));
  assert.ok(older.includes('Issue the next batch'));
  assert.ok(!older.includes('Make the full plan'));
  const fresh = JSON.parse(JSON.stringify(MONITOR));
  fresh.fieldwork.first_issue = null;
  assert.ok(text(drawLive(fresh)).includes('Make the full plan'));
});

const MONITOR_ISSUED = JSON.parse(JSON.stringify(MONITOR));
MONITOR_ISSUED.fieldwork.first_issue = '2026-11-22';

test('a plan that does not fit, or was changed since its check, cannot be confirmed', () => {
  const preview = {
    action: 'confirm_plan',
    label: 'Confirm the full plan',
    summary: 'It does not fit: Week 1: ada needs 7 field days.',
    fits: false,
    period: 'week',
    start: '2026-11-22',
    enumerators: ['ada'],
    weeks: [
      {
        batch: 1,
        label: 'Week 1',
        unlocks: '2026-11-22',
        first_day: '2026-11-23',
        last_day: '2026-11-30',
        households: 40,
        flagged_days: 0,
        days_available: 6,
        enumerators: [{ enumerator: 'ada', days: 7 }],
      },
    ],
  };
  const confirm = (p) =>
    find(
      drawLive(MONITOR, p),
      (n) => n.type === 'button' && text(n) === 'Confirm the full plan',
    )[0].props.disabled;
  assert.strictEqual(confirm(preview), true);
  assert.strictEqual(confirm({ ...preview, fits: true }), false);
  assert.strictEqual(confirm({ ...preview, fits: true, edited: true }), true);
});

test('the reasons beside the running total are named as the day’s own', () => {
  const t = text(drawSaved(MONITOR));
  assert.ok(
    t.includes(
      'Done to date: 38 of 48 planned to date. On this day: not home 2, refused 0, not found 0.',
    ),
  );
});

test('a trend line ends at the last day of data, not at zero for days to come', () => {
  const points = (m) =>
    find(
      drawSaved(m),
      (n) => n.type === 'svg' && n.props.viewBox === '0 0 120 26',
    )[0].props.children[0].props.d.split(' L').length;
  const m = JSON.parse(JSON.stringify(MONITOR));
  const days = m.fieldwork.daily;
  assert.strictEqual(points(m), days.length);
  days.push({ ...days[1], date: '2026-11-25', completed: 0 });
  assert.strictEqual(points(m), days.length - 1);
});

const ACTED_ON = JSON.parse(JSON.stringify(planned()));
ACTED_ON.team = {
  log: [
    {
      action: 'take_off_enumerator',
      enumerator: 'sim-enumerator-4',
      at: '2026-11-24T19:00:00+00:00',
      note: 'Families say nobody came',
      moved: 9,
    },
    {
      action: 'redo_interviews',
      enumerator: 'sim-enumerator-4',
      at: '2026-11-24T20:00:00+00:00',
      to_redo: 12,
    },
  ],
  redo: { opened: 12, redone: 7, not_possible: 2, to_go: 3 },
};

test('what was done about a doubtful enumerator shows who, why and how the redoing goes', () => {
  const t = text(drawSaved(ACTED_ON));
  assert.ok(t.includes('What was done about it'));
  assert.ok(t.includes('9 households moved to other people'));
  assert.ok(t.includes('Families say nobody came'));
  assert.ok(t.includes('7 of 12 interviews done again'));
  assert.ok(t.includes('3 to go'));
  assert.ok(t.includes('2 refused or not found again'));
  assert.ok(!text(drawSaved(planned())).includes('What was done about it'));
});

test('acting on somebody needs a person chosen, and a saved run offers none of it', () => {
  const buttons = (tree) =>
    find(
      tree,
      (n) =>
        n.type === 'button' &&
        [
          'Check more of their work',
          'Take them off the study',
          'Redo their interviews',
        ].includes(text(n)),
    );
  const live = buttons(drawLive(ACTED_ON));
  assert.equal(live.length, 3);
  assert.ok(live.every((b) => b.props.disabled));
  assert.equal(buttons(drawSaved(ACTED_ON)).length, 0);
});
