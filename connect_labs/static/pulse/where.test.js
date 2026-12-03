/**
 * Where we work — the filters and the table (where.js).
 *
 * The failure to guard is a filter that looks applied and is not: an LLO
 * filter that kept the unattributed history would show one partner's name over
 * everyone's delivery.
 */
import { describe, it, expect } from 'vitest';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));

function load() {
  const src = fs.readFileSync(path.join(here, 'where.js'), 'utf8');
  const win = {};
  new Function('window', src)(win);
  return win.PulseWhere;
}

const data = {
  areas: [
    { id: 'NG:w1', c: 'NG', lv: 3, n: ['Borno', 'Jere', 'Gongulong'] },
    { id: 'NG:w2', c: 'NG', lv: 3, n: ['Borno', 'MMC', 'Bolori'] },
  ],
  services: { chc: 'Child Health Campaign', kmc: 'Kangaroo Mother Care' },
  programs: { 7: 'CHC programme', 9: 'KMC programme' },
  opps: {
    1: {
      name: 'CHC Borno',
      org: 'a',
      active: true,
      end: '2027-01-31',
      program: 7,
      service: 'chc',
    },
    2: {
      name: 'KMC Borno',
      org: 'b',
      active: false,
      end: '2026-06-30',
      program: 9,
      service: 'kmc',
    },
  },
  orgs: { a: 'Partner A', b: 'Partner B' },
  // [area, service, program, opp, n, n_attributed, last]
  rows: [
    [0, 'chc', 7, null, 40, 0, '2026-10-01'],
    [0, 'chc', 7, 1, 2, 5, '2026-12-01'],
    [0, 'kmc', 9, null, 10, 0, '2026-05-01'],
    [1, 'kmc', 9, 2, 0, 3, '2026-11-20'],
  ],
};

describe('filterRows', () => {
  const W = load();

  it('an LLO filter keeps only rows attributed to that LLO', () => {
    const rows = W.filterRows(data, { org: 'a' });
    expect(rows).toEqual([[0, 'chc', 7, 1, 2, 5, '2026-12-01']]);
  });

  it('status uses the opportunity, or its program for history rows', () => {
    const active = W.filterRows(data, { status: 'active' });
    expect(active.map((r) => r[3])).toEqual([null, 1]);
    const inactive = W.filterRows(data, { status: 'inactive' });
    expect(inactive.map((r) => r[2])).toEqual([9, 9]);
  });

  it('admin filters match the area names', () => {
    expect(W.filterRows(data, { l2: 'MMC' }).length).toBe(1);
    expect(W.filterRows(data, { l1: 'Borno', service: 'chc' }).length).toBe(2);
  });
});

describe('areaServices and the stripe pattern', () => {
  const W = load();

  it('lists every service delivered in an area', () => {
    expect(W.areaServices(data.rows)).toEqual({
      0: ['chc', 'kmc'],
      1: ['kmc'],
    });
  });

  it('draws one band per colour', () => {
    const img = W.stripePixels(['#ff0000', '#0000ff'], 8);
    expect(img.width).toBe(8);
    const px = (x, y) =>
      Array.from(img.data.slice((y * 8 + x) * 4, (y * 8 + x) * 4 + 3));
    expect(px(0, 0)).toEqual([255, 0, 0]);
    expect(px(2, 0)).toEqual([0, 0, 255]);
  });
});

describe('buildTable', () => {
  const W = load();

  it('totals per service, recent per LLO, children per opportunity then history', () => {
    const table = W.buildTable(data, data.rows);
    expect(table.length).toBe(2);
    const first = table.find((t) => t.area.id === 'NG:w1');
    expect(first.services).toEqual({ chc: 42, kmc: 10 });
    expect(first.orgs).toEqual({ a: 5 });
    expect(first.end).toBe('2027-01-31');
    expect(first.children.map((c) => c.kind)).toEqual([
      'opp',
      'history',
      'history',
    ]);
    expect(first.children[0].name).toBe('CHC Borno');
  });
});
