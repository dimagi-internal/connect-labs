/**
 * Sprouts on Connect Web: the EHDI coordinator's home and a hospital's monthly report (here), and
 * the pages they link to (pages.tsx), drawn from CommCare cases read and written as the
 * checked-out worker (data.ts → client.ts → connect_web/headless.py).
 */
import React, { useEffect, useMemo, useState } from 'react';

import * as I from './icons';
import {
  APP,
  ApiError,
  type SproutsConfig,
  childUrl,
  listUrl,
  partnerUrl,
  playerUrl,
  recordsUrl,
  reportUrl,
  reportsUrl,
} from './client';
import { forget, useSproutsData } from './data';
import { FollowupPage } from './followup';
import { SearchForm } from './search';
import {
  type Baby,
  type Edits,
  type FacilityReport,
  EMPTY_SEARCH,
  FILTERS,
  type Filter,
  type GlanceUrls,
  type ReportEdits,
  RESULTS,
  SCREENS,
  SCREEN_NAMES,
  type Screen,
  babiesAt,
  changed,
  childRecords,
  daysLate,
  facilitySlug,
  filterCounts,
  findBaby,
  glance,
  inFilter,
  longDay,
  monthName,
  parseDate,
  planSave,
  reportChanged,
  resultOf,
  sinceYesterday,
  usDate,
  waitingOn,
} from './model';
import {
  ChildPage,
  HelpPage,
  ListPage,
  PartnerPage,
  PartnersPage,
  RecordsPage,
  ReportsPage,
  SettingsPage,
} from './pages';
import {
  COORDINATOR,
  ChildTable,
  Chip,
  Loading,
  Problem,
  ScreenLine,
  Shell,
  StatusWord,
  coordinatorRail,
  here,
  hospitalRail,
  oppOf,
  sexWord,
} from './shell';

export function glanceUrls(opp: string | null): GlanceUrls {
  return {
    list: (key, chip) => listUrl(key, opp, chip),
    report: (id) => reportUrl(id, opp),
    reports: () => reportsUrl(opp),
  };
}

// ---------------------------------------------------------------------------
// The coordinator home
// ---------------------------------------------------------------------------

function Home({ config }: { config: SproutsConfig }) {
  const today = parseDate(config.today) || new Date();
  const data = useSproutsData(config);
  const { babies, reports, error } = data;
  const opp = oppOf(config);
  const items = babies
    ? glance(babies, reports || [], today, glanceUrls(opp))
    : [];
  const since = babies ? sinceYesterday(babies) : [];
  const rows = babies ? childRecords(babies, EMPTY_SEARCH) : [];
  const back = here();
  const left = items.filter((i) =>
    ['hearing', 'assignments', 'facility'].includes(i.key),
  );
  const right = items.filter((i) => ['early', 'guides'].includes(i.key));

  const glanceRow = (item: (typeof items)[number]) => {
    const Icon = I.GLANCE_ICONS[item.icon];
    const isFacility = item.key === 'facility';
    const chips =
      isFacility && data.reportsError ? (
        <span className="sp-chip sp-chip-red" data-testid="sp-reports-error">
          Couldn’t read the facility reports.{' '}
          <button
            type="button"
            className="sp-linkbtn"
            onClick={() => data.reloadReports()}
          >
            Try again
          </button>
        </span>
      ) : isFacility && !reports ? (
        <span className="sp-quiet">Reading the reports…</span>
      ) : item.chips.length ? (
        item.chips.map((c) => <Chip key={c.text} {...c} />)
      ) : (
        <span className="sp-quiet">Nothing open</span>
      );
    return (
      <div
        key={item.key}
        className="sp-glance-row"
        data-testid={`sp-glance-${item.key}`}
      >
        <span className="sp-glance-icon">
          <Icon size={40} />
        </span>
        <span className="sp-glance-body">
          <a className="sp-glance-title sp-stretch" href={item.href}>
            {item.title}
          </a>
          <span className="sp-chips">{chips}</span>
        </span>
        {item.count ? (
          <span className="sp-count">{item.count}</span>
        ) : (
          <span className="sp-count-empty" />
        )}
        <I.ChevronRight size={20} className="sp-chev" />
      </div>
    );
  };

  return (
    <Shell
      user={COORDINATOR}
      rail={coordinatorRail(opp, babies, reports)}
      active="home"
    >
      <div className="sp-home">
        <h1 className="sp-day">{longDay(today)}</h1>
        {error ? <Problem error={error} onRetry={() => data.reload()} /> : null}
        {data.reportsError ? (
          <Problem
            what="Couldn’t read the facility reports from CommCare."
            error={data.reportsError}
            onRetry={() => data.reloadReports()}
          />
        ) : null}
        <div className="sp-top">
          <section className="sp-card sp-glance" aria-labelledby="sp-glance-h">
            <header className="sp-card-head">
              <span className="sp-alert-badge">
                <I.Alert size={18} />
              </span>
              <h2 id="sp-glance-h">At a glance</h2>
            </header>
            {babies ? (
              <div className="sp-glance-grid">
                <div>{left.map(glanceRow)}</div>
                <div>{right.map(glanceRow)}</div>
              </div>
            ) : error ? null : (
              <Loading what="Reading the registry from CommCare…" />
            )}
          </section>
          <aside className="sp-card sp-since" aria-labelledby="sp-since-h">
            <div className="sp-since-scroll">
              <h2 id="sp-since-h" className="sp-eyebrow">
                Since yesterday
              </h2>
              {since.map((s) => (
                <a
                  className="sp-since-item"
                  key={s.id}
                  href={childUrl(s.id, opp, back)}
                  data-testid="sp-since-item"
                >
                  {s.icon === 'clock' ? (
                    <I.Clock size={18} />
                  ) : (
                    <I.ArrowRight size={18} />
                  )}
                  <div>
                    <p className="sp-since-head">
                      <b>{s.name}</b>
                      <span>{s.at}</span>
                    </p>
                    <p className="sp-since-text">{s.text}</p>
                  </div>
                </a>
              ))}
              {babies && !since.length ? (
                <p className="sp-quiet">Nothing new since yesterday.</p>
              ) : null}
            </div>
          </aside>
        </div>

        <section className="sp-records" aria-labelledby="sp-records-h">
          <header className="sp-records-head">
            <I.Records size={40} />
            <h2 id="sp-records-h">
              <a href={recordsUrl(opp)} className="sp-head-link">
                Child Records
              </a>
            </h2>
          </header>
          <div className="sp-records-body">
            <SearchForm initial={EMPTY_SEARCH} babies={babies} opp={opp} />
            <div className="sp-tablecard">
              <p className="sp-table-caption" data-testid="sp-registry-count">
                Recently updated ·{' '}
                {(babies?.length ?? 0).toLocaleString('en-US')} children in the
                registry ·{' '}
                <a href={recordsUrl(opp)} data-testid="sp-all-records">
                  See all
                </a>
              </p>
              <ChildTable babies={rows} opp={opp} />
              {!babies && !error ? (
                <Loading what="Reading child records from CommCare…" />
              ) : null}
            </div>
          </div>
        </section>
      </div>
    </Shell>
  );
}

// ---------------------------------------------------------------------------
// The monthly report
// ---------------------------------------------------------------------------

interface SaveState {
  busy: boolean;
  step: number;
  total: number;
  label: string;
  done?: string;
  error?: string;
}

function Report({ config }: { config: SproutsConfig }) {
  const today = parseDate(config.today) || new Date();
  const data = useSproutsData(config);
  const { client, babies: allBabies } = data;
  const report = useMemo(
    () => data.reports?.find((r) => r.id === config.caseId) || null,
    [data.reports, config.caseId],
  );
  const error =
    data.error ||
    data.reportsError ||
    (data.reports && !report
      ? new ApiError(
          'This monthly report isn’t one the worker can see.',
          'NO_REPORT',
          404,
        )
      : null);
  const [edits, setEdits] = useState<Edits>({});
  const [reportEdits, setReportEdits] = useState<ReportEdits>({});
  const [filter, setFilter] = useState<Filter>('needs');
  const [query, setQuery] = useState('');
  const [save, setSave] = useState<SaveState | null>(null);

  const babies = useMemo(
    () => (report && allBabies ? babiesAt(allBabies, report.facility) : []),
    [report, allBabies],
  );
  const counts = filterCounts(babies, edits);
  const shown = babies.filter(
    (b) => inFilter(b, filter, edits) && findBaby(b, query),
  );
  const unsavedBabies = babies.filter((b) => changed(b, edits).length).length;
  const unsavedReport = report ? reportChanged(report, reportEdits).length : 0;
  const dirty = unsavedBabies + unsavedReport > 0;
  const opp = oppOf(config);
  const back = here();
  const waiting = (s: Screen) => babies.filter((b) => waitingOn(b, s)).length;

  useEffect(() => {
    if (!dirty) return undefined;
    const warn = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = '';
    };
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty]);

  const choose = (b: Baby, s: Screen, value: string) =>
    setEdits((e) => ({ ...e, [b.id]: { ...(e[b.id] || {}), [s]: value } }));

  async function doSave() {
    if (!client || !report || !allBabies) return;
    const plan = planSave(report, babies, edits, reportEdits, today);
    const total = plan.babies.length + 1;
    try {
      let step = 0;
      for (const u of plan.babies) {
        step += 1;
        setSave({
          busy: true,
          step,
          total,
          label: `Saving ${u.name}’s screens`,
        });
        const r = await client.fill(
          APP.babies,
          APP.updateScreens,
          u.caseId,
          u.answers,
        );
        if (!r.submitted)
          throw new Error(
            `${u.name}: ${r.message} ${Object.values(r.errors || {}).join(' ')}`.trim(),
          );
      }
      setSave({
        busy: true,
        step: total,
        total,
        label: 'Saving the monthly report',
      });
      const r = await client.fill(
        APP.reports,
        APP.updateReport,
        report.id,
        plan.report,
      );
      if (!r.submitted)
        throw new Error(
          `${r.message} ${Object.values(r.errors || {}).join(' ')}`.trim(),
        );
      setSave({
        busy: true,
        step: total,
        total,
        label: 'Reading the report back from CommCare',
      });
      forget();
      await data.reload();
      setEdits({});
      setReportEdits({});
      setSave({
        busy: false,
        step: total,
        total,
        label: '',
        done: `Saved to CommCare and read back (${total} ${total === 1 ? 'form' : 'forms'}).`,
      });
    } catch (e) {
      forget(); // forms before the failed one are saved: the kept lists are out of date
      setSave({
        busy: false,
        step: 0,
        total,
        label: '',
        error: e instanceof Error ? e.message : String(e),
      });
    }
  }

  const rail = hospitalRail(opp);
  const user = report
    ? [
        report.reporter &&
          `${report.reporter}${report.reporterRole ? `, ${report.reporterRole}` : ''}`,
        report.facility,
      ]
        .filter(Boolean)
        .join(' · ')
    : '';

  if (!report || !allBabies)
    return (
      <Shell user={user} rail={rail} active="report">
        <div className="sp-crumbs">
          <a href={reportsUrl(opp)}>Monthly Summary Report</a>
        </div>
        <div className="sp-report-pad">
          {error ? (
            <Problem
              error={error}
              onRetry={() =>
                data.error ? data.reload() : data.reloadReports()
              }
            />
          ) : (
            <Loading what="Reading the report from CommCare…" />
          )}
        </div>
      </Shell>
    );

  const late = daysLate(report.due, today);
  const month = monthName(report.monthLabel);
  const locked = SCREENS.some((s) => report.screens[s].complete);
  const saving = !!save?.busy;

  return (
    <Shell user={user} rail={rail} active="report">
      <nav className="sp-crumbs" aria-label="Breadcrumb">
        <a href={reportsUrl(opp)}>Monthly Summary Report</a>
        <I.ChevronRight size={14} />
        <span>{report.monthLabel}</span>
      </nav>
      <section className="sp-summary" data-testid="sp-summary">
        <div className="sp-sum-main">
          <h1>{report.monthLabel}</h1>
          <dl>
            <dt>Facility</dt>
            <dd>
              <a
                href={partnerUrl(facilitySlug(report.facility), opp)}
                data-testid="sp-report-facility"
              >
                {report.facility}
              </a>
            </dd>
            <dt>Due</dt>
            <dd
              className={
                late && late > 0 && report.status !== 'complete'
                  ? 'sp-late'
                  : ''
              }
            >
              {late && late > 0 && report.status !== 'complete' ? (
                <I.ClockAlert size={17} />
              ) : null}
              {usDate(report.due)}
              {late && late > 0 && report.status !== 'complete'
                ? `, ${late} ${late === 1 ? 'day' : 'days'} late`
                : ''}
            </dd>
            <dt>Status</dt>
            <dd>{report.status === 'complete' ? 'Complete' : 'Open'}</dd>
            <dt>Live Births</dt>
            <dd>{report.liveBirths}</dd>
          </dl>
        </div>
        {SCREENS.map((s) => {
          const sc = report.screens[s];
          const done = sc.status === 'complete';
          return (
            <div className="sp-sum-col" key={s} data-testid={`sp-sum-${s}`}>
              <h2 className="sp-eyebrow">{SCREEN_NAMES[s]}</h2>
              <dl>
                <dt>Status</dt>
                <dd>
                  <StatusWord status={sc.status} />
                </dd>
                {done ? (
                  <>
                    <dt>Completed</dt>
                    <dd>{sc.completedNote || 'Yes'}</dd>
                  </>
                ) : (
                  <>
                    <dt>Still Waiting</dt>
                    <dd className="sp-amber">
                      <I.AlertCircle size={16} /> {waiting(s)}{' '}
                      {waiting(s) === 1 ? 'baby' : 'babies'}
                    </dd>
                  </>
                )}
              </dl>
            </div>
          );
        })}
      </section>

      <div className="sp-report-pad">
        <div className="sp-tab">Update Monthly Report</div>
        <div className="sp-panel">
          <div className="sp-sheet">
            <div className="sp-pills" role="toolbar" aria-label="Babies">
              <span className="sp-eyebrow sp-pills-label">Babies</span>
              {FILTERS.map(([key, label]) => (
                <button
                  type="button"
                  key={key}
                  className={`sp-pill${filter === key ? ' is-active' : ''}`}
                  aria-pressed={filter === key}
                  onClick={() => setFilter(key)}
                  data-testid={`sp-filter-${key}`}
                >
                  {label}
                  <span
                    className={`sp-pill-n${counts[key] && key !== 'unsaved' && key !== 'all' ? ' is-hot' : ''}`}
                  >
                    {counts[key]}
                  </span>
                </button>
              ))}
              <span className="sp-pills-gap" />
              <label className="sp-find">
                <I.Search size={14} />
                <input
                  placeholder="Find a baby on this report"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  aria-label="Find a baby on this report"
                />
              </label>
              <a
                className="sp-btn sp-btn-outline sp-add"
                href={playerUrl(client!.opportunityId)}
              >
                <I.UserPlus size={17} /> Add a baby
              </a>
            </div>

            <div className="sp-grid sp-grid-head">
              <span className="sp-eyebrow">Baby</span>
              {SCREENS.map((s) => (
                <span className="sp-eyebrow" key={s}>
                  {SCREEN_NAMES[s]}
                  {report.screens[s].status === 'complete' ? (
                    <span className="sp-head-ok">
                      <I.CheckCircle size={15} />{' '}
                      <span className="sp-ink">Complete</span>
                    </span>
                  ) : null}
                </span>
              ))}
            </div>
            <div data-testid="sp-babies">
              {shown.map((b) => (
                <div
                  className={`sp-grid sp-baby${changed(b, edits).length ? ' is-dirty' : ''}`}
                  key={b.id}
                  data-testid="sp-baby"
                >
                  <div className="sp-baby-id">
                    <p className="sp-baby-name">
                      <a
                        href={childUrl(b.id, opp, back)}
                        data-testid="sp-baby-link"
                      >
                        {b.name}
                      </a>
                      <a
                        href={childUrl(b.id, opp, back)}
                        className="sp-info-link"
                        aria-label={`${b.name}: the child's record`}
                        title={[
                          b.pid && `PID ${b.pid}`,
                          b.mother && `Mother: ${b.mother}`,
                        ]
                          .filter(Boolean)
                          .join(' · ')}
                      >
                        <I.Info size={17} />
                      </a>
                    </p>
                    <dl>
                      <dt>Born</dt>
                      <dd>{usDate(b.dob)}</dd>
                      <dt>Sex</dt>
                      <dd>{sexWord(b.sex)}</dd>
                      <dt>MRN</dt>
                      <dd>{b.mrn}</dd>
                    </dl>
                    {b.nicu ? (
                      <p className="sp-baby-note">
                        <I.Pulse size={15} /> In the NICU
                      </p>
                    ) : null}
                    {b.transfer ? (
                      <p className="sp-baby-note">
                        <I.ArrowRight size={15} /> {b.transfer}
                      </p>
                    ) : null}
                    {b.twin ? (
                      <p className="sp-baby-note">
                        <I.Users size={15} />{' '}
                        {b.twin.replace(/^twin/i, 'Twins')}
                      </p>
                    ) : null}
                    {/baby a$/i.test(b.twin) &&
                    !babies.some(
                      (o) =>
                        o !== b &&
                        /baby b$/i.test(o.twin) &&
                        o.mother === b.mother,
                    ) ? (
                      <a
                        className="sp-link sp-twin-link"
                        href={playerUrl(client!.opportunityId)}
                      >
                        <I.Users size={16} /> Register twin B
                      </a>
                    ) : null}
                  </div>
                  {SCREENS.map((s) => {
                    const value = resultOf(b, s, edits);
                    return (
                      <div className="sp-screen" key={s}>
                        <ScreenLine baby={b} screen={s} />
                        <div className="sp-select">
                          <select
                            value={value}
                            disabled={saving}
                            onChange={(e) => choose(b, s, e.target.value)}
                            aria-label={`${SCREEN_NAMES[s]} for ${b.name}`}
                            data-testid={`sp-result-${s}`}
                          >
                            {RESULTS.map(([v, label]) => (
                              <option key={v} value={v}>
                                {label}
                              </option>
                            ))}
                          </select>
                          <I.ChevronDown size={16} />
                        </div>
                        {b.screens[s].status === 'open' ? (
                          <button
                            type="button"
                            className="sp-link"
                            disabled={saving}
                            onClick={() => choose(b, s, 'no_change')}
                          >
                            <I.History size={16} /> Same as last month
                          </button>
                        ) : null}
                      </div>
                    );
                  })}
                </div>
              ))}
              {!shown.length ? (
                <p className="sp-quiet sp-empty">
                  {filter === 'unsaved'
                    ? 'Every change is saved.'
                    : 'No baby on this report matches.'}
                </p>
              ) : null}
            </div>

            <h2 className="sp-eyebrow sp-counts-h">Counts and completion</h2>
            <p className="sp-births">
              <span>
                Live Births in {month}
                <sup>*</sup>
              </span>
              <b>{report.liveBirths}</b>
              {locked ? (
                <span className="sp-locked">
                  <I.Lock size={16} /> Locked once a screen is complete
                </span>
              ) : null}
            </p>
            <div className="sp-cards">
              {SCREENS.map((s) => {
                const sc = report.screens[s];
                const lockedCard = sc.status === 'complete';
                const n = waiting(s);
                const key = (f: string) => `${s}_${f}` as keyof ReportEdits;
                const doneEdit = reportEdits[key('complete')] as
                  boolean | undefined;
                return (
                  <div
                    className={`sp-countcard${lockedCard ? ' is-locked' : ''}`}
                    key={s}
                    data-testid={`sp-count-${s}`}
                  >
                    <div className="sp-countcard-head">
                      <h3>
                        {SCREEN_NAMES[s]}
                        {lockedCard ? <I.Lock size={17} /> : null}
                      </h3>
                      <StatusWord status={sc.status} />
                    </div>
                    {lockedCard ? (
                      <dl className="sp-kv">
                        <dt>Completed</dt>
                        <dd>{sc.completedNote.replace(/,\s*/, ' by ')}</dd>
                        <dt>Screened here</dt>
                        <dd>
                          {sc.screened} of {report.liveBirths}
                        </dd>
                        <dt>Home births screened</dt>
                        <dd>{sc.home || 0}</dd>
                        <dt>Walk-ins screened</dt>
                        <dd>{sc.walkin || 0}</dd>
                      </dl>
                    ) : (
                      <>
                        <dl className="sp-kv">
                          <dt>Screened here</dt>
                          <dd>
                            {sc.screened} of {report.liveBirths}
                          </dd>
                          <dt>Not yet screened</dt>
                          <dd>
                            {Math.max(0, report.liveBirths - sc.screened)}
                          </dd>
                          <dt>Still waiting</dt>
                          <dd>
                            {n} {n === 1 ? 'baby' : 'babies'}
                          </dd>
                        </dl>
                        {s !== 'pulse' ? (
                          <div className="sp-inputs">
                            <label>
                              Home Births Screened
                              <input
                                inputMode="numeric"
                                value={
                                  (reportEdits[key('home')] as
                                    string | undefined) ?? sc.home
                                }
                                disabled={saving}
                                onChange={(e) =>
                                  setReportEdits((r) => ({
                                    ...r,
                                    [key('home')]: e.target.value,
                                  }))
                                }
                              />
                            </label>
                            <label>
                              Walk-Ins Screened
                              <input
                                inputMode="numeric"
                                value={
                                  (reportEdits[key('walkin')] as
                                    string | undefined) ?? sc.walkin
                                }
                                disabled={saving}
                                onChange={(e) =>
                                  setReportEdits((r) => ({
                                    ...r,
                                    [key('walkin')]: e.target.value,
                                  }))
                                }
                              />
                            </label>
                          </div>
                        ) : null}
                        <label
                          className={`sp-complete${n ? ' is-blocked' : ''}`}
                        >
                          <input
                            type="checkbox"
                            disabled={!!n || saving}
                            checked={doneEdit ?? sc.complete}
                            onChange={(e) =>
                              setReportEdits((r) => ({
                                ...r,
                                [key('complete')]: e.target.checked,
                              }))
                            }
                          />
                          <span>
                            <span className="sp-complete-title">
                              {SCREEN_NAMES[s]} is complete for {month}
                            </span>
                            {n ? (
                              <span className="sp-complete-why">
                                {n}{' '}
                                {n === 1
                                  ? 'baby still needs'
                                  : 'babies still need'}{' '}
                                an {month} update.{' '}
                                <button
                                  type="button"
                                  className="sp-showthem"
                                  onClick={() => {
                                    setFilter(
                                      s === 'pulse' ? 'needs' : (s as Filter),
                                    );
                                    window.scrollTo({
                                      top: 0,
                                      behavior: 'smooth',
                                    });
                                  }}
                                >
                                  Show them
                                </button>
                              </span>
                            ) : null}
                          </span>
                        </label>
                      </>
                    )}
                  </div>
                );
              })}
            </div>
            <footer className="sp-savebar" data-testid="sp-savebar">
              <p role="status" aria-live="polite" data-testid="sp-save-status">
                {save?.busy ? (
                  <>
                    <span className="sp-spinner" aria-hidden="true" />{' '}
                    {save.label}… ({save.step} of {save.total})
                  </>
                ) : save?.error ? (
                  <span className="sp-late">Not saved: {save.error}</span>
                ) : dirty ? (
                  `${unsavedBabies + unsavedReport} ${unsavedBabies + unsavedReport === 1 ? 'change is' : 'changes are'} not saved yet.`
                ) : save?.done ? (
                  save.done
                ) : (
                  'Everything is saved.'
                )}
              </p>
              <button
                type="button"
                className={`sp-btn sp-btn-primary sp-save${saving ? ' is-busy' : ''}`}
                disabled={saving || !dirty}
                onClick={doSave}
                data-testid="sp-save"
              >
                {saving ? 'Saving…' : 'Save report'}
              </button>
            </footer>
          </div>

          <aside className="sp-side">
            <section className="sp-sidecard" aria-labelledby="sp-contacts-h">
              <h2 id="sp-contacts-h">Reporting contacts</h2>
              {groupContacts(report).map(([group, people]) => (
                <div className="sp-contact-group" key={group}>
                  <p className="sp-eyebrow sp-eyebrow-sm">{group}</p>
                  {people.map((c) => (
                    <div className="sp-contact" key={`${c.name}-${c.role}`}>
                      <p className="sp-contact-name">
                        {c.name}
                        {c.you ? (
                          <span className="sp-you">
                            <I.User size={14} /> You
                          </span>
                        ) : null}
                      </p>
                      <p>{c.role}</p>
                      {c.extra ? <p>{c.extra}</p> : null}
                    </div>
                  ))}
                </div>
              ))}
            </section>
            <section
              className="sp-sidecard"
              aria-labelledby="sp-history-h"
              data-testid="sp-history"
            >
              <h2 id="sp-history-h">History</h2>
              {report.history.map((h, i) => {
                const Icon = I.HISTORY_ICONS[h.icon] || I.Doc;
                return (
                  <div className="sp-hist" key={`${i}-${h.date}`}>
                    <Icon size={18} />
                    <div>
                      <p className="sp-hist-head">
                        <b>{h.who}</b>
                        <span>{h.date}</span>
                      </p>
                      <p>{h.text}</p>
                    </div>
                  </div>
                );
              })}
            </section>
          </aside>
        </div>
      </div>
    </Shell>
  );
}

export function groupContacts(
  report: FacilityReport,
): [string, FacilityReport['contacts']][] {
  const groups = new Map<string, FacilityReport['contacts']>();
  for (const c of report.contacts) {
    const g = (c.group || '').toString();
    groups.set(g, [...(groups.get(g) || []), c]);
  }
  return [...groups.entries()];
}

export function App({ config }: { config: SproutsConfig }) {
  switch (config.page) {
    case 'report':
      return <Report config={config} />;
    case 'child':
      return <ChildPage config={config} />;
    case 'followup':
      return <FollowupPage config={config} />;
    case 'list':
      return <ListPage config={config} />;
    case 'records':
      return <RecordsPage config={config} />;
    case 'reports':
      return <ReportsPage config={config} />;
    case 'partners':
      return <PartnersPage config={config} />;
    case 'partner':
      return <PartnerPage config={config} />;
    case 'settings':
      return <SettingsPage config={config} />;
    case 'help':
      return <HelpPage config={config} />;
    default:
      return <Home config={config} />;
  }
}
