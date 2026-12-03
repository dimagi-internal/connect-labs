// @vitest-environment happy-dom
// Which columns a table shows: the address, then the browser's memory, then the defaults; "Reset columns".
import { describe, it, expect, beforeEach } from 'vitest';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

const SRC = readFileSync(
  join(process.cwd(), 'connect_labs/static/effectiveness/columns.js'),
  'utf8',
);
const ALL = ['changes', 'multiple', 'deaths', 'cost', 'made'];
const DEFAULTS = ['changes', 'multiple', 'deaths'];

function load(href = 'http://localhost:3000/labs/cea/groups/4/') {
  window.history.replaceState(null, '', href);
  document.body.innerHTML = `
    <div id="pick">${ALL.map(
      (k) =>
        `<label><input type="checkbox" value="${k}"${DEFAULTS.includes(k) ? ' checked' : ''}></label>`,
    ).join('')}<a href="#" id="reset">Reset columns</a></div>
    <a id="mkref" href="?sel=22,23&ref=23">Make reference</a>
    <input type="radio" id="ref" data-href="?ref=24">
    <table id="t"><tr>${ALL.map(
      (k) =>
        `<td data-col="${k}"${DEFAULTS.includes(k) ? '' : ' hidden'}>${k}</td>`,
    ).join('')}</tr></table>`;
  // eslint-disable-next-line no-eval
  eval(SRC);
  return window.EffColumns.mount({
    table: document.getElementById('t'),
    picker: document.getElementById('pick'),
    reset: document.getElementById('reset'),
    storageKey: 'test.cols',
    defaults: DEFAULTS,
    all: ALL,
  });
}

function shown() {
  return [...document.querySelectorAll('#t [data-col]')]
    .filter((el) => !el.hidden)
    .map((el) => el.getAttribute('data-col'));
}

function tick(key, on) {
  const box = document.querySelector(`#pick input[value="${key}"]`);
  box.checked = on;
  box.dispatchEvent(new Event('change'));
}

beforeEach(() => window.localStorage.clear());

describe('choosing columns', () => {
  it('shows a column when it is ticked, and keeps the choice in the address and the browser', () => {
    load();
    tick('cost', true);
    expect(shown()).toEqual(['changes', 'multiple', 'deaths', 'cost']);
    expect(new URL(window.location.href).searchParams.get('cols')).toBe(
      'changes,multiple,deaths,cost',
    );
    expect(window.localStorage.getItem('test.cols')).toBe(
      'changes,multiple,deaths,cost',
    );
  });

  it("keeps the page's own links in step, so choosing a reference keeps the columns", () => {
    load();
    tick('made', true);
    expect(document.getElementById('mkref').getAttribute('href')).toBe(
      '?sel=22,23&ref=23&cols=changes,multiple,deaths,made',
    );
    expect(document.getElementById('ref').getAttribute('data-href')).toBe(
      '?ref=24&cols=changes,multiple,deaths,made',
    );
  });

  it("opens with the address's columns, over the browser's memory", () => {
    window.localStorage.setItem('test.cols', 'cost');
    load('http://localhost:3000/labs/cea/groups/4/?cols=deaths,made,nonsense');
    expect(shown()).toEqual(['deaths', 'made']);
  });

  it("opens with the browser's memory when the address names none, and writes it to the address", () => {
    window.localStorage.setItem('test.cols', 'multiple,cost');
    load();
    expect(shown()).toEqual(['multiple', 'cost']);
    expect(window.location.search).toBe('?cols=multiple,cost');
  });

  it('resets to the defaults, forgetting the choice in both places', () => {
    load('http://localhost:3000/labs/cea/groups/4/?sel=22&cols=cost');
    window.localStorage.setItem('test.cols', 'cost');
    document.getElementById('reset').click();
    expect(shown()).toEqual(DEFAULTS);
    expect(window.location.search).toBe('?sel=22');
    expect(window.localStorage.getItem('test.cols')).toBeNull();
  });
});
