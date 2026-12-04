/**
 * Connect Web's Inbox, drawn as CommCare Android 2.65's Connect messaging and notification screens
 * (commcare-android app/res/layout, cited per component; styles in connect-default/messaging.css):
 *
 * - the inbox: the channel list (fragment_channel_list.xml + item_channel.xml), titled "Channels";
 * - a channel: the conversation (fragment_connect_message.xml, item_chat_left_view.xml,
 *   item_chat_left_rich_view.xml, item_chat_right_view.xml), with the channel's overflow menu and
 *   its Unsubscribe / Resubscribe dialog (custom_three_button_alert_dialog.xml) and result Toast;
 *   cards inline with the full-screen card viewer, as commcare-android master draws them
 *   (dimagi/commcare-android#4045; the released 2.65.0 shows labs' "update your app" fallback text);
 * - `?tab=activity`: Notifications (activity_push_notification.xml + item_push_notification.xml).
 *
 * Labs decrypts and encrypts server-side (connect_web/messaging.py); this only shows text and sends
 * what the person typed. The page has no server toolbar: each screen draws its own.
 */
import React, {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react';

import { ApiError } from '../api';
import { Icon } from '../connect-default/Icon';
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
  cardInline,
  cardViewerTitle,
  channelPreview,
  channelTime,
  listedAttachments,
  mergeOutbox,
  messageTime,
  newMessageId,
  notificationIcon,
  notificationTime,
  optimistic,
  sizeLabel,
  totalUnread,
  nearBottom,
  scrollToEnd,
  followUpMs,
} from './logic';
import { CONVERSATION_INTERVAL_MS, POLL_INTERVAL_MS, Poller } from './poller';

/** Where the toolbar's back arrow goes from the channel list and Notifications. */
const OPPORTUNITIES_ROUTE = '/connect-web/opportunities/';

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

/** The screen's window background, on the app column (`.cwa-app`). */
function useScreenClass(name: string) {
  useEffect(() => {
    const app = document.querySelector('.cwa-app');
    if (!app) return undefined;
    app.classList.add(name);
    return () => app.classList.remove(name);
  }, [name]);
}

/**
 * The toolbar (appbar_layout.xml): navigation, title, actions. Notifications
 * (PushNotificationActivity) has the Connect toolbar; the messaging screens (ConnectMessagingActivity,
 * activity_connect_messaging.xml) draw the activity's own action bar: CommCare blue #5D70D2, the
 * AppCompat 20sp medium title, 4dp elevation (`messaging`). The channel list's navigation opens the
 * drawer (nav_drawer_base), as the activity's hamburger does; everything else goes back.
 */
function Toolbar({
  title,
  backHref,
  onBack,
  backLabel = 'Navigate up',
  drawer = false,
  messaging = false,
  titleTestId,
  children,
}: {
  title: string;
  backHref?: string;
  onBack?: () => void;
  backLabel?: string;
  drawer?: boolean;
  messaging?: boolean;
  titleTestId?: string;
  children?: React.ReactNode;
}) {
  let nav: React.ReactNode;
  if (drawer)
    nav = (
      <button
        type="button"
        className="cwa-toolbar__nav"
        data-cwa-drawer-open=""
        aria-label="Open navigation drawer"
      >
        <Icon name="md_menu" />
      </button>
    );
  else if (onBack)
    nav = (
      <button
        type="button"
        className="cwa-toolbar__nav"
        aria-label={backLabel}
        onClick={onBack}
      >
        <Icon name="md_arrow_back" />
      </button>
    );
  else
    nav = (
      <a className="cwa-toolbar__nav" href={backHref} aria-label={backLabel}>
        <Icon name="md_arrow_back" />
      </a>
    );
  return (
    <header className={`cwa-toolbar${messaging ? ' cwm-toolbar' : ''}`}>
      <div className="cwa-toolbar__row">
        {nav}
        <div className="cwa-toolbar__titles">
          <h1 className="cwa-toolbar__title" data-testid={titleTestId}>
            {title}
          </h1>
        </div>
        {children}
      </div>
    </header>
  );
}

/**
 * A Toast (Toast.makeText, LENGTH_SHORT): the consent result, a pill near the bottom of the window
 * with the app's launcher icon, as the device draws one (captured on CommCare 2.65.0).
 */
const TOAST_MS = 2000;

function useToast(): [string, (text: string) => void] {
  const [toast, setToast] = useState('');
  const timer = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  const show = useCallback((text: string) => {
    window.clearTimeout(timer.current);
    setToast(text);
    timer.current = window.setTimeout(() => setToast(''), TOAST_MS);
  }, []);
  return [toast, show];
}

function Toast({ text }: { text: string }) {
  if (!text) return null;
  return (
    <div className="cwm-toast" role="status" data-testid="cw-toast">
      <span className="cwm-toast__icon" aria-hidden="true" />
      <span className="cwm-toast__text">{text}</span>
    </div>
  );
}

/** An error line (fragment_connect_message.xml tvUpdateBanner: error_banner_bg, dark red). */
function Banner({ text, onRetry }: { text: string; onRetry?: () => void }) {
  return (
    <div className="cwm-banner" role="status" data-testid="cw-inbox-error">
      <p>{text}</p>
      {onRetry && (
        <button type="button" onClick={onRetry} className="cwm-banner__retry">
          Retry
        </button>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// The channel list (fragment_channel_list.xml, item_channel.xml, ChannelAdapter)
// ---------------------------------------------------------------------------

function ChannelRow({
  channel,
  href,
}: {
  channel: ChannelSummary;
  href: string;
}) {
  const last = channel.last_message;
  const consented = channel.consent;
  return (
    <li>
      <a href={href} data-testid="cw-channel" className="cwm-channel">
        <span className="cwm-channel__row">
          <span className="cwm-channel__img" aria-hidden="true">
            <Icon name="ic_contact_support_30" size={40} />
          </span>
          <span className="cwm-channel__text">
            <span
              className={`cwm-channel__name${consented ? '' : ' cwm-channel__name--off'}`}
            >
              {channel.name}
            </span>
            {consented ? (
              last && (
                <span className="cwm-channel__desc">
                  {last.direction === 'out' && (
                    <Icon name="ic_connect_message_read" size={14} />
                  )}
                  {last.direction === 'out' ? ' ' : ''}
                  {channelPreview(last.preview)}
                </span>
              )
            ) : (
              <span className="cwm-channel__pill">unsubscribed</span>
            )}
          </span>
          <span className="cwm-channel__end">
            {consented && last && (
              <span className="cwm-channel__time">
                {channelTime(last.timestamp)}
              </span>
            )}
            {consented && channel.unread > 0 && (
              <span
                className="cwm-channel__unread"
                aria-label={`${channel.unread} unread`}
              >
                {channel.unread}
              </span>
            )}
          </span>
        </span>
        <span className="cwm-channel__divider" aria-hidden="true" />
      </a>
    </li>
  );
}

function ChannelList({ config, client }: Props) {
  const [channels, setChannels] = useState<ChannelSummary[] | null>(null);
  const [unread, setUnread] = useState<Unread | null>(null);
  const [error, setError] = useState<string>('');
  useBadge(unread);
  useScreenClass('cwm-screen--white');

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

  // ChannelAdapter.setChannels: subscribed channels first, then the unsubscribed ones.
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

  return (
    <div className="cwm-screen" data-config-view={config.view}>
      <Toolbar title="Channels" drawer messaging />
      {error && <Banner text={error} onRetry={() => poller.now()} />}
      {ordered === null ? (
        <div className="cwm-loading" aria-busy="true" />
      ) : ordered.length ? (
        <ul className="cwm-channels">
          {ordered.map((c) => (
            <ChannelRow
              key={c.channel_id}
              channel={c}
              href={inboxChannelUrl(c.channel_id)}
            />
          ))}
        </ul>
      ) : (
        <p className="cwm-empty cwm-empty--channels">
          You&apos;re not subscribed to any messaging channels. Once you have
          been added to a channel, it will appear in this list
        </p>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Notifications (activity_push_notification.xml, item_push_notification.xml)
// ---------------------------------------------------------------------------

function NotificationRow({ n }: { n: Notification }) {
  const icon = notificationIcon(n.action);
  // A message notification opens Messaging, as the app's does.
  const href = n.link || (n.action === 'ccc_message' ? INBOX_ROUTE : null);
  const body = (
    <>
      <span className="cwm-notif__main">
        <span className="cwm-notif__icon" aria-hidden="true">
          {icon && (
            <Icon
              name={icon}
              size={30}
              color={n.action === 'ccc_message' ? '#000' : undefined}
            />
          )}
        </span>
        <span className="cwm-notif__text">{n.body || n.title}</span>
        <Icon name="ic_connect_arrow_forward" size={16} />
      </span>
      <span className="cwm-notif__time">{notificationTime(n.timestamp)}</span>
    </>
  );
  const cls = `cwm-notif${n.unread ? ' cwm-notif--unread' : ''}`;
  return (
    <li>
      {href ? (
        <a href={href} className={cls}>
          {body}
        </a>
      ) : (
        <div className={cls}>{body}</div>
      )}
    </li>
  );
}

function Notifications({ client }: Props) {
  const [items, setItems] = useState<Notification[] | null>(null);
  const [unread, setUnread] = useState<Unread | null>(null);
  const [error, setError] = useState<string>('');
  const [loading, setLoading] = useState(false);
  useBadge(unread);
  useScreenClass('cwm-screen--notifications');

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const result = await client.notifications();
      setItems(result.notifications);
      setUnread(result.unread);
      setError('');
    } catch (e) {
      setError(message(e));
    } finally {
      setLoading(false);
    }
  }, [client]);

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <div className="cwm-screen">
      <Toolbar title="Notifications" backHref={OPPORTUNITIES_ROUTE}>
        <button
          type="button"
          className="cwa-toolbar__action"
          aria-label="Sync"
          disabled={loading}
          onClick={() => void load()}
        >
          <Icon name="ic_sync" />
        </button>
      </Toolbar>
      {error && <Banner text={error} onRetry={() => void load()} />}
      {items === null ? (
        <div className="cwm-loading" aria-busy="true" />
      ) : items.length ? (
        <ul className="cwm-notifs" data-testid="cw-activity">
          {items.map((n) => (
            <NotificationRow key={n.notification_id} n={n} />
          ))}
        </ul>
      ) : (
        <p className="cwm-empty cwm-empty--notifications">
          No notifications available
        </p>
      )}
    </div>
  );
}

type Props = { config: InboxConfig; client: InboxClient };

/** The inbox page: the channel list, or Notifications for `?tab=activity`. */
export function InboxList({ config, client }: Props) {
  return config.tab === 'activity' ? (
    <Notifications config={config} client={client} />
  ) : (
    <ChannelList config={config} client={client} />
  );
}

// ---------------------------------------------------------------------------
// A conversation
// ---------------------------------------------------------------------------

/** A message's attachments (ConnectMessageAttachmentsBinder: image, audio, file). */
function Attachments({ channelId, msg }: { channelId: string; msg: Message }) {
  const listed = listedAttachments(msg);
  if (!listed.length) return null;
  if (msg.expired) return <p className="cwm-att__label">No longer available</p>;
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
              className="cwm-att"
            >
              <img
                src={url}
                alt={a.name}
                loading="lazy"
                className="cwm-att__img"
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
              className="cwm-att cwm-att__media"
            />
          );
        if (kind === 'video')
          return (
            <video
              key={a.id}
              controls
              preload="none"
              src={url}
              className="cwm-att cwm-att__media"
            />
          );
        // view_connect_message_attachment_file.xml
        return (
          <a
            key={a.id}
            href={url}
            download={a.name}
            className="cwm-att cwm-att__file"
          >
            <span className="cwm-att__circle" aria-hidden="true">
              <Icon name="ic_connect_message_file" size={24} />
            </span>
            <span className="cwm-att__meta">
              <span className="cwm-att__name">{a.name}</span>
              <span className="cwm-att__size">{sizeLabel(a.size)}</span>
            </span>
          </a>
        );
      })}
    </>
  );
}

/** The window's height, kept current (the card's inline cap is a share of it). */
function useWindowHeight(): number {
  const [h, setH] = useState(() => window.innerHeight);
  useEffect(() => {
    const onResize = () => setH(window.innerHeight);
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, []);
  return h;
}

/**
 * Frames a card's page and listens for the height it reports. Sandboxed with an opaque origin (no
 * `allow-same-origin`) and served with a policy that blocks the network and the card's own scripts
 * (`inbox.py` CARD_CSP): the page's height report is the only script allowed. A card that never
 * reports is shown as a link instead.
 */
function useCardFrame() {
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
  return { frame, height, failed, onLoad };
}

function CardFallback({ url }: { url: string }) {
  return (
    <p className="cwm-att__label" data-testid="cw-card-fallback">
      This card couldn&apos;t be shown here.{' '}
      <a href={url} target="_blank" rel="noopener noreferrer">
        Open the card
      </a>
    </p>
  );
}

/**
 * A card (connect-id `format: card-html`) in the chat, as commcare-android master draws it
 * (dimagi/commcare-android#4045): the message's `index.html`, framed from labs' attachment
 * endpoint as the rich bubble's attachment (item_chat_left_rich_view.xml llAttachments,
 * view_connect_message_card.xml; media corners 6dp), as tall as the page reports up to 60% of the
 * window (ConnectMessageCardSizer.kt). A card cut off there fades into the bubble over its last
 * 40dp (connect_message_card_fade.xml) and shows an "Open" chip (connect_messaging_card_open,
 * bottom|end, 48dp min) that opens the full-screen viewer.
 */
export function CardFrame({
  url,
  onOpen,
}: {
  url: string;
  onOpen?: () => void;
}) {
  const { frame, height, failed, onLoad } = useCardFrame();
  const windowHeight = useWindowHeight();
  if (failed) return <CardFallback url={url} />;
  const inline = height === null ? null : cardInline(height, windowHeight);
  return (
    <div
      className="cwm-card"
      data-testid="cw-card"
      style={{ height: `${inline ? inline.height : CARD_INITIAL_HEIGHT}px` }}
    >
      <iframe
        ref={frame}
        src={url}
        title="Card"
        loading="lazy"
        sandbox="allow-scripts"
        referrerPolicy="no-referrer"
        onLoad={onLoad}
        className="cwm-card__frame"
        style={{
          height: `${height ?? CARD_INITIAL_HEIGHT}px`,
          opacity: height === null ? 0 : 1,
        }}
      />
      {inline && inline.cutOff && (
        <>
          <span className="cwm-card__fade" aria-hidden="true" />
          {onOpen && (
            <button
              type="button"
              className="cwm-card__open"
              data-testid="cw-card-open"
              onClick={onOpen}
            >
              Open
            </button>
          )}
        </>
      )}
    </div>
  );
}

/**
 * The full-screen card viewer (ConnectMessageCardViewerFragment,
 * fragment_connect_message_card_viewer.xml): the messaging toolbar titled with the message's date
 * and time, and the same sandboxed page on white at the screen's size, scrolling inside itself.
 * Back (the arrow or the browser's) returns to the chat.
 */
function CardViewer({
  url,
  timestamp,
  onBack,
}: {
  url: string;
  timestamp: string;
  onBack: () => void;
}) {
  const { frame, height, failed, onLoad } = useCardFrame();
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onBack();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [onBack]);
  return (
    <div
      className="cwm-viewer"
      role="dialog"
      aria-modal="true"
      aria-label="Card"
      data-testid="cw-card-viewer"
    >
      <Toolbar title={cardViewerTitle(timestamp)} onBack={onBack} messaging />
      <div className="cwm-viewer__body">
        {failed ? (
          <CardFallback url={url} />
        ) : (
          <iframe
            ref={frame}
            src={url}
            title="Card"
            sandbox="allow-scripts"
            referrerPolicy="no-referrer"
            onLoad={onLoad}
            className="cwm-viewer__frame"
            style={{ opacity: height === null ? 0 : 1 }}
          />
        )}
      </div>
    </div>
  );
}

function Bubble({
  channelId,
  msg,
  onRetry,
  onOpenCard,
}: {
  channelId: string;
  msg: Message;
  onRetry: (m: Message) => void;
  onOpenCard: (m: Message) => void;
}) {
  const mine = msg.direction === 'out';
  const card = !msg.unreadable && msg.card ? msg.card : null;
  const listed = msg.unreadable ? [] : listedAttachments(msg);
  // item_chat_left_rich_view.xml: with attachments the bubble may take the whole row
  // (MEDIA_BUBBLE_WIDTH_FRACTION 1, against 0.7 for text).
  const rich = !mine && (!!card || listed.length > 0);
  const text = msg.unreadable ? null : msg.text;
  return (
    <li
      className={`cwm-msg ${mine ? 'cwm-msg--out' : 'cwm-msg--in'}${rich ? ' cwm-msg--rich' : ''}`}
      data-testid={mine ? 'cw-msg-out' : 'cw-msg-in'}
    >
      <div className="cwm-msg__wrap">
        <Icon
          name={
            mine
              ? 'ic_connect_message_sender_edge'
              : 'ic_connect_message_receiver_edge'
          }
          size={8}
          className="cwm-msg__edge"
        />
        <div className="cwm-msg__bubble">
          {rich && (
            <div className="cwm-msg__atts">
              {card &&
                (msg.expired ? (
                  <p className="cwm-att__label">No longer available</p>
                ) : (
                  <CardFrame
                    url={attachmentUrl(
                      channelId,
                      msg.message_id,
                      card.attachment_id,
                    )}
                    onOpen={() => onOpenCard(msg)}
                  />
                ))}
              <Attachments channelId={channelId} msg={msg} />
            </div>
          )}
          {msg.unreadable ? (
            <p className="cwm-msg__text cwm-msg__text--note">
              This message couldn&apos;t be decrypted.
            </p>
          ) : mine ? (
            <p className="cwm-msg__text">{text}</p>
          ) : text ? (
            <div
              className="cwm-msg__text cw-md"
              dangerouslySetInnerHTML={{ __html: markdownToHtml(text) }}
            />
          ) : null}
          {mine && listed.length > 0 && (
            <Attachments channelId={channelId} msg={msg} />
          )}
          <p className="cwm-msg__meta">
            <span>{messageTime(msg.timestamp)}</span>
            {mine && msg.status !== 'failed' && (
              <Icon
                name={
                  msg.status === 'sent'
                    ? 'ic_connect_message_read'
                    : 'ic_connect_message_unread'
                }
                size={16}
                className="cwm-msg__tick"
                label={msg.status === 'sent' ? 'Sent' : 'Sending'}
              />
            )}
          </p>
        </div>
      </div>
      {mine && msg.status === 'failed' && (
        <p className="cwm-msg__failed">
          Fail to send message{msg.error ? `: ${msg.error}` : ''}{' '}
          <button type="button" onClick={() => onRetry(msg)}>
            Retry
          </button>
        </p>
      )}
    </li>
  );
}

/** The toolbar's overflow menu (ConnectMessageFragment.setupMenuItems): Unsubscribe / Resubscribe. */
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
    <div ref={root} className="cwm-menu">
      <button
        type="button"
        className="cwa-toolbar__action"
        aria-label="More options"
        aria-haspopup="menu"
        aria-expanded={open}
        disabled={disabled}
        onClick={() => setOpen((o) => !o)}
      >
        <Icon name="md_more_vert" />
      </button>
      {open && (
        <div role="menu" className="cwm-menu__popup">
          <button
            type="button"
            role="menuitem"
            className="cwm-menu__item"
            onClick={() => {
              setOpen(false);
              onPick();
            }}
          >
            {consented ? 'Unsubscribe' : 'Resubscribe'}
          </button>
        </div>
      )}
    </div>
  );
}

/**
 * The Unsubscribe / Resubscribe dialog (CustomThreeButtonAlertDialog,
 * custom_three_button_alert_dialog.xml; strings connect_messaging_(un|re)subscribe_dialog_*).
 */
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
  const ref = useRef<HTMLDialogElement | null>(null);
  useEffect(() => {
    const d = ref.current;
    if (d && !d.open && typeof d.showModal === 'function') d.showModal();
  }, []);
  return (
    <dialog
      ref={ref}
      className="cwm-dialog"
      aria-labelledby="cwm-dialog-title"
      onCancel={(e) => {
        e.preventDefault();
        onCancel();
      }}
      data-testid="cw-consent-dialog"
    >
      <div className="cwm-dialog__head">
        <h2 id="cwm-dialog-title" className="cwm-dialog__title">
          {turnOn ? `Resubscribe to ${name}` : `Unsubscribe from ${name}`}
        </h2>
        <button
          type="button"
          className="cwm-dialog__close"
          aria-label="Close"
          onClick={onCancel}
        >
          <Icon name="ic_connect_close" size={25} color="#AFAFAF" />
        </button>
      </div>
      <p className="cwm-dialog__body">
        {turnOn
          ? `Are you sure you want to resubscribe to the ${name} messaging channel?`
          : 'Are you sure you want to unsubscribe from this channel? You will no longer receive messages from this opportunity.'}
      </p>
      <div className="cwm-dialog__buttons">
        <button
          type="button"
          className="cwm-dialog__btn cwm-dialog__btn--cancel"
          onClick={onCancel}
        >
          Cancel
        </button>
        <button
          type="button"
          className={`cwm-dialog__btn ${turnOn ? 'cwm-dialog__btn--on' : 'cwm-dialog__btn--off'}`}
          disabled={busy}
          onClick={onConfirm}
          data-testid="cw-consent-confirm"
        >
          {turnOn ? 'Resubscribe' : 'Unsubscribe'}
        </button>
      </div>
    </dialog>
  );
}

export function Conversation({ config, client }: Props) {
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
  const [toast, showToast] = useToast();
  const [viewing, setViewing] = useState<Message | null>(null);
  const lastCount = useRef(0);
  const input = useRef<HTMLTextAreaElement | null>(null);
  // The input grows to its lines inside the 50dp pill and stays centred, as etMessage does.
  useLayoutEffect(() => {
    const el = input.current;
    if (!el) return;
    el.style.height = '0';
    el.style.height = `${el.scrollHeight}px`;
  }, [text]);
  const sentAt = useRef<number | null>(null);
  useBadge(unread);
  useScreenClass('cwm-screen--white');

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

  // ConnectMessageFragment.handleConsentUpdate: the result is a Toast either way
  // (connect_messaging_channel_(un|re)subscribe_(success|error)).
  const setConsent = async (consent: boolean) => {
    setBusyConsent(true);
    try {
      const result = await client.consent(channelId, consent);
      setChannel(result.channel);
      setError('');
      showToast(
        consent ? 'Successfully resubscribed' : 'Successfully unsubscribed',
      );
      poller.now();
    } catch {
      showToast(consent ? 'Failed to resubscribe' : 'Failed to unsubscribe');
    } finally {
      setBusyConsent(false);
    }
  };

  // The card viewer is a destination of its own (nav_graph_connect_messaging.xml), so the
  // browser's back closes it as the phone's does.
  const openCard = (m: Message) => {
    window.history.pushState({ cwCard: m.message_id }, '');
    setViewing(m);
  };
  useEffect(() => {
    const onPop = () => setViewing(null);
    window.addEventListener('popstate', onPop);
    return () => window.removeEventListener('popstate', onPop);
  }, []);
  const closeCard = useCallback(() => window.history.back(), []);

  if (gone)
    return (
      <div className="cwm-screen">
        <Toolbar title="Channels" backHref={INBOX_ROUTE} messaging />
        <p className="cwm-empty cwm-empty--channels">
          Sorry, something went wrong, showing all available messaging channels{' '}
          <a href={INBOX_ROUTE}>Channels</a>
        </p>
      </div>
    );

  const consented = !!channel && channel.consent;
  const canSend = consented && !!channel && channel.readable;
  // Leaving a channel keeps what was already read (the app keeps its stored messages on screen);
  // one that was never joined has no key, so nothing in it can be read.
  const visible =
    channel && !channel.consent ? shown.filter((m) => !m.unreadable) : shown;
  const viewingCard =
    viewing && viewing.card && channel
      ? attachmentUrl(
          channel.channel_id,
          viewing.message_id,
          viewing.card.attachment_id,
        )
      : null;
  return (
    <div className="cwm-screen cwm-chat">
      <Toolbar
        title={channel ? channel.name : ''}
        backHref={INBOX_ROUTE}
        titleTestId="cw-channel-name"
        messaging
      >
        {channel && (
          <ChannelMenu
            consented={channel.consent}
            disabled={busyConsent}
            onPick={() => setDialog(true)}
          />
        )}
      </Toolbar>
      <ol ref={list} className="cwm-chat__list" aria-live="polite">
        {visible.map((m) => (
          <Bubble
            key={m.message_id}
            channelId={channel ? channel.channel_id : channelId}
            msg={m}
            onRetry={(msg) => void deliver(msg)}
            onOpenCard={openCard}
          />
        ))}
      </ol>
      <div className="cwm-chat__bottom">
        {error && <Banner text={error} onRetry={() => poller.now()} />}
        {consented && channel && !channel.readable && (
          <Banner
            text={`Labs couldn't get this channel's key from its message server yet, so messages can't be read or sent.${channel.key_problem ? ` (${channel.key_problem})` : ''}`}
            onRetry={() => poller.now()}
          />
        )}
        {channel && !channel.consent ? (
          // setChannelUnsubscribedState: the input, disabled, says so (tap: Resubscribe).
          <button
            type="button"
            className="cwm-compose cwm-compose--off"
            data-testid="cw-consent-prompt"
            disabled={busyConsent}
            onClick={() => setDialog(true)}
          >
            You are not subscribed to this messaging channel.
          </button>
        ) : (
          <form onSubmit={onSend} className="cwm-compose-row">
            <label htmlFor="cw-compose" className="cwm-sr">
              Message
            </label>
            <div className="cwm-compose">
              <textarea
                ref={input}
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
                placeholder="Type message"
                className="cwm-compose__input"
              />
            </div>
            {canSend && text.trim() && (
              <button
                type="submit"
                data-testid="cw-send"
                aria-label="Press here to send message"
                className="cwm-send"
              >
                <Icon name="ic_connect_message_send" size={50} />
              </button>
            )}
          </form>
        )}
      </div>
      <Toast text={toast} />
      {viewing && viewingCard && (
        <CardViewer
          url={viewingCard}
          timestamp={viewing.timestamp}
          onBack={closeCard}
        />
      )}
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

export function InboxApp({ config }: { config: InboxConfig }) {
  const client = useMemo(() => new InboxClient(config), [config]);
  return config.view === 'channel' ? (
    <Conversation config={config} client={client} />
  ) : (
    <InboxList config={config} client={client} />
  );
}
