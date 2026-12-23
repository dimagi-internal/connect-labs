// @vitest-environment happy-dom
/**
 * A run's row on the workflow list, run by the real Alpine from the real template.
 *
 * Its `init` once called `$cleanup`, which Alpine does not have: every row threw, and a row whose
 * job was running kept polling after it was removed.
 */
import { readFileSync } from 'node:fs';
import Alpine from 'alpinejs';
import { afterEach, beforeAll, expect, test, vi } from 'vitest';

const LIST = 'connect_labs/templates/workflow/list.html';

/** The row's `x-data`, as Django would write it for a run with this job. */
function rowData(job) {
  const [, data] = readFileSync(LIST, 'utf8').match(
    /x-data="(\{\s*deletingRun:[^"]*)"/,
  );
  return data
    .replace(/\{\{ run\.state\.active_job\.(\w+).*?\}\}/g, (_, key) =>
      String(job[key] ?? ''),
    )
    .replace(/\{\{.*?\}\}|\{%.*?%\}/g, '');
}

async function mount(job) {
  const row = document.createElement('div');
  row.setAttribute('x-data', rowData(job));
  document.body.append(row);
  await Alpine.nextTick();
  return row;
}

beforeAll(() => Alpine.start());

afterEach(() => {
  document.body.replaceChildren();
  vi.restoreAllMocks();
});

test('a row with no job starts without an error and polls nothing', async () => {
  const poll = vi.spyOn(globalThis, 'setInterval');
  const said = vi.spyOn(console, 'warn');
  const row = await mount({});
  expect(Alpine.$data(row).jobStatus).toBe('');
  expect(poll).not.toHaveBeenCalled();
  expect(said).not.toHaveBeenCalled();
});

test('a row whose job is running polls it until the row is removed', async () => {
  const poll = vi.spyOn(globalThis, 'setInterval').mockReturnValue(4321);
  const stop = vi.spyOn(globalThis, 'clearInterval');
  const said = vi.spyOn(console, 'warn');
  const row = await mount({ status: 'running', job_id: 'job-1' });
  expect(poll).toHaveBeenCalledTimes(1);
  expect(said).not.toHaveBeenCalled();
  row.remove();
  await Alpine.nextTick();
  await vi.waitFor(() => expect(stop).toHaveBeenCalledWith(4321));
});
