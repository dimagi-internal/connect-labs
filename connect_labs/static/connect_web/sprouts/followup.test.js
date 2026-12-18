// The hearing Follow-Up screen (followup.tsx): what it derives from the case, and what it sends.
import { describe, expect, it } from 'vitest';

import { followupUrl } from './client';
import {
  directUrl,
  historyOf,
  isAsked,
  nextStepText,
  oneThreeSix,
  savedSummary,
  visibleAnswers,
} from './followup';

const fu = (props) => ({
  case_id: 'f1',
  case_type: 'hearing_followup',
  case_name: 'Mateo Ruiz',
  properties: props,
  index: {},
  closed: false,
});

const contract = {
  questions: [
    { id: 'contacted', relevant: false, required: true },
    {
      id: 'direction',
      relevant: { question: 'contacted', equals: 'yes' },
      required: true,
    },
    { id: 'note', relevant: false, required: false },
  ],
};

describe('the follow-up screen', () => {
  it('builds its routes from fixed paths', () => {
    expect(directUrl('opp 1', 'submit')).toBe(
      '/connect-web/api/opportunities/opp%201/deliver/direct/submit/',
    );
    expect(followupUrl('f1', 'o')).toBe(
      '/connect-web/x/sprouts/followup/f1/?opportunity=o',
    );
  });

  it('never sends the answer to a question that is not asked', () => {
    const answers = { contacted: 'no', direction: 'we_contacted', note: 'x' };
    expect(isAsked(contract.questions[1], answers)).toBe(false);
    expect(visibleAnswers(contract, answers)).toEqual({
      contacted: 'no',
      note: 'x',
    });
    expect(visibleAnswers(contract, { ...answers, contacted: 'yes' })).toEqual({
      contacted: 'yes',
      direction: 'we_contacted',
      note: 'x',
    });
  });

  it('says a past due next step is late, as the design does', () => {
    const today = new Date(2026, 11, 18);
    expect(
      nextStepText(
        fu({ next_action: 'call_back', due_date: '2026-12-01' }),
        today,
      ),
    ).toEqual({
      text: 'Call back, due 12/01 (late)',
      late: true,
    });
    expect(
      nextStepText(
        fu({ next_action: 'call_back', due_date: '2026-12-21' }),
        today,
      ).late,
    ).toBe(false);
  });

  it('dates the 1-3-6 goals from the birth date', () => {
    const steps = oneThreeSix(
      '2026-11-20',
      [{ date: '2026-11-24' }],
      'open',
      new Date(2026, 11, 18),
    );
    expect(steps.map((s) => [s.key, s.dueText, s.state])).toEqual([
      ['screen', '12/20/2026', 'done'],
      ['diagnosis', '02/20/2027', 'open'],
      ['ei', '05/20/2027', 'open'],
    ]);
  });

  it('lists the contact log newest first', () => {
    const kids = [
      {
        ...fu({ contact_date: '2026-11-25' }),
        case_id: 'a',
        case_type: 'contact_log',
      },
      {
        ...fu({ contact_date: '2026-12-18' }),
        case_id: 'b',
        case_type: 'contact_log',
      },
      { ...fu({}), case_id: 'c', case_type: 'other' },
    ];
    expect(historyOf(kids).map((h) => h.id)).toEqual(['b', 'a']);
  });

  it('counts a new case once, though its guard block updates it again', () => {
    // Log contact, live 2026-12-18: the follow-up updated, a contact_log created + its guard update.
    const tx = [
      {
        case_id: 'log',
        create: { case_type: 'contact_log' },
        update: { note: 'x' },
        close: false,
      },
      { case_id: 'log', update: { case_type: 'contact_log' }, close: false },
      { case_id: 'fu', update: { due_date: '2026-12-30' }, close: false },
    ];
    expect(savedSummary(tx)).toBe('1 case updated · 1 new contact_log');
    expect(
      savedSummary([
        { case_id: 'fu', update: { file_status: 'closed' }, close: true },
      ]),
    ).toBe('1 case closed');
  });
});
