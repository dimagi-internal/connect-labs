// Mount a workflow render the way the run page does: Babel (React classic
// runtime), the real report library on `window.LabsReport`, and `fetch`
// answered from a table of routes. Shared by the tests that check what a render
// DRAWS and DOES; reading its source text proves neither.
import { afterEach, expect, vi } from 'vitest';
import React from 'react';
import { createRoot } from 'react-dom/client';
import { transformSync } from '@babel/core';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { LabsReport } from '../../../../components/workflow/report/index';

const HERE = dirname(fileURLToPath(import.meta.url));

globalThis.IS_REACT_ACT_ENVIRONMENT = true;
// Each mount transpiles a whole render: well under a second on an idle machine,
// past the default 5s limit on a busy one.
vi.setConfig({ testTimeout: 30000 });

export function loadRender(file) {
  const src = readFileSync(join(HERE, '..', file), 'utf8');
  const { code } = transformSync(src, {
    filename: file.replace(/\.js$/, '.jsx'),
    presets: [['@babel/preset-react', { runtime: 'classic' }]],
    configFile: false,
    babelrc: false,
  });
  // eslint-disable-next-line no-new-func
  return new Function('React', code + '\nreturn WorkflowUI;')(React);
}

let root = null;
let host = null;
let WorkflowUI = null;
/** Every URL the mounted render has fetched, in order. */
export let fetched = [];

/** Leave the page. Runs after every test; a test that mounts twice calls it between. */
export async function unmount() {
  if (root)
    await React.act(async () => {
      root.unmount();
    });
  if (host) host.remove();
  root = null;
  host = null;
}

afterEach(async () => {
  await unmount();
  fetched = [];
});

/** An answer other than 200, for a route: `status(504, { error: '...' })`. */
export const status = (code, body) => ({ __status: code, body: body || {} });

/**
 * Mount `file` with `fetch` answered from `routes` ({substring: body, or a
 * function of the URL returning one}). A URL no route matches answers 404.
 */
export async function mount(file, { url, props, routes }) {
  window.happyDOM.setURL('https://labs.example' + url);
  window.LabsReport = LabsReport;
  globalThis.fetch = window.fetch = async function (u) {
    fetched.push(String(u));
    const key = Object.keys(routes).find((k) => String(u).indexOf(k) >= 0);
    let answer = key ? routes[key] : status(404, { error: 'no fixture: ' + u });
    if (typeof answer === 'function') answer = answer(String(u));
    const code = answer.__status || 200;
    const body = answer.__status ? answer.body : answer;
    return {
      ok: code < 400,
      status: code,
      json: async () => JSON.parse(JSON.stringify(body)),
    };
  };
  WorkflowUI = loadRender(file);
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
  await update(props);
  return host;
}

/** Give the mounted page new props, as the runner does when a record changes. */
export async function update(props) {
  await React.act(async () => {
    root.render(React.createElement(WorkflowUI, props));
  });
  await settle();
}

export async function settle() {
  for (let i = 0; i < 4; i++)
    await React.act(async () => {
      await new Promise((r) => setTimeout(r, 0));
    });
}

export async function click(el) {
  expect(el, 'element to click').toBeTruthy();
  await React.act(async () => {
    el.dispatchEvent(new window.MouseEvent('click', { bubbles: true }));
  });
  await settle();
}

export const textOf = (el) => el.textContent.replace(/\s+/g, ' ').trim();

export function byText(container, selector, text) {
  return Array.from(container.querySelectorAll(selector)).find(
    (e) => textOf(e) === text,
  );
}

/** The cells of the first table row whose first cell is `label`, as text. */
export function rowCells(container, label) {
  const row = Array.from(container.querySelectorAll('tr')).find(
    (tr) => tr.cells && tr.cells.length && textOf(tr.cells[0]) === label,
  );
  return row ? Array.from(row.cells).map(textOf) : null;
}
