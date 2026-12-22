/*
 * Tests for window.MapView (map_view.js): the address follows the layers switched on.
 * Run: node --test connect_labs/static/labs/map_view.test.mjs
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

global.window = {};
const here = dirname(fileURLToPath(import.meta.url));
await import('file://' + join(here, 'map_view.js'));
const MV = window.MapView;

test('the layers switched on are written into the address, other parameters kept', () => {
  const out = MV.withLayers(
    'https://labs.example/labs/maps/x/?present=1&layers=a',
    ['fms', 'need'],
  );
  const url = new URL(out);
  assert.equal(url.searchParams.get('layers'), 'fms,need');
  assert.equal(url.searchParams.get('present'), '1');
});

test('no layer on is an empty list, not every layer', () => {
  const url = new URL(MV.withLayers('https://labs.example/labs/maps/x/', []));
  assert.equal(url.searchParams.get('layers'), '');
});

test('?at= opens the map at a place, and is ignored when it is not one', () => {
  const at = (q) => MV.readAt('https://labs.example/labs/maps/x/' + q);
  assert.deepEqual(at('?at=3.114,43.648,15'), {
    lat: 3.114,
    lng: 43.648,
    zoom: 15,
  });
  for (const bad of [
    '',
    '?at=',
    '?at=3,43',
    '?at=a,b,c',
    '?at=99,43,5',
    '?at=3,,5',
  ])
    assert.equal(at(bad), null, bad);
});

test('a place written to the address reads back, other parameters kept', () => {
  const out = MV.withAt('https://labs.example/labs/maps/x/?layers=a', {
    lat: 3.1144,
    lng: 43.6485,
    zoom: 15,
  });
  assert.equal(new URL(out).searchParams.get('layers'), 'a');
  assert.deepEqual(MV.readAt(out), { lat: 3.1144, lng: 43.6485, zoom: 15 });
});

test('another day keeps the layers and the place on screen', () => {
  const href =
    'https://labs.example/labs/maps/x/?layers=microplans&at=3.1,43.6,14&day=2026-12-05';
  const url = new URL('https://labs.example' + MV.withDay(href, '2026-12-07'));
  assert.equal(url.pathname, '/labs/maps/x/');
  assert.equal(url.searchParams.get('day'), '2026-12-07');
  assert.equal(url.searchParams.get('layers'), 'microplans');
  assert.equal(url.searchParams.get('at'), '3.1,43.6,14');
});
