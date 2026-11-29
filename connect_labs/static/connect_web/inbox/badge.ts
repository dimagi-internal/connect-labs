/**
 * The unread badge on the Inbox link in Connect Web's top bar, on every page: polls labs' poll
 * endpoint (which also syncs with PersonalID) at the Inbox pace, paused while the tab is hidden.
 */
import { InboxClient } from './client';
import { badgeText, totalUnread } from './logic';
import { POLL_INTERVAL_MS, Poller } from './poller';

export function setBadge(el: HTMLElement, count: number) {
  const text = badgeText(count);
  el.textContent = text;
  el.hidden = !text;
  const link = el.closest('a');
  if (link)
    link.setAttribute('aria-label', text ? `Inbox, ${count} unread` : 'Inbox');
}

/** Start the badge poller; returns it (the Inbox page drives the badge itself instead). */
export function mountBadge(el: HTMLElement, csrfToken = ''): Poller | null {
  const url = el.dataset.url;
  if (!url) return null;
  const client = new InboxClient({
    csrfToken,
    apiBase: url,
    notificationsUrl: url,
  });
  const poller = new Poller(async () => {
    const result = await client.poll();
    setBadge(el, totalUnread(result.unread));
  }, POLL_INTERVAL_MS);
  poller.start();
  return poller;
}
