/**
 * Aiki's Messages (the Inbox page under the Aiki surface, chosen in static/js/connect-web-inbox.tsx
 * by `config.surface`): "Chats" — the worker's channels — and "Updates" — notifications
 * (`?tab=activity`); a conversation as a chat, with cards inline at full width (the default
 * surface's own sandboxed `CardFrame`), quick-ask chips that send ordinary text, and the same
 * turn-off / turn-on (consent) flow as the Android app's Unsubscribe / Resubscribe.
 *
 * Same API and the same rules as the default surface: labs' messaging client (inbox/client.ts),
 * its logic (inbox/logic.ts) and its polling (inbox/poller.ts). Presentation only; styles:
 * static/connect_web/aiki/messages.css (`akm-`).
 */
import React, {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';

import { ApiError } from '../api';
import { setBadge } from '../inbox/badge';
import {
  attachmentUrl,
  INBOX_ROUTE,
  inboxChannelUrl,
  InboxClient,
} from '../inbox/client';
import type {
  ChannelSummary,
  InboxConfig,
  Message,
  Notification,
  Unread,
} from '../inbox/client';
import { CardFrame } from '../inbox/Inbox';
import {
  attachmentKind,
  followUpMs,
  listedAttachments,
  mergeOutbox,
  nearBottom,
  newMessageId,
  optimistic,
  scrollToEnd,
  shortTime,
  sizeLabel,
  totalUnread,
} from '../inbox/logic';
import {
  CONVERSATION_INTERVAL_MS,
  POLL_INTERVAL_MS,
  Poller,
} from '../inbox/poller';
import { markdownToHtml } from '../text';
import { AkDialog } from './AikiForm';
import { AkIcon } from './icons';
import {
  avatarTone,
  chipsFor,
  clockText,
  groupByDay,
  initials,
  updateLook,
} from './logic';

function problem(e: unknown): string {
  return e instanceof ApiError
    ? e.message
    : 'Something went wrong. Please try again.';
}

function useBadge(unread: Unread | null) {
  useEffect(() => {
    if (!unread) return;
    const el = document.querySelector<HTMLElement>('[data-cw-inbox-badge]');
    if (el) setBadge(el, totalUnread(unread));
  }, [unread]);
}

function usePoller(task: () => Promise<unknown>, intervalMs: number) {
  const ref = useRef(task);
  ref.current = task;
  const poller = useMemo(
    () => new Poller(() => ref.current(), intervalMs),
    [intervalMs],
  );
  useEffect(() => {
    poller.start();
    return () => poller.stop();
  }, [poller]);
  return poller;
}

function useFollowUp() {
  const timer = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  return timer;
}

function Avatar({ name, off = false }: { name: string; off?: boolean }) {
  return (
    <span
      className={`akm-avatar akp-tone-${avatarTone(name)}${off ? ' akm-avatar--off' : ''}`}
      aria-hidden="true"
    >
      {initials(name)}
    </span>
  );
}

function Alert({ text, onRetry }: { text: string; onRetry?: () => void }) {
  return (
    <div className="akm-alert" role="status" data-testid="cw-inbox-error">
      <AkIcon name="error" size={22} />
      <p>{text}</p>
      {onRetry && (
        <button type="button" onClick={onRetry} className="akm-alert__retry">
          Try again
        </button>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// The list: Chats and Updates
// ---------------------------------------------------------------------------

function Tabs({
  tab,
  unread,
}: {
  tab: 'messages' | 'activity';
  unread: Unread | null;
}) {
  const count = (n: number | undefined) =>
    n ? <span className="akm-tabs__count">{n > 99 ? '99+' : n}</span> : null;
  return (
    <nav className="akm-tabs" aria-label="Messages">
      <a
        href={INBOX_ROUTE}
        className="akm-tabs__tab"
        aria-current={tab === 'messages' ? 'page' : undefined}
        data-testid="akm-tab-chats"
      >
        <AkIcon name="chat" size={22} />
        Chats
        {count(unread?.messages)}
      </a>
      <a
        href={`${INBOX_ROUTE}?tab=activity`}
        className="akm-tabs__tab"
        aria-current={tab === 'activity' ? 'page' : undefined}
        data-testid="akm-tab-updates"
      >
        <AkIcon name="notifications" size={22} />
        Updates
        {count(unread?.notifications)}
      </a>
    </nav>
  );
}

function ListTop({
  onRefresh,
  busy,
}: {
  onRefresh: () => void;
  busy: boolean;
}) {
  return (
    <header className="ak-top akm-top">
      <h1 className="ak-top__title akm-top__h">Messages</h1>
      <button
        type="button"
        className="ak-iconbtn"
        aria-label="Check for new messages"
        disabled={busy}
        onClick={onRefresh}
      >
        <AkIcon name="sync" size={26} />
      </button>
    </header>
  );
}

function ChannelCard({ channel }: { channel: ChannelSummary }) {
  const last = channel.last_message;
  const on = channel.consent;
  const preview = last
    ? last.kind === 'card'
      ? 'Sent you a card'
      : last.kind === 'attachment'
        ? 'Sent a file'
        : (last.preview || '').split('\n')[0]
    : 'No messages yet';
  return (
    <li>
      <a
        href={inboxChannelUrl(channel.channel_id)}
        className={`akm-channel${on ? '' : ' akm-channel--off'}${channel.unread > 0 && on ? ' akm-channel--unread' : ''}`}
        data-testid="cw-channel"
      >
        <Avatar name={channel.name} off={!on} />
        <span className="akm-channel__main">
          <span className="akm-channel__name">{channel.name}</span>
          {on ? (
            <span className="akm-channel__preview">
              {last?.direction === 'out' && (
                <span className="akm-channel__you">You: </span>
              )}
              {preview}
            </span>
          ) : (
            <span className="ak-chip ak-chip--wait akm-channel__off">
              Messages turned off
            </span>
          )}
        </span>
        <span className="akm-channel__end">
          {on && last && (
            <span className="akm-channel__time">
              {shortTime(last.timestamp)}
            </span>
          )}
          {on && channel.unread > 0 && (
            <span
              className="akm-channel__unread"
              aria-label={`${channel.unread} unread`}
            >
              {channel.unread}
            </span>
          )}
        </span>
      </a>
    </li>
  );
}

function Chats({ client }: { client: InboxClient }) {
  const [channels, setChannels] = useState<ChannelSummary[] | null>(null);
  const [unread, setUnread] = useState<Unread | null>(null);
  const [error, setError] = useState('');
  useBadge(unread);
  const followUp = useFollowUp();
  const poller = usePoller(async () => {
    try {
      const result = await client.poll();
      setChannels(result.channels);
      setUnread(result.unread);
      setError(result.sync_error || '');
      const soon = followUpMs({ syncing: result.syncing });
      window.clearTimeout(followUp.current);
      if (soon !== null)
        followUp.current = window.setTimeout(() => poller.now(), soon);
    } catch (e) {
      setError(problem(e));
      throw e;
    }
  }, POLL_INTERVAL_MS);
  // Subscribed channels first, then those turned off (as the app orders them).
  const ordered = useMemo(
    () =>
      channels
        ? [
            ...channels.filter((c) => c.consent),
            ...channels.filter((c) => !c.consent),
          ]
        : null,
    [channels],
  );
  const helper = ordered?.find((c) => c.consent && c.readable) || null;
  return (
    <div className="akm akm-list" data-config-view="list">
      <ListTop onRefresh={() => poller.now()} busy={false} />
      <Tabs tab="messages" unread={unread} />
      {error && <Alert text={error} onRetry={() => poller.now()} />}
      {ordered === null ? (
        <div className="akm-skeleton" aria-busy="true">
          <span />
          <span />
        </div>
      ) : ordered.length ? (
        <>
          <ul className="akm-channels">
            {ordered.map((c) => (
              <ChannelCard key={c.channel_id} channel={c} />
            ))}
          </ul>
          {helper && (
            <a
              href={inboxChannelUrl(helper.channel_id)}
              className="ak-card akm-help"
            >
              <span className="akm-help__icon" aria-hidden="true">
                <AkIcon name="help" size={28} />
              </span>
              <span className="ak-grow">
                <span className="akm-help__title">
                  Need help with your work?
                </span>
                <span className="akm-help__body">
                  Ask {helper.name}. They answer here.
                </span>
              </span>
              <AkIcon name="arrow_forward" size={24} />
            </a>
          )}
        </>
      ) : (
        <div className="akm-empty">
          <AkIcon name="chat" size={48} />
          <p className="akm-empty__title">No conversations yet</p>
          <p>When your program adds you to a conversation, it shows here.</p>
        </div>
      )}
    </div>
  );
}

function UpdateRow({ n }: { n: Notification }) {
  const look = updateLook(n.action);
  const href = n.link || (n.action === 'ccc_message' ? INBOX_ROUTE : null);
  const inner = (
    <>
      <span
        className={`akm-update__icon akm-tone--${look.tone}`}
        aria-hidden="true"
      >
        <AkIcon name={look.icon} size={26} />
      </span>
      <span className="akm-update__main">
        {n.title && <span className="akm-update__title">{n.title}</span>}
        {n.body && n.body !== n.title && (
          <span className="akm-update__body">{n.body}</span>
        )}
        <span className="akm-update__time">{shortTime(n.timestamp)}</span>
      </span>
      {n.unread && <span className="akm-update__dot" aria-label="New" />}
    </>
  );
  const cls = `akm-update${n.unread ? ' akm-update--unread' : ''}`;
  return (
    <li>
      {href ? (
        <a href={href} className={cls}>
          {inner}
        </a>
      ) : (
        <div className={cls}>{inner}</div>
      )}
    </li>
  );
}

function Updates({ client }: { client: InboxClient }) {
  const [items, setItems] = useState<Notification[] | null>(null);
  const [unread, setUnread] = useState<Unread | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  useBadge(unread);
  const load = useCallback(async () => {
    setLoading(true);
    try {
      const result = await client.notifications();
      setItems(result.notifications);
      setUnread(result.unread);
      setError('');
    } catch (e) {
      setError(problem(e));
    } finally {
      setLoading(false);
    }
  }, [client]);
  useEffect(() => {
    void load();
  }, [load]);
  const fresh = (items || []).filter((n) => n.unread);
  const earlier = (items || []).filter((n) => !n.unread);
  return (
    <div className="akm akm-list" data-config-view="list">
      <ListTop onRefresh={() => void load()} busy={loading} />
      <Tabs tab="activity" unread={unread} />
      {error && <Alert text={error} onRetry={() => void load()} />}
      {items === null ? (
        <div className="akm-skeleton" aria-busy="true">
          <span />
          <span />
        </div>
      ) : items.length ? (
        <div data-testid="cw-activity">
          {fresh.length > 0 && (
            <>
              <h2 className="akm-h2">New</h2>
              <ul className="akm-updates">
                {fresh.map((n) => (
                  <UpdateRow key={n.notification_id} n={n} />
                ))}
              </ul>
            </>
          )}
          {earlier.length > 0 && (
            <>
              <h2 className="akm-h2">Earlier</h2>
              <ul className="akm-updates">
                {earlier.map((n) => (
                  <UpdateRow key={n.notification_id} n={n} />
                ))}
              </ul>
            </>
          )}
        </div>
      ) : (
        <div className="akm-empty">
          <AkIcon name="notifications" size={48} />
          <p className="akm-empty__title">No updates yet</p>
          <p>News about your visits, payments and learning shows here.</p>
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// A conversation
// ---------------------------------------------------------------------------

function Attachments({ channelId, msg }: { channelId: string; msg: Message }) {
  const listed = listedAttachments(msg);
  if (!listed.length) return null;
  if (msg.expired) return <p className="akm-note">No longer available</p>;
  return (
    <>
      {listed.map((a) => {
        const url = attachmentUrl(channelId, msg.message_id, a.id);
        const kind = attachmentKind(a.type);
        if (kind === 'image')
          return (
            <a
              key={a.id}
              href={url}
              target="_blank"
              rel="noopener noreferrer"
              className="akm-att"
            >
              <img
                src={url}
                alt={a.name}
                loading="lazy"
                className="akm-att__img"
              />
            </a>
          );
        if (kind === 'audio')
          return (
            <audio
              key={a.id}
              controls
              preload="none"
              src={url}
              className="akm-att akm-att__media"
            />
          );
        if (kind === 'video')
          return (
            <video
              key={a.id}
              controls
              preload="none"
              src={url}
              className="akm-att akm-att__media"
            />
          );
        return (
          <a
            key={a.id}
            href={url}
            download={a.name}
            className="akm-att akm-att__file"
          >
            <AkIcon name="assignment" size={24} />
            <span className="ak-grow">
              <span className="akm-att__name">{a.name}</span>
              <span className="akm-att__size">{sizeLabel(a.size)}</span>
            </span>
          </a>
        );
      })}
    </>
  );
}

function ChatMessage({
  channelId,
  msg,
  onRetry,
}: {
  channelId: string;
  msg: Message;
  onRetry: (m: Message) => void;
}) {
  const mine = msg.direction === 'out';
  const card = !msg.unreadable && msg.card ? msg.card : null;
  const listed = msg.unreadable ? [] : listedAttachments(msg);
  const text = msg.unreadable ? null : msg.text;
  const rich = !mine && (!!card || listed.length > 0);
  return (
    <li
      className={`akm-msg ${mine ? 'akm-msg--out' : 'akm-msg--in'}${rich ? ' akm-msg--rich' : ''}`}
      data-testid={mine ? 'cw-msg-out' : 'cw-msg-in'}
    >
      <div className="akm-msg__bubble">
        {rich && (
          <div className="akm-msg__atts">
            {card &&
              (msg.expired ? (
                <p className="akm-note">This card is no longer available</p>
              ) : (
                <CardFrame
                  url={attachmentUrl(
                    channelId,
                    msg.message_id,
                    card.attachment_id,
                  )}
                />
              ))}
            <Attachments channelId={channelId} msg={msg} />
          </div>
        )}
        {msg.unreadable ? (
          <p className="akm-msg__text akm-note">
            This message couldn&apos;t be opened.
          </p>
        ) : mine ? (
          <p className="akm-msg__text">{text}</p>
        ) : text ? (
          <div
            className="akm-msg__text cw-md"
            dangerouslySetInnerHTML={{ __html: markdownToHtml(text) }}
          />
        ) : null}
        {mine && listed.length > 0 && (
          <Attachments channelId={channelId} msg={msg} />
        )}
      </div>
      <p className="akm-msg__meta">
        <span>{clockText(msg.timestamp)}</span>
        {mine && msg.status === 'sending' && <span>· Sending…</span>}
        {mine && msg.status === 'sent' && (
          <span className="akm-msg__sent">
            · Sent <AkIcon name="check" size={14} />
          </span>
        )}
      </p>
      {mine && msg.status === 'failed' && (
        <p className="akm-msg__failed" role="alert">
          <AkIcon name="error" size={18} />
          Not sent{msg.error ? `: ${msg.error}` : ''}.
          <button type="button" onClick={() => onRetry(msg)}>
            Try again
          </button>
        </p>
      )}
    </li>
  );
}

/** Turn a channel's messages off or back on (the app's Unsubscribe / Resubscribe dialog). */
function ConsentDialog({
  name,
  turnOn,
  busy,
  onCancel,
  onConfirm,
}: {
  name: string;
  turnOn: boolean;
  busy: boolean;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  return (
    <AkDialog
      title={
        turnOn
          ? `Turn on messages from ${name}?`
          : `Turn off messages from ${name}?`
      }
      icon={turnOn ? 'notifications' : 'close'}
      onCancel={onCancel}
      testId="cw-consent-dialog"
    >
      <p className="akp-dialog__body">
        {turnOn
          ? `You will get messages from ${name} again, and can write to them.`
          : 'You will no longer get messages from this program, and can’t write to them until you turn messages back on.'}
      </p>
      <div className="akp-dialog__buttons">
        <button
          type="button"
          className={`ak-btn ak-btn--block${turnOn ? '' : ' akp-btn--danger-fill'}`}
          disabled={busy}
          onClick={onConfirm}
          data-testid="cw-consent-confirm"
        >
          {turnOn ? 'Turn on messages' : 'Turn off messages'}
        </button>
        <button
          type="button"
          className="ak-btn ak-btn--ghost ak-btn--block"
          onClick={onCancel}
        >
          Cancel
        </button>
      </div>
    </AkDialog>
  );
}

function ChannelMenu({
  consented,
  disabled,
  onPick,
}: {
  consented: boolean;
  disabled: boolean;
  onPick: () => void;
}) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (!open) return undefined;
    const onPointer = (e: PointerEvent) => {
      if (root.current && !root.current.contains(e.target as Node))
        setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false);
    };
    document.addEventListener('pointerdown', onPointer);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('pointerdown', onPointer);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);
  return (
    <div ref={root} className="akm-menu">
      <button
        type="button"
        className="ak-iconbtn"
        aria-label="More options"
        aria-haspopup="menu"
        aria-expanded={open}
        disabled={disabled}
        onClick={() => setOpen((o) => !o)}
      >
        <AkIcon name="more_vert" size={26} />
      </button>
      {open && (
        <div role="menu" className="akm-menu__popup">
          <button
            type="button"
            role="menuitem"
            onClick={() => {
              setOpen(false);
              onPick();
            }}
          >
            <AkIcon name={consented ? 'close' : 'notifications'} size={22} />
            {consented ? 'Turn off messages' : 'Turn messages back on'}
          </button>
        </div>
      )}
    </div>
  );
}

function Conversation({
  config,
  client,
}: {
  config: InboxConfig;
  client: InboxClient;
}) {
  const channelId = config.channelId || '';
  const [channel, setChannel] = useState<ChannelSummary | null>(null);
  const [messages, setMessages] = useState<Message[] | null>(null);
  const [outbox, setOutbox] = useState<Message[]>([]);
  const [unread, setUnread] = useState<Unread | null>(null);
  const [error, setError] = useState('');
  const [gone, setGone] = useState(false);
  const [text, setText] = useState('');
  const [busyConsent, setBusyConsent] = useState(false);
  const [dialog, setDialog] = useState(false);
  // The worker's own questions (labs reads them after the page has drawn); generic until then.
  const [context, setContext] = useState<string[]>([]);
  useEffect(() => {
    let live = true;
    client.asks().then(
      (asks) => live && setContext(asks),
      () => undefined,
    );
    return () => {
      live = false;
    };
  }, [client]);
  const lastCount = useRef(0);
  const sentAt = useRef<number | null>(null);
  useBadge(unread);

  const followUp = useFollowUp();
  const poller = usePoller(async () => {
    try {
      const result = await client.conversation(
        channelId,
        sentAt.current !== null,
      );
      setChannel(result.channel);
      setMessages(result.messages);
      setUnread(result.unread);
      setError(result.sync_error || '');
      const since = sentAt.current;
      const replied =
        since !== null &&
        result.messages.some(
          (m) => m.direction === 'in' && Date.parse(m.timestamp) > since,
        );
      if (replied) sentAt.current = null;
      const soon = followUpMs({
        syncing: result.syncing,
        sentAt: sentAt.current,
        replied,
      });
      window.clearTimeout(followUp.current);
      if (soon !== null)
        followUp.current = window.setTimeout(() => poller.now(), soon);
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) {
        setGone(true);
        return;
      }
      setError(problem(e));
      throw e;
    }
  }, CONVERSATION_INTERVAL_MS);

  const shown = useMemo(
    () => mergeOutbox(messages || [], outbox),
    [messages, outbox],
  );
  const asks = useMemo(
    () => chipsFor(context, messages || []),
    [context, messages],
  );

  // Keep the newest message above the composer while the reader is at the end.
  const atEnd = useRef(true);
  const list = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    const onScroll = () => {
      const doc = document.documentElement;
      atEnd.current = nearBottom(
        doc.scrollHeight,
        window.scrollY,
        window.innerHeight,
      );
    };
    window.addEventListener('scroll', onScroll, { passive: true });
    return () => window.removeEventListener('scroll', onScroll);
  }, []);
  useEffect(() => {
    if (!list.current || typeof ResizeObserver === 'undefined')
      return undefined;
    const observer = new ResizeObserver(() => {
      if (atEnd.current) scrollToEnd();
    });
    observer.observe(list.current);
    return () => observer.disconnect();
  }, []);
  useEffect(() => {
    if (shown.length > lastCount.current) {
      atEnd.current = true;
      scrollToEnd();
    }
    lastCount.current = shown.length;
  }, [shown.length]);

  const deliver = async (draft: Message) => {
    setOutbox((box) => [
      ...box.filter((m) => m.message_id !== draft.message_id),
      { ...draft, status: 'sending', error: '' },
    ]);
    try {
      const { message: sent } = await client.send(
        channelId,
        draft.text || '',
        draft.message_id,
      );
      setOutbox((box) =>
        box.map((m) => (m.message_id === sent.message_id ? sent : m)),
      );
      sentAt.current = Date.parse(sent.timestamp) || Date.now();
      poller.now();
    } catch (e) {
      setOutbox((box) =>
        box.map((m) =>
          m.message_id === draft.message_id
            ? { ...m, status: 'failed', error: problem(e) }
            : m,
        ),
      );
    }
  };

  const send = (body: string) => {
    const t = body.trim();
    if (!t) return;
    void deliver(optimistic(newMessageId(), t));
  };

  const onSubmit = (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    const body = text;
    setText('');
    send(body);
  };

  const setConsent = async (consent: boolean) => {
    setBusyConsent(true);
    try {
      const result = await client.consent(channelId, consent);
      setChannel(result.channel);
      setError('');
      poller.now();
    } catch (e) {
      setError(problem(e));
    } finally {
      setBusyConsent(false);
    }
  };

  if (gone)
    return (
      <div className="akm akm-chat">
        <header className="ak-top akm-chattop">
          <a
            href={INBOX_ROUTE}
            className="ak-iconbtn"
            aria-label="Back to Messages"
          >
            <AkIcon name="arrow_back" size={28} />
          </a>
          <span className="ak-top__title">Messages</span>
        </header>
        <div className="akm-empty">
          <AkIcon name="chat" size={48} />
          <p className="akm-empty__title">
            This conversation isn&apos;t available
          </p>
          <a href={INBOX_ROUTE} className="ak-btn">
            See all messages
          </a>
        </div>
      </div>
    );

  const consented = !!channel && channel.consent;
  const canSend = consented && !!channel && channel.readable;
  // A channel without consent has no key: its messages aren't shown (as in the app).
  const visible = channel && !channel.consent ? [] : shown;
  const groups = groupByDay(visible);
  const name = channel ? channel.name : '';
  return (
    <div className="akm akm-chat">
      <header className="ak-top akm-chattop">
        <a
          href={INBOX_ROUTE}
          className="ak-iconbtn"
          aria-label="Back to Messages"
        >
          <AkIcon name="arrow_back" size={28} />
        </a>
        {channel && <Avatar name={name} off={!consented} />}
        <div className="ak-top__title">
          <h1 className="akm-chattop__name" data-testid="cw-channel-name">
            {name}
          </h1>
          {channel && (
            <span className="ak-top__sub">
              {consented ? 'Messages on' : 'Messages turned off'}
            </span>
          )}
        </div>
        {channel && (
          <ChannelMenu
            consented={channel.consent}
            disabled={busyConsent}
            onPick={() => setDialog(true)}
          />
        )}
      </header>

      <div ref={list} className="akm-chat__list" aria-live="polite">
        {messages === null && (
          <div className="akm-skeleton" aria-busy="true">
            <span />
            <span />
          </div>
        )}
        {messages !== null && consented && visible.length === 0 && (
          <div className="akm-empty">
            <AkIcon name="chat" size={44} />
            <p className="akm-empty__title">Say hello</p>
            <p>
              Ask {name} anything about your work. Tap a question below or type
              your own.
            </p>
          </div>
        )}
        {groups.map((g) => (
          <section key={g.day} aria-label={g.day}>
            <p className="akm-day">
              <span>{g.day}</span>
            </p>
            <ol className="akm-msgs">
              {g.messages.map((m) => (
                <ChatMessage
                  key={m.message_id}
                  channelId={channel ? channel.channel_id : channelId}
                  msg={m}
                  onRetry={(msg) => void deliver(msg)}
                />
              ))}
            </ol>
          </section>
        ))}
      </div>

      <div className="akm-bottom">
        {error && <Alert text={error} onRetry={() => poller.now()} />}
        {consented && channel && !channel.readable && (
          <Alert
            text={`Messages here can't be read or sent yet: labs is still getting this conversation's key.${channel.key_problem ? ` (${channel.key_problem})` : ''}`}
            onRetry={() => poller.now()}
          />
        )}
        {channel && !channel.consent ? (
          <div className="akm-off" data-testid="cw-consent-prompt">
            <p>You turned off messages from {name}.</p>
            <button
              type="button"
              className="ak-btn ak-btn--block"
              disabled={busyConsent}
              onClick={() => setDialog(true)}
            >
              <AkIcon name="notifications" size={22} />
              Turn messages back on
            </button>
          </div>
        ) : (
          <>
            {canSend && (
              <div
                className="akm-asks"
                role="group"
                aria-label="Quick questions"
              >
                {asks.map((q) => (
                  <button
                    key={q}
                    type="button"
                    className="akm-ask"
                    onClick={() => send(q)}
                    data-testid="akm-ask"
                  >
                    {q}
                  </button>
                ))}
              </div>
            )}
            <form onSubmit={onSubmit} className="akm-compose">
              <label htmlFor="cw-compose" className="ak-sr">
                Message
              </label>
              <textarea
                id="cw-compose"
                data-testid="cw-compose"
                rows={1}
                maxLength={4000}
                disabled={!canSend}
                value={text}
                onChange={(e) => setText(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) onSubmit();
                }}
                placeholder="Write a message"
                className="akm-compose__input"
              />
              <button
                type="submit"
                data-testid="cw-send"
                aria-label="Send"
                className="akm-send"
                disabled={!canSend || !text.trim()}
              >
                <AkIcon name="send" size={26} />
              </button>
            </form>
          </>
        )}
      </div>
      {dialog && channel && (
        <ConsentDialog
          name={channel.name}
          turnOn={!channel.consent}
          busy={busyConsent}
          onCancel={() => setDialog(false)}
          onConfirm={() => {
            setDialog(false);
            void setConsent(!channel.consent);
          }}
        />
      )}
    </div>
  );
}

export function AikiInbox({ config }: { config: InboxConfig }) {
  const client = useMemo(() => new InboxClient(config), [config]);
  if (config.view === 'channel')
    return <Conversation config={config} client={client} />;
  return config.tab === 'activity' ? (
    <Updates client={client} />
  ) : (
    <Chats client={client} />
  );
}
