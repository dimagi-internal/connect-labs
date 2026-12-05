/**
 * Connect Web (connect_labs/connect_web): the form player on the form page, and on the opportunity
 * page the "waiting for Connect" poller after a submission and the Deliver tab's "My work areas".
 * One bundle for all; the maps' Leaflet is a separate chunk loaded only when a map shows.
 */
import React from 'react';
import { createRoot } from 'react-dom/client';

import { Player } from '../connect_web/Player';
import { AIKI_PLAYER } from '../connect_web/aiki/AikiPlayerShell';
import { AikiWorkAreas } from '../connect_web/aiki/AikiMaps';
import { TilesContext, WorkAreasHome } from '../connect_web/maps';
import { tileLayers } from '../connect_web/geo';
import { mountProgress } from '../connect_web/progress';
import type { PlayerConfig } from '../connect_web/api';

function start() {
  const root = document.getElementById('cw-form-player-root');
  const configEl = document.getElementById('cw-player-config');
  if (root && configEl) {
    const config = JSON.parse(configEl.textContent || '{}') as PlayerConfig & {
      surface?: string;
    };
    // The surface draws the player (surfaces.py): Aiki's screens, else CommCare Android's.
    createRoot(root).render(
      config.surface === 'aiki' ? (
        <Player config={config} skin={AIKI_PLAYER} />
      ) : (
        <Player config={config} />
      ),
    );
  }
  const areas = document.getElementById('cw-work-areas-root');
  const areasConfig = document.getElementById('cw-work-areas-config');
  if (areas && areasConfig) {
    const c = JSON.parse(areasConfig.textContent || '{}');
    // The page's surface draws them (base.html's `data-cw-surface`): Aiki's, else Android's.
    const aiki = document.body?.dataset.cwSurface === 'aiki';
    if (typeof c.opportunityId === 'string' && c.opportunityId)
      createRoot(areas).render(
        <TilesContext.Provider value={tileLayers(c.mapboxToken)}>
          {aiki ? (
            <AikiWorkAreas opportunityId={c.opportunityId} />
          ) : (
            <WorkAreasHome opportunityId={c.opportunityId} />
          )}
        </TilesContext.Provider>,
      );
  }
  const banner = document.querySelector<HTMLElement>('[data-cw-progress]');
  if (banner) mountProgress(banner);
}

if (document.readyState === 'loading')
  document.addEventListener('DOMContentLoaded', start);
else start();
