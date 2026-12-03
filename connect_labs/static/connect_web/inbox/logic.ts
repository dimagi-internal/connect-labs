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

/** The smallest and largest height a card frame takes, in CSS pixels. */
export const CARD_MIN_HEIGHT = 48;
export const CARD_MAX_HEIGHT = 1600;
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
