// The app's media in the player: jr:// paths → labs' media URL (media.tsx), markdown images (text.ts).
import { describe, expect, it } from 'vitest';

import { mediaResolver } from './media';
import { markdownToHtml } from './text';

const ENDPOINT = '/connect-web/api/opportunities/abc/learn/media/';

describe('media paths', () => {
  const resolve = mediaResolver(ENDPOINT);

  it("turns the app's own jr://file path into labs' media URL", () => {
    expect(resolve('jr://file/commcare/image/kc_nut_why.jpg')).toBe(
      `${ENDPOINT}?path=jr%3A%2F%2Ffile%2Fcommcare%2Fimage%2Fkc_nut_why.jpg`,
    );
    expect(resolve('  jr://file/commcare/a b.png ')).toBe(
      `${ENDPOINT}?path=jr%3A%2F%2Ffile%2Fcommcare%2Fa%20b.png`,
    );
  });

  it('never loads anything else', () => {
    for (const p of [
      null,
      undefined,
      '',
      'https://evil.example/x.png',
      'javascript:alert(1)',
      'jr://instance/casedb',
      'jr://file/',
      42,
    ]) {
      expect(resolve(p)).toBeNull();
    }
    expect(mediaResolver(undefined)('jr://file/commcare/x.png')).toBeNull();
  });
});

describe('markdown images', () => {
  const resolve = mediaResolver(ENDPOINT);

  it('shows an app image through labs', () => {
    const html = markdownToHtml(
      'Look: ![a *net*](jr://file/commcare/image/net_hung_up.png) **now**',
      resolve,
    );
    expect(html).toContain(
      `<img src="${ENDPOINT}?path=jr%3A%2F%2Ffile%2Fcommcare%2Fimage%2Fnet_hung_up.png" alt="a *net*"`,
    );
    expect(html).toContain('<strong>now</strong>');
    expect(html).not.toContain('<em>net</em>'); // the image's markup is never re-formatted
  });

  it('keeps only the alt text for any other image, or with no resolver', () => {
    const external = markdownToHtml(
      '![pic](https://evil.example/x.png)',
      resolve,
    );
    expect(external).not.toContain('<img');
    expect(external).toMatch(
      /^<span><a href="https:\/\/evil.example\/x.png"[^>]*>pic<\/a><\/span>$/,
    );
    expect(markdownToHtml('![pic](jr://file/commcare/x.png)')).toBe(
      '<span>pic</span>',
    );
    const html = markdownToHtml(
      '![x" onerror="alert(1)](jr://file/commcare/x.png)\u00000\u0000',
      resolve,
    );
    expect(html).not.toMatch(/onerror="/);
    expect(html.match(/<img/g)).toHaveLength(1);
  });
});
