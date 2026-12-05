/**
 * CommCare's own screens before a form, as CommCare Android 2.65 draws them (styles:
 * static/connect_web/connect-default/commcare.css, which cites commcare-android's app/res for each value):
 * the action bar, the CommCare home screen, menus (list or grid), the case list, a case's details.
 */

import React, { useEffect, useMemo, useRef, useState } from 'react';

import { Icon } from './connect-default/Icon';
import icons from './connect-default/icons.json';
import { hasMap, initialView, mapFields, storeView, storedView } from './geo';
import type { CaseView } from './geo';
import { CaseMapPanel } from './maps';
import { MediaImage, useMedia } from './media';
import { visibleColumns } from './state';
import type { Command, EntityList, Notice } from './state';

// ---------------------------------------------------------------------------
// Pieces
// ---------------------------------------------------------------------------

type IconSet = Record<string, { viewBox: string; body: string }>;

/** One of the app's drawables (icons.json) at its own aspect ratio, filling its box. */
export function Drawable({
  name,
  className,
  style,
}: {
  name: string;
  className?: string;
  style?: React.CSSProperties;
}) {
  const icon = (icons as IconSet)[name];
  if (!icon) return null;
  return (
    <svg
      viewBox={icon.viewBox}
      className={className}
      style={style}
      aria-hidden="true"
      focusable="false"
      preserveAspectRatio="xMidYMid meet"
      // Our own file, converted from the app's drawables: no user data reaches it.
      dangerouslySetInnerHTML={{ __html: icon.body }}
    />
  );
}

export interface OverflowItem {
  label: string;
  onSelect: () => void;
  testId?: string;
}

/**
 * CommCare's action bar (appbar_layout / the ActionBar style: 56dp, cc_brand_color, the title in
 * 22sp): the up arrow (or the home screen's drawer button), the screen's title, its action icons
 * and the overflow (⋮) menu. `below` is what sits under it and stays with it (the form's
 * navigation band); `shadow` adds the 12dp universal_drop_shadow.
 */
export function CcToolbar({
  title,
  nav,
  onNav,
  actions,
  overflow,
  busy = false,
  shadow = true,
  below,
  titleSlot,
}: {
  title: string;
  nav: 'back' | 'drawer' | 'none';
  onNav?: () => void;
  actions?: React.ReactNode;
  overflow?: OverflowItem[];
  busy?: boolean;
  shadow?: boolean;
  below?: React.ReactNode;
  /** Replaces the title (the case list's search field). */
  titleSlot?: React.ReactNode;
}) {
  const [menuOpen, setMenuOpen] = useState(false);
  return (
    <div className={`cc-head${shadow ? ' cc-head--shadow' : ''}`}>
      <header className="cwa-toolbar cwa-toolbar--cc cc-toolbar">
        <div className="cwa-toolbar__row">
          {nav === 'back' && (
            <button
              type="button"
              className="cwa-toolbar__nav"
              onClick={onNav}
              aria-label="Navigate up"
              data-testid="cw-back"
            >
              <Icon name="md_arrow_back" />
            </button>
          )}
          {nav === 'drawer' && (
            // base.html's script opens its drawer (#cwa-drawer) for this attribute.
            <button
              type="button"
              className="cwa-toolbar__nav"
              data-cwa-drawer-open
              aria-label="Open navigation drawer"
            >
              <Icon name="md_menu" />
            </button>
          )}
          {titleSlot || (
            <div className="cwa-toolbar__titles">
              <h1 className="cwa-toolbar__title" data-testid="cw-screen-title">
                {title}
              </h1>
            </div>
          )}
          {actions}
          {overflow && overflow.length > 0 && (
            <span style={{ position: 'relative' }}>
              <button
                type="button"
                className="cwa-toolbar__action"
                style={{ width: 40 }}
                aria-label="More options"
                aria-haspopup="menu"
                aria-expanded={menuOpen}
                onClick={() => setMenuOpen((o) => !o)}
                data-testid="cw-overflow"
              >
                <Icon name="md_more_vert" />
              </button>
              {menuOpen && (
                <>
                  <button
                    type="button"
                    className="cc-menu-scrim"
                    aria-label="Close the menu"
                    onClick={() => setMenuOpen(false)}
                  />
                  <div className="cc-popup" role="menu">
                    {overflow.map((item) => (
                      <button
                        key={item.label}
                        type="button"
                        role="menuitem"
                        data-testid={item.testId}
                        onClick={() => {
                          setMenuOpen(false);
                          item.onSelect();
                        }}
                      >
                        {item.label}
                      </button>
                    ))}
                  </div>
                </>
              )}
            </span>
          )}
        </div>
        {busy && (
          <div className="cc-busy" role="progressbar" aria-label="Loading" />
        )}
      </header>
      {below}
    </div>
  );
}

export function Notification({ notice }: { notice?: Notice | null }) {
  if (!notice) return null;
  return (
    <div
      role={notice.error ? 'alert' : 'status'}
      className={`cc-banner-msg${notice.error ? '' : ' cc-banner-msg--info'}`}
    >
      {notice.message}
    </div>
  );
}

// ---------------------------------------------------------------------------
// The CommCare home screen
// ---------------------------------------------------------------------------

/** What the home screen's job card and tiles show (form_entry.html's `cw-cc-home`). */
export interface HomeInfo {
  /** The opportunity's name and description (view_progress_job_card: tv_job_title / description). */
  name?: string;
  description?: string;
  /** Whether the card has the visits row (a deliver app in a job still running). */
  visitsRow?: boolean;
  /** Today's visits (ConnectJobRecord.numberOfDeliveriesToday) and the daily maximum (0: none). */
  visitsToday?: number | null;
  dailyMax?: number | null;
  /** "Complete Project by …" (connect_job_end_date): an ISO date. */
  endDate?: string | null;
  /** "Logged In: …" (home.logged.in.message). */
  user?: string;
}

/** The job card's visits row, as StandardHomeActivityUIController.updateConnectJobProgress builds it
 * and ConnectProgressJobSummaryAdapter draws it: "Daily Visits" `today/max` with a progress bar (green
 * once the maximum is reached), or with no daily maximum "Visits Completed Today" and the count alone.
 * Null when the card has no row, or today's count isn't known yet. */
export function visitsRow(info: HomeInfo): {
  title: string;
  count: string;
  pct: number | null;
  reached: boolean;
} | null {
  const today = info.visitsToday ?? null;
  if (!info.visitsRow || today === null) return null;
  const max = info.dailyMax ?? 0;
  if (max <= 0)
    return {
      title: 'Visits Completed Today', // connect_visits_completed_today
      count: String(today),
      pct: null,
      reached: false,
    };
  return {
    title: 'Daily Visits', // connect_job_tile_daily_visits
    count: `${today}/${max}`,
    pct: Math.min(100, (today / max) * 100),
    reached: today >= max,
  };
}

/** `Dec 31, 2026`, as ConnectJobRecord formats the project's end date. */
export function endDateText(iso: string | null | undefined): string {
  if (!iso || !/^\d{4}-\d{2}-\d{2}/.test(iso)) return '';
  const [y, m, d] = iso.slice(0, 10).split('-').map(Number);
  const months = [
    'Jan',
    'Feb',
    'Mar',
    'Apr',
    'May',
    'Jun',
    'Jul',
    'Aug',
    'Sep',
    'Oct',
    'Nov',
    'Dec',
  ];
  return `${months[m - 1]} ${d}, ${y}`;
}

/** The sync tile's "You last synced with the server: …" (SyncDetailCalculations: a time today). */
export function lastSyncText(when: number | null, now = Date.now()): string {
  if (!when) return 'never'; // home.sync.message.last.never
  const at = new Date(when);
  const time = at.toLocaleTimeString('en-US', {
    hour: 'numeric',
    minute: '2-digit',
    second: '2-digit',
  });
  return new Date(now).toDateString() === at.toDateString()
    ? time
    : `${at.toLocaleDateString('en-US')} ${time}`;
}

/**
 * CommCare's home screen as Android opens it from Connect (home_screen.xml): the job card
 * (view_progress_job_card.xml), the CommCare by Dimagi banner (grid_header_top_banner.xml) and the
 * home tiles (HomeButtons.java: Start, View Job Status, Sync with Server, Log out of CommCare —
 * the strings are android_translatable_strings.txt's home.start / home.connect / home.sync /
 * home.logout).
 */
export function HomeScreen({
  info,
  lastSync,
  busy,
  onStart,
  onJobStatus,
  onSync,
  onLogout,
}: {
  info: HomeInfo;
  lastSync: number | null;
  busy: boolean;
  onStart: () => void;
  onJobStatus: () => void;
  onSync: () => void;
  onLogout: () => void;
}) {
  const visits = visitsRow(info);
  const end = endDateText(info.endDate);
  return (
    <div className="cc-home" data-testid="cw-cc-home">
      {info.name && (
        <section className="cc-jobcard" aria-label="Job">
          <h2 className="cc-jobcard__title">{info.name}</h2>
          {info.description && (
            <p className="cc-jobcard__desc">{info.description}</p>
          )}
          {visits && (
            <div className="cc-jobcard__visits" data-testid="cw-cc-visits">
              <span className="cc-jobcard__visits-title">{visits.title}</span>
              <span className="cc-jobcard__visits-count">{visits.count}</span>
              {visits.pct !== null && (
                <span
                  className={`cc-jobcard__bar${visits.reached ? ' cc-jobcard__bar--reached' : ''}`}
                  role="progressbar"
                  aria-label={visits.title}
                  aria-valuemin={0}
                  aria-valuemax={100}
                  aria-valuenow={Math.round(visits.pct)}
                >
                  <span style={{ width: `${visits.pct}%` }} />
                </span>
              )}
            </div>
          )}
          {end && <p className="cc-jobcard__end">Complete Project by {end}</p>}
        </section>
      )}
      <div className="cc-banner">
        <Drawable name="commcare_by_dimagi" />
        <span className="cc-sr">CommCare by Dimagi</span>
      </div>
      <div className="cc-tiles">
        <button
          type="button"
          className="cc-tile cc-tile--start"
          onClick={onStart}
          disabled={busy}
          data-testid="cw-cc-start"
        >
          <span className="cc-tile__img">
            <Drawable name="home_start" />
          </span>
          <span className="cc-tile__text">Start</span>
        </button>
        <button
          type="button"
          className="cc-tile cc-tile--status"
          onClick={onJobStatus}
          data-testid="cw-cc-job-status"
        >
          <span className="cc-tile__img">
            <Drawable name="quick_reference" />
          </span>
          <span className="cc-tile__text">View Job Status</span>
        </button>
        <button
          type="button"
          className="cc-tile cc-tile--sync"
          onClick={onSync}
          disabled={busy}
          data-testid="cw-cc-sync"
        >
          <span className="cc-tile__img">
            <Drawable name="home_sync" />
          </span>
          <span className="cc-tile__text">Sync with Server</span>
          <span className="cc-tile__sub">
            You last synced with the server: {lastSyncText(lastSync)}
          </span>
        </button>
        <button
          type="button"
          className="cc-tile cc-tile--logout"
          onClick={onLogout}
          data-testid="cw-cc-logout"
        >
          <span className="cc-tile__img">
            <Drawable name="home_logout" />
          </span>
          <span className="cc-tile__text">Log out of CommCare</span>
          {info.user && (
            <span className="cc-tile__sub">Logged In: {info.user}</span>
          )}
        </button>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Menus
// ---------------------------------------------------------------------------

/** A command's icon: the app's image, else MenuAdapter's avatar_module / avatar_form. */
function CommandIcon({ c }: { c: Command }) {
  const resolve = useMedia();
  if (resolve(c.imageUri)) return <MediaImage path={c.imageUri} className="" />;
  return (
    <Drawable
      name={
        c.navigationState === 'JUMP' ? 'avatar_form_grid' : 'avatar_module_grid'
      }
    />
  );
}

/**
 * A menu: a list (screen_suite_menu + menu_list_item_modern: icon, then the text) or, for a
 * module whose menu is a grid (Formplayer's `layoutStyle: "grid"`), grid_menu_layout +
 * menu_grid_item (120dp icons in two columns, the label under).
 */
export function MenuScreen({
  commands,
  onSelect,
  busy,
  grid = false,
}: {
  commands: Command[];
  onSelect: (index: number) => void;
  busy: boolean;
  grid?: boolean;
}) {
  if (!commands.length)
    return <p className="cc-empty">There's nothing in this menu.</p>;
  if (grid)
    return (
      <ul className="cc-grid" data-testid="cw-menu" data-layout="grid">
        {commands.map((c) => (
          <li key={c.index}>
            <button
              type="button"
              disabled={busy}
              onClick={() => onSelect(c.index)}
              className="cc-grid__item"
            >
              <span className="cc-grid__icon">
                <CommandIcon c={c} />
              </span>
              <span className="cc-grid__text">
                {c.displayText}
                {c.badgeText && <span className="cc-badge">{c.badgeText}</span>}
              </span>
            </button>
          </li>
        ))}
      </ul>
    );
  return (
    <ul className="cc-menu" data-testid="cw-menu" data-layout="list">
      {commands.map((c) => (
        <li key={c.index}>
          <button
            type="button"
            disabled={busy}
            onClick={() => onSelect(c.index)}
            className="cc-menu__row"
          >
            <span className="cc-menu__icon">
              <CommandIcon c={c} />
            </span>
            <span className="cc-menu__text">
              {c.displayText}
              {c.badgeText && <span className="cc-badge">{c.badgeText}</span>}
            </span>
          </button>
        </li>
      ))}
    </ul>
  );
}

// ---------------------------------------------------------------------------
// The case list
// ---------------------------------------------------------------------------

function cell(value: unknown): string {
  if (value === null || value === undefined) return '';
  if (typeof value === 'object') return '';
  return String(value);
}

/**
 * The case list (entity_select_layout.xml): CommCare's action bar with search, barcode and the
 * overflow; the column headers on a cc_brand_text band (EntityView's header row); then one row
 * per case with its columns side by side (EntityView: a cell per column, by width hint).
 */
export function CaseListScreen({
  title,
  list,
  search,
  busy,
  onBack,
  onSync,
  onToast,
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
  onBack: () => void;
  onSync: () => void;
  onToast: (message: string) => void;
  onSearch: (text: string) => void;
  onPage: (page: number) => void;
  onOpen: (caseId: string) => void;
  onAction: (index: number) => void;
  /** The list's first page of up to 100 cases, for the map (geo.ts / maps.tsx). */
  loadAll?: () => Promise<EntityList>;
  notice?: Notice | null;
}) {
  const [query, setQuery] = useState(search);
  const [searching, setSearching] = useState(false);
  const searchRef = useRef<HTMLInputElement>(null);
  useEffect(() => setQuery(search), [search]);
  useEffect(() => {
    if (searching) searchRef.current?.focus();
  }, [searching]);
  const columns = visibleColumns(list);
  const fields = useMemo(() => mapFields(list), [list]);
  const mappable = hasMap(fields) && !!loadAll;
  const [view, setView] = useState<CaseView>(() =>
    initialView(mappable, storedView()),
  );
  const showMap = mappable && view === 'map';
  const choose = (v: CaseView) => {
    setView(v);
    storeView(v);
  };
  const headers = list.headers || [];
  const entities = list.entities || [];
  const page = list.currentPage ?? 0;
  const pages = list.pageCount ?? 0;
  // The map's own columns (a location, a boundary ring, a colour) are noise in a row.
  const rowColumns = columns.filter(
    (i) => i !== fields.boundary && i !== fields.color,
  );
  const overflow: OverflowItem[] = [
    { label: 'Sync with Server', onSelect: onSync },
  ];
  if (mappable)
    overflow.unshift({
      label: showMap ? 'List' : 'Map',
      onSelect: () => choose(showMap ? 'list' : 'map'),
      testId: 'cw-view-toggle',
    });
  const searchField = (
    <form
      role="search"
      className="cwa-toolbar__titles"
      style={{ display: 'flex', alignItems: 'center' }}
      onSubmit={(e) => {
        e.preventDefault();
        onSearch(query.trim());
      }}
    >
      <label htmlFor="cw-case-search" className="cc-sr">
        Search
      </label>
      <input
        id="cw-case-search"
        ref={searchRef}
        type="search"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        placeholder="Search"
        className="cc-toolbar__search"
        enterKeyHint="search"
      />
    </form>
  );
  return (
    <div className="cc-cases" data-testid="cw-case-list">
      <CcToolbar
        title={title}
        nav="back"
        onNav={() => {
          if (searching) {
            setSearching(false);
            if (search) onSearch('');
          } else onBack();
        }}
        busy={busy}
        shadow={false}
        titleSlot={searching ? searchField : undefined}
        actions={
          <>
            {!searching && (
              <button
                type="button"
                className="cwa-toolbar__action"
                aria-label="Search"
                onClick={() => setSearching(true)}
                data-testid="cw-search-open"
              >
                <Icon name="md_search" />
              </button>
            )}
            {searching && (
              <button
                type="button"
                className="cwa-toolbar__action"
                aria-label="Search"
                disabled={busy}
                onClick={() => onSearch(query.trim())}
              >
                <Icon name="md_search" />
              </button>
            )}
            <button
              type="button"
              className="cwa-toolbar__action"
              style={{ width: 56 }}
              aria-label="Scan Barcode"
              onClick={() =>
                onToast("Scanning a barcode isn't available on the web.")
              }
            >
              <Drawable
                name="startup_barcode"
                style={{ width: 28, height: 22 }}
              />
            </button>
          </>
        }
        overflow={overflow}
        below={
          !showMap && rowColumns.length > 0 ? (
            <div className="cc-cases__header" role="row">
              {rowColumns.map((col) => (
                <span key={col} className="cc-cases__cell" role="columnheader">
                  {headers[col]}
                </span>
              ))}
            </div>
          ) : null
        }
      />
      <Notification notice={notice} />
      {search && (
        <div className="cc-cases__search" role="status">
          Showing results for “{search}”
          <button type="button" onClick={() => onSearch('')}>
            Clear
          </button>
        </div>
      )}
      {list.isMultiSelect && (
        <p className="cc-banner-msg cc-banner-msg--warn">
          Choosing several cases at once isn't supported on the web yet; pick
          one.
        </p>
      )}
      {showMap && entities.length > 0 ? (
        <CaseMapPanel
          list={list}
          fields={fields}
          shown={columns}
          headers={headers}
          loadAll={loadAll!}
          onOpen={onOpen}
          busy={busy}
        />
      ) : entities.length === 0 ? (
        list.noItemsText || search ? (
          <p className="cc-cases__note">
            {list.noItemsText || 'Nothing matches that search.'}
          </p>
        ) : null
      ) : (
        <ul className="cc-cases__list" aria-label={title}>
          {entities.map((e) => (
            <li key={e.id}>
              <button
                type="button"
                disabled={busy}
                onClick={() => onOpen(e.id)}
                className="cc-cases__row"
              >
                {rowColumns.map((col) => (
                  <span key={col} className="cc-cases__cell">
                    {cell(e.data?.[col])}
                  </span>
                ))}
              </button>
            </li>
          ))}
        </ul>
      )}
      {pages > 1 && !showMap && (
        <nav className="cc-pager" aria-label="Pages">
          <button
            type="button"
            disabled={busy || page <= 0}
            onClick={() => onPage(page - 1)}
          >
            Previous
          </button>
          <span>
            Page {page + 1} of {pages}
          </span>
          <button
            type="button"
            disabled={busy || page + 1 >= pages}
            onClick={() => onPage(page + 1)}
          >
            Next
          </button>
        </nav>
      )}
      {(list.actions || []).map((a, i) => (
        <button
          key={i}
          type="button"
          disabled={busy}
          onClick={() => onAction(i)}
          className="cc-cases__action"
        >
          <Icon name="md_chevron_right" />
          {a.text || 'New'}
        </button>
      ))}
      <p className="cc-sr" aria-live="polite">
        {entities.length} cases shown
        {pages > 1 ? `, page ${page + 1} of ${pages}` : ''}.
      </p>
    </div>
  );
}

// ---------------------------------------------------------------------------
// A case's details
// ---------------------------------------------------------------------------

/**
 * A case's details (entity_detail.xml): the tabs (tabbed_detail_view.xml, on cc_brand_bg) when
 * there are several, label / value rows (component_entity_detail_item.xml, alternate rows
 * cc_neutral_bg), and the pinned "Continue" (select.detail.confirm) at the bottom.
 */
export function CaseDetailScreen({
  details,
  busy,
  onContinue,
}: {
  details: Array<{ title?: string; headers?: string[]; details?: unknown[] }>;
  busy: boolean;
  onContinue: () => void;
}) {
  const [tab, setTab] = useState(0);
  const current = details[tab] || details[0];
  return (
    <div className="cc-detail" data-testid="cw-case-detail">
      {details.length > 1 && (
        <div role="tablist" aria-label="Case details" className="cc-tabs">
          {details.map((d, i) => (
            <button
              key={i}
              role="tab"
              type="button"
              aria-selected={i === tab}
              onClick={() => setTab(i)}
              className="cc-tab"
            >
              {d.title || `Details ${i + 1}`}
            </button>
          ))}
        </div>
      )}
      {current ? (
        <dl className="cc-detail__rows" role="tabpanel">
          {(current.headers || []).map((h, i) => (
            <div key={i} className="cc-detail__row">
              <dt>{h}</dt>
              <dd>{cell(current.details?.[i])}</dd>
            </div>
          ))}
        </dl>
      ) : (
        <p className="cc-empty" style={{ flex: 1 }}>
          No details for this case.
        </p>
      )}
      <button
        type="button"
        disabled={busy}
        onClick={onContinue}
        className="cc-pinned"
        data-testid="cw-continue"
      >
        Continue
        <Icon name="md_chevron_right" size={28} color="#216f00" />
      </button>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Loading, dialogs, toasts
// ---------------------------------------------------------------------------

export function Skeleton({ label }: { label?: string }) {
  return (
    <div className="cc-loading" aria-busy="true" aria-live="polite">
      <span className="cc-spinner" aria-hidden="true" />
      <span>{label || 'Loading…'}</span>
    </div>
  );
}

/** An Android Toast: dark, rounded, low on the screen. */
export function Toast({ message }: { message: string }) {
  if (!message) return null;
  return (
    <div role="status" className="cc-toast" data-testid="cw-toast">
      {message}
    </div>
  );
}

/**
 * A modal AlertDialog (custom_alert_dialog / choice_dialog_view.xml): a title, then either
 * choices (each a row with an icon) or buttons. Escape and the scrim cancel.
 */
export function CcDialog({
  title,
  children,
  onCancel,
  testId,
}: {
  title: string;
  children: React.ReactNode;
  onCancel: () => void;
  testId?: string;
}) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const first = ref.current?.querySelector<HTMLElement>('button');
    first?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onCancel();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [onCancel]);
  return (
    <div
      className="cc-dialog-scrim"
      onClick={(e) => {
        if (e.target === e.currentTarget) onCancel();
      }}
    >
      <div
        ref={ref}
        className="cc-dialog"
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="cc-dialog-title"
        data-testid={testId}
      >
        <h2 id="cc-dialog-title" className="cc-dialog__title">
          {title}
        </h2>
        {children}
      </div>
    </div>
  );
}
