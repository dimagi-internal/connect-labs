// @vitest-environment happy-dom
// Aiki's interface words in the browser (aiki/strings.ts; the source is connect_web/aiki_strings.py,
// strings.json generated from it): every Hausa key exists in English, a missing line falls back to
// English, the page's <html lang> picks the language, and Aiki's screens speak Hausa.
import React from 'react';
import { createRoot } from 'react-dom/client';
import { act } from 'react-dom/test-utils';
import { afterEach, describe, expect, it, vi } from 'vitest';

import TABLES from './strings.json';
import { AikiWorkAreas, aikiAreaStatus } from './AikiMaps';
import { relativeDay, stepText, verificationText } from './logic';
import { aikiLang, lookup, setAikiLang, t, tn } from './strings';

const placeholders = (s) =>
  new Set([...s.matchAll(/\{(\w+)\}/g)].map((m) => m[1]));

afterEach(() => {
  setAikiLang(null);
  document.documentElement.lang = '';
});

describe('the tables', () => {
  it('has English and Hausa, and every Hausa key exists in English', () => {
    expect(Object.keys(TABLES).sort()).toEqual(['en', 'ha']);
    const en = Object.keys(TABLES.en);
    const missing = Object.keys(TABLES.ha).filter((k) => !en.includes(k));
    expect(missing).toEqual([]);
    expect(Object.keys(TABLES.ha).length).toBeGreaterThan(300);
  });

  it('keeps every placeholder of the English line in the Hausa one', () => {
    for (const [key, ha] of Object.entries(TABLES.ha))
      expect([...placeholders(ha)].sort(), key).toEqual(
        [...placeholders(TABLES.en[key])].sort(),
      );
  });
});

describe('lookup', () => {
  const tables = {
    en: {
      a: 'A',
      'n.one': 'one thing',
      'n.other': '{n} things',
      only: 'Only English',
    },
    ha: { a: 'Hausa A', 'n.other': 'abu {n}' },
  };
  it('falls back to English for a missing line, then to the key', () => {
    expect(lookup(tables, 'ha', 'a')).toBe('Hausa A');
    expect(lookup(tables, 'ha', 'only')).toBe('Only English');
    expect(lookup(tables, 'fr', 'a')).toBe('A');
    expect(lookup(tables, 'ha', 'nowhere')).toBe('nowhere');
  });
  it('picks .one for 1 when the language has it, else .other', () => {
    expect(lookup(tables, 'en', 'n', 1)).toBe('one thing');
    expect(lookup(tables, 'en', 'n', 3)).toBe('{n} things');
    expect(lookup(tables, 'ha', 'n', 1)).toBe('abu {n}');
  });
});

describe('the language', () => {
  it("is the page's <html lang>, English when it says nothing Aiki knows", () => {
    expect(aikiLang()).toBe('en');
    document.documentElement.lang = 'ha';
    expect(aikiLang()).toBe('ha');
    document.documentElement.lang = 'ha-NG';
    expect(aikiLang()).toBe('ha');
    document.documentElement.lang = 'fr';
    expect(aikiLang()).toBe('en');
  });

  it('fills placeholders and drops the page markup in both languages', () => {
    expect(t('next.start_for', { n: 2, name: 'Bala' })).toBe(
      'Start visit 2 for Bala',
    );
    expect(t('offer.earn_up_to', { amount: 'NGN 9,000' })).toBe(
      'Earn up to NGN 9,000',
    );
    setAikiLang('ha');
    expect(t('next.start_for', { n: 2, name: 'Bala' })).toBe(
      'Fara ziyara ta 2 ga Bala',
    );
    expect(t('offer.earn_up_to', { amount: 'NGN 9,000' })).toBe(
      'Ku samu har zuwa NGN 9,000',
    );
    // A value is never read as markup.
    expect(t('p.for', { person: '<b>x</b>' })).toBe('ga <b>x</b>');
    expect(tn('hero.days_left', 1)).toBe('Saura kwana 1');
  });

  it("speaks Hausa in the player's words", () => {
    const now = new Date(2026, 11, 4, 15);
    setAikiLang('ha');
    expect(relativeDay('2026-12-03', now)).toBe('Jiya');
    expect(relativeDay('2026-12-01', now)).toBe('Kwana 3 da suka wuce');
    expect(relativeDay('2026-11-20', now)).toBe('Mako 2 da suka wuce');
    expect(relativeDay('2026-10-01', now)).toBe('1 ga Oktoba, 2026');
    expect(stepText(0, 5)).toBe('Mataki 1 cikin 5');
    expect(verificationText('unknown', 'deliver').title).toBe('An aika');
    expect(aikiAreaStatus('VISITED').label).toBe('An ziyarta');
    setAikiLang('en');
    expect(relativeDay('2026-11-27', now)).toBe('1 week ago');
    expect(aikiAreaStatus('VISITED').label).toBe('Visited');
  });
});

describe("Aiki's screens in Hausa", () => {
  let root;
  let host;
  afterEach(() => {
    act(() => root?.unmount());
    host?.remove();
    vi.unstubAllGlobals();
  });

  it('draws the work areas in Hausa, product words and numbers untouched', async () => {
    document.documentElement.lang = 'ha';
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => ({
        ok: true,
        json: async () => ({
          work_areas: [
            {
              case_id: 'a',
              name: 'Gwale 1',
              status: 'NOT_VISITED',
              centroid: [12, 8.5],
              polygons: [],
              expected_visit_count: 12,
              building_count: 40,
            },
          ],
        }),
      })),
    );
    host = document.createElement('div');
    document.body.appendChild(host);
    root = createRoot(host);
    await act(async () => {
      root.render(
        React.createElement(AikiWorkAreas, { opportunityId: 'opp-1' }),
      );
    });
    const text = host.textContent;
    expect(text).toContain('Wuraren aikina');
    expect(text).toContain('Ba a ziyarta ba1');
    const list = [...host.querySelectorAll('.akmap-seg button')].find((b) =>
      b.textContent.includes('Jeri'),
    );
    await act(async () => list.click());
    const card = host.querySelector('[data-testid="cw-work-area"]');
    expect(card.textContent).toContain('Gwale 1');
    expect(card.textContent).toContain('Ziyarorin da ake sa ran yi12');
    expect(card.textContent).toContain('Buɗe a manhaja');
  });
});
