/**
 * Aiki's maps: the case list's map view (People), the location question's map picker (GeoMoment)
 * and Today's "My work areas". The same maps as connect-default's (maps.tsx / mapview.tsx): the
 * same data hooks, the same Leaflet drawing and the same behaviour (what is loaded, what a tap
 * selects, "Open", "Use this point" answering as the phone's picker does); only the look is
 * Aiki's: its palette, Noto Sans, round pins with a ring, the selected person or area as an Aiki
 * card, a segmented Map / List switch and status chips. Styles: aiki.css (`akmap-`).
 */
import React, { Suspense, useContext, useMemo, useState } from 'react';

import { openCaseUrl } from '../api';
import { pickedAnswer } from '../geo';
import type { LatLon, MapFields } from '../geo';
import {
  FeatureMap,
  MapBoundary,
  MAP_CASES,
  PointPickerMap,
  statusCounts,
  TilesContext,
  useCaseMap,
  useFix,
  usePointPicker,
  useWorkAreas,
  workAreaFeatures,
} from '../maps';
import type { FixWords, WorkArea } from '../maps';
import type { MapLook } from '../mapview';
import type { EntityList } from '../state';
import { AkIcon } from './icons';
import { avatarTone, initials, personFromRow } from './logic';
import { t } from './strings';

// ---------------------------------------------------------------------------
// The look
// ---------------------------------------------------------------------------

/** Aiki's palette (aiki.css `--ak-*`), for what Leaflet draws itself. */
export const AK = {
  brand: '#0b6e4f',
  ink: '#1d1b16',
  sky: '#1f5fbf',
  sun: '#f2a516',
  alert: '#b3261e',
  ember: '#c25e00',
  ink3: '#6b6558',
  stone: '#a39d90',
};

/** A round-headed pin with a white ring and a white heart: bigger than the phone's, for a thumb. */
const aikiPin = (color: string, size: number) =>
  `<svg viewBox="0 0 32 32" width="${size}" height="${size}" aria-hidden="true"><path d="M16 2.5c-6.1 0-11 4.8-11 10.8 0 7.6 9.4 15.4 10 15.9.6.4 1.4.4 2 0 .6-.5 10-8.3 10-15.9C27 7.3 22.1 2.5 16 2.5z" fill="${color}" stroke="#fff" stroke-width="2.5"/><circle cx="16" cy="13.2" r="4.2" fill="#fff"/></svg>`;

export const AIKI_LOOK: MapLook = {
  pin: AK.brand,
  selected: AK.ink,
  pickPin: AK.alert,
  pinSize: 34,
  selectedPinSize: 44,
  pinSvg: aikiPin,
  clusterStyle: (size) =>
    `display:flex;width:${size}px;height:${size}px;align-items:center;justify-content:center;border-radius:9999px;background:${AK.brand};border:3px solid #fff;color:#fff;font:800 14px 'Noto Sans',system-ui,sans-serif;box-shadow:0 0 0 5px rgba(11,110,79,.28),0 2px 6px rgba(29,27,22,.25)`,
  fixStroke: AK.sky,
  fixFill: AK.sky,
  labelClass: 'akmap-label',
  frameClass: 'akmap-map',
};

/** A work area's status in Aiki's palette (the statuses of geo.ts; words in strings `wa.*`). */
const AIKI_STATUS: Record<string, string> = {
  NOT_VISITED: AK.sky,
  VISITED: AK.sun,
  EXPECTED_VISIT_REACHED: AK.brand,
  REQUEST_FOR_INACCESSIBLE: AK.ember,
  INACCESSIBLE: AK.alert,
  EXCLUDED: AK.ink3,
  UNASSIGNED: AK.stone,
};

export function aikiAreaStatus(status: unknown): {
  label: string;
  color: string;
} {
  const key = String(status || '').toUpperCase();
  if (key in AIKI_STATUS)
    return { label: t(`wa.${key.toLowerCase()}`), color: AIKI_STATUS[key] };
  return {
    label: key ? key.replace(/_/g, ' ').toLowerCase() : t('wa.unknown'),
    color: AK.ink3,
  };
}

const fixWords = (): FixWords => ({
  unsupported: t('g.unsupported'),
  denied: t('g.denied'),
  notYet: t('g.not_yet'),
});

// ---------------------------------------------------------------------------
// Pieces
// ---------------------------------------------------------------------------

function Loading({ tall }: { tall?: boolean }) {
  return (
    <div
      className={`akmap-map akmap-map--loading${tall ? ' akmap-map--tall' : ''}`}
      aria-busy="true"
    >
      <AkIcon name="map" size={28} />
      {t('map.loading')}
    </div>
  );
}

function Failed({ message }: { message: string }) {
  return (
    <p className="akmap-alert" role="alert">
      <AkIcon name="error" size={22} />
      {message}
    </p>
  );
}

/** A map that may fail to load (its chunk, offline), shown as an Aiki alert, never a blank. */
function Framed({
  tall,
  failed,
  children,
}: {
  tall?: boolean;
  failed?: string;
  children: React.ReactNode;
}) {
  return (
    <MapBoundary failed={<Failed message={failed || t('map.failed')} />}>
      <Suspense fallback={<Loading tall={tall} />}>{children}</Suspense>
    </MapBoundary>
  );
}

function LocateButton({
  active,
  onClick,
  label,
}: {
  active: boolean;
  onClick: () => void;
  label?: string;
}) {
  return (
    <button
      type="button"
      className={`akmap-locate${active ? ' akmap-locate--on' : ''}`}
      aria-pressed={active}
      onClick={onClick}
    >
      <AkIcon name="my_location" size={22} />
      {label || t('map.my_location')}
    </button>
  );
}

/** Map / List, as two halves of one switch. */
export function ViewSwitch({
  view,
  onChange,
  label,
}: {
  view: 'map' | 'list';
  onChange: (v: 'map' | 'list') => void;
  label: string;
}) {
  return (
    <div className="akmap-seg" role="group" aria-label={label}>
      {(['list', 'map'] as const).map((v) => (
        <button
          key={v}
          type="button"
          aria-pressed={view === v}
          onClick={() => onChange(v)}
          data-testid={v === 'map' ? 'cw-view-toggle' : undefined}
        >
          <AkIcon name={v} size={20} />
          {v === 'map' ? t('map.map') : t('map.list')}
        </button>
      ))}
    </div>
  );
}

// ---------------------------------------------------------------------------
// The case list's map (People)
// ---------------------------------------------------------------------------

export function AikiCaseMap({
  list,
  fields,
  shown,
  loadAll,
  onOpen,
  busy,
}: {
  list: EntityList;
  fields: MapFields;
  shown: number[];
  loadAll: () => Promise<EntityList>;
  onOpen: (caseId: string, name: string) => void;
  busy: boolean;
}) {
  const tiles = useContext(TilesContext);
  const { all, failed, features, total, located } = useCaseMap(
    list,
    fields,
    shown,
    loadAll,
  );
  const [selected, setSelected] = useState<string | null>(null);
  const [locating, setLocating] = useState(false);
  const { fix, error: fixError } = useFix(locating, fixWords());
  const now = useMemo(() => new Date(), []);
  const entity = selected
    ? (all?.entities || []).find((e) => e.id === selected)
    : undefined;
  // The map's own columns (a location, a boundary, a colour) say nothing on the card.
  const skip = [fields.location, fields.boundary, fields.color].filter(
    (c): c is number => c !== null,
  );
  const person =
    entity && all ? personFromRow(all, entity, now, skip) : undefined;

  return (
    <div className="akmap" data-testid="cw-case-map">
      {failed ? (
        <Failed message={failed} />
      ) : !all ? (
        <Loading tall />
      ) : (
        <Framed tall>
          <FeatureMap
            markers={features.markers}
            areas={features.areas}
            selectedId={selected}
            onSelect={setSelected}
            tiles={tiles}
            fix={fix}
            look={AIKI_LOOK}
            className="akmap-map--tall"
            clusterTitle={(n) => t('map.people_here', { n })}
            clusterAlt={(n) => t('map.people', { n })}
          />
        </Framed>
      )}
      <div className="akmap-row">
        <p className="akmap-count" aria-live="polite">
          {all
            ? `${t('map.on_map', { n: located.size, total })}${(all.pageCount ?? 0) > 1 ? ` ${t('map.first', { n: MAP_CASES })}` : ''}`
            : t('map.finding_people')}
        </p>
        <LocateButton
          active={locating}
          onClick={() => setLocating((v) => !v)}
        />
      </div>
      {fixError && locating && (
        <p className="akmap-note" role="status">
          {fixError}
        </p>
      )}
      {entity && person && (
        <div
          className="akmap-card akmap-card--picked"
          data-testid="cw-map-selected"
        >
          <div className="akmap-card__head">
            <span
              className={`akmap-avatar akp-tone-${avatarTone(person.name)}`}
              aria-hidden="true"
            >
              {initials(person.name)}
            </span>
            <div className="akmap-card__titles">
              <p className="akmap-card__title">{person.name}</p>
              {person.facts.length > 0 && (
                <p className="akmap-card__sub">
                  {person.facts
                    .slice(0, 3)
                    .map((f) => f.value)
                    .join(' · ')}
                </p>
              )}
            </div>
            <button
              type="button"
              className="akmap-close"
              aria-label={t('action.close')}
              onClick={() => setSelected(null)}
            >
              <AkIcon name="close" size={24} />
            </button>
          </div>
          {person.lastVisit && (
            <span
              className={`ak-chip ${person.lastVisit.never ? 'ak-chip--wait' : 'ak-chip--ok'}`}
            >
              <AkIcon
                name={person.lastVisit.never ? 'hourglass' : 'check'}
                size={16}
              />
              {person.lastVisit.never
                ? t('p.not_visited')
                : t('p.last_visit', { when: person.lastVisit.text })}
            </span>
          )}
          <button
            type="button"
            className="ak-btn ak-btn--block"
            disabled={busy}
            onClick={() => onOpen(entity.id, person.name)}
            data-testid="cw-map-open"
          >
            {t('map.open')}
            <AkIcon name="arrow_forward" size={22} />
          </button>
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// The location question's map picker
// ---------------------------------------------------------------------------

export function AikiGeoPicker({
  initial,
  altitude,
  onUse,
  onCancel,
  busy,
}: {
  initial: LatLon | null;
  altitude: number;
  onUse: (answer: number[]) => void;
  onCancel: () => void;
  busy: boolean;
}) {
  const tiles = useContext(TilesContext);
  const { point, setPoint, recenter, fix, error, toFix } = usePointPicker(
    initial,
    fixWords(),
  );
  return (
    <div className="akmap akmap-picker" data-testid="cw-geo-map">
      <p className="akmap-hint">
        <AkIcon name="pin" size={22} />
        {t('map.pick_hint')}
      </p>
      <Framed>
        <PointPickerMap
          point={point}
          fix={fix}
          onMove={(lat, lon) => setPoint([lat, lon])}
          tiles={tiles}
          recenter={recenter}
          look={AIKI_LOOK}
          className="akmap-map--pick"
          pinTitle={t('map.pin_title')}
          pinAlt={t('map.pin_alt')}
        />
      </Framed>
      <p className="akmap-count" aria-live="polite">
        {fix
          ? t('map.gps', { m: Math.round(fix.accuracy || 0) })
          : error || t('map.finding_gps')}
        {point &&
          ` ${t('map.point', { lat: point[0].toFixed(6), lon: point[1].toFixed(6) })}`}
      </p>
      <button
        type="button"
        className="ak-btn ak-btn--block"
        disabled={!point || busy}
        onClick={() =>
          point && onUse(pickedAnswer(point[0], point[1], altitude))
        }
        data-testid="cw-geo-map-use"
      >
        <AkIcon name="check" size={22} />
        {t('map.use_point')}
      </button>
      <div className="akmap-row">
        <LocateButton
          active={false}
          onClick={toFix}
          label={t('map.move_gps')}
        />
        <button type="button" className="akp-textbtn" onClick={onCancel}>
          {t('action.cancel')}
        </button>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// "My work areas" (Today)
// ---------------------------------------------------------------------------

export function AikiWorkAreas({ opportunityId }: { opportunityId: string }) {
  const { data, error } = useWorkAreas(opportunityId, {
    failed: t('map.areas_failed'),
    wrong: t('m.wrong'),
  });
  const [selected, setSelected] = useState<string | null>(null);
  const [locating, setLocating] = useState(false);
  const [view, setView] = useState<'map' | 'list'>('map');
  const { fix } = useFix(locating, fixWords());
  const tiles = useContext(TilesContext);
  const features = useMemo(
    () => workAreaFeatures(data || [], aikiAreaStatus),
    [data],
  );
  if (error)
    return (
      <p className="akmap-alert" role="status">
        <AkIcon name="error" size={22} />
        {error}
      </p>
    );
  if (data === null)
    return (
      <p className="ak-sr" aria-live="polite">
        {t('map.areas_looking')}
      </p>
    );
  if (!data.length) return null; // no microplanning: nothing to show
  const area = data.find((a) => a.case_id === selected);
  const counts = statusCounts(data, aikiAreaStatus);
  const caseUrl = (id: string) => openCaseUrl(opportunityId, id);
  return (
    <section className="akmap akmap-areas" data-testid="cw-work-areas">
      <div className="akmap-row">
        <h2 className="akmap-title">
          <AkIcon name="map" size={24} />
          {t('map.areas')}
        </h2>
        <ViewSwitch
          view={view}
          onChange={setView}
          label={t('map.areas_show')}
        />
      </div>
      <ul className="akmap-legend" aria-label={t('map.areas_by_status')}>
        {counts.map((c) => (
          <li key={c.status}>
            <span
              className="akmap-dot"
              style={{ background: c.color }}
              aria-hidden="true"
            />
            {c.label}
            <b>{c.count}</b>
          </li>
        ))}
      </ul>
      {view === 'map' ? (
        <>
          <Framed>
            <FeatureMap
              markers={features.markers}
              areas={features.areas}
              selectedId={selected}
              onSelect={setSelected}
              tiles={tiles}
              fix={fix}
              showLabels
              look={AIKI_LOOK}
              className="akmap-map--areas"
              clusterTitle={(n) => t('map.areas_here', { n })}
              clusterAlt={(n) => t('map.areas_n', { n })}
            />
          </Framed>
          <div className="akmap-row akmap-row--end">
            <LocateButton
              active={locating}
              onClick={() => setLocating((v) => !v)}
            />
          </div>
          {area && (
            <AreaCard
              area={area}
              href={caseUrl(area.case_id)}
              onClose={() => setSelected(null)}
            />
          )}
        </>
      ) : (
        <ul className="akmap-list">
          {data.map((a) => (
            <li key={a.case_id}>
              <AreaCard area={a} href={caseUrl(a.case_id)} />
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function AreaCard({
  area,
  href,
  onClose,
}: {
  area: WorkArea;
  href: string;
  onClose?: () => void;
}) {
  const status = aikiAreaStatus(area.status);
  const where = [area.ward, area.lga, area.state].filter(Boolean).join(', ');
  return (
    <div
      className={`akmap-card${onClose ? ' akmap-card--picked' : ''}`}
      data-testid="cw-work-area"
    >
      <div className="akmap-card__head">
        <div className="akmap-card__titles">
          <p className="akmap-card__title">{area.name}</p>
          {where && <p className="akmap-card__sub">{where}</p>}
        </div>
        {onClose && (
          <button
            type="button"
            className="akmap-close"
            aria-label={t('action.close')}
            onClick={onClose}
          >
            <AkIcon name="close" size={24} />
          </button>
        )}
      </div>
      <span className="akmap-status">
        <span
          className="akmap-dot"
          style={{ background: status.color }}
          aria-hidden="true"
        />
        {status.label}
      </span>
      <dl className="akmap-facts">
        <div>
          <dt>{t('map.expected')}</dt>
          <dd>{area.expected_visit_count ?? '—'}</dd>
        </div>
        <div>
          <dt>{t('map.buildings')}</dt>
          <dd>{area.building_count ?? '—'}</dd>
        </div>
      </dl>
      <a
        href={href}
        className="ak-btn ak-btn--block"
        data-testid="cw-work-area-open"
      >
        {t('map.open_app')}
        <AkIcon name="arrow_forward" size={22} />
      </a>
    </div>
  );
}
