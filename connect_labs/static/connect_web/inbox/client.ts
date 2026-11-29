/**
 * The Inbox's client for labs' messaging API (connect_web/inbox.py). It only talks to labs: labs
 * holds the worker's PersonalID token and every channel key, and decrypts/encrypts server-side.
 */
import { ApiError, readResponse } from '../api';

export interface InboxConfig {
  csrfToken: string;
  apiBase: string;
  notificationsUrl: string;
  inboxUrl: string;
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
}

export interface ConversationResult {
  channel: ChannelSummary;
  messages: Message[];
  unread: Unread;
  sync_error?: string;
}

type Fetch = typeof fetch;

export const REQUEST_TIMEOUT_MS = 30_000;

export function channelPath(base: string, channelId: string): string {
  return `${base}${encodeURIComponent(channelId)}/`;
}

export function attachmentUrl(
  base: string,
  channelId: string,
  messageId: string,
  attachmentId: string,
): string {
  return `${channelPath(base, channelId)}${encodeURIComponent(messageId)}/attachments/${encodeURIComponent(attachmentId)}/`;
}

export class InboxClient {
  constructor(
    private config: Pick<
      InboxConfig,
      'csrfToken' | 'apiBase' | 'notificationsUrl'
    >,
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
    return this.call(this.config.apiBase);
  }

  notifications(): Promise<{ notifications: Notification[]; unread: Unread }> {
    return this.call(this.config.notificationsUrl);
  }

  conversation(channelId: string): Promise<ConversationResult> {
    return this.call(channelPath(this.config.apiBase, channelId));
  }

  send(
    channelId: string,
    text: string,
    messageId: string,
  ): Promise<{ message: Message }> {
    return this.call(`${channelPath(this.config.apiBase, channelId)}send/`, {
      method: 'POST',
      body: JSON.stringify({ text, message_id: messageId }),
    });
  }

  consent(
    channelId: string,
    consent: boolean,
  ): Promise<{ channel: ChannelSummary }> {
    return this.call(`${channelPath(this.config.apiBase, channelId)}consent/`, {
      method: 'POST',
      body: JSON.stringify({ consent }),
    });
  }
}
