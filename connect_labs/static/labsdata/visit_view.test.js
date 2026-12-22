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
    expect(view.sections(visit)).toEqual([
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
