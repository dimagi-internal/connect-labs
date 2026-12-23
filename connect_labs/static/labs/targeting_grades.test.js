// @vitest-environment happy-dom
// Targeting grades (targeting_grades.js): one grade per picked area, kept across picker changes,
// compared with what the organisation said last time, and posted only when every area has one.
import { describe, it, expect, beforeEach } from 'vitest';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

// eslint-disable-next-line no-eval
(0, eval)(
  readFileSync(
    join(process.cwd(), 'connect_labs/static/labs/targeting_grades.js'),
    'utf8',
  ),
);
const T = window.TargetingGrades;

const area = (id, name) => ({
  name,
  level: 2,
  source: 'labs',
  country: 'SOM',
  ref: { boundary_id: id },
});
const GRADES = [
  { key: 'working', label: 'Currently working here', colour: '#15803d' },
  { key: 'unsafe', label: 'Unsafe to work', colour: '#b91c1c' },
];

function mountPage(previous) {
  document.body.innerHTML = `
    <input id="pick" value="">
    <input id="out" value="">
    <div id="mount"></div>
    <button id="save"></button>`;
  return T.create({
    grades: GRADES,
    previous: previous || {},
    picker_input: 'pick',
    output: 'out',
    mount: 'mount',
    submit: 'save',
    submitted_at: '1 Dec 2026',
  });
}

function pick(list) {
  const input = document.getElementById('pick');
  input.value = JSON.stringify(list);
  input.dispatchEvent(new Event('change'));
}

describe('TargetingGrades', () => {
  beforeEach(() => (document.body.innerHTML = ''));

  it('keys an area the way the server does', () => {
    expect(T.areaKey(area('b1', 'Baidoa'))).toBe('b1');
    expect(T.areaKey({ source: 'labs', region: 'r', name: 'X' })).toBe(
      'labs:r:X',
    );
  });

  it('posts nothing until every picked area has a grade', () => {
    mountPage();
    pick([area('b1', 'Baidoa'), area('b2', 'Dinsoor')]);
    expect(document.getElementById('out').value).toBe('');
    expect(document.getElementById('save').disabled).toBe(true);
    const selects = document.querySelectorAll('[data-testid="tg-grade"]');
    selects[0].value = 'working';
    selects[0].dispatchEvent(new Event('change'));
    const again = document.querySelectorAll('[data-testid="tg-grade"]');
    again[1].value = 'unsafe';
    again[1].dispatchEvent(new Event('change'));
    const out = JSON.parse(document.getElementById('out').value);
    expect(out.map((a) => [a.name, a.grade])).toEqual([
      ['Baidoa', 'working'],
      ['Dinsoor', 'unsafe'],
    ]);
    expect(document.getElementById('save').disabled).toBe(false);
  });

  it('keeps a grade when the picker adds another area', () => {
    mountPage();
    pick([area('b1', 'Baidoa')]);
    const s = document.querySelector('[data-testid="tg-grade"]');
    s.value = 'unsafe';
    s.dispatchEvent(new Event('change'));
    pick([area('b1', 'Baidoa'), area('b2', 'Dinsoor')]);
    expect(document.querySelectorAll('[data-testid="tg-grade"]')[0].value).toBe(
      'unsafe',
    );
  });

  it('starts from last time and says what changed, what is new and what was dropped', () => {
    mountPage({
      b1: {
        grade: 'working',
        grade_label: 'Currently working here',
        name: 'Baidoa',
      },
      b3: { grade: 'unsafe', grade_label: 'Unsafe to work', name: 'Burhakaba' },
    });
    pick([area('b1', 'Baidoa'), area('b2', 'Dinsoor')]);
    const was = [...document.querySelectorAll('[data-testid="tg-was"]')].map(
      (n) => n.textContent,
    );
    expect(was[0]).toContain('Same as last time');
    expect(was[1]).toContain('New since last time');
    expect(
      document.querySelector('[data-testid="tg-dropped"]').textContent,
    ).toContain('Burhakaba');
    const s = document.querySelectorAll('[data-testid="tg-grade"]')[0];
    expect(s.value).toBe('working');
    s.value = 'unsafe';
    s.dispatchEvent(new Event('change'));
    expect(
      document.querySelector('[data-testid="tg-was"]').textContent,
    ).toContain('was “Currently working here”');
  });

  it('compact: lists "Your places" with a short need, a note when asked for, and a remove', () => {
    const removed = [];
    window.AreaPicker = {
      maps: { geo: { colour() {}, remove: (key) => removed.push(key) } },
    };
    document.body.innerHTML = `
      <input id="pick" value=""><input id="out" value="">
      <div id="mount"></div><button id="save"></button>`;
    T.create({
      grades: GRADES,
      compact: true,
      need: { b1: { rank: 1, value: '82', colour: '#b00', name: 'Baidoa' } },
      need_of: 74,
      picker_id: 'geo',
      picker_input: 'pick',
      output: 'out',
      mount: 'mount',
      submit: 'save',
    });
    const one = (id) => document.querySelector(`[data-testid="${id}"]`);
    pick([{ ...area('b1', 'Baidoa'), parent_name: 'Bay' }]);
    expect(document.querySelector('h3').textContent).toBe('Your places');
    expect(one('tg-need').textContent).toBe('Need 82');
    expect(one('tg-need').title).toContain('#1 of 74');
    expect(one('tg-note')).toBe(null);
    one('tg-add-note').click();
    one('tg-note').value = 'Two teams';
    one('tg-note').dispatchEvent(new Event('input'));
    one('tg-grade').value = 'working';
    one('tg-grade').dispatchEvent(new Event('change'));
    expect(one('tg-note').value).toBe('Two teams');
    const [saved] = JSON.parse(document.getElementById('out').value);
    expect([saved.name, saved.grade, saved.note]).toEqual([
      'Baidoa',
      'working',
      'Two teams',
    ]);
    one('tg-remove').click();
    expect(removed).toEqual(['b1']);
    delete window.AreaPicker;
  });

  it("paints each graded area its grade's colour on the page's map", () => {
    const calls = [];
    window.AreaPicker = { maps: { geo: { colour: (fn) => calls.push(fn) } } };
    document.body.innerHTML = `
      <input id="pick" value=""><input id="out" value="">
      <div id="mount"></div><button id="save"></button>`;
    T.create({
      grades: GRADES,
      previous: { b1: { grade: 'unsafe', grade_label: 'Unsafe to work' } },
      picker_id: 'geo',
      picker_input: 'pick',
      output: 'out',
      mount: 'mount',
      submit: 'save',
    });
    pick([area('b1', 'Baidoa'), area('b2', 'Dinsoor')]);
    const paint = calls[calls.length - 1];
    expect(paint(area('b1', 'Baidoa'))).toBe('#b91c1c');
    expect(paint(area('b2', 'Dinsoor'))).toBe(null); // not graded yet
    delete window.AreaPicker;
  });
});
