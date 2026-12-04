import { describe, expect, it } from 'vitest';

import { endDateText, lastSyncText } from './Screens';
import { screenFromNavigation } from './state';
import fixtures from '../../connect_web/tests/fixtures/formplayer_responses.json';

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
