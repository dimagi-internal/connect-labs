// @vitest-environment happy-dom
// Showing the delivery photo back before it is signed for (photo_preview.js).
import { describe, it, expect, beforeEach, vi } from 'vitest';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const SOURCE = fs.readFileSync(path.join(here, 'photo_preview.js'), 'utf8');

const settle = () => new Promise((done) => setTimeout(done, 0));

async function choose(input, files) {
  Object.defineProperty(input, 'files', { value: files, configurable: true });
  input.dispatchEvent(new Event('change'));
  await settle();
}

describe('the delivery photo', () => {
  let input, picture, button, drawImage;

  beforeEach(() => {
    window.createImageBitmap = vi.fn(async () => ({
      width: 2000,
      height: 3000,
    }));
    document.body.innerHTML =
      '<form><div><input type="file" id="p" name="photo" data-photo-preview></div>' +
      '<div><input type="file" id="other" name="letter"></div></form>';
    new Function(SOURCE)();
    input = document.getElementById('p');
    picture = document.querySelector('[data-photo-shown]');
    drawImage = vi.fn();
    picture.getContext = () => ({ drawImage });
    button = document.querySelector('label[for="p"]');
  });

  it('shows nothing until one is chosen, and leaves other files alone', () => {
    expect(picture.hidden).toBe(true);
    expect(button.textContent).toBe('Take or choose a photo');
    expect(document.querySelector('label[for="other"]')).toBe(null);
  });

  it('shows the photo at a phone size, and keeps the same input in the form', async () => {
    await choose(input, [{ name: 'cartons.jpg' }]);
    expect(picture.hidden).toBe(false);
    expect([picture.width, picture.height]).toEqual([1000, 1500]);
    expect(drawImage).toHaveBeenCalledOnce();
    expect(button.textContent).toBe('Change the photo');
    expect(document.querySelector('form input[name="photo"]')).toBe(input);
  });

  it('goes back to asking when the photo is taken away', async () => {
    await choose(input, [{ name: 'cartons.jpg' }]);
    await choose(input, []);
    expect(picture.hidden).toBe(true);
    expect(button.textContent).toBe('Take or choose a photo');
  });

  it('names a file the browser cannot draw', async () => {
    window.createImageBitmap = vi.fn(() => Promise.reject(new Error('no')));
    await choose(input, [{ name: 'cartons.jpg' }]);
    expect(picture.hidden).toBe(true);
    expect(button.textContent).toBe('Change cartons.jpg');
  });
});
