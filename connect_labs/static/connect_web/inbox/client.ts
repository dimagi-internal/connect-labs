/**
 * The Inbox's client for labs' messaging API (connect_web/inbox.py). It only talks to labs: labs
 * holds the worker's PersonalID token and every channel key, and decrypts/encrypts server-side.
 */
import { ApiError, readResponse } from '../api';

/**
 * Labs' routes, fixed here rather than read from the page, so no page text ever reaches an
 * `href`, a `src` or a fetch. They must match `connect_web:inbox` / `api_messages` — test_messaging.py
 * pins them.
 */
export const INBOX_ROUTE = '/connect-web/inbox/';
export const MESSAGES_API = '/connect-web/api/messages/';
export const NOTIFICATIONS_API = `${MESSAGES_API}notifications/`;
/** The Aiki assistant's quick questions from the worker's state (connect_web/api.py AikiAsksView). */
export const AIKI_ASKS_API = '/connect-web/api/aiki/asks/';

export interface InboxConfig {
  csrfToken: string;
  view: 'list' | 'channel';
  tab?: 'messages' | 'activity';
  channelId?: string;
}

export interface Unread {
  messages: number;
  notifications: number;
}

export interface ChannelSummary {
  channel_id: string;
  name: string;
  consent: boolean;
  readable: boolean;
  key_problem: string | null;
  unread: number;
  last_message: {
    preview: string;
    timestamp: string;
    direction: 'in' | 'out';
    /** What the last message was: a card shows a card icon in the list. */
    kind?: 'text' | 'attachment' | 'card';
  } | null;
}

export interface Attachment {
  id: string;
  name: string;
  type: string;
  size: number;
}

export interface Message {
  message_id: string;
  direction: 'in' | 'out';
  text: string | null;
  unreadable: boolean;
  timestamp: string;
  status: 'received' | 'sending' | 'sent' | 'failed';
  error: string;
  expired: boolean;
  /** connect-id's message format ("card-html", "attachment", or "" for plain text). */
  format?: string;
  /** A card's page: its `index.html` attachment, shown inline in a sandboxed frame. */
  card?: { attachment_id: string } | null;
  attachments: Attachment[];
}

export interface Notification {
  notification_id: string;
  title: string;
  body: string;
  timestamp: string;
  unread: boolean;
  action: string;
  link: string | null;
}

export interface PollResult {
  unread: Unread;
  channels: ChannelSummary[];
  sync_error?: string;
  syncing?: boolean;
}

export interface ConversationResult {
  channel: ChannelSummary;
  messages: Message[];
  unread: Unread;
  sync_error?: string;
  syncing?: boolean;
}

type Fetch = typeof fetch;

export const REQUEST_TIMEOUT_MS = 30_000;

export function channelPath(channelId: string): string {
  return `${MESSAGES_API}${encodeURIComponent(channelId)}/`;
}

export function inboxChannelUrl(channelId: string): string {
  return `${INBOX_ROUTE}${encodeURIComponent(channelId)}/`;
}

export function attachmentUrl(
  channelId: string,
  messageId: string,
  attachmentId: string,
): string {
  return `${channelPath(channelId)}${encodeURIComponent(messageId)}/attachments/${encodeURIComponent(attachmentId)}/`;
}

export class InboxClient {
  constructor(
    private config: Pick<InboxConfig, 'csrfToken'>,
    private fetchImpl: Fetch = (input, init) => fetch(input, init),
  ) {}

  private async call(url: string, init: RequestInit = {}): Promise<any> {
    const controller =
      typeof AbortController === 'undefined' ? null : new AbortController();
    const timer = controller
      ? setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS)
      : null;
    let response: Response;
    try {
      response = await this.fetchImpl(url, {
        credentials: 'same-origin',
        ...init,
        ...(controller ? { signal: controller.signal } : {}),
        headers: {
          Accept: 'application/json',
          'X-CSRFToken': this.config.csrfToken,
          ...(init.body ? { 'Content-Type': 'application/json' } : {}),
        },
      });
    } catch {
      throw new ApiError(
        "Couldn't reach labs. Check your connection and try again.",
        'NETWORK',
        0,
        true,
      );
    } finally {
      if (timer) clearTimeout(timer);
    }
    return readResponse(response);
  }

  poll(): Promise<PollResult> {
    return this.call(MESSAGES_API);
  }

  /** Questions from the worker's state, for Aiki's chips (empty when nothing stands out). */
  async asks(): Promise<string[]> {
    const r = await this.call(AIKI_ASKS_API);
    return Array.isArray(r?.asks)
      ? r.asks.filter((q: unknown) => typeof q === 'string' && q.trim())
      : [];
  }

  notifications(): Promise<{ notifications: Notification[]; unread: Unread }> {
    return this.call(NOTIFICATIONS_API);
  }

  conversation(
    channelId: string,
    awaitingReply = false,
  ): Promise<ConversationResult> {
    return this.call(
      channelPath(channelId) + (awaitingReply ? '?awaiting=1' : ''),
    );
  }

  send(
    channelId: string,
    text: string,
    messageId: string,
  ): Promise<{ message: Message }> {
    return this.call(`${channelPath(channelId)}send/`, {
      method: 'POST',
      body: JSON.stringify({ text, message_id: messageId }),
    });
  }

  consent(
    channelId: string,
    consent: boolean,
  ): Promise<{ channel: ChannelSummary }> {
    return this.call(`${channelPath(channelId)}consent/`, {
      method: 'POST',
      body: JSON.stringify({ consent }),
    });
  }
}
