// @vitest-environment happy-dom
//
// The KMC programme report (kmc_programme_metrics_render.js), mounted: what the
// headline counts, what a run saved under the old indicator ids still shows, and
// the drill from the programme to one worker, their review and their photo audit.
import { describe, expect, test, vi } from 'vitest';
import {
  byText,
  click,
  fetched,
  mount,
  rowCells,
  textOf,
} from './mount_render.js';

const cell = (id, value, n = 40, band = 'green') => ({ id, value, n, band });
const measure = (indicator, unit) => ({ indicator, title: indicator, unit });
const total = (n) => ({ total_cases: cell('total_cases', n, n) });
const WORKER = {
  key: '10::worker_a',
  flw: 'worker_a',
  name: 'Worker A',
  llo: 'Partner A',
  opp: 10,
  n: 7,
  reds: 1,
  firstVisit: '2026-07-04',
  lastVisit: '2026-09-28',
  ind: total(7),
};
const PAYLOAD = {
  // One more case row than there are babies: the headline must be the indicator's count.
  meta: { as_of: '2026-10-05', cases: 8850, visits: 40000, opportunities: 1 },
  deployment: { llo_map: { 10: 'Partner A' } },
  cMeasures: [measure('total_cases', 'count'), measure('mortality', '%')],
  programInd: total(8823),
  byLLO: [
    {
      llo: 'Partner A',
      opps: [{ opp: 10, ind: total(610) }],
      ind: {
        ...total(612),
        registered_cases: cell('registered_cases', 555, 555),
        mortality: cell('mortality', 0.013, 612, 'notcredible'),
      },
    },
  ],
  byOpp: [{ opp: 10, ind: total(610) }],
  byFLW: [WORKER],
  cases: [],
  monthly: [],
  monthlyByScope: {
    'llo:Partner A': [
      { month: '2026-09', counts: { registered_cases: 31 }, ind: {} },
    ],
  },
};

const open = ({ payload = PAYLOAD, config = {}, createAudit } = {}) =>
  mount('kmc_programme_metrics_render.js', {
    url: '/labs/report/?owning_program_id=5',
    routes: {
      '/snapshot/preview/': { snapshot: { state: { snapshot: payload } } },
      '/runs/history/': { runs: [] },
    },
    props: {
      definition: {
        config: {
          scale_agent_by_llo: { 'Partner A': 'scale_dial_read' },
          ...config,
        },
      },
      instance: { id: 77, definition_id: 900, program_id: 5 },
      actions: { createAudit },
      view: {},
    },
  });
const headline = (el) => textOf(el.querySelector('h1').nextElementSibling);
const openOrganisation = (el) =>
  click(
    Array.from(el.querySelectorAll('td')).find((td) =>
      textOf(td).startsWith('Partner A'),
    ),
  );
const openWorker = async (el) => {
  await openOrganisation(el);
  await click(byText(el, 'td', 'Worker A'));
};

describe('the headline', () => {
  test('counts the babies the scorecard counts, for the programme and one organisation', async () => {
    const el = await open();
    expect(headline(el)).toMatch(/^8,823 babies/);
    await openOrganisation(el);
    expect(headline(el)).toMatch(/^612 babies/);
  });

  test('a real zero is an answer', async () => {
    expect(
      headline(await open({ payload: { ...PAYLOAD, programInd: total(0) } })),
    ).toMatch(/^0 babies/);
  });

  test('a run saved before the scorecard carried it falls back to the case rows', async () => {
    expect(
      headline(await open({ payload: { ...PAYLOAD, programInd: {} } })),
    ).toMatch(/^8,850 babies/);
  });
});

test('a figure that is not credible is shown, not blanked', async () => {
  const el = await open();
  const row = Array.from(el.querySelectorAll('tr')).find((tr) =>
    textOf(tr).startsWith('Partner A'),
  );
  expect(textOf(row)).toContain('1.3%');
});

test('too few cases is said with the measure’s own minimum', async () => {
  const el = await open({
    payload: {
      ...PAYLOAD,
      cMeasures: [{ ...measure('mortality', '%'), min_denominator: 50 }],
      byLLO: [
        {
          ...PAYLOAD.byLLO[0],
          ind: { mortality: cell('mortality', null, 31, 'insufficient') },
        },
      ],
    },
  });
  expect(el.querySelector('table').textContent).toContain('n<50');
});

test('a run saved under the old ids keeps only what still means the same, and says so', async () => {
  const el = await open({
    payload: {
      ...PAYLOAD,
      programInd: { C02: cell('C02', 0.99) },
      byLLO: [],
      series: {
        N: {
          measures: [measure('N01', 'count')],
          programme: { N01: cell('N01', 4321, 4321) },
        },
      },
    },
  });
  expect(headline(el)).toMatch(/^4,321 babies/);
  expect(el.textContent).toContain('This report was saved before');
  expect(el.textContent).not.toContain('99.0%');
});

describe('one worker', () => {
  test('links to the configured review, on this very run', async () => {
    const el = await open({
      config: { flw_review: { workflow_id: 321, run_id: 12 } },
    });
    await openWorker(el);
    const link = new URL(
      byText(el, 'a', 'Open worker review →').getAttribute('href'),
      'https://labs.example',
    );
    expect(link.pathname).toBe('/labs/workflow/321/run/');
    expect(Object.fromEntries(link.searchParams)).toEqual({
      run_id: '12',
      owning_program_id: '5',
      flw: '10::worker_a',
      source_run: '77',
    });
  });

  test('has no review link until one is configured', async () => {
    const el = await open();
    await openWorker(el);
    expect(byText(el, 'a', 'Open worker review →')).toBeUndefined();
  });

  test('is audited alone, over their own visits, with their scale’s reader', async () => {
    const createAudit = vi.fn(async () => ({ success: true, task_id: 't' }));
    const el = await open({ createAudit });
    await openWorker(el);
    await click(byText(el, 'button', 'Audit recent images'));
    const [request] = createAudit.mock.calls[0];
    expect(request.opportunities.map((o) => o.id)).toEqual([10]);
    expect(request.ai_agent_id).toBe('scale_dial_read');
    expect(request.criteria).toMatchObject({
      granularity: 'per_flw',
      selected_flw_user_ids: ['worker_a'],
      start_date: '2026-07-04',
      end_date: '2026-09-28',
    });
    expect(el.textContent).toContain('Audit queued for worker_a');
  });

  test('a refused audit says so', async () => {
    const createAudit = vi.fn(async () => ({
      success: false,
      error: 'no photos',
    }));
    const el = await open({ createAudit });
    await openWorker(el);
    await click(byText(el, 'button', 'Audit recent images'));
    expect(el.textContent).toContain('Could not open the audit: no photos');
  });
});

test('enrolment targets come from the workflow’s config, and only from there', async () => {
  const none = await open();
  expect(none.textContent).not.toContain('Enrollment against target');
});

test('a configured enrolment target is drawn', async () => {
  const el = await open({
    config: {
      enrollment_targets: {
        start: '2026-09',
        end: '2026-10',
        llos: { 'Partner A': { monthly: { '2026-09': 47, '2026-10': 47 } } },
      },
    },
  });
  expect(el.textContent).toContain('Enrollment against target');
  expect(el.textContent).toContain('94');
});

test('one read of the payload draws the page', async () => {
  await open();
  expect(fetched.filter((u) => u.includes('/snapshot/preview/'))).toHaveLength(
    1,
  );
  expect(fetched.join(' ')).not.toContain('/semantic/');
  expect(fetched.join(' ')).not.toContain('undefined');
});
