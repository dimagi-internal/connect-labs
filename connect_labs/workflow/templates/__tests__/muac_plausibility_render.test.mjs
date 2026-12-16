// The MUAC plausibility render (muac_plausibility_render.js) is a JSX string that
// Babel transpiles IN THE BROWSER, so nothing in the Python suite executes it.
// This file compiles it as the runner does, checks the pure mp* functions on
// synthetic counts, and renders the page through a minimal fake React so a crash
// in any level fails here, not on the page.

import { test } from 'node:test';
import assert from 'node:assert';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import vm from 'node:vm';
import { transformSync } from '@babel/core';

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = readFileSync(
  join(HERE, '..', 'muac_plausibility_render.js'),
  'utf8',
);

function makeReact() {
  return {
    createElement(type, props, ...children) {
      return { type, props: Object.assign({}, props, { children }) };
    },
    useState(init) {
      return [typeof init === 'function' ? init() : init, () => {}];
    },
    useMemo(fn) {
      return fn();
    },
    Fragment: 'Fragment',
  };
}

function renderTree(node, depth = 0) {
  if (depth > 200) throw new Error('render too deep');
  if (node === null || node === undefined || typeof node === 'boolean')
    return 0;
  if (Array.isArray(node))
    return node.reduce((n, c) => n + renderTree(c, depth + 1), 0);
  if (typeof node !== 'object') return 1;
  if (typeof node.type === 'function')
    return renderTree(node.type(node.props), depth + 1);
  return 1 + renderTree(node.props && node.props.children, depth + 1);
}

function load() {
  const code = transformSync(SRC, {
    presets: [['@babel/preset-react', { runtime: 'classic' }]],
    babelrc: false,
    configFile: false,
  }).code;
  const sandbox = { React: makeReact(), console };
  vm.createContext(sandbox);
  vm.runInContext(code, sandbox);
  return sandbox;
}

const M = load();

const COUNTERS = [
  'records',
  'missing_age',
  'missing_muac',
  'out_of_age_range',
  'valid',
  'unit_error',
  'tier_a_low',
  'tier_a_high',
  'tier_a_high_flat',
  'tier_b_assessed',
  'tier_b',
];
const COLUMNS = [
  'opportunity_id',
  'ward',
  'username',
  'week',
  'age_band',
  ...COUNTERS,
];

function cell(opp, ward, user, week, band, counts) {
  return [opp, ward, user, week, band, ...COUNTERS.map((k) => counts[k] || 0)];
}

// Two LLOs; LLO "A" spans two opportunities (main + R1).
const STATE = {
  generated_at: '2026-10-08T01:00:00+00:00',
  cells: {
    columns: COLUMNS,
    rows: [
      cell(1, 'Medu', 'u1', '2026-09-07', '12-23', {
        records: 200,
        valid: 200,
        tier_a_low: 1,
        tier_a_high: 1,
        tier_a_high_flat: 0,
        tier_b_assessed: 198,
        tier_b: 10,
      }),
      cell(2, 'Medu', 'u1', '2026-09-14', '12-23', {
        records: 100,
        valid: 100,
        tier_b_assessed: 100,
        tier_b: 5,
      }),
      cell(3, 'Yola', 'u2', '2026-09-07', '24-35', {
        records: 110,
        valid: 100,
        missing_muac: 10,
        tier_a_high: 12,
        tier_a_high_flat: 3,
        tier_b_assessed: 88,
      }),
      cell(3, 'Yola', 'u3', '2026-09-14', '24-35', {
        records: 5,
        valid: 5,
        tier_a_high: 2,
        tier_a_high_flat: 2,
      }),
    ],
  },
  flw_names: { 1: { u1: 'Synthetic Worker One' } },
  thresholds: {
    floor_cm: 9,
    flat_ceiling_cm: 20,
    unit_error_range: [90, 200],
    age_bands: [{ key: '6-11', label: '6-11 months', low: 6, high: 11 }],
    ceilings: { '6-11': null },
  },
  errors: [],
};
const DEFINITION = {
  name: 'MUAC/Age Plausibility',
  config: { min_n: 20, llo_by_opportunity: { 1: 'A', 2: 'A', 3: 'B' } },
};
const cfg = M.mpConfig(DEFINITION);
const cells = M.mpCells(STATE);
const ALL = { weekFrom: '', weekTo: '', llo: '', ward: '', ageBand: '' };

test('upper bound is the one-sided 95% bound', () => {
  const ub = M.mpUpperBound(0.01, 100);
  assert.ok(Math.abs(ub - (0.01 + 1.645 * Math.sqrt(0.0099 / 100))) < 1e-12);
  assert.strictEqual(M.mpUpperBound(0.01, 0), null);
});

test('colours: grey below min n, red only above the bound', () => {
  assert.strictEqual(M.mpColour(1, 5, 0.01, cfg, 'stat').colour, 'grey');
  assert.strictEqual(M.mpColour(0, 100, 0.01, cfg, 'stat').colour, 'green');
  assert.strictEqual(M.mpColour(2, 100, 0.01, cfg, 'stat').colour, 'yellow'); // ub ~2.6%
  const red = M.mpColour(5, 100, 0.01, cfg, 'stat');
  assert.strictEqual(red.colour, 'red');
  assert.strictEqual(red.elevated, true);
  // The fixed-% fallback ignores sample size above min n.
  assert.strictEqual(M.mpColour(3, 100, 0.5, cfg, 'fixed').colour, 'yellow');
});

test('LLO rolls its opportunities together; flat ceiling changes the count', () => {
  const units = M.mpUnits(cells, 'llo', cfg, STATE.flw_names);
  const a = units.find((u) => u.key === 'A');
  assert.strictEqual(a.counts.valid, 300);
  assert.strictEqual(M.mpTierA(a.counts, false), 2);
  assert.strictEqual(M.mpTierA(a.counts, true), 1);
});

test('too low and too high are shown apart and add up to implausible', () => {
  const p = M.mpBaseline(cells, ALL, cfg, false);
  for (const flat of [false, true]) {
    const units = M.mpScore(
      M.mpUnits(cells, 'ward', cfg, STATE.flw_names),
      p,
      cfg,
      'stat',
      flat,
    );
    for (const u of units) assert.strictEqual(u.tooLow + u.tooHigh, u.tierA);
  }
  const medu = M.mpScore(
    M.mpUnits(cells, 'ward', cfg, STATE.flw_names),
    p,
    cfg,
    'stat',
    false,
  ).find((u) => u.ward === 'Medu');
  assert.strictEqual(medu.tooLow, 1);
  assert.strictEqual(medu.tooHigh, 1);
  const week = M.mpWeekly(cells, true)[0];
  assert.strictEqual(week.low + week.high, week.num);
});

test('"most implausible" sorts by total count, not by rate', () => {
  const p = M.mpBaseline(cells, ALL, cfg, false);
  const units = M.mpUnits(cells, 'flw', cfg, STATE.flw_names);
  const byTotal = M.mpScore(units, p, cfg, 'stat', false, 'total');
  for (let i = 1; i < byTotal.length; i++)
    assert.ok(byTotal[i - 1].tierA >= byTotal[i].tierA);
  // u3 has the highest RATE (2/5) but is grey; u2 has the most readings flagged.
  assert.strictEqual(byTotal[0].username, 'u2');
});

test('baseline is program-wide, not narrowed by the LLO filter', () => {
  const p = M.mpBaseline(
    cells,
    Object.assign({}, ALL, { llo: 'A' }),
    cfg,
    false,
  );
  assert.ok(Math.abs(p - 16 / 405) < 1e-12);
  const fixed = M.mpConfig({
    config: { baseline_mode: 'fixed', baseline_fixed: 0.003 },
  });
  assert.strictEqual(M.mpBaseline(cells, ALL, fixed, false), 0.003);
});

test('elevated units sort first; FLW names come from the run', () => {
  const p = M.mpBaseline(cells, ALL, cfg, false);
  const flws = M.mpScore(
    M.mpUnits(cells, 'flw', cfg, STATE.flw_names),
    p,
    cfg,
    'stat',
    false,
  );
  assert.strictEqual(flws[0].username, 'u2');
  assert.strictEqual(flws[0].elevated, true);
  assert.ok(flws.some((u) => u.label === 'Synthetic Worker One'));
  assert.strictEqual(flws.find((u) => u.username === 'u3').colour, 'grey');
});

test('filters by week, ward and age band', () => {
  assert.strictEqual(
    M.mpFilter(cells, Object.assign({}, ALL, { weekFrom: '2026-09-14' }), cfg)
      .length,
    2,
  );
  assert.strictEqual(
    M.mpFilter(cells, Object.assign({}, ALL, { ward: 'Yola' }), cfg).length,
    2,
  );
  assert.strictEqual(
    M.mpFilter(cells, Object.assign({}, ALL, { ageBand: '12-23' }), cfg).length,
    2,
  );
  const weeks = M.mpWeekly(cells, false);
  assert.strictEqual(
    weeks.map((w) => w.week).join(','),
    '2026-09-07,2026-09-14',
  );
  assert.strictEqual(weeks[0].num, 14);
});

test('the page renders with a run, and without one', () => {
  assert.ok(
    renderTree(
      M.WorkflowUI({
        definition: DEFINITION,
        view: { state: { muac_plausibility: STATE } },
      }),
    ) > 50,
  );
  assert.ok(
    renderTree(M.WorkflowUI({ definition: DEFINITION, view: { state: {} } })) >
      0,
  );
});

// Walk a rendered tree and collect every element whose props match.
function findAll(node, pred, out = []) {
  if (node === null || node === undefined || typeof node !== 'object')
    return out;
  if (Array.isArray(node)) {
    node.forEach((c) => findAll(c, pred, out));
    return out;
  }
  if (typeof node.type === 'function')
    return findAll(node.type(node.props), pred, out);
  if (pred(node)) out.push(node);
  return findAll(node.props && node.props.children, pred, out);
}

const isButton = (n) => n.type === 'button';

test('an empty in-progress run offers to compute itself, for its own run and program', async () => {
  const calls = [];
  const actions = {
    startJob: (runId, cfg) => {
      calls.push([runId, cfg]);
      return Promise.resolve({ success: true, task_id: 't1' });
    },
    streamJobProgress: () => () => {},
  };
  const tree = M.WorkflowUI({
    definition: DEFINITION,
    instance: { id: 99, program_id: 217, opportunity_id: null },
    actions,
    view: { state: {}, isCompleted: false },
  });
  const buttons = findAll(tree, isButton);
  assert.strictEqual(buttons.length, 1);
  buttons[0].props.onClick();
  await new Promise((r) => setImmediate(r));
  assert.strictEqual(calls.length, 1);
  assert.strictEqual(calls[0][0], 99);
  assert.strictEqual(calls[0][1].job_type, 'muac_plausibility_compute');
  assert.strictEqual(calls[0][1].run_id, 99);
  assert.strictEqual(calls[0][1].program_id, 217);
  assert.strictEqual(calls[0][1].opportunity_id, null);
});

test('a completed run with no figures offers no button', () => {
  const tree = M.WorkflowUI({
    definition: DEFINITION,
    instance: { id: 99, program_id: 217 },
    actions: { startJob: () => Promise.resolve({}) },
    view: { state: {}, isCompleted: true },
  });
  assert.strictEqual(findAll(tree, isButton).length, 0);
});

test('opportunity level: one row per opportunity, labelled, under its LLO', () => {
  const units = M.mpUnits(cells, 'opp', cfg, STATE.flw_names);
  assert.strictEqual(units.length, 3);
  const one = units.find((u) => u.opp === '1');
  assert.strictEqual(one.label, 'A · 1');
  assert.strictEqual(one.parent, 'A');
  const labelled = M.mpConfig({
    config: { opportunity_labels: { 2: 'A R1' } },
  });
  assert.strictEqual(M.mpOppLabel(labelled, 2), 'A R1');
  assert.strictEqual(
    M.mpFilter(cells, Object.assign({}, ALL, { opp: '3' }), cfg).length,
    2,
  );
});

test('every unit carries its counts per age band, and they add up to its total', () => {
  for (const level of ['llo', 'opp', 'ward', 'flw']) {
    for (const u of M.mpUnits(cells, level, cfg, STATE.flw_names)) {
      let valid = 0;
      let low = 0;
      for (const b of Object.keys(u.byBand)) {
        valid += u.byBand[b].valid;
        low += u.byBand[b].tier_a_low;
      }
      assert.strictEqual(valid, u.counts.valid);
      assert.strictEqual(low, u.counts.tier_a_low);
    }
  }
  const sel = M.mpByBand(cells);
  assert.strictEqual(sel['12-23'].valid, 300);
  assert.strictEqual(sel['24-35'].tier_a_high, 14);
});

test('the age table renders a row per band with readings, plus all ages', () => {
  const tree = M.MpAgeTable({
    byBand: M.mpByBand(cells),
    thresholds: STATE.thresholds,
    flat: false,
  });
  const rows = findAll(tree, (n) => n.type === 'tr');
  // header + 2 bands + all ages
  assert.strictEqual(rows.length, 4);
  assert.strictEqual(
    M.mpCeilingText(
      { ceilings: { '48-59': { male: 20, female: 21 } } },
      '48-59',
      false,
    ),
    '> 20 cm boys, > 21 cm girls',
  );
  assert.strictEqual(
    M.mpCeilingText(
      { flat_ceiling_cm: 20, ceilings: { '6-11': null } },
      '6-11',
      false,
    ),
    '> 20 cm (provisional)',
  );
  assert.strictEqual(
    M.mpCeilingText({ flat_ceiling_cm: 20 }, '12-23', true),
    '> 20 cm',
  );
});

test('the page renders at every level', () => {
  for (const level of ['llo', 'opp', 'ward', 'flw']) {
    const units = M.mpScore(
      M.mpUnits(cells, level, cfg, STATE.flw_names),
      0.01,
      cfg,
      'stat',
      false,
    );
    const tree = M.MpUnitTable({
      level,
      units,
      minN: 20,
      floorCm: 9,
      thresholds: STATE.thresholds,
      flat: false,
    });
    assert.ok(renderTree(tree) > 20, level);
  }
});

// Neal's MLFeatureAggregationReport, run on 400 synthetic histograms (bell-ish,
// spiky and plateaued), gave these answers; the port must give the same.
const PARITY = JSON.parse(
  readFileSync(join(HERE, 'fixtures', 'muac_index_parity.json'), 'utf8'),
);

function binsAsCounts(bins) {
  const c = {};
  bins.forEach((n, i) => {
    c['muac_bin_' + i] = n;
  });
  return c;
}

test('MUAC index matches MLFeatureAggregationReport on every parity case', () => {
  assert.ok(PARITY.length >= 400);
  for (const kase of PARITY) {
    const ix = M.mpIndex(binsAsCounts(kase.bins));
    for (const [name, expected] of Object.entries(kase.features)) {
      assert.strictEqual(
        ix.checks[name],
        expected,
        name + ' on ' + kase.bins.join(','),
      );
    }
  }
});

test('MUAC index needs 20 readings and counts passed checks', () => {
  assert.strictEqual(
    M.mpIndex(binsAsCounts([0, 0, 0, 0, 19, 0, 0, 0, 0, 0, 0, 0])),
    null,
  );
  // A clean hump passes all six.
  const hump = M.mpIndex(
    binsAsCounts([0, 1, 3, 8, 15, 22, 18, 10, 4, 1, 0, 0]),
  );
  assert.strictEqual(hump.passed, 6);
  // Everything in one bin fails most of them.
  const spike = M.mpIndex(binsAsCounts([0, 0, 0, 0, 0, 40, 0, 0, 0, 0, 0, 0]));
  assert.ok(spike.passed <= 2);
  assert.strictEqual(spike.checks.peak_reasonable, false);
});

test('sorting by lowest MUAC index puts the worst first and rows without one last', () => {
  const units = [
    {
      key: 'a',
      counts: Object.assign(
        M.mpZero(),
        binsAsCounts([0, 1, 3, 8, 15, 22, 18, 10, 4, 1, 0, 0]),
        { valid: 82 },
      ),
    },
    {
      key: 'b',
      counts: Object.assign(
        M.mpZero(),
        binsAsCounts([0, 0, 0, 0, 0, 40, 0, 0, 0, 0, 0, 0]),
        { valid: 40 },
      ),
    },
    { key: 'c', counts: Object.assign(M.mpZero(), { valid: 5 }) },
  ];
  const sorted = M.mpScore(units, 0.01, cfg, 'stat', false, 'index');
  assert.strictEqual(sorted.map((u) => u.key).join(','), 'b,a,c');
});

test('every column and tile has a definition, and they describe the WHO-by-month rule', () => {
  const monthly = M.mpDefs({ method: 'who2007_monthly', floor_cm: 9 });
  for (const [k, v] of Object.entries(monthly)) {
    assert.ok(typeof v === 'string' && v.length > 20, k);
  }
  assert.match(monthly.too_high, /\+3 SD/);
  assert.match(monthly.too_high, /month/);
  assert.match(monthly.too_high, /1 healthy child in 750/);
  // An older run is described by its own rule.
  assert.doesNotMatch(M.mpDefs({ floor_cm: 9 }).too_high, /750/);
  // Header cells carry the definition behind an (i), not a browser `title`.
  const th = M.MpTh({
    className: 'x',
    def: 'Some definition',
    children: 'Too high',
  });
  assert.strictEqual(th.props.title, undefined);
  const info = []
    .concat(th.props.children)
    .find((c) => c && c.type === M.MpInfo);
  assert.ok(info, 'MpTh wraps its title in MpInfo');
  assert.strictEqual(info.props.text, 'Some definition');
});

// Run MpInfo with its state set, to see what each state draws.
function renderInfo(pos, onSet) {
  const real = M.React.useState;
  M.React.useState = () => [pos, onSet || (() => {})];
  try {
    return M.MpInfo({ text: 'The definition', children: 'Upper bound' });
  } finally {
    M.React.useState = real;
  }
}

function texts(node, out = []) {
  if (node == null || typeof node === 'boolean') return out;
  if (Array.isArray(node)) {
    node.forEach((c) => texts(c, out));
    return out;
  }
  if (typeof node !== 'object') {
    out.push(String(node));
    return out;
  }
  return texts(node.props && node.props.children, out);
}

test('the (i) box is drawn by the page: closed, then open on hover or click', () => {
  const closed = renderInfo(null);
  assert.ok(texts(closed).join('').includes('ⓘ'));
  assert.ok(!texts(closed).join('').includes('The definition'));
  const open = renderInfo({ left: 10, top: 20, width: 300 });
  const box = findAll(open, (n) => n.props && n.props.role === 'tooltip')[0];
  assert.ok(box, 'an open (i) draws its box');
  assert.strictEqual(box.props.style.position, 'fixed');
  assert.ok(texts(box).join('').includes('The definition'));

  // Hover and click both open it at the label; a click does not reach the row.
  let set = null;
  const el = renderInfo(null, (v) => (set = v));
  const event = {
    currentTarget: { getBoundingClientRect: () => ({ left: 40, bottom: 100 }) },
    stopPropagation() {
      this.stopped = true;
    },
  };
  el.props.onMouseEnter(event);
  assert.strictEqual(set.top, 106);
  set = null;
  el.props.onClick(event);
  assert.ok(event.stopped);
  assert.strictEqual(set.left, 40);
  // No definition, no (i).
  assert.ok(
    !texts(M.MpInfo({ text: '', children: 'x' }))
      .join('')
      .includes('ⓘ'),
  );
});

test('the three definitions people asked about say what the column means in plain words', () => {
  const d = M.mpDefs({ method: 'who2007_monthly', floor_cm: 9 });
  assert.match(d.tier_b, /2 in 100 healthy children/);
  assert.match(d.tier_b, /malnutrition/);
  assert.match(d.excluded, /age was missing/);
  assert.match(d.excluded, /no MUAC was entered/);
  assert.match(d.upper_bound, /by chance/);
  assert.match(d.upper_bound, /few readings/);
});

test('WHO-by-month ceiling text shows each band as a range by sex', () => {
  const t = {
    method: 'who2007_monthly',
    ceiling_range: { '12-23': { male: [18.4, 19.1], female: [18.3, 19.0] } },
  };
  assert.strictEqual(
    M.mpCeilingText(t, '12-23', false),
    '> 18.4–19.1 cm boys, > 18.3–19 cm girls',
  );
});

test('MUAC index colours: 5-6 green, 4 yellow, 3 or fewer red', () => {
  const colourFor = (passed) =>
    M.MpIndexBadge({ index: { passed } }).props.colour;
  assert.strictEqual(colourFor(6), 'green');
  assert.strictEqual(colourFor(5), 'green');
  assert.strictEqual(colourFor(4), 'yellow');
  assert.strictEqual(colourFor(3), 'red');
  assert.strictEqual(colourFor(0), 'red');
  assert.match(M.mpDefs({}).index, /Green 5–6, yellow 4, red 3 or fewer/);
});

test('context bands are flagged both ways against the programme, never as errors', () => {
  const c = { minN: 20 };
  // Programme 7%: 7/100 is in line, 20/100 well above, 0/100 well below.
  assert.strictEqual(M.mpContextFlag(7, 100, 0.07, c), null);
  assert.strictEqual(M.mpContextFlag(20, 100, 0.07, c), 'high');
  assert.strictEqual(M.mpContextFlag(0, 100, 0.07, c), 'low');
  // Too few readings, or no programme rate: not judged.
  assert.strictEqual(M.mpContextFlag(5, 10, 0.07, c), 'grey');
  assert.strictEqual(M.mpContextFlag(5, 100, null, c), 'grey');
  // The cell shows the arrow, in amber, never the red error chip.
  const up = M.MpContextCell({
    num: 20,
    n: 100,
    p: 0.07,
    minN: 20,
    held: true,
  });
  assert.ok(texts(up).join('').includes('↑'));
  assert.strictEqual(up.props.style.color, '#9a3412');
  const down = M.MpContextCell({
    num: 0,
    n: 100,
    p: 0.07,
    minN: 20,
    held: true,
  });
  assert.ok(texts(down).join('').includes('↓'));
  const fine = M.MpContextCell({
    num: 7,
    n: 100,
    p: 0.07,
    minN: 20,
    held: true,
  });
  assert.strictEqual(fine.props.style, undefined);
});

test('a run from before the +2SD column shows it as not counted', () => {
  assert.strictEqual(M.mpHasContext({}, 'above_2sd'), false);
  assert.strictEqual(
    M.mpHasContext({ context_counters: ['tier_b', 'above_2sd'] }, 'above_2sd'),
    true,
  );
  assert.strictEqual(M.mpHasContext({}, 'tier_b'), true);
  const old = M.MpContextCell({
    num: 0,
    n: 100,
    p: 0.02,
    minN: 20,
    held: false,
  });
  assert.ok(texts(old).join('').includes('—'));
});

test('the context definitions say real, or a data problem, in both directions', () => {
  const d = M.mpDefs({ method: 'who2007_monthly', floor_cm: 9 });
  assert.match(d.tier_b, /−3 SD/);
  assert.match(d.tier_b, /made up to look healthy/);
  assert.match(d.above_2sd, /older than five/);
  assert.match(d.above_2sd, /made up/);
  assert.match(d.above_2sd, /\+3 SD/);
  assert.match(d.context_flag, /Not an error/);
  // The page's baselines come from the whole programme, not the LLO filter.
  const p = M.mpContextBaseline(
    cells,
    Object.assign({}, ALL, { llo: 'A' }),
    cfg,
    'tier_b',
  );
  const all = M.mpSum(cells);
  assert.ok(Math.abs(p - all.tier_b / all.tier_b_assessed) < 1e-12);
});
