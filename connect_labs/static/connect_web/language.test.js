// Form languages shown by name in the player's language picker (text.ts languageName).
import { describe, expect, it } from 'vitest';

import { languageName } from './text';

describe('languageName', () => {
  it('names two- and three-letter codes', () => {
    expect(languageName('en', 'en')).toBe('English');
    expect(languageName('hau', 'en')).toBe('Hausa');
    expect(languageName('fra', 'en')).toBe('French');
  });

  it('keeps a code the browser cannot name', () => {
    expect(languageName('xx-custom', 'en')).toBe('xx-custom');
    expect(languageName('', 'en')).toBe('');
  });
});
