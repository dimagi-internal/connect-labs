/**
 * Sprouts on Connect Web (connect_labs/connect_web/views.SproutsPageView): a fully custom UI over
 * the headless API (connect_web/headless.py). Styles: static/connect_web/sprouts/sprouts.css.
 */
import React from 'react';
import { createRoot } from 'react-dom/client';

import { App } from '../connect_web/sprouts/App';
import type { SproutsConfig } from '../connect_web/sprouts/client';

function start() {
  const root = document.getElementById('sp-root');
  const configEl = document.getElementById('sp-config');
  if (!root || !configEl) return;
  const config = JSON.parse(configEl.textContent || '{}') as SproutsConfig;
  createRoot(root).render(<App config={config} />);
}

if (document.readyState === 'loading')
  document.addEventListener('DOMContentLoaded', start);
else start();
