/**
 * Sprouts' client for labs' headless API (connect_web/headless.py, api.CasesView / FillFormView).
 * Every URL is built here from fixed routes (test_sprouts.py pins them), never read from the page.
 */
import type { Row } from './model';

export interface SproutsConfig {
  page: 'home' | 'report';
  caseId: string;
  candidates: { id: string; name: string }[];
  explicit: boolean;
  csrfToken: string;
  today: string;
}

export const API_ROUTE = '/connect-web/api/opportunities/';
export const SPROUTS_ROUTE = '/connect-web/x/sprouts/';
export const WORKERS_ROUTE = '/connect-web/workers/';

const enc = (s: string) => encodeURIComponent(String(s || ''));

export function casesUrl(opportunityId: string): string {
  return `${API_ROUTE}${enc(opportunityId)}/deliver/cases/`;
}

export function fillFormUrl(opportunityId: string): string {
  return `${API_ROUTE}${enc(opportunityId)}/deliver/fill-form/`;
}

/** The real form player on the opportunity's deliver app (e.g. to register a baby). */
export function playerUrl(opportunityId: string): string {
  return `/connect-web/opportunities/${enc(opportunityId)}/form/deliver/`;
}

function query(opportunityId: string | null): string {
  return opportunityId ? `?opportunity=${enc(opportunityId)}` : '';
}

export function homeUrl(opportunityId: string | null = null): string {
  return `${SPROUTS_ROUTE}${query(opportunityId)}`;
}

export function reportUrl(
  caseId: string,
  opportunityId: string | null = null,
): string {
  return `${SPROUTS_ROUTE}report/${enc(caseId)}/${query(opportunityId)}`;
}

export class ApiError extends Error {
  code: string;
  status: number;
  constructor(message: string, code: string, status: number) {
    super(message);
    this.code = code;
    this.status = status;
  }
}

const TIMEOUT_MS = 120_000;

export async function post<T>(
  url: string,
  body: unknown,
  csrfToken: string,
): Promise<T> {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), TIMEOUT_MS);
  let response: Response;
  try {
    response = await fetch(url, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken },
      body: JSON.stringify(body),
      signal: controller.signal,
    });
  } catch {
    throw new ApiError(
      "Couldn't reach labs. Check the connection and try again.",
      'NETWORK',
      0,
    );
  } finally {
    window.clearTimeout(timer);
  }
  let data: any = null;
  try {
    data = await response.json();
  } catch {
    data = null;
  }
  if (!response.ok) {
    const err = data?.error || {};
    throw new ApiError(
      err.message || `Labs answered ${response.status}.`,
      err.code || 'HTTP',
      response.status,
    );
  }
  return data as T;
}

export interface CaseList {
  title: string;
  columns: string[];
  cases: Row[];
}

export interface FillResult {
  submitted: boolean;
  message: string;
  errors?: Record<string, string>;
}

export class Sprouts {
  constructor(
    readonly opportunityId: string,
    private readonly csrfToken: string,
  ) {}

  cases(module: string, form: string, fresh = false): Promise<CaseList> {
    return post<CaseList>(
      casesUrl(this.opportunityId),
      { module, form, fresh },
      this.csrfToken,
    );
  }

  fill(
    module: string,
    form: string,
    caseId: string,
    answers: Record<string, unknown>,
  ): Promise<FillResult> {
    return post<FillResult>(
      fillFormUrl(this.opportunityId),
      { module, form, case_id: caseId, answers },
      this.csrfToken,
    );
  }
}

/** The app's names (the CommCare contract: /tmp/sprouts/CONTRACT.md in the build that made it). */
export const APP = {
  babies: 'Babies',
  updateScreens: 'Update screens',
  reports: 'Facility reports',
  updateReport: 'Update monthly report',
};

/**
 * The first of the worker's opportunities whose deliver app has the "Babies" menu, and its babies.
 * An opportunity without one answers 404 (MODULE_NOT_FOUND / FORM_NOT_FOUND); try the next.
 */
export async function connect(
  config: SproutsConfig,
): Promise<{ client: Sprouts; babies: CaseList }> {
  let last: unknown = null;
  for (const c of config.candidates) {
    const client = new Sprouts(c.id, config.csrfToken);
    try {
      const babies = await client.cases(APP.babies, APP.updateScreens);
      return { client, babies };
    } catch (e) {
      last = e;
      if (
        e instanceof ApiError &&
        (e.status === 404 || e.code === 'FORM_NOT_FOUND')
      )
        continue;
      throw e;
    }
  }
  if (
    last instanceof ApiError &&
    last.status !== 404 &&
    last.code !== 'FORM_NOT_FOUND'
  )
    throw last;
  throw new ApiError(
    'None of this worker\'s claimed opportunities runs the Sprouts app (a deliver app with a "Babies" menu).',
    'NO_SPROUTS',
    404,
  );
}
