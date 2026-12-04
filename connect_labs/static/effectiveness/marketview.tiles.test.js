// @vitest-environment happy-dom
// The results tiles (./marketview.js tiles): the figures, and under them only how many settings differ, as a link to
// the summary above the map. The settings themselves (the inputs-changed paragraph) are the summary's, never repeated here.
import { describe, it, expect } from 'vitest';
import { readFileSync } from 'node:fs';

for (const f of ['./ui.js', './choices.js', './marketview.js'])
  // eslint-disable-next-line no-eval
  window.eval(readFileSync(new URL(f, import.meta.url), 'utf8'));
const MV = window.EffMarketView;

const answer = (changed, planChanges = []) => ({
  bar: 6,
  models: [{ model: 'mbw', noun: 'births', totals: {} }],
  selection: { places: 12, countries: 12, grain: 'territory' },
  overall: {
    cost: 484e6,
    people: 48.4e6,
    deaths_averted: 75000,
    cost_per_death: 6000,
    multiple: 6.5,
  },
  choices: {
    used: [
      'Dimagi delivery confidence: 0.8',
      'MBW effect size: which trials: Home-based trials, 12.6%',
    ],
  },
  description: { summary: { changed }, plan: { changes: planChanges } },
});

function drawTiles(r) {
  const els = {
    tiles: document.createElement('div'),
    more: document.createElement('button'),
  };
  MV.create(els, {}, {}).tiles(r);
  return els.tiles;
}

describe('the results tiles', () => {
  it('no longer repeat the inputs-changed paragraph under the figures', () => {
    const el = drawTiles(answer(4));
    expect(el.textContent).toContain('75K');
    expect(el.textContent).not.toContain('Inputs changed:');
    expect(el.textContent).not.toContain('Dimagi delivery confidence');
    expect(el.querySelector('.choices-used')).toBeNull();
  });

  it('say how many settings differ, as a link to the summary above', () => {
    const a = drawTiles(answer(3, [{ key: 'target' }])).querySelector(
      '[data-testid="settings-differ"]',
    );
    expect(a.textContent).toBe(
      '4 settings differ from the model: see the summary above',
    );
    expect(a.getAttribute('href')).toBe('#scn-summary');
  });

  it('scroll to the summary when the link is followed', () => {
    const sum = document.createElement('div');
    sum.id = 'scn-summary';
    let scrolled = false;
    sum.scrollIntoView = () => {
      scrolled = true;
    };
    document.body.appendChild(sum);
    MV.differsLink(answer(1)).click();
    expect(scrolled).toBe(true);
    sum.remove();
  });

  it('say nothing when the scenario is the models as published', () => {
    expect(MV.differsLink(answer(0))).toBeNull();
    expect(drawTiles(answer(0)).querySelector('.differs')).toBeNull();
  });

  it('one setting is one', () => {
    expect(MV.differsLink(answer(1)).textContent).toBe(
      '1 setting differs from the model: see the summary above',
    );
  });
});
