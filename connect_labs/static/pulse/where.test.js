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
      connect_url: 'https://connect.dimagi.com/a/pm/opportunity/1/',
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
  countries: { NG: { name: 'Nigeria', level_names: ['State', 'LGA', 'Ward'] } },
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
    expect(W.filterRows(data, { orgs: ['a'] })).toEqual([
      [0, 'chc', 7, 1, 2, 5, '2026-12-01'],
    ]);
  });

  it('filters take several values at once', () => {
    expect(W.filterRows(data, { orgs: ['a', 'b'] }).map((r) => r[3])).toEqual([
      1, 2,
    ]);
    expect(W.filterRows(data, { services: ['chc', 'kmc'] }).length).toBe(4);
    expect(W.filterRows(data, { opps: ['2'] }).map((r) => r[0])).toEqual([1]);
  });

  it('status uses the opportunity, and drops history no visit attributes', () => {
    expect(W.filterRows(data, { status: 'active' }).map((r) => r[3])).toEqual([
      1,
    ]);
    expect(W.filterRows(data, { status: 'inactive' }).map((r) => r[3])).toEqual(
      [2],
    );
  });

  it('admin filters match the area names; the old single-value keys still work', () => {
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
    const px = (x, y) =>
      Array.from(img.data.slice((y * 8 + x) * 4, (y * 8 + x) * 4 + 3));
    expect(px(0, 0)).toEqual([255, 0, 0]);
    expect(px(2, 0)).toEqual([0, 0, 255]);
  });
});

describe('buildTable, the popup and the CSV', () => {
  const W = load();

  it('one total per area; children per service then LLO then opportunity, with the Connect link', () => {
    const table = W.buildTable(data, data.rows);
    const first = table.find((t) => t.area.id === 'NG:w1');
    expect(first.total).toBe(52);
    expect(first.end).toBe('2027-01-31');
    expect(
      first.children.map((c) => [
        c.serviceName,
        c.kind,
        c.orgName,
        c.oppName,
        c.n,
      ]),
    ).toEqual([
      ['Child Health Campaign', 'opp', 'Partner A', 'CHC Borno', 2],
      ['Child Health Campaign', 'history', null, null, 40],
      ['Kangaroo Mother Care', 'history', null, null, 10],
    ]);
    expect(first.children[0].connectUrl).toBe(
      'https://connect.dimagi.com/a/pm/opportunity/1/',
    );
  });

  it('the popup names the services and the LLOs', () => {
    const s = W.areaSummary(data, data.rows, 0);
    expect(s.place).toBe('Borno › Jere › Gongulong');
    expect(s.services).toEqual([
      ['Child Health Campaign', 42],
      ['Kangaroo Mother Care', 10],
    ]);
    expect(s.llos).toEqual(['Partner A']);
  });

  it('the CSV has one line per service, LLO and opportunity, quoting what needs it', () => {
    const csv = W.tableCsv(data, W.buildTable(data, data.rows)).split('\n');
    expect(csv[0]).toBe(
      'Country,Level 1,Level 2,Level 3,Service,LLO,Opportunity,Program,Opp end date,Services delivered,Connect link',
    );
    expect(csv[1]).toBe(
      'Nigeria,Borno,Jere,Gongulong,Child Health Campaign,Partner A,CHC Borno,CHC programme,2027-01-31,2,https://connect.dimagi.com/a/pm/opportunity/1/',
    );
    expect(csv.length).toBe(5);
  });
});
