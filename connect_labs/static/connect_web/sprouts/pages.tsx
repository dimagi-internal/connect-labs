/**
 * The Sprouts pages the home and the monthly report link to: a child's record (with a real
 * "Update screens" submit), the worklists behind each glance row, Child Records, facility
 * reporting, partner facilities, the data sources page and help. Every page reads the same two
 * CommCare case lists (data.ts) and builds every link in client.ts, keeping `?opportunity=`.
 */
import React, { useMemo, useState } from 'react';

import * as I from './icons';
import {
  APP,
  SPROUTS_ROUTE,
  type SproutsConfig,
  casesUrl,
  fillFormUrl,
  homeUrl,
  listUrl,
  opportunityUrl,
  partnerUrl,
  partnersUrl,
  playerUrl,
  recordsUrl,
  reportUrl,
  reportsUrl,
  safeBack,
  settingsUrl,
} from './client';
import { CACHE_MS, forget, useSproutsData } from './data';
import { FollowupLink } from './followup';
import {
  type Contact,
  DEFAULT_SORT,
  type FacilityReport,
  type Partner,
  RESULTS,
  SCREENS,
  SCREEN_NAMES,
  type Screen,
  type Sort,
  WORKLIST_KEYS,
  ageText,
  chipBabies,
  childRecords,
  daysLate,
  facilitySlug,
  hasFollowup,
  isSearching,
  isWorklistKey,
  parseDate,
  partnerFor,
  partners,
  reportFromChildSave,
  sameFacility,
  screensUpdate,
  searchFromQuery,
  searchToQuery,
  sortBabies,
  usDate,
  worklist,
} from './model';
import {
  COORDINATOR,
  ChildTable,
  Chip,
  Crumbs,
  FollowupChip,
  Loading,
  PageHead,
  Problem,
  ScreenLine,
  Shell,
  StatusWord,
  coordinatorRail,
  hospitalRail,
  oppOf,
  sexWord,
} from './shell';
import { SearchForm } from './search';

const STATUS_WORD: Record<string, string> = {
  open: 'Open',
  complete: 'Complete',
  none: 'Nothing open',
};

const plural = (n: number, one: string, many = `${one}s`) =>
  `${n} ${n === 1 ? one : many}`;

function clock(d: Date | null): string {
  return d
    ? d.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' })
    : '';
}

/** A Sprouts path's name, for a breadcrumb back to it. */
export function backLabel(path: string, partnerList: Partner[] = []): string {
  const rel = path.slice(SPROUTS_ROUTE.length).split('?')[0];
  const [first, second] = rel.split('/');
  switch (first) {
    case '':
      return 'Home';
    case 'records':
      return 'Child Records';
    case 'list':
      return isWorklistKey(second || '')
        ? worklist(second as (typeof WORKLIST_KEYS)[number], []).title
        : 'Worklist';
    case 'report':
      return 'Monthly Summary Report';
    case 'reports':
      return 'Facility Reporting';
    case 'partners':
      return second
        ? partnerList.find((p) => p.slug === decodeURIComponent(second))
            ?.name || 'Partner'
        : 'Partners';
    case 'settings':
      return 'Data sources';
    case 'help':
      return 'Help';
    default:
      return 'Back';
  }
}

/** The page as the shell frames it for the coordinator, with its loading and error states. */
function CoordinatorPage({
  config,
  data,
  active,
  children,
}: {
  config: SproutsConfig;
  data: ReturnType<typeof useSproutsData>;
  active: string;
  children: React.ReactNode;
}) {
  const opp = oppOf(config);
  return (
    <Shell
      user={COORDINATOR}
      rail={coordinatorRail(opp, data.babies, data.reports)}
      active={active}
    >
      {children}
    </Shell>
  );
}

function ReadFailed({ data }: { data: ReturnType<typeof useSproutsData> }) {
  if (data.error)
    return <Problem error={data.error} onRetry={() => data.reload()} />;
  return null;
}

function ReportsFailed({ data }: { data: ReturnType<typeof useSproutsData> }) {
  return data.reportsError ? (
    <Problem
      what="Couldn’t read the facility reports from CommCare."
      error={data.reportsError}
      onRetry={() => data.reloadReports()}
    />
  ) : null;
}

/** A small "read from CommCare" line: which list, when. */
function Provenance({
  data,
  what,
  opp,
}: {
  data: ReturnType<typeof useSproutsData>;
  what: string;
  opp: string | null;
}) {
  if (!data.readAt) return null;
  return (
    <p className="sp-provenance" data-testid="sp-provenance">
      <I.Info size={14} /> {what}, read from CommCare as the checked-out worker
      at {clock(data.readAt)}
      {data.fromCache ? ' (kept between pages for up to 2 minutes)' : ''}.{' '}
      <a href={settingsUrl(opp)}>How this page is wired</a>
    </p>
  );
}

// ---------------------------------------------------------------------------
// A child's record
// ---------------------------------------------------------------------------

interface ChildSave {
  busy: boolean;
  label?: string;
  done?: string;
  error?: string;
}

export function ChildPage({ config }: { config: SproutsConfig }) {
  const today = parseDate(config.today) || new Date();
  const data = useSproutsData(config);
  const opp = oppOf(config);
  const { babies, reports, client } = data;
  const baby = babies?.find((b) => b.id === config.caseId) || null;
  const partnerList = useMemo(
    () => (babies ? partners(babies, reports || []) : []),
    [babies, reports],
  );
  const partner = baby ? partnerFor(partnerList, baby.facility) : null;
  const back =
    safeBack(
      new URLSearchParams(window.location.search).get('from'),
      window.location.origin,
    ) || recordsUrl(opp);
  const [edits, setEdits] = useState<Partial<Record<Screen, string>>>({});
  const [followup, setFollowup] = useState<string | undefined>(undefined);
  const [save, setSave] = useState<ChildSave | null>(null);

  const crumbs = [
    { label: backLabel(back, partnerList), href: back },
    { label: baby?.name || 'Child' },
  ];

  if (!baby) {
    const missing = babies && !data.error;
    return (
      <CoordinatorPage config={config} data={data} active="records">
        <Crumbs items={crumbs} />
        <div className="sp-report-pad">
          <ReadFailed data={data} />
          {missing ? (
            <Problem
              error={
                new Error(
                  'This child isn’t one the worker’s "Babies" case list shows.',
                )
              }
            />
          ) : data.error ? null : (
            <Loading what="Reading the child’s record from CommCare…" />
          )}
        </div>
      </CoordinatorPage>
    );
  }

  const reportMonth = partner?.openReport?.monthLabel || '';
  const plan = screensUpdate(baby, edits, today, reportMonth, followup);
  const saving = !!save?.busy;
  const lists = WORKLIST_KEYS.filter((k) => worklist(k, [baby]).babies.length);
  const age = ageText(baby.dob, today);

  async function doSave() {
    if (!client || !plan || !baby) return;
    try {
      setSave({ busy: true, label: 'Submitting “Update screens” to CommCare' });
      const r = await client.fill(
        APP.babies,
        APP.updateScreens,
        baby.id,
        plan.update.answers,
      );
      if (!r.submitted)
        throw new Error(
          `${r.message} ${Object.values(r.errors || {}).join(' ')}`.trim(),
        );
      const open = partner?.openReport;
      const reportAnswers = open
        ? reportFromChildSave(open, plan, today)
        : null;
      if (open && reportAnswers) {
        setSave({
          busy: true,
          label: `Counting it on the ${open.monthLabel} report`,
        });
        const rr = await client.fill(
          APP.reports,
          APP.updateReport,
          open.id,
          reportAnswers,
        );
        if (!rr.submitted)
          throw new Error(
            `The screen is saved, but the report count isn’t: ${rr.message}`,
          );
      }
      setSave({ busy: true, label: 'Reading the record back from CommCare' });
      forget();
      await data.reload();
      setEdits({});
      setFollowup(undefined);
      setSave({
        busy: false,
        done: `Saved to CommCare and read back: ${plan.update.summary.join(', ')}.`,
      });
    } catch (e) {
      forget(); // the screen may be saved even if the report count isn't
      setSave({
        busy: false,
        error: e instanceof Error ? e.message : String(e),
      });
    }
  }

  return (
    <CoordinatorPage config={config} data={data} active="records">
      <Crumbs items={crumbs} />
      <section className="sp-child-head" data-testid="sp-child">
        <div>
          <h1>
            {baby.name}
            {baby.twin ? <span className="sp-twin">{baby.twin}</span> : null}
          </h1>
          <p className="sp-child-sub">
            {[
              baby.dob &&
                `Born ${usDate(baby.dob)}${age ? `, ${age} old` : ''}`,
              baby.sex && sexWord(baby.sex),
              baby.facility,
            ]
              .filter(Boolean)
              .join(' · ')}
          </p>
        </div>
        <div className="sp-child-follow">
          <span className="sp-eyebrow sp-eyebrow-sm">Open follow-up</span>
          <FollowupChip text={hasFollowup(baby) ? baby.followup : ''} />
          <FollowupLink config={config} babyId={baby.id} />
        </div>
      </section>

      <div className="sp-report-pad">
        <ReadFailed data={data} />
        <div className="sp-child-grid">
          <div className="sp-child-main">
            <section className="sp-sheet sp-pad" aria-labelledby="sp-id-h">
              <h2 id="sp-id-h" className="sp-eyebrow sp-sec-h">
                Identity
              </h2>
              <dl className="sp-facts" data-testid="sp-identity">
                <dt>Name</dt>
                <dd>{baby.name}</dd>
                <dt>Twin</dt>
                <dd>{baby.twin || '—'}</dd>
                <dt>PID</dt>
                <dd>{baby.pid || '—'}</dd>
                <dt>Date of birth</dt>
                <dd>
                  {usDate(baby.dob) || '—'}
                  {age ? <span className="sp-muted"> ({age})</span> : null}
                </dd>
                <dt>Sex</dt>
                <dd>{sexWord(baby.sex) || '—'}</dd>
                <dt>MRN</dt>
                <dd>{baby.mrn || '—'}</dd>
                <dt>Mother</dt>
                <dd>{baby.mother || '—'}</dd>
                <dt>Mother’s phone</dt>
                <dd>{baby.phone || '—'}</dd>
                <dt>County</dt>
                <dd>{baby.county || '—'}</dd>
                <dt>Birth facility</dt>
                <dd>
                  {baby.facility ? (
                    <a
                      href={partnerUrl(
                        partner?.slug || facilitySlug(baby.facility),
                        opp,
                      )}
                      data-testid="sp-child-facility"
                    >
                      {baby.facility}
                    </a>
                  ) : (
                    '—'
                  )}
                </dd>
                <dt>NICU</dt>
                <dd>{baby.nicu ? 'Yes, in the NICU' : 'No'}</dd>
                <dt>Transfer</dt>
                <dd>{baby.transfer || '—'}</dd>
              </dl>
            </section>

            <section className="sp-sheet sp-pad" aria-labelledby="sp-scr-h">
              <h2 id="sp-scr-h" className="sp-eyebrow sp-sec-h">
                Screening
              </h2>
              <div className="sp-screens3" data-testid="sp-screening">
                {SCREENS.map((s) => (
                  <div key={s} className="sp-screenbox">
                    <h3>{SCREEN_NAMES[s]}</h3>
                    <ScreenLine baby={baby} screen={s} />
                    <dl className="sp-kv">
                      <dt>Status</dt>
                      <dd>
                        {STATUS_WORD[baby.screens[s].status] ||
                          baby.screens[s].status}
                      </dd>
                      <dt>Last result</dt>
                      <dd>
                        {RESULTS.find(
                          ([v]) => v === baby.screens[s].result,
                        )?.[1] || baby.screens[s].result}
                      </dd>
                      {s !== 'pulse' ? (
                        <>
                          <dt>Note</dt>
                          <dd>{baby.screens[s].note || '—'}</dd>
                        </>
                      ) : null}
                    </dl>
                  </div>
                ))}
              </div>
              <dl className="sp-facts sp-facts-wide">
                <dt>Open follow-up</dt>
                <dd>{hasFollowup(baby) ? baby.followup : 'None'}</dd>
                <dt>Recent event</dt>
                <dd>
                  {baby.recentEvent
                    ? `${baby.recentEvent}${baby.recentEventAt ? ` (${baby.recentEventAt})` : ''}`
                    : '—'}
                </dd>
                <dt>Last updated</dt>
                <dd>{usDate(baby.lastUpdated) || '—'}</dd>
              </dl>
            </section>

            <section
              className="sp-sheet sp-pad sp-update"
              aria-labelledby="sp-upd-h"
              data-testid="sp-update"
            >
              <h2 id="sp-upd-h" className="sp-eyebrow sp-sec-h">
                Update screens
              </h2>
              <p className="sp-quiet sp-update-why">
                Submits the app’s “Update screens” form on this baby’s case, as
                the checked-out worker
                {reportMonth ? `, for the ${reportMonth} report` : ''}. A final
                result closes an open screen, as on the monthly report
                {reportMonth
                  ? ', and a screen done here is counted on that report (“Update monthly report”)'
                  : ''}
                .
              </p>
              <div className="sp-screens3">
                {SCREENS.map((s) => (
                  <div className="sp-screen" key={s}>
                    <label className="sp-upd-label" htmlFor={`sp-upd-${s}`}>
                      {SCREEN_NAMES[s]}
                    </label>
                    <div className="sp-select">
                      <select
                        id={`sp-upd-${s}`}
                        value={edits[s] ?? baby.screens[s].result}
                        disabled={saving}
                        onChange={(e) =>
                          setEdits((x) => ({ ...x, [s]: e.target.value }))
                        }
                        data-testid={`sp-child-result-${s}`}
                      >
                        {RESULTS.map(([v, label]) => (
                          <option key={v} value={v}>
                            {label}
                          </option>
                        ))}
                      </select>
                      <I.ChevronDown size={16} />
                    </div>
                  </div>
                ))}
              </div>
              <label className="sp-upd-label" htmlFor="sp-upd-followup">
                Open follow-up
              </label>
              <input
                id="sp-upd-followup"
                className="sp-text-input"
                value={followup ?? baby.followup}
                disabled={saving}
                placeholder="e.g. Hearing: Pending (empty for none)"
                onChange={(e) => setFollowup(e.target.value)}
                data-testid="sp-child-followup"
              />
              <footer className="sp-savebar sp-savebar-inline">
                <p
                  role="status"
                  aria-live="polite"
                  data-testid="sp-save-status"
                >
                  {save?.busy ? (
                    <>
                      <span className="sp-spinner" aria-hidden="true" />{' '}
                      {save.label}…
                    </>
                  ) : save?.error ? (
                    <span className="sp-late">Not saved: {save.error}</span>
                  ) : plan ? (
                    `Not saved yet: ${plan.update.summary.join(', ')}.`
                  ) : save?.done ? (
                    save.done
                  ) : (
                    'Everything is saved.'
                  )}
                </p>
                <button
                  type="button"
                  className={`sp-btn sp-btn-primary sp-save${saving ? ' is-busy' : ''}`}
                  disabled={saving || !plan}
                  onClick={doSave}
                  data-testid="sp-child-save"
                >
                  {saving ? 'Saving…' : 'Save to CommCare'}
                </button>
              </footer>
            </section>
          </div>

          <aside className="sp-side">
            <section className="sp-sidecard" aria-labelledby="sp-goes-h">
              <h2 id="sp-goes-h">Goes with</h2>
              <ul className="sp-linklist" data-testid="sp-child-links">
                {baby.facility ? (
                  <li>
                    <a
                      href={partnerUrl(
                        partner?.slug || facilitySlug(baby.facility),
                        opp,
                      )}
                    >
                      <I.Handshake size={18} /> {baby.facility}
                    </a>
                  </li>
                ) : null}
                {partner?.openReport ? (
                  <li>
                    <a href={reportUrl(partner.openReport.id, opp)}>
                      <I.ReportDoc size={18} /> {partner.openReport.monthLabel}{' '}
                      monthly report (open)
                    </a>
                  </li>
                ) : (
                  <li className="sp-quiet">
                    {reports
                      ? 'No open monthly report for this facility.'
                      : 'Reading the facility reports…'}
                  </li>
                )}
                {lists.map((k) => {
                  const w = worklist(k, [baby]);
                  return (
                    <li key={k}>
                      <a href={listUrl(k, opp)}>
                        <I.ChevronRight size={18} /> On the {w.title} worklist
                      </a>
                    </li>
                  );
                })}
                {client ? (
                  <li>
                    <a
                      href={playerUrl(client.opportunityId)}
                      data-testid="sp-player-link"
                    >
                      <I.UserPlus size={18} /> Open in the CommCare form player
                    </a>
                  </li>
                ) : null}
              </ul>
            </section>
            <section className="sp-sidecard" aria-labelledby="sp-src-h">
              <h2 id="sp-src-h">Where this comes from</h2>
              <p className="sp-small">
                The <b>{APP.babies}</b> case list (reached through “
                {APP.updateScreens}”), case <code>{baby.id}</code>
                {data.readAt ? `, read at ${clock(data.readAt)}` : ''}.{' '}
                <a href={settingsUrl(opp)}>Data sources</a>
              </p>
            </section>
          </aside>
        </div>
      </div>
    </CoordinatorPage>
  );
}

// ---------------------------------------------------------------------------
// Worklists (the glance rows)
// ---------------------------------------------------------------------------

export function ListPage({ config }: { config: SproutsConfig }) {
  const data = useSproutsData(config);
  const opp = oppOf(config);
  const key = config.key || '';
  const chip = new URLSearchParams(window.location.search).get('chip') || '';
  const [sort, setSort] = useState<Sort>(DEFAULT_SORT);
  const hospital = key === 'transfers';
  const rail = hospital
    ? hospitalRail(opp)
    : coordinatorRail(opp, data.babies, data.reports);

  if (!isWorklistKey(key))
    return (
      <Shell user={COORDINATOR} rail={rail} active="">
        <div className="sp-report-pad">
          <Problem error={new Error('There is no such worklist.')} />
        </div>
      </Shell>
    );

  const list = data.babies ? worklist(key, data.babies) : null;
  const shown = list ? (chip ? chipBabies(list, chip) : list.babies) : [];
  const chipNow = list?.chips.find((c) => c.key === chip);
  const Icon = I.GLANCE_ICONS[worklist(key, []).icon];

  return (
    <Shell user={COORDINATOR} rail={rail} active={hospital ? 'transfers' : key}>
      <Crumbs
        items={[
          { label: 'Home', href: homeUrl(opp) },
          {
            label: worklist(key, []).title,
            href: chip ? listUrl(key, opp) : undefined,
          },
          ...(chip ? [{ label: chipNow?.text || chip }] : []),
        ]}
      />
      <div className="sp-home">
        <ReadFailed data={data} />
        <section className="sp-records">
          <PageHead icon={<Icon size={40} />} title={worklist(key, []).title}>
            {list ? (
              <span className="sp-count">{list.babies.length}</span>
            ) : null}
          </PageHead>
          <div className="sp-list-body">
            <p className="sp-blurb">{worklist(key, []).blurb}</p>
            <div className="sp-chips sp-chipbar" data-testid="sp-list-chips">
              <Chip
                text={`All ${list?.babies.length ?? ''}`.trim()}
                tone="blue"
                href={listUrl(key, opp)}
                active={!chip}
              />
              {(list?.chips || []).map((c) => (
                <Chip
                  key={c.key}
                  text={c.text}
                  tone={c.tone}
                  href={listUrl(key, opp, c.key)}
                  active={c.key === chip}
                />
              ))}
            </div>
            <div className="sp-tablecard">
              <p className="sp-table-caption" data-testid="sp-list-count">
                {list
                  ? chip
                    ? `${plural(shown.length, 'child', 'children')}: ${chipNow?.text || 'no such filter'}`
                    : `${plural(shown.length, 'child', 'children')} on this list`
                  : 'Reading…'}
              </p>
              <ChildTable
                babies={sortBabies(shown, sort)}
                opp={opp}
                sort={sort}
                onSort={setSort}
                empty={
                  list ? 'No child is on this list.' : 'Reading the registry…'
                }
                testid="sp-list-table"
              />
              {!data.babies && !data.error ? (
                <Loading what="Reading the registry from CommCare…" />
              ) : null}
            </div>
            <Provenance data={data} what="The Babies case list" opp={opp} />
          </div>
        </section>
      </div>
    </Shell>
  );
}

// ---------------------------------------------------------------------------
// Child Records
// ---------------------------------------------------------------------------

export function RecordsPage({ config }: { config: SproutsConfig }) {
  const data = useSproutsData(config);
  const opp = oppOf(config);
  const { search, sort } = useMemo(
    () => searchFromQuery(window.location.search),
    [],
  );
  const rows = data.babies
    ? childRecords(data.babies, search, Number.POSITIVE_INFINITY, sort)
    : [];
  return (
    <CoordinatorPage config={config} data={data} active="records">
      <div className="sp-home">
        <ReadFailed data={data} />
        <section className="sp-records sp-records-page">
          <PageHead icon={<I.Records size={40} />} title="Child Records" />
          <div className="sp-records-body">
            <SearchForm
              initial={search}
              babies={data.babies}
              opp={opp}
              onClear={() => window.location.assign(recordsUrl(opp))}
            />
            <div className="sp-tablecard">
              <p className="sp-table-caption" data-testid="sp-registry-count">
                {isSearching(search) ? `${rows.length} found` : 'Every child'} ·{' '}
                {(data.babies?.length ?? 0).toLocaleString('en-US')} children in
                the registry
              </p>
              <ChildTable
                babies={rows}
                opp={opp}
                sort={sort}
                sortHref={(s) => recordsUrl(opp, searchToQuery(search, s))}
              />
              {!data.babies && !data.error ? (
                <Loading what="Reading child records from CommCare…" />
              ) : null}
            </div>
          </div>
          <div className="sp-list-body sp-pt0">
            <Provenance data={data} what="The Babies case list" opp={opp} />
          </div>
        </section>
      </div>
    </CoordinatorPage>
  );
}

// ---------------------------------------------------------------------------
// Facility reporting
// ---------------------------------------------------------------------------

function ScreenStatus({ r, s }: { r: FacilityReport; s: Screen }) {
  return <StatusWord status={r.screens[s].status} />;
}

function ReportsTable({
  reports,
  opp,
  today,
  partnerList,
}: {
  reports: FacilityReport[];
  opp: string | null;
  today: Date;
  partnerList: Partner[];
}) {
  return (
    <table
      className="sp-table sp-table-links sp-table-auto"
      data-testid="sp-reports-table"
    >
      <thead>
        <tr>
          <th style={{ width: 320 }}>Facility</th>
          <th>Month</th>
          <th>Due</th>
          <th>Days late</th>
          {SCREENS.map((s) => (
            <th key={s}>{SCREEN_NAMES[s]}</th>
          ))}
          <th>Live births</th>
          <th>Report</th>
        </tr>
      </thead>
      <tbody>
        {reports.map((r) => {
          const href = reportUrl(r.id, opp);
          const late = daysLate(r.due, today);
          const p = partnerFor(partnerList, r.facility);
          return (
            <tr
              key={r.id}
              className="sp-row-link"
              onClick={(e) => {
                if ((e.target as HTMLElement).closest('a')) return;
                window.location.assign(href);
              }}
            >
              <td>
                <a
                  className="sp-cell-link"
                  href={partnerUrl(p?.slug || facilitySlug(r.facility), opp)}
                >
                  {r.facility}
                </a>
              </td>
              <td>
                <a
                  href={href}
                  className="sp-rowname"
                  data-testid="sp-report-link"
                >
                  {r.monthLabel || 'Monthly report'}
                </a>
              </td>
              <td>{usDate(r.due)}</td>
              <td
                className={
                  late && late > 0 && r.status !== 'complete' ? 'sp-late' : ''
                }
              >
                {r.status === 'complete'
                  ? '—'
                  : late && late > 0
                    ? plural(late, 'day')
                    : 'Not late'}
              </td>
              {SCREENS.map((s) => (
                <td key={s}>
                  <ScreenStatus r={r} s={s} />
                </td>
              ))}
              <td>{r.liveBirths}</td>
              <td>{r.status === 'complete' ? 'Complete' : 'Open'}</td>
            </tr>
          );
        })}
        {!reports.length ? (
          <tr>
            <td colSpan={9} className="sp-quiet">
              No monthly report case.
            </td>
          </tr>
        ) : null}
      </tbody>
    </table>
  );
}

export function ReportsPage({ config }: { config: SproutsConfig }) {
  const today = parseDate(config.today) || new Date();
  const data = useSproutsData(config);
  const opp = oppOf(config);
  const partnerList = useMemo(
    () => (data.babies ? partners(data.babies, data.reports || []) : []),
    [data.babies, data.reports],
  );
  const open = (data.reports || []).filter((r) => r.status !== 'complete');
  return (
    <CoordinatorPage config={config} data={data} active="reporting">
      <div className="sp-home">
        <ReadFailed data={data} />
        <ReportsFailed data={data} />
        <section className="sp-records">
          <PageHead icon={<I.Chart size={40} />} title="Facility Reporting">
            {data.reports ? (
              <span className="sp-quiet">
                {plural(data.reports.length, 'monthly report')} · {open.length}{' '}
                open
              </span>
            ) : null}
          </PageHead>
          <div className="sp-list-body">
            <p className="sp-blurb">
              Every monthly summary report (a <code>facility_month</code> case)
              the worker can see. Open one to update it.
            </p>
            <div className="sp-tablecard">
              {data.reports ? (
                <ReportsTable
                  reports={data.reports}
                  opp={opp}
                  today={today}
                  partnerList={partnerList}
                />
              ) : data.error || data.reportsError ? null : (
                <Loading what="Reading the facility reports from CommCare…" />
              )}
            </div>
            <Provenance
              data={data}
              what="The Facility reports case list"
              opp={opp}
            />
          </div>
        </section>
      </div>
    </CoordinatorPage>
  );
}

// ---------------------------------------------------------------------------
// Partners (birth facilities)
// ---------------------------------------------------------------------------

export function PartnersPage({ config }: { config: SproutsConfig }) {
  const data = useSproutsData(config);
  const opp = oppOf(config);
  const list = useMemo(
    () => (data.babies ? partners(data.babies, data.reports || []) : null),
    [data.babies, data.reports],
  );
  return (
    <CoordinatorPage config={config} data={data} active="partners">
      <div className="sp-home">
        <ReadFailed data={data} />
        <ReportsFailed data={data} />
        <section className="sp-records">
          <PageHead icon={<I.Handshake size={40} />} title="Partners">
            {list ? (
              <span className="sp-quiet">
                {plural(list.length, 'birth facility', 'birth facilities')}
              </span>
            ) : null}
          </PageHead>
          <div className="sp-list-body">
            <p className="sp-blurb">
              The birth facilities the baby cases name, with what is open at
              each.
            </p>
            <div className="sp-tablecard">
              <table
                className="sp-table sp-table-links sp-table-auto"
                data-testid="sp-partners-table"
              >
                <thead>
                  <tr>
                    <th style={{ width: 420 }}>Facility</th>
                    <th>County</th>
                    <th>Children</th>
                    <th>Open screens</th>
                    <th>Open follow-ups</th>
                    <th style={{ width: 300 }}>Open monthly report</th>
                  </tr>
                </thead>
                <tbody>
                  {(list || []).map((p) => {
                    const href = partnerUrl(p.slug, opp);
                    return (
                      <tr
                        key={p.slug}
                        className="sp-row-link"
                        onClick={(e) => {
                          if ((e.target as HTMLElement).closest('a')) return;
                          window.location.assign(href);
                        }}
                      >
                        <td>
                          <a
                            className="sp-rowname"
                            href={href}
                            data-testid="sp-partner-link"
                          >
                            {p.name}
                          </a>
                        </td>
                        <td>{p.counties.join(', ') || '—'}</td>
                        <td>{p.babies.length}</td>
                        <td>{p.openScreens}</td>
                        <td>{p.openFollowups}</td>
                        <td>
                          {p.openReport ? (
                            <a href={reportUrl(p.openReport.id, opp)}>
                              {p.openReport.monthLabel}
                            </a>
                          ) : (
                            <span className="sp-none">None</span>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
              {!list && !data.error ? (
                <Loading what="Reading the registry from CommCare…" />
              ) : null}
            </div>
            <Provenance
              data={data}
              what="The Babies and Facility reports case lists"
              opp={opp}
            />
          </div>
        </section>
      </div>
    </CoordinatorPage>
  );
}

function contactsOf(reports: FacilityReport[]): [string, Contact[]][] {
  const seen = new Set<string>();
  const groups = new Map<string, Contact[]>();
  for (const r of reports)
    for (const c of r.contacts) {
      const id = `${c.name}|${c.role}`;
      if (seen.has(id)) continue;
      seen.add(id);
      const g = String(c.group || '');
      groups.set(g, [...(groups.get(g) || []), c]);
    }
  return [...groups.entries()];
}

export function PartnerPage({ config }: { config: SproutsConfig }) {
  const today = parseDate(config.today) || new Date();
  const data = useSproutsData(config);
  const opp = oppOf(config);
  const slug = config.key || '';
  const list = useMemo(
    () => (data.babies ? partners(data.babies, data.reports || []) : null),
    [data.babies, data.reports],
  );
  const partner =
    list?.find((p) => p.slug === slug) ||
    list?.find((p) => sameFacility(p.name, slug.replace(/-/g, ' '))) ||
    null;
  const [sort, setSort] = useState<Sort>({ key: 'name', dir: 'asc' });
  const contacts = partner ? contactsOf(partner.reports) : [];
  return (
    <CoordinatorPage config={config} data={data} active="partners">
      <Crumbs
        items={[
          { label: 'Partners', href: partnersUrl(opp) },
          { label: partner?.name || 'Facility' },
        ]}
      />
      <div className="sp-home">
        <ReadFailed data={data} />
        <ReportsFailed data={data} />
        {list && !partner ? (
          <Problem
            error={
              new Error(
                'No baby or report case names this facility. It may have been renamed.',
              )
            }
          />
        ) : null}
        {!list && !data.error ? (
          <Loading what="Reading the registry from CommCare…" />
        ) : null}
        {partner ? (
          <section className="sp-records">
            <PageHead icon={<I.Handshake size={40} />} title={partner.name}>
              <span className="sp-quiet">
                {partner.counties.join(', ')}
                {partner.counties.length ? ' County · ' : ''}
                {plural(partner.babies.length, 'child', 'children')} ·{' '}
                {plural(partner.openScreens, 'open screen')} ·{' '}
                {plural(partner.openFollowups, 'open follow-up')}
              </span>
            </PageHead>
            <div className="sp-list-body">
              <div className="sp-partner-top">
                <div>
                  <h2 className="sp-eyebrow sp-sec-h">Monthly reports</h2>
                  <div className="sp-tablecard">
                    <ReportsTable
                      reports={partner.reports}
                      opp={opp}
                      today={today}
                      partnerList={list || []}
                    />
                  </div>
                </div>
                <section
                  className="sp-sidecard"
                  aria-labelledby="sp-pcontacts-h"
                  data-testid="sp-partner-contacts"
                >
                  <h2 id="sp-pcontacts-h">Reporting contacts</h2>
                  {contacts.length ? (
                    contacts.map(([group, people]) => (
                      <div className="sp-contact-group" key={group}>
                        <p className="sp-eyebrow sp-eyebrow-sm">{group}</p>
                        {people.map((c) => (
                          <div
                            className="sp-contact"
                            key={`${c.name}-${c.role}`}
                          >
                            <p className="sp-contact-name">{c.name}</p>
                            <p>{c.role}</p>
                            {c.extra ? <p>{c.extra}</p> : null}
                          </div>
                        ))}
                      </div>
                    ))
                  ) : (
                    <p className="sp-quiet">
                      No monthly report case for this facility lists contacts.
                    </p>
                  )}
                </section>
              </div>
              <h2 className="sp-eyebrow sp-sec-h">Babies born here</h2>
              <div className="sp-tablecard">
                <ChildTable
                  babies={sortBabies(partner.babies, sort)}
                  opp={opp}
                  sort={sort}
                  onSort={setSort}
                  empty="No baby case names this facility."
                  testid="sp-partner-babies"
                />
              </div>
              <Provenance
                data={data}
                what="The Babies and Facility reports case lists"
                opp={opp}
              />
            </div>
          </section>
        ) : null}
      </div>
    </CoordinatorPage>
  );
}

// ---------------------------------------------------------------------------
// Settings: data sources
// ---------------------------------------------------------------------------

const UPDATE_SCREENS_ANSWERS = [
  'heel_result',
  'heel_status',
  'heel_note',
  'pulse_result',
  'pulse_status',
  'hearing_result',
  'hearing_status',
  'hearing_note',
  'followup',
  'last_updated',
  'report_month',
];
const UPDATE_REPORT_ANSWERS = [
  'heel_screened',
  'heel_home',
  'heel_walkin',
  'heel_complete',
  'heel_status',
  'pulse_screened',
  'hearing_screened',
  'hearing_home',
  'hearing_walkin',
  'hearing_complete',
  'hearing_status',
  'history_json',
];

export function SettingsPage({ config }: { config: SproutsConfig }) {
  const data = useSproutsData(config);
  const id = data.client?.opportunityId || '';
  const oppName = config.candidates.find((c) => c.id === id)?.name || '';
  const [refreshing, setRefreshing] = useState(false);
  const reads = [
    {
      module: APP.babies,
      form: APP.updateScreens,
      list: data.babyList,
      error: data.error,
      used: 'Every page: the home, Child Records, the worklists, a child, Partners, the monthly report',
    },
    {
      module: APP.reports,
      form: APP.updateReport,
      list: data.reportList,
      error: data.reportsError,
      used: 'The home’s Facility Reporting row, Facility Reporting, Partners, a facility, the monthly report',
    },
  ];
  return (
    <CoordinatorPage config={config} data={data} active="settings">
      <div className="sp-home">
        <ReadFailed data={data} />
        <section className="sp-records">
          <PageHead icon={<I.Settings size={40} />} title="Data sources">
            <button
              type="button"
              className="sp-btn sp-btn-outline"
              disabled={refreshing || !data.client}
              onClick={async () => {
                setRefreshing(true);
                await data.reload(true);
                setRefreshing(false);
              }}
              data-testid="sp-refresh"
            >
              {refreshing ? 'Reading…' : 'Read again from CommCare'}
            </button>
          </PageHead>
          <div className="sp-list-body sp-sources">
            <p className="sp-blurb">
              How these screens come together: nothing here is stored by the
              page or by labs. Each page reads two CommCare case lists through
              Connect Web’s headless API, acting as the worker checked out
              below, and saves by submitting the app’s own forms. What you see
              is what CommCare holds for that worker.
            </p>

            <div className="sp-source-cards">
              <section className="sp-sheet sp-pad" data-testid="sp-src-worker">
                <h2 className="sp-eyebrow sp-sec-h">Acting as</h2>
                <dl className="sp-facts">
                  <dt>Worker</dt>
                  <dd>{config.worker?.name || '—'}</dd>
                  <dt>How</dt>
                  <dd>
                    Checked out on Connect Web.{' '}
                    <a href="/connect-web/workers/">Workers</a>
                  </dd>
                </dl>
              </section>
              <section className="sp-sheet sp-pad" data-testid="sp-src-opp">
                <h2 className="sp-eyebrow sp-sec-h">Connect opportunity</h2>
                <dl className="sp-facts">
                  <dt>Name</dt>
                  <dd>
                    {id ? (
                      <a href={opportunityUrl(id)} data-testid="sp-opp-link">
                        {oppName || id}
                      </a>
                    ) : (
                      '—'
                    )}
                  </dd>
                  <dt>Id</dt>
                  <dd>
                    <code>{id || '—'}</code>
                  </dd>
                  <dt>Chosen</dt>
                  <dd>
                    {config.explicit
                      ? 'Named in the address (?opportunity=).'
                      : 'The first of the worker’s claimed opportunities whose deliver app has a “Babies” menu.'}
                  </dd>
                  <dt>App</dt>
                  <dd>
                    The opportunity’s <b>deliver</b> app (its released build)
                  </dd>
                </dl>
              </section>
            </div>

            <h2 className="sp-eyebrow sp-sec-h">Case lists read</h2>
            <div className="sp-tablecard">
              <table
                className="sp-table sp-table-wrap"
                data-testid="sp-src-reads"
              >
                <thead>
                  <tr>
                    <th style={{ width: 340 }}>Menu › form</th>
                    <th style={{ width: 90 }}>Rows now</th>
                    <th>Columns (case properties)</th>
                    <th style={{ width: 300 }}>Read by</th>
                  </tr>
                </thead>
                <tbody>
                  {reads.map((r) => (
                    <tr key={r.module}>
                      <td>
                        <b>{r.module}</b> › {r.form}
                        <div className="sp-small sp-muted">
                          POST{' '}
                          <code>{id ? casesUrl(id) : '…/deliver/cases/'}</code>
                        </div>
                      </td>
                      <td data-testid="sp-src-count">
                        {r.list
                          ? r.list.cases.length
                          : r.error
                            ? 'Failed'
                            : '…'}
                      </td>
                      <td>
                        <span className="sp-colchips">
                          {(r.list?.columns || []).map((c) => (
                            <code key={c}>{c}</code>
                          ))}
                        </span>
                      </td>
                      <td className="sp-small">{r.used}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <h2 className="sp-eyebrow sp-sec-h">Forms the pages submit</h2>
            <div className="sp-tablecard">
              <table
                className="sp-table sp-table-wrap"
                data-testid="sp-src-forms"
              >
                <thead>
                  <tr>
                    <th style={{ width: 340 }}>Menu › form</th>
                    <th style={{ width: 300 }}>Submitted from</th>
                    <th>Questions answered (by id)</th>
                  </tr>
                </thead>
                <tbody>
                  <tr>
                    <td>
                      <b>{APP.babies}</b> › {APP.updateScreens}
                      <div className="sp-small sp-muted">
                        POST{' '}
                        <code>
                          {id ? fillFormUrl(id) : '…/deliver/fill-form/'}
                        </code>
                      </div>
                    </td>
                    <td className="sp-small">
                      A child’s page (Update screens); the monthly report’s
                      Save, once per changed baby
                    </td>
                    <td>
                      <span className="sp-colchips">
                        {UPDATE_SCREENS_ANSWERS.map((c) => (
                          <code key={c}>{c}</code>
                        ))}
                      </span>
                    </td>
                  </tr>
                  <tr>
                    <td>
                      <b>{APP.reports}</b> › {APP.updateReport}
                      <div className="sp-small sp-muted">
                        POST{' '}
                        <code>
                          {id ? fillFormUrl(id) : '…/deliver/fill-form/'}
                        </code>
                      </div>
                    </td>
                    <td className="sp-small">
                      The monthly report’s Save; a child’s page, when its save
                      screens a baby on an open report (the count and a history
                      entry)
                    </td>
                    <td>
                      <span className="sp-colchips">
                        {UPDATE_REPORT_ANSWERS.map((c) => (
                          <code key={c}>{c}</code>
                        ))}
                      </span>
                    </td>
                  </tr>
                  <tr>
                    <td>
                      <b>{APP.babies}</b> › {APP.registerBaby}
                    </td>
                    <td className="sp-small">
                      “Add a baby” and “Register twin B” open it in the form
                      player
                    </td>
                    <td className="sp-small">
                      {id ? (
                        <a href={playerUrl(id)}>Open the form player</a>
                      ) : null}{' '}
                      (filled in by hand there)
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>

            <p className="sp-provenance" data-testid="sp-read-time">
              <I.Clock size={14} />{' '}
              {data.readAt
                ? `Read from CommCare at ${clock(data.readAt)} on ${data.readAt.toLocaleDateString('en-US')}${data.fromCache ? `, by an earlier page; pages reuse a read for up to ${CACHE_MS / 60_000} minutes, and any save drops it` : ''}.`
                : 'Reading…'}
            </p>
          </div>
        </section>
      </div>
    </CoordinatorPage>
  );
}

// ---------------------------------------------------------------------------
// Help
// ---------------------------------------------------------------------------

export function HelpPage({ config }: { config: SproutsConfig }) {
  const opp = oppOf(config);
  const screens: [string, string, string][] = [
    [
      'Home',
      homeUrl(opp),
      'At a glance counts what is open across the registry; each row and chip opens the children it counts. Since yesterday lists recent events; Child Records shows the ten most recently updated children.',
    ],
    [
      'Child Records',
      recordsUrl(opp),
      'Search every child by name, PID, date of birth, mother, phone, county, facility or open follow-up; sort on any column. The search is in the address, so it can be shared and Back works.',
    ],
    [
      'A child',
      recordsUrl(opp),
      'Everything the baby’s case holds, and an Update screens panel that submits the app’s form and reads the case back.',
    ],
    [
      'Worklists',
      listUrl('hearing', opp),
      'Hearing follow-up, Assignments, Early intervention and Parent guides: exactly the children their glance row counts, filterable by chip.',
    ],
    [
      'Facility Reporting',
      reportsUrl(opp),
      'Every monthly summary report, how late it is and each screen’s status. Open one to record results for its babies and complete it.',
    ],
    [
      'Partners',
      partnersUrl(opp),
      'The birth facilities named in the baby cases, with their children, open screens, follow-ups, reports and reporting contacts.',
    ],
    [
      'Data sources',
      settingsUrl(opp),
      'Exactly which worker, opportunity, case lists and forms these pages use, with live row counts.',
    ],
  ];
  return (
    <Shell
      user={COORDINATOR}
      rail={coordinatorRail(opp, null, null)}
      active="help"
    >
      <div className="sp-home">
        <section className="sp-records">
          <PageHead icon={<I.Headset size={40} />} title="Help" />
          <div className="sp-list-body">
            <p className="sp-blurb" data-testid="sp-help-intro">
              Sprouts reads and writes CommCare through Connect Web, as the
              worker checked out on Connect Web. Every number and name on these
              pages comes from the app’s “Babies” and “Facility reports” case
              lists; every save submits one of the app’s own forms, so the
              change is in CommCare the moment it is saved.
            </p>
            <div className="sp-tablecard">
              <table className="sp-table sp-table-wrap" data-testid="sp-help">
                <thead>
                  <tr>
                    <th style={{ width: 220 }}>Screen</th>
                    <th>What it does</th>
                  </tr>
                </thead>
                <tbody>
                  {screens.map(([name, href, text]) => (
                    <tr key={name}>
                      <td>
                        <a href={href}>{name}</a>
                      </td>
                      <td>{text}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </section>
      </div>
    </Shell>
  );
}
