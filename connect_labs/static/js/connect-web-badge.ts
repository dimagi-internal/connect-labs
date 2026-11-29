/**
 * The unread badge on the Inbox link in Connect Web's top bar (every Connect Web page but the
 * Inbox itself, which keeps the badge current from its own polls). No React: it is on every page.
 */
import { mountBadge } from '../connect_web/inbox/badge';

function start() {
  const badge = document.querySelector<HTMLElement>('[data-cw-inbox-badge]');
  if (badge) mountBadge(badge);
}

if (document.readyState === 'loading')
  document.addEventListener('DOMContentLoaded', start);
else start();
