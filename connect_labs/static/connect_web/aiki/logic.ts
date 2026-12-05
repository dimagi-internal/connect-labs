/**
 * Aiki's pure logic for the player and messages (unit-tested in aiki.test.js): how a case list
 * row reads as a person, how long ago a date was, how an answer reads back, which icon a menu
 * item gets, what a visit earns, and how a conversation groups by day.
 */
import type { Command, EntityList } from '../state';
import { visibleColumns } from '../state';
import type { FormNode } from '../tree';
import { selectedOrdinals, widgetFor } from '../tree';
import { dayLabel } from '../inbox/logic';
import type { Message } from '../inbox/client';
import { shortDate, t, tn } from './strings';

// ---------------------------------------------------------------------------
// People (the case list) and dates
// ---------------------------------------------------------------------------

/** "AY" for "Amina Yusuf", "J" for "Joseph", "?" for nothing. */
export function initials(name: string): string {
  const words = (name || '').trim().split(/\s+/).filter(Boolean);
  if (!words.length) return '?';
  const first = words[0][0] || '';
  const last = words.length > 1 ? words[words.length - 1][0] || '' : '';
  return (first + last).toUpperCase();
}

/** One of six avatar tones, stable for a name. */
export function avatarTone(name: string): number {
  let h = 0;
  for (const ch of name || '') h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return h % 6;
}

const MONTHS = [
  'Jan',
  'Feb',
  'Mar',
  'Apr',
  'May',
  'Jun',
  'Jul',
  'Aug',
  'Sep',
  'Oct',
  'Nov',
  'Dec',
];

/** A date's day, local (an ISO date alone is that calendar day, not UTC midnight). */
function dayOf(value: string): Date | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})(?:$|T)/.exec((value || '').trim());
  if (!m) return null;
  if (value.length > 10) {
    const d = new Date(value);
    if (Number.isNaN(d.getTime())) return null;
    return new Date(d.getFullYear(), d.getMonth(), d.getDate());
  }
  return new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
}

export function isDateValue(value: unknown): boolean {
  return typeof value === 'string' && dayOf(value) !== null;
}

/** "Today", "Yesterday", "3 days ago", "2 weeks ago", else "4 Nov 2026"; "" if not a date. */
export function relativeDay(value: string, now: Date = new Date()): string {
  const d = dayOf(value);
  if (!d) return '';
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const days = Math.round((today.getTime() - d.getTime()) / 86_400_000);
  if (days === 0) return t('rel.today');
  if (days === 1) return t('rel.yesterday');
  if (days > 1 && days < 7) return tn('rel.days_ago', days);
  if (days >= 7 && days < 28) return tn('rel.weeks_ago', Math.floor(days / 7));
  return shortDate(d, MONTHS[d.getMonth()]);
}

export interface Fact {
  label: string;
  value: string;
}

export interface Person {
  id: string;
  name: string;
  facts: Fact[];
  /** The "last visit" column, if the list has one: null when it has none. */
  lastVisit: null | { label: string; text: string; never: boolean };
}

const LAST_VISIT =
  /(last|latest|previous).*(visit|seen|contact)|visit(ed)?\s*(on|date)/i;

function cellText(value: unknown): string {
  if (value === null || value === undefined || typeof value === 'object')
    return '';
  return String(value).trim();
}

/** A "days since last visit" count as words: "0" → "today", "1" → "yesterday", "5" → "5 days ago". */
export function daysAgo(label: string, value: string): string {
  if (!/days?\b/i.test(label) || !/^\d+$/.test(value.trim())) return value;
  const n = Number(value.trim());
  if (n === 0) return t('day.today');
  if (n === 1) return t('day.yesterday');
  return t('day.days_ago', { n });
}

/**
 * A case list row as a person: the first shown column is the name; a "last visit" column becomes
 * how long ago that was; the other shown columns are facts (label + value), empty ones left out.
 */
export function personFromRow(
  list: EntityList,
  entity: { id: string; data: unknown[] },
  now: Date = new Date(),
  skip: number[] = [],
): Person {
  const headers = list.headers || [];
  const columns = visibleColumns(list).filter((c) => !skip.includes(c));
  const [nameCol, ...rest] = columns;
  const name = cellText(entity.data?.[nameCol ?? 0]) || t('p.no_name');
  const facts: Fact[] = [];
  let lastVisit: Person['lastVisit'] = null;
  for (const col of rest) {
    const label = String(headers[col] ?? '').trim();
    const value = cellText(entity.data?.[col]);
    if (LAST_VISIT.test(label)) {
      const text = isDateValue(value)
        ? relativeDay(value, now)
        : daysAgo(label, value);
      lastVisit = { label, text: text || t('p.not_visited'), never: !value };
      continue;
    }
    if (!value) continue;
    facts.push({
      label,
      value: isDateValue(value) ? relativeDay(value, now) : value,
    });
  }
  return { id: entity.id, name, facts, lastVisit };
}

// ---------------------------------------------------------------------------
// Menus
// ---------------------------------------------------------------------------

/** What a menu item's words say it is, most specific first: [pattern, icon]. */
const MENU_KINDS: Array<[RegExp, string]> = [
  [
    /regist|enrol|new (family|household|mother|baby|child|person|case)|add /,
    'person_add',
  ],
  [/update|edit|change|correct/, 'edit'],
  [/learn|lesson|module|training|course|intro/, 'school'],
  [/assess|quiz|test|exam|certif/, 'assignment'],
  [/visit|follow.?up|check.?in/, 'walk'],
  [/progress|performance|dashboard|summary|stat|result/, 'trending_up'],
  [/\bqr\b|scan|barcode/, 'qr_code'],
  [/chat|bot|message|assistant|support/, 'chat'],
  [/pay|earn|money|wallet|invoice/, 'money'],
  [
    /stock|supply|supplies|inventory|commodit|sachet|deliver(y|ies) of/,
    'inventory',
  ],
  [/map|area|location|route/, 'map'],
  [/schedule|calendar|appointment|\bdue\b|\bplan/, 'event'],
  [/search|find|look ?up/, 'search'],
  [/report|survey|record|\blog\b/, 'list'],
  [/baby|child|newborn|infant|kid/, 'child'],
  [/house|famil|mother|patient|people|member|client|case|person/, 'family'],
  [/health|care|nutrition|clinic|danger/, 'favorite'],
];

/** Icons a menu item gets when its words say nothing (or another item already has its icon). */
const MENU_SPARE = [
  'star',
  'bar_chart',
  'event',
  'favorite',
  'list',
  'map',
  'assignment',
  'folder',
];

/** An icon for a menu item, from its words: a person's list, a visit, learning, a form, a folder. */
export function menuIcon(
  c: Pick<Command, 'displayText' | 'navigationState'>,
): string {
  const t = (c.displayText || '').toLowerCase();
  for (const [re, icon] of MENU_KINDS) if (re.test(t)) return icon;
  return c.navigationState === 'JUMP' ? 'assignment' : 'folder';
}

function textHash(text: string): number {
  let h = 0;
  for (let i = 0; i < text.length; i++) h = (h * 31 + text.charCodeAt(i)) >>> 0;
  return h;
}

/**
 * One icon per menu item, never the same one twice on a menu: each item's own (`menuIcon`); an
 * item whose icon another item already has gets a spare one, chosen from its words (the same
 * words always get the same icon).
 */
export function menuIcons(
  commands: Array<Pick<Command, 'displayText' | 'navigationState'>>,
): string[] {
  const used = new Set<string>();
  return commands.map((c) => {
    let icon = menuIcon(c);
    if (used.has(icon)) {
      const start = textHash(c.displayText || '') % MENU_SPARE.length;
      const spare = MENU_SPARE.map(
        (_, i) => MENU_SPARE[(start + i) % MENU_SPARE.length],
      ).find((s) => !used.has(s));
      if (spare) icon = spare;
    }
    used.add(icon);
    return icon;
  });
}

// ---------------------------------------------------------------------------
// The form
// ---------------------------------------------------------------------------

export function stepText(index: number, total: number): string {
  if (total <= 0) return '';
  return t('f.step', { n: Math.min(index + 1, total), total });
}

/** 0..100 through the form: the share of steps finished, full at the end. */
export function stepProgress(
  index: number,
  total: number,
  done: boolean,
): number {
  if (done || total <= 0) return 100;
  return Math.round((Math.min(index, total) / total) * 100);
}

/** How an answer reads back on the "check and send" screen ("" for no answer). */
export function answerText(q: FormNode): string {
  const a = q.answer;
  if (a === null || a === undefined || a === '') return '';
  const widget = widgetFor(q);
  const choices = q.choices || [];
  switch (widget) {
    case 'select':
    case 'dropdown':
    case 'combobox':
    case 'multiselect':
      return selectedOrdinals(a)
        .map((n) => choices[n - 1])
        .filter(Boolean)
        .join(', ');
    case 'geo':
      return t('f.location_recorded');
    case 'image':
      return t('f.photo_added');
    case 'signature':
    case 'audio':
    case 'video':
    case 'document':
      return t('f.added');
    default:
      return Array.isArray(a) ? a.join(' ') : String(a);
  }
}

/** Plain words for an answer Formplayer refused (the default surface's words are Android's). */
export const REQUIRED_PLAIN = t('f.required');

// ---------------------------------------------------------------------------
// Money and what a visit earns
// ---------------------------------------------------------------------------

export interface PayUnit {
  name?: string;
  amount?: number | string | null;
}

/** "NGN 1,500" (a whole amount without decimals). */
export function moneyText(amount: number | string, currency = ''): string {
  const n = Number(amount);
  if (!Number.isFinite(n)) return '';
  const text = n.toLocaleString('en-US', {
    maximumFractionDigits: Number.isInteger(n) ? 0 : 2,
  });
  return currency ? `${currency} ${text}` : text;
}

/**
 * What a delivered visit earns once approved, from the opportunity's payment units: one amount,
 * or the range when the units pay differently ("" when there are none).
 */
export function earnsText(
  units: PayUnit[] | null | undefined,
  currency = '',
): string {
  const amounts = (units || [])
    .map((u) => Number(u?.amount))
    .filter((n) => Number.isFinite(n) && n > 0);
  if (!amounts.length) return '';
  const lo = Math.min(...amounts);
  const hi = Math.max(...amounts);
  return t('p.earns', {
    amount:
      lo === hi
        ? moneyText(lo, currency)
        : `${moneyText(lo, currency)}–${moneyText(hi, '')}`,
  });
}

// ---------------------------------------------------------------------------
// After a submission
// ---------------------------------------------------------------------------

export type Verification = 'checking' | 'processed' | 'waiting' | 'unknown';

/** The celebration screen's status line, by what the progress poll found. */
export function verificationText(
  state: Verification,
  kind: 'learn' | 'deliver',
): { title: string; body: string } {
  const k = kind === 'learn' ? 'lesson' : 'visit';
  switch (state) {
    case 'processed':
      return { title: t(`v.processed.${k}`), body: t(`v.processed.${k}_body`) };
    case 'waiting':
      return { title: t('v.waiting'), body: t(`v.waiting.${k}_body`) };
    case 'unknown':
      return { title: t('v.unknown'), body: t(`v.unknown.${k}_body`) };
    default:
      return { title: t('v.checking'), body: t(`v.checking.${k}_body`) };
  }
}

// ---------------------------------------------------------------------------
// Messages
// ---------------------------------------------------------------------------

/** Questions a worker can send with one tap: ordinary text, through the same send API. */
export const QUICK_ASKS = [
  t('m.ask_paid'),
  t('m.ask_record'),
  t('m.ask_family'),
  t('m.ask_app'),
];

/** "Plumpy'Mum" in "Your Plumpy'Mum stock is running low", else "" (stock in general). */
const STOCK_LOW =
  /(?:your\s+)?([A-Z][\w'’-]*(?:\s+[A-Z][\w'’-]*){0,2})?\s*(?:stock|supply|supplies)\s+(?:is\s+|are\s+)?(?:running\s+)?(?:low|out)\b|\b(?:running\s+low|out\s+of\s+stock|low\s+stock)\b/i;

/** The question the newest "stock running low" message raises, else null. */
export function stockAsk(messages: Message[]): string | null {
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i];
    if (m.direction !== 'in' || !m.text) continue;
    const hit = STOCK_LOW.exec(m.text);
    if (!hit) continue;
    const item = (hit[1] || '').replace(/^your\s+/i, '').trim();
    return item ? t('m.stock_item', { item }) : t('m.stock');
  }
  return null;
}

/**
 * The quick-question chips: the worker's own state first (`context`, from labs — the next
 * family's visit, a payment to confirm — and what the conversation raised, e.g. stock running
 * low), then the generic questions, `max` in all, none twice. With nothing known, the generic ones.
 */
export function chipsFor(
  context: string[],
  messages: Message[] = [],
  max = 4,
): string[] {
  const out: string[] = [];
  const add = (q: string | null | undefined) => {
    const ask = (q || '').trim();
    if (ask && !out.includes(ask) && out.length < max) out.push(ask);
  };
  context.slice(0, 2).forEach(add);
  add(stockAsk(messages));
  context.slice(2).forEach(add);
  const aboutPay = out.some((q) => /arrive|owed|paid|payment/i.test(q));
  const paidAsk = QUICK_ASKS[0]; // "When will I be paid?" in Aiki's language
  for (const q of QUICK_ASKS) if (!(aboutPay && q === paidAsk)) add(q);
  return out;
}

/** The shared inbox's "Today" / "Yesterday" in Aiki's words (a date stays as it is). */
function aikiDay(label: string): string {
  if (label === 'Today') return t('rel.today');
  if (label === 'Yesterday') return t('rel.yesterday');
  return label;
}

/** A conversation in day groups ("Today", "Yesterday", a date), oldest first. */
export function groupByDay(
  messages: Message[],
  now: Date = new Date(),
): Array<{ day: string; messages: Message[] }> {
  const groups: Array<{ day: string; messages: Message[] }> = [];
  for (const m of messages) {
    const day = aikiDay(dayLabel(m.timestamp, now) || '');
    const last = groups[groups.length - 1];
    if (last && last.day === day) last.messages.push(m);
    else groups.push({ day, messages: [m] });
  }
  return groups;
}

/** An update's icon and colour by what it is about (the notification's action). */
export function updateLook(action: string): { icon: string; tone: string } {
  switch (action) {
    case 'ccc_payment':
      return { icon: 'money', tone: 'brand' };
    case 'ccc_delivery_progress':
      return { icon: 'walk', tone: 'sun' };
    case 'ccc_learn_progress':
      return { icon: 'school', tone: 'sky' };
    case 'ccc_message':
      return { icon: 'chat', tone: 'sky' };
    case 'ccc_opportunity_summary_page':
      return { icon: 'assignment', tone: 'sun' };
    default:
      return { icon: 'notifications', tone: 'plain' };
  }
}

/** A message's time in its bubble: the clock, in the phone's own style. */
export function clockText(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  return d.toLocaleTimeString(undefined, {
    hour: 'numeric',
    minute: '2-digit',
  });
}
