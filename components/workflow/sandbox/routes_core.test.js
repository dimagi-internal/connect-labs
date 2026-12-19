// Labs' allowlist runs on the shared workspace core's route engine
// (components/workspace_core/sandbox/routeEngine.ts): one RouteError class, so
// host.ts's catch still turns every refusal into a BridgeError.
import { describe, it, expect } from 'vitest';
import {
  RouteError,
  checkFetchWith,
} from '../../workspace_core/sandbox/routeEngine';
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

describe("labs' route policy on the core engine", () => {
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
