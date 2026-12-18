// The number formats every effectiveness page shares.
import { describe, it, expect } from 'vitest';
import { readFileSync } from 'node:fs';

globalThis.window = globalThis.window || globalThis;
// eslint-disable-next-line no-eval
eval(readFileSync(new URL('./ui.js', import.meta.url), 'utf8'));
const { num, usd, put } = window.EffUI;

describe('num', () => {
  it('writes thousands and millions the short way', () => {
    expect(num(950)).toBe('950');
    expect(num(41_300)).toBe('41K');
    expect(num(1_200_000)).toBe('1.2M');
  });

  it('calls a number a hair under a million a million, not 1000K', () => {
    expect(num(999_999.9999)).toBe('1.0M');
    expect(num(999_600)).toBe('1.0M');
    expect(num(999_499)).toBe('999K');
  });

  it('shows nothing as a dash', () => {
    expect(num(null)).toBe('–');
  });
});

describe('usd', () => {
  it('writes thousands, millions and billions the short way', () => {
    expect(usd(60_000_000)).toBe('$60.0M');
    expect(usd(2_566)).toBe('$3K');
    expect(usd(1_250_000_000)).toBe('$1.25B');
  });
});

describe('put', () => {
  it('skips a null or undefined child, as h() does, instead of throwing', () => {
    const kids = [];
    const el = {
      firstChild: null,
      removeChild() {},
      appendChild(n) {
        if (n == null || typeof n !== 'object')
          throw new TypeError("parameter 1 is not of type 'Node'");
        kids.push(n);
      },
    };
    const a = { id: 'a' };
    const b = { id: 'b' };
    put(el, [a, null, b, undefined]);
    expect(kids).toEqual([a, b]);
  });
});

describe('sourceFacts', () => {
  const { sourceFacts } = window.EffUI;
  const at = (un, ihme) => ({
    by_source: [
      { short: 'UN', x: un, year: 2024 },
      { short: 'IHME', x: ihme, year: 2023 },
    ],
  });

  it('says each source, then the lowest, and that IHME is among them', () => {
    const f = sourceFacts(at(12.0, 13.0), 6);
    expect(f.text).toBe('UN 2024 12.0x · IHME 2023 13.0x · Lowest 12.0x');
    expect(f.lowest).toBe(12.0);
    expect(f.ihme).toBe(true);
    expect(f.warn).toBe('');
  });

  it('warns when the lowest is more than a fifth below the highest', () => {
    expect(sourceFacts(at(10.0, 6.0), 6).warn).toBe(
      'The lowest is 40% below the highest. Check before quoting.',
    );
  });

  it('warns when one source clears the bar and another does not', () => {
    expect(sourceFacts(at(6.5, 5.9), 6).warn).toBe(
      'The sources disagree on whether it clears the 6.0x bar. Check before quoting.',
    );
  });

  it('says when there is only one published figure, and nothing when there is none', () => {
    const one = { by_source: [{ short: 'UN', x: 9.7, year: 2024 }] };
    expect(sourceFacts(one, 6).text).toBe(
      'UN 2024 9.7x (no other published estimate)',
    );
    expect(sourceFacts(one, 6).ihme).toBe(false);
    expect(sourceFacts({}, 6)).toBe(null);
  });
});
