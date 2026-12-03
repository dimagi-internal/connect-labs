// Sprouts: what the screens compute from the cases (model.ts).
import { describe, expect, it } from 'vitest';

import {
  EMPTY_SEARCH,
  babiesAt,
  babyFromRow,
  childRecords,
  daysLate,
  filterCounts,
  glance,
  longDay,
  planSave,
  reportFromRow,
  sinceYesterday,
  usDate,
} from './model';

const baby = (o) =>
  babyFromRow({
    heel_status: 'none',
    heel_result: 'no_change',
    pulse_status: 'none',
    pulse_result: 'no_change',
    hearing_status: 'none',
    hearing_result: 'no_change',
    ...o,
  });

const charlotte = baby({
  case_id: 'p1',
  child_name: 'Charlotte Miller',
  birth_facility: 'Parkview Regional Medical Center',
  heel_status: 'open',
  heel_note: 'In NICU, not yet screened',
  heel_result: 'not_updated',
  hearing_status: 'open',
  hearing_result: 'not_updated',
  last_updated: '2026-11-10',
});
const vasquez = baby({
  case_id: 'p2',
  child_name: 'Baby Boy Vasquez',
  birth_facility: 'Parkview Regional Medical Center',
  hearing_status: 'open',
  hearing_result: 'not_updated',
  last_updated: '2026-11-09',
});
const olivia = baby({
  case_id: 'b8',
  child_name: 'Olivia Bennett',
  birth_facility: 'Parkview Regional Medical Cntr.',
  last_updated: '2026-11-18',
});
const isabella = baby({
  case_id: 'b2',
  child_name: 'Isabella Ramos',
  birth_facility: 'IU Health Bloomington Hospital',
  followup: 'Hearing: Diagnosis to record',
  recent_event: 'Evaluation from Bloomington: did not pass.',
  recent_event_at: '12/01, 3:40 PM',
  last_updated: '2026-12-01',
});
const gianna = baby({
  case_id: 'b3',
  child_name: 'Gianna DeLuca',
  followup: 'Hearing: Toolkit due',
  recent_event: 'Her toolkit was due 11/30 and has not gone out.',
  recent_event_at: '12/01',
  last_updated: '2026-11-28',
});

const report = reportFromRow({
  case_id: 'r1',
  facility: 'Parkview Regional Medical Center',
  month_label: 'October 2026',
  due_date: '2026-11-15',
  report_status: 'open',
  live_births: '212',
  reporter: 'Laura Mitchell',
  heel_status: 'open',
  heel_screened: '210',
  pulse_status: 'complete',
  pulse_completed_note: '11/30, Laura Mitchell',
  hearing_status: 'open',
  hearing_screened: '209',
  history_json: JSON.stringify([
    {
      icon: 'doc',
      who: 'October started',
      date: '11/03',
      text: 'Laura Mitchell.',
    },
  ]),
  contacts_json: 'not json',
});

const today = new Date(2026, 11, 3);

describe('dates', () => {
  it('reads and writes them as the screens show them', () => {
    expect(usDate('2026-11-20')).toBe('11/20/2026');
    expect(usDate('sometime')).toBe('sometime');
    expect(longDay(new Date(2026, 11, 2))).toBe('Wednesday, December 2');
    expect(daysLate('2026-11-15', today)).toBe(18);
  });
});

describe('the coordinator home', () => {
  it('counts follow-ups at a glance from the babies and the open reports', () => {
    const items = glance(
      [charlotte, vasquez, isabella, gianna],
      [report],
      today,
      (id) => `/r/${id}`,
    );
    const by = Object.fromEntries(items.map((i) => [i.key, i]));
    expect(by.hearing.count).toBe(2);
    expect(by.hearing.chips).toEqual([
      { text: '1 diagnosis to record', tone: 'red' },
    ]); // toolkit is Early Intervention's
    expect(by.early.chips).toEqual([
      { text: '1 toolkit overdue', tone: 'red' },
    ]);
    expect(by.assignments.count).toBe(2);
    expect(by.assignments.chips.map((c) => c.text)).toEqual([
      '1 heel stick screen open',
      '2 hearing screens open',
    ]);
    expect(by.facility).toMatchObject({ count: 1, href: '/r/r1' });
    expect(by.facility.chips[0].text).toBe(
      'Parkview October report 18 days late',
    );
  });

  it('lists what happened since yesterday, newest first', () => {
    expect(
      sinceYesterday([gianna, isabella]).map((s) => [s.name, s.icon]),
    ).toEqual([
      ['Isabella Ramos', 'arrow'],
      ['Gianna DeLuca', 'clock'],
    ]);
  });

  it('shows the most recently updated children, or every match of a search', () => {
    expect(
      childRecords([charlotte, isabella, olivia], EMPTY_SEARCH, 2).map(
        (b) => b.id,
      ),
    ).toEqual(['b2', 'b8']);
    expect(
      childRecords([charlotte, isabella], {
        ...EMPTY_SEARCH,
        name: 'miller',
      }).map((b) => b.id),
    ).toEqual(['p1']);
    expect(
      childRecords([charlotte, isabella], {
        ...EMPTY_SEARCH,
        openOnly: true,
      }).map((b) => b.id),
    ).toEqual(['b2']);
  });
});

describe('the monthly report', () => {
  const babies = babiesAt(
    [charlotte, vasquez, olivia, isabella],
    report.facility,
  );

  it('holds the babies born at the facility, however its name is shortened', () => {
    expect(babies.map((b) => b.id)).toEqual(['p1', 'p2', 'b8']); // most waiting first, then by name
  });

  it('closes only a screen that was open', () => {
    const plan = planSave(
      report,
      babies,
      { p2: { heel: 'passed' } },
      {},
      today,
    );
    expect(plan.babies[0].answers).toEqual({
      last_updated: '2026-12-03',
      report_month: 'October 2026',
      heel_result: 'passed',
    });
    expect(plan.report.heel_screened).toBeUndefined();
  });

  it('counts each filter from the saved cases and the unsaved choices', () => {
    expect(filterCounts(babies, {})).toEqual({
      needs: 2,
      heel: 1,
      hearing: 2,
      unsaved: 0,
      all: 3,
    });
    expect(filterCounts(babies, { p1: { heel: 'passed' } }).unsaved).toBe(1);
    expect(filterCounts(babies, { p1: { heel: 'not_updated' } }).unsaved).toBe(
      0,
    ); // back to what it was
  });

  it('plans one update per changed baby and one report update with a history entry', () => {
    const plan = planSave(
      report,
      babies,
      { p1: { heel: 'passed' }, p2: { hearing: 'no_change' } },
      { hearing_home: '2' },
      today,
    );
    expect(plan.babies).toEqual([
      {
        caseId: 'p1',
        name: 'Charlotte Miller',
        answers: {
          last_updated: '2026-12-03',
          report_month: 'October 2026',
          heel_result: 'passed',
          heel_status: 'complete',
          heel_note: '',
        },
        summary: ['heel stick screened, passed'],
      },
      {
        caseId: 'p2',
        name: 'Baby Boy Vasquez',
        answers: {
          last_updated: '2026-12-03',
          report_month: 'October 2026',
          hearing_result: 'no_change',
        },
        summary: ['hearing no change'],
      },
    ]);
    expect(plan.report.heel_screened).toBe('211');
    expect(plan.report.hearing_screened).toBeUndefined();
    expect(plan.report.hearing_home).toBe('2');
    const history = JSON.parse(plan.report.history_json);
    expect(history[0]).toEqual({
      icon: 'doc',
      who: 'Report updated',
      date: '12/03',
      text: 'Laura Mitchell. Charlotte Miller: heel stick screened, passed; Baby Boy Vasquez: hearing no change; Hearing home births 2.',
    });
    expect(history[1].who).toBe('October started');
  });

  it('reads a report even when its JSON columns are broken', () => {
    expect(report.contacts).toEqual([]);
    expect(report.screens.pulse.complete).toBe(true);
    expect(report.liveBirths).toBe(212);
  });
});
