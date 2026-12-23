/**
 * The player's client for labs' form engine API (connect_web/api.py). It only ever talks to labs:
 * labs signs the Formplayer call and adds the worker's HQ token, user, domain and app server-side.
 *
 * Requests are sent one at a time (a queue): Formplayer locks per user, so two at once would
 * only make the second wait or fail with "busy", and answers must arrive in the order typed.
 * Each request has a deadline (`TIMEOUTS_MS`, a little longer than labs' own budget for that
 * Formplayer call): a request that hangs is aborted with a retryable error instead of holding the
 * queue — and every answer after it — forever.
 */

/** How long the player waits for labs, per action. Navigation and sync may restore the worker
 * and install the app first (labs allows 75 s); a submit goes on to HQ (60 s); the rest 30 s. */
export const TIMEOUTS_MS: Record<string, number> = {
  navigate: 80_000,
  sync: 80_000,
  submit: 80_000,
};
export const DEFAULT_TIMEOUT_MS = 35_000;

/** Formplayer sleeps when nobody uses it (connect_web/engine_power.py). A request that finds it
 * asleep wakes it and was not acted on, so it is sent again until it is up, or this long has passed. */
export const STARTING_RETRY_MS = 4_000;
export const STARTING_LIMIT_MS = 5 * 60_000;

export interface PlayerConfig {
  opportunityId: string;
  opportunityName: string;
  appKind: 'learn' | 'deliver';
  appName: string;
  csrfToken: string;
  api: Record<string, string>;
  mediaMaxBytes: number;
  /** labs' public Mapbox token (`MAPBOX_TOKEN`) for map tiles; without it, OpenStreetMap's. */
  mapboxToken?: string | null;
}

/**
 * Where the player leaves to: the opportunity page, on the form's tab (`done` adds the
 * "submitted — waiting for Connect" flag). Built here from a fixed route rather than read from the
 * page, so no page text ever reaches `location.href` or an `href`. The route must match
 * `connect_web:opportunity` — test_views.py pins it.
 */
export const OPPORTUNITY_ROUTE = '/connect-web/opportunities/';

/** The routes "My work areas" uses (built here, like `opportunityUrl`; test_maps.py pins them). */
export const WORK_AREAS_API_ROUTE = '/connect-web/api/opportunities/';

export function workAreasApiUrl(opportunityId: string): string {
  return `${WORK_AREAS_API_ROUTE}${encodeURIComponent(String(opportunityId || ''))}/work-areas/`;
}

/** The deliver player opened on one case (`?case=`: the player finds the list that holds it). */
export function openCaseUrl(opportunityId: string, caseId: string): string {
  return `${OPPORTUNITY_ROUTE}${encodeURIComponent(String(opportunityId || ''))}/form/deliver/?case=${encodeURIComponent(caseId)}`;
}

export function opportunityUrl(
  config: Pick<PlayerConfig, 'opportunityId' | 'appKind'>,
  done = false,
): string {
  const tab = config.appKind === 'deliver' ? 'deliver' : 'learn';
  const path = `${OPPORTUNITY_ROUTE}${encodeURIComponent(String(config.opportunityId || ''))}/`;
  return done ? `${path}?tab=${tab}&submitted=${tab}` : `${path}?tab=${tab}`;
}

export class ApiError extends Error {
  code: string;
  status: number;
  retryable: boolean;
  constructor(
    message: string,
    code: string,
    status: number,
    retryable = false,
  ) {
    super(message);
    this.code = code;
    this.status = status;
    this.retryable = retryable;
  }
  get isSessionGone() {
    return this.code === 'SESSION_EXPIRED' || this.code === 'SESSION_UNKNOWN';
  }
  get isNetwork() {
    return this.code === 'NETWORK' || this.code === 'TIMEOUT';
  }
}

type Fetch = typeof fetch;

export function timezone(): {
  tz_offset_millis?: number;
  tz_from_browser?: string;
} {
  const out: { tz_offset_millis?: number; tz_from_browser?: string } = {};
  try {
    out.tz_offset_millis = -new Date().getTimezoneOffset() * 60000;
    const name = Intl.DateTimeFormat().resolvedOptions().timeZone;
    if (name) out.tz_from_browser = name;
  } catch {
    /* an old browser: Formplayer falls back to its default */
  }
  return out;
}

function timeoutError() {
  return new ApiError(
    'Labs took too long to answer. Check your connection and try again.',
    'TIMEOUT',
    0,
    true,
  );
}

export async function readResponse(response: Response): Promise<any> {
  let body: any = null;
  try {
    body = await response.json();
  } catch {
    body = null;
  }
  if (response.ok) {
    if (body === null)
      throw new ApiError(
        "Labs sent an answer the player couldn't read.",
        'BAD_RESPONSE',
        response.status,
        true,
      );
    return body;
  }
  const err = body && body.error;
  if (err && typeof err.message === 'string') {
    throw new ApiError(
      err.message,
      err.code || 'ERROR',
      response.status,
      !!err.retryable,
    );
  }
  if (response.status === 403) {
    throw new ApiError(
      'Labs refused the request. Reload the page and try again.',
      'FORBIDDEN',
      403,
    );
  }
  throw new ApiError(
    `Labs had a problem (HTTP ${response.status}). Please try again.`,
    'HTTP_ERROR',
    response.status,
    response.status >= 500,
  );
}

export class EngineClient {
  private queue: Promise<unknown> = Promise.resolve();
  /** Told what to say while Formplayer starts, then '' once it answers. */
  onStarting: (message: string) => void = () => undefined;
  constructor(
    private config: PlayerConfig,
    private fetchImpl: Fetch = (input, init) => fetch(input, init),
  ) {}

  private enqueue<T>(run: () => Promise<T>): Promise<T> {
    const next = this.queue.then(run, run);
    this.queue = next.catch(() => undefined);
    return next;
  }

  private send(
    url: string,
    init: RequestInit,
    timeoutMs = DEFAULT_TIMEOUT_MS,
  ): Promise<any> {
    return this.enqueue(async () => {
      const giveUp = Date.now() + STARTING_LIMIT_MS;
      let waited = false;
      try {
        for (;;) {
          try {
            return await this.sendOnce(url, init, timeoutMs);
          } catch (e) {
            if (!(e instanceof ApiError) || e.code !== 'ENGINE_STARTING')
              throw e;
            if (Date.now() >= giveUp) throw e;
            waited = true;
            this.onStarting(e.message);
            await new Promise((r) => setTimeout(r, STARTING_RETRY_MS));
          }
        }
      } finally {
        if (waited) this.onStarting('');
      }
    });
  }

  private async sendOnce(
    url: string,
    init: RequestInit,
    timeoutMs: number,
  ): Promise<any> {
    const controller =
      typeof AbortController === 'undefined' ? null : new AbortController();
    let timedOut = false;
    const timer = controller
      ? setTimeout(() => {
          timedOut = true;
          controller.abort();
        }, timeoutMs)
      : null;
    try {
      let response: Response;
      try {
        response = await this.fetchImpl(url, {
          credentials: 'same-origin',
          ...init,
          ...(controller ? { signal: controller.signal } : {}),
          headers: {
            'X-CSRFToken': this.config.csrfToken,
            Accept: 'application/json',
            ...(init.headers || {}),
          },
        });
      } catch {
        if (timedOut) throw timeoutError();
        throw new ApiError(
          "Couldn't reach labs. Check your connection and try again.",
          'NETWORK',
          0,
          true,
        );
      }
      try {
        return await readResponse(response);
      } catch (e) {
        if (timedOut) throw timeoutError();
        throw e;
      }
    } finally {
      if (timer) clearTimeout(timer);
    }
  }

  post(name: string, body: Record<string, unknown> = {}): Promise<any> {
    const url = this.config.api[name];
    if (!url)
      return Promise.reject(
        new ApiError(`Unknown action ${name}`, 'CLIENT', 0),
      );
    return this.send(
      url,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...timezone(), ...body }),
      },
      TIMEOUTS_MS[name] ?? DEFAULT_TIMEOUT_MS,
    );
  }

  navigate(selections: string[], extra: Record<string, unknown> = {}) {
    return this.post('navigate', { selections, ...extra });
  }
  /** The first navigation after the page loads: labs resyncs the worker's data first if stale. */
  start() {
    return this.post('navigate', { selections: [], start: true });
  }
  details(selections: string[]) {
    return this.post('details', { selections });
  }
  answer(sessionId: string, ix: string, answer: unknown) {
    return this.post('answer', { session_id: sessionId, ix, answer });
  }
  newRepeat(sessionId: string, ix: string) {
    return this.post('new_repeat', { session_id: sessionId, ix });
  }
  deleteRepeat(sessionId: string, ix: string) {
    return this.post('delete_repeat', { session_id: sessionId, ix });
  }
  changeLocale(sessionId: string, locale: string) {
    return this.post('change_locale', { session_id: sessionId, locale });
  }
  submit(
    sessionId: string,
    answers: Record<string, unknown>,
    metaLocation: string | null,
  ) {
    return this.post('submit', {
      session_id: sessionId,
      answers,
      meta_location: metaLocation || undefined,
    });
  }
  sync() {
    return this.post('sync');
  }

  answerMedia(sessionId: string, ix: string, file: Blob, filename: string) {
    const form = new FormData();
    form.append('session_id', sessionId);
    form.append('ix', ix);
    const tz = timezone();
    if (tz.tz_offset_millis !== undefined)
      form.append('tz_offset_millis', String(tz.tz_offset_millis));
    if (tz.tz_from_browser) form.append('tz_from_browser', tz.tz_from_browser);
    form.append('file', file, filename);
    return this.send(this.config.api.answer_media, {
      method: 'POST',
      body: form,
    });
  }

  /** This form's kind of progress (one Connect read on labs' side), as the poller will compare it. */
  async progress(): Promise<any> {
    let response: Response;
    const kind = this.config.appKind === 'deliver' ? 'deliver' : 'learn';
    const url = `${this.config.api.progress}${this.config.api.progress.includes('?') ? '&' : '?'}kind=${kind}`;
    try {
      response = await this.fetchImpl(url, {
        credentials: 'same-origin',
        headers: { Accept: 'application/json' },
      });
    } catch {
      throw new ApiError("Couldn't reach labs.", 'NETWORK', 0, true);
    }
    return readResponse(response);
  }
}

/** Shrink a phone photo so it fits Formplayer's attachment limit: JPEG, longest side ≤ 1600px. */
export async function preparePhoto(
  file: File,
  maxBytes: number,
): Promise<{ blob: Blob; name: string }> {
  const isJpegOrPng = /^image\/(jpeg|png)$/.test(file.type);
  if (isJpegOrPng && file.size <= Math.min(maxBytes, 1_500_000)) {
    return {
      blob: file,
      name: file.type === 'image/png' ? 'photo.png' : 'photo.jpg',
    };
  }
  const bitmap = await loadImage(file);
  for (const [side, quality] of [
    [1600, 0.85],
    [1280, 0.8],
    [1024, 0.75],
    [800, 0.7],
  ] as const) {
    const scale = Math.min(1, side / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement('canvas');
    canvas.width = Math.max(1, Math.round(bitmap.width * scale));
    canvas.height = Math.max(1, Math.round(bitmap.height * scale));
    const ctx = canvas.getContext('2d');
    if (!ctx) break;
    ctx.drawImage(
      bitmap as CanvasImageSource,
      0,
      0,
      canvas.width,
      canvas.height,
    );
    const blob: Blob | null = await new Promise((resolve) =>
      canvas.toBlob(resolve, 'image/jpeg', quality),
    );
    if (blob && blob.size <= maxBytes) return { blob, name: 'photo.jpg' };
  }
  throw new ApiError(
    'This photo is too large to attach, even after shrinking it.',
    'PHOTO_TOO_LARGE',
    0,
  );
}

function loadImage(file: File): Promise<ImageBitmap | HTMLImageElement> {
  if (typeof createImageBitmap === 'function') {
    return createImageBitmap(file).catch(() => loadViaImg(file));
  }
  return loadViaImg(file);
}

function loadViaImg(file: File): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => {
      URL.revokeObjectURL(url);
      resolve(img);
    };
    img.onerror = () => {
      URL.revokeObjectURL(url);
      reject(
        new ApiError(
          "That file couldn't be read as a photo.",
          'PHOTO_UNREADABLE',
          0,
        ),
      );
    };
    img.src = url;
  });
}
