/** The Inbox's pure logic: badge text, times, and merging what the worker is sending. */
import type { Attachment, Message, Unread } from './client';

export function totalUnread(unread: Unread | null | undefined): number {
  if (!unread) return 0;
  return (unread.messages || 0) + (unread.notifications || 0);
}

export function badgeText(count: number): string {
  if (count <= 0) return '';
  return count > 99 ? '99+' : String(count);
}

/** "9:05" today, "Mon 9:05" this week, else "3 Nov" (the clock in the locale's own style). */
export function shortTime(iso: string, now: Date = new Date()): string {
  const when = new Date(iso);
  if (Number.isNaN(when.getTime())) return '';
  const hm = when.toLocaleTimeString(undefined, {
    hour: 'numeric',
    minute: '2-digit',
  });
  const sameDay = when.toDateString() === now.toDateString();
  if (sameDay) return hm;
  const ageDays = (now.getTime() - when.getTime()) / 86_400_000;
  if (ageDays < 6 && ageDays >= 0)
    return `${when.toLocaleDateString(undefined, { weekday: 'short' })} ${hm}`;
  return when.toLocaleDateString(undefined, { day: 'numeric', month: 'short' });
}

/** A day heading for a conversation: "Today", "Yesterday", or the date. */
export function dayLabel(iso: string, now: Date = new Date()): string {
  const when = new Date(iso);
  if (Number.isNaN(when.getTime())) return '';
  if (when.toDateString() === now.toDateString()) return 'Today';
  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);
  if (when.toDateString() === yesterday.toDateString()) return 'Yesterday';
  return when.toLocaleDateString(undefined, {
    weekday: 'short',
    day: 'numeric',
    month: 'short',
  });
}

/**
 * The conversation to show: the server's messages, plus what this tab is sending or failed to
 * send that the server doesn't have yet (matched by message id), in time order.
 */
export function mergeOutbox(server: Message[], local: Message[]): Message[] {
  const known = new Set(server.map((m) => m.message_id));
  const pending = local.filter((m) => !known.has(m.message_id));
  return [...server, ...pending].sort((a, b) =>
    a.timestamp < b.timestamp ? -1 : a.timestamp > b.timestamp ? 1 : 0,
  );
}

export function newMessageId(): string {
  const c: any = (globalThis as any).crypto;
  if (c && typeof c.randomUUID === 'function') return c.randomUUID();
  // Old browsers: an RFC 4122 v4 uuid from Math.random (labs only needs it unique per send).
  return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, (ch) => {
    const r = (Math.random() * 16) | 0;
    return (ch === 'x' ? r : (r & 0x3) | 0x8).toString(16);
  });
}

export function optimistic(
  id: string,
  text: string,
  now = new Date(),
): Message {
  return {
    message_id: id,
    direction: 'out',
    text,
    unreadable: false,
    timestamp: now.toISOString(),
    status: 'sending',
    error: '',
    expired: false,
    format: '',
    card: null,
    attachments: [],
  };
}

export type AttachmentKind = 'image' | 'audio' | 'video' | 'file';

export function attachmentKind(type: string): AttachmentKind {
  const t = (type || '').toLowerCase();
  if (/^image\/(png|jpeg|gif|webp)$/.test(t)) return 'image';
  if (t.startsWith('audio/')) return 'audio';
  if (t.startsWith('video/')) return 'video';
  return 'file';
}

export function sizeLabel(bytes: number): string {
  if (!bytes) return '';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1048576) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / 1048576).toFixed(1)} MB`;
}

/** The attachments to list under a message: everything but a card's own page. */
export function listedAttachments(msg: Message): Attachment[] {
  const cardId = msg.card ? msg.card.attachment_id : '';
  return (msg.attachments || []).filter((a) => a.id !== cardId);
}

/**
 * The smallest and largest height a card's page may report, in CSS pixels (= dp):
 * ConnectMessageCardSizer.kt MIN_HEIGHT_DP / MAX_REPORTED_HEIGHT_DP (commcare-android master,
 * dimagi/commcare-android#4045).
 */
export const CARD_MIN_HEIGHT = 48;
export const CARD_MAX_HEIGHT = 4000;
/** A card in the chat is at most this share of the window tall (MAX_HEIGHT_FRACTION_OF_WINDOW). */
export const CARD_MAX_HEIGHT_FRACTION = 0.6;
/** ...and at most this wide (MAX_WIDTH_DP, for tablets). */
export const CARD_MAX_WIDTH = 480;
/** A card's height before it reports one. */
export const CARD_INITIAL_HEIGHT = 180;

/**
 * The height a card frame reported (`inbox.py` CARD_HEIGHT_SCRIPT posts
 * `{type: 'cw-card-height', height}`), clamped; null for any other message.
 */
export function cardHeight(data: unknown): number | null {
  if (!data || typeof data !== 'object') return null;
  const d = data as { type?: unknown; height?: unknown };
  if (d.type !== 'cw-card-height') return null;
  const h = Number(d.height);
  if (!Number.isFinite(h) || h <= 0) return null;
  return Math.min(CARD_MAX_HEIGHT, Math.max(CARD_MIN_HEIGHT, Math.ceil(h)));
}

/**
 * A card's height in the chat (ConnectMessageCardSizer.inlineHeightPx): its page's height, cut off
 * at 60% of the window. A card cut off gets the fade and the "Open" chip (view_connect_message_card.xml).
 */
export function cardInline(
  contentHeight: number,
  windowHeight: number,
): { height: number; cutOff: boolean } {
  const cap = Math.max(1, Math.floor(windowHeight * CARD_MAX_HEIGHT_FRACTION));
  return {
    height: Math.min(contentHeight, cap),
    cutOff: contentHeight > cap,
  };
}

const MONTHS_SHORT = [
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

/**
 * The full-screen card viewer's title (ConnectMessageCardViewerFragment: DateUtils.formatDateTime
 * with FORMAT_SHOW_DATE | FORMAT_SHOW_TIME | FORMAT_ABBREV_MONTH, en-US): "Nov 28, 10:01 AM", with
 * the year when it isn't this year ("Nov 28, 2025, 10:01 AM").
 */
export function cardViewerTitle(iso: string, now: Date = new Date()): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  const h = d.getHours() % 12 || 12;
  const time = `${h}:${pad2(d.getMinutes())} ${d.getHours() < 12 ? 'AM' : 'PM'}`;
  const year =
    d.getFullYear() === now.getFullYear() ? '' : `, ${d.getFullYear()}`;
  return `${MONTHS_SHORT[d.getMonth()]} ${d.getDate()}${year}, ${time}`;
}

/** Whether a page scrolled to `scrollY` shows its end, within `slack` pixels. */
export function nearBottom(
  scrollHeight: number,
  scrollY: number,
  viewportHeight: number,
  slack = 120,
): boolean {
  return scrollHeight - (scrollY + viewportHeight) <= slack;
}

/** Scroll the page to its very end, below the sticky composer. */
export function scrollToEnd(): void {
  window.scrollTo({ top: document.documentElement.scrollHeight });
}

/** How soon to poll again after one answered, sooner than the usual pace: `null` to keep the pace. */
export const FOLLOW_UP_MS = 1_500;
export const AWAIT_REPLY_MS = 90_000;

export function followUpMs(opts: {
  syncing?: boolean;
  sentAt?: number | null;
  replied?: boolean;
  now?: number;
}): number | null {
  if (opts.syncing) return FOLLOW_UP_MS;
  const now = opts.now ?? Date.now();
  if (opts.sentAt && !opts.replied && now - opts.sentAt < AWAIT_REPLY_MS)
    return FOLLOW_UP_MS;
  return null;
}

// ---------------------------------------------------------------------------
// The Android app's own formats (CommCare 2.65)
// ---------------------------------------------------------------------------

const pad2 = (n: number) => String(n).padStart(2, '0');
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

/**
 * A message's time in its bubble: "28/11/26 10:00" — `DateUtils.formatDateTime(...,
 * FORMAT_HUMAN_READABLE_SHORT)` (ConnectMessageAdapter.bind: dd/MM/yy HH:mm).
 */
export function messageTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  return `${pad2(d.getDate())}/${pad2(d.getMonth() + 1)}/${pad2(d.getFullYear() % 100)} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}

/**
 * A channel's last-message time in the channel list (ChannelAdapter.bind): "HH:mm" today, else
 * "dd MMM, yyyy" (Locale.ENGLISH), e.g. "28 Nov, 2026".
 */
export function channelTime(iso: string, now: Date = new Date()): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  if (d.toDateString() === now.toDateString())
    return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
  return `${pad2(d.getDate())} ${MONTHS[d.getMonth()]}, ${d.getFullYear()}`;
}

/**
 * A channel's preview line (ConnectMessagingDatabaseHelper.getMessagingChannels): the first line
 * of the last message, cut to 25 characters ("…22 chars" + "...").
 */
export function channelPreview(text: string): string {
  const first = (text || '').split('\n')[0];
  return first.length > 25 ? `${first.substring(0, 22)}...` : first;
}

/**
 * A notification's time (ConnectDateUtils.formatNotificationTime): "Just now", "5 minutes ago",
 * "3 hours ago", "Yesterday 9:00 AM", a full date and time within a week, else a medium one.
 */
export function notificationTime(iso: string, now: Date = new Date()): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  const diff = now.getTime() - d.getTime();
  const minutes = Math.floor(diff / 60_000);
  const hours = Math.floor(diff / 3_600_000);
  const days = Math.floor(diff / 86_400_000);
  if (minutes < 1) return 'Just now';
  if (minutes < 60) return `${minutes} minutes ago`;
  if (hours < 24) return `${hours} hours ago`;
  const time = d.toLocaleTimeString(undefined, {
    hour: 'numeric',
    minute: '2-digit',
  });
  if (days < 2) return `Yesterday ${time}`;
  return new Intl.DateTimeFormat(undefined, {
    dateStyle: days <= 7 ? 'full' : 'medium',
    timeStyle: 'short',
  }).format(d);
}

/** A notification's icon by its action (PushNotificationAdapter.onBindViewHolder). */
export function notificationIcon(action: string): string | null {
  switch (action) {
    case 'ccc_payment':
      return 'ic_dollar_payment_pn';
    case 'ccc_message':
      return 'ic_chat_bubble_outline';
    case 'ccc_opportunity_summary_page':
      return 'ic_connect_new_opportunity';
    case 'ccc_learn_progress':
      return 'ic_connect_learning';
    case 'ccc_delivery_progress':
      return 'ic_connect_delivery';
    default:
      return null;
  }
}
