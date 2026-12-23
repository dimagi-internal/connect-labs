// The targeting grades list's pure parts (targeting_grades.js): the area identity it
// shares with service_areas.area_key, how a grade follows an area across picker
// changes, and what the form posts (nothing until every area is graded).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
// eslint-disable-next-line no-eval
(0, eval)(readFileSync(join(here, 'targeting_grades.js'), 'utf8'));
const T = globalThis.TargetingGrades;

const baidoa = {
  name: 'Baidoa',
  level: 2,
  source: 'labs',
  country: 'SOM',
  ref: { boundary_id: 'b-baidoa' },
};
const dinsoor = {
  name: 'Dinsoor',
  level: 2,
  source: 'labs',
  country: 'SOM',
  ref: { boundary_id: 'b-dinsoor' },
};

test('the key is the boundary id, else source:region:name, as on the server', () => {
  assert.equal(T.areaKey(baidoa), 'b-baidoa');
  assert.equal(
    T.areaKey({ name: 'Somalia', source: 'mapbox', region: '', ref: {} }),
    'mapbox::Somalia',
  );
  assert.equal(
    T.areaKey({ name: 'X', source: 's', ref: { region: 'r' } }),
    's:r:X',
  );
});

test('an area graded last time starts with that grade, and says so', () => {
  const previous = {
    'b-baidoa': {
      grade: 'not_confident',
      grade_label: 'Willing, not confident',
      note: 'roads',
    },
  };
  const [row, fresh] = T.rows([baidoa, dinsoor], {}, previous);
  assert.equal(row.grade, 'not_confident');
  assert.equal(row.note, 'roads');
  assert.deepEqual(row.was, previous['b-baidoa']);
  assert.equal(fresh.grade, '');
  assert.equal(fresh.was, null);
});

test('a grade chosen now wins over last time, and survives the picker re-sending its list', () => {
  const state = { 'b-baidoa': { grade: 'confident' } };
  const previous = { 'b-baidoa': { grade: 'not_confident' } };
  assert.equal(
    T.rows([dinsoor, baidoa], state, previous)[1].grade,
    'confident',
  );
});

test('nothing is posted until every picked area has a grade', () => {
  assert.equal(T.payload([]), null);
  assert.equal(
    T.payload(
      T.rows([baidoa, dinsoor], { 'b-baidoa': { grade: 'working' } }, {}),
    ),
    null,
  );
  const out = T.payload(
    T.rows(
      [baidoa, dinsoor],
      {
        'b-baidoa': { grade: 'working', note: 'since 2019' },
        'b-dinsoor': { grade: 'unsafe' },
      },
      {},
    ),
  );
  assert.deepEqual(out, [
    { ...baidoa, grade: 'working', note: 'since 2019' },
    { ...dinsoor, grade: 'unsafe' },
  ]);
});

test('a picked place says how it ranks on the need map, and an unranked one says nothing', () => {
  const cfg = {
    need: { 'b-baidoa': { rank: 3, value: '82%', colour: '#7f2704' } },
    need_of: 74,
  };
  assert.equal(T.needText(cfg, 'b-baidoa'), 'Need 82%, #3 of 74');
  assert.equal(T.needText(cfg, 'b-dinsoor'), '');
  assert.equal(T.needText({}, 'b-baidoa'), '');
  const city = {
    need: { 'hdx-SOM.012': { rank: 9, value: '44', name: 'Banadir' } },
    need_of: 74,
  };
  assert.equal(
    T.needText(city, 'hdx-SOM.012.010'),
    'Need 44, #9 of 74 (Banadir as a whole)',
  );
});

test('a country added with no places in it is an area to grade only where the page allows it', () => {
  const text = JSON.stringify([
    { name: 'Somalia', level: 0, no_detail: true },
    { name: 'Baydhaba', level: 2 },
  ]);
  const names = (list) => list.map((a) => a.name);
  assert.deepEqual(names(T.pickedAreas(text, true)), ['Baydhaba']);
  assert.deepEqual(names(T.pickedAreas(text)), ['Somalia', 'Baydhaba']);
  assert.deepEqual(T.pickedAreas('not json', true), []);
});
