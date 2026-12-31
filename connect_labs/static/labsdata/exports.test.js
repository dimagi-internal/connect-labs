// A space's dictionary and exports page (/labs/data/space/<id>/dictionary/): why labs
// refused something stays on screen, a setting starts at its own number, and the lists
// that refresh themselves never take away what someone is typing.
import { describe, it, expect } from 'vitest';
import { readFileSync } from 'node:fs';
import { Window } from 'happy-dom';

const SCRIPT = readFileSync(new URL('./exports.js', import.meta.url), 'utf8');
const PAGE = readFileSync(
  new URL('../../templates/labsdata/exports.html', import.meta.url),
  'utf8',
);
const BODY = PAGE.slice(
  PAGE.indexOf('{% block content %}'),
  PAGE.indexOf('{% block inline_javascript %}'),
).replace(/\{%.*?%\}/g, '');

async function settle() {
  for (let i = 0; i < 12; i++)
    await new Promise((resolve) => setTimeout(resolve, 0));
}

const SETTINGS = ['keep', 'drop', 'round', 'coarsen', 'shift'].map((value) => ({
  value,
  label: value,
}));

// `labs` is what the server holds: a test changes it between two looks.
function mount(labs = {}) {
  const window = new Window({ url: 'https://labs.example/' });
  const { document } = window;
  document.body.innerHTML = BODY;
  const posts = [];
  const polls = [];
  const cancelled = new Set();
  const realSetTimeout = window.setTimeout.bind(window);
  const realClearTimeout = window.clearTimeout.bind(window);
  window.setTimeout = (fn, ms, ...rest) =>
    ms >= 4000 ? polls.push(fn) + 1e9 : realSetTimeout(fn, ms, ...rest);
  window.clearTimeout = (id) =>
    id > 1e9 ? cancelled.add(polls[id - 1e9 - 1]) : realClearTimeout(id);
  // The looks still to come, and the next of them.
  const waiting = () => polls.filter((fn) => !cancelled.has(fn));
  const poll = async () => {
    const [fn] = waiting();
    cancelled.add(fn);
    fn();
    await settle();
  };
  const answer = (status, body) => ({
    ok: status < 400,
    status,
    json: async () => JSON.parse(JSON.stringify(body)),
  });
  const field = {
    key: 'k',
    label: 'k',
    meaning: '',
    kind: 'date',
    level: 'visit',
    setting: 'shift',
    params: { max_days: 30 },
    suggested_setting: 'shift',
    effective: 'shift',
    reviewed: true,
    sources: [],
  };
  window.LABSDATA_DX = {
    dictionaryUrl: '/dict',
    entryUrl: '/entry',
    exportsUrl: '/ex/',
    exportBase: '/ex/',
    isManager: true,
  };
  window.fetch = async (url, { body } = {}) => {
    if (body) posts.push({ url, body: JSON.parse(body) });
    if (labs.down) return answer(502, {});
    if (body && labs.refuse) return answer(400, { message: labs.refuse });
    if (url === '/dict')
      return answer(200, {
        settings: SETTINGS,
        counts: { entries: 1, reviewed: 1, exported: 1 },
        flags: [],
        changes: [],
        scan_status: labs.scan || '',
        scan_error: 'boom',
        entries: [{ ...field, ...labs.field }],
      });
    if (url === '/ex/')
      return answer(200, {
        exports: (labs.exports || []).map((x) => ({
          created_at: 0,
          status_label: x.status,
          ...x,
        })),
      });
    return answer(200, { entry: { ...field, ...labs.field } });
  };
  window.eval(SCRIPT);
  const choose = async (node, value) => {
    node.value = value;
    node.dispatchEvent(new window.Event('change', { bubbles: true }));
    await settle();
  };
  return { window, document, posts, choose, waiting, poll };
}

describe('what labs refuses', () => {
  const said = (document, id) => document.getElementById(id).textContent;

  it('is still on screen after the list is read again', async () => {
    const { document, choose } = mount({ refuse: 'Only managers.' });
    await settle();
    await choose(document.querySelector('[data-act="setting"]'), 'keep');
    expect(said(document, 'dx-fields-error')).toBe('Only managers.');
    // And the row shows what is saved, not what was refused.
    expect(
      document.querySelector('[data-act="setting"] option[selected]').value,
    ).toBe('shift');
  });

  it('a failed scan is said, and is gone once a scan works', async () => {
    const labs = { scan: 'failed' };
    const { document } = mount(labs);
    await settle();
    expect(said(document, 'dx-fields-error')).toContain(
      'The last scan failed (boom)',
    );
    labs.scan = 'done';
    document.getElementById('dx-scan').click();
    await settle();
    expect(said(document, 'dx-fields-error')).toBe('');
  });
});

describe('changing a setting', () => {
  it('starts at its own number, never the one the old setting had', async () => {
    const { document, posts, choose } = mount();
    await settle();
    await choose(document.querySelector('[data-act="setting"]'), 'round');
    await choose(document.querySelector('[data-act="setting"]'), 'coarsen');
    await choose(document.querySelector('[data-act="param"]'), '14');
    expect(posts.map((p) => p.body)).toEqual([
      { key: 'k', setting: 'round', params: { step: 25 } },
      { key: 'k', setting: 'coarsen', params: { decimals: 2 } },
      { key: 'k', setting: 'shift', params: { max_days: 14 } },
    ]);
  });
});
