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
  /** What the chip counts, as a filter on its worklist (`?chip=`). */
  key?: string;
  href?: string;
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

/** `Diagnosis to record` → `diagnosis-to-record` (a chip's filter key). */
export function slug(text: string): string {
  return (text || '')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '');
}

function countChips(
  items: string[],
  wording: (detail: string, n: number) => string,
  tone?: Tone,
): Chip[] {
  const counts = new Map<string, number>();
  for (const item of items) counts.set(item, (counts.get(item) || 0) + 1);
  const chips = [...counts.entries()].map(([detail, n]) => ({
    text: `${n} ${wording(detail, n)}`,
    tone: tone || toneOf(detail),
    key: slug(detail),
  }));
  const order: Record<Tone, number> = { red: 0, yellow: 1, blue: 2, teal: 3 };
  return chips.sort((a, b) => order[a.tone] - order[b.tone]);
}

// ---------------------------------------------------------------------------
// Worklists: the babies each glance row counts (the glance row and its page share one selection)
// ---------------------------------------------------------------------------

export const WORKLIST_KEYS = [
  'hearing',
  'assignments',
  'early',
  'guides',
  'transfers',
] as const;
export type WorklistKey = (typeof WORKLIST_KEYS)[number];

interface WorklistDef {
  title: string;
  icon: string;
  /** What the page says it lists. */
  blurb: string;
  select: (b: Baby) => boolean;
  /** What a baby adds to the chips (one entry per chip it counts towards). */
  items: (b: Baby) => string[];
  wording: (detail: string, n: number) => string;
  tone?: Tone;
}

const isEarly = (text: string) => /early intervention|toolkit/i.test(text);

const WORKLISTS: Record<WorklistKey, WorklistDef> = {
  hearing: {
    title: 'Hearing Follow-Up',
    icon: 'ear',
    blurb: 'Babies whose open follow-up is a hearing one.',
    select: (b) => splitFollowup(b.followup).area.toLowerCase() === 'hearing',
    // Early intervention and its toolkit have their own row.
    items: (b) => {
      const detail = splitFollowup(b.followup).detail;
      return isEarly(detail) ? [] : [detail];
    },
    wording: (d) => d.charAt(0).toLowerCase() + d.slice(1),
  },
  assignments: {
    title: 'Assignments',
    icon: 'clipboard',
    blurb: 'Babies with a screen still open.',
    select: (b) => SCREENS.some((s) => b.screens[s].status === 'open'),
    items: (b) => SCREENS.filter((s) => b.screens[s].status === 'open'),
    wording: (s, n) =>
      `${SCREEN_NAMES[s as Screen].toLowerCase()} ${n === 1 ? 'screen' : 'screens'} open`,
    tone: 'yellow',
  },
  early: {
    title: 'Early Intervention',
    icon: 'link',
    blurb:
      'Babies whose follow-up is early intervention or an early intervention toolkit.',
    select: (b) => isEarly(b.followup),
    items: (b) => [
      /toolkit/i.test(b.followup) ? 'toolkit overdue' : 'in early intervention',
    ],
    wording: (d) => d,
  },
  guides: {
    title: 'Parent Guides',
    icon: 'family',
    blurb: 'Families with a Guide By Your Side (GBYS) follow-up.',
    select: (b) => /^gbys/i.test(b.followup),
    items: () => ['with a guide'],
    wording: (d, n) => `${n === 1 ? 'family' : 'families'} ${d}`,
    tone: 'yellow',
  },
  transfers: {
    title: 'Transfers',
    icon: 'transfer',
    blurb: 'Babies whose record carries a transfer note.',
    select: (b) => !!b.transfer,
    items: (b) => [
      /transferred in/i.test(b.transfer)
        ? 'transferred in'
        : /transferred out/i.test(b.transfer)
          ? 'transferred out'
          : 'with a transfer note',
    ],
    wording: (d) => d,
    tone: 'blue',
  },
};

export function isWorklistKey(key: string): key is WorklistKey {
  return (WORKLIST_KEYS as readonly string[]).includes(key);
}

export interface Worklist {
  key: WorklistKey;
  title: string;
  icon: string;
  blurb: string;
  babies: Baby[];
  chips: Chip[];
}

/** A worklist's babies (by name) and its chips: exactly what its glance row counts. */
export function worklist(key: WorklistKey, babies: Baby[]): Worklist {
  const def = WORKLISTS[key];
  const chosen = babies.filter(def.select);
  return {
    key,
    title: def.title,
    icon: def.icon,
    blurb: def.blurb,
    babies: [...chosen].sort((a, b) => a.name.localeCompare(b.name)),
    // Chips in the order the case list first shows each (then by tone).
    chips: countChips(chosen.flatMap(def.items), def.wording, def.tone),
  };
}

/** The babies one chip of a worklist counts (`?chip=<key>`); an unknown chip is none. */
export function chipBabies(list: Worklist, chip: string): Baby[] {
  const def = WORKLISTS[list.key];
  return list.babies.filter((b) => def.items(b).map(slug).includes(chip));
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

export interface GlanceUrls {
  list: (key: WorklistKey, chip?: string) => string;
  report: (id: string) => string;
  reports: () => string;
}

export function glance(
  babies: Baby[],
  reports: FacilityReport[],
  today: Date,
  urls: GlanceUrls,
): GlanceItem[] {
  const row = (key: WorklistKey): GlanceItem => {
    const list = worklist(key, babies);
    return {
      key,
      title: list.title,
      icon: list.icon,
      count: list.babies.length,
      href: urls.list(key),
      chips: list.chips.map((c) => ({ ...c, href: urls.list(key, c.key) })),
    };
  };
  const openReports = reports.filter((r) => r.status !== 'complete');
  return [
    row('hearing'),
    row('assignments'),
    {
      key: 'facility',
      title: 'Facility Reporting',
      icon: 'chart',
      count: openReports.length,
      href: urls.reports(),
      chips: openReports.map((r) => {
        const late = daysLate(r.due, today);
        const name = r.facility.split(' ')[0];
        const href = urls.report(r.id);
        return late !== null && late > 0
          ? {
              text: `${name} ${monthName(r.monthLabel)} report ${late} ${late === 1 ? 'day' : 'days'} late`,
              tone: 'red' as Tone,
              href,
            }
          : {
              text: `${name} ${monthName(r.monthLabel)} report open`,
              tone: 'yellow' as Tone,
              href,
            };
      }),
    },
    row('early'),
    row('guides'),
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

export const SORT_KEYS = [
  'name',
  'pid',
  'dob',
  'sex',
  'mother',
  'county',
  'facility',
  'followup',
  'updated',
] as const;
export type SortKey = (typeof SORT_KEYS)[number];
export interface Sort {
  key: SortKey;
  dir: 'asc' | 'desc';
}
/** Newest update first: the Child Records default. */
export const DEFAULT_SORT: Sort = { key: 'updated', dir: 'desc' };

const sortValue = (b: Baby, key: SortKey): string => {
  switch (key) {
    case 'name':
      return b.name;
    case 'pid':
      return b.pid;
    case 'dob':
      return b.dob;
    case 'sex':
      return b.sex;
    case 'mother':
      return b.mother;
    case 'county':
      return b.county;
    case 'facility':
      return b.facility;
    case 'followup':
      return hasFollowup(b) ? b.followup : '';
    default:
      return b.lastUpdated;
  }
};

/** Sorted on one column (then by name); an empty value sorts last either way. */
export function sortBabies(babies: Baby[], sort: Sort = DEFAULT_SORT): Baby[] {
  const sign = sort.dir === 'desc' ? -1 : 1;
  return [...babies].sort((a, b) => {
    const va = sortValue(a, sort.key);
    const vb = sortValue(b, sort.key);
    if (!va !== !vb) return va ? -1 : 1;
    return sign * va.localeCompare(vb) || a.name.localeCompare(b.name);
  });
}

/** The Child Records table: sorted (newest update first); without a search, the `limit` first. */
export function childRecords(
  babies: Baby[],
  search: Search,
  limit = 10,
  sort: Sort = DEFAULT_SORT,
): Baby[] {
  const sorted = sortBabies(babies, sort);
  return isSearching(search)
    ? sorted.filter((b) => matches(b, search))
    : sorted.slice(0, limit);
}

const SEARCH_PARAMS: [keyof Search, string][] = [
  ['name', 'name'],
  ['pid', 'pid'],
  ['dob', 'dob'],
  ['mother', 'mother'],
  ['phone', 'phone'],
  ['county', 'county'],
  ['facility', 'facility'],
];

/** `?name=mil&open=1&sort=name&dir=asc` → the search and the sort (anything unknown is dropped). */
export function searchFromQuery(qs: string): { search: Search; sort: Sort } {
  const p = new URLSearchParams(qs);
  const search: Search = { ...EMPTY_SEARCH };
  for (const [field, param] of SEARCH_PARAMS)
    (search as any)[field] = (p.get(param) || '').slice(0, 200);
  search.openOnly = p.get('open') === '1';
  const key = p.get('sort') || '';
  const sort: Sort = (SORT_KEYS as readonly string[]).includes(key)
    ? { key: key as SortKey, dir: p.get('dir') === 'desc' ? 'desc' : 'asc' }
    : DEFAULT_SORT;
  return { search, sort };
}

/** The query string (no `?`) for a search and a sort; the defaults are left out. */
export function searchToQuery(
  search: Search,
  sort: Sort = DEFAULT_SORT,
): string {
  const p = new URLSearchParams();
  for (const [field, param] of SEARCH_PARAMS) {
    const v = String(search[field] || '').trim();
    if (v) p.set(param, v);
  }
  if (search.openOnly) p.set('open', '1');
  if (sort.key !== DEFAULT_SORT.key || sort.dir !== DEFAULT_SORT.dir) {
    p.set('sort', sort.key);
    p.set('dir', sort.dir);
  }
  return p.toString();
}

export function distinct(values: string[]): string[] {
  return [...new Set(values.filter(Boolean))].sort((a, b) =>
    a.localeCompare(b),
  );
}

// ---------------------------------------------------------------------------
// The monthly report
// ---------------------------------------------------------------------------

const ABBREVIATIONS: Record<string, string> = {
  cntr: 'center',
  ctr: 'center',
  centre: 'center',
  hosp: 'hospital',
  med: 'medical',
  womens: 'women',
};

/** A facility's name, normalized: `Parkview Regional Medical Cntr.` → `parkview regional medical center`. */
export function facilityKey(name: string): string {
  return (name || '')
    .split(' — ')[0]
    .toLowerCase()
    .replace(/[^a-z0-9 ]/g, ' ')
    .split(/\s+/)
    .filter(Boolean)
    .map((w) => ABBREVIATIONS[w] || w)
    .join(' ');
}

/** The same facility: the same normalized name, or one is the other's start ("Parkview Regional"). */
export function sameFacility(a: string, b: string): boolean {
  const ka = facilityKey(a);
  const kb = facilityKey(b);
  if (!ka || !kb) return false;
  return ka === kb || ka.startsWith(`${kb} `) || kb.startsWith(`${ka} `);
}

export function facilitySlug(name: string): string {
  return slug(facilityKey(name));
}

/** The babies born at the report's facility, however its name is shortened. */
export function babiesAt(babies: Baby[], facility: string): Baby[] {
  const waiting = (b: Baby) => SCREENS.filter((s) => waitingOn(b, s)).length;
  // The babies waiting on the most screens first, then by name.
  return babies
    .filter((b) => sameFacility(b.facility, facility))
    .sort((a, b) => waiting(b) - waiting(a) || a.name.localeCompare(b.name));
}

export interface Partner {
  slug: string;
  name: string;
  counties: string[];
  babies: Baby[];
  /** Screens still open across its babies. */
  openScreens: number;
  /** Its babies with an open follow-up. */
  openFollowups: number;
  reports: FacilityReport[];
  openReport: FacilityReport | null;
}

/** The birth facilities the baby cases name (and any a report names), with what is open at each. */
export function partners(babies: Baby[], reports: FacilityReport[]): Partner[] {
  const groups: {
    names: string[];
    babies: Baby[];
    reports: FacilityReport[];
  }[] = [];
  const groupFor = (name: string) => {
    let g = groups.find((x) => x.names.some((n) => sameFacility(n, name)));
    if (!g) {
      g = { names: [], babies: [], reports: [] };
      groups.push(g);
    }
    g.names.push(name);
    return g;
  };
  for (const b of babies) if (b.facility) groupFor(b.facility).babies.push(b);
  for (const r of reports) if (r.facility) groupFor(r.facility).reports.push(r);
  return groups
    .map((g) => {
      // The name the cases use most (a report's full name wins a tie).
      const counts = new Map<string, number>();
      for (const n of g.names) counts.set(n, (counts.get(n) || 0) + 1);
      const name = [...counts.entries()].sort(
        (a, b) => b[1] - a[1] || b[0].length - a[0].length,
      )[0][0];
      const open = g.reports.filter((r) => r.status !== 'complete');
      return {
        slug: facilitySlug(name),
        name,
        counties: distinct(g.babies.map((b) => b.county)),
        babies: [...g.babies].sort((a, b) => a.name.localeCompare(b.name)),
        openScreens: g.babies.reduce(
          (n, b) =>
            n + SCREENS.filter((s) => b.screens[s].status === 'open').length,
          0,
        ),
        openFollowups: g.babies.filter(hasFollowup).length,
        reports: g.reports,
        openReport: open[0] || null,
      };
    })
    .sort((a, b) => a.name.localeCompare(b.name));
}

export function partnerFor(list: Partner[], facility: string): Partner | null {
  return list.find((p) => sameFacility(p.name, facility)) || null;
}

/** `27 days` / `5 weeks` / `3 months` old on `today`; '' when the date isn't readable. */
export function ageText(dob: string, today: Date): string {
  const d = parseDate(dob);
  if (!d) return '';
  const days = daysLate(dob, today) ?? 0;
  if (days < 0) return '';
  if (days < 14) return `${days} ${days === 1 ? 'day' : 'days'}`;
  if (days < 56) return `${Math.floor(days / 7)} weeks`;
  let months =
    (today.getFullYear() - d.getFullYear()) * 12 +
    today.getMonth() -
    d.getMonth();
  if (today.getDate() < d.getDate()) months -= 1;
  return `${months} ${months === 1 ? 'month' : 'months'}`;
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
 * One baby's "Update screens" submission: the changed results (a final result closes an open
 * screen), stamped with today and the report month; and the screens it moves from waiting to
 * screened here (the monthly report counts those). Null when nothing changed. The report page and
 * the child page both submit through this.
 */
export function screensUpdate(
  b: Baby,
  screenEdits: Partial<Record<Screen, string>>,
  today: Date,
  reportMonth = '',
  followup?: string,
): { update: BabyUpdate; screened: Screen[] } | null {
  const screens = changed(b, { [b.id]: screenEdits });
  const followupChanged =
    followup !== undefined && followup.trim() !== b.followup.trim();
  if (!screens.length && !followupChanged) return null;
  const answers: Record<string, string> = { last_updated: isoDate(today) };
  if (reportMonth) answers.report_month = reportMonth;
  const summary: string[] = [];
  const screened: Screen[] = [];
  for (const s of screens) {
    const result = screenEdits[s] as string;
    answers[`${s}_result`] = result;
    if (FINAL_RESULTS.has(result) && b.screens[s].status === 'open') {
      // A final result closes an open screen; a screen with nothing open stays as it is.
      answers[`${s}_status`] = 'complete';
      if (s !== 'pulse') answers[`${s}_note`] = '';
      if (waitingOn(b, s) && SCREENED_RESULTS.has(result)) screened.push(s);
    }
    summary.push(
      `${SCREEN_NAMES[s].toLowerCase()} ${(RESULT_LABEL[result] || result).toLowerCase()}`,
    );
  }
  if (followupChanged) {
    answers.followup = (followup as string).trim();
    summary.push(`follow-up ${answers.followup || 'cleared'}`);
  }
  return { update: { caseId: b.id, name: b.name, answers, summary }, screened };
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
    const u = screensUpdate(b, edits[b.id] || {}, today, report.monthLabel);
    if (!u) continue;
    for (const s of u.screened) screenedMore[s] += 1;
    updates.push(u.update);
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

/**
 * A child page's save also moves the open monthly report's counts, as the report's own Save would:
 * each screen it takes from waiting to screened adds one to `<screen>_screened`, with a history
 * entry. Null when it screened nothing (the report is left alone).
 */
export function reportFromChildSave(
  report: FacilityReport,
  u: { update: BabyUpdate; screened: Screen[] },
  today: Date,
): Record<string, string> | null {
  if (!u.screened.length) return null;
  const out: Record<string, string> = {};
  for (const s of u.screened)
    out[`${s}_screened`] = String(report.screens[s].screened + 1);
  const entry: HistoryEntry = {
    icon: 'check',
    who: 'Screen recorded',
    date: monthDay(today),
    text: `${u.update.name}: ${u.update.summary.join(', ')}. From the child’s record.`,
  };
  out.history_json = JSON.stringify([entry, ...report.history]);
  return out;
}
