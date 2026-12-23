// One visit laid out for reading (./visit_view.js).
import { describe, it, expect } from 'vitest';
import { readFileSync } from 'node:fs';

const SCRIPT = readFileSync(
  new URL('./visit_view.js', import.meta.url),
  'utf8',
);
const view = new Function(`${SCRIPT}; return LabsVisitView;`)();

const visit = {
  visit_date: '2030-01-02',
  username: 'flw_1',
  flw_name: null,
  status: 'over_limit',
  flagged: false,
  location: '1.5 2.5 440 10',
  images: [],
  form_json: {
    form: {
      '@xmlns': 'x',
      meta: { userID: 'u' },
      note: 'Seen_at home',
      dose_group: {
        last_dose: 'more_than_6_months',
        inner: { given: 'yes', blank: '' },
        case: { update: { given: 'yes' } },
      },
      empty_group: { a: null },
      child_repeat: [{ age: 3 }, { age: 5 }],
    },
  },
};

// The reading, without what is only on hover.
const plain = (sections) =>
  sections.map((s) => ({
    title: s.title,
    rows: s.rows.map((r) => [r.label, r.value]),
  }));

const labels = {
  'form.child': { label: 'About the child', group: true },
  'form.child.sex': { label: 'Sex', options: { f: 'Girl', m: 'Boy' } },
  'form.child.signs': {
    label: 'Which signs do you see?',
    multiple: true,
    options: { hot_skin: 'Hot skin', cough: 'Cough' },
  },
  'form.child.age': { label: 'Age…', full: 'Age in months, from the card' },
  'form.child.age_band': { label: '', unasked: true },
  'form.child.shown': { label: 'Tell the mother', unasked: true },
  'form.wrap': { label: '', group: true },
  'form.wrap.dose': { label: 'Dose given', group: true },
  'form.wrap.dose.given': { label: 'Was it given?', options: { yes: 'Yes' } },
  'form.visits': { label: 'Past visit', group: true },
  'form.visits.place': { label: 'Where?' },
};
const asked = {
  form_json: {
    form: {
      visits: [{ place: 'home' }, { place: 'clinic' }],
      wrap: { new_question: 'not_in_app', dose: { given: 'yes' } },
      child: {
        shown: 'OK',
        age_band: 'under_2',
        signs: 'hot_skin cough rash_now',
        age: '14',
        sex: 'f',
      },
    },
  },
};

describe('a visit read in the words of its form', () => {
  it('uses the group, question and option labels, in the form’s order', () => {
    expect(plain(view.sections(asked, labels))).toEqual([
      {
        title: 'About the child',
        rows: [
          ['Sex', 'Girl'],
          ['Which signs do you see?', ['Hot skin', 'Cough', 'rash now']],
          ['Age…', '14'],
        ],
      },
      { title: 'Wrap', rows: [['New question', 'not in app']] },
      { title: 'Dose given', rows: [['Was it given?', 'Yes']] },
      { title: 'Past visit 1', rows: [['Where?', 'home']] },
      { title: 'Past visit 2', rows: [['Where?', 'clinic']] },
      {
        title: 'Other recorded values',
        rows: [
          ['Age band', 'under 2'],
          ['Shown', 'OK'],
        ],
      },
    ]);
  });

  it('folds only what nobody was asked, and keeps each path on hover', () => {
    const all = view.sections(asked, labels);
    expect(all.filter((s) => s.folded).map((s) => s.title)).toEqual([
      'Other recorded values',
    ]);
    expect(all[0].rows.map((r) => r.hint)).toEqual([
      'form.child.sex',
      'form.child.signs',
      'Age in months, from the card\nform.child.age',
    ]);
  });
});

describe('a visit laid out for reading', () => {
  it('states the facts it has and leaves out the ones it does not', () => {
    expect(view.facts(visit)).toEqual([
      ['Date', '2030-01-02'],
      ['Worker', 'flw_1'],
      ['Status', 'Over limit'],
      ['Flagged', 'No'],
      ['Location', '1.5, 2.5'],
    ]);
  });

  it('makes a section of each question group, without case plumbing or blanks', () => {
    expect(plain(view.sections(visit))).toEqual([
      {
        title: 'Dose',
        rows: [
          ['Last dose', 'more than 6 months'],
          ['Given', 'yes'],
        ],
      },
      {
        title: 'Other answers',
        rows: [
          ['Note', 'Seen_at home'],
          ['Age', '3'],
          ['Age', '5'],
        ],
      },
    ]);
  });

  it('writes the acronyms health forms use as acronyms', () => {
    expect(view.words('muac_consent')).toBe('MUAC consent');
    expect(view.words('last_ors_dose')).toBe('Last ORS dose');
  });

  it('has no sections for a visit whose form is not held', () => {
    expect(view.sections({ form_json: null })).toEqual([]);
  });
});
