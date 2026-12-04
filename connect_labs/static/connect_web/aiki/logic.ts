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
  if (days === 0) return 'Today';
  if (days === 1) return 'Yesterday';
  if (days > 1 && days < 7) return `${days} days ago`;
  if (days >= 7 && days < 28) {
    const weeks = Math.floor(days / 7);
    return weeks === 1 ? '1 week ago' : `${weeks} weeks ago`;
  }
  return `${d.getDate()} ${MONTHS[d.getMonth()]} ${d.getFullYear()}`;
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
  if (n === 0) return 'today';
  if (n === 1) return 'yesterday';
  return `${n} days ago`;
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
  const name = cellText(entity.data?.[nameCol ?? 0]) || 'No name';
  const facts: Fact[] = [];
  let lastVisit: Person['lastVisit'] = null;
  for (const col of rest) {
    const label = String(headers[col] ?? '').trim();
    const value = cellText(entity.data?.[col]);
    if (LAST_VISIT.test(label)) {
      const text = isDateValue(value)
        ? relativeDay(value, now)
        : daysAgo(label, value);
      lastVisit = { label, text: text || 'Not visited yet', never: !value };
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

/** An icon for a menu item, from its words: a person's list, a visit, learning, a form, a folder. */
export function menuIcon(
  c: Pick<Command, 'displayText' | 'navigationState'>,
): string {
  const t = (c.displayText || '').toLowerCase();
  const form = c.navigationState === 'JUMP';
  if (
    /regist|enrol|new (family|household|mother|baby|child|person|case)|add /.test(
      t,
    )
  )
    return 'person_add';
  if (/learn|lesson|module|training|course|intro/.test(t)) return 'school';
  if (/assess|quiz|test|exam/.test(t)) return 'assignment';
  if (/visit|follow.?up|check.?in/.test(t)) return 'walk';
  if (/house|famil|mother|child|baby|patient|people|member|client|case/.test(t))
    return 'family';
  return form ? 'assignment' : 'folder';
}

// ---------------------------------------------------------------------------
// The form
// ---------------------------------------------------------------------------

export function stepText(index: number, total: number): string {
  if (total <= 0) return '';
  return `Step ${Math.min(index + 1, total)} of ${total}`;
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
      return 'Location recorded';
    case 'image':
      return 'Photo added';
    case 'signature':
    case 'audio':
    case 'video':
    case 'document':
      return 'Added';
    default:
      return Array.isArray(a) ? a.join(' ') : String(a);
  }
}

/** Plain words for an answer Formplayer refused (the default surface's words are Android's). */
export const REQUIRED_PLAIN = 'Please answer this before you go on.';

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
  return lo === hi
    ? `Earns ${moneyText(lo, currency)} once it is approved`
    : `Earns ${moneyText(lo, currency)}–${moneyText(hi, '')} once it is approved`;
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
  const what = kind === 'learn' ? 'lesson' : 'visit';
  switch (state) {
    case 'processed':
      return kind === 'learn'
        ? { title: 'Recorded', body: 'Connect has counted this lesson.' }
        : {
            title: 'Recorded — waiting for review',
            body: 'Connect has your visit. Someone checks it next; it shows in Visits.',
          };
    case 'waiting':
      return {
        title: 'Sent — not counted yet',
        body: `Connect can take a few minutes to count a ${what}. You don't need to send it again.`,
      };
    case 'unknown':
      return {
        title: 'Sent',
        body: `Your ${what} is saved. It shows in Visits once Connect has it.`,
      };
    default:
      return {
        title: 'Sent — checking with Connect',
        body: `Your ${what} is saved. Checking that Connect has it…`,
      };
  }
}

// ---------------------------------------------------------------------------
// Messages
// ---------------------------------------------------------------------------

/** Questions a worker can send with one tap: ordinary text, through the same send API. */
export const QUICK_ASKS = [
  'When will I be paid?',
  'How do I record a visit?',
  'I need help with a family',
  'The app is not working',
];

/** A conversation in day groups ("Today", "Yesterday", a date), oldest first. */
export function groupByDay(
  messages: Message[],
  now: Date = new Date(),
): Array<{ day: string; messages: Message[] }> {
  const groups: Array<{ day: string; messages: Message[] }> = [];
  for (const m of messages) {
    const day = dayLabel(m.timestamp, now) || '';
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
