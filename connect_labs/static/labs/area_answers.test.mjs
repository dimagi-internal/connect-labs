import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { shade } = require('./area_answers.js');

test('shading by need shows that layer and its legend, and hides the other', () => {
  const legends = { ready: { hidden: false }, need: { hidden: true } };
  const doc = { querySelector: (q) => legends[q.match(/"(\w+)"/)[1]] };
  const drawn = {};
  const picker = { setLayerVisible: (id, on) => (drawn[id] = on) };
  shade(doc, picker, 'need');
  assert.deepEqual(drawn, { ready: false, need: true });
  assert.deepEqual([legends.ready.hidden, legends.need.hidden], [true, false]);
  shade(doc, null, 'ready'); // the map may still be loading: the legend follows
  assert.equal(legends.need.hidden, true);
});
