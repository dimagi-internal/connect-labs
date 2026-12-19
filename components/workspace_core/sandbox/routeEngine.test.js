// The shared core's route engine with a host-supplied allowlist: it knows no host's
// URLs, so a policy that is not labs' gets exactly what it declares and no more.
import { describe, it, expect } from 'vitest';
import { checkFetchWith, RouteError } from './routeEngine';

const POLICY = {
  routes: [
    {
      methods: ['GET'],
      gate: 'read',
      path: /^\/a\/api\/case\/(?<case>[a-z0-9]+)\/$/,
    },
    {
      methods: ['POST'],
      gate: 'effect',
      label: 'submit a form',
      path: /^\/a\/api\/submit\/$/,
      bodyCheck: (body) => {
        if (body.domain !== 'demo')
          throw new RouteError('fetch: wrong project');
      },
    },
  ],
  denied: ['/a/api/admin/'],
  origin: () => 'https://hq.example.org',
  bind: (name, value, ctx) => name === 'case' && ctx.cases.includes(value),
  queryBindings: { case_id: 'case' },
  scopeParams: ['domain'],
  defaultScope: () => ({ name: 'domain', value: 'demo' }),
  stamp: () => ({ sandboxFor: 'app-1', sandboxScope: 'domain=demo' }),
  nouns: { case: 'a case' },
  subject: 'this app',
  site: 'HQ',
};
const CTX = { cases: ['c1'] };

describe('checkFetchWith over a host-supplied policy', () => {
  it('allows a bound read on the policy origin', () => {
    const out = checkFetchWith(POLICY, '/a/api/case/c1/', 'GET', CTX);
    expect(out.href).toBe('https://hq.example.org/a/api/case/c1/');
    expect(out.gate).toBe('read');
    expect(out.sandboxFor).toBe('app-1');
  });
  it('refuses an id the context does not cover, in the policy words', () => {
    expect(() => checkFetchWith(POLICY, '/a/api/case/c2/', 'GET', CTX)).toThrow(
      /names a case this app does not cover/,
    );
    expect(() =>
      checkFetchWith(POLICY, '/a/api/case/c1/?case_id=c9', 'GET', CTX),
    ).toThrow(/case_id=c9, which this app does not cover/);
  });
  it('refuses other origins, denied prefixes and unknown routes', () => {
    expect(() =>
      checkFetchWith(POLICY, 'https://evil.example/a/api/case/c1/', 'GET', CTX),
    ).toThrow(/can only reach HQ/);
    expect(() => checkFetchWith(POLICY, '/a/api/admin/x/', 'GET', CTX)).toThrow(
      /cannot be reached/,
    );
    expect(() => checkFetchWith(POLICY, '/labs/workflow/', 'GET', CTX)).toThrow(
      /cannot be reached/,
    );
  });
  it('checks and canonicalises a body, and scopes a write', () => {
    const out = checkFetchWith(
      POLICY,
      '/a/api/submit/',
      'POST',
      CTX,
      '{"domain":"demo",  "x":1}',
    );
    expect(out.body).toBe('{"domain":"demo","x":1}');
    expect(out.gate).toBe('effect');
    expect(out.href).toContain('domain=demo');
    expect(() =>
      checkFetchWith(POLICY, '/a/api/submit/', 'POST', CTX, '{"domain":"x"}'),
    ).toThrow(/wrong project/);
    expect(() =>
      checkFetchWith(POLICY, '/a/api/submit/', 'POST', CTX, '[1]'),
    ).toThrow(/JSON object/);
  });
});
