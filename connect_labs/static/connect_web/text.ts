/**
 * Question captions with markdown (`caption_markdown`), rendered safely.
 *
 * HQ forms allow a small markdown: bold, italics, links, lists, headings, line breaks. The text
 * is HTML-escaped FIRST, then only these few tags are introduced, and a link is kept only for an
 * http(s) or mailto URL — so a caption can never inject markup or script. An image
 * (`![alt](jr://file/...)`) is kept only for the app's own media path, through `resolveMedia`
 * (labs' media URL), so a caption never loads a file from anywhere else.
 */

export type MediaUrl = (path: string) => string | null;

function unescapeHtml(text: string): string {
  return text
    .replace(/&#39;/g, "'")
    .replace(/&quot;/g, '"')
    .replace(/&gt;/g, '>')
    .replace(/&lt;/g, '<')
    .replace(/&amp;/g, '&');
}

export function escapeHtml(text: string): string {
  return String(text)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function inline(escaped: string, resolveMedia?: MediaUrl): string {
  // Images first, held out as placeholders so the emphasis rules never touch their markup.
  const images: string[] = [];
  const held = escaped
    // An image from anywhere else is not loaded: it becomes a plain link to it.
    .replace(/!(\[[^\]]+\]\(https?:\/\/[^)\s]+\))/g, '$1')
    .replace(
      /!\[([^\]]*)\]\((jr:\/\/file\/[^)\s]+)\)/g,
      (_m, alt: string, path: string) => {
        const src = resolveMedia ? resolveMedia(unescapeHtml(path)) : null;
        if (!src) return alt;
        images.push(
          `<img src="${escapeHtml(src)}" alt="${alt}" loading="lazy" ` +
            'class="my-2 block h-auto max-h-96 w-auto max-w-full rounded-lg" data-media="image">',
        );
        return `\u0000${images.length - 1}\u0000`;
      },
    );
  return held
    .replace(
      /\[([^\]]+)\]\(((?:https?:\/\/|mailto:)[^)\s]+)\)/g,
      '<a href="$2" target="_blank" rel="noopener noreferrer" class="underline">$1</a>',
    )
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
    .replace(/__([^_]+)__/g, '<strong>$1</strong>')
    .replace(/(^|[^*])\*([^*\s][^*]*)\*/g, '$1<em>$2</em>')
    .replace(/(^|[^_\w])_([^_\s][^_]*)_(?!\w)/g, '$1<em>$2</em>')
    .replace(/\u0000(\d+)\u0000/g, (_m, i: string) => images[Number(i)] || '');
}

export function markdownToHtml(
  source: string | null | undefined,
  resolveMedia?: MediaUrl,
): string {
  if (!source) return '';
  const lines = escapeHtml(source.replace(/\u0000/g, '')).split(/\r?\n/);
  const out: string[] = [];
  let list: 'ul' | 'ol' | null = null;
  const closeList = () => {
    if (list) out.push(`</${list}>`);
    list = null;
  };
  for (const line of lines) {
    const bullet = line.match(/^\s*[-*+]\s+(.*)$/);
    const numbered = line.match(/^\s*\d+[.)]\s+(.*)$/);
    const heading = line.match(/^\s*(#{1,6})\s+(.*)$/);
    if (bullet || numbered) {
      const kind = bullet ? 'ul' : 'ol';
      if (list !== kind) {
        closeList();
        list = kind;
        out.push(
          kind === 'ul'
            ? '<ul class="ml-5 list-disc">'
            : '<ol class="ml-5 list-decimal">',
        );
      }
      out.push(`<li>${inline((bullet || numbered)![1], resolveMedia)}</li>`);
      continue;
    }
    closeList();
    if (heading) {
      out.push(
        `<p class="font-semibold">${inline(heading[2], resolveMedia)}</p>`,
      );
    } else if (line.trim() === '') {
      out.push('<br>');
    } else {
      out.push(`<span>${inline(line, resolveMedia)}</span><br>`);
    }
  }
  closeList();
  return out.join('').replace(/(<br>)+$/, '');
}

/**
 * A form language as a person reads it: an app's language code ("en", "hau", "fra") by its name
 * in the browser's language ("English", "Hausa", "French"). A code the browser cannot name is
 * shown as it is.
 */
export function languageName(code: string, locale?: string): string {
  if (!code) return code;
  try {
    const names = new Intl.DisplayNames(locale ? [locale] : undefined, {
      type: 'language',
      fallback: 'none',
    });
    return names.of(code) || code;
  } catch {
    return code;
  }
}

/**
 * A question caption as plain words, for a place that shows it as text (Aiki's check-your-answers
 * list): markdown emphasis, code and heading marks and images dropped, links reduced to their text.
 * A caption authored in markdown otherwise reads "**Weight of the baby (grams) :**" there.
 */
export function plainCaption(caption: string): string {
  return caption
    .replace(/!\[[^\]]*\]\([^)]*\)/g, '')
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/(\*\*|__)(.+?)\1/g, '$2')
    .replace(/(^|[\s(])[*_]([^*_\s][^*_]*?)[*_](?=[\s).,:;!?]|$)/g, '$1$2')
    .replace(/`([^`]*)`/g, '$1')
    .replace(/^\s{0,3}#{1,6}\s+/gm, '')
    .replace(/\s+/g, ' ')
    .trim();
}
