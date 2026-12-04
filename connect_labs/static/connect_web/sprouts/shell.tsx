/**
 * What every Sprouts page shares: the top bar and icon rail, the error and loading panels, chips,
 * the child records table and the breadcrumb. Every link is built in client.ts and keeps
 * `?opportunity=` when the page was opened with one.
 */
import React from 'react';

import * as I from './icons';
import {
  ApiError,
  type SproutsConfig,
  childUrl,
  helpUrl,
  homeUrl,
  listUrl,
  partnerUrl,
  partnersUrl,
  recordsUrl,
  reportsUrl,
  settingsUrl,
} from './client';
import {
  type Baby,
  type FacilityReport,
  RESULT_LABEL,
  type Screen,
  type Sort,
  type SortKey,
  facilitySlug,
  hasFollowup,
  splitFollowup,
  usDate,
  worklist,
} from './model';

/** The opportunity every link keeps: the one the page was opened with (`?opportunity=`), else none. */
export function oppOf(config: SproutsConfig): string | null {
  return config.explicit ? config.candidates[0]?.id || null : null;
}

/** This page's path and query, for a child page's way back. */
export function here(): string {
  return `${window.location.pathname}${window.location.search}`;
}

export const COORDINATOR = 'Rebecca Lang, EHDI Program Coordinator';

// ---------------------------------------------------------------------------
// The shell: top bar and icon rail
// ---------------------------------------------------------------------------

export type RailItem = {
  key: string;
  label: string;
  icon: (p: { size?: number }) => React.ReactElement;
  dot?: boolean;
  href: string;
};

/** The coordinator's rail: every icon a page; a dot where something is open. */
export function coordinatorRail(
  opp: string | null,
  babies: Baby[] | null,
  reports: FacilityReport[] | null,
): RailItem[] {
  const n = (key: 'hearing' | 'assignments' | 'early' | 'guides') =>
    babies ? worklist(key, babies).babies.length : 0;
  return [
    { key: 'home', label: 'Home', icon: I.Home, href: homeUrl(opp) },
    {
      key: 'records',
      label: 'Child records',
      icon: I.Records,
      href: recordsUrl(opp),
    },
    {
      key: 'assignments',
      label: 'Assignments',
      icon: I.Clipboard,
      dot: !!n('assignments'),
      href: listUrl('assignments', opp),
    },
    {
      key: 'hearing',
      label: 'Hearing follow-up',
      icon: I.Ear,
      dot: !!n('hearing'),
      href: listUrl('hearing', opp),
    },
    {
      key: 'early',
      label: 'Early intervention',
      icon: I.Chain,
      dot: !!n('early'),
      href: listUrl('early', opp),
    },
    {
      key: 'partners',
      label: 'Partners',
      icon: I.Handshake,
      href: partnersUrl(opp),
    },
    {
      key: 'guides',
      label: 'Parent guides',
      icon: I.Family,
      dot: !!n('guides'),
      href: listUrl('guides', opp),
    },
    {
      key: 'reporting',
      label: 'Facility reporting',
      icon: I.Chart,
      dot: !!reports?.some((r) => r.status !== 'complete'),
      href: reportsUrl(opp),
    },
    {
      key: 'settings',
      label: 'Settings: data sources',
      icon: I.Settings,
      href: settingsUrl(opp),
    },
    { key: 'help', label: 'Help', icon: I.Headset, href: helpUrl(opp) },
  ];
}

/** The hospital reporter's rail (the monthly report). */
export function hospitalRail(opp: string | null): RailItem[] {
  return [
    { key: 'home', label: 'Home', icon: I.Home, href: homeUrl(opp) },
    {
      key: 'report',
      label: 'Monthly summary reports',
      icon: I.ReportDoc,
      href: reportsUrl(opp),
    },
    {
      key: 'transfers',
      label: 'Transfers',
      icon: I.Transfer,
      href: listUrl('transfers', opp),
    },
    {
      key: 'tasks',
      label: 'Tasks: open screens',
      icon: I.Clipboard,
      href: listUrl('assignments', opp),
    },
    {
      key: 'settings',
      label: 'Settings: data sources',
      icon: I.Settings,
      href: settingsUrl(opp),
    },
    { key: 'help', label: 'Help', icon: I.Headset, href: helpUrl(opp) },
  ];
}

export function Shell({
  user,
  rail,
  active,
  children,
}: {
  user: string;
  rail: RailItem[];
  active: string;
  children: React.ReactNode;
}) {
  return (
    <div className="sp-app">
      <header className="sp-topbar">
        <span className="sp-brand">SPROUTS</span>
        <span className="sp-user" data-testid="sp-user">
          {user}
        </span>
      </header>
      <div className="sp-frame">
        <nav className="sp-rail" aria-label="Sprouts">
          {rail.map((item) => {
            const Icon = item.icon;
            return (
              <a
                key={item.key}
                className={`sp-rail-item${item.key === active ? ' is-active' : ''}`}
                href={item.href}
                title={item.label}
                aria-label={item.label}
                aria-current={item.key === active ? 'page' : undefined}
                data-testid={`sp-rail-${item.key}`}
              >
                <Icon size={34} />
                {item.dot ? (
                  <span className="sp-dot" aria-hidden="true" />
                ) : null}
              </a>
            );
          })}
        </nav>
        <main className="sp-main">{children}</main>
      </div>
    </div>
  );
}

export function Problem({
  error,
  onRetry,
  what,
}: {
  error: unknown;
  onRetry?: () => void;
  what?: string;
}) {
  const message = error instanceof Error ? error.message : String(error);
  const noWorker = error instanceof ApiError && error.code === 'NO_WORKER';
  return (
    <div className="sp-problem" role="alert" data-testid="sp-problem">
      <I.AlertCircle size={20} />
      <div>
        <p>
          {what ? <b>{what} </b> : null}
          {message}
        </p>
        {noWorker ? (
          <a href="/connect-web/workers/">Choose a worker to act as</a>
        ) : onRetry ? (
          <button type="button" className="sp-linkbtn" onClick={onRetry}>
            Try again
          </button>
        ) : null}
      </div>
    </div>
  );
}

export function Loading({ what }: { what: string }) {
  return (
    <p className="sp-loading" aria-busy="true" data-testid="sp-loading">
      <span className="sp-spinner" aria-hidden="true" /> {what}
    </p>
  );
}

export const sexLetter = (sex: string) =>
  sex.startsWith('f') ? 'F' : sex.startsWith('m') ? 'M' : sex.toUpperCase();
export const sexWord = (sex: string) =>
  sex.startsWith('f') ? 'Female' : sex.startsWith('m') ? 'Male' : sex;

export function Chip({
  text,
  tone,
  href,
  active,
}: {
  text: string;
  tone: string;
  href?: string;
  active?: boolean;
}) {
  const cls = `sp-chip sp-chip-${tone}${active ? ' is-active' : ''}`;
  return href ? (
    <a
      className={cls}
      href={href}
      aria-current={active ? 'true' : undefined}
      onClick={(e) => e.stopPropagation()}
    >
      {text}
    </a>
  ) : (
    <span className={cls}>{text}</span>
  );
}

export function FollowupChip({ text }: { text: string }) {
  if (!text || text.toLowerCase() === 'none')
    return <span className="sp-none">None</span>;
  const { area } = splitFollowup(text);
  const tone = /^(hearing|gbys)$/i.test(area) ? 'teal' : 'blue';
  return <span className={`sp-tag sp-tag-${tone}`}>{text}</span>;
}

export function Field({
  label,
  help,
  shade,
  children,
}: {
  label: string;
  help?: string;
  shade?: boolean;
  children: React.ReactNode;
}) {
  return (
    <div className={`sp-field${shade ? ' is-shaded' : ''}`}>
      <div className="sp-field-label">
        <label>{label}</label>
        {help ? (
          <span className="sp-help" title={help} aria-label={help}>
            ?
          </span>
        ) : null}
      </div>
      {children}
    </div>
  );
}

export function Crumbs({
  items,
}: {
  items: { label: string; href?: string }[];
}) {
  return (
    <nav className="sp-crumbs" aria-label="Breadcrumb">
      {items.map((c, i) => (
        <React.Fragment key={`${i}-${c.label}`}>
          {i ? <I.ChevronRight size={14} /> : null}
          {c.href ? <a href={c.href}>{c.label}</a> : <span>{c.label}</span>}
        </React.Fragment>
      ))}
    </nav>
  );
}

/** A page's title block, in the Child Records card style. */
export function PageHead({
  icon,
  title,
  children,
}: {
  icon: React.ReactNode;
  title: string;
  children?: React.ReactNode;
}) {
  return (
    <header className="sp-records-head">
      {icon}
      <h1 className="sp-page-title">{title}</h1>
      {children ? <div className="sp-head-extra">{children}</div> : null}
    </header>
  );
}

// ---------------------------------------------------------------------------
// The child records table (home, Child Records, worklists, a partner's page)
// ---------------------------------------------------------------------------

const COLUMNS: { key: SortKey; label: string; width?: number }[] = [
  { key: 'name', label: 'Name', width: 221 },
  { key: 'pid', label: 'PID', width: 98 },
  { key: 'dob', label: 'Date of Birth', width: 129 },
  { key: 'sex', label: 'Sex', width: 72 },
  { key: 'mother', label: 'Mother', width: 134 },
  { key: 'county', label: 'County', width: 96 },
  { key: 'facility', label: 'Birth Facility', width: 358 },
  { key: 'followup', label: 'Open Follow-Up', width: 224 },
  { key: 'updated', label: 'Last Updated' },
];

/** Every row opens the child's page: the whole row by mouse, the name's link by keyboard. */
export function ChildTable({
  babies,
  opp,
  sort,
  onSort,
  sortHref,
  empty = 'No child matches this search.',
  testid = 'sp-child-records',
}: {
  babies: Baby[];
  opp: string | null;
  sort?: Sort;
  /** Sort in place (a page without its sort in the URL). */
  onSort?: (s: Sort) => void;
  /** Sort by following a link (Child Records keeps its sort in the URL). */
  sortHref?: (s: Sort) => string;
  empty?: string;
  testid?: string;
}) {
  const back = here();
  const next = (key: SortKey): Sort =>
    sort && sort.key === key
      ? { key, dir: sort.dir === 'asc' ? 'desc' : 'asc' }
      : { key, dir: key === 'updated' ? 'desc' : 'asc' };
  return (
    <table className="sp-table sp-table-links" data-testid={testid}>
      <colgroup>
        {COLUMNS.map((c) => (
          <col key={c.key} style={c.width ? { width: c.width } : undefined} />
        ))}
      </colgroup>
      <thead>
        <tr>
          {COLUMNS.map((c) => {
            const on = sort?.key === c.key;
            const label = (
              <>
                {c.label}
                {on ? (
                  <I.ChevronDown
                    size={14}
                    className={`sp-sort${sort?.dir === 'asc' ? ' is-up' : ''}`}
                  />
                ) : null}
              </>
            );
            return (
              <th
                key={c.key}
                aria-sort={
                  on
                    ? sort?.dir === 'asc'
                      ? 'ascending'
                      : 'descending'
                    : undefined
                }
              >
                {sortHref ? (
                  <a
                    className="sp-th-sort"
                    href={sortHref(next(c.key))}
                    data-testid={`sp-sort-${c.key}`}
                  >
                    {label}
                  </a>
                ) : onSort ? (
                  <button
                    type="button"
                    className="sp-th-sort"
                    onClick={() => onSort(next(c.key))}
                    data-testid={`sp-sort-${c.key}`}
                  >
                    {label}
                  </button>
                ) : (
                  label
                )}
              </th>
            );
          })}
        </tr>
      </thead>
      <tbody>
        {babies.map((b) => {
          const href = childUrl(b.id, opp, back);
          return (
            <tr
              key={b.id}
              className="sp-row-link"
              onClick={(e) => {
                if ((e.target as HTMLElement).closest('a')) return;
                window.location.assign(href);
              }}
            >
              <td>
                <a
                  href={href}
                  className="sp-rowname"
                  data-testid="sp-child-link"
                >
                  {b.name}
                </a>
                {b.twin ? <span className="sp-twin">{b.twin}</span> : null}
              </td>
              <td className="sp-muted">{b.pid}</td>
              <td>{usDate(b.dob)}</td>
              <td>{sexLetter(b.sex)}</td>
              <td>{b.mother}</td>
              <td>{b.county}</td>
              <td>
                {b.facility ? (
                  <a
                    href={partnerUrl(facilitySlug(b.facility), opp)}
                    className="sp-cell-link"
                  >
                    {b.facility}
                  </a>
                ) : null}
              </td>
              <td>
                <FollowupChip text={hasFollowup(b) ? b.followup : ''} />
              </td>
              <td>{usDate(b.lastUpdated)}</td>
            </tr>
          );
        })}
        {!babies.length ? (
          <tr>
            <td colSpan={COLUMNS.length} className="sp-quiet">
              {empty}
            </td>
          </tr>
        ) : null}
      </tbody>
    </table>
  );
}

// ---------------------------------------------------------------------------
// Screen statuses (the monthly report and the child page)
// ---------------------------------------------------------------------------

export function StatusWord({ status }: { status: string }) {
  return status === 'complete' ? (
    <span className="sp-status sp-ok">
      <I.CheckCircle size={16} /> <span className="sp-ink">Complete</span>
    </span>
  ) : (
    <span className="sp-status">
      <I.Clock size={16} /> Open
    </span>
  );
}

export function ScreenLine({ baby, screen }: { baby: Baby; screen: Screen }) {
  const s = baby.screens[screen];
  if (s.status === 'open')
    return (
      <p className="sp-screen-line sp-amber">
        <I.Clock size={15} /> Open{s.note ? `: ${s.note}` : ''}
      </p>
    );
  if (s.status === 'complete')
    return (
      <p className="sp-screen-line sp-ok">
        <I.CheckCircle size={15} />{' '}
        <span className="sp-ink">
          Complete{FINAL(s.result) ? `: ${RESULT_LABEL[s.result]}` : ''}
        </span>
      </p>
    );
  return (
    <p
      className={`sp-screen-line ${screen === 'pulse' ? 'sp-faint' : 'sp-grey'}`}
    >
      <I.MinusCircle size={15} /> Nothing open
    </p>
  );
}

export const FINAL = (r: string) =>
  !!RESULT_LABEL[r] && r !== 'not_updated' && r !== 'no_change';
