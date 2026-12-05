/**
 * Aiki's interface words in the browser, English and Hausa. HAUSA NEEDS NATIVE-SPEAKER REVIEW:
 * the single source, with the reviewer's notes, is connect_labs/connect_web/aiki_strings.py;
 * `strings.json` beside this file is generated from it (never edit it by hand).
 *
 * The language is the page's `<html lang>` (aiki/base.html, `aiki_strings.language_for`: `?lang=`,
 * the session, the phone's own language, else English). A line missing in Hausa falls back to
 * English, and a key missing everywhere shows as the key.
 */
import TABLES from './strings.json';

export type Tables = Record<string, Record<string, string>>;
export type Values = Record<string, string | number | null | undefined>;

const ALL = TABLES as Tables;
export const DEFAULT_LANG = 'en';

let forced: string | null = null;

/** Use `lang` whatever the page says (tests; null goes back to the page's). */
export function setAikiLang(lang: string | null): void {
  forced = lang;
}

/** The language Aiki speaks on this page. */
export function aikiLang(): string {
  if (forced && forced in ALL) return forced;
  const lang =
    typeof document !== 'undefined'
      ? (document.documentElement.lang || '').toLowerCase().split('-')[0]
      : '';
  return lang in ALL ? lang : DEFAULT_LANG;
}

/** The line for `key` in `lang` (pure; `.one` for a count of 1 if the language has it). */
export function lookup(
  tables: Tables,
  lang: string,
  key: string,
  count?: number,
): string {
  const names =
    count === undefined
      ? [key]
      : [...(count === 1 ? [`${key}.one`] : []), `${key}.other`];
  for (const code of [lang, DEFAULT_LANG]) {
    const table = tables[code] || {};
    for (const name of names) if (table[name]) return table[name];
  }
  return key;
}

export function fill(line: string, values: Values = {}): string {
  return line.replace(/\{(\w+)\}/g, (whole, name: string) =>
    values[name] === undefined || values[name] === null
      ? whole
      : String(values[name]),
  );
}

/** Strip the little markup a page line may carry (`<b>`), before any value goes in. */
function plain(line: string): string {
  return line.replace(/<[^>]+>/g, '');
}

/** A line in Aiki's language, its `{placeholders}` filled. */
export function t(key: string, values?: Values): string {
  return fill(plain(lookup(ALL, aikiLang(), key)), values);
}

/** A line for a count ("1 day left" / "4 days left"); `{n}` is the count. */
export function tn(key: string, count: number, values?: Values): string {
  return fill(plain(lookup(ALL, aikiLang(), key, count)), {
    n: count,
    ...values,
  });
}

/** The month names, for dates written in words. */
const MONTHS_HA = [
  'Janairu',
  'Fabrairu',
  'Maris',
  'Afrilu',
  'Mayu',
  'Yuni',
  'Yuli',
  'Agusta',
  'Satumba',
  'Oktoba',
  'Nuwamba',
  'Disamba',
];

/** "4 Nov 2026" in English, "4 ga Nuwamba, 2026" in Hausa. */
export function shortDate(d: Date, englishMonth: string): string {
  if (aikiLang() === 'ha')
    return `${d.getDate()} ga ${MONTHS_HA[d.getMonth()]}, ${d.getFullYear()}`;
  return `${d.getDate()} ${englishMonth} ${d.getFullYear()}`;
}
