/**
 * Polling for the Inbox (the web has no FCM push): a fixed interval while it works, exponential
 * backoff while it fails, and no requests at all while the tab is hidden. Coming back to the tab
 * polls at once. One request at a time: a slow poll never overlaps the next.
 */

export const POLL_INTERVAL_MS = 15_000;
export const CONVERSATION_INTERVAL_MS = 8_000;
export const MAX_BACKOFF_MS = 120_000;

/** The wait after `failures` failures in a row: the interval, then doubling, capped. */
export function nextDelay(intervalMs: number, failures: number): number {
  if (failures <= 0) return intervalMs;
  return Math.min(MAX_BACKOFF_MS, intervalMs * 2 ** failures);
}

export interface PollerDeps {
  setTimeout: (fn: () => void, ms: number) => unknown;
  clearTimeout: (handle: unknown) => void;
  isHidden: () => boolean;
  onVisibilityChange: (fn: () => void) => () => void;
}

export function browserDeps(): PollerDeps {
  return {
    setTimeout: (fn, ms) => window.setTimeout(fn, ms),
    clearTimeout: (h) => window.clearTimeout(h as number),
    isHidden: () => document.visibilityState === 'hidden',
    onVisibilityChange: (fn) => {
      document.addEventListener('visibilitychange', fn);
      return () => document.removeEventListener('visibilitychange', fn);
    },
  };
}

export class Poller {
  private timer: unknown = null;
  private running = false;
  private inFlight = false;
  private stopped = true;
  private unlisten: (() => void) | null = null;
  failures = 0;

  constructor(
    private task: () => Promise<unknown>,
    private intervalMs: number,
    private deps: PollerDeps = browserDeps(),
  ) {}

  start(immediately = true) {
    if (!this.stopped) return;
    this.stopped = false;
    this.unlisten = this.deps.onVisibilityChange(() => {
      if (this.stopped) return;
      if (this.deps.isHidden()) this.clear();
      else this.now();
    });
    if (immediately) this.now();
    else this.schedule();
  }

  stop() {
    this.stopped = true;
    this.clear();
    if (this.unlisten) this.unlisten();
    this.unlisten = null;
  }

  /** Poll now (e.g. after sending), then carry on at the usual pace. */
  now() {
    this.clear();
    void this.tick();
  }

  private clear() {
    if (this.timer !== null) this.deps.clearTimeout(this.timer);
    this.timer = null;
  }

  private schedule() {
    this.clear();
    if (this.stopped || this.deps.isHidden()) return;
    this.timer = this.deps.setTimeout(
      () => {
        this.timer = null;
        void this.tick();
      },
      nextDelay(this.intervalMs, this.failures),
    );
  }

  private async tick() {
    if (this.stopped || this.inFlight) return;
    if (this.deps.isHidden()) return;
    this.inFlight = true;
    try {
      await this.task();
      this.failures = 0;
    } catch {
      this.failures += 1;
    } finally {
      this.inFlight = false;
    }
    this.schedule();
  }
}
