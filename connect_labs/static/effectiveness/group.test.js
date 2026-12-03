// @vitest-environment happy-dom
// A group's page: tick scenarios and compare them (the address keeps `sel` and `ref`), and each row's menu.
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

// Read from the repository root (where `npm test` runs).
const SRC = readFileSync(
  join(process.cwd(), 'connect_labs/static/effectiveness/group.js'),
  'utf8',
);

function row(id, { ticked = false, ref = false, mine = true } = {}) {
  return `<tr data-scenario="${id}" class="${ticked ? 'sel' : ''}${ref ? ' is-ref' : ''}">
    <td class="pick"><input type="checkbox" class="g-tick" value="${id}"${ticked ? ' checked' : ''}></td>
    <td class="pick"><input type="radio" name="g-ref" class="g-ref" value="${id}"${ref ? ' checked' : ''}></td>
    <td><a class="sname" href="/w/?scenario=${id}">S${id}</a></td>
    <td><details class="rowmenu" data-testid="row-actions"><summary>⋯</summary><div class="menu">
      <a href="/w/?scenario=${id}">Open in Workspace</a>
      ${
        mine
          ? `<button type="button" data-act="earlier" data-id="${id}">Move up</button>
      <button type="button" data-act="later" data-id="${id}">Move down</button>
      <button type="button" data-act="out" data-id="${id}" data-name="S${id}">Remove from group</button>
      <button type="button" data-act="delete" data-id="${id}" data-name="S${id}">Delete…</button>`
          : ''
      }
    </div></details></td></tr>`;
}

let assigned;
function load({
  href = 'https://labs.test/labs/cea/groups/4/',
  ticked = [],
  ref = 22,
  selected = [],
} = {}) {
  document.body.innerHTML = `
    <script id="group-data" type="application/json">${JSON.stringify({
      group_id: 4,
      group_name: 'G',
      order: [22, 23, 24, 25],
      selected,
      reference: ref,
    })}</script>
    <button id="g-compare" disabled>Compare selected (0)</button>
    <table data-testid="group-table"><tbody>
      ${[22, 23, 24, 25].map((i) => row(i, { ticked: ticked.includes(i), ref: i === ref })).join('')}
    </tbody></table>`;
  assigned = [];
  const loc = { href, assign: (u) => assigned.push(u), reload: vi.fn() };
  Object.defineProperty(window, 'location', { value: loc, configurable: true });
  window.EffApi = {
    later: (f) => f(),
    arrange: vi.fn(() => Promise.resolve()),
    reordered: vi.fn((order, id, to) => [to, id]),
    moveToGroup: vi.fn(() => Promise.resolve()),
    removeScenario: vi.fn(() => Promise.resolve(true)),
  };
  delete window.EffByCountry;
  // eslint-disable-next-line no-eval
  eval(SRC);
  return window.EffGroup;
}

function tick(id, on = true) {
  const b = document.querySelector(`.g-tick[value="${id}"]`);
  b.checked = on;
  b.dispatchEvent(new Event('change'));
}

describe('choosing what to compare', () => {
  beforeEach(() => load());

  it('enables "Compare selected" only at two or more, and counts them', () => {
    const btn = document.getElementById('g-compare');
    expect(btn.disabled).toBe(true);
    tick(24);
    expect(btn.disabled).toBe(true);
    expect(btn.textContent).toBe('Compare selected (1)');
    tick(23);
    expect(btn.disabled).toBe(false);
    expect(btn.textContent).toBe('Compare selected (2)');
    expect(
      document
        .querySelector('tr[data-scenario="23"]')
        .classList.contains('sel'),
    ).toBe(true);
  });

  it('puts the ticked in the address in the group order, the reference the first of them', () => {
    tick(24);
    tick(23);
    document.getElementById('g-compare').click();
    const u = new URL(assigned[0]);
    expect(u.searchParams.get('sel')).toBe('23,24');
    expect(u.searchParams.get('ref')).toBe('23'); // 22, the reference so far, is not ticked
    expect(assigned[0]).toContain('sel=23,24'); // readable, not %2C
  });

  it('keeps the reference when it is ticked, and keeps live and the by-country view', () => {
    const G = load({
      href: 'https://labs.test/labs/cea/groups/4/?live=1&bc=full',
      ref: 24,
    });
    const u = new URL(G.compareUrl(window.location.href, [23, 24], 24));
    expect(u.searchParams.get('ref')).toBe('24');
    expect(u.searchParams.get('live')).toBe('1');
    expect(u.searchParams.get('bc')).toBe('full');
    const all = new URL(
      G.compareUrl(
        'https://labs.test/labs/cea/groups/4/?sel=23,24&ref=24',
        [],
        24,
      ),
    );
    expect(all.searchParams.has('sel')).toBe(false);
    expect(all.searchParams.get('ref')).toBe('24');
  });

  it('choosing a reference that is not ticked adds it to the ticked', () => {
    load({
      href: 'https://labs.test/labs/cea/groups/4/?sel=23,24&ref=23',
      ticked: [23, 24],
      ref: 23,
    });
    const r = document.querySelector('.g-ref[value="25"]');
    r.checked = true;
    r.dispatchEvent(new Event('change'));
    const u = new URL(assigned[0]);
    expect(u.searchParams.get('sel')).toBe('23,24,25');
    expect(u.searchParams.get('ref')).toBe('25');
  });

  it('tells the agent what is ticked', () => {
    const G = load({ ticked: [22, 25], ref: 22 });
    expect(G.selected()).toEqual({ scenario_ids: [22, 25], reference: 22 });
  });
});

describe("a row's menu", () => {
  beforeEach(() => load());

  it('moves, removes and deletes through the shared API', async () => {
    document.querySelector('button[data-act="later"][data-id="23"]').click();
    expect(window.EffApi.arrange).toHaveBeenCalled();
    expect(window.EffApi.reordered).toHaveBeenCalledWith(
      [22, 23, 24, 25],
      23,
      'later',
    );
    document.querySelector('button[data-act="out"][data-id="24"]').click();
    expect(window.EffApi.moveToGroup).toHaveBeenCalledWith(24, null);
    document.querySelector('button[data-act="delete"][data-id="25"]').click();
    expect(window.EffApi.removeScenario).toHaveBeenCalledWith(25, 'S25');
  });

  it('keeps one menu open at a time, and closes it on a click elsewhere', async () => {
    const [a, b] = document.querySelectorAll('details.rowmenu');
    a.open = true;
    a.dispatchEvent(new Event('toggle'));
    b.open = true;
    b.dispatchEvent(new Event('toggle'));
    expect(a.open).toBe(false);
    expect(b.open).toBe(true);
    document.body.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    expect(b.open).toBe(false);
  });
});
