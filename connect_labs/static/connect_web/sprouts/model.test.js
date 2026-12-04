// Sprouts: what the screens compute from the cases (model.ts).
import { describe, expect, it } from 'vitest';

import {
  childUrl,
  homeUrl,
  listUrl,
  recordsUrl,
  reportUrl,
  safeBack,
} from './client';
import {
  EMPTY_SEARCH,
  ageText,
  babiesAt,
  chipBabies,
  facilitySlug,
  partners,
  reportFromChildSave,
  sameFacility,
  screensUpdate,
  searchFromQuery,
  searchToQuery,
  sortBabies,
  worklist,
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
const urls = {
  list: (key, chip) => `/l/${key}/${chip || ''}`,
  report: (id) => `/r/${id}`,
  reports: () => '/reports',
};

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
      urls,
    );
    const by = Object.fromEntries(items.map((i) => [i.key, i]));
    expect(by.hearing.count).toBe(2);
    expect(by.hearing.chips).toEqual([
      {
        text: '1 diagnosis to record',
        tone: 'red',
        key: 'diagnosis-to-record',
        href: '/l/hearing/diagnosis-to-record',
      },
    ]); // toolkit is Early Intervention's
    expect(by.hearing.href).toBe('/l/hearing/');
    expect(by.early.chips).toEqual([
      {
        text: '1 toolkit overdue',
        tone: 'red',
        key: 'toolkit-overdue',
        href: '/l/early/toolkit-overdue',
      },
    ]);
    expect(by.assignments.count).toBe(2);
    expect(by.assignments.chips.map((c) => c.text)).toEqual([
      '1 heel stick screen open',
      '2 hearing screens open',
    ]);
    expect(by.facility).toMatchObject({ count: 1, href: '/reports' });
    expect(by.facility.chips[0].href).toBe('/r/r1');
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

describe('worklists', () => {
  const all = [charlotte, vasquez, olivia, isabella, gianna];
  const mateo = baby({
    case_id: 'b9',
    child_name: 'Mateo Ruiz',
    followup: 'Hearing: Pending',
  });
  const elias = baby({
    case_id: 'b10',
    child_name: 'Elias Varga',
    followup: 'GBYS: Enrolled',
  });
  const micah = baby({
    case_id: 'b11',
    child_name: 'Micah Sanders',
    followup: 'Hearing: Early intervention',
  });
  const elijah = baby({
    case_id: 'b12',
    child_name: 'Elijah Thompson',
    transfer_note: 'Transferred in from Lutheran, 10/19',
  });
  const everyone = [...all, mateo, elias, micah, elijah];

  it('lists exactly the babies each glance row counts', () => {
    const items = glance(everyone, [report], today, urls);
    for (const item of items.filter((i) => i.key !== 'facility')) {
      const list = worklist(item.key, everyone);
      expect(list.babies.length).toBe(item.count);
      expect(list.chips.map((c) => c.text)).toEqual(
        item.chips.map((c) => c.text),
      );
      // Each chip's filter holds as many babies as the chip says.
      for (const c of list.chips)
        expect(chipBabies(list, c.key).length).toBe(
          Number(c.text.split(' ')[0]),
        );
    }
    expect(worklist('hearing', everyone).babies.map((b) => b.id)).toEqual([
      'b3',
      'b2',
      'b9',
      'b11',
    ]); // by name
    expect(
      chipBabies(worklist('hearing', everyone), 'pending').map((b) => b.id),
    ).toEqual(['b9']);
    expect(chipBabies(worklist('hearing', everyone), 'nope')).toEqual([]);
    expect(worklist('early', everyone).babies.map((b) => b.id)).toEqual([
      'b3',
      'b11',
    ]);
    expect(worklist('guides', everyone).chips).toEqual([
      { text: '1 family with a guide', tone: 'yellow', key: 'with-a-guide' },
    ]);
    expect(
      chipBabies(worklist('assignments', everyone), 'hearing').map((b) => b.id),
    ).toEqual(['p2', 'p1']);
    expect(worklist('transfers', everyone).chips[0].text).toBe(
      '1 transferred in',
    );
  });
});

describe('partners', () => {
  const arnett = baby({
    case_id: 'a1',
    child_name: 'A',
    birth_facility: 'IU Health Arnett Hospital',
    county: 'Tippecanoe',
    followup: 'GBYS: Enrolled',
  });
  const bloom = { ...isabella };

  it('matches a facility however its name is shortened, and keeps different hospitals apart', () => {
    expect(
      sameFacility(
        'Parkview Regional Medical Cntr.',
        'Parkview Regional Medical Center',
      ),
    ).toBe(true);
    expect(
      sameFacility('Parkview Regional', 'Parkview Regional Medical Center'),
    ).toBe(true);
    expect(
      sameFacility(
        'IU Health Arnett Hospital',
        'IU Health Bloomington Hospital',
      ),
    ).toBe(false);
    expect(facilitySlug('Sidney & Lois Eskenazi Hospital')).toBe(
      'sidney-lois-eskenazi-hospital',
    );
  });

  it('derives the birth facilities from the baby cases, with what is open at each', () => {
    const list = partners(
      [charlotte, vasquez, olivia, bloom, arnett],
      [report],
    );
    expect(list.map((p) => [p.name, p.babies.length])).toEqual([
      ['IU Health Arnett Hospital', 1],
      ['IU Health Bloomington Hospital', 1],
      ['Parkview Regional Medical Center', 3],
    ]);
    const park = list[2];
    expect(park.slug).toBe('parkview-regional-medical-center');
    expect(park.openScreens).toBe(3); // Charlotte heel + hearing, Vasquez hearing
    expect(park.openReport.id).toBe('r1');
    expect(list[0].openFollowups).toBe(1);
    expect(list[0].openReport).toBe(null);
  });

  it('keeps the report page to its own facility', () => {
    expect(
      babiesAt([charlotte, arnett, bloom], 'IU Health Arnett Hospital').map(
        (b) => b.id,
      ),
    ).toEqual(['a1']);
  });
});

describe('Child Records search and sort', () => {
  it('reads the search and the sort from the query string and writes them back', () => {
    const { search, sort } = searchFromQuery(
      '?name=mil&open=1&sort=name&dir=asc&evil=1',
    );
    expect(search).toEqual({ ...EMPTY_SEARCH, name: 'mil', openOnly: true });
    expect(sort).toEqual({ key: 'name', dir: 'asc' });
    expect(searchToQuery(search, sort)).toBe(
      'name=mil&open=1&sort=name&dir=asc',
    );
    expect(searchToQuery(EMPTY_SEARCH)).toBe('');
    expect(searchFromQuery('sort=bogus').sort).toEqual({
      key: 'updated',
      dir: 'desc',
    });
  });

  it('sorts on any column, newest update first by default, empties last', () => {
    const list = [charlotte, isabella, olivia, gianna];
    expect(sortBabies(list).map((b) => b.id)).toEqual(['b2', 'b3', 'b8', 'p1']);
    expect(
      sortBabies(list, { key: 'name', dir: 'asc' }).map((b) => b.name),
    ).toEqual([
      'Charlotte Miller',
      'Gianna DeLuca',
      'Isabella Ramos',
      'Olivia Bennett',
    ]);
    expect(
      sortBabies(list, { key: 'followup', dir: 'asc' }).map((b) => b.id),
    ).toEqual(['b2', 'b3', 'p1', 'b8']);
    expect(
      sortBabies(list, { key: 'followup', dir: 'desc' }).map((b) => b.id),
    ).toEqual(['b3', 'b2', 'p1', 'b8']);
    expect(
      childRecords(list, EMPTY_SEARCH, Infinity, {
        key: 'name',
        dir: 'desc',
      })[0].name,
    ).toBe('Olivia Bennett');
  });
});

describe('a child page', () => {
  it('submits the same "Update screens" answers the report page would', () => {
    const u = screensUpdate(
      charlotte,
      { heel: 'passed' },
      today,
      'October 2026',
    );
    const plan = planSave(
      report,
      [charlotte],
      { p1: { heel: 'passed' } },
      {},
      today,
    );
    expect(u.update).toEqual(plan.babies[0]);
    expect(u.screened).toEqual(['heel']);
    expect(screensUpdate(charlotte, {}, today)).toBe(null);
    expect(screensUpdate(charlotte, { heel: 'not_updated' }, today)).toBe(null); // unchanged
    const f = screensUpdate(charlotte, {}, today, '', 'Hearing: Pending');
    expect(f.update.answers).toEqual({
      last_updated: '2026-12-03',
      followup: 'Hearing: Pending',
    });
  });

  it('counts a screen done on the child page on the open report, as the report would', () => {
    const u = screensUpdate(
      charlotte,
      { heel: 'passed', hearing: 'refused' },
      today,
      'October 2026',
    );
    const out = reportFromChildSave(report, u, today);
    expect(out.heel_screened).toBe('211'); // refused closes hearing but isn't screened here
    expect(out.hearing_screened).toBeUndefined();
    const history = JSON.parse(out.history_json);
    expect(history[0]).toEqual({
      icon: 'check',
      who: 'Screen recorded',
      date: '12/03',
      text: 'Charlotte Miller: heel stick screened, passed, hearing parents refused. From the child’s record.',
    });
    expect(history[1].who).toBe('October started');
    expect(
      reportFromChildSave(
        report,
        screensUpdate(charlotte, {}, today, '', 'x'),
        today,
      ),
    ).toBe(null);
  });

  it('says how old the baby is', () => {
    expect(ageText('2026-11-30', today)).toBe('3 days');
    expect(ageText('2026-10-24', today)).toBe('5 weeks');
    expect(ageText('2025-12-05', today)).toBe('11 months');
    expect(ageText('', today)).toBe('');
  });
});

describe('links', () => {
  it('keep the opportunity the page was opened with', () => {
    const opp = '7050e6f0-4fd9-4415-8b07-ed81c1f7623d';
    expect(homeUrl(opp)).toBe(`/connect-web/x/sprouts/?opportunity=${opp}`);
    expect(homeUrl()).toBe('/connect-web/x/sprouts/');
    expect(reportUrl('r1', opp)).toBe(
      `/connect-web/x/sprouts/report/r1/?opportunity=${opp}`,
    );
    expect(listUrl('hearing', opp, 'pending')).toBe(
      `/connect-web/x/sprouts/list/hearing/?opportunity=${opp}&chip=pending`,
    );
    expect(recordsUrl(opp, 'name=mil')).toBe(
      `/connect-web/x/sprouts/records/?opportunity=${opp}&name=mil`,
    );
    expect(recordsUrl(null, 'name=mil')).toBe(
      '/connect-web/x/sprouts/records/?name=mil',
    );
    expect(childUrl('c1', null, '/connect-web/x/sprouts/records/?name=a')).toBe(
      '/connect-web/x/sprouts/child/c1/?from=%2Fconnect-web%2Fx%2Fsprouts%2Frecords%2F%3Fname%3Da',
    );
  });

  it('only go back to a Sprouts page on this site', () => {
    const origin = 'https://labs.example';
    expect(
      safeBack('/connect-web/x/sprouts/list/hearing/?chip=a', origin),
    ).toBe('/connect-web/x/sprouts/list/hearing/?chip=a');
    expect(
      safeBack('https://evil.example/connect-web/x/sprouts/', origin),
    ).toBe('');
    expect(safeBack('//evil.example/connect-web/x/sprouts/', origin)).toBe('');
    expect(safeBack('/connect-web/x/sprouts/../../admin/', origin)).toBe('');
    expect(safeBack(null, origin)).toBe('');
  });
});
