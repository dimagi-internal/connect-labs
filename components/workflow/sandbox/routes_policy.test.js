// Labs' allowlist runs on the route engine (routeEngine.ts): one RouteError class,
// so host.ts's catch still turns every refusal into a BridgeError.
import { describe, it, expect } from 'vitest';
import { RouteError, checkFetchWith } from './routeEngine';
import {
  LABS_ROUTE_POLICY,
  RouteError as LabsRouteError,
  checkFetch,
} from './routes';

const CTX = {
  labsOrigin: 'https://labs.example.org',
  definitionId: 7,
  runId: 70,
  opportunityIds: [1],
  programIds: [],
  organizationKey: null,
  readableDefinitionIds: [],
  jobIds: [],
  defaultScope: { name: 'opportunity_id', value: '1' },
};

describe("labs' route policy on the route engine", () => {
  it('re-exports the engine RouteError', () => {
    expect(LabsRouteError).toBe(RouteError);
  });
  it('checkFetch is the engine over labs policy', () => {
    const url = '/labs/workflow/api/run/70/state/';
    expect(checkFetch(url, 'POST', CTX, '{}')).toEqual(
      checkFetchWith(LABS_ROUTE_POLICY, url, 'POST', CTX, '{}'),
    );
    expect(() => checkFetch('https://x.example/', 'GET', CTX)).toThrow(
      /can only reach labs/,
    );
  });
});

describe('a custom screen over CommCare HQ', () => {
  const to = (opp, what) =>
    `/connect-web/api/opportunities/${opp}/deliver/direct/${what}/`;

  it('reads as a read, and saves only after the host asks', () => {
    for (const what of ['project', 'cases', 'search', 'query', 'check']) {
      expect(checkFetch(to(1, what), 'POST', CTX, '{}').gate).toBe('read');
    }
    const save = checkFetch(to(1, 'submit'), 'POST', CTX, '{}');
    expect(save.gate).toBe('effect');
    expect(save.label).toMatch(/save a form to CommCare HQ/);
    expect(save.sandboxFor).toBe('7');
  });

  it("does the same on a CommCare project's page, for this page only", () => {
    const on = (page, what) =>
      `/commcare/projects/3/workflows/${page}/screen/${what}/`;
    expect(checkFetch(on(7, 'cases'), 'POST', CTX, '{}').gate).toBe('read');
    const save = checkFetch(on(7, 'submit'), 'POST', CTX, '{}');
    expect(save.gate).toBe('effect');
    expect(save.label).toBe('save a form to CommCare HQ');
    for (const url of [
      on(8, 'cases'),
      on(8, 'submit'),
      on(7, 'anything'),
      '/commcare/projects/3/workflows/7/allow/',
      '/commcare/projects/3/act/',
    ]) {
      expect(() => checkFetch(url, 'POST', CTX, '{}')).toThrow(RouteError);
    }
    expect(() => checkFetch(on(7, 'cases'), 'GET', CTX)).toThrow(RouteError);
  });

  it("reaches no other opportunity, app or part of Connect Web's API", () => {
    for (const url of [
      to(2, 'cases'),
      to('1f0e', 'cases'),
      '/connect-web/api/opportunities/1/learn/direct/cases/',
      '/connect-web/api/opportunities/1/deliver/fill-form/',
      '/connect-web/api/opportunities/1/deliver/direct/anything/',
      '/connect-web/workers/release/',
    ]) {
      expect(() => checkFetch(url, 'POST', CTX, '{}')).toThrow(RouteError);
    }
  });
});
