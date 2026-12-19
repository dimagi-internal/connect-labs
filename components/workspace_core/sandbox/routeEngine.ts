/**
 * The sandbox bridge's request check, with the ALLOWLIST SUPPLIED BY THE HOST APP.
 *
 * Part of the shared workspace core (connect_labs/workspace_core/VENDORING.md): labs is the
 * canonical copy and other systems (the CommCare HQ fork) vendor this file unchanged. It
 * knows nothing of any host's URLs: everything that names a path, an id kind or a header
 * value comes in as a `RoutePolicy`. Labs' policy is components/workflow/sandbox/routes.ts
 * (`LABS_ROUTE_POLICY`); a consumer writes its own, as narrow as it likes.
 *
 * What the engine guarantees, whatever the policy:
 *
 * - the request stays on the policy's origin (no other origin, no credentials in the URL,
 *   no control characters or backslashes), and is never one of `denied`;
 * - it matches a route by path AND method, and EVERY id its path names (a named regex
 *   group) and every bound query parameter is one `bind` accepts for this context;
 * - a route that inspects its body gets a parsed JSON object, and the request then carries
 *   `JSON.stringify` of what was checked, never the frame's own bytes;
 * - a write that names no scope gets the policy's default scope.
 *
 * The answer is a `CheckedRequest`: the absolute URL to use (parsed, never the string the
 * frame sent), its gate (`read` / `own` / `effect`, which decides whether the host asks the
 * person), and what the host needs to word the question and remember a yes.
 *
 * No imports, no DOM: runs anywhere `URL` exists.
 */

export type Gate = 'read' | 'own' | 'effect';

export interface Route<C> {
  /** Methods this route answers. */
  methods: readonly string[];
  /** Matched against the URL's pathname. Named groups bind ids (`RoutePolicy.bind`). */
  path: RegExp;
  gate: Gate;
  /** For `effect`: how the host names it when it asks ("create a task"). */
  label?: string;
  /** When the body decides how far the write reaches: the gate for this body (or null). */
  bodyGate?: (body: Record<string, unknown>, ctx: C) => Gate | null;
  /** Ids a request names in its BODY, bound like path ids: throws a RouteError. */
  bodyCheck?: (body: Record<string, unknown>, ctx: C) => void;
  /** An effect on ONE existing record: asked every time, naming it; a yes is never reused. */
  perRecord?: boolean;
  /** The path's job group must be bound (a job this host started). */
  ownJob?: boolean;
  /** With `perRecord`: a yes holds for THAT record a while, never for another. */
  recordGrant?: boolean;
  /** The answer starts a job whose token later routes name (`ownJob`). */
  startsJob?: boolean;
  /** The host cuts the answer's `opportunities` to this context's own. */
  filterOpportunities?: boolean;
  /** The host remembers the pipelines the answer lists. */
  remembersPipelines?: boolean;
  /** For `effect`: the host's question, built from the CHECKED body. Replaces `label`. */
  describe?: (body: Record<string, unknown>, ctx: C) => string;
}

export interface CheckedRequest {
  href: string;
  method: string;
  gate: Gate;
  /** The route's kind, the key a yes is remembered under. */
  kind: string;
  label: string;
  /** The body to send, when the route checked one (its canonical JSON). */
  body?: string;
  perRecord?: boolean;
  recordId?: string;
  recordGrant?: boolean;
  filterOpportunities?: boolean;
  startsJob?: boolean;
  remembersPipelines?: boolean;
  /** The host's own words for the question, when the route builds them from the body. */
  question?: string;
  /** Header values the host stamps on the request (policy `stamp`). */
  sandboxFor: string;
  sandboxScope: string;
}

/** Everything host-specific about which requests the frame may make. */
export interface RoutePolicy<C> {
  routes: readonly Route<C>[];
  /** Path prefixes never reachable, whatever a route says (belt and braces). */
  denied: readonly string[];
  /** The only origin requests may go to. */
  origin: (ctx: C) => string;
  /** Whether a named path group (or a bound query/body parameter) names something this
   * context covers. Unknown names must return false. */
  bind: (name: string, value: string, ctx: C) => boolean;
  /** Query parameters bound like path groups: parameter -> group name. */
  queryBindings: Readonly<Record<string, string>>;
  /** Which of those name the request's scope: a write naming none gets `defaultScope`. */
  scopeParams: readonly string[];
  defaultScope?: (ctx: C) => { name: string; value: string } | null;
  /** Header values for the request (`sandboxFor`, `sandboxScope`). */
  stamp?: (ctx: C) => { sandboxFor: string; sandboxScope: string };
  /** Group name -> noun, for "names <noun> this workflow does not cover". */
  nouns?: Readonly<Record<string, string>>;
  /** What the refusals call the thing drawn ("this workflow"). */
  subject?: string;
  /** What they call the policy's origin ("labs"). */
  site?: string;
  /** The refusal for an `ownJob` route naming a job this host did not start. */
  jobRefusal?: string;
  /** Groups whose value is the one record an effect acts on, in order of preference. */
  recordGroups?: readonly string[];
  /** The group an `ownJob` route must have bound. */
  jobGroup?: string;
  /** A path that starts a job even when its route does not say `startsJob`. */
  startsJobPath?: RegExp;
}

export class RouteError extends Error {}

/**
 * A body a route inspects must be a JSON object, parsed HERE; the host then sends
 * `JSON.stringify` of what it checked, never the frame's own bytes, so the server reads
 * exactly what was checked.
 */
export function jsonObjectBody(body: unknown): Record<string, unknown> {
  if (body === undefined || body === null || body === '') return {};
  if (typeof body !== 'string') {
    throw new RouteError('fetch: this request takes a JSON body, as text');
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(body);
  } catch {
    throw new RouteError('fetch: this request takes a JSON body');
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    throw new RouteError('fetch: this request takes a JSON object');
  }
  return parsed as Record<string, unknown>;
}

/**
 * Whether a request from the frame may be made under `policy`, and as what; or throws a
 * RouteError saying why not.
 */
export function checkFetchWith<C>(
  policy: RoutePolicy<C>,
  url: unknown,
  method: unknown,
  ctx: C,
  body?: unknown,
): CheckedRequest {
  const subject = policy.subject || 'this page';
  const site = policy.site || 'its own site';
  if (typeof url !== 'string' || !url || url.length > 4096) {
    throw new RouteError('fetch: the address must be a short string');
  }
  if (/[\u0000-\u001f\u007f\\]/.test(url)) {
    throw new RouteError(`fetch: that address is not a ${site} address`);
  }
  const m = (typeof method === 'string' ? method : 'GET').toUpperCase();
  let base: URL;
  let parsed: URL;
  try {
    base = new URL(policy.origin(ctx));
    parsed = new URL(url, base.origin);
  } catch {
    throw new RouteError(`fetch: that address is not a ${site} address`);
  }
  if (
    parsed.origin !== base.origin ||
    parsed.protocol !== base.protocol ||
    parsed.username ||
    parsed.password
  ) {
    throw new RouteError(
      `fetch: this code can only reach ${site}, and only through the page around it`,
    );
  }
  const path = parsed.pathname;
  if (policy.denied.some((d) => path.startsWith(d))) {
    throw new RouteError(`fetch: ${path} cannot be reached from here`);
  }
  // The first route the request satisfies: its path, its method and every id it binds.
  const candidates = policy.routes.filter((r) => r.path.test(path));
  if (!candidates.length) {
    throw new RouteError(`fetch: ${path} cannot be reached from here`);
  }
  const byMethod = candidates.filter((r) => r.methods.includes(m));
  if (!byMethod.length) {
    throw new RouteError(`fetch: ${m} ${path} cannot be made from here`);
  }
  let route: Route<C> | null = null;
  let groups: Record<string, string> = {};
  let unbound = '';
  for (const r of byMethod) {
    const g = r.path.exec(path)?.groups || {};
    const miss = Object.entries(g).find(
      ([name, value]) => value !== undefined && !policy.bind(name, value, ctx),
    );
    if (!miss) {
      route = r;
      groups = g;
      break;
    }
    if (!unbound) unbound = miss[0];
  }
  if (!route) {
    const noun = (policy.nouns || {})[unbound] || 'something';
    throw new RouteError(
      `fetch: ${path} names ${noun} ${subject} does not cover`,
    );
  }
  // Every bound query parameter, on every request, reads included.
  for (const [param, name] of Object.entries(policy.queryBindings)) {
    for (const value of parsed.searchParams.getAll(param)) {
      if (!policy.bind(name, value, ctx)) {
        throw new RouteError(
          `fetch: ${path} names ${param}=${value.slice(0, 20)}, which ${subject} does not cover`,
        );
      }
    }
  }
  const jobGroup = policy.jobGroup || 'job';
  if (route.ownJob && !groups[jobGroup]) {
    throw new RouteError(
      policy.jobRefusal || 'fetch: that job was not started here',
    );
  }
  let canonical: string | undefined;
  let gate: Gate = route.gate;
  let question: string | undefined;
  if (route.bodyCheck || route.bodyGate || route.describe) {
    const obj = jsonObjectBody(body);
    if (route.bodyCheck) route.bodyCheck(obj, ctx);
    gate = (route.bodyGate && route.bodyGate(obj, ctx)) || route.gate;
    if (route.describe) question = route.describe(obj, ctx);
    canonical = JSON.stringify(obj);
  }
  // A write that names no scope lands in this context's, not wherever the session points.
  const scope = policy.defaultScope ? policy.defaultScope(ctx) : null;
  if (
    gate !== 'read' &&
    scope &&
    !policy.scopeParams.some((k) => parsed.searchParams.has(k))
  ) {
    parsed.searchParams.set(scope.name, scope.value);
  }
  const stamp = policy.stamp
    ? policy.stamp(ctx)
    : { sandboxFor: 'none', sandboxScope: '' };
  const recordId = (policy.recordGroups || ['rec'])
    .map((g) => groups[g])
    .find((v) => v !== undefined);
  return {
    href: parsed.href,
    method: m,
    gate,
    kind: route.path.source,
    label: route.label || '',
    body: canonical,
    perRecord: route.perRecord === true,
    recordId,
    recordGrant: route.recordGrant === true,
    filterOpportunities: route.filterOpportunities === true,
    startsJob:
      route.startsJob === true ||
      (!!policy.startsJobPath && policy.startsJobPath.test(path)),
    remembersPipelines: route.remembersPipelines === true,
    question,
    sandboxFor: stamp.sandboxFor,
    sandboxScope: stamp.sandboxScope,
  };
}

/** Request headers the frame may set; the host adds its own CSRF token. */
export const PASS_HEADERS = ['content-type', 'accept'];

export function cleanHeaders(headers: unknown): Record<string, string> {
  const out: Record<string, string> = {};
  if (!headers || typeof headers !== 'object') return out;
  const entries: [string, unknown][] = Array.isArray(headers)
    ? (headers as [string, unknown][])
    : Object.entries(headers as Record<string, unknown>);
  for (const [k, v] of entries) {
    const key = String(k).toLowerCase();
    if (PASS_HEADERS.includes(key) && typeof v === 'string' && v.length < 200) {
      out[key] = v;
    }
  }
  return out;
}
