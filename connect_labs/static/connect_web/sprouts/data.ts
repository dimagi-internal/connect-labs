/**
 * The two case lists every Sprouts page is drawn from ("Babies" and "Facility reports"), read
 * through the headless API as the checked-out worker, and kept for a short while in
 * sessionStorage so moving between pages doesn't read CommCare again on every click. Any submit
 * drops the copy (`forget`), and the next read goes to CommCare.
 */
import { useCallback, useEffect, useMemo, useState } from 'react';

import {
  APP,
  type CaseList,
  type SproutsConfig,
  Sprouts,
  connect,
} from './client';
import {
  type Baby,
  type FacilityReport,
  babyFromRow,
  reportFromRow,
} from './model';

const STORE_KEY = 'sprouts:cases:v1';
/** How long a read is reused between pages. */
export const CACHE_MS = 2 * 60_000;

interface Stored {
  /** The worker the lists were read as: another worker's are never shown. */
  worker: string;
  opportunityId: string;
  at: number;
  babies: CaseList;
  reports: CaseList | null;
}

function readStore(config: SproutsConfig): Stored | null {
  try {
    const raw = window.sessionStorage.getItem(STORE_KEY);
    if (!raw) return null;
    const s = JSON.parse(raw) as Stored;
    if (!s || !s.babies || Date.now() - s.at > CACHE_MS || s.at > Date.now())
      return null;
    if (s.worker !== workerOf(config)) return null;
    // Only an opportunity this page may use (the explicit one, else one of the claimed).
    const allowed = config.explicit
      ? config.candidates[0]?.id === s.opportunityId
      : config.candidates.some((c) => c.id === s.opportunityId);
    return allowed ? s : null;
  } catch {
    return null;
  }
}

function workerOf(config: SproutsConfig): string {
  return config.worker?.name || '';
}

function writeStore(s: Stored) {
  try {
    window.sessionStorage.setItem(STORE_KEY, JSON.stringify(s));
  } catch {
    /* storage full or off: the next page reads CommCare again */
  }
}

/** Drop the kept copy (after any submit). */
export function forget() {
  try {
    window.sessionStorage.removeItem(STORE_KEY);
  } catch {
    /* nothing kept */
  }
}

export interface SproutsData {
  client: Sprouts | null;
  babyList: CaseList | null;
  reportList: CaseList | null;
  babies: Baby[] | null;
  reports: FacilityReport[] | null;
  /** Reading the babies failed (nothing can be shown). */
  error: unknown;
  /** Reading the reports failed twice (the babies still show). */
  reportsError: unknown;
  /** When the lists were read from CommCare. */
  readAt: Date | null;
  /** True when this page reused a read from another page. */
  fromCache: boolean;
  /** Read again; `fresh` also resyncs the worker's case data from HQ first. */
  reload: (fresh?: boolean) => Promise<void>;
  reloadReports: () => Promise<void>;
}

export function useSproutsData(config: SproutsConfig): SproutsData {
  const [client, setClient] = useState<Sprouts | null>(null);
  const [babyList, setBabyList] = useState<CaseList | null>(null);
  const [reportList, setReportList] = useState<CaseList | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [reportsError, setReportsError] = useState<unknown>(null);
  const [readAt, setReadAt] = useState<Date | null>(null);
  const [fromCache, setFromCache] = useState(false);
  const worker = workerOf(config);

  const readReports = useCallback(
    async (c: Sprouts, babies: CaseList, at: number) => {
      setReportsError(null);
      let reports: CaseList | null = null;
      try {
        reports = await c.cases(APP.reports, APP.updateReport);
      } catch {
        try {
          // Once more before saying so: a first read can time out while HQ syncs.
          reports = await c.cases(APP.reports, APP.updateReport);
        } catch (e) {
          setReportsError(e);
        }
      }
      setReportList(reports);
      writeStore({
        worker,
        opportunityId: c.opportunityId,
        at,
        babies,
        reports,
      });
    },
    [worker],
  );

  const reload = useCallback(
    async (fresh = false) => {
      setError(null);
      setReportsError(null);
      try {
        const kept = fresh ? null : readStore(config);
        if (kept) {
          const c = new Sprouts(kept.opportunityId, config.csrfToken);
          setClient(c);
          setBabyList(kept.babies);
          setReadAt(new Date(kept.at));
          setFromCache(true);
          if (kept.reports) setReportList(kept.reports);
          else await readReports(c, kept.babies, kept.at);
          return;
        }
        forget();
        let c: Sprouts;
        let babies: CaseList;
        if (fresh && client) {
          c = client;
          babies = await c.cases(APP.babies, APP.updateScreens, true);
        } else {
          ({ client: c, babies } = await connect(config));
        }
        const at = Date.now();
        setClient(c);
        setBabyList(babies);
        setReadAt(new Date(at));
        setFromCache(false);
        await readReports(c, babies, at);
      } catch (e) {
        setError(e);
      }
    },
    [config, client, readReports],
  );

  const reloadReports = useCallback(async () => {
    if (client && babyList)
      await readReports(client, babyList, readAt?.getTime() || Date.now());
  }, [client, babyList, readAt, readReports]);

  useEffect(() => {
    reload();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [config]);

  const babies = useMemo(
    () => (babyList ? babyList.cases.map(babyFromRow) : null),
    [babyList],
  );
  const reports = useMemo(
    () => (reportList ? reportList.cases.map(reportFromRow) : null),
    [reportList],
  );

  return {
    client,
    babyList,
    reportList,
    babies,
    reports,
    error,
    reportsError,
    readAt,
    fromCache,
    reload,
    reloadReports,
  };
}
