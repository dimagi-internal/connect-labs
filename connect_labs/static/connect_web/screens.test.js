import { describe, expect, it } from 'vitest';

import { endDateText, lastSyncText, visitsRow } from './Screens';
import { screenFromNavigation } from './state';
import fixtures from '../../connect_web/tests/fixtures/formplayer_responses.json';

describe("the job card's visits row (updateConnectJobProgress)", () => {
  it('shows Daily Visits today/max with a bar, green once the maximum is reached', () => {
    expect(visitsRow({ visitsRow: true, visitsToday: 2, dailyMax: 5 })).toEqual(
      {
        title: 'Daily Visits',
        count: '2/5',
        pct: 40,
        reached: false,
      },
    );
    const full = visitsRow({ visitsRow: true, visitsToday: 6, dailyMax: 5 });
    expect(full.count).toBe('6/5');
    expect(full.pct).toBe(100);
    expect(full.reached).toBe(true);
  });

  it('shows Visits Completed Today and the count alone with no daily maximum', () => {
    expect(visitsRow({ visitsRow: true, visitsToday: 3, dailyMax: 0 })).toEqual(
      {
        title: 'Visits Completed Today',
        count: '3',
        pct: null,
        reached: false,
      },
    );
    expect(
      visitsRow({ visitsRow: true, visitsToday: 0, dailyMax: null }).count,
    ).toBe('0');
  });

  it('has no row for a learn app or a finished job, nor before the count is known', () => {
    expect(visitsRow({ visitsToday: 2, dailyMax: 5 })).toBeNull();
    expect(
      visitsRow({ visitsRow: false, visitsToday: 2, dailyMax: 5 }),
    ).toBeNull();
    expect(
      visitsRow({ visitsRow: true, visitsToday: null, dailyMax: 5 }),
    ).toBeNull();
  });
});

describe('CommCare home screen text', () => {
  it('formats the project end date as the job card does', () => {
    expect(endDateText('2026-12-31')).toBe('Dec 31, 2026');
    expect(endDateText('2027-04-27T00:00:00Z')).toBe('Apr 27, 2027');
    expect(endDateText('')).toBe('');
    expect(endDateText(null)).toBe('');
    expect(endDateText('soon')).toBe('');
  });

  it('says when the worker last synced (home.sync.message.last)', () => {
    expect(lastSyncText(null)).toBe('never');
    const at = new Date(2026, 11, 4, 14, 6, 18).getTime();
    expect(lastSyncText(at, at + 60_000)).toBe('2:06:18 PM');
    expect(lastSyncText(at, at + 2 * 86_400_000)).toContain('12/4/2026');
  });
});

describe('menu layout', () => {
  it("keeps Formplayer's layoutStyle so a grid menu draws as a grid", () => {
    const grid = screenFromNavigation(
      { ...fixtures.menu_start, layoutStyle: 'grid' },
      [],
    );
    expect(grid.kind).toBe('menu');
    expect(grid.layoutStyle).toBe('grid');
    expect(screenFromNavigation(fixtures.menu_start, []).layoutStyle).toBe(
      null,
    );
  });
});
