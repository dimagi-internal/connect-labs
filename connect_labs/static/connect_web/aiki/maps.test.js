// @vitest-environment happy-dom
// Aiki's maps (aiki/AikiMaps.tsx): the same maps as connect-default's in Aiki's look. The look is
// colours, sizes and class names only; connect-default's look must stay exactly what it was.
import React from 'react';
import { createRoot } from 'react-dom/client';
import { act } from 'react-dom/test-utils';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { WORK_AREA_STATUSES, workAreaStatus } from '../geo';
import { statusCounts, workAreaFeatures } from '../maps';
import { DEFAULT_LOOK } from '../mapview';
import { AIKI_LOOK, AK, AikiWorkAreas, aikiAreaStatus } from './AikiMaps';

const AREAS = [
  {
    case_id: 'a',
    name: 'Gwale 1',
    status: 'VISITED',
    centroid: [12.0, 8.5],
    polygons: [
      [
        [
          [12.0, 8.5],
          [12.01, 8.5],
          [12.01, 8.51],
          [12.0, 8.5],
        ],
      ],
    ],
    expected_visit_count: 12,
    building_count: 40,
    ward: 'Gwale',
    lga: 'Gwale',
    state: 'Kano',
  },
  {
    case_id: 'b',
    name: 'Gwale 2',
    status: 'not_visited',
    centroid: [12.02, 8.52],
    polygons: [],
    expected_visit_count: null,
    building_count: 7,
  },
];

describe("connect-default's map look is unchanged", () => {
  it('keeps the pins, selection, picker pin, fix, label and frame it always had', () => {
    expect(DEFAULT_LOOK).toMatchObject({
      pin: '#4338ca',
      selected: '#1e1b4b',
      pickPin: '#dc2626',
      pinSize: 26,
      selectedPinSize: 34,
      fixStroke: '#2563eb',
      fixFill: '#3b82f6',
      labelClass: 'cw-map-label',
      frameClass: 'relative z-0 w-full overflow-hidden rounded-xl bg-slate-200',
    });
    expect(DEFAULT_LOOK.clusterStyle(34)).toContain('rgba(67,56,202,.9)');
    expect(DEFAULT_LOOK.pinSvg('#123456', 26)).toContain('fill="#123456"');
  });

  it('colours work areas with geo.ts by default', () => {
    const f = workAreaFeatures(AREAS);
    expect(f.areas[0].color).toBe(workAreaStatus('VISITED').color);
    expect(f.markers[0].color).toBe(workAreaStatus('NOT_VISITED').color);
  });
});

describe("Aiki's map look", () => {
  it("draws pins, clusters and the worker's position in Aiki's palette", () => {
    expect(AIKI_LOOK.pin).toBe(AK.brand);
    expect(AIKI_LOOK.pickPin).toBe(AK.alert);
    expect(AIKI_LOOK.fixStroke).toBe(AK.sky);
    expect(AIKI_LOOK.pinSvg(AK.brand, 34)).toContain(`fill="${AK.brand}"`);
    expect(AIKI_LOOK.clusterStyle(40)).toContain(AK.brand);
    expect(AIKI_LOOK.clusterStyle(40)).toContain('Noto Sans');
    expect(AIKI_LOOK.frameClass).toBe('akmap-map');
    expect(AIKI_LOOK.labelClass).toBe('akmap-label');
  });

  it('makes pins big enough for a thumb', () => {
    expect(AIKI_LOOK.pinSize).toBeGreaterThan(DEFAULT_LOOK.pinSize);
    expect(AIKI_LOOK.selectedPinSize).toBeGreaterThanOrEqual(44);
  });

  it('has every work area status geo.ts knows, with the same words', () => {
    for (const [key, { label }] of Object.entries(WORK_AREA_STATUSES))
      expect(aikiAreaStatus(key).label).toBe(label);
    expect(aikiAreaStatus('visited').color).toBe(AK.sun);
    expect(aikiAreaStatus('EXPECTED_VISIT_REACHED').color).toBe(AK.brand);
    expect(aikiAreaStatus('ON_HOLD')).toEqual({
      label: 'on hold',
      color: AK.ink3,
    });
    expect(aikiAreaStatus('').label).toBe('Unknown');
  });

  it('colours and counts work areas with its own palette, same order and counts', () => {
    const f = workAreaFeatures(AREAS, aikiAreaStatus);
    expect(f.areas.map((a) => [a.id, a.color])).toEqual([['a', AK.sun]]);
    expect(f.markers.map((m) => [m.id, m.color])).toEqual([['b', AK.sky]]);
    const plain = statusCounts(AREAS).map((c) => [c.status, c.count]);
    const aiki = statusCounts(AREAS, aikiAreaStatus);
    expect(aiki.map((c) => [c.status, c.count])).toEqual(plain);
    expect(aiki.map((c) => c.color)).toEqual([AK.sky, AK.sun]);
  });
});

describe("Aiki's work areas", () => {
  let root;
  let host;
  afterEach(() => {
    act(() => root?.unmount());
    host?.remove();
    vi.unstubAllGlobals();
  });

  it('lists the areas as Aiki cards that open the case in the app', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => ({
        ok: true,
        json: async () => ({ work_areas: AREAS }),
      })),
    );
    host = document.createElement('div');
    document.body.appendChild(host);
    root = createRoot(host);
    await act(async () => {
      root.render(
        React.createElement(AikiWorkAreas, { opportunityId: 'opp-1' }),
      );
    });
    const section = host.querySelector('[data-testid="cw-work-areas"]');
    expect(section).not.toBeNull();
    expect(section.className).toContain('akmap-areas');
    const legend = [...host.querySelectorAll('.akmap-legend li')].map(
      (li) => li.textContent,
    );
    expect(legend).toEqual(['Not visited1', 'Visited1']);
    const list = [...host.querySelectorAll('.akmap-seg button')].find((b) =>
      b.textContent.includes('List'),
    );
    await act(async () => list.click());
    const cards = host.querySelectorAll('[data-testid="cw-work-area"]');
    expect(cards).toHaveLength(2);
    expect(cards[0].textContent).toContain('Gwale, Gwale, Kano');
    expect(cards[0].querySelector('.akmap-facts').textContent).toContain('12');
    const open = cards[0].querySelector('[data-testid="cw-work-area-open"]');
    expect(open.className).toContain('ak-btn');
    expect(open.getAttribute('href')).toContain('opp-1');
  });
});
