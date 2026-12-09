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
  assert.ok(t.includes('106'));
  assert.ok(t.includes('received RUTF'));
  assert.deepStrictEqual(log, []);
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
