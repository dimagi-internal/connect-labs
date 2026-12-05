import { describe, expect, it } from 'vitest';

import fixtures from '../../../connect_web/tests/fixtures/formplayer_responses.json';
import {
  answerText,
  avatarTone,
  earnsText,
  groupByDay,
  initials,
  menuIcon,
  menuIcons,
  chipsFor,
  stockAsk,
  QUICK_ASKS,
  moneyText,
  personFromRow,
  relativeDay,
  stepProgress,
  stepText,
  updateLook,
  verificationText,
} from './logic';

const NOW = new Date(2026, 11, 4, 15, 0, 0);

describe('people in the case list', () => {
  it('reads a row as a name, its facts and when the person was last visited', () => {
    const list = fixtures.case_list;
    const amina = personFromRow(list, list.entities[0], NOW);
    expect(amina).toEqual({
      id: list.entities[0].id,
      name: 'Amina Yusuf',
      facts: [{ label: 'Village', value: 'Kano East' }],
      lastVisit: { label: 'Last visit', text: '2 weeks ago', never: false },
    });
    const joseph = personFromRow(list, list.entities[1], NOW);
    expect(joseph.lastVisit).toEqual({
      label: 'Last visit',
      text: 'Not visited yet',
      never: true,
    });
  });

  it('leaves out hidden (zero-width) and empty columns', () => {
    const list = {
      headers: ['Name', 'Phone', 'Secret'],
      widthHints: [50, 50, 0],
      entities: [{ id: 'x', data: ['Bala', '', 'hidden'] }],
    };
    const p = personFromRow(list, list.entities[0], NOW);
    expect(p.facts).toEqual([]);
    expect(p.lastVisit).toBeNull();
  });

  it('gives initials and a stable tone', () => {
    expect(initials('Amina Yusuf')).toBe('AY');
    expect(initials('  joseph ')).toBe('J');
    expect(initials('Fatima Bello Musa')).toBe('FM');
    expect(initials('')).toBe('?');
    expect(avatarTone('Amina')).toBe(avatarTone('Amina'));
    expect(avatarTone('Amina')).toBeGreaterThanOrEqual(0);
    expect(avatarTone('Amina')).toBeLessThan(6);
  });
});

describe('how long ago', () => {
  it('says it in words a worker uses', () => {
    expect(relativeDay('2026-12-04', NOW)).toBe('Today');
    expect(relativeDay('2026-12-03', NOW)).toBe('Yesterday');
    expect(relativeDay('2026-12-01', NOW)).toBe('3 days ago');
    expect(relativeDay('2026-11-27', NOW)).toBe('1 week ago');
    expect(relativeDay('2026-11-20', NOW)).toBe('2 weeks ago');
    expect(relativeDay('2026-10-02', NOW)).toBe('2 Oct 2026');
    expect(relativeDay('not a date', NOW)).toBe('');
  });
});

describe('menus', () => {
  it('picks an icon from the words', () => {
    expect(
      menuIcon({
        displayText: 'Register a household',
        navigationState: 'JUMP',
      }),
    ).toBe('person_add');
    expect(
      menuIcon({ displayText: 'Module 1: Intro', navigationState: 'NEXT' }),
    ).toBe('school');
    expect(
      menuIcon({ displayText: 'Home Visit', navigationState: 'JUMP' }),
    ).toBe('walk');
    expect(
      menuIcon({ displayText: 'Households', navigationState: 'NEXT' }),
    ).toBe('family');
    expect(
      menuIcon({ displayText: 'Assessment', navigationState: 'JUMP' }),
    ).toBe('assignment');
    expect(menuIcon({ displayText: 'Other', navigationState: 'JUMP' })).toBe(
      'assignment',
    );
    expect(menuIcon({ displayText: 'Other', navigationState: 'NEXT' })).toBe(
      'folder',
    );
  });
});

describe('menu icons on one menu', () => {
  // The Kangaroo Care deliver app's root menu (suite.xml, 2026-12-05).
  const KC = [
    { displayText: 'Register a Family', navigationState: 'NEXT' },
    { displayText: 'Home Visits', navigationState: 'JUMP' },
    { displayText: 'My Progress', navigationState: 'JUMP' },
    { displayText: 'Chatbot QR Code', navigationState: 'JUMP' },
  ];

  it('gives each kind of module its own icon', () => {
    expect(menuIcons(KC)).toEqual([
      'person_add',
      'walk',
      'trending_up',
      'qr_code',
    ]);
    expect(
      menuIcon({
        displayText: 'Update Family Details',
        navigationState: 'JUMP',
      }),
    ).toBe('edit');
    expect(
      menuIcon({ displayText: 'Learn about KMC', navigationState: 'NEXT' }),
    ).toBe('school');
    expect(
      menuIcon({ displayText: 'Stock count', navigationState: 'JUMP' }),
    ).toBe('inventory');
  });

  it('never repeats an icon, and the same words always get the same one', () => {
    const menu = [
      { displayText: 'Alpha', navigationState: 'NEXT' },
      { displayText: 'Beta', navigationState: 'NEXT' },
      { displayText: 'Gamma', navigationState: 'NEXT' },
      { displayText: 'Register a baby', navigationState: 'JUMP' },
      { displayText: 'Register a mother', navigationState: 'JUMP' },
    ];
    const icons = menuIcons(menu);
    expect(new Set(icons).size).toBe(menu.length);
    expect(icons[0]).toBe('folder');
    expect(icons[3]).toBe('person_add');
    expect(menuIcons(menu)).toEqual(icons);
  });
});

describe('quick questions', () => {
  const msg = (text, direction = 'in') => ({
    message_id: text,
    direction,
    text,
  });

  it("puts the worker's own questions first, then the generic ones", () => {
    const chips = chipsFor(
      [
        "What should I check on Aminu's visit 4?",
        'How is Aminu doing?',
        'When will my NGN 9,000 arrive?',
      ],
      [
        msg(
          "📦 Your Plumpy'Mum stock is running low. Reply here to see your stock.",
        ),
      ],
    );
    expect(chips).toEqual([
      "What should I check on Aminu's visit 4?",
      'How is Aminu doing?',
      "How much Plumpy'Mum do I have left?",
      'When will my NGN 9,000 arrive?',
    ]);
  });

  it('falls back to the generic questions, without a second pay question', () => {
    expect(chipsFor([], [])).toEqual(QUICK_ASKS);
    const chips = chipsFor(['When will my NGN 9,000 arrive?'], []);
    expect(chips[0]).toBe('When will my NGN 9,000 arrive?');
    expect(chips).not.toContain('When will I be paid?');
    expect(chips).toHaveLength(4);
  });

  it('reads stock running low from an incoming message only', () => {
    expect(stockAsk([msg('Your stock is running low')])).toBe(
      'How much stock do I have left?',
    );
    expect(
      stockAsk([msg("My Plumpy'Mum stock is running low", 'out')]),
    ).toBeNull();
    expect(stockAsk([msg('Visit verified')])).toBeNull();
  });
});

describe('the form', () => {
  it('counts steps and progress', () => {
    expect(stepText(0, 21)).toBe('Step 1 of 21');
    expect(stepText(30, 21)).toBe('Step 21 of 21');
    expect(stepText(0, 0)).toBe('');
    expect(stepProgress(0, 20, false)).toBe(0);
    expect(stepProgress(10, 20, false)).toBe(50);
    expect(stepProgress(3, 20, true)).toBe(100);
  });

  it('reads answers back as words', () => {
    const tree = fixtures.form.tree;
    const byIx = (ix) => tree.find((n) => n.ix === ix);
    expect(answerText(byIx('2'))).toBe('4');
    expect(answerText(byIx('10'))).toBe('Children under 5, Adults');
    expect(answerText(byIx('12'))).toBe('Holes');
    expect(answerText(byIx('1'))).toBe('');
    expect(answerText({ ...byIx('9'), answer: 2 })).toBe('No');
    expect(answerText({ ...byIx('16'), answer: 'x.jpg' })).toBe('Photo added');
  });
});

describe('pay', () => {
  it('formats money', () => {
    expect(moneyText(1500, 'NGN')).toBe('NGN 1,500');
    expect(moneyText('9000.00', 'NGN')).toBe('NGN 9,000');
    expect(moneyText(2.5)).toBe('2.5');
  });

  it('says what a visit earns, from the payment units', () => {
    expect(earnsText([{ amount: 1500 }, { amount: 1500 }], 'NGN')).toBe(
      'Earns NGN 1,500 once it is approved',
    );
    expect(earnsText([{ amount: 1000 }, { amount: 1500 }], 'NGN')).toBe(
      'Earns NGN 1,000–1,500 once it is approved',
    );
    expect(earnsText([], 'NGN')).toBe('');
    expect(earnsText(null)).toBe('');
  });

  it('says plainly where a sent visit stands', () => {
    expect(verificationText('checking', 'deliver').title).toMatch(/checking/i);
    expect(verificationText('processed', 'deliver').title).toMatch(/review/);
    expect(verificationText('waiting', 'learn').body).toMatch(/lesson/);
    expect(verificationText('unknown', 'deliver').title).toBe('Sent');
  });
});

describe('messages', () => {
  const msg = (id, ts) => ({ message_id: id, timestamp: ts });

  it('groups a conversation by day', () => {
    const groups = groupByDay(
      [
        msg('a', '2026-12-03T09:00:00'),
        msg('b', '2026-12-04T08:00:00'),
        msg('c', '2026-12-04T09:00:00'),
      ],
      NOW,
    );
    expect(
      groups.map((g) => [g.day, g.messages.map((m) => m.message_id)]),
    ).toEqual([
      ['Yesterday', ['a']],
      ['Today', ['b', 'c']],
    ]);
  });

  it('gives each update an icon by what it is about', () => {
    expect(updateLook('ccc_payment')).toEqual({ icon: 'money', tone: 'brand' });
    expect(updateLook('ccc_learn_progress').icon).toBe('school');
    expect(updateLook('anything').icon).toBe('notifications');
  });
});

describe('daysAgo', () => {
  it('reads a days-since count as words', async () => {
    const { daysAgo } = await import('./logic.ts');
    expect(daysAgo('Days since last visit', '0')).toBe('today');
    expect(daysAgo('Days since last visit', '1')).toBe('yesterday');
    expect(daysAgo('Days since last visit', '5')).toBe('5 days ago');
    expect(daysAgo('Last visit', '2026-12-01')).toBe('2026-12-01');
  });
});
