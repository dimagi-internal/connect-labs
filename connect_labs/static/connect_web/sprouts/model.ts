/**
 * Sprouts: what the two screens show, computed from CommCare cases (pure; model.test.js).
 *
 * The cases come from labs' headless API (connect_web/headless.py) as rows keyed by the case
 * list's column headers, which the Sprouts app sets to the case property ids (the contract:
 * `baby` and `facility_month` cases). Everything the coordinator home and the monthly report show
 * is derived here; the pages only lay it out.
 */

export type Row = { case_id: string } & Record<
  string,
  string | number | null | undefined
>;

export const SCREENS = ['heel', 'pulse', 'hearing'] as const;
export type Screen = (typeof SCREENS)[number];

export const SCREEN_NAMES: Record<Screen, string> = {
  heel: 'Heel Stick',
  pulse: 'Pulse Oximetry',
  hearing: 'Hearing',
};

/** A screen's result, as the app stores it, and as the dropdown says it. */
export const RESULTS: [string, string][] = [
  ['not_updated', 'Not updated yet'],
  ['no_change', 'No change'],
  ['passed', 'Screened, passed'],
  ['refer', 'Screened, refer'],
  ['refused', 'Parents refused'],
  ['transferred_out', 'Transferred out'],
  ['missed', 'Missed, needs outpatient screen'],
];
export const RESULT_LABEL: Record<string, string> = Object.fromEntries(RESULTS);
/** Results that close a screen for the month. */
export const FINAL_RESULTS = new Set([
  'passed',
  'refer',
  'refused',
  'transferred_out',
  'missed',
]);
/** Results that count the baby as screened here. */
export const SCREENED_RESULTS = new Set(['passed', 'refer']);

export interface ScreenState {
  status: string; // open | none | complete
  note: string;
  result: string;
}

export interface Baby {
  id: string;
  name: string;
  dob: string;
  sex: string;
  mrn: string;
  pid: string;
  mother: string;
  phone: string;
  county: string;
  facility: string;
  nicu: boolean;
  twin: string;
  transfer: string;
  followup: string;
  recentEvent: string;
  recentEventAt: string;
  lastUpdated: string;
  screens: Record<Screen, ScreenState>;
}

const str = (v: unknown): string =>
  (v === null || v === undefined ? '' : String(v)).trim();

export function babyFromRow(row: Row): Baby {
  const s = (screen: Screen): ScreenState => {
    const status = str(row[`${screen}_status`]).toLowerCase() || 'none';
    // No result yet: an open screen is "not updated yet"; anything else has had "no change".
    const result =
      str(row[`${screen}_result`]).toLowerCase() ||
      (status === 'open' ? 'not_updated' : 'no_change');
    return { status, note: str(row[`${screen}_note`]), result };
  };
  return {
    id: str(row.case_id),
    name: str(row.child_name) || str(row.name) || str(row.case_name),
    dob: str(row.dob),
    sex: str(row.sex).toLowerCase(),
    mrn: str(row.mrn),
    pid: str(row.pid),
    mother: str(row.mother_name),
    phone: str(row.mother_phone),
    county: str(row.county),
    facility: str(row.birth_facility),
    nicu: str(row.nicu).toLowerCase() === 'yes',
    twin: str(row.twin_label),
    transfer: str(row.transfer_note),
    followup: str(row.followup),
    recentEvent: str(row.recent_event),
    recentEventAt: str(row.recent_event_at),
    lastUpdated: str(row.last_updated),
    screens: { heel: s('heel'), pulse: s('pulse'), hearing: s('hearing') },
  };
}

// ---------------------------------------------------------------------------
// Dates
// ---------------------------------------------------------------------------

/** `YYYY-MM-DD` (or anything `Date` reads) → a local calendar date, or null. */
export function parseDate(value: string): Date | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(value || '');
  if (m) return new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
  const us = /^(\d{1,2})\/(\d{1,2})\/(\d{4})$/.exec(value || '');
  if (us) return new Date(Number(us[3]), Number(us[1]) - 1, Number(us[2]));
  return null;
}

const pad = (n: number) => String(n).padStart(2, '0');

/** `11/20/2026`; anything unreadable as it came. */
export function usDate(value: string): string {
  const d = parseDate(value);
  return d
    ? `${pad(d.getMonth() + 1)}/${pad(d.getDate())}/${d.getFullYear()}`
    : value;
}

export function isoDate(d: Date): string {
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

/** `12/03` */
export function monthDay(d: Date): string {
  return `${pad(d.getMonth() + 1)}/${pad(d.getDate())}`;
}

const WEEKDAYS = [
  'Sunday',
  'Monday',
  'Tuesday',
  'Wednesday',
  'Thursday',
  'Friday',
  'Saturday',
];
const MONTHS = [
  'January',
  'February',
  'March',
  'April',
  'May',
  'June',
  'July',
  'August',
  'September',
  'October',
  'November',
  'December',
];

/** `Wednesday, December 2` */
export function longDay(d: Date): string {
  return `${WEEKDAYS[d.getDay()]}, ${MONTHS[d.getMonth()]} ${d.getDate()}`;
}

/** Whole days from `due` to `today` (positive = late). */
export function daysLate(due: string, today: Date): number | null {
  const d = parseDate(due);
  if (!d) return null;
  const t = new Date(today.getFullYear(), today.getMonth(), today.getDate());
  return Math.round((t.getTime() - d.getTime()) / 86_400_000);
}

/** The month a report covers, from its label: `October 2026` → `October`. */
export function monthName(label: string): string {
  return (label || '').split(' ')[0] || label;
}

// ---------------------------------------------------------------------------
// The coordinator home
// ---------------------------------------------------------------------------

export type Tone = 'red' | 'yellow' | 'blue' | 'teal';

export interface Chip {
  text: string;
  tone: Tone;
}

/** `Hearing: Diagnosis to record` → `{area: 'Hearing', detail: 'Diagnosis to record'}`. */
export function splitFollowup(text: string): { area: string; detail: string } {
  const i = (text || '').indexOf(':');
  if (i < 0) return { area: '', detail: (text || '').trim() };
  return { area: text.slice(0, i).trim(), detail: text.slice(i + 1).trim() };
}

export function hasFollowup(b: Baby): boolean {
  return !!b.followup && b.followup.toLowerCase() !== 'none';
}

function toneOf(detail: string): Tone {
  const d = detail.toLowerCase();
  if (/record|late|overdue|due|abnormal|missing|refer/.test(d)) return 'red';
  if (/pending|unassigned|away|waiting|process|open/.test(d)) return 'yellow';
  return 'blue';
}

function countChips(
  items: string[],
  wording: (detail: string, n: number) => string,
): Chip[] {
  const counts = new Map<string, number>();
  for (const item of items) counts.set(item, (counts.get(item) || 0) + 1);
  const chips = [...counts.entries()].map(([detail, n]) => ({
    text: `${n} ${wording(detail, n)}`,
    tone: toneOf(detail),
  }));
  const order: Record<Tone, number> = { red: 0, yellow: 1, blue: 2, teal: 3 };
  return chips.sort((a, b) => order[a.tone] - order[b.tone]);
}

export interface GlanceItem {
  key: string;
  title: string;
  icon: string;
  count: number;
  chips: Chip[];
  href?: string;
}

export interface FacilityReport {
  id: string;
  facility: string;
  monthLabel: string;
  due: string;
  status: string;
  liveBirths: number;
  reporter: string;
  reporterRole: string;
  screens: Record<
    Screen,
    {
      status: string;
      screened: number;
      home: string;
      walkin: string;
      complete: boolean;
      completedNote: string;
    }
  >;
  contacts: Contact[];
  history: HistoryEntry[];
  raw: Row;
}

export interface Contact {
  group: string;
  name: string;
  role: string;
  you?: boolean;
  extra?: string;
}

export interface HistoryEntry {
  icon: string;
  who: string;
  date: string;
  text: string;
}

export function jsonList<T>(value: unknown): T[] {
  if (Array.isArray(value)) return value as T[];
  try {
    const parsed = JSON.parse(str(value) || '[]');
    return Array.isArray(parsed) ? (parsed as T[]) : [];
  } catch {
    return [];
  }
}

const num = (v: unknown): number => {
  const n = Number(str(v).replace(/,/g, ''));
  return Number.isFinite(n) ? n : 0;
};

export function reportFromRow(row: Row): FacilityReport {
  const s = (screen: Screen) => ({
    status: str(row[`${screen}_status`]).toLowerCase() || 'open',
    screened: num(row[`${screen}_screened`]),
    home: str(row[`${screen}_home`]),
    walkin: str(row[`${screen}_walkin`]),
    complete:
      str(row[`${screen}_complete`]).toLowerCase() === 'yes' ||
      str(row[`${screen}_status`]).toLowerCase() === 'complete',
    completedNote: str(row[`${screen}_completed_note`]),
  });
  const facility = str(row.facility);
  return {
    id: str(row.case_id),
    facility: facility.includes(' — ') ? facility.split(' — ')[0] : facility,
    monthLabel: str(row.month_label),
    due: str(row.due_date),
    status: str(row.report_status).toLowerCase() || 'open',
    liveBirths: num(row.live_births),
    reporter: str(row.reporter),
    reporterRole: str(row.reporter_role),
    screens: { heel: s('heel'), pulse: s('pulse'), hearing: s('hearing') },
    contacts: jsonList<Contact>(row.contacts_json),
    history: jsonList<HistoryEntry>(row.history_json),
    raw: row,
  };
}

export function glance(
  babies: Baby[],
  reports: FacilityReport[],
  today: Date,
  reportUrl: (id: string) => string,
): GlanceItem[] {
  const hearing = babies.filter(
    (b) => splitFollowup(b.followup).area.toLowerCase() === 'hearing',
  );
  const early = babies.filter((b) =>
    /early intervention|toolkit/i.test(b.followup),
  );
  const guides = babies.filter((b) => /^gbys/i.test(b.followup));
  const open = babies.filter((b) =>
    SCREENS.some((s) => b.screens[s].status === 'open'),
  );
  const openReports = reports.filter((r) => r.status !== 'complete');
  return [
    {
      key: 'hearing',
      title: 'Hearing Follow-Up',
      icon: 'ear',
      count: hearing.length,
      chips: countChips(
        // Early intervention and its toolkit have their own row.
        hearing
          .map((b) => splitFollowup(b.followup).detail)
          .filter((d) => !/early intervention|toolkit/i.test(d)),
        (d) => d.charAt(0).toLowerCase() + d.slice(1),
      ),
    },
    {
      key: 'assignments',
      title: 'Assignments',
      icon: 'clipboard',
      count: open.length,
      chips: countChips(
        open.flatMap((b) =>
          SCREENS.filter((s) => b.screens[s].status === 'open').map((s) => s),
        ),
        (s, n) =>
          `${SCREEN_NAMES[s as Screen].toLowerCase()} ${n === 1 ? 'screen' : 'screens'} open`,
      ).map((c) => ({ ...c, tone: 'yellow' as Tone })),
    },
    {
      key: 'facility',
      title: 'Facility Reporting',
      icon: 'chart',
      count: openReports.length,
      href: openReports.length ? reportUrl(openReports[0].id) : undefined,
      chips: openReports.map((r) => {
        const late = daysLate(r.due, today);
        const name = r.facility.split(' ')[0];
        return late !== null && late > 0
          ? {
              text: `${name} ${monthName(r.monthLabel)} report ${late} ${late === 1 ? 'day' : 'days'} late`,
              tone: 'red' as Tone,
            }
          : {
              text: `${name} ${monthName(r.monthLabel)} report open`,
              tone: 'yellow' as Tone,
            };
      }),
    },
    {
      key: 'early',
      title: 'Early Intervention',
      icon: 'link',
      count: early.length,
      chips: countChips(
        early.map((b) =>
          /toolkit/i.test(b.followup)
            ? 'toolkit overdue'
            : 'in early intervention',
        ),
        (d) => d,
      ),
    },
    {
      key: 'guides',
      title: 'Parent Guides',
      icon: 'family',
      count: guides.length,
      chips: guides.length
        ? [
            {
              text: `${guides.length} ${guides.length === 1 ? 'family' : 'families'} with a guide`,
              tone: 'yellow',
            },
          ]
        : [],
    },
  ];
}

/** `12/01, 3:40 PM` → a sortable number (month, day, minutes); unknown → -1. */
export function eventOrder(at: string): number {
  const m = /(\d{1,2})\/(\d{1,2})(?:\D+(\d{1,2}):(\d{2})\s*([AP]M)?)?/i.exec(
    at || '',
  );
  if (!m) return -1;
  let hours = Number(m[3] || 0);
  if (m[5] && /pm/i.test(m[5]) && hours < 12) hours += 12;
  if (m[5] && /am/i.test(m[5]) && hours === 12) hours = 0;
  return (
    (Number(m[1]) * 31 + Number(m[2])) * 1440 + hours * 60 + Number(m[4] || 0)
  );
}

export interface SinceItem {
  id: string;
  name: string;
  at: string;
  text: string;
  icon: 'arrow' | 'clock';
}

export function sinceYesterday(babies: Baby[]): SinceItem[] {
  return babies
    .filter((b) => b.recentEvent)
    .sort(
      (a, b) =>
        eventOrder(b.recentEventAt) - eventOrder(a.recentEventAt) ||
        b.lastUpdated.localeCompare(a.lastUpdated),
    )
    .map((b) => ({
      id: b.id,
      name: b.name,
      at: b.recentEventAt,
      text: b.recentEvent,
      icon: /\bdue\b|overdue|late|has not/i.test(b.recentEvent)
        ? 'clock'
        : 'arrow',
    }));
}

export interface Search {
  name: string;
  pid: string;
  dob: string;
  mother: string;
  phone: string;
  county: string;
  facility: string;
  openOnly: boolean;
}

export const EMPTY_SEARCH: Search = {
  name: '',
  pid: '',
  dob: '',
  mother: '',
  phone: '',
  county: '',
  facility: '',
  openOnly: false,
};

const has = (hay: string, needle: string) =>
  hay.toLowerCase().includes(needle.trim().toLowerCase());
const digits = (s: string) => s.replace(/\D/g, '');

export function isSearching(s: Search): boolean {
  return Object.entries(s).some(([, v]) =>
    typeof v === 'boolean' ? v : !!String(v).trim(),
  );
}

export function matches(b: Baby, s: Search): boolean {
  if (s.name && !has(b.name, s.name)) return false;
  if (s.pid && !digits(b.pid).includes(digits(s.pid))) return false;
  if (s.dob && b.dob.slice(0, 10) !== s.dob) return false;
  if (s.mother && !has(b.mother, s.mother)) return false;
  if (s.phone && !digits(b.phone).includes(digits(s.phone))) return false;
  if (s.county && b.county !== s.county) return false;
  if (s.facility && b.facility !== s.facility) return false;
  if (s.openOnly && !hasFollowup(b)) return false;
  return true;
}

/** The Child Records table: newest update first; without a search, the ten most recent. */
export function childRecords(
  babies: Baby[],
  search: Search,
  limit = 10,
): Baby[] {
  const sorted = [...babies].sort(
    (a, b) =>
      b.lastUpdated.localeCompare(a.lastUpdated) ||
      a.name.localeCompare(b.name),
  );
  return isSearching(search)
    ? sorted.filter((b) => matches(b, search))
    : sorted.slice(0, limit);
}

export function distinct(values: string[]): string[] {
  return [...new Set(values.filter(Boolean))].sort((a, b) =>
    a.localeCompare(b),
  );
}

// ---------------------------------------------------------------------------
// The monthly report
// ---------------------------------------------------------------------------

const facilityKey = (name: string) =>
  name
    .toLowerCase()
    .replace(/[^a-z0-9 ]/g, ' ')
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .join(' ');

/** The babies born at the report's facility (matched on its first two words: "Parkview Regional"). */
export function babiesAt(babies: Baby[], facility: string): Baby[] {
  const key = facilityKey(facility);
  const waiting = (b: Baby) => SCREENS.filter((s) => waitingOn(b, s)).length;
  // The babies waiting on the most screens first, then by name.
  return babies
    .filter((b) => key && facilityKey(b.facility) === key)
    .sort((a, b) => waiting(b) - waiting(a) || a.name.localeCompare(b.name));
}

/** The result a baby's screen has now: the unsaved choice, else the case's. */
export type Edits = Record<string, Partial<Record<Screen, string>>>;

export function resultOf(b: Baby, s: Screen, edits: Edits): string {
  return edits[b.id]?.[s] ?? b.screens[s].result;
}

export function changed(b: Baby, edits: Edits): Screen[] {
  return SCREENS.filter(
    (s) =>
      edits[b.id]?.[s] !== undefined && edits[b.id][s] !== b.screens[s].result,
  );
}

/** Waiting on a screen: it is open for the baby and has no result this month (as saved). */
export function waitingOn(b: Baby, s: Screen): boolean {
  return (
    b.screens[s].status === 'open' && !FINAL_RESULTS.has(b.screens[s].result)
  );
}

export const FILTERS = [
  ['needs', 'Needs an update'],
  ['heel', 'Waiting on heel stick'],
  ['hearing', 'Waiting on hearing'],
  ['unsaved', 'Not saved'],
  ['all', 'All'],
] as const;
export type Filter = (typeof FILTERS)[number][0];

export function inFilter(b: Baby, f: Filter, edits: Edits): boolean {
  switch (f) {
    case 'needs':
      return SCREENS.some((s) => waitingOn(b, s));
    case 'heel':
      return waitingOn(b, 'heel');
    case 'hearing':
      return waitingOn(b, 'hearing');
    case 'unsaved':
      return changed(b, edits).length > 0;
    default:
      return true;
  }
}

export function filterCounts(
  babies: Baby[],
  edits: Edits,
): Record<Filter, number> {
  const out = {} as Record<Filter, number>;
  for (const [f] of FILTERS)
    out[f] = babies.filter((b) => inFilter(b, f, edits)).length;
  return out;
}

export function findBaby(b: Baby, query: string): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  return (
    b.name.toLowerCase().includes(q) || b.mrn.includes(q) || b.pid.includes(q)
  );
}

export interface ReportEdits {
  heel_home?: string;
  heel_walkin?: string;
  hearing_home?: string;
  hearing_walkin?: string;
  heel_complete?: boolean;
  hearing_complete?: boolean;
}

export function reportChanged(r: FacilityReport, e: ReportEdits): string[] {
  const out: string[] = [];
  for (const s of ['heel', 'hearing'] as const) {
    for (const f of ['home', 'walkin'] as const) {
      const key = `${s}_${f}` as keyof ReportEdits;
      if (e[key] !== undefined && String(e[key]) !== r.screens[s][f])
        out.push(key);
    }
    const ck = `${s}_complete` as keyof ReportEdits;
    if (e[ck] !== undefined && e[ck] !== r.screens[s].complete) out.push(ck);
  }
  return out;
}

export interface BabyUpdate {
  caseId: string;
  name: string;
  answers: Record<string, string>;
  summary: string[];
}

export interface SavePlan {
  babies: BabyUpdate[];
  report: Record<string, string | number>;
  historyText: string;
}

/**
 * What "Save report" submits: one "Update screens" per changed baby (the changed results; a final
 * result closes the screen) and one "Update monthly report" (counts moved by the babies screened
 * here, the typed counts, completion, and a "Report updated" entry at the top of its history).
 */
export function planSave(
  report: FacilityReport,
  babies: Baby[],
  edits: Edits,
  reportEdits: ReportEdits,
  today: Date,
): SavePlan {
  const updates: BabyUpdate[] = [];
  const screenedMore: Record<Screen, number> = {
    heel: 0,
    pulse: 0,
    hearing: 0,
  };
  for (const b of babies) {
    const screens = changed(b, edits);
    if (!screens.length) continue;
    const answers: Record<string, string> = {
      last_updated: isoDate(today),
      report_month: report.monthLabel,
    };
    const summary: string[] = [];
    for (const s of screens) {
      const result = edits[b.id][s] as string;
      answers[`${s}_result`] = result;
      if (FINAL_RESULTS.has(result) && b.screens[s].status === 'open') {
        // A final result closes an open screen; a screen with nothing open stays as it is.
        answers[`${s}_status`] = 'complete';
        if (s !== 'pulse') answers[`${s}_note`] = '';
        if (waitingOn(b, s) && SCREENED_RESULTS.has(result))
          screenedMore[s] += 1;
      }
      summary.push(
        `${SCREEN_NAMES[s].toLowerCase()} ${(RESULT_LABEL[result] || result).toLowerCase()}`,
      );
    }
    updates.push({ caseId: b.id, name: b.name, answers, summary });
  }
  const out: Record<string, string | number> = {};
  const notes: string[] = updates.map(
    (u) => `${u.name}: ${u.summary.join(', ')}`,
  );
  for (const s of SCREENS) {
    if (screenedMore[s])
      out[`${s}_screened`] = String(
        report.screens[s].screened + screenedMore[s],
      );
  }
  for (const key of reportChanged(report, reportEdits)) {
    const value = reportEdits[key as keyof ReportEdits];
    if (typeof value === 'boolean') {
      const s = key.split('_')[0] as Screen;
      out[key] = value ? 'yes' : 'no';
      if (value) out[`${s}_status`] = 'complete';
      notes.push(
        `${SCREEN_NAMES[s]} ${value ? 'marked complete' : 'reopened'}`,
      );
    } else {
      out[key] = String(value ?? '');
      const [s, f] = key.split('_');
      notes.push(
        `${SCREEN_NAMES[s as Screen]} ${f === 'home' ? 'home births' : 'walk-ins'} ${value}`,
      );
    }
  }
  const who = report.reporter || 'The reporter';
  const historyText = `${who}. ${notes.join('; ') || 'No changes'}.`;
  const entry: HistoryEntry = {
    icon: 'doc',
    who: 'Report updated',
    date: monthDay(today),
    text: historyText,
  };
  out.history_json = JSON.stringify([entry, ...report.history]);
  return { babies: updates, report: out, historyText };
}
