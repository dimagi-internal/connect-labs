// Captions shown as plain text (text.ts plainCaption): Aiki's check-your-answers list.
import { describe, expect, it } from 'vitest';

import { plainCaption } from './text';

describe('plainCaption', () => {
  it('drops markdown emphasis an HQ caption carries', () => {
    expect(plainCaption('**Weight of the baby (grams) :**')).toBe(
      'Weight of the baby (grams) :',
    );
    expect(plainCaption('__Baby position :__')).toBe('Baby position :');
    expect(plainCaption('Is the baby *very* cold?')).toBe(
      'Is the baby very cold?',
    );
  });
  it('keeps link text, drops images, code marks and heading marks', () => {
    expect(
      plainCaption(
        '# Danger signs\nSee [the guide](https://x.org) ![pic](jr://a.png)',
      ),
    ).toBe('Danger signs See the guide');
    expect(plainCaption('Type `2285`')).toBe('Type 2285');
  });
  it('leaves plain words, snake_case and arithmetic alone', () => {
    expect(
      plainCaption("Did you give the mother Plumpy'Mum sachets today?"),
    ).toBe("Did you give the mother Plumpy'Mum sachets today?");
    expect(plainCaption('baby_weight 2 * 3')).toBe('baby_weight 2 * 3');
  });
});
