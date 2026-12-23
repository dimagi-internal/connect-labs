// @vitest-environment happy-dom
// Showing the delivery photo back before it is signed for (photo_preview.js).
import { describe, it, expect, beforeEach, vi } from 'vitest';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const SOURCE = fs.readFileSync(path.join(here, 'photo_preview.js'), 'utf8');

function choose(input, files) {
  Object.defineProperty(input, 'files', { value: files, configurable: true });
  input.dispatchEvent(new Event('change'));
}

describe('the delivery photo', () => {
  let input, picture, button;

  beforeEach(() => {
    URL.createObjectURL = vi.fn(() => 'blob:one');
    URL.revokeObjectURL = vi.fn();
    document.body.innerHTML =
      '<form><div><input type="file" id="p" name="photo" data-photo-preview></div>' +
      '<div><input type="file" id="other" name="letter"></div></form>';
    new Function(SOURCE)();
    input = document.getElementById('p');
    picture = document.querySelector('[data-photo-shown]');
    button = document.querySelector('label[for="p"]');
  });

  it('shows nothing until one is chosen, and leaves other files alone', () => {
    expect(picture.hidden).toBe(true);
    expect(button.textContent).toBe('Take or choose a photo');
    expect(document.querySelector('label[for="other"]')).toBe(null);
  });

  it('shows the photo, and keeps the same input in the form', () => {
    choose(input, [{ name: 'cartons.jpg' }]);
    expect(picture.hidden).toBe(false);
    expect(picture.getAttribute('src')).toBe('blob:one');
    expect(button.textContent).toBe('Change the photo');
    expect(document.querySelector('form input[name="photo"]')).toBe(input);
  });

  it('lets go of the old photo when it is taken away', () => {
    choose(input, [{ name: 'cartons.jpg' }]);
    choose(input, []);
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:one');
    expect(picture.hidden).toBe(true);
  });

  it('names a file the browser cannot draw', () => {
    choose(input, [{ name: 'cartons.jpg' }]);
    picture.dispatchEvent(new Event('error'));
    expect(picture.hidden).toBe(true);
    expect(button.textContent).toBe('Change cartons.jpg');
  });
});
