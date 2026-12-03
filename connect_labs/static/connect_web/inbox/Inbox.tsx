/**
 * Connect Web's Inbox: the worker's PersonalID messaging channels and Connect notifications, as
 * the Android app shows them. Labs decrypts and encrypts server-side (connect_web/messaging.py);
 * this only shows text and sends what the person typed.
 */
import React, {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';

import { ApiError } from '../api';
import { markdownToHtml } from '../text';
import { setBadge } from './badge';
import {
  attachmentUrl,
  INBOX_ROUTE,
  inboxChannelUrl,
  ChannelSummary,
  InboxClient,
  InboxConfig,
  Message,
  Notification,
  Unread,
} from './client';
import {
  attachmentKind,
  CARD_INITIAL_HEIGHT,
  cardHeight,
  dayLabel,
  listedAttachments,
  mergeOutbox,
  newMessageId,
  optimistic,
  shortTime,
  sizeLabel,
  totalUnread,
  nearBottom,
  scrollToEnd,
  followUpMs,
} from './logic';
import { CONVERSATION_INTERVAL_MS, POLL_INTERVAL_MS, Poller } from './poller';

function message(e: unknown): string {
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

function useFollowUp() {
  const timer = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  return timer;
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

function Banner({
  text,
  onRetry,
  tone = 'error',
}: {
  text: string;
  onRetry?: () => void;
  tone?: 'error' | 'warn';
}) {
  const cls =
    tone === 'error'
      ? 'border-red-200 bg-red-50 text-red-900'
      : 'border-amber-200 bg-amber-50 text-amber-900';
  return (
    <div
      className={`mb-3 flex items-start gap-2 rounded-xl border p-3 text-sm ${cls}`}
      role="status"
      data-testid="cw-inbox-error"
    >
      <p className="min-w-0 flex-1">{text}</p>
      {onRetry && (
        <button
          type="button"
          onClick={onRetry}
          className="min-h-9 shrink-0 rounded-lg px-2 font-semibold underline"
        >
          Retry
        </button>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// The list: channels and activity
// ---------------------------------------------------------------------------

function ChannelRow({
  channel,
  href,
}: {
  channel: ChannelSummary;
  href: string;
}) {
  const last = channel.last_message;
  return (
    <li>
      <a
        href={href}
        data-testid="cw-channel"
        className="flex items-center gap-3 rounded-xl bg-white p-3 shadow-sm ring-1 ring-slate-200 hover:ring-indigo-300 focus:outline-none focus:ring-2 focus:ring-indigo-500"
      >
        <span
          className="flex h-11 w-11 shrink-0 items-center justify-center rounded-full bg-indigo-100 text-lg font-bold text-indigo-800"
          aria-hidden="true"
        >
          {(channel.name || '?').trim().charAt(0).toUpperCase()}
        </span>
        <span className="min-w-0 flex-1">
          <span className="flex items-baseline justify-between gap-2">
            <span
              className={`truncate ${channel.unread ? 'font-bold' : 'font-semibold'}`}
            >
              {channel.name}
            </span>
            {last && (
              <span className="shrink-0 text-xs text-slate-500">
                {shortTime(last.timestamp)}
              </span>
            )}
          </span>
          <span className="mt-0.5 flex items-center gap-2">
            <span
              className={`min-w-0 flex-1 truncate text-sm ${channel.unread ? 'text-slate-900' : 'text-slate-500'}`}
            >
              {last && channel.consent && last.kind === 'card' && (
                <i
                  className="fa-regular fa-rectangle-list mr-1 text-indigo-700"
                  aria-label="Card:"
                />
              )}
              {!channel.consent
                ? 'Turned off. Open to turn on.'
                : last
                  ? `${last.direction === 'out' ? 'You: ' : ''}${last.preview}`
                  : 'No messages yet'}
            </span>
            {channel.unread > 0 && (
              <span
                className="shrink-0 rounded-full bg-indigo-600 px-2 text-xs font-bold leading-5 text-white"
                aria-label={`${channel.unread} unread`}
              >
                {channel.unread}
              </span>
            )}
          </span>
        </span>
      </a>
    </li>
  );
}

function ActivityList({
  items,
  loading,
}: {
  items: Notification[] | null;
  loading: boolean;
}) {
  if (!items)
    return loading ? (
      <div className="h-16 animate-pulse rounded-xl bg-white" />
    ) : null;
  if (!items.length)
    return (
      <div className="rounded-xl bg-white p-4 text-sm text-slate-600 shadow-sm">
        No activity yet. Payments, learning and delivery updates from Connect
        appear here.
      </div>
    );
  return (
    <ul className="space-y-2" data-testid="cw-activity">
      {items.map((n) => {
        const body = (
          <>
            <span className="flex items-baseline justify-between gap-2">
              <span className="font-semibold">{n.title}</span>
              <span className="shrink-0 text-xs text-slate-500">
                {shortTime(n.timestamp)}
              </span>
            </span>
            {n.body && (
              <span className="mt-0.5 block text-sm text-slate-600">
                {n.body}
              </span>
            )}
          </>
        );
        const cls = `block rounded-xl bg-white p-3 shadow-sm ring-1 ${n.unread ? 'ring-indigo-300' : 'ring-slate-200'}`;
        return (
          <li key={n.notification_id}>
            {n.link ? (
              <a
                href={n.link}
                className={`${cls} hover:ring-indigo-400 focus:outline-none focus:ring-2 focus:ring-indigo-500`}
              >
                {body}
              </a>
            ) : (
              <div className={cls}>{body}</div>
            )}
          </li>
        );
      })}
    </ul>
  );
}

export function InboxList({
  config,
  client,
}: {
  config: InboxConfig;
  client: InboxClient;
}) {
  const [tab, setTab] = useState<'messages' | 'activity'>(
    config.tab === 'activity' ? 'activity' : 'messages',
  );
  const [channels, setChannels] = useState<ChannelSummary[] | null>(null);
  const [unread, setUnread] = useState<Unread | null>(null);
  const [error, setError] = useState<string>('');
  const [activity, setActivity] = useState<Notification[] | null>(null);
  const [loadingActivity, setLoadingActivity] = useState(false);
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
      setError(message(e));
      throw e;
    }
  }, POLL_INTERVAL_MS);

  const loadActivity = useCallback(async () => {
    setLoadingActivity(true);
    try {
      const result = await client.notifications();
      setActivity(result.notifications);
      setUnread(result.unread);
    } catch (e) {
      setError(message(e));
    } finally {
      setLoadingActivity(false);
    }
  }, [client]);

  useEffect(() => {
    if (tab === 'activity') void loadActivity();
  }, [tab, loadActivity]);

  const tabButton = (
    key: 'messages' | 'activity',
    label: string,
    n: number,
  ) => (
    <button
      type="button"
      role="tab"
      aria-selected={tab === key}
      onClick={() => {
        setTab(key);
        try {
          history.replaceState(
            null,
            '',
            key === 'activity' ? '?tab=activity' : location.pathname,
          );
        } catch {
          /* ignore */
        }
      }}
      className={`flex min-h-11 flex-1 items-center justify-center gap-2 rounded-lg text-sm font-semibold ${tab === key ? 'bg-white text-indigo-900 shadow-sm' : 'text-slate-600'}`}
    >
      {label}
      {n > 0 && (
        <span className="rounded-full bg-indigo-600 px-1.5 text-[11px] leading-5 text-white">
          {n}
        </span>
      )}
    </button>
  );

  return (
    <div>
      <h1 className="mb-3 text-xl font-bold">Inbox</h1>
      <div
        className="mb-3 flex gap-1 rounded-xl bg-slate-200 p-1"
        role="tablist"
      >
        {tabButton('messages', 'Messages', unread?.messages || 0)}
        {tabButton('activity', 'Activity', unread?.notifications || 0)}
      </div>
      {error && <Banner text={error} onRetry={() => poller.now()} />}
      {tab === 'messages' ? (
        channels === null ? (
          <div className="space-y-2" aria-busy="true">
            <div className="h-16 animate-pulse rounded-xl bg-white" />
            <div className="h-16 animate-pulse rounded-xl bg-white" />
          </div>
        ) : channels.length ? (
          <ul className="space-y-2">
            {channels.map((c) => (
              <ChannelRow
                key={c.channel_id}
                channel={c}
                href={inboxChannelUrl(c.channel_id)}
              />
            ))}
          </ul>
        ) : (
          <div className="rounded-xl bg-white p-4 text-sm text-slate-600 shadow-sm">
            No messages yet. When a program, a coach or a helper messages this
            worker through PersonalID, the conversation appears here.
          </div>
        )
      ) : (
        <ActivityList items={activity} loading={loadingActivity} />
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// A conversation
// ---------------------------------------------------------------------------

function Attachments({
  config,
  channelId,
  msg,
}: {
  config: InboxConfig;
  channelId: string;
  msg: Message;
}) {
  const listed = listedAttachments(msg);
  if (!listed.length) return null;
  if (msg.expired)
    return (
      <p className="mt-1 text-xs italic opacity-80">Attachments expired</p>
    );
  return (
    <div className="mt-1 space-y-1">
      {listed.map((a) => {
        const url = attachmentUrl(channelId, msg.message_id, a.id);
        const kind = attachmentKind(a.type);
        if (kind === 'image')
          return (
            <a key={a.id} href={url} target="_blank" rel="noopener noreferrer">
              <img
                src={url}
                alt={a.name}
                loading="lazy"
                className="max-h-64 w-full rounded-lg bg-slate-100 object-contain"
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
              className="w-full"
            />
          );
        if (kind === 'video')
          return (
            <video
              key={a.id}
              controls
              preload="none"
              src={url}
              className="max-h-64 w-full rounded-lg"
            />
          );
        return (
          <a
            key={a.id}
            href={url}
            download={a.name}
            className="flex items-center gap-2 rounded-lg bg-black/5 px-2 py-1.5 text-sm underline"
          >
            <i className="fa-solid fa-paperclip" aria-hidden="true" />
            <span className="min-w-0 flex-1 truncate">{a.name}</span>
            <span className="shrink-0 text-xs opacity-70">
              {sizeLabel(a.size)}
            </span>
          </a>
        );
      })}
    </div>
  );
}

/**
 * A card (connect-id `format: card-html`): the message's `index.html`, framed from labs'
 * attachment endpoint as the Connect app shows it — sandboxed with an opaque origin (no
 * `allow-same-origin`), and served with a policy that blocks the network and the card's own
 * scripts (`inbox.py` CARD_CSP). The page reports its height (the only script allowed) so the card
 * is as tall as its content; a card that never reports is shown as a link instead.
 */
export function CardFrame({ url }: { url: string }) {
  const frame = useRef<HTMLIFrameElement | null>(null);
  const [height, setHeight] = useState<number | null>(null);
  const [failed, setFailed] = useState(false);
  const reported = useRef(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    const onMessage = (e: MessageEvent) => {
      if (!frame.current || e.source !== frame.current.contentWindow) return;
      const h = cardHeight(e.data);
      if (h === null) return;
      reported.current = true;
      setHeight(h);
    };
    window.addEventListener('message', onMessage);
    return () => {
      window.removeEventListener('message', onMessage);
      if (timer.current) clearTimeout(timer.current);
    };
  }, []);

  const onLoad = () => {
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => {
      if (!reported.current) setFailed(true);
    }, 2500);
  };

  if (failed)
    return (
      <p
        className="mt-1 rounded-lg bg-slate-100 px-3 py-2 text-sm text-slate-700"
        data-testid="cw-card-fallback"
      >
        This card couldn&apos;t be shown here.{' '}
        <a
          href={url}
          target="_blank"
          rel="noopener noreferrer"
          className="font-semibold underline"
        >
          Open the card
        </a>
      </p>
    );
  return (
    <div className="relative mt-1" data-testid="cw-card">
      {height === null && (
        <div
          className="absolute inset-0 animate-pulse rounded-xl bg-slate-100"
          aria-hidden="true"
        />
      )}
      <iframe
        ref={frame}
        src={url}
        title="Card"
        loading="lazy"
        sandbox="allow-scripts"
        referrerPolicy="no-referrer"
        onLoad={onLoad}
        className="block w-full rounded-xl border-0 bg-white"
        style={{
          height: `${height ?? CARD_INITIAL_HEIGHT}px`,
          opacity: height === null ? 0 : 1,
        }}
      />
    </div>
  );
}

function Bubble({
  config,
  channelId,
  msg,
  onRetry,
}: {
  config: InboxConfig;
  channelId: string;
  msg: Message;
  onRetry: (m: Message) => void;
}) {
  const mine = msg.direction === 'out';
  const card = !msg.unreadable && msg.card ? msg.card : null;
  return (
    <li
      className={`flex ${mine ? 'justify-end' : 'justify-start'}`}
      data-testid={mine ? 'cw-msg-out' : 'cw-msg-in'}
    >
      <div
        className={`${card ? 'w-[85%] max-w-[480px] p-2' : 'max-w-[85%] px-3 py-2'} rounded-2xl shadow-sm ${mine ? 'rounded-br-sm bg-indigo-700 text-white' : 'rounded-bl-sm bg-white text-slate-900 ring-1 ring-slate-200'}`}
      >
        {msg.unreadable ? (
          <p className="text-sm italic opacity-80">
            This message couldn't be decrypted.
          </p>
        ) : mine ? (
          <p className="whitespace-pre-wrap break-words text-[15px]">
            {msg.text}
          </p>
        ) : msg.text ? (
          <div
            className={`cw-md break-words text-[15px] [&_a]:underline [&_ol]:list-decimal [&_ol]:pl-5 [&_ul]:list-disc [&_ul]:pl-5 ${card ? 'px-1 pb-1' : ''}`}
            dangerouslySetInnerHTML={{ __html: markdownToHtml(msg.text) }}
          />
        ) : null}
        {card &&
          (msg.expired ? (
            <p className="mt-1 text-xs italic opacity-80">
              This card has expired.
            </p>
          ) : (
            <CardFrame
              url={attachmentUrl(channelId, msg.message_id, card.attachment_id)}
            />
          ))}
        <Attachments config={config} channelId={channelId} msg={msg} />
        <p
          className={`mt-1 flex items-center justify-end gap-1 text-[11px] ${mine ? 'text-indigo-200' : 'text-slate-400'}`}
        >
          <span>{shortTime(msg.timestamp)}</span>
          {mine && msg.status === 'sending' && <span>· Sending…</span>}
          {mine && msg.status === 'sent' && (
            <span aria-label="Sent">
              · <i className="fa-solid fa-check" aria-hidden="true" />
            </span>
          )}
        </p>
        {mine && msg.status === 'failed' && (
          <p className="mt-1 text-xs text-red-100">
            Not sent{msg.error ? `: ${msg.error}` : ''}.{' '}
            <button
              type="button"
              className="font-semibold underline"
              onClick={() => onRetry(msg)}
            >
              Retry
            </button>
          </p>
        )}
      </div>
    </li>
  );
}

/** The conversation's overflow menu: an icon button that reveals the channel's actions. */
function ChannelMenu({
  disabled,
  onTurnOff,
}: {
  disabled: boolean;
  onTurnOff: () => void;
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
    <div ref={root} className="relative shrink-0">
      <button
        type="button"
        aria-label="Channel options"
        aria-haspopup="menu"
        aria-expanded={open}
        disabled={disabled}
        onClick={() => setOpen((o) => !o)}
        className="inline-flex h-11 w-11 items-center justify-center rounded-full text-slate-600 hover:bg-slate-200 disabled:opacity-40"
      >
        <i className="fa-solid fa-ellipsis-vertical" aria-hidden="true" />
      </button>
      {open && (
        <div
          role="menu"
          className="absolute right-0 top-full z-10 mt-1 min-w-48 rounded-xl border border-slate-200 bg-white py-1 shadow"
        >
          <button
            type="button"
            role="menuitem"
            onClick={() => {
              setOpen(false);
              onTurnOff();
            }}
            className="flex min-h-11 w-full items-center px-3 text-left text-sm hover:bg-slate-50 focus:bg-slate-50 focus:outline-none"
          >
            Turn off messages
          </button>
        </div>
      )}
    </div>
  );
}

export function Conversation({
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
      setError(message(e));
      throw e;
    }
  }, CONVERSATION_INTERVAL_MS);

  const shown = useMemo(
    () => mergeOutbox(messages || [], outbox),
    [messages, outbox],
  );

  // Follow the conversation's end while the reader is there: a new message, and a card that
  // grows once it has loaded, keep the newest message above the composer.
  const atEnd = useRef(true);
  const list = useRef<HTMLOListElement | null>(null);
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
            ? { ...m, status: 'failed', error: message(e) }
            : m,
        ),
      );
    }
  };

  const onSend = (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    const body = text.trim();
    if (!body) return;
    setText('');
    void deliver(optimistic(newMessageId(), body));
  };

  const setConsent = async (consent: boolean) => {
    setBusyConsent(true);
    try {
      const result = await client.consent(channelId, consent);
      setChannel(result.channel);
      setError('');
      poller.now();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusyConsent(false);
    }
  };

  if (gone)
    return (
      <div className="rounded-xl bg-white p-4 text-sm shadow-sm">
        This worker has no such conversation.{' '}
        <a className="font-semibold underline" href={INBOX_ROUTE}>
          Back to the inbox
        </a>
      </div>
    );

  const canSend = !!channel && channel.consent && channel.readable;
  let day = '';
  return (
    <div className="flex min-h-[calc(100vh-7rem)] flex-col">
      <div className="mb-2 flex items-center gap-2">
        <h1
          className="min-w-0 flex-1 truncate text-xl font-bold"
          data-testid="cw-channel-name"
        >
          {channel ? channel.name : ' '}
        </h1>
        {channel && channel.consent && (
          <ChannelMenu
            disabled={busyConsent}
            onTurnOff={() => {
              if (
                window.confirm(
                  `Turn off messages from ${channel.name}? They won't be able to message you until you turn it on again.`,
                )
              )
                void setConsent(false);
            }}
          />
        )}
      </div>
      {error && <Banner text={error} onRetry={() => poller.now()} />}
      {channel && !channel.consent && (
        <div
          className="mb-3 rounded-xl border border-indigo-200 bg-indigo-50 p-3 text-sm text-indigo-950"
          data-testid="cw-consent-prompt"
        >
          <p className="mb-2">
            <strong>{channel.name}</strong> would like to send you messages.
            Turn the channel on to read and reply.
          </p>
          <button
            type="button"
            disabled={busyConsent}
            onClick={() => void setConsent(true)}
            className="inline-flex min-h-11 items-center rounded-xl bg-indigo-700 px-4 font-semibold text-white disabled:opacity-60"
          >
            {busyConsent ? 'Turning on…' : 'Turn on messages'}
          </button>
        </div>
      )}
      {channel && channel.consent && !channel.readable && (
        <Banner
          tone="warn"
          text={`Labs couldn't get this channel's key from its message server yet, so messages can't be read or sent.${channel.key_problem ? ` (${channel.key_problem})` : ''}`}
          onRetry={() => poller.now()}
        />
      )}
      <ol ref={list} className="flex-1 space-y-2 pb-3" aria-live="polite">
        {messages === null && (
          <li className="h-12 w-2/3 animate-pulse rounded-2xl bg-white" />
        )}
        {messages !== null && !shown.length && (
          <li className="py-6 text-center text-sm text-slate-500">
            No messages yet.
          </li>
        )}
        {shown.map((m) => {
          const label = dayLabel(m.timestamp);
          const heading = label !== day;
          day = label;
          return (
            <React.Fragment key={m.message_id}>
              {heading && (
                <li className="py-1 text-center text-xs font-semibold text-slate-500">
                  {label}
                </li>
              )}
              <Bubble
                config={config}
                channelId={channel ? channel.channel_id : channelId}
                msg={m}
                onRetry={(msg) => void deliver(msg)}
              />
            </React.Fragment>
          );
        })}
      </ol>
      <form
        onSubmit={onSend}
        className="sticky bottom-0 -mx-3 flex items-end gap-2 border-t border-slate-200 bg-slate-100 px-3 pb-[calc(env(safe-area-inset-bottom)+0.5rem)] pt-2"
      >
        <label htmlFor="cw-compose" className="sr-only">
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
            if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) onSend();
          }}
          placeholder={
            canSend || !channel
              ? 'Write a message'
              : 'Messaging is off for this channel'
          }
          className="max-h-40 min-h-11 flex-1 resize-none rounded-xl [field-sizing:content] border border-slate-300 bg-white px-3 py-2 text-[15px] focus:border-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-500 disabled:bg-slate-50"
        />
        <button
          type="submit"
          data-testid="cw-send"
          disabled={!canSend || !text.trim()}
          aria-label="Send"
          className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-full bg-indigo-700 text-white disabled:opacity-40"
        >
          <i className="fa-solid fa-paper-plane" aria-hidden="true" />
        </button>
      </form>
    </div>
  );
}

export function InboxApp({ config }: { config: InboxConfig }) {
  const client = useMemo(() => new InboxClient(config), [config]);
  return config.view === 'channel' ? (
    <Conversation config={config} client={client} />
  ) : (
    <InboxList config={config} client={client} />
  );
}
