/**
 * Sprouts on Connect Web: the EHDI coordinator's home and a hospital's monthly report, drawn from
 * CommCare cases read and written as the checked-out worker (client.ts → connect_web/headless.py).
 */
import React, { useCallback, useEffect, useMemo, useState } from 'react';

import * as I from './icons';
import {
  APP,
  ApiError,
  type CaseList,
  type SproutsConfig,
  Sprouts,
  connect,
  homeUrl,
  playerUrl,
  reportUrl,
} from './client';
import {
  type Baby,
  type Edits,
  EMPTY_SEARCH,
  type FacilityReport,
  FILTERS,
  type Filter,
  type ReportEdits,
  RESULTS,
  RESULT_LABEL,
  SCREENS,
  SCREEN_NAMES,
  type Screen,
  type Search,
  babiesAt,
  babyFromRow,
  changed,
  childRecords,
  daysLate,
  distinct,
  filterCounts,
  findBaby,
  glance,
  hasFollowup,
  inFilter,
  isSearching,
  longDay,
  monthName,
  parseDate,
  planSave,
  reportChanged,
  reportFromRow,
  resultOf,
  sinceYesterday,
  splitFollowup,
  usDate,
  waitingOn,
} from './model';

// ---------------------------------------------------------------------------
// The shell: top bar and icon rail
// ---------------------------------------------------------------------------

type RailItem = {
  key: string;
  label: string;
  icon: (p: { size?: number }) => React.ReactElement;
  dot?: boolean;
  href?: string;
};

function Shell({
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
            const body = (
              <>
                <Icon size={34} />
                {item.dot ? (
                  <span className="sp-dot" aria-hidden="true" />
                ) : null}
              </>
            );
            const cls = `sp-rail-item${item.key === active ? ' is-active' : ''}`;
            return item.href ? (
              <a
                key={item.key}
                className={cls}
                href={item.href}
                title={item.label}
                aria-label={item.label}
              >
                {body}
              </a>
            ) : (
              <span
                key={item.key}
                className={cls}
                title={item.label}
                aria-label={item.label}
                role="img"
              >
                {body}
              </span>
            );
          })}
        </nav>
        <main className="sp-main">{children}</main>
      </div>
    </div>
  );
}

function Problem({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  const message = error instanceof Error ? error.message : String(error);
  const noWorker = error instanceof ApiError && error.code === 'NO_WORKER';
  return (
    <div className="sp-problem" role="alert" data-testid="sp-problem">
      <I.AlertCircle size={20} />
      <div>
        <p>{message}</p>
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

function Loading({ what }: { what: string }) {
  return (
    <p className="sp-loading" aria-busy="true" data-testid="sp-loading">
      <span className="sp-spinner" aria-hidden="true" /> {what}
    </p>
  );
}

const sexLetter = (sex: string) =>
  sex.startsWith('f') ? 'F' : sex.startsWith('m') ? 'M' : sex.toUpperCase();
const sexWord = (sex: string) =>
  sex.startsWith('f') ? 'Female' : sex.startsWith('m') ? 'Male' : sex;

// ---------------------------------------------------------------------------
// The coordinator home (Child Records)
// ---------------------------------------------------------------------------

function Chip({ text, tone }: { text: string; tone: string }) {
  return <span className={`sp-chip sp-chip-${tone}`}>{text}</span>;
}

function FollowupChip({ text }: { text: string }) {
  if (!text || text.toLowerCase() === 'none')
    return <span className="sp-none">None</span>;
  const { area } = splitFollowup(text);
  const tone = /^(hearing|gbys)$/i.test(area) ? 'teal' : 'blue';
  return <span className={`sp-tag sp-tag-${tone}`}>{text}</span>;
}

function Home({ config }: { config: SproutsConfig }) {
  const today = parseDate(config.today) || new Date();
  const [client, setClient] = useState<Sprouts | null>(null);
  const [babies, setBabies] = useState<Baby[] | null>(null);
  const [reports, setReports] = useState<FacilityReport[]>([]);
  const [error, setError] = useState<unknown>(null);
  const [draft, setDraft] = useState<Search>(EMPTY_SEARCH);
  const [search, setSearch] = useState<Search>(EMPTY_SEARCH);

  const load = useCallback(async () => {
    setError(null);
    try {
      const { client: c, babies: list } = await connect(config);
      setClient(c);
      setBabies(list.cases.map(babyFromRow));
      try {
        const r = await c.cases(APP.reports, APP.updateReport);
        setReports(r.cases.map(reportFromRow));
      } catch {
        setReports([]); // the home still stands without the reports
      }
    } catch (e) {
      setError(e);
    }
  }, [config]);

  useEffect(() => {
    load();
  }, [load]);

  const opp = config.explicit && client ? client.opportunityId : null;
  const toReport = (id: string) => reportUrl(id, opp);
  const items = babies ? glance(babies, reports, today, toReport) : [];
  const since = babies ? sinceYesterday(babies) : [];
  const rows = babies ? childRecords(babies, search) : [];
  const openReport = reports.find((r) => r.status !== 'complete');
  const rail: RailItem[] = [
    { key: 'home', label: 'Home', icon: I.Home, href: homeUrl(opp) },
    { key: 'records', label: 'Child records', icon: I.Records },
    {
      key: 'assignments',
      label: 'Assignments',
      icon: I.Clipboard,
      dot: items.some((i) => i.key === 'assignments' && i.count),
    },
    {
      key: 'hearing',
      label: 'Hearing follow-up',
      icon: I.Ear,
      dot: items.some((i) => i.key === 'hearing' && i.count),
    },
    {
      key: 'early',
      label: 'Early intervention',
      icon: I.Chain,
      dot: items.some((i) => i.key === 'early' && i.count),
    },
    { key: 'partners', label: 'Partners', icon: I.Handshake },
    {
      key: 'guides',
      label: 'Parent guides',
      icon: I.Family,
      dot: items.some((i) => i.key === 'guides' && i.count),
    },
    {
      key: 'reporting',
      label: 'Facility reporting',
      icon: I.Chart,
      dot: !!openReport,
      href: openReport ? toReport(openReport.id) : undefined,
    },
    { key: 'settings', label: 'Settings', icon: I.Settings },
    { key: 'help', label: 'Help', icon: I.Headset },
  ];
  const left = items.filter((i) =>
    ['hearing', 'assignments', 'facility'].includes(i.key),
  );
  const right = items.filter((i) => ['early', 'guides'].includes(i.key));
  const counties = distinct((babies || []).map((b) => b.county));
  const facilities = distinct((babies || []).map((b) => b.facility));
  const set = (patch: Partial<Search>) => setDraft((d) => ({ ...d, ...patch }));

  const glanceRow = (item: (typeof items)[number]) => {
    const Icon = I.GLANCE_ICONS[item.icon];
    const inner = (
      <>
        <span className="sp-glance-icon">
          <Icon size={40} />
        </span>
        <span className="sp-glance-body">
          <span className="sp-glance-title">{item.title}</span>
          <span className="sp-chips">
            {item.chips.length ? (
              item.chips.map((c) => <Chip key={c.text} {...c} />)
            ) : (
              <span className="sp-quiet">Nothing open</span>
            )}
          </span>
        </span>
        {item.count ? (
          <span className="sp-count">{item.count}</span>
        ) : (
          <span className="sp-count-empty" />
        )}
        <I.ChevronRight size={20} className="sp-chev" />
      </>
    );
    return item.href ? (
      <a
        key={item.key}
        className="sp-glance-row"
        href={item.href}
        data-testid={`sp-glance-${item.key}`}
      >
        {inner}
      </a>
    ) : (
      <div
        key={item.key}
        className="sp-glance-row"
        data-testid={`sp-glance-${item.key}`}
      >
        {inner}
      </div>
    );
  };

  return (
    <Shell
      user="Rebecca Lang, EHDI Program Coordinator"
      rail={rail}
      active="home"
    >
      <div className="sp-home">
        <h1 className="sp-day">{longDay(today)}</h1>
        {error ? <Problem error={error} onRetry={load} /> : null}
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
                <div className="sp-since-item" key={s.id}>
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
                </div>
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
            <h2 id="sp-records-h">Child Records</h2>
          </header>
          <div className="sp-records-body">
            <form
              className="sp-searchcard"
              onSubmit={(e) => {
                e.preventDefault();
                setSearch(draft);
              }}
            >
              <div className="sp-search-actions">
                <button
                  type="button"
                  className="sp-btn sp-btn-outline"
                  onClick={() => {
                    setDraft(EMPTY_SEARCH);
                    setSearch(EMPTY_SEARCH);
                  }}
                >
                  Clear
                </button>
                <button
                  type="submit"
                  className="sp-btn sp-btn-primary"
                  data-testid="sp-search"
                >
                  Search
                </button>
              </div>
              <Field
                label="Child Name"
                help="First or last name; part of a name is enough."
                shade
              >
                <input
                  value={draft.name}
                  onChange={(e) => set({ name: e.target.value })}
                />
              </Field>
              <Field label="PID">
                <input
                  value={draft.pid}
                  onChange={(e) => set({ pid: e.target.value })}
                />
              </Field>
              <Field label="Date of Birth" shade>
                <input
                  type="date"
                  value={draft.dob}
                  onChange={(e) => set({ dob: e.target.value })}
                />
              </Field>
              <Field label="Mother’s Name">
                <input
                  value={draft.mother}
                  onChange={(e) => set({ mother: e.target.value })}
                />
              </Field>
              <Field
                label="Phone Number"
                help="The mother's phone number; digits only is fine."
                shade
              >
                <input
                  value={draft.phone}
                  onChange={(e) => set({ phone: e.target.value })}
                />
              </Field>
              <Field label="County">
                <select
                  value={draft.county}
                  onChange={(e) => set({ county: e.target.value })}
                >
                  <option value="" />
                  {counties.map((c) => (
                    <option key={c}>{c}</option>
                  ))}
                </select>
              </Field>
              <Field label="Birth Facility" shade>
                <select
                  value={draft.facility}
                  onChange={(e) => set({ facility: e.target.value })}
                >
                  <option value="" />
                  {facilities.map((c) => (
                    <option key={c}>{c}</option>
                  ))}
                </select>
              </Field>
              <Field label="Open Follow-Up">
                <label className="sp-check">
                  <input
                    type="checkbox"
                    checked={draft.openOnly}
                    onChange={(e) => set({ openOnly: e.target.checked })}
                  />
                  Only children with an open follow-up
                </label>
              </Field>
            </form>
            <div className="sp-tablecard">
              <p className="sp-table-caption" data-testid="sp-registry-count">
                {isSearching(search)
                  ? `${rows.length} found`
                  : 'Recently updated'}{' '}
                · {(babies?.length ?? 0).toLocaleString('en-US')} children in
                the registry
              </p>
              <table className="sp-table" data-testid="sp-child-records">
                <colgroup>
                  <col style={{ width: 221 }} />
                  <col style={{ width: 98 }} />
                  <col style={{ width: 129 }} />
                  <col style={{ width: 72 }} />
                  <col style={{ width: 134 }} />
                  <col style={{ width: 96 }} />
                  <col style={{ width: 358 }} />
                  <col style={{ width: 224 }} />
                  <col />
                </colgroup>
                <thead>
                  <tr>
                    <th>Name</th>
                    <th>PID</th>
                    <th>Date of Birth</th>
                    <th>Sex</th>
                    <th>Mother</th>
                    <th>County</th>
                    <th>Birth Facility</th>
                    <th>Open Follow-Up</th>
                    <th>
                      Last Updated{' '}
                      <I.ChevronDown size={14} className="sp-sort" />
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((b) => (
                    <tr key={b.id}>
                      <td>
                        {b.name}
                        {b.twin ? (
                          <span className="sp-twin">{b.twin}</span>
                        ) : null}
                      </td>
                      <td className="sp-muted">{b.pid}</td>
                      <td>{usDate(b.dob)}</td>
                      <td>{sexLetter(b.sex)}</td>
                      <td>{b.mother}</td>
                      <td>{b.county}</td>
                      <td>{b.facility}</td>
                      <td>
                        <FollowupChip text={hasFollowup(b) ? b.followup : ''} />
                      </td>
                      <td>{usDate(b.lastUpdated)}</td>
                    </tr>
                  ))}
                  {babies && !rows.length ? (
                    <tr>
                      <td colSpan={9} className="sp-quiet">
                        No child matches this search.
                      </td>
                    </tr>
                  ) : null}
                </tbody>
              </table>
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

function Field({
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

// ---------------------------------------------------------------------------
// The monthly report
// ---------------------------------------------------------------------------

function StatusWord({ status }: { status: string }) {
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

function ScreenLine({ baby, screen }: { baby: Baby; screen: Screen }) {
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

const FINAL = (r: string) =>
  !!RESULT_LABEL[r] && r !== 'not_updated' && r !== 'no_change';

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
  const [client, setClient] = useState<Sprouts | null>(null);
  const [allBabies, setAllBabies] = useState<Baby[] | null>(null);
  const [report, setReport] = useState<FacilityReport | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [edits, setEdits] = useState<Edits>({});
  const [reportEdits, setReportEdits] = useState<ReportEdits>({});
  const [filter, setFilter] = useState<Filter>('needs');
  const [query, setQuery] = useState('');
  const [save, setSave] = useState<SaveState | null>(null);

  const apply = useCallback(
    (babyList: CaseList, reportList: CaseList) => {
      const row = reportList.cases.find((c) => c.case_id === config.caseId);
      if (!row)
        throw new ApiError(
          'This monthly report isn’t one the worker can see.',
          'NO_REPORT',
          404,
        );
      setAllBabies(babyList.cases.map(babyFromRow));
      setReport(reportFromRow(row));
    },
    [config.caseId],
  );

  const load = useCallback(async () => {
    setError(null);
    try {
      const { client: c, babies } = await connect(config);
      setClient(c);
      apply(babies, await c.cases(APP.reports, APP.updateReport));
    } catch (e) {
      setError(e);
    }
  }, [config, apply]);

  useEffect(() => {
    load();
  }, [load]);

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
  const opp = config.explicit && client ? client.opportunityId : null;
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
      const babyList = await client.cases(APP.babies, APP.updateScreens);
      apply(babyList, await client.cases(APP.reports, APP.updateReport));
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
      setSave({
        busy: false,
        step: 0,
        total,
        label: '',
        error: e instanceof Error ? e.message : String(e),
      });
    }
  }

  const rail: RailItem[] = [
    { key: 'home', label: 'Home', icon: I.Home, href: homeUrl(opp) },
    { key: 'report', label: 'Monthly summary report', icon: I.ReportDoc },
    { key: 'transfers', label: 'Transfers', icon: I.Transfer },
    { key: 'tasks', label: 'Tasks', icon: I.Clipboard },
    { key: 'settings', label: 'Settings', icon: I.Settings },
    { key: 'help', label: 'Help', icon: I.Headset },
  ];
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
          <a href={homeUrl(opp)}>Monthly Summary Report</a>
        </div>
        <div className="sp-report-pad">
          {error ? (
            <Problem error={error} onRetry={load} />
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
        <a href={homeUrl(opp)}>Monthly Summary Report</a>
        <I.ChevronRight size={14} />
        <span>{report.monthLabel}</span>
      </nav>
      <section className="sp-summary" data-testid="sp-summary">
        <div className="sp-sum-main">
          <h1>{report.monthLabel}</h1>
          <dl>
            <dt>Facility</dt>
            <dd>{report.facility}</dd>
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
                      {b.name}
                      <span
                        title={[
                          b.pid && `PID ${b.pid}`,
                          b.mother && `Mother: ${b.mother}`,
                        ]
                          .filter(Boolean)
                          .join(' · ')}
                      >
                        <I.Info size={17} />
                      </span>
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

function groupContacts(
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
  return config.page === 'report' ? (
    <Report config={config} />
  ) : (
    <Home config={config} />
  );
}
