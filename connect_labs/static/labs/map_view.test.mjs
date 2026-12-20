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
