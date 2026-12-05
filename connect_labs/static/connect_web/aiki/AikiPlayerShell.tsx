/**
 * Aiki's form player screens (the Aiki surface's `PlayerSkin`, chosen in static/js/connect-web.tsx
 * by `config.surface`): no CommCare home screen — the app opens on its menu (or on the case a
 * `?case=` link names, or the family a `?family=` link names — "Start visit" on Today); a menu is big icon + word tiles; a case list is people (name first, the
 * facts that tell them apart, when they were last visited); a case is a person's page with one
 * "Start visit"; after sending, a celebration that keeps checking with Connect (the progress API,
 * as progress.ts does) until the visit is counted.
 *
 * Presentation only: Player.tsx runs every request, the history and the form (shared with the
 * default surface); the form is AikiForm.tsx. Styles: static/connect_web/aiki/player.css (`akp-`).
 */
import React, { useEffect, useMemo, useState } from 'react';

import { opportunityUrl } from '../api';
import { hasMap, initialView, mapFields, storeView, storedView } from '../geo';
import type { PlayerConfig } from '../api';
import { useMedia } from '../media';
import type { PlayerShellProps, PlayerSkin } from '../Player';
import { pollProgress, takeBaseline } from '../progress';
import { CASES_PER_PAGE, familyParam, visibleColumns } from '../state';
import type { Command, EntityList, Notice } from '../state';
import { AikiForm } from './AikiForm';
import { AikiCaseMap, ViewSwitch } from './AikiMaps';
import { AkIcon } from './icons';
import { t } from './strings';
import {
  avatarTone,
  earnsText,
  initials,
  isDateValue,
  menuIcons,
  personFromRow,
  relativeDay,
  verificationText,
} from './logic';
import type { PayUnit, Verification } from './logic';

/** The worker's Today page (the opportunities page under the Aiki surface). */
export const TODAY_ROUTE = '/connect-web/opportunities/';

/** What the page tells the player about the opportunity (aiki/form_entry.html `#akp-info`). */
export interface AikiInfo {
  currency: string;
  units: PayUnit[];
  user: string;
}

export function readAikiInfo(): AikiInfo {
  const info: AikiInfo = { currency: '', units: [], user: '' };
  if (typeof document === 'undefined') return info;
  const el = document.getElementById('akp-info');
  if (el) {
    info.currency = el.dataset.currency || '';
    info.user = el.dataset.user || '';
  }
  try {
    const units = JSON.parse(
      document.getElementById('akp-units')?.textContent || '[]',
    );
    if (Array.isArray(units)) info.units = units;
  } catch {
    /* no units: nothing said about pay */
  }
  return info;
}

/** Where "home" is for this app: Today for delivery, the opportunity's learning for learn. */
function homeUrl(config: PlayerConfig): string {
  return config.appKind === 'deliver' ? TODAY_ROUTE : opportunityUrl(config);
}

// ---------------------------------------------------------------------------
// Pieces
// ---------------------------------------------------------------------------

function Top({
  title,
  sub,
  onBack,
  backLabel,
  busy,
  actions,
}: {
  title: string;
  sub?: string;
  onBack: () => void;
  backLabel: string;
  busy?: boolean;
  actions?: React.ReactNode;
}) {
  return (
    <header className="ak-top akp-top">
      <button
        type="button"
        className="ak-iconbtn"
        onClick={onBack}
        aria-label={backLabel}
        data-testid="cw-back"
      >
        <AkIcon name="arrow_back" size={28} />
      </button>
      <div className="ak-top__title">
        <h1 className="akp-top__h" data-testid="cw-screen-title">
          {title}
        </h1>
        {sub && <span className="ak-top__sub">{sub}</span>}
      </div>
      {actions}
      {busy && (
        <span
          className="akp-busy"
          role="progressbar"
          aria-label={t('p.loading')}
        />
      )}
    </header>
  );
}

function Avatar({ name, size = 'm' }: { name: string; size?: 'm' | 'l' }) {
  return (
    <span
      className={`akp-avatar akp-avatar--${size} akp-tone-${avatarTone(name)}`}
      aria-hidden="true"
    >
      {initials(name)}
    </span>
  );
}

function NoticeLine({ notice }: { notice?: Notice | null }) {
  if (!notice) return null;
  return (
    <div
      className={`akp-alert${notice.error ? '' : ' akp-alert--info'}`}
      role={notice.error ? 'alert' : 'status'}
    >
      <AkIcon name={notice.error ? 'error' : 'help'} size={24} />
      <p>{notice.message}</p>
    </div>
  );
}

function Loading({ label }: { label?: string }) {
  return (
    <div className="akp-loading" aria-busy="true" aria-live="polite">
      <span className="akp-spinner" aria-hidden="true" />
      <p>{label || t('p.loading_dots')}</p>
      <div className="akp-skeleton" aria-hidden="true">
        <span />
        <span />
        <span />
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Menus
// ---------------------------------------------------------------------------

/** The app's own menu image (the module's or form's `media_image`), else Aiki's icon for it. */
function TileIcon({ c, icon }: { c: Command; icon: string }) {
  const resolve = useMedia();
  const src = resolve(c.imageUri);
  // Which URL failed: an image that can't be loaded gives way to the icon, never to a note.
  const [failed, setFailed] = useState<string | null>(null);
  if (src && failed !== src)
    return (
      <img
        src={src}
        alt=""
        loading="lazy"
        decoding="async"
        className="akp-tile__img"
        data-testid="akp-tile-img"
        onError={() => setFailed(src)}
      />
    );
  return <AkIcon name={icon} size={36} />;
}

function Menu({
  commands,
  busy,
  onSelect,
}: {
  commands: Command[];
  busy: boolean;
  onSelect: (index: number) => void;
}) {
  if (!commands.length) return <p className="akp-empty">{t('p.nothing')}</p>;
  // Short words sit two to a row as big squares; long ones get the row's whole width.
  const grid =
    commands.length > 1 &&
    commands.every((c) => (c.displayText || '').length <= 28);
  const icons = menuIcons(commands);
  return (
    <ul
      className={`akp-tiles${grid ? ' akp-tiles--grid' : ''}`}
      data-testid="cw-menu"
      data-layout={grid ? 'grid' : 'list'}
    >
      {commands.map((c, i) => (
        <li key={c.index}>
          <button
            type="button"
            className={`akp-tile akp-tone-${i % 6}`}
            disabled={busy}
            onClick={() => onSelect(c.index)}
          >
            <span className="akp-tile__icon" aria-hidden="true">
              <TileIcon c={c} icon={icons[i]} />
            </span>
            <span className="akp-tile__text">{c.displayText}</span>
            {c.badgeText && (
              <span className="akp-tile__badge">{c.badgeText}</span>
            )}
            {!grid && (
              <AkIcon name="arrow_forward" size={24} className="akp-tile__go" />
            )}
          </button>
        </li>
      ))}
    </ul>
  );
}

// ---------------------------------------------------------------------------
// People (the case list)
// ---------------------------------------------------------------------------

function People({
  title,
  list,
  search,
  busy,
  onSearch,
  onPage,
  onOpen,
  onAction,
  loadAll,
  notice,
}: {
  title: string;
  list: EntityList;
  search: string;
  busy: boolean;
  onSearch: (text: string) => void;
  onPage: (page: number) => void;
  onOpen: (caseId: string, name: string) => void;
  onAction: (index: number) => void;
  /** The list's first page of up to 100 cases, for the map (as the default surface's). */
  loadAll?: () => Promise<EntityList>;
  notice?: Notice | null;
}) {
  const [query, setQuery] = useState(search);
  useEffect(() => setQuery(search), [search]);
  const now = useMemo(() => new Date(), []);
  const entities = list.entities || [];
  // The map view, as the default surface's case list has it (Screens.tsx): offered when a column
  // holds a location or an area, remembered per device (the same choice on either surface).
  const fields = useMemo(() => mapFields(list), [list]);
  const mappable = hasMap(fields) && !!loadAll;
  const [view, setView] = useState<'map' | 'list'>(() =>
    initialView(mappable, storedView()),
  );
  const showMap = mappable && view === 'map';
  const choose = (v: 'map' | 'list') => {
    setView(v);
    storeView(v);
  };
  // The map's own columns (a boundary ring, a colour) are noise in a row.
  const skip = [fields.boundary, fields.color].filter(
    (c): c is number => c !== null,
  );
  const people = entities.map((e) => personFromRow(list, e, now, skip));
  const page = list.currentPage ?? 0;
  const pages = list.pageCount ?? 0;
  const actions = list.actions || [];
  const noun = (title || t('p.people')).toLowerCase();
  return (
    <div className="akp-people" data-testid="cw-case-list">
      <form
        role="search"
        className="akp-search"
        onSubmit={(e) => {
          e.preventDefault();
          onSearch(query.trim());
        }}
      >
        <label htmlFor="akp-search" className="ak-sr">
          {t('p.search', { noun })}
        </label>
        <AkIcon name="search" size={24} />
        <input
          id="akp-search"
          type="search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder={t('p.search_by_name', { noun })}
          enterKeyHint="search"
          autoComplete="off"
        />
        {query && (
          <button
            type="button"
            className="akp-search__clear"
            aria-label={t('p.clear_search')}
            onClick={() => {
              setQuery('');
              if (search) onSearch('');
            }}
          >
            <AkIcon name="close" size={22} />
          </button>
        )}
      </form>
      {mappable && (
        <div className="akp-viewbar">
          <ViewSwitch
            view={view}
            onChange={choose}
            label={t('p.show_as', { noun })}
          />
        </div>
      )}
      <NoticeLine notice={notice} />
      {list.isMultiSelect && (
        <div className="akp-alert akp-alert--sun">
          <AkIcon name="error" size={24} />
          <p>{t('p.multi')}</p>
        </div>
      )}
      {search && (
        <p className="akp-count" role="status">
          {t('p.results', { search })}
        </p>
      )}
      {showMap && entities.length > 0 ? (
        <AikiCaseMap
          list={list}
          fields={fields}
          shown={visibleColumns(list)}
          loadAll={loadAll!}
          onOpen={onOpen}
          busy={busy}
        />
      ) : people.length === 0 ? (
        <div className="akp-empty">
          <AkIcon name="family" size={48} />
          <p>
            {list.noItemsText || (search ? t('p.no_match') : t('p.nobody'))}
          </p>
        </div>
      ) : (
        <ul className="akp-people__list" aria-label={title}>
          {people.map((p) => (
            <li key={p.id}>
              <button
                type="button"
                className="akp-person"
                disabled={busy}
                onClick={() => onOpen(p.id, p.name)}
              >
                <Avatar name={p.name} />
                <span className="akp-person__main">
                  <span className="akp-person__name">{p.name}</span>
                  {p.facts.length > 0 && (
                    <span className="akp-person__facts">
                      {p.facts.slice(0, 3).map((f, i) => (
                        <span key={i}>
                          <span className="ak-sr">{f.label}: </span>
                          {f.value}
                        </span>
                      ))}
                    </span>
                  )}
                  {p.lastVisit && (
                    <span
                      className={`ak-chip ${p.lastVisit.never ? 'ak-chip--wait' : 'ak-chip--ok'} akp-person__last`}
                    >
                      <AkIcon
                        name={p.lastVisit.never ? 'hourglass' : 'check'}
                        size={16}
                      />
                      {p.lastVisit.never
                        ? t('p.not_visited')
                        : t('p.last_visit', { when: p.lastVisit.text })}
                    </span>
                  )}
                </span>
                <AkIcon
                  name="arrow_forward"
                  size={24}
                  className="akp-person__go"
                />
              </button>
            </li>
          ))}
        </ul>
      )}
      {pages > 1 && !showMap && (
        <nav className="akp-pager" aria-label="Pages">
          <button
            type="button"
            className="ak-btn ak-btn--ghost"
            disabled={busy || page <= 0}
            onClick={() => onPage(page - 1)}
          >
            <AkIcon name="arrow_back" size={22} />
            {t('action.back')}
          </button>
          <span>{t('p.page', { page: page + 1, pages })}</span>
          <button
            type="button"
            className="ak-btn ak-btn--ghost"
            disabled={busy || page + 1 >= pages}
            onClick={() => onPage(page + 1)}
          >
            {t('p.more')}
            <AkIcon name="arrow_forward" size={22} />
          </button>
        </nav>
      )}
      {actions.length > 0 && (
        <div className="akp-sticky">
          {actions.map((a, i) => (
            <button
              key={i}
              type="button"
              className={`ak-btn ak-btn--block${i > 0 ? ' ak-btn--ghost' : ''}`}
              disabled={busy}
              onClick={() => onAction(i)}
            >
              <AkIcon name="person_add" size={24} />
              {a.text || t('p.register_new')}
            </button>
          ))}
        </div>
      )}
      <p className="ak-sr" aria-live="polite">
        {pages > 1
          ? t('p.shown_page', { n: people.length, page: page + 1, pages })
          : t('p.shown', { n: people.length })}
      </p>
    </div>
  );
}

// ---------------------------------------------------------------------------
// A person (a case's details)
// ---------------------------------------------------------------------------

function detailText(value: unknown): string {
  if (value === null || value === undefined || typeof value === 'object')
    return '';
  return String(value).trim();
}

function PersonPage({
  name,
  details,
  busy,
  kind,
  onStart,
}: {
  name: string;
  details: Array<{ title?: string; headers?: string[]; details?: unknown[] }>;
  busy: boolean;
  kind: 'learn' | 'deliver';
  onStart: () => void;
}) {
  const now = useMemo(() => new Date(), []);
  // The first detail's first value is the person's name when the list didn't give one.
  const shownName =
    name || detailText(details[0]?.details?.[0]) || t('p.this_person');
  const sub = detailText(details[0]?.details?.[1]);
  return (
    <div className="akp-personpage" data-testid="cw-case-detail">
      <div className="akp-hero">
        <Avatar name={shownName} size="l" />
        <h1 className="akp-hero__name">{shownName}</h1>
        {sub && <p className="akp-hero__sub">{sub}</p>}
      </div>
      {details.length === 0 && <p className="akp-empty">{t('p.no_details')}</p>}
      {details.map((d, i) => (
        <section
          key={i}
          className="ak-card akp-facts"
          aria-label={d.title || undefined}
        >
          {d.title && <h2 className="akp-facts__title">{d.title}</h2>}
          <dl>
            {(d.headers || []).map((h, j) => {
              const raw = detailText(d.details?.[j]);
              const when = isDateValue(raw) ? relativeDay(raw, now) : '';
              return (
                <div key={j} className="akp-facts__row">
                  <dt>{h}</dt>
                  <dd>
                    {raw ? (when && when !== raw ? `${when}` : raw) : '—'}
                    {when && when !== raw && (
                      <span className="akp-facts__raw">{raw}</span>
                    )}
                  </dd>
                </div>
              );
            })}
          </dl>
        </section>
      ))}
      <div className="akp-sticky">
        <button
          type="button"
          className="ak-btn ak-btn--block akp-start"
          disabled={busy}
          onClick={onStart}
          data-testid="cw-continue"
        >
          <AkIcon
            name={kind === 'deliver' ? 'walk' : 'arrow_forward'}
            size={28}
          />
          {kind === 'deliver' ? t('p.start_visit') : t('work.continue')}
        </button>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Sent: the celebration
// ---------------------------------------------------------------------------

function useVerification(config: PlayerConfig): {
  state: Verification;
  check: number;
  total: number;
} {
  const [state, setState] = useState<Verification>('checking');
  const [check, setCheck] = useState(0);
  const [total, setTotal] = useState(0);
  useEffect(() => {
    const before = takeBaseline(config.opportunityId);
    const base = config.api?.progress;
    if (!before || !base) {
      setState('unknown');
      return undefined;
    }
    let live = true;
    void pollProgress({
      url: `${base}${base.includes('?') ? '&' : '?'}kind=${config.appKind}`,
      kind: config.appKind,
      before,
      onCheck: (n, t) => {
        if (!live) return;
        setCheck(n);
        setTotal(t);
      },
    }).then((result) => live && setState(result));
    return () => {
      live = false;
    };
  }, [config]);
  return { state, check, total };
}

function Celebration({
  message,
  config,
  person,
  info,
  onAnother,
}: {
  message: string;
  config: PlayerConfig;
  person: string;
  info: AikiInfo;
  onAnother: () => void;
}) {
  const { state, check, total } = useVerification(config);
  const deliver = config.appKind === 'deliver';
  const status = verificationText(state, config.appKind);
  const earns = deliver ? earnsText(info.units, info.currency) : '';
  return (
    <div className="akp-done" role="status" data-testid="cw-submitted-screen">
      <div className="akp-done__burst" aria-hidden="true">
        <span className="akp-done__ring">
          <AkIcon name="check" size={64} />
        </span>
        {Array.from({ length: 10 }, (_, i) => (
          <i key={i} className={`akp-done__dot akp-done__dot--${i}`} />
        ))}
      </div>
      <h1 className="akp-done__title">
        {deliver ? t('p.visit_sent') : t('p.lesson_done')}
      </h1>
      {person && <p className="akp-done__who">{t('p.for', { person })}</p>}

      <div
        className={`ak-card akp-verify akp-verify--${state}`}
        data-testid="akp-verify"
        data-state={state}
      >
        <span className="akp-verify__icon" aria-hidden="true">
          {state === 'checking' ? (
            <span className="akp-spinner akp-spinner--small" />
          ) : (
            <AkIcon
              name={state === 'processed' ? 'check_circle' : 'hourglass'}
              size={28}
            />
          )}
        </span>
        <div className="ak-grow">
          <p className="akp-verify__title">{status.title}</p>
          <p className="akp-verify__body">{status.body}</p>
          {state === 'checking' && total > 0 && (
            <p className="akp-verify__check">
              {t('p.check', { check, total })}
            </p>
          )}
        </div>
      </div>

      {earns && (
        <div className="ak-card akp-earns">
          <span className="akp-earns__icon" aria-hidden="true">
            <AkIcon name="money" size={26} />
          </span>
          <p>{earns}</p>
        </div>
      )}
      {message && <p className="akp-done__msg">{message}</p>}

      <div className="akp-done__actions">
        <a
          href={homeUrl(config)}
          className="ak-btn ak-btn--block"
          data-testid="akp-home"
        >
          <AkIcon name="home" size={24} />
          {deliver ? t('action.back_today') : t('cta.back_learning')}
        </a>
        <button
          type="button"
          className="ak-btn ak-btn--ghost ak-btn--block"
          onClick={onAnother}
        >
          <AkIcon name="add" size={24} />
          {deliver ? t('p.another') : t('p.open_lessons')}
        </button>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// The shell
// ---------------------------------------------------------------------------

function ErrorScreen({
  message,
  code,
  retryable,
  canGoBack,
  onRetry,
  onBack,
  home,
}: {
  message: string;
  code: string;
  retryable: boolean;
  canGoBack: boolean;
  onRetry: () => void;
  onBack: () => void;
  home: string;
}) {
  return (
    <div className="akp-problem" role="alert" data-testid="cw-player-error">
      <span className="akp-problem__icon" aria-hidden="true">
        <AkIcon name="error" size={48} />
      </span>
      <h1 className="akp-problem__title">
        {code === 'ENGINE_NOT_CONFIGURED'
          ? t('p.no_engine')
          : code === 'NETWORK'
            ? t('p.no_connection')
            : t('p.didnt_work')}
      </h1>
      <p className="akp-problem__body">{message}</p>
      <div className="akp-problem__actions">
        {retryable && (
          <button
            type="button"
            className="ak-btn ak-btn--block"
            onClick={onRetry}
          >
            <AkIcon name="sync" size={24} />
            {t('action.try_again')}
          </button>
        )}
        {canGoBack && (
          <button
            type="button"
            className="ak-btn ak-btn--ghost ak-btn--block"
            onClick={onBack}
          >
            <AkIcon name="arrow_back" size={24} />
            {t('p.go_back')}
          </button>
        )}
        <a href={home} className="ak-btn ak-btn--ghost ak-btn--block">
          <AkIcon name="home" size={24} />
          {t('action.back_today')}
        </a>
      </div>
    </div>
  );
}

export function AikiShell(props: PlayerShellProps) {
  const { config, screen, busy, canGoBack, go, back } = props;
  const info = useMemo(readAikiInfo, []);
  // The person a visit is for: the case row tapped (or, from a `?case=` link, the details' name;
  // from a `?family=` link, the family's name).
  const [person, setPerson] = useState(
    () =>
      (typeof window !== 'undefined' &&
        familyParam(window.location.search)?.name) ||
      '',
  );
  const home = homeUrl(config);
  const leave = () => {
    window.location.href = home;
  };
  const up = () => (canGoBack ? back() : leave());

  // Up from the root menu is CommCare's home screen on the phone; Aiki has none, so it's the
  // menu again (or Today, from the top bar).
  useEffect(() => {
    if (screen.kind === 'home') props.restart();
  }, [screen.kind]); // eslint-disable-line react-hooks/exhaustive-deps

  const sub = config.opportunityName;
  const title =
    screen.kind === 'form'
      ? screen.form.title
      : 'title' in screen && screen.title
        ? screen.title
        : config.appName;

  const offline = !props.online && (
    <div className="akp-offline" role="status" data-testid="cw-offline">
      <AkIcon name="error" size={20} />
      {t('p.offline')}
    </div>
  );

  const syncButton = (
    <button
      type="button"
      className="ak-iconbtn"
      aria-label={t('p.sync')}
      onClick={props.sync}
      disabled={busy}
      data-testid="akp-sync"
    >
      <AkIcon name="sync" size={26} />
    </button>
  );

  let body: React.ReactNode = null;
  let top: React.ReactNode = (
    <Top
      title={title}
      sub={sub}
      onBack={up}
      backLabel={canGoBack ? t('action.back') : t('action.back_today')}
      busy={busy}
    />
  );
  switch (screen.kind) {
    case 'home':
    case 'loading':
      body = (
        <Loading label={screen.kind === 'loading' ? screen.label : undefined} />
      );
      top = (
        <Top
          title={config.appName}
          sub={sub}
          onBack={leave}
          backLabel={t('action.back_today')}
        />
      );
      break;
    case 'error':
      body = (
        <ErrorScreen
          message={screen.message}
          code={screen.code}
          retryable={screen.retryable}
          canGoBack={canGoBack}
          onRetry={props.retry}
          onBack={back}
          home={home}
        />
      );
      top = (
        <Top
          title={config.appName}
          sub={sub}
          onBack={up}
          backLabel={t('action.back')}
        />
      );
      break;
    case 'menu':
      top = (
        <Top
          title={title}
          sub={sub}
          onBack={up}
          backLabel={canGoBack ? t('action.back') : t('action.back_today')}
          busy={busy}
          actions={syncButton}
        />
      );
      body = (
        <>
          <NoticeLine notice={screen.notice} />
          <p className="akp-ask">
            {canGoBack ? t('p.choose_one') : t('p.what_do')}
          </p>
          <Menu
            commands={screen.commands}
            busy={busy}
            onSelect={(i) => void go([...screen.selections, String(i)])}
          />
        </>
      );
      break;
    case 'cases':
      top = (
        <Top
          title={title}
          sub={sub}
          onBack={up}
          backLabel={t('action.back')}
          busy={busy}
          actions={syncButton}
        />
      );
      body = (
        <People
          title={screen.title || config.appName}
          list={screen.list}
          search={screen.search}
          busy={busy}
          notice={screen.notice}
          onSearch={(text) =>
            void go(
              screen.selections,
              {
                search_text: text || undefined,
                offset: 0,
                cases_per_page: CASES_PER_PAGE,
              },
              { push: false, search: text },
            )
          }
          onPage={(p) =>
            void go(
              screen.selections,
              {
                search_text: screen.search || undefined,
                offset: p * CASES_PER_PAGE,
                cases_per_page: CASES_PER_PAGE,
              },
              { push: false, search: screen.search },
            )
          }
          onAction={(i) => {
            setPerson('');
            void go([...screen.selections, `action ${i}`]);
          }}
          loadAll={props.loadAll}
          onOpen={(caseId, name) => {
            setPerson(name);
            void props.openCase(
              screen.selections,
              caseId,
              screen.title,
              screen.list.hasDetails !== false,
            );
          }}
        />
      );
      break;
    case 'detail': {
      const name = person || detailText(screen.details[0]?.details?.[0]);
      top = (
        <Top
          title={screen.title || t('p.details')}
          sub={sub}
          onBack={up}
          backLabel={t('action.back')}
          busy={busy}
        />
      );
      body = (
        <PersonPage
          name={name}
          details={screen.details}
          busy={busy}
          kind={config.appKind}
          onStart={() => {
            if (name && !person) setPerson(name);
            void go([...screen.selections, screen.caseId]);
          }}
        />
      );
      break;
    }
    case 'unsupported':
      body = (
        <div
          className="akp-alert akp-alert--sun"
          data-testid="cw-unsupported-screen"
        >
          <AkIcon name="error" size={24} />
          <p>{screen.message}</p>
        </div>
      );
      break;
    case 'form':
      return (
        <div className="akp-player" data-testid="cw-player" data-screen="form">
          {offline}
          {props.renderForm({ person })}
          <Toast message={props.toast} />
        </div>
      );
    case 'submitted':
      top = null;
      body = (
        <Celebration
          message={screen.message}
          config={config}
          person={person}
          info={info}
          onAnother={() => {
            setPerson('');
            props.restart();
          }}
        />
      );
      break;
    default:
      break;
  }

  return (
    <div
      className="akp akp-player"
      data-testid="cw-player"
      data-screen={screen.kind}
    >
      {top}
      <h2 ref={props.headingRef} tabIndex={-1} className="ak-sr">
        {title}
      </h2>
      {offline}
      <div className="akp-body">{body}</div>
      <Toast message={props.toast} />
    </div>
  );
}

function Toast({ message }: { message: string }) {
  if (!message) return null;
  return (
    <div role="status" className="akp-toast" data-testid="cw-toast">
      {message}
    </div>
  );
}

/** The Aiki surface's look for the player (static/js/connect-web.tsx). */
export const AIKI_PLAYER: PlayerSkin = {
  startAtMenu: true,
  opensFamilies: true,
  Shell: AikiShell,
  Form: AikiForm,
};
