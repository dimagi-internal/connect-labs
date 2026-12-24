// @vitest-environment happy-dom
//
// Outreach day (outreach_day_render.js), mounted against a stand-in for labs' screen routes:
// the days it lists, recording one, what it shows when the form or labs refuses, and that a
// save is sent once with what was typed.
import { afterEach, beforeEach, describe, expect, test } from 'vitest';
import React from 'react';
import { createRoot } from 'react-dom/client';
import { transformSync } from '@babel/core';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

globalThis.IS_REACT_ACT_ENVIRONMENT = true;
const HERE = dirname(fileURLToPath(import.meta.url));
const WorkflowUI = new Function(
  'React',
  transformSync(
    readFileSync(join(HERE, '..', 'outreach_day_render.js'), 'utf8'),
    {
      presets: [['@babel/preset-react', { runtime: 'classic' }]],
      configFile: false,
      babelrc: false,
    },
  ).code + '\nreturn WorkflowUI;',
)(React);

const day = (id, clinic, date, people, doses) => ({
  case_id: id,
  case_type: 'outreach_day',
  case_name: `${clinic} ${date}`,
  properties: { clinic_name: clinic, day: date, people, doses },
  index: {},
});
const person = (id, name, parent) => ({
  case_id: id,
  case_type: 'outreach_person',
  case_name: name,
  properties: { age: '11', vaccines: 'opv hpv', photo_name: 'x.jpg' },
  index: { parent: { case_id: parent, case_type: 'outreach_day' } },
});
const CONTRACT = {
  contract: 'abc',
  questions: [
    { id: 'clinic', type: 'select' },
    {
      id: 'person',
      type: 'repeat',
      questions: [
        {
          id: 'vaccines',
          options: ['bcg', 'opv', 'mmr', 'hpv'].map((v) => ({
            value: v,
            label: v,
          })),
        },
      ],
    },
  ],
};

/** What `scope.commcare_url` is in an opportunity, and on a CommCare project's page. */
const URLS = {
  'a Connect opportunity': '/connect-web/api/opportunities/77/deliver/direct/',
  'a CommCare project': '/commcare/projects/3/workflows/9/screen/',
};
let root, host, cases, answers, asked, commcareUrl;
beforeEach(() => {
  cases = [
    day('d1', 'North Clinic', '2026-12-01', '2', '3'),
    day('d2', 'South Clinic', '2026-12-03', '1', '1'),
    person('p1', 'Ada', 'd1'),
  ];
  asked = [];
  answers = {
    project: () => ({ ready: true, forms: {}, reads: {}, queries: {} }),
    contract: () => CONTRACT,
    cases: () => ({ cases }),
    check: () => ({
      questions: {},
      choices: { clinic: [{ value: 'c1', label: 'North Clinic' }] },
      errors: {
        clinic: 'An answer is required.',
        'person[0].name': 'A name is required.',
      },
      message: '',
    }),
    submit: () => ({ submitted: true }),
  };
  globalThis.fetch = async (url, init) => {
    expect(url.startsWith(commcareUrl)).toBe(true);
    const route = /^([a-z-]+)\/$/.exec(url.slice(commcareUrl.length))[1];
    const body = JSON.parse(init.body);
    asked.push([route, body]);
    const got = answers[route](body);
    return { ok: !got.error, json: async () => got };
  };
});
afterEach(async () => {
  await React.act(async () => root.unmount());
  host.remove();
});

const settle = (ms = 0) =>
  React.act(async () => new Promise((r) => setTimeout(r, ms)));
async function open(scope = { commcare_url: commcareUrl }) {
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
  await React.act(async () =>
    root.render(React.createElement(WorkflowUI, { scope })),
  );
  await settle();
  await settle();
}
const text = () => host.textContent;
const press = async (label) => {
  const button = [...host.querySelectorAll('button')].find((b) =>
    b.textContent.includes(label),
  );
  await React.act(async () => button.click());
  await settle();
};
async function type(selector, value) {
  const el = host.querySelector(selector);
  const proto =
    el.tagName === 'SELECT'
      ? HTMLSelectElement.prototype
      : HTMLInputElement.prototype;
  await React.act(async () => {
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, value);
    el.dispatchEvent(
      new Event(el.tagName === 'SELECT' ? 'change' : 'input', {
        bubbles: true,
      }),
    );
  });
}
const sent = (route) =>
  asked.filter(([r]) => r === route).map(([, body]) => body);

describe.each(Object.entries(URLS))('in %s', (_where, url) => {
  beforeEach(() => {
    commcareUrl = url;
  });

  describe('the days', () => {
    test('newest first, with totals, and a search over clinics and people', async () => {
      await open();
      expect(text().indexOf('South Clinic')).toBeLessThan(
        text().indexOf('North Clinic'),
      );
      expect(host.querySelector('.sums').textContent).toBe(
        '2days3people4doses',
      );
      await type('#od-find', 'ada');
      expect(host.querySelectorAll('.day').length).toBe(1);
      expect(host.querySelector('.sums').textContent).toBe('1day2people3doses');
      await press('North Clinic');
      expect(text()).toContain('Ada');
      expect(text()).toContain('Polio (OPV), HPV');
    });

    test('nowhere to ask CommCare is said, and nothing is asked', async () => {
      await open({ commcare_url: null });
      expect(text()).toContain("can't reach CommCare here");
      expect(asked).toEqual([]);
    });

    test('what the person must do first is a link, and a project without the form is said plainly', async () => {
      answers.project = () => ({
        error: {
          code: 'ANY',
          message: 'Do this first.',
          action: { label: 'Go there', url: '/somewhere/' },
        },
      });
      await open();
      expect(text()).toContain('Do this first.');
      const link = host.querySelector('a');
      expect([link.textContent, link.getAttribute('href')]).toEqual([
        'Go there',
        '/somewhere/',
      ]);
      await React.act(async () => root.unmount());
      host.remove();
      answers.project = () => ({
        ready: false,
        forms: { record: { ok: false, problem: 'The app has no such form.' } },
        reads: { restore: { ok: true, problem: '' } },
        queries: {},
      });
      await open();
      expect(text()).toContain('The app has no such form.');
      expect(sent('cases').length).toBe(0);
    });
  });

  describe('recording a day', () => {
    test('saves what was typed, once, then shows it', async () => {
      await open();
      await press('Record a day');
      await settle(400);
      await type('#od-clinic', 'c1');
      await type('#od-day', '2026-12-04');
      await type('input[id$="-name"]', ' Ben ');
      await type('input[id$="-age"]', '9');
      await React.act(async () =>
        host.querySelectorAll('input[type=checkbox]')[3].click(),
      );
      answers.submit = () => {
        cases = [...cases, day('d3', 'North Clinic', '2026-12-04', '1', '1')];
        return { submitted: true };
      };
      // The page sandbox blocks a form's own submission, so saving hangs on the button alone.
      expect(host.querySelector('form')).toBe(null);
      const save = [...host.querySelectorAll('button')].find((b) =>
        b.textContent.startsWith('Save day'),
      );
      expect(save.type).toBe('button');
      await React.act(async () => {
        save.click();
        save.click();
      });
      await settle();
      await settle();
      expect(sent('submit').length).toBe(1);
      const [body] = sent('submit');
      expect(body.contract).toBe('abc');
      expect(body.answers).toEqual({
        clinic: 'c1',
        day: '2026-12-04',
        person: [{ name: 'Ben', age: 9, vaccines: ['hpv'] }],
      });
      expect(text()).toContain('Saved: North Clinic');
      expect(host.querySelectorAll('.day').length).toBe(3);
    });

    test("shows the form's own reasons, and keeps what was typed", async () => {
      await open();
      await press('Record a day');
      await settle(400);
      expect(text()).not.toContain('A name is required.'); // not before the person has had a go
      answers.submit = () => ({
        submitted: false,
        errors: { 'person[0].vaccines': 'HPV is for people aged 9 and over.' },
        message: 'Some answers need attention; nothing was saved.',
      });
      await type('input[id$="-name"]', 'Ben');
      await press('Save day');
      expect(text()).toContain('HPV is for people aged 9 and over.');
      expect(text()).toContain('nothing was saved');
      expect(host.querySelector('input[id$="-name"]').value).toBe('Ben');
      // A reason belongs to the answer it was given for, and its line keeps its place.
      await React.act(async () =>
        host.querySelectorAll('input[type=checkbox]')[0].click(),
      );
      expect(text()).not.toContain('HPV is for people aged 9 and over.');
      expect(host.querySelectorAll('.person .wrong').length).toBe(4);
    });

    test('a save that got no answer is not reported as saved', async () => {
      await open();
      await press('Record a day');
      answers.submit = () => ({
        error: { code: 'HQError', message: 'Check before sending again.' },
      });
      await press('Save day');
      expect(host.querySelector('[role=alert]').textContent).toContain(
        'Check before sending again.',
      );
      expect(text()).not.toContain('Saved:');
    });
  });
});
