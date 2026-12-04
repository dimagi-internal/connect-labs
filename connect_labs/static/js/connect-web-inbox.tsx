/**
 * Connect Web's Inbox page (connect_labs/connect_web/inbox.py): the channel list, the activity
 * list and a conversation. It keeps the top bar's unread badge current itself.
 */
import React from 'react';
import { createRoot } from 'react-dom/client';

import type { InboxConfig } from '../connect_web/inbox/client';
import { InboxApp } from '../connect_web/inbox/Inbox';
import { AikiInbox } from '../connect_web/aiki/AikiInbox';

function start() {
  const root = document.getElementById('cw-inbox-root');
  const configEl = document.getElementById('cw-inbox-config');
  if (!root || !configEl) return;
  const config = JSON.parse(configEl.textContent || '{}') as InboxConfig & {
    surface?: string;
  };
  // The surface draws the inbox (surfaces.py): Aiki's messages, else the Android app's.
  createRoot(root).render(
    config.surface === 'aiki' ? (
      <AikiInbox config={config} />
    ) : (
      <InboxApp config={config} />
    ),
  );
}

if (document.readyState === 'loading')
  document.addEventListener('DOMContentLoaded', start);
else start();
