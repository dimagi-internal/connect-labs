// @vitest-environment happy-dom
//
// The KMC worker review (kmc_flw_review_render.js), mounted against stand-ins for
// the endpoints it reads. What makes it safe to link to is what it does: it shows
// the programme report's own figures for one worker, asks only for that worker's
// rows, and never draws a failed read as an empty one.
import { describe, expect, test, vi } from 'vitest';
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
const measure = (indicator, unit) => ({ indicator, title: indicator, unit });
const WORKER = '10::worker_a';
const CASE = 'case-aaaa-1111';

const REPORT = {
  meta: { as_of: '2026-10-05', cases: 3 },
  deployment: { llo_map: { 10: 'Partner A' } },
  cMeasures: [
    measure('total_cases', 'count'),
    measure('pct_healthy_growth', '%'),
    measure('mortality', '%'),
  ],
  programInd: {
    total_cases: cell('total_cases', 900),
    pct_healthy_growth: cell('pct_healthy_growth', 0.61),
  },
  byLLO: [
    {
      llo: 'Partner A',
      ind: { pct_healthy_growth: cell('pct_healthy_growth', 0.52) },
    },
  ],
  byOpp: [
    { opp: 10, ind: { pct_healthy_growth: cell('pct_healthy_growth', 0.43) } },
  ],
  byFLW: [
    {
      key: WORKER,
      flw: 'worker_a',
      name: 'Worker A',
      llo: 'Partner A',
      opp: 10,
      n: 2,
      reds: 1,
      rows: [0, 1],
      ind: {
        total_cases: cell('total_cases', 2),
        pct_healthy_growth: cell('pct_healthy_growth', 0.34),
      },
    },
  ],
  cases: [
    {
      opportunity_id: 10,
      entity_id: CASE,
      reg_date: '2026-08-01',
      last_visit_date: '2026-10-01',
    },
    {
      opportunity_id: 10,
      entity_id: 'case-bbbb-2222',
      reg_date: '2026-08-02',
      last_visit_date: '2026-09-20',
    },
  ],
};
const CASE_ROWS = [
  {
    scope: 'case',
    case_id: '10|' + CASE,
    registered_cases: 100,
    registered_cases_denominator: 1,
    started_cases: 0,
    started_cases_denominator: 1,
    mortality: 0,
    mortality_denominator: 0,
  },
];
const VISITS = [
  { id: 501, visit_date: '2026-08-10', weight_g: 1800 },
  { id: 502, visit_date: '2026-08-20', weight_g: 2050 },
];
const saved = (payload) => ({
  source: 'stored',
  snapshot: { state: { snapshot: payload } },
});

// Order matters: the first route found in a URL answers it.
const routes = (over = {}) => ({
  '/run/77/snapshot/preview/': saved(REPORT),
  '/semantic/': { rows: CASE_ROWS },
  'alias=children': { rows: [] },
  'alias=visits': { rows: VISITS },
  '/visit-images/': {
    visit_images: {
      501: [
        { blob_id: 'other', question_id: 'face' },
        { blob_id: 'blob/501', question_id: 'x/upload_weight_image' },
      ],
    },
  },
  ...over,
});

function open({
  query = 'source_run=77&flw=' + encodeURIComponent(WORKER),
  config = {},
  over,
  createAudit = vi.fn(async () => ({ success: true, task_id: 't' })),
} = {}) {
  return mount('kmc_flw_review_render.js', {
    // No workflow id in the path, so the run's `definition_id` is what must carry it.
    url: '/labs/review/?owning_program_id=5&' + query,
    routes: routes(over),
    props: {
      // The `definition` prop is the record's data blob: it never carries an id.
      definition: {
        config: {
          source_workflow_id: 900,
          audit_recent_days: 30,
          scale_agent_by_llo: { 'Partner A': 'scale_dial_read' },
          ...config,
        },
      },
      instance: { id: 12, definition_id: 321, program_id: 5 },
      workers: [],
      pipelines: {},
      links: {},
      actions: { createAudit },
      onUpdateState: () => {},
      view: {},
    },
  });
}
const asked = (part) => fetched.filter((u) => u.includes(part));
const caseRow = (el, id = CASE) =>
  el.querySelector(`td[title="${id}"]`).closest('tr');

describe('the figures', () => {
  test('are the programme report’s own rows, from programme down to the worker', async () => {
    const el = await open();
    const at = Array.from(
      el
        .querySelectorAll('table')[0]
        .querySelectorAll('thead tr:last-child th'),
    ).findIndex((th) => textOf(th).startsWith('%healthy'));
    expect(at).toBeGreaterThan(0);
    expect(rowCells(el, 'Program')[at]).toBe('61.0%');
    expect(rowCells(el, 'Partner A')[at]).toBe('52.0%');
    expect(rowCells(el, 'Partner A · opp 10')[at]).toBe('43.0%');
    expect(rowCells(el, 'worker_a')[at]).toBe('34.0%');
  });

  test('opened on its own, it reads the newest saved report', async () => {
    const el = await open({
      query: 'flw=' + encodeURIComponent(WORKER),
      over: {
        '/900/runs/history/': {
          runs: [
            { id: 70, state: { 'snapshot.meta.as_of': '2026-09-28' } },
            { id: 77, state: { 'snapshot.meta.as_of': '2026-10-05' } },
            { id: 78, state: {} },
          ],
        },
      },
    });
    expect(asked('/snapshot/preview/')).toHaveLength(1);
    expect(asked('/run/77/snapshot/preview/')).toHaveLength(1);
    expect(el.textContent).toContain('Worker A');
  });

  test('a report it cannot read is an error', async () => {
    const el = await open({
      over: {
        '/run/77/snapshot/preview/': status(403, { message: 'not your run' }),
      },
    });
    expect(el.textContent).toContain('not your run');
    expect(el.querySelector('table')).toBeNull();
  });

  test('a run saved under the old coded ids still reads', async () => {
    const old = {
      ...REPORT,
      programInd: {},
      byLLO: [],
      byOpp: [],
      cMeasures: [],
      byFLW: [{ ...REPORT.byFLW[0], ind: { C06: cell('C06', 0.99) } }],
      series: {
        N: {
          measures: [measure('N10', '%')],
          programme: { N10: cell('N10', 0.7) },
          byFLW: [{ key: WORKER, ind: { N10: cell('N10', 0.25) } }],
        },
      },
    };
    const el = await open({
      over: { '/run/77/snapshot/preview/': saved(old) },
    });
    expect(rowCells(el, 'Program')).toContain('70.0%');
    expect(rowCells(el, 'worker_a')).toContain('25.0%');
    // A workbook figure whose definition changed is left out, not relabelled.
    expect(rowCells(el, 'worker_a')).not.toContain('99.0%');
  });
});

describe('the case table', () => {
  test('asks for this worker’s cases as of the report and marks who counted', async () => {
    const el = await open();
    const [url] = asked('/semantic/');
    expect(url).toContain('/api/900/semantic/');
    expect(url).toContain('scopes=case&flw=' + encodeURIComponent(WORKER));
    expect(url).toContain('as_of=2026-10-05');
    const cells = Array.from(caseRow(el).cells).map(textOf);
    // In the denominator and counted; in it and not counted.
    expect(cells.filter((c) => c === '✓')).toHaveLength(2); // Counted, Reg
    expect(cells.filter((c) => c === '✗')).toHaveLength(1); // Started
    // Not in the denominator is neither alive nor dead.
    expect(cells).not.toContain('alive');
    expect(cells).not.toContain('died');
  });

  test.each(['cold_cache', 'partial_cache'])(
    'a %s answer is an error with a retry, not a blank table',
    async (flag) => {
      let tries = 0;
      const el = await open({
        over: {
          '/semantic/': () =>
            ++tries === 1 ? { [flag]: true, rows: [] } : { rows: CASE_ROWS },
        },
      });
      expect(el.textContent).toContain('Could not load the case figures');
      await click(byText(el, 'button', 'Retry'));
      expect(el.textContent).not.toContain('Could not load the case figures');
      expect(Array.from(caseRow(el).cells).map(textOf)).toContain('✗');
    },
  );

  test('a failed row read is not a worker with no cases', async () => {
    const el = await open({
      over: {
        '/run/77/snapshot/preview/': saved({ ...REPORT, cases: [] }),
        'alias=children': status(404),
      },
    });
    expect(el.textContent).toContain('Could not load this worker’s cases');
    expect(el.textContent).not.toContain('No cases for this worker');
  });
});

describe('its own row reads', () => {
  test('are addressed by the run’s definition id, one worker and one case at a time', async () => {
    const el = await open();
    await click(caseRow(el));
    const rows = asked('/pipeline-rows/');
    expect(rows).toHaveLength(2);
    for (const url of rows)
      expect(url).toMatch(/^\/labs\/workflow\/api\/321\/pipeline-rows\//);
    expect(rows[0]).toContain('alias=children&rows_opportunity_id=10');
    expect(rows[0]).toContain('username=worker_a');
    expect(rows[1]).toContain('alias=visits&rows_opportunity_id=10');
    expect(rows[1]).toContain('case_ids=' + CASE);
    expect(fetched.join(' ')).not.toContain('undefined');
  });

  test('a case’s weighings and their photos', async () => {
    const el = await open();
    await click(caseRow(el));
    expect(asked('/visit-images/')[0]).toContain('/api/10/visit-images/');
    expect(asked('/visit-images/')[0]).toContain('visit_ids=501,502');
    // The weight photo, not the first one on the visit.
    const photos = Array.from(el.querySelectorAll('img')).map((i) =>
      i.getAttribute('src'),
    );
    expect(photos).toEqual(['/audit/image/10/blob%2F501/']);
    expect(el.textContent).toContain('1 of 2 weighings photographed');
  });

  test('a failed weighings read is not a case with none', async () => {
    const el = await open({ over: { 'alias=visits': status(404) } });
    await click(caseRow(el));
    expect(el.textContent).toContain('Could not load the weight series');
    expect(el.textContent).not.toContain('No weighings recorded.');
  });
});

describe('links', () => {
  const query =
    'source_run=77&flw=' + encodeURIComponent(WORKER) + '&case=' + CASE;

  test('?case= opens that case, and the address follows the selection', async () => {
    const el = await open({ query });
    expect(el.textContent).toContain('Weight for age');
    await click(byText(el, 'button', 'Next →'));
    expect(window.location.search).toContain('case=case-bbbb-2222');
    await click(byText(el, 'button', 'close'));
    expect(window.location.search).not.toContain('case=');
  });

  test('without ?flw=, picking a worker opens it and puts it in the address', async () => {
    const el = await open({ query: 'source_run=77' });
    expect(el.textContent).toContain('Choose a worker');
    await click(byText(el, 'td', 'Worker A'));
    expect(el.textContent).toContain('Audit recent images');
    expect(new URL(window.location.href).searchParams.get('flw')).toBe(WORKER);
  });
});

test('the audit covers this worker’s recent weeks only, with their scale’s reader', async () => {
  const createAudit = vi.fn(async () => ({ success: true, task_id: 't' }));
  const el = await open({ createAudit });
  await click(byText(el, 'button', 'Audit recent images'));
  expect(createAudit).toHaveBeenCalledTimes(1);
  const [request] = createAudit.mock.calls[0];
  expect(request.opportunities.map((o) => o.id)).toEqual([10]);
  expect(request.ai_agent_id).toBe('scale_dial_read');
  expect(request.criteria).toMatchObject({
    granularity: 'per_flw',
    selected_flw_user_ids: ['worker_a'],
    start_date: '2026-09-01', // audit_recent_days before the last visit
    end_date: '2026-10-01',
  });
  expect(el.textContent).toContain('Audit queued for worker_a');
});
