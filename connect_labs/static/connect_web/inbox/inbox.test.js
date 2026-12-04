// @vitest-environment happy-dom
// The Inbox's client, poller and pure logic (static/connect_web/inbox).
import { describe, expect, it, vi } from 'vitest';

import { setBadge } from './badge';
import { attachmentUrl, InboxClient } from './client';
import {
  attachmentKind,
  badgeText,
  CARD_MAX_HEIGHT,
  CARD_MIN_HEIGHT,
  cardHeight,
  cardInline,
  cardViewerTitle,
  channelPreview,
  channelTime,
  listedAttachments,
  messageTime,
  notificationIcon,
  notificationTime,
  mergeOutbox,
  nearBottom,
  followUpMs,
  FOLLOW_UP_MS,
  AWAIT_REPLY_MS,
  newMessageId,
  optimistic,
  shortTime,
  sizeLabel,
  totalUnread,
} from './logic';
import { MAX_BACKOFF_MS, nextDelay, Poller } from './poller';

function fakeDeps() {
  const timers = [];
  let hidden = false;
  let listener = null;
  return {
    timers,
    setHidden(value) {
      hidden = value;
      if (listener) listener();
    },
    deps: {
      setTimeout: (fn, ms) => {
        const t = { fn, ms, cleared: false };
        timers.push(t);
        return t;
      },
      clearTimeout: (t) => {
        if (t) t.cleared = true;
      },
      isHidden: () => hidden,
      onVisibilityChange: (fn) => {
        listener = fn;
        return () => {
          listener = null;
        };
      },
    },
    pending() {
      return timers.filter((t) => !t.cleared && !t.fired);
    },
    async fire() {
      const t = this.pending()[0];
      t.fired = true;
      t.fn();
      await new Promise((r) => setTimeout(r, 0));
    },
  };
}

const flush = () => new Promise((r) => setTimeout(r, 0));

describe('poller', () => {
  it('backs off exponentially, capped, and resets after a success', () => {
    expect(nextDelay(15000, 0)).toBe(15000);
    expect(nextDelay(15000, 1)).toBe(30000);
    expect(nextDelay(15000, 2)).toBe(60000);
    expect(nextDelay(15000, 10)).toBe(MAX_BACKOFF_MS);
  });

  it('polls at once, then on the interval, backing off while it fails', async () => {
    const f = fakeDeps();
    let fail = true;
    const task = vi.fn(async () => {
      if (fail) throw new Error('down');
    });
    const p = new Poller(task, 1000, f.deps);
    p.start();
    await flush();
    expect(task).toHaveBeenCalledTimes(1);
    expect(f.pending()[0].ms).toBe(2000); // one failure
    await f.fire();
    expect(f.pending()[0].ms).toBe(4000);
    fail = false;
    await f.fire();
    expect(p.failures).toBe(0);
    expect(f.pending()[0].ms).toBe(1000);
    p.stop();
    expect(f.pending()).toHaveLength(0);
  });

  it('makes no request while the tab is hidden, and polls at once when it comes back', async () => {
    const f = fakeDeps();
    const task = vi.fn(async () => {});
    const p = new Poller(task, 1000, f.deps);
    p.start();
    await flush();
    f.setHidden(true);
    expect(f.pending()).toHaveLength(0);
    await flush();
    expect(task).toHaveBeenCalledTimes(1);
    f.setHidden(false);
    await flush();
    expect(task).toHaveBeenCalledTimes(2);
    expect(f.pending()).toHaveLength(1);
    p.stop();
  });

  it('never runs two polls at once', async () => {
    const f = fakeDeps();
    let release;
    const task = vi.fn(
      () =>
        new Promise((r) => {
          release = r;
        }),
    );
    const p = new Poller(task, 1000, f.deps);
    p.start();
    p.now();
    p.now();
    expect(task).toHaveBeenCalledTimes(1);
    release();
    await flush();
    p.stop();
  });
});

describe('logic', () => {
  it('counts and labels unread', () => {
    expect(totalUnread({ messages: 2, notifications: 3 })).toBe(5);
    expect(totalUnread(null)).toBe(0);
    expect(badgeText(0)).toBe('');
    expect(badgeText(7)).toBe('7');
    expect(badgeText(250)).toBe('99+');
  });

  it('keeps what this tab is sending until the server has it, in time order', () => {
    const server = [
      { message_id: 'a', timestamp: '2026-11-28T10:00:00Z', direction: 'in' },
      { message_id: 'b', timestamp: '2026-11-28T10:05:00Z', direction: 'out' },
    ];
    const local = [
      { ...optimistic('b', 'dup', new Date('2026-11-28T10:05:00Z')) },
      optimistic('c', 'new', new Date('2026-11-28T10:06:00Z')),
    ];
    const merged = mergeOutbox(server, local);
    expect(merged.map((m) => m.message_id)).toEqual(['a', 'b', 'c']);
    expect(merged[1]).toBe(server[1]); // the server's copy wins
    expect(merged[2].status).toBe('sending');
  });

  it('makes uuids for sends', () => {
    const id = newMessageId();
    expect(id).toMatch(/^[0-9a-f-]{36}$/);
    expect(newMessageId()).not.toBe(id);
  });

  it('shows only safe image types inline', () => {
    expect(attachmentKind('image/png')).toBe('image');
    expect(attachmentKind('image/svg+xml')).toBe('file');
    expect(attachmentKind('audio/mpeg')).toBe('audio');
    expect(attachmentKind('video/mp4')).toBe('video');
    expect(attachmentKind('text/html')).toBe('file');
    expect(sizeLabel(2048)).toBe('2 KB');
  });
});

describe('shortTime', () => {
  const now = new Date(2026, 11, 3, 12, 0);

  it('shows a morning time without a leading zero', () => {
    const today = shortTime(new Date(2026, 11, 3, 9, 5).toISOString(), now);
    expect(today).toMatch(/^9:05/);
    const thisWeek = shortTime(new Date(2026, 11, 1, 7, 30).toISOString(), now);
    expect(thisWeek).toMatch(/^\S+ 7:30/);
  });

  it('shows an older message by its date, and nothing for a bad time', () => {
    expect(shortTime(new Date(2026, 10, 3, 9, 5).toISOString(), now)).toMatch(
      /3/,
    );
    expect(shortTime('not a time', now)).toBe('');
  });
});

describe('client', () => {
  const config = { csrfToken: 'csrf-1' };

  it('builds labs routes and sends the CSRF token', async () => {
    const calls = [];
    const fetchImpl = async (url, init) => {
      calls.push({ url, init });
      return new Response(
        JSON.stringify({ message: { message_id: 'm1', status: 'sent' } }),
        { status: 200 },
      );
    };
    const client = new InboxClient(config, fetchImpl);
    await client.send('chan 1', 'hello', 'm1');
    expect(calls[0].url).toBe('/connect-web/api/messages/chan%201/send/');
    expect(calls[0].init.method).toBe('POST');
    expect(calls[0].init.headers['X-CSRFToken']).toBe('csrf-1');
    expect(JSON.parse(calls[0].init.body)).toEqual({
      text: 'hello',
      message_id: 'm1',
    });
    await client.consent('c', true);
    expect(calls[1].url).toBe('/connect-web/api/messages/c/consent/');
    expect(attachmentUrl('c', 'm', 'a')).toBe(
      '/connect-web/api/messages/c/m/attachments/a/',
    );
  });

  it("turns labs' error body and a network failure into ApiErrors", async () => {
    const refused = new InboxClient(
      config,
      async () =>
        new Response(
          JSON.stringify({
            error: {
              code: 'NO_CONSENT',
              message: 'Turn it on',
              retryable: false,
            },
          }),
          { status: 409 },
        ),
    );
    await expect(refused.send('c', 'x', 'm')).rejects.toMatchObject({
      code: 'NO_CONSENT',
      status: 409,
    });
    const offline = new InboxClient(config, async () => {
      throw new TypeError('failed');
    });
    await expect(offline.poll()).rejects.toMatchObject({
      code: 'NETWORK',
      retryable: true,
    });
  });
});

describe('badge', () => {
  it('shows the count, hides at zero and labels the link', () => {
    document.body.innerHTML =
      '<a aria-label="Inbox"><span data-cw-inbox-badge hidden></span></a>';
    const el = document.querySelector('[data-cw-inbox-badge]');
    setBadge(el, 3);
    expect(el.textContent).toBe('3');
    expect(el.hidden).toBe(false);
    expect(el.closest('a').getAttribute('aria-label')).toBe('Inbox, 3 unread');
    setBadge(el, 0);
    expect(el.hidden).toBe(true);
  });
});

describe('cards', () => {
  it('reads only the card frame height message, clamped', () => {
    expect(cardHeight({ type: 'cw-card-height', height: 312.4 })).toBe(313);
    expect(cardHeight({ type: 'cw-card-height', height: 5 })).toBe(
      CARD_MIN_HEIGHT,
    );
    expect(cardHeight({ type: 'cw-card-height', height: 1e9 })).toBe(
      CARD_MAX_HEIGHT,
    );
    expect(cardHeight({ type: 'cw-card-height', height: 'x' })).toBeNull();
    expect(cardHeight({ type: 'cw-card-height', height: -1 })).toBeNull();
    expect(cardHeight({ type: 'other', height: 300 })).toBeNull();
    expect(cardHeight('cw-card-height')).toBeNull();
    expect(cardHeight(null)).toBeNull();
  });

  it("lists every attachment but the card's own page", () => {
    const page = { id: 'p', name: 'index.html', type: 'text/html', size: 9 };
    const photo = { id: 'q', name: 'a.png', type: 'image/png', size: 9 };
    const card = { attachments: [page, photo], card: { attachment_id: 'p' } };
    expect(listedAttachments(card)).toEqual([photo]);
    expect(listedAttachments({ attachments: [page], card: null })).toEqual([
      page,
    ]);
    expect(listedAttachments({ attachments: [page] })).toEqual([page]);
  });

  it('cuts a card off at 60% of the window, as the app does (#4045)', () => {
    expect(cardInline(300, 915)).toEqual({ height: 300, cutOff: false });
    expect(cardInline(549, 915)).toEqual({ height: 549, cutOff: false });
    expect(cardInline(1200, 915)).toEqual({ height: 549, cutOff: true });
    expect(cardInline(10, 0)).toEqual({ height: 1, cutOff: true });
  });

  it("titles the card viewer with the message's date and time", () => {
    const now = new Date(2026, 11, 4, 12, 0);
    expect(
      cardViewerTitle(new Date(2026, 10, 28, 10, 1).toISOString(), now),
    ).toBe('Nov 28, 10:01 AM');
    expect(cardViewerTitle(new Date(2025, 0, 2, 0, 5).toISOString(), now)).toBe(
      'Jan 2, 2025, 12:05 AM',
    );
    expect(
      cardViewerTitle(new Date(2026, 5, 9, 16, 44).toISOString(), now),
    ).toBe('Jun 9, 4:44 PM');
    expect(cardViewerTitle('nope', now)).toBe('');
  });

  it('a message the worker is sending is never a card', () => {
    const m = optimistic('id-1', 'hi');
    expect(m.card).toBeNull();
    expect(m.format).toBe('');
  });
});

describe('nearBottom', () => {
  it('is true at the end of the page and within the slack', () => {
    expect(nearBottom(2000, 1200, 800)).toBe(true);
    expect(nearBottom(2000, 1100, 800)).toBe(true);
  });

  it('is false when the reader has scrolled up', () => {
    expect(nearBottom(2000, 600, 800)).toBe(false);
  });
});

describe('followUpMs', () => {
  it('polls again soon while labs is syncing', () => {
    expect(followUpMs({ syncing: true })).toBe(FOLLOW_UP_MS);
  });

  it('polls soon after a send until a reply comes, for a while', () => {
    const now = 1_000_000;
    expect(followUpMs({ sentAt: now - 5_000, replied: false, now })).toBe(
      FOLLOW_UP_MS,
    );
    expect(followUpMs({ sentAt: now - 5_000, replied: true, now })).toBeNull();
    expect(
      followUpMs({ sentAt: now - AWAIT_REPLY_MS - 1, replied: false, now }),
    ).toBeNull();
  });

  it('keeps the usual pace otherwise', () => {
    expect(followUpMs({})).toBeNull();
    expect(followUpMs({ syncing: false, sentAt: null })).toBeNull();
  });
});

describe('the Android app formats', () => {
  it('times a message dd/MM/yy HH:mm (FORMAT_HUMAN_READABLE_SHORT)', () => {
    expect(messageTime(new Date(2026, 10, 28, 9, 5).toISOString())).toBe(
      '28/11/26 09:05',
    );
    expect(messageTime('nope')).toBe('');
  });

  it('times a channel HH:mm today, else "dd MMM, yyyy"', () => {
    const now = new Date(2026, 11, 4, 15, 0);
    expect(channelTime(new Date(2026, 11, 4, 8, 7).toISOString(), now)).toBe(
      '08:07',
    );
    expect(channelTime(new Date(2026, 10, 28, 8, 7).toISOString(), now)).toBe(
      '28 Nov, 2026',
    );
  });

  it('previews the first line, cut at 25 characters', () => {
    expect(channelPreview('Short one\nsecond line')).toBe('Short one');
    expect(channelPreview('Please confirm the payment in the app')).toBe(
      'Please confirm the pay...',
    );
    expect(channelPreview('x'.repeat(25))).toBe('x'.repeat(25));
  });

  it('times a notification as the app does', () => {
    const now = new Date(2026, 11, 4, 15, 0);
    const ago = (ms) => new Date(now.getTime() - ms).toISOString();
    expect(notificationTime(ago(20_000), now)).toBe('Just now');
    expect(notificationTime(ago(5 * 60_000), now)).toBe('5 minutes ago');
    expect(notificationTime(ago(3 * 3_600_000), now)).toBe('3 hours ago');
    expect(notificationTime(ago(30 * 3_600_000), now)).toMatch(/^Yesterday /);
  });

  it("picks a notification's icon by its action", () => {
    expect(notificationIcon('ccc_payment')).toBe('ic_dollar_payment_pn');
    expect(notificationIcon('ccc_message')).toBe('ic_chat_bubble_outline');
    expect(notificationIcon('ccc_learn_progress')).toBe('ic_connect_learning');
    expect(notificationIcon('other')).toBeNull();
  });
});
