// Maps in the player: reading locations and boundaries, building markers and areas, clusters,
// tiles, the List / Map toggle, a map-picked geopoint, work areas, and finding a case in the app.
import { describe, expect, it } from 'vitest';

import fixtures from '../../connect_web/tests/fixtures/work_areas.json';
import players from '../../connect_web/tests/fixtures/formplayer_responses.json';
import {
  CLUSTER_MIN,
  PICKED_ACCURACY,
  answerAltitude,
  boundsOf,
  buildFeatures,
  clusterMarkers,
  hasMap,
  initialView,
  mapFields,
  parseBoundary,
  parseColor,
  parsePoint,
  parseRing,
  parseWkt,
  pickedAnswer,
  ringCenter,
  tileLayers,
  workAreaStatus,
} from './geo';
import { statusCounts, workAreaFeatures } from './maps';
import { caseParam, locateCase, visibleColumns } from './state';

const clone = (x) => JSON.parse(JSON.stringify(x));

describe('points', () => {
  it('reads lat lon, and a full geopoint', () => {
    expect(parsePoint('12.5 8.25')).toEqual([12.5, 8.25]);
    expect(parsePoint('12.5 8.25 410 12')).toEqual([12.5, 8.25]);
    expect(parsePoint(' -1.2,36.8 ')).toEqual([-1.2, 36.8]);
  });
  it('refuses anything else', () => {
    for (const v of [
      '',
      'Kano',
      '12.5',
      '91 8',
      '12 181',
      '0 0',
      '1 2 3 4 5',
      null,
      5,
      '2026-11-25',
    ])
      expect(parsePoint(v)).toBeNull();
  });
});

describe('rings and WKT', () => {
  const ring = '12.0 8.5 12.0 8.6 12.1 8.6';
  it('a ring of lat lon pairs is closed', () => {
    const r = parseRing(ring);
    expect(r).toHaveLength(4);
    expect(r[0]).toEqual([12.0, 8.5]);
    expect(r[3]).toEqual(r[0]);
  });
  it('an already-closed ring is not closed twice', () => {
    expect(parseRing(`${ring} 12.0 8.5`)).toHaveLength(4);
  });
  it('needs three vertices, pairs and valid ranges', () => {
    expect(parseRing('12 8 12 9')).toBeNull();
    expect(parseRing('12 8 12 9 13')).toBeNull();
    expect(parseRing('12 8 12 9 95 9')).toBeNull();
    expect(parseRing('12.5 8.25 410 12')).toBeNull(); // a geopoint is not a ring
  });
  it('WKT polygons are lon lat, with holes', () => {
    const p = parseWkt(
      'POLYGON ((8.5 12.0, 8.6 12.0, 8.6 12.1, 8.5 12.0), (8.52 12.02, 8.55 12.02, 8.55 12.05, 8.52 12.02))',
    );
    expect(p).toHaveLength(1);
    expect(p[0]).toHaveLength(2);
    expect(p[0][0][0]).toEqual([12.0, 8.5]);
  });
  it('MULTIPOLYGON, SRID and Z', () => {
    const m = parseWkt(
      'SRID=4326;MULTIPOLYGON Z (((8.5 12 0, 8.6 12 0, 8.6 12.1 0, 8.5 12 0)), ((9 13, 9.1 13, 9.1 13.1, 9 13)))',
    );
    expect(m).toHaveLength(2);
    expect(m[1][0][0]).toEqual([13, 9]);
  });
  it('broken WKT is refused', () => {
    expect(parseWkt('POLYGON ((8.5 12.0, 8.6 12.0')).toBeNull();
    expect(parseWkt('POINT (8.5 12)')).toBeNull();
    expect(parseWkt('POLYGON ((8.5 12.0, x 12.0, 8.6 12.1))')).toBeNull();
  });
  it('parseBoundary takes either', () => {
    expect(parseBoundary(ring)).toHaveLength(1);
    expect(
      parseBoundary('POLYGON ((8.5 12, 8.6 12, 8.6 12.1, 8.5 12))'),
    ).toHaveLength(1);
    expect(parseBoundary('Kano')).toBeNull();
  });
  it('a ring centre ignores the closing point', () => {
    expect(
      ringCenter([
        [0, 0],
        [0, 3],
        [3, 3],
        [0, 0],
      ]),
    ).toEqual([1, 2]);
  });
});

describe('colours', () => {
  it('RRGGBB and Android AARRGGBB', () => {
    expect(parseColor('#FF0000')).toBe('#ff0000');
    expect(parseColor('#80ff0000')).toBe('#ff0000');
    expect(parseColor('00ff00')).toBe('#00ff00');
    expect(parseColor('red')).toBeNull();
  });
});

describe("which columns are the map's", () => {
  it('Address is the location; the ring, WKT and colour are found by content', () => {
    const f = mapFields(fixtures.case_list);
    expect(f).toEqual({ location: 2, popup: null, boundary: 3, color: 4 });
    expect(hasMap(f)).toBe(true);
  });
  it('AddressPopup is the popup', () => {
    const list = clone(fixtures.case_list);
    list.styles[1].displayFormat = 'AddressPopup';
    expect(mapFields(list).popup).toBe(1);
  });
  it('a list without geo columns has no map', () => {
    const f = mapFields(players.case_list);
    expect(f).toEqual({
      location: null,
      popup: null,
      boundary: null,
      color: null,
    });
    expect(hasMap(f)).toBe(false);
  });
  it('a boundary alone is enough for a map', () => {
    const list = clone(fixtures.case_list);
    list.styles[2].displayFormat = 'Text';
    list.headers[2] = 'Centre';
    const f = mapFields(list);
    expect(f.location).toBeNull();
    expect(f.boundary).toBe(3);
    expect(hasMap(f)).toBe(true);
  });
  it('a column headed like a location, every value a point, is the location without an Address form', () => {
    const list = clone(fixtures.case_list);
    list.styles[2].displayFormat = 'Text';
    list.headers[2] = 'GPS';
    expect(mapFields(list).location).toBe(2);
    list.headers[2] = 'Notes';
    expect(mapFields(list).location).toBeNull();
  });
  it('a column with one non-boundary value is not a boundary', () => {
    const list = clone(fixtures.case_list);
    list.entities[2].data[3] = 'not a ring';
    expect(mapFields(list).boundary).toBeNull();
  });
});

describe('markers and areas', () => {
  const list = fixtures.case_list;
  const fields = mapFields(list);
  const { markers, areas } = buildFeatures(list, fields, visibleColumns(list));
  it('a marker per located case, titled by its first columns', () => {
    expect(markers.map((m) => m.id)).toEqual([
      list.entities[0].id,
      list.entities[1].id,
    ]);
    expect(markers[0]).toMatchObject({
      lat: 12.0051,
      lon: 8.5151,
      title: 'KN-WA-001',
      subtitle: 'NOT_VISITED',
      color: '#2563eb',
    });
  });
  it('an area per boundary, ring or WKT, in its own colour', () => {
    expect(areas).toHaveLength(2);
    expect(areas[0].polygons[0][0]).toHaveLength(5);
    expect(areas[1].color).toBe('#d97706');
    expect(areas[1].polygons[0][0][0]).toEqual([12.0201, 8.5301]);
  });
  it('a case with no location is left off', () => {
    expect(markers.find((m) => m.id === list.entities[2].id)).toBeUndefined();
  });
  it('bounds cover everything', () => {
    expect(
      boundsOf([
        [1, 2],
        [3, -4],
        [-1, 0],
      ]),
    ).toEqual([
      [-1, -4],
      [3, 2],
    ]);
    expect(boundsOf([])).toBeNull();
  });
});

describe('clusters', () => {
  const many = Array.from({ length: CLUSTER_MIN + 5 }, (_, i) => ({
    id: `c${i}`,
    lat: 12 + (i % 5) * 0.0001,
    lon: 8 + (i % 3) * 0.0001,
    title: '',
    subtitle: '',
  }));
  it('few markers are never clustered', () => {
    const few = many.slice(0, CLUSTER_MIN - 1);
    expect(clusterMarkers(few, 3)).toEqual({ singles: few, clusters: [] });
  });
  it('close markers cluster when zoomed out, and separate when zoomed in', () => {
    const out = clusterMarkers(many, 5);
    expect(out.singles).toHaveLength(0);
    expect(out.clusters).toHaveLength(1);
    expect(out.clusters[0].ids).toHaveLength(many.length);
    const near = clusterMarkers(many, 21);
    expect(
      near.singles.length + near.clusters.reduce((s, c) => s + c.ids.length, 0),
    ).toBe(many.length);
    expect(near.clusters.length).toBeGreaterThan(1);
  });
});

describe('tiles', () => {
  it('Mapbox streets and satellite with a token', () => {
    const t = tileLayers('pk.abc');
    expect(t.map((l) => l.name)).toEqual(['Map', 'Satellite']);
    expect(t[0].url).toContain('streets-v12');
    expect(t[0].url).toContain('access_token=pk.abc');
  });
  it('OpenStreetMap without', () => {
    const t = tileLayers('');
    expect(t).toHaveLength(1);
    expect(t[0].url).toContain('tile.openstreetmap.org');
  });
});

describe('the List / Map toggle', () => {
  it('opens on the list unless the map was chosen last and exists', () => {
    expect(initialView(true, null)).toBe('list');
    expect(initialView(true, 'map')).toBe('map');
    expect(initialView(false, 'map')).toBe('list');
    expect(initialView(true, 'list')).toBe('list');
  });
});

describe('a point picked on the map', () => {
  it("is recorded as the phone's map picker records it: accuracy 10, altitude kept", () => {
    expect(pickedAnswer(12.123456789, 8.5, 0)).toEqual([
      12.1234568,
      8.5,
      0,
      PICKED_ACCURACY,
    ]);
    expect(PICKED_ACCURACY).toBe(10);
    expect(pickedAnswer(1, 2, answerAltitude([1, 2, 410.5, 6]))).toEqual([
      1, 2, 410.5, 10,
    ]);
    expect(answerAltitude('1 2 33 4')).toBe(33);
    expect(answerAltitude(null)).toBe(0);
  });
});

describe('work areas', () => {
  const areas = [
    {
      case_id: 'a',
      name: 'WA-1',
      status: 'VISITED',
      centroid: [12, 8],
      polygons: [
        [
          [
            [12, 8],
            [12, 8.1],
            [12.1, 8.1],
            [12, 8],
          ],
        ],
      ],
    },
    {
      case_id: 'b',
      name: 'WA-2',
      status: 'NOT_VISITED',
      centroid: [12.2, 8.2],
      polygons: [],
    },
    {
      case_id: 'c',
      name: 'WA-3',
      status: 'not_visited',
      centroid: null,
      polygons: [],
    },
  ];
  it('polygons coloured by status and labelled; a centroid alone is a pin', () => {
    const f = workAreaFeatures(areas);
    expect(f.areas).toHaveLength(1);
    expect(f.areas[0]).toMatchObject({
      id: 'a',
      color: workAreaStatus('VISITED').color,
      label: 'WA-1',
    });
    expect(f.markers.map((m) => m.id)).toEqual(['b']);
  });
  it('counts by status, in the legend order', () => {
    expect(statusCounts(areas).map((c) => [c.status, c.count])).toEqual([
      ['NOT_VISITED', 2],
      ['VISITED', 1],
    ]);
  });
  it('an unknown status still gets a label', () => {
    expect(workAreaStatus('ON_HOLD').label).toBe('on hold');
    expect(workAreaStatus('').label).toBe('Unknown');
  });
});

describe("finding a case in the app's case lists", () => {
  const root = {
    type: 'commands',
    commands: [
      { index: 0, displayText: 'Register', navigationState: 'JUMP' },
      { index: 1, displayText: 'Visits' },
      { index: 2, displayText: 'More' },
    ],
  };
  const screens = {
    1: { type: 'entities', selections: ['1'], entities: [{ id: 'x' }] },
    2: {
      type: 'commands',
      commands: [{ index: 0, displayText: 'Work areas' }],
    },
    '2/0': {
      type: 'entities',
      selections: ['2', '0'],
      entities: [{ id: 'wa-9' }],
    },
  };
  const navigate = (calls) => async (sel, extra) => {
    calls.push([sel.join('/'), extra]);
    return screens[sel.join('/')];
  };
  it('walks menus (not forms) and finds the list holding the case', async () => {
    const calls = [];
    expect(await locateCase(navigate(calls), 'wa-9', root)).toEqual(['2', '0']);
    expect(calls.map((c) => c[0])).toEqual(['1', '2', '2/0']);
    expect(calls[0][1]).toEqual({ cases_per_page: 100, offset: 0 });
  });
  it('null when no list holds it, within the call budget', async () => {
    const calls = [];
    expect(await locateCase(navigate(calls), 'nope', root, 2)).toBeNull();
    expect(calls).toHaveLength(2);
  });
  it('a failing menu is skipped', async () => {
    const nav = async (sel) => {
      if (sel[0] === '1') throw new Error('engine');
      return screens[sel.join('/')];
    };
    expect(await locateCase(nav, 'wa-9', root)).toEqual(['2', '0']);
  });
  it('only a case id is taken from ?case=', () => {
    expect(caseParam('?case=0f8c3a10-aaaa-4bbb')).toBe('0f8c3a10-aaaa-4bbb');
    expect(caseParam('?case=<script>')).toBeNull();
    expect(caseParam('?tab=deliver')).toBeNull();
  });
});

describe('the work-area URLs are built, not read from the page', () => {
  it('fixed routes, escaped ids', async () => {
    const { openCaseUrl, workAreasApiUrl } = await import('./api');
    expect(workAreasApiUrl('3f2a')).toBe(
      '/connect-web/api/opportunities/3f2a/work-areas/',
    );
    expect(openCaseUrl('3f2a', 'wa 1')).toBe(
      '/connect-web/opportunities/3f2a/form/deliver/?case=wa%201',
    );
    expect(openCaseUrl('a/../b', 'x')).toContain('a%2F..%2Fb');
  });
});
