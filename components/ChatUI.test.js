// @vitest-environment happy-dom
import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { ChatUI } from './ChatUI';

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

let root;
let box;

beforeEach(async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => ({ ok: true, json: async () => ({ messages: [] }) })),
  );
  URL.createObjectURL = () => 'blob:test';
  URL.revokeObjectURL = () => {};
  box = document.body.appendChild(document.createElement('div'));
  root = createRoot(box);
  await act(async () => root.render(React.createElement(ChatUI)));
});

afterEach(async () => {
  await act(async () => root.unmount());
  box.remove();
  vi.unstubAllGlobals();
});

async function paste({ files = [], text = '' }) {
  const items = files.map((f) => ({ kind: 'file', getAsFile: () => f }));
  if (text) items.push({ kind: 'string', type: 'text/plain' });
  const event = new Event('paste', { bubbles: true, cancelable: true });
  Object.defineProperty(event, 'clipboardData', {
    value: { items, files, getData: () => text },
  });
  await act(async () => box.querySelector('textarea').dispatchEvent(event));
  return event;
}

const file = () => new File(['x'], 'visits.csv', { type: 'text/csv' });

it('never shows a pasted file as attached, and says it was not added', async () => {
  const event = await paste({ files: [file()] });

  expect(event.defaultPrevented).toBe(true);
  expect(box.textContent).not.toContain('visits.csv');
  expect(box.querySelector('[role="status"]').textContent).toMatch(
    /can.t read files/,
  );
});

it('lets the text through when the clipboard holds both text and a picture', async () => {
  const event = await paste({ files: [file()], text: 'a table cell' });

  expect(event.defaultPrevented).toBe(false);
  expect(box.textContent).not.toContain('visits.csv');
  expect(box.querySelector('[role="status"]')).toBeNull();
});

it('clears the note at the next text paste', async () => {
  await paste({ files: [file()] });
  await paste({ text: 'hello' });

  expect(box.querySelector('[role="status"]')).toBeNull();
});
