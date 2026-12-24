// @vitest-environment happy-dom
//
// One opportunity's own report (kmc_opp_report_render.js), mounted: it shows this
// opportunity's saved or live figures and names its own workers; the other
// organisations it is ranked against are never named; and a failed read is never
// drawn as missing data.
import { describe, expect, test } from 'vitest';
import {
  byText,
  click,
  fetched,
  mount,
  rowCells,
  status,
  textOf,
} from './mount_render.js';

const cell = (id, value, n = 40, band = 'green') => ({ id, value, n, band });
const HEALTHY = {
  indicator: 'pct_healthy_growth',
  title: 'Healthy growth',
  category: 'Growth',
  unit: '%',
  direction: 'higher',
  series: 'kmc',
};
const PAYLOAD = {
  meta: { as_of: '2026-10-05', cases: 2, visits: 9 },
  deployment: { llo_map: { 10: 'Partner A' } },
  cMeasures: [HEALTHY],
  programInd: { pct_healthy_growth: cell('pct_healthy_growth', 0.43) },
  byFLW: [
    {
      key: '10::worker_a',
      username: 'worker_a',
      opp: 10,
      rows: [0, 1],
      ind: { pct_healthy_growth: cell('pct_healthy_growth', 0.34) },
    },
  ],
  cases: [
    { entity_id: 'case-1', last_visit_date: '2026-09-20' },
    { entity_id: 'case-2', last_visit_date: '2026-10-01' },
  ],
};
// A name and a worker the store should never send; if it did, the page must not
// show them.
const BENCH = {
  cohorts: { c1: { as_of: '2026-10-05' } },
  indicators: {
    c1: {
      kmc: {
        pct_healthy_growth: {
          organisations: {
            own: { value: 0.52, band: 'green' },
            others: [
              {
                value: 0.71,
                band: 'green',
                organisation: 'Partner Hidden',
                flw_username: 'hidden_worker',
              },
              { value: null, band: 'insufficient' },
            ],
          },
        },
      },
    },
  },
};
const routes = (over = {}) => ({
  '/snapshot/preview/': { snapshot: { state: { snapshot: PAYLOAD } } },
  '/runs/history/': { runs: [] },
  '/labs/benchmarks/api/10/': BENCH,
  ...over,
});

const open = ({ over, view = {}, config = {} } = {}) =>
  mount('kmc_opp_report_render.js', {
    url: '/labs/report/?opportunity_id=10',
    routes: routes(over),
    props: {
      // The `definition` prop is the record's data blob: it never carries an id.
      definition: {
        config: {
          scorecard_columns: [
            { id: 'pct_healthy_growth', label: 'Healthy', pct: true },
          ],
          scorecard_groups: [{ label: 'Growth', span: 1 }],
          ...config,
        },
      },
      instance: { id: 12, definition_id: 321, opportunity_id: 10 },
      actions: {},
      view,
    },
  });
const benchmarks = async (el) => {
  await click(byText(el, 'button', 'Benchmarks'));
  return el;
};

describe('the figures', () => {
  test('a run in progress is previewed; its workers are named, with their own figures', async () => {
    const el = await open();
    expect(
      fetched.filter((u) => u.includes('/run/12/snapshot/preview/')),
    ).toHaveLength(1);
    const row = rowCells(el, 'worker_a');
    expect(row).toContain('34.0%');
    expect(row[1]).toBe('2');
    // The run knows its definition; the prop does not.
    expect(
      fetched.some((u) => u.startsWith('/labs/workflow/api/321/runs/history/')),
    ).toBe(true);
    expect(fetched.join(' ')).not.toContain('undefined');
  });

  test('a completed run is read off the run, not computed again', async () => {
    const el = await open({
      view: { isCompleted: true, state: { snapshot: PAYLOAD } },
      over: { '/snapshot/preview/': status(500) },
    });
    expect(
      fetched.filter((u) => u.includes('/snapshot/preview/')),
    ).toHaveLength(0);
    expect(rowCells(el, 'worker_a')).toContain('34.0%');
  });

  test('a failed read is an error with a retry, not an empty report', async () => {
    let tries = 0;
    const el = await open({
      over: {
        '/snapshot/preview/': () =>
          ++tries === 1
            ? status(504, { error: 'took too long' })
            : { snapshot: { state: { snapshot: PAYLOAD } } },
      },
    });
    expect(el.textContent).toContain(
      'The figures could not be read: took too long',
    );
    expect(el.querySelector('table')).toBeNull();
    await click(
      Array.from(el.querySelectorAll('button')).find((b) =>
        /retry|try again/i.test(textOf(b)),
      ),
    );
    expect(rowCells(el, 'worker_a')).toContain('34.0%');
  });
});

describe('the benchmark', () => {
  test('ranks this organisation among others it never names', async () => {
    const el = await benchmarks(await open());
    const row = Array.from(el.querySelectorAll('button')).find((b) =>
      textOf(b).startsWith('Healthy growth'),
    );
    expect(textOf(row)).toContain('52.0%');
    expect(textOf(row)).toContain('2nd of 2');
    expect(textOf(row)).toContain('1 too few babies');
    await click(row);
    expect(el.innerHTML).not.toContain('Partner Hidden');
    expect(el.innerHTML).not.toContain('hidden_worker');
    expect(el.textContent).toContain('Partner A (you)');
  });

  test('none published yet is explained, not an error', async () => {
    const el = await benchmarks(
      await open({ over: { '/labs/benchmarks/api/10/': { cohorts: {} } } }),
    );
    expect(el.textContent).toContain('No organization benchmark is published');
    expect(el.textContent).not.toContain('could not be read');
  });

  test('a failed request is an error, not an empty benchmark', async () => {
    const el = await benchmarks(
      await open({
        over: { '/labs/benchmarks/api/10/': status(500, { error: 'down' }) },
      }),
    );
    expect(el.textContent).toContain('The benchmark could not be read: down');
    expect(el.textContent).not.toContain(
      'No organization benchmark is published',
    );
  });
});
