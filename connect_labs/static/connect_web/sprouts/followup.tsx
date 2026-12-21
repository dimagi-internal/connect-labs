/**
 * A child's hearing Follow-Up (Braxton Perry's USS design, 2026-12-18): the parent consultant's
 * working screen for one `hearing_followup` case.
 *
 * Unlike the other Sprouts pages it never touches Formplayer. It reads the case, its baby and its
 * contact log from the worker's HQ restore (`direct/case`), binds its form to the app's own
 * submission contract (`direct/contract`, compiled on labs from the released XForm) and saves with
 * `direct/submit`, which checks the answers against that contract and POSTs the form to CommCare
 * HQ's receiver as the worker. See connect_web/direct.py and connect_labs/workspace_core/.
 */
import React, { useCallback, useEffect, useMemo, useState } from 'react';

import * as I from './icons';
import {
  ApiError,
  type SproutsConfig,
  childUrl,
  followupUrl,
  post,
  recordsUrl,
} from './client';
import { forget } from './data';
import { parseDate, usDate } from './model';
import {
  COORDINATOR,
  Crumbs,
  Loading,
  Problem,
  Shell,
  coordinatorRail,
  oppOf,
} from './shell';

// ---------------------------------------------------------------------------
// The direct API (connect_web/api.py Direct*View)
// ---------------------------------------------------------------------------

const API = '/connect-web/api/opportunities/';
const enc = (s: string) => encodeURIComponent(String(s || ''));
export const directUrl = (opp: string, route: string) =>
  `${API}${enc(opp)}/deliver/direct/${route}/`;

/** The app's forms this screen submits, by xmlns (the Sprouts app, Nova ids). */
export const FORMS = {
  logContact:
    'http://openrosa.org/formdesigner/80A5AFD5-80E2-48A3-B907-F23FA3D0AD1A',
  close:
    'http://openrosa.org/formdesigner/155A9BDF-98DC-4723-B64A-E406248A0A98',
};

export interface DirectCase {
  case_id: string;
  case_type: string;
  case_name: string;
  properties: Record<string, string>;
  index: Record<string, { case_id: string; case_type: string }>;
  closed: boolean;
}

export interface Family {
  case: DirectCase;
  parents: DirectCase[];
  children: DirectCase[];
}

type Hint = boolean | 'server' | { question: string; equals: string };

export interface ContractQuestion {
  id: string;
  type: 'select' | 'multiselect' | 'date' | 'int' | 'decimal' | 'text';
  label: string;
  required: Hint;
  relevant: Hint;
  constraint_message: string | null;
  options: { value: string; label: string }[] | null;
}

export interface Contract {
  xmlns: string;
  name: string;
  contract: string;
  eligible: boolean;
  unsupported: string[];
  questions: ContractQuestion[];
  case_operations: {
    path: string;
    operations: string[];
    case_type: string | null;
    updates: string[];
    conditional: boolean;
  }[];
  deliver_units: { id: string; name: string }[];
}

export interface SubmitResult {
  submitted: boolean;
  message: string;
  form_id?: string;
  errors?: Record<string, string>;
  case_transactions?: {
    case_id: string;
    create?: Record<string, string>;
    update: Record<string, string>;
    close: boolean;
  }[];
}

/** Whether a question is asked, from the contract's client hint ("server": shown; the server decides). */
export function isAsked(q: ContractQuestion, answers: Record<string, string>) {
  const r = q.relevant;
  if (r === false || r === 'server') return true; // no condition, or one the server decides
  if (r === true) return true;
  return (answers[r.question] || '') === r.equals;
}

export function isRequired(q: ContractQuestion) {
  return q.required === true || typeof q.required === 'object';
}

/** Only the answers a person can see: a hidden question's answer is never sent (the contract refuses it). */
export function visibleAnswers(
  contract: Contract,
  answers: Record<string, string>,
): Record<string, string> {
  const out: Record<string, string> = {};
  for (const q of contract.questions)
    if (isAsked(q, answers) && answers[q.id] !== undefined)
      out[q.id] = answers[q.id];
  return out;
}

// ---------------------------------------------------------------------------
// What the screen shows, from the cases
// ---------------------------------------------------------------------------

export const LABELS: Record<string, string> = {
  open: 'Open',
  awaiting_diagnosis: 'Awaiting diagnosis',
  in_ei: 'In early intervention',
  closed: 'Closed',
  call_back: 'Call back',
  send_letter: 'Send letter',
  book_evaluation: 'Book the evaluation',
  refer_ei: 'Refer to early intervention',
  none: 'No further action',
  parent_consultant: 'Parent consultant',
  audiologist: 'Audiologist',
  coordinator: 'EHDI coordinator',
  we_contacted: 'We contacted them',
  they_contacted: 'They contacted us',
  care_team_report: 'Report from the care team',
  parent: 'Parent',
  guardian: 'Guardian',
  pcp: 'Primary care provider',
  other: 'Other',
  phone: 'Phone',
  text: 'Text message',
  email: 'Email',
  in_person: 'In person',
  letter: 'Letter',
  yes: 'Yes',
  no: 'No',
};
const word = (v: string) => LABELS[v] || v || '—';

/** The screen's own wording for the app's questions (the design's labels; choices stay the app's). */
const SCREEN_LABELS: Record<string, string> = {
  contacted: 'Did you contact anyone?',
  direction: 'Direction',
  contact_with: 'Contact with',
  who: 'Who',
  contact_method: 'Contact method',
  contact_date: 'Date of contact',
  reached: 'Did you reach them?',
  note: 'Note',
  file_status: 'File status',
  next_action: 'Next action',
  due_date: 'Due date',
  next_owner: 'Who does this next?',
};
const CONTACT_FIELDS = [
  'contacted',
  'direction',
  'contact_with',
  'who',
  'contact_method',
  'contact_date',
  'reached',
  'note',
];
const NEXT_FIELDS = ['file_status', 'next_action', 'due_date', 'next_owner'];

export interface ScreenRow {
  date: string;
  screen: string;
  left: string;
  right: string;
  where: string;
}

export interface FamilyInfo {
  contacts: {
    name: string;
    relation: string;
    phone: string;
    primary?: boolean;
  }[];
  address: string;
  providers: { name: string; role: string; org?: string; phone?: string }[];
}

function json<T>(text: string | undefined, fallback: T): T {
  try {
    const v = JSON.parse(text || '');
    return v ?? fallback;
  } catch {
    return fallback;
  }
}

export function screensOf(fu: DirectCase): ScreenRow[] {
  const rows = json<ScreenRow[]>(fu.properties.screens_json, []);
  return Array.isArray(rows) ? rows : [];
}

export function familyOf(fu: DirectCase): FamilyInfo {
  const f = json<Partial<FamilyInfo>>(fu.properties.family_json, {});
  return {
    contacts: Array.isArray(f.contacts) ? f.contacts : [],
    address: typeof f.address === 'string' ? f.address : '',
    providers: Array.isArray(f.providers) ? f.providers : [],
  };
}

function addMonths(d: Date, n: number): Date {
  const out = new Date(d.getTime());
  out.setMonth(out.getMonth() + n);
  return out;
}

const iso = (d: Date) => d.toISOString().slice(0, 10);

/** The 1-3-6 goals from the date of birth: screen by 1 month, diagnosis by 3, early intervention by 6. */
export function oneThreeSix(
  dob: string,
  screens: ScreenRow[],
  fileStatus: string,
  today: Date,
) {
  const born = parseDate(dob);
  if (!born) return [];
  const screened = screens.length ? screens[screens.length - 1].date : '';
  const diagnosed = fileStatus === 'in_ei' || fileStatus === 'closed';
  const steps = [
    {
      key: 'screen',
      title: 'Screen by 1 month',
      due: addMonths(born, 1),
      done: screened,
    },
    {
      key: 'diagnosis',
      title: 'Diagnosis by 3 months',
      due: addMonths(born, 3),
      done: diagnosed ? 'done' : '',
    },
    {
      key: 'ei',
      title: 'Early intervention by 6 months',
      due: addMonths(born, 6),
      done: fileStatus === 'in_ei' ? 'enrolled' : '',
    },
  ];
  return steps.map((s) => ({
    ...s,
    dueText: usDate(iso(s.due)),
    state: s.done ? 'done' : s.due < today ? 'late' : 'open',
  }));
}

export function nextStepText(
  fu: DirectCase,
  today: Date,
): { text: string; late: boolean } {
  const p = fu.properties;
  const due = parseDate(p.due_date);
  const late = !!due && due < today && p.file_status !== 'closed';
  const action = word(p.next_action);
  const when = p.due_date ? `, due ${usDate(p.due_date).slice(0, 5)}` : '';
  return { text: `${action}${when}${late ? ' (late)' : ''}`, late };
}

export function historyOf(children: DirectCase[]) {
  return children
    .filter((c) => c.case_type === 'contact_log')
    .map((c) => ({ id: c.case_id, ...c.properties }))
    .sort((a: any, b: any) =>
      String(b.contact_date || '').localeCompare(String(a.contact_date || '')),
    );
}

// ---------------------------------------------------------------------------
// The page
// ---------------------------------------------------------------------------

const SECTIONS = [
  { key: 'results', label: 'Hearing Results' },
  { key: 'contact', label: 'Contact and Next Step' },
  { key: 'history', label: 'History' },
  { key: 'letters', label: 'Letters' },
  { key: 'text', label: 'Text Message' },
] as const;
type SectionKey = (typeof SECTIONS)[number]['key'];

type Tab = 'followup' | 'close';

interface Loaded {
  opp: string;
  family: Family;
  contract: Contract;
  closeContract: Contract;
}

async function load(config: SproutsConfig): Promise<Loaded> {
  let last: unknown = null;
  for (const c of config.candidates) {
    try {
      const family = await post<Family>(
        directUrl(c.id, 'case'),
        { case_id: config.caseId },
        config.csrfToken,
      );
      const [contract, closeContract] = await Promise.all([
        post<Contract>(
          directUrl(c.id, 'contract'),
          { form: FORMS.logContact },
          config.csrfToken,
        ),
        post<Contract>(
          directUrl(c.id, 'contract'),
          { form: FORMS.close },
          config.csrfToken,
        ),
      ]);
      return { opp: c.id, family, contract, closeContract };
    } catch (e) {
      last = e;
      if (
        e instanceof ApiError &&
        ['CASE_NOT_YOURS', 'FORM_UNKNOWN'].includes(e.code)
      )
        continue;
      throw e;
    }
  }
  throw (
    last || new Error('None of the worker’s opportunities has this follow-up.')
  );
}

export function FollowupPage({ config }: { config: SproutsConfig }) {
  const today = parseDate(config.today) || new Date();
  const opp = oppOf(config);
  const [data, setData] = useState<Loaded | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [tab, setTab] = useState<Tab>('followup');
  const [shown, setShown] = useState<SectionKey[]>(SECTIONS.map((s) => s.key));
  const [readAt, setReadAt] = useState<Date | null>(null);

  const reload = useCallback(async () => {
    setError(null);
    try {
      const d = await load(config);
      setData(d);
      setReadAt(new Date());
    } catch (e) {
      setError(e);
    }
  }, [config]);
  useEffect(() => {
    reload();
  }, [reload]);

  const fu = data?.family.case;
  const baby = data?.family.parents.find((p) => p.case_type === 'baby') || null;
  const name = fu?.properties.child_name || fu?.case_name || 'Follow-up';
  const crumbs = [
    { label: 'Child records', href: recordsUrl(opp) },
    ...(baby
      ? [{ label: baby.case_name, href: childUrl(baby.case_id, opp) }]
      : []),
    { label: 'Hearing follow-up' },
  ];

  return (
    <Shell
      user={COORDINATOR}
      rail={coordinatorRail(opp, null, null)}
      active="records"
    >
      <Crumbs items={crumbs} />
      {error ? (
        <div className="sp-report-pad">
          <Problem error={error} onRetry={reload} />
        </div>
      ) : null}
      {!data && !error ? (
        <div className="sp-report-pad">
          <Loading what="Reading the follow-up from CommCare HQ…" />
        </div>
      ) : null}
      {data && fu ? (
        <div className="sp-fu" data-testid="sp-followup">
          <Header fu={fu} baby={baby} today={today} name={name} />
          <div className="sp-fu-tabs" role="tablist">
            <button
              type="button"
              role="tab"
              aria-selected={tab === 'followup'}
              className={tab === 'followup' ? 'is-active' : ''}
              onClick={() => setTab('followup')}
            >
              Follow-Up
            </button>
            <a
              role="tab"
              href={baby ? childUrl(baby.case_id, opp) : '#'}
              className="sp-fu-tablink"
            >
              Child Record
            </a>
            <button
              type="button"
              role="tab"
              aria-selected={tab === 'close'}
              className={tab === 'close' ? 'is-active' : ''}
              onClick={() => setTab('close')}
              data-testid="sp-fu-close-tab"
            >
              Close Follow-Up
            </button>
          </div>
          <div className="sp-fu-body">
            <aside className="sp-fu-left">
              <h3>On screen</h3>
              <ul>
                {SECTIONS.filter((s) => shown.includes(s.key)).map((s) => (
                  <li key={s.key}>
                    <a href={`#fu-${s.key}`}>{s.label}</a>
                    <button
                      type="button"
                      aria-label={`Remove ${s.label}`}
                      title="Remove from this screen"
                      onClick={() => setShown(shown.filter((k) => k !== s.key))}
                    >
                      ×
                    </button>
                  </li>
                ))}
              </ul>
              {SECTIONS.filter((s) => !shown.includes(s.key)).map((s) => (
                <button
                  key={s.key}
                  type="button"
                  className="sp-fu-add"
                  onClick={() => setShown([...shown, s.key])}
                >
                  + Add: {s.label}
                </button>
              ))}
              <p className="sp-fu-add sp-faint">+ Add: Siblings</p>
              <p className="sp-fu-default">
                Default view: <b>Parent consultant</b>
              </p>
              <a className="sp-fu-back" href={recordsUrl(opp)}>
                ← Back to Hearing Follow-Up
              </a>
            </aside>
            <main className="sp-fu-centre">
              {tab === 'close' ? (
                <CloseForm loaded={data} today={today} onSaved={reload} />
              ) : (
                <>
                  {shown.includes('results') ? <Results fu={fu} /> : null}
                  {shown.includes('contact') ? (
                    <ContactForm loaded={data} today={today} onSaved={reload} />
                  ) : null}
                  {shown.includes('history') ? (
                    <History family={data.family} />
                  ) : null}
                  {shown.includes('letters') ? (
                    <section id="fu-letters" className="sp-fu-card">
                      <h2>Letters</h2>
                      <p className="sp-faint">
                        No letters on file for this follow-up.
                      </p>
                    </section>
                  ) : null}
                  {shown.includes('text') ? (
                    <section id="fu-text" className="sp-fu-card">
                      <h2>Text Message</h2>
                      <p className="sp-faint">
                        Texting isn’t connected in this demo; log a text you
                        sent as a contact above.
                      </p>
                    </section>
                  ) : null}
                </>
              )}
              <p className="sp-provenance" data-testid="sp-fu-provenance">
                <I.Info size={14} /> Read from CommCare HQ’s restore as the
                checked-out worker
                {readAt
                  ? ` at ${readAt.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}`
                  : ''}
                . Saved straight to HQ’s form receiver: no Formplayer. Checked
                against the form’s contract{' '}
                <code>{data.contract.contract}</code>.
              </p>
            </main>
            <aside className="sp-fu-right">
              <Timeline
                fu={fu}
                baby={baby}
                today={today}
                onBook={() => {
                  setTab('followup');
                  window.dispatchEvent(new CustomEvent('sp-fu-book'));
                  document
                    .getElementById('fu-contact')
                    ?.scrollIntoView({ behavior: 'smooth' });
                }}
              />
              <FamilyCard
                fu={fu}
                onEdit={() =>
                  baby && (window.location.href = childUrl(baby.case_id, opp))
                }
              />
            </aside>
          </div>
        </div>
      ) : null}
    </Shell>
  );
}

function Header({
  fu,
  baby,
  today,
  name,
}: {
  fu: DirectCase;
  baby: DirectCase | null;
  today: Date;
  name: string;
}) {
  const p = fu.properties;
  const b = baby?.properties || {};
  const fam = familyOf(fu);
  const primary = fam.contacts.find((c) => c.primary) || fam.contacts[0];
  const next = nextStepText(fu, today);
  const screens = screensOf(fu);
  const lastScreen = screens[screens.length - 1];
  return (
    <section className="sp-fu-head">
      <div className="sp-fu-id">
        <h1>{name}</h1>
        <p className="sp-child-sub">
          {[
            p.pid || b.pid ? `PID ${p.pid || b.pid}` : '',
            p.dob || b.dob ? `Born ${usDate(p.dob || b.dob)}` : '',
            p.county || b.county ? `${p.county || b.county} County` : '',
          ]
            .filter(Boolean)
            .join(' · ')}
        </p>
      </div>
      <div className="sp-fu-facts">
        <div>
          <span className="sp-eyebrow sp-eyebrow-sm">Family</span>
          <b>
            {primary
              ? `${primary.name} (${primary.relation})`
              : b.mother_name || '—'}
          </b>
          <span>{primary?.phone || b.mother_phone || ''}</span>
        </div>
        <div>
          <span className="sp-eyebrow sp-eyebrow-sm">Screen and Audiology</span>
          <b>
            {lastScreen
              ? `${lastScreen.screen}: L ${lastScreen.left}, R ${lastScreen.right}`
              : word(b.hearing_result)}
          </b>
          <span>
            {b.hearing_note ||
              (lastScreen
                ? `${usDate(lastScreen.date)}, ${lastScreen.where}`
                : '')}
          </span>
        </div>
        <div>
          <span className="sp-eyebrow sp-eyebrow-sm">This Follow-Up</span>
          <b data-testid="sp-fu-status">{word(p.file_status)}</b>
          <span className={next.late ? 'sp-late' : ''} data-testid="sp-fu-next">
            Next: {next.text}
          </span>
          <span>Assigned to {p.assigned_to || '—'}</span>
          <span data-testid="sp-fu-last">
            Last contact:{' '}
            {p.last_contact_date ? usDate(p.last_contact_date) : 'none yet'}
          </span>
        </div>
      </div>
    </section>
  );
}

function Results({ fu }: { fu: DirectCase }) {
  const rows = screensOf(fu);
  return (
    <section id="fu-results" className="sp-fu-card">
      <h2>Hearing Results</h2>
      {rows.length ? (
        <table className="sp-fu-table">
          <thead>
            <tr>
              <th>Date</th>
              <th>Screen</th>
              <th>Left</th>
              <th>Right</th>
              <th>Where</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r, i) => (
              <tr key={i}>
                <td>{usDate(r.date)}</td>
                <td>{r.screen}</td>
                <td className={r.left === 'refer' ? 'sp-late' : ''}>
                  {r.left === 'refer' ? 'Refer' : 'Pass'}
                </td>
                <td className={r.right === 'refer' ? 'sp-late' : ''}>
                  {r.right === 'refer' ? 'Refer' : 'Pass'}
                </td>
                <td>{r.where}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <p className="sp-faint">No hearing screens recorded.</p>
      )}
    </section>
  );
}

function Question({
  q,
  value,
  error,
  onChange,
  disabled,
}: {
  q: ContractQuestion;
  value: string;
  error?: string;
  onChange: (v: string) => void;
  disabled: boolean;
}) {
  const label = SCREEN_LABELS[q.id] || q.label;
  const id = `fu-q-${q.id}`;
  let input: React.ReactNode;
  if (q.type === 'select' && q.options && q.options.length <= 3) {
    input = (
      <div
        className="sp-fu-radios"
        role="radiogroup"
        aria-labelledby={`${id}-l`}
      >
        {q.options.map((o) => (
          <label key={o.value} className={value === o.value ? 'is-on' : ''}>
            <input
              type="radio"
              name={id}
              value={o.value}
              checked={value === o.value}
              disabled={disabled}
              onChange={() => onChange(o.value)}
              data-testid={`${id}-${o.value}`}
            />
            {o.label}
          </label>
        ))}
      </div>
    );
  } else if (q.type === 'select' && q.options) {
    input = (
      <select
        id={id}
        value={value}
        disabled={disabled}
        onChange={(e) => onChange(e.target.value)}
        data-testid={id}
      >
        <option value="">Choose…</option>
        {q.options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </select>
    );
  } else if (q.type === 'date') {
    input = (
      <input
        id={id}
        type="date"
        value={value}
        disabled={disabled}
        onChange={(e) => onChange(e.target.value)}
        data-testid={id}
      />
    );
  } else if (q.id === 'note' || q.id === 'close_note') {
    input = (
      <textarea
        id={id}
        rows={3}
        value={value}
        disabled={disabled}
        onChange={(e) => onChange(e.target.value)}
        data-testid={id}
      />
    );
  } else {
    input = (
      <input
        id={id}
        type="text"
        value={value}
        disabled={disabled}
        onChange={(e) => onChange(e.target.value)}
        data-testid={id}
      />
    );
  }
  return (
    <div className={`sp-fu-q${error ? ' has-error' : ''}`}>
      <label id={`${id}-l`} htmlFor={id}>
        {label}
        {isRequired(q) ? (
          <span className="sp-fu-req" aria-label="required">
            {' '}
            *
          </span>
        ) : null}
      </label>
      {input}
      {error ? (
        <p className="sp-fu-err" role="alert" data-testid={`${id}-error`}>
          {error}
        </p>
      ) : null}
    </div>
  );
}

function useDirectForm(
  loaded: Loaded,
  contract: Contract,
  initial: Record<string, string>,
  onSaved: () => Promise<void>,
) {
  const [answers, setAnswers] = useState<Record<string, string>>(initial);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [state, setState] = useState<{
    busy?: boolean;
    done?: SubmitResult;
    error?: string;
  }>({});
  const byId = useMemo(
    () => Object.fromEntries(contract.questions.map((q) => [q.id, q])),
    [contract],
  );

  async function submit(config: { csrfToken: string }) {
    setState({ busy: true });
    setErrors({});
    try {
      const r = await post<SubmitResult>(
        directUrl(loaded.opp, 'submit'),
        {
          form: contract.xmlns,
          case_id: loaded.family.case.case_id,
          answers: visibleAnswers(contract, answers),
          contract: contract.contract,
          tz_offset_minutes: -new Date().getTimezoneOffset(),
        },
        config.csrfToken,
      );
      if (!r.submitted) {
        setErrors(r.errors || {});
        setState({ error: r.message });
        return;
      }
      setState({ busy: true, done: r });
      forget(); // the other pages' kept case lists predate this save
      await onSaved();
      setState({ done: r });
    } catch (e) {
      setState({ error: e instanceof Error ? e.message : String(e) });
    }
  }
  // A saved form stays saved until an answer changes: the same answers again would be a
  // second, identical form in CommCare.
  const editAnswers: typeof setAnswers = (next) => {
    setAnswers(next);
    setState((s) => (s.done && !s.busy ? {} : s));
  };
  return { answers, setAnswers: editAnswers, errors, state, byId, submit };
}

/** What a save did, by case: a new case's guard block (an update on the same id) isn't a second case. */
export function savedSummary(
  tx: NonNullable<SubmitResult['case_transactions']>,
): string {
  const created = new Map<string, string>();
  for (const t of tx)
    if (t.create) created.set(t.case_id, t.create.case_type || 'case');
  const updated = new Set(
    tx
      .filter(
        (t) =>
          !created.has(t.case_id) && !t.close && Object.keys(t.update).length,
      )
      .map((t) => t.case_id),
  );
  const closed = new Set(tx.filter((t) => t.close).map((t) => t.case_id));
  const n = (k: number, one: string, many: string) =>
    `${k} ${k === 1 ? one : many}`;
  return [
    updated.size ? n(updated.size, 'case updated', 'cases updated') : '',
    created.size
      ? `${created.size} new ${[...new Set(created.values())].join(', ')}`
      : '',
    closed.size ? n(closed.size, 'case closed', 'cases closed') : '',
  ]
    .filter(Boolean)
    .join(' · ');
}

function Saved({ r }: { r: SubmitResult }) {
  const summary = savedSummary(r.case_transactions || []);
  return (
    <div className="sp-fu-saved" role="status" data-testid="sp-fu-saved">
      <I.CheckCircle size={18} />
      <div>
        <b>
          Saved to CommCare HQ, straight to its form receiver (no Formplayer),
          and read back.
        </b>
        <span>
          Form {r.form_id?.slice(0, 8)}… · {summary} · Connect counts it as a
          delivery within a minute or so.
        </span>
      </div>
    </div>
  );
}

function ContactForm({
  loaded,
  today,
  onSaved,
}: {
  loaded: Loaded;
  today: Date;
  onSaved: () => Promise<void>;
}) {
  const p = loaded.family.case.properties;
  const initial = {
    file_status: p.file_status || '',
    next_action: p.next_action || '',
    due_date: p.due_date || '',
    next_owner: p.next_owner || '',
  };
  const f = useDirectForm(loaded, loaded.contract, initial, onSaved);
  useEffect(() => {
    const book = () =>
      f.setAnswers((a) => ({
        ...a,
        next_action: 'book_evaluation',
        next_owner: 'audiologist',
      }));
    window.addEventListener('sp-fu-book', book);
    return () => window.removeEventListener('sp-fu-book', book);
  }, []);
  if (!loaded.contract.eligible)
    return (
      <Problem
        error={
          new Error(
            `This form can’t be saved directly: ${loaded.contract.unsupported.join('; ')}`,
          )
        }
      />
    );
  const set = (id: string) => (v: string) =>
    f.setAnswers({ ...f.answers, [id]: v });
  const render = (ids: string[]) =>
    ids
      .map((id) => f.byId[id])
      .filter((q) => q && isAsked(q, f.answers))
      .map((q) => (
        <Question
          key={q.id}
          q={q}
          value={f.answers[q.id] || ''}
          error={f.errors[q.id]}
          onChange={set(q.id)}
          disabled={!!f.state.busy}
        />
      ));
  return (
    <section id="fu-contact" className="sp-fu-card" data-testid="sp-fu-contact">
      <h2>Contact and Next Step</h2>
      <div className="sp-fu-grid">{render(CONTACT_FIELDS)}</div>
      <h3 className="sp-fu-sub">Next Step</h3>
      <div className="sp-fu-grid">{render(NEXT_FIELDS)}</div>
      {f.state.error ? <Problem error={new Error(f.state.error)} /> : null}
      {f.state.done ? <Saved r={f.state.done} /> : null}
      <div className="sp-fu-actions">
        <button
          type="button"
          className="sp-btn sp-btn-primary"
          disabled={!!f.state.busy || !!f.state.done}
          onClick={() => f.submit({ csrfToken: csrf() })}
          data-testid="sp-fu-save"
        >
          {f.state.busy ? 'Saving to CommCare…' : 'Save contact'}
        </button>
      </div>
    </section>
  );
}

function CloseForm({
  loaded,
  today,
  onSaved,
}: {
  loaded: Loaded;
  today: Date;
  onSaved: () => Promise<void>;
}) {
  const f = useDirectForm(
    loaded,
    loaded.closeContract,
    { close_date: iso(today) },
    onSaved,
  );
  const set = (id: string) => (v: string) =>
    f.setAnswers({ ...f.answers, [id]: v });
  return (
    <section className="sp-fu-card" data-testid="sp-fu-closeform">
      <h2>Close Follow-Up</h2>
      <p className="sp-faint">
        Closing removes this follow-up from the worklists. The child’s record
        stays.
      </p>
      <div className="sp-fu-grid">
        {loaded.closeContract.questions.map((q) => (
          <Question
            key={q.id}
            q={q}
            value={f.answers[q.id] || ''}
            error={f.errors[q.id]}
            onChange={set(q.id)}
            disabled={!!f.state.busy}
          />
        ))}
      </div>
      {f.state.error ? <Problem error={new Error(f.state.error)} /> : null}
      {f.state.done ? <Saved r={f.state.done} /> : null}
      <div className="sp-fu-actions">
        <button
          type="button"
          className="sp-btn sp-btn-primary"
          disabled={!!f.state.busy || !!f.state.done}
          onClick={() => f.submit({ csrfToken: csrf() })}
          data-testid="sp-fu-close-save"
        >
          {f.state.busy ? 'Closing…' : 'Close follow-up'}
        </button>
      </div>
    </section>
  );
}

function csrf(): string {
  const el = document.getElementById('sp-config');
  try {
    return JSON.parse(el?.textContent || '{}').csrfToken || '';
  } catch {
    return '';
  }
}

function History({ family }: { family: Family }) {
  const rows = historyOf(family.children);
  return (
    <section id="fu-history" className="sp-fu-card" data-testid="sp-fu-history">
      <h2>History</h2>
      {rows.length ? (
        <ul className="sp-fu-hist">
          {rows.map((h: any) => (
            <li key={h.id}>
              <span className="sp-fu-hist-date">{usDate(h.contact_date)}</span>
              <div>
                <b>
                  {word(h.contact_method)} · {word(h.direction)} ·{' '}
                  {h.who || word(h.contact_with)}
                </b>
                <span>
                  {h.reached === 'yes' ? 'Reached' : 'Not reached'}
                  {h.note ? ` — ${h.note}` : ''}
                </span>
              </div>
            </li>
          ))}
        </ul>
      ) : (
        <p className="sp-faint">No contacts logged yet.</p>
      )}
    </section>
  );
}

function Timeline({
  fu,
  baby,
  today,
  onBook,
}: {
  fu: DirectCase;
  baby: DirectCase | null;
  today: Date;
  onBook: () => void;
}) {
  const steps = oneThreeSix(
    fu.properties.dob || baby?.properties.dob || '',
    screensOf(fu),
    fu.properties.file_status,
    today,
  );
  return (
    <section className="sp-fu-card sp-fu-136" data-testid="sp-fu-136">
      <h2>1-3-6</h2>
      <ol>
        {steps.map((s) => (
          <li key={s.key} className={`is-${s.state}`}>
            <span className="sp-fu-dot" aria-hidden="true" />
            <div>
              <b>{s.title}</b>
              <span>
                Due {s.dueText}
                {s.state === 'done'
                  ? ' · done'
                  : s.state === 'late'
                    ? ' · late'
                    : ''}
              </span>
              {s.key === 'diagnosis' && s.state !== 'done' ? (
                <button
                  type="button"
                  className="sp-linkbtn"
                  onClick={onBook}
                  data-testid="sp-fu-book"
                >
                  Book the evaluation
                </button>
              ) : null}
            </div>
          </li>
        ))}
      </ol>
    </section>
  );
}

function FamilyCard({ fu, onEdit }: { fu: DirectCase; onEdit: () => void }) {
  const fam = familyOf(fu);
  return (
    <section className="sp-fu-card" data-testid="sp-fu-family">
      <h2>Family and care</h2>
      <h3 className="sp-fu-sub">
        Contacts{' '}
        <button type="button" className="sp-linkbtn" onClick={onEdit}>
          Edit
        </button>
      </h3>
      <ul className="sp-fu-people">
        {fam.contacts.map((c) => (
          <li key={c.name}>
            {c.primary ? (
              <span className="sp-fu-star" title="Primary contact">
                ★
              </span>
            ) : (
              <span className="sp-fu-star is-off">☆</span>
            )}
            <b>{c.name}</b> {c.relation} · {c.phone}
          </li>
        ))}
      </ul>
      <h3 className="sp-fu-sub">
        Home address{' '}
        <button type="button" className="sp-linkbtn" onClick={onEdit}>
          Edit
        </button>
      </h3>
      <p>{fam.address || '—'}</p>
      <h3 className="sp-fu-sub">
        Providers{' '}
        <button type="button" className="sp-linkbtn" onClick={onEdit}>
          Edit
        </button>
      </h3>
      <ul className="sp-fu-people">
        {fam.providers.map((pr) => (
          <li key={pr.name}>
            <b>{pr.name}</b> {pr.role}
            {pr.org ? `, ${pr.org}` : ''}
            {pr.phone ? ` · ${pr.phone}` : ''}
          </li>
        ))}
      </ul>
    </section>
  );
}

/**
 * On a child's record: a link to the child's open hearing follow-up, if there is one (read from
 * the worker's restore through `direct/cases`; nothing shows while it reads or if there's none).
 */
export function FollowupLink({
  config,
  babyId,
}: {
  config: SproutsConfig;
  babyId: string;
}) {
  const [href, setHref] = useState('');
  useEffect(() => {
    let live = true;
    (async () => {
      for (const c of config.candidates) {
        try {
          const r = await post<{ cases: DirectCase[] }>(
            directUrl(c.id, 'cases'),
            { case_types: ['hearing_followup'] },
            config.csrfToken,
          );
          const fu = r.cases.find((x) => x.index.parent?.case_id === babyId);
          if (fu && live) setHref(followupUrl(fu.case_id, oppOf(config)));
          if (fu) return;
        } catch {
          // another candidate, or none: the link simply doesn't show
        }
      }
    })();
    return () => {
      live = false;
    };
  }, [config, babyId]);
  if (!href) return null;
  return (
    <a
      className="sp-btn sp-btn-outline sp-fu-open"
      href={href}
      data-testid="sp-fu-open"
    >
      <I.Ear size={16} /> Hearing follow-up
    </a>
  );
}
