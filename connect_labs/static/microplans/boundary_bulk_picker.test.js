// @vitest-environment happy-dom
// "Add wards from map" (boundary_bulk_picker.js) picks through labs' one area picker:
// what the picker reports becomes the plans to create, whole countries never, and
// "Create" waits for every outline.
import { describe, it, expect, beforeEach } from 'vitest';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

// eslint-disable-next-line no-eval
(0, eval)(
  readFileSync(
    join(
      process.cwd(),
      'connect_labs/static/microplans/boundary_bulk_picker.js',
    ),
    'utf8',
  ),
);

const SQ = {
  type: 'Polygon',
  coordinates: [
    [
      [0, 0],
      [1, 0],
      [1, 1],
      [0, 0],
    ],
  ],
};
const ward = (id, name, geometry) => ({
  key: id,
  name,
  level: 3,
  source: 'labs',
  country: 'SOM',
  parent_name: 'Bay › Baidoa',
  ref: { boundary_id: id },
  geometry,
});

describe('BoundaryBulkPicker on AreaPicker', () => {
  let seen;
  beforeEach(() => {
    document.body.innerHTML = '<div id="wrap"></div><div id="bar"></div>';
    seen = null;
    window.AreaPicker = {
      createMap: (opts) => {
        seen = opts;
        return { picked: () => [] };
      },
    };
  });

  function make() {
    return window.BoundaryBulkPicker.create({
      map: {},
      panel: {},
      mount: document.getElementById('bar'),
      csrf: 'x',
      urls: { viewport: '/v', bulk_create: '/c' },
      pickerEls: { wrap: document.getElementById('wrap') },
    });
  }

  it('hands the page map to the picker, wards only', () => {
    make();
    expect(seen.map).toEqual({});
    expect(seen.minLevel).toBe(1);
    expect(seen.urls.viewport).toBe('/v');
  });

  it('counts picks with outlines and waits for the rest', () => {
    const c = make();
    seen.onPicked([ward('w1', 'Isha', SQ), ward('w2', 'Hawlwadaag', null)]);
    expect(c.selectedCount()).toBe(1);
    const btn = document.querySelector('[data-testid="bbp-create"]');
    expect(btn.disabled).toBe(true);
    expect(
      document.querySelector('[data-testid="bbp-status"]').textContent,
    ).toContain('Fetching 1 outline');
    seen.onPicked([
      ward('w1', 'Isha', SQ),
      ward('w2', 'Hawlwadaag', SQ),
      { ...ward('SOM', 'Somalia', SQ), level: 0 },
    ]);
    expect(c.selectedCount()).toBe(2);
    expect(btn.disabled).toBe(false);
    expect(btn.textContent).toBe('Create 2 plans');
  });
});
