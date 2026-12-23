/**
 * Connect Web's form player: a CommCare app (the opportunity's learn or deliver app) run in the
 * browser on Formplayer, through labs (api.ts). It draws CommCare Android 2.65's own screens, as a
 * worker sees them after opening the app from Connect: the CommCare home screen (Start, View Job
 * Status, Sync with Server, Log out of CommCare) → menus → case list → case details → form →
 * submit. Styles: static/connect_web/connect-default/commcare.css; screens: Screens.tsx; questions:
 * Questions.tsx.
 *
 * Layout choice: **one screen per question, as on the phone** (FormEntryActivity), with a
 * field-list group as one screen, CommCare's navigation band (✕ / ‹, the progress bar, › and
 * FINISH) and a final "end of the form" screen. "Show all questions" (in the ⋮ menu) switches to
 * one scrolling page for anyone who prefers it (remembered on this device). See
 * connect_web/README.md.
 */

import React, {
  useCallback,
  useEffect,
  useMemo,
  useReducer,
  useRef,
  useState,
} from 'react';

import { ApiError, EngineClient, opportunityUrl, preparePhoto } from './api';
import type { PlayerConfig } from './api';
import { Icon } from './connect-default/Icon';
import { storeBaseline } from './progress';
import { languageName } from './text';
import { MAP_CASES, TilesContext, useTiles } from './maps';
import { MediaContext, mediaResolver } from './media';
import { BusyContext, NodeView, RepeatView } from './Questions';
import type { QuestionHandlers } from './Questions';
import {
  CaseDetailScreen,
  CaseListScreen,
  CcDialog,
  CcToolbar,
  Drawable,
  HomeScreen,
  MenuScreen,
  Notification,
  Skeleton,
  Toast,
} from './Screens';
import type { HomeInfo, OverflowItem } from './Screens';
import type { EntityList, FormAction, FormState, Screen } from './state';
import {
  CASES_PER_PAGE,
  caseParam,
  familyMissText,
  familyParam,
  findFamilyCase,
  currentIndex,
  locateCase,
  formReducer,
  pagesOf,
  screenFromNavigation,
} from './state';
import {
  UNSUPPORTED_WIDGETS,
  collectAnswers,
  isRequired,
  metaLocation,
  missingRequired,
  questions,
  widgetFor,
} from './tree';
import type { Answer, FormNode, Page } from './tree';

const MODE_KEY = 'cw-player-mode';

/** CommCare's home screen is the player's first screen; the rest are Formplayer's. */
export type PlayerScreen = Screen | { kind: 'home' };

// ---------------------------------------------------------------------------
// Surfaces: another look over the same player
// ---------------------------------------------------------------------------

/**
 * What a surface's shell gets from the player (`PlayerSkin.Shell`): the screen Formplayer's last
 * answer puts us on, and the player's own navigation. The shell only draws; every request, the
 * history and the form's state machine stay here, shared with the default surface.
 */
export interface PlayerShellProps {
  config: PlayerConfig;
  screen: PlayerScreen;
  busy: boolean;
  online: boolean;
  toast: string;
  setToast: (message: string) => void;
  /** Whether Back has a screen of the app's to go to (else it leaves the app). */
  canGoBack: boolean;
  go: (
    selections: string[],
    extra?: Record<string, unknown>,
    options?: { push?: boolean; search?: string },
  ) => Promise<Screen | null>;
  back: () => void;
  openCase: (
    selections: string[],
    caseId: string,
    title: string,
    hasDetails: boolean,
  ) => Promise<void>;
  /** Ask again for what failed (an error screen's "Try again"). */
  retry: () => void;
  sync: () => void;
  /** The app's root menu, from the start. */
  restart: () => void;
  /** The form on the form screen, drawn by the surface's `Form` (`context` reaches it as is). */
  renderForm: (context?: Record<string, unknown>) => React.ReactNode;
  /** On a case list: its first `MAP_CASES` cases with the same search, for a map (maps.tsx). */
  loadAll?: () => Promise<EntityList>;
  headingRef: React.RefObject<HTMLHeadingElement>;
}

/** What a surface's form view gets: the form's state and the player's handlers for it. */
export interface FormViewProps {
  config: PlayerConfig;
  context: Record<string, unknown>;
  state: FormState;
  pages: Page[];
  index: number;
  page: Page | undefined;
  /** The group label over the current screen (form_entry_group_label). */
  label: string;
  atStart: boolean;
  lastPage: boolean;
  /** 0..100, as the default surface's progress bar. */
  progress: number;
  errorCount: number;
  saving: number;
  busy: boolean;
  banner: null | { message: string; retry?: () => void; sessionGone?: boolean };
  blocking: FormNode[];
  submitError: string;
  handlers: QuestionHandlers;
  dispatch: (action: FormAction) => void;
  /** Save what is being typed, then the next screen (or the end). */
  next: () => Promise<void>;
  /** Check, find the location and submit (as FINISH does). */
  startSubmit: () => Promise<void>;
  /** The location couldn't be found: why, and the two ways on. */
  gps: GpsPrompt;
  clearGps: () => void;
  submitWithoutLocation: () => void;
  changeLang: (lang: string) => void;
  /** Leave the form without saving (after the surface has asked). */
  exit: () => void;
  restart: () => void;
  headingRef: React.RefObject<HTMLHeadingElement>;
}

/** A surface's look for the player (connect-web.tsx picks it by `config.surface`). */
export interface PlayerSkin {
  /** Open on the app's root menu rather than CommCare's home screen. */
  startAtMenu?: boolean;
  /** Honour `?family=<Connect family key>&name=`: open that family's case form (family_cases.py). */
  opensFamilies?: boolean;
  Shell: React.ComponentType<PlayerShellProps>;
  Form: React.ComponentType<FormViewProps>;
}

/** android_translatable_strings.txt sync.success.synced */
const SYNC_OK = 'Sync Successful! Your information is up to date.';

function useOnline() {
  const [online, setOnline] = useState(
    typeof navigator === 'undefined' ? true : navigator.onLine !== false,
  );
  useEffect(() => {
    const on = () => setOnline(true);
    const off = () => setOnline(false);
    window.addEventListener('online', on);
    window.addEventListener('offline', off);
    return () => {
      window.removeEventListener('online', on);
      window.removeEventListener('offline', off);
    };
  }, []);
  return online;
}

function useFocusOnChange<T extends HTMLElement>(key: unknown) {
  const ref = useRef<T>(null);
  const first = useRef(true);
  useEffect(() => {
    if (first.current) {
      first.current = false;
      return;
    }
    ref.current?.focus({ preventScroll: false });
    window.scrollTo({ top: 0 });
  }, [key]);
  return ref;
}

function errorScreen(e: unknown): Screen {
  if (e instanceof ApiError)
    return {
      kind: 'error',
      message: e.message,
      code: e.code,
      retryable: e.retryable || e.isNetwork,
    };
  return {
    kind: 'error',
    message: 'Something went wrong. Please try again.',
    code: 'CLIENT',
    retryable: true,
  };
}

/** A whole number from a data attribute, or null. */
function count(v: string | undefined): number | null {
  if (!v || !/^\d+$/.test(v.trim())) return null;
  return Number(v.trim());
}

/** The home screen's job card (form_entry.html's `#cw-cc-home` data attributes), if the page has it. */
export function readHomeInfo(): HomeInfo {
  if (typeof document === 'undefined') return {};
  const el = document.getElementById('cw-cc-home');
  if (!el) return {};
  const d = el.dataset;
  const info: HomeInfo = {};
  if (d.name) info.name = d.name;
  if (d.description) info.description = d.description;
  if (d.endDate) info.endDate = d.endDate;
  if (d.user) info.user = d.user;
  info.visitsRow = d.visitsRow === '1';
  info.dailyMax = count(d.dailyMax);
  info.visitsToday = count(d.visitsToday);
  return info;
}

const syncKey = (config: PlayerConfig) =>
  `cw-cc-synced:${config.opportunityId}:${config.appKind}`;

function readSynced(config: PlayerConfig): number | null {
  try {
    const v = Number(localStorage.getItem(syncKey(config)));
    return Number.isFinite(v) && v > 0 ? v : null;
  } catch {
    return null;
  }
}

function storeSynced(config: PlayerConfig, when: number) {
  try {
    localStorage.setItem(syncKey(config), String(when));
  } catch {
    /* private mode */
  }
}

/** The player, with the app's media (images, audio, video) resolved through labs (`media.tsx`). */
export function Player(props: {
  config: PlayerConfig;
  client?: EngineClient;
  /** Another surface's look (connect-web.tsx); without it, CommCare Android's screens. */
  skin?: PlayerSkin;
}) {
  const media = useMemo(
    () => mediaResolver(props.config.api?.media),
    [props.config],
  );
  const tiles = useTiles(props.config.mapboxToken);
  return (
    <MediaContext.Provider value={media}>
      <TilesContext.Provider value={tiles}>
        <PlayerScreens {...props} />
      </TilesContext.Provider>
    </MediaContext.Provider>
  );
}

function PlayerScreens({
  config,
  client: injected,
  skin,
}: {
  config: PlayerConfig;
  client?: EngineClient;
  skin?: PlayerSkin;
}) {
  const client = useMemo(
    () => injected || new EngineClient(config),
    [injected, config],
  );
  // A link to one case (`?case=`) goes straight to it; otherwise the app opens on its home screen.
  const [screen, setScreen] = useState<PlayerScreen>(() =>
    (typeof window !== 'undefined' && caseParam(window.location.search)) ||
    skin?.startAtMenu
      ? { kind: 'loading', label: 'Opening the app…' }
      : { kind: 'home' },
  );
  const [busy, setBusy] = useState(false);
  const [toast, setToast] = useState<string>('');
  // Shown like a toast, but for as long as the player waits for Formplayer to start.
  const [starting, setStarting] = useState<string>('');
  useEffect(() => {
    client.onStarting = setStarting;
  }, [client]);
  const [lastSync, setLastSync] = useState<number | null>(() =>
    readSynced(config),
  );
  const [homeInfo, setHomeInfo] = useState<HomeInfo>(readHomeInfo);
  const history = useRef<
    Array<{ selections: string[]; extra?: Record<string, unknown> }>
  >([]);
  const lastRequest = useRef<() => Promise<void>>(async () => undefined);
  // The root menu, asked for while the home screen shows, so Start opens it at once.
  const rootFetch = useRef<Promise<any> | null>(null);
  const online = useOnline();
  const headingRef = useFocusOnChange<HTMLHeadingElement>(screen);

  const markSynced = useCallback(() => {
    const now = Date.now();
    storeSynced(config, now);
    setLastSync(now);
  }, [config]);

  const go = useCallback(
    async (
      selections: string[],
      extra: Record<string, unknown> = {},
      {
        push = true,
        search = '',
        fetched,
      }: { push?: boolean; search?: string; fetched?: Promise<any> } = {},
    ): Promise<Screen | null> => {
      const shown: { screen: Screen | null } = { screen: null };
      let pending = fetched;
      const run = async () => {
        setBusy(true);
        try {
          // A prefetched answer is used once; a retry asks again.
          const ask = pending;
          pending = undefined;
          const resp = await (ask || client.navigate(selections, extra));
          const next = screenFromNavigation(resp, selections, search);
          shown.screen = next;
          if (push && next.kind !== 'error') {
            const sel =
              'selections' in next
                ? next.selections
                : next.kind === 'form'
                  ? next.form.selections
                  : selections;
            const top = history.current[history.current.length - 1];
            if (!top || top.selections.join('/') !== sel.join('/'))
              history.current.push({ selections: sel, extra });
            else
              history.current[history.current.length - 1] = {
                selections: sel,
                extra,
              };
          }
          setScreen(next);
        } catch (e) {
          setScreen(errorScreen(e));
        } finally {
          setBusy(false);
        }
      };
      lastRequest.current = run;
      await run();
      return shown.screen;
    },
    [client],
  );

  /** A case's details (or, for a list without details, straight on), as tapping its row does. */
  const openCase = useCallback(
    async (
      selections: string[],
      caseId: string,
      title: string,
      hasDetails: boolean,
    ) => {
      if (!hasDetails) {
        void go([...selections, caseId]);
        return;
      }
      setBusy(true);
      try {
        const resp = await client.details([...selections, caseId]);
        const details = Array.isArray(resp?.details)
          ? resp.details
          : Array.isArray(resp?.entityDetailList)
            ? resp.entityDetailList
            : [];
        history.current.push({ selections: [...selections, caseId] });
        setScreen({ kind: 'detail', selections, caseId, title, details });
      } catch (e) {
        setScreen(errorScreen(e));
      } finally {
        setBusy(false);
      }
    },
    [client, go],
  );

  useEffect(() => {
    // The first navigation of a page load: labs resyncs the worker's cases first if it hasn't
    // lately (connect_web README, "Restore freshness").
    const search = typeof window === 'undefined' ? '' : window.location.search;
    const wanted = caseParam(search);
    // `?family=` (a surface that opts in: Aiki's "Start visit"): labs names the family's case.
    const family = !wanted && skin?.opensFamilies ? familyParam(search) : null;
    if (!wanted && !family && skin?.startAtMenu) {
      // A surface without CommCare's home screen opens on the root menu.
      history.current = [];
      void go([], { start: true }).then((shown) => {
        if (shown && shown.kind !== 'error' && !readSynced(config))
          markSynced();
      });
      return;
    }
    if (!wanted && !family) {
      // CommCare's home screen shows first; the root menu is asked for behind it.
      const ask = client.navigate([], { start: true });
      ask.then(
        () => {
          if (!readSynced(config)) markSynced();
        },
        () => undefined,
      );
      rootFetch.current = ask;
      return;
    }
    // `?case=<id>` (a work area tapped on the Deliver tab's map): find the case list that holds
    // it, then show that case as if its row had been tapped.
    void (async () => {
      setBusy(true);
      let root: any;
      try {
        root = await client.navigate([], { start: true });
      } catch (e) {
        setBusy(false);
        setScreen(errorScreen(e));
        return;
      }
      history.current = [{ selections: [] }];
      let caseId = wanted;
      if (family) {
        setScreen({
          kind: 'loading',
          label: `Finding ${family.name || 'the family'} in the app…`,
        });
        caseId = await findFamilyCase(client, family);
        if (!caseId) {
          setBusy(false);
          setScreen(screenFromNavigation(root, []));
          setToast(familyMissText(family));
          return;
        }
      }
      if (!caseId) {
        setBusy(false);
        return;
      }
      setScreen({ kind: 'loading', label: 'Finding that case in the app…' });
      const path = await locateCase(
        (sel, extra) => client.navigate(sel, extra),
        caseId,
        root,
      );
      setBusy(false);
      if (!path) {
        setScreen(screenFromNavigation(root, []));
        setToast(
          family
            ? familyMissText(family)
            : "That case isn't in any of this app's case lists.",
        );
        return;
      }
      const list = await go(path);
      if (list?.kind !== 'cases') return;
      // A family's visit: straight on to its form, as tapping the row and then "Start visit" does.
      if (family) await go([...list.selections, caseId]);
      else
        await openCase(
          list.selections,
          caseId,
          list.title,
          list.list.hasDetails !== false,
        );
    })();
  }, [go, client, openCase, config, markSynced, skin]);

  // The job card's visits row (StandardHomeActivityUIController.updateConnectJobProgress): the page
  // brings today's count when labs held the delivery progress; otherwise it is read once the home
  // screen is up (an effect runs after paint), beside the root menu's fetch, never before either.
  useEffect(() => {
    if (!homeInfo.visitsRow || homeInfo.visitsToday != null) return;
    let live = true;
    client.progress().then(
      (p) => {
        const today = p?.deliver?.today;
        if (live && typeof today === 'number')
          setHomeInfo((info) => ({ ...info, visitsToday: today }));
      },
      () => undefined, // no count, no row: the card is still the card
    );
    return () => {
      live = false;
    };
  }, [client, homeInfo.visitsRow, homeInfo.visitsToday]);

  /** Start: the root menu (StandardHomeActivity.enterRootModule). */
  const startApp = useCallback(() => {
    const fetched = rootFetch.current || undefined;
    rootFetch.current = null;
    history.current = [];
    setScreen({ kind: 'loading', label: 'Opening the app…' });
    void go([], { start: true }, { fetched });
  }, [go]);

  const leave = useCallback(() => {
    window.location.href = opportunityUrl(config);
  }, [config]);

  const back = useCallback(() => {
    history.current.pop();
    const prev = history.current[history.current.length - 1];
    if (!prev) {
      // Up from the app's root menu is CommCare's home screen, as on the phone.
      history.current = [];
      setScreen({ kind: 'home' });
      return;
    }
    void go(prev.selections, {}, { push: false });
  }, [go]);

  const sync = async () => {
    setBusy(true);
    try {
      await client.sync();
      markSynced();
      setToast(SYNC_OK);
      if (screen.kind !== 'home') {
        const top = history.current[history.current.length - 1];
        await go(top ? top.selections : [], {}, { push: false });
      } else {
        // The root menu asked for before the sync is stale now.
        rootFetch.current = null;
      }
    } catch (e) {
      setToast(e instanceof ApiError ? e.message : 'Sync failed.');
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(() => setToast(''), 4000);
    return () => clearTimeout(t);
  }, [toast]);

  const title =
    screen.kind === 'form'
      ? screen.form.title
      : 'title' in screen && screen.title
        ? screen.title
        : config.appName;

  if (skin) {
    const Shell = skin.Shell;
    return (
      <Shell
        config={config}
        screen={screen}
        busy={busy}
        online={online}
        toast={toast || starting}
        setToast={setToast}
        canGoBack={history.current.length > 1}
        go={go}
        back={back}
        openCase={openCase}
        retry={() => void lastRequest.current()}
        sync={() => void sync()}
        restart={startApp}
        headingRef={headingRef}
        loadAll={
          screen.kind === 'cases'
            ? () =>
                client.navigate(screen.selections, {
                  search_text: screen.search || undefined,
                  offset: 0,
                  cases_per_page: MAP_CASES,
                })
            : undefined
        }
        renderForm={(context = {}) =>
          screen.kind === 'form' ? (
            <FormScreen
              key={screen.form.sessionId}
              initial={screen.form}
              client={client}
              config={config}
              busy={busy}
              onExit={back}
              onRestart={() =>
                void go(screen.form.selections, {}, { push: false })
              }
              onSubmitted={(message) =>
                setScreen({ kind: 'submitted', message })
              }
              skin={skin}
              context={context}
            />
          ) : null
        }
      />
    );
  }

  const offline = !online && (
    <div
      role="status"
      className="cc-banner-msg cc-banner-msg--warn"
      data-testid="cw-offline"
    >
      You're offline. Answers can't be saved until the connection is back.
    </div>
  );

  // The action bar for the screens that don't draw their own (the case list and the form do).
  const toolbar =
    screen.kind === 'home' ? (
      <CcToolbar
        title={config.appName}
        nav="drawer"
        busy={busy}
        overflow={[{ label: 'Sync with Server', onSelect: () => void sync() }]}
      />
    ) : screen.kind === 'cases' || screen.kind === 'form' ? null : (
      <CcToolbar
        title={screen.kind === 'submitted' ? config.appName : title}
        nav={
          screen.kind === 'loading' || screen.kind === 'submitted'
            ? 'none'
            : 'back'
        }
        onNav={back}
        busy={busy && screen.kind !== 'loading'}
      />
    );

  return (
    <div
      className={`cc-player${screen.kind === 'form' ? ' cc-player--white' : ''}`}
      data-testid="cw-player"
      data-screen={screen.kind}
    >
      {toolbar}
      <h2 ref={headingRef} tabIndex={-1} className="cc-sr">
        {title}
      </h2>
      {offline}

      {screen.kind === 'home' && (
        <HomeScreen
          info={{ name: config.opportunityName, ...homeInfo }}
          lastSync={lastSync}
          busy={busy}
          onStart={startApp}
          onJobStatus={leave}
          onSync={() => void sync()}
          onLogout={leave}
        />
      )}

      {screen.kind === 'loading' && <Skeleton label={screen.label} />}

      {screen.kind === 'error' && (
        <div className="cc-error" role="alert" data-testid="cw-player-error">
          <h2>
            {screen.code === 'ENGINE_NOT_CONFIGURED'
              ? "The form engine isn't configured"
              : "That didn't work"}
          </h2>
          <p>{screen.message}</p>
          <div className="cc-actions">
            {screen.retryable && (
              <button
                type="button"
                onClick={() => void lastRequest.current()}
                className="cc-outlined"
              >
                Try again
              </button>
            )}
            {history.current.length > 1 && (
              <button type="button" onClick={back} className="cc-outlined">
                Go back
              </button>
            )}
            <a href={opportunityUrl(config)} className="cc-outlined">
              Back to the opportunity
            </a>
          </div>
        </div>
      )}

      {screen.kind === 'menu' && (
        <>
          <Notification notice={screen.notice} />
          <MenuScreen
            commands={screen.commands}
            busy={busy}
            grid={screen.layoutStyle === 'grid'}
            onSelect={(i) => void go([...screen.selections, String(i)])}
          />
        </>
      )}

      {screen.kind === 'cases' && (
        <CaseListScreen
          title={screen.title || config.appName}
          list={screen.list}
          search={screen.search}
          busy={busy}
          notice={screen.notice}
          onBack={back}
          onSync={() => void sync()}
          onToast={setToast}
          onSearch={(text) =>
            void go(
              screen.selections,
              {
                search_text: text || undefined,
                offset: 0,
                cases_per_page: CASES_PER_PAGE,
              },
              { push: false, search: text },
            )
          }
          onPage={(page) =>
            void go(
              screen.selections,
              {
                search_text: screen.search || undefined,
                offset: page * CASES_PER_PAGE,
                cases_per_page: CASES_PER_PAGE,
              },
              { push: false, search: screen.search },
            )
          }
          onAction={(i) => void go([...screen.selections, `action ${i}`])}
          onOpen={(caseId) =>
            void openCase(
              screen.selections,
              caseId,
              screen.title,
              screen.list.hasDetails !== false,
            )
          }
          loadAll={() =>
            client.navigate(screen.selections, {
              search_text: screen.search || undefined,
              offset: 0,
              cases_per_page: MAP_CASES,
            })
          }
        />
      )}

      {screen.kind === 'detail' && (
        <CaseDetailScreen
          details={screen.details}
          busy={busy}
          onContinue={() => {
            history.current.pop();
            void go([...screen.selections, screen.caseId]);
          }}
        />
      )}

      {screen.kind === 'unsupported' && (
        <div
          className="cc-banner-msg cc-banner-msg--warn"
          data-testid="cw-unsupported-screen"
        >
          {screen.message}
        </div>
      )}

      {screen.kind === 'form' && (
        <FormScreen
          key={screen.form.sessionId}
          initial={screen.form}
          client={client}
          config={config}
          busy={busy}
          onExit={back}
          onRestart={() => void go(screen.form.selections, {}, { push: false })}
          onSubmitted={(message) => {
            setScreen({ kind: 'submitted', message });
          }}
        />
      )}

      {screen.kind === 'submitted' && (
        <Submitted message={screen.message} config={config} />
      )}

      <Toast message={toast || starting} />
    </div>
  );
}

function Submitted({
  message,
  config,
}: {
  message: string;
  config: PlayerConfig;
}) {
  const [seconds, setSeconds] = useState(4);
  useEffect(() => {
    if (seconds <= 0) {
      window.location.href = opportunityUrl(config, true);
      return;
    }
    const t = setTimeout(() => setSeconds((s) => s - 1), 1000);
    return () => clearTimeout(t);
  }, [seconds, config]);
  return (
    <div className="cc-done" role="status" data-testid="cw-submitted-screen">
      <span className="cc-done__tick" aria-hidden="true">
        <Icon name="md_check" size={44} />
      </span>
      {/* android_translatable_strings.txt form.entry.complete.save.success */}
      <p>Form successfully completed</p>
      {message && (
        <p style={{ color: 'var(--cwa-cc-neutral)', fontSize: 16 }}>
          {message}
        </p>
      )}
      <a href={opportunityUrl(config, true)} className="cc-outlined">
        Back to the opportunity
      </a>
    </div>
  );
}

// ---------------------------------------------------------------------------
// The form
// ---------------------------------------------------------------------------

export type GpsPrompt = null | { reason: string };

function locate(): Promise<GeolocationPosition> {
  return new Promise((resolve, reject) => {
    if (!('geolocation' in navigator)) {
      reject({ code: 0, message: "This browser can't share its location." });
      return;
    }
    navigator.geolocation.getCurrentPosition(resolve, reject, {
      enableHighAccuracy: true,
      timeout: 20000,
      maximumAge: 60000,
    });
  });
}

/** The group label over a screen (form_entry_group_label): its enclosing groups, then its own. */
export function groupLabel(page: Page | undefined): string {
  if (!page) return '';
  const parts = [...page.context];
  if (page.kind === 'group') {
    const own = (page.nodes[0]?.caption || '').trim();
    if (own) parts.push(own);
  }
  return parts.join(' > ');
}

function FormScreen({
  initial,
  client,
  config,
  busy,
  onExit,
  onRestart,
  onSubmitted,
  skin,
  context = {},
}: {
  initial: FormState;
  client: EngineClient;
  config: PlayerConfig;
  busy: boolean;
  onExit: () => void;
  onRestart: () => void;
  onSubmitted: (message: string) => void;
  skin?: PlayerSkin;
  context?: Record<string, unknown>;
}) {
  const [state, rawDispatch] = useReducer(formReducer, initial, (s) => ({
    ...s,
    mode: (typeof localStorage !== 'undefined' &&
    localStorage.getItem(MODE_KEY) === 'all'
      ? 'all'
      : 'paged') as 'paged' | 'all',
  }));
  // The reducer is pure, so the latest state can be known synchronously (after awaiting saves,
  // before React re-renders): Next and Submit read it from here.
  const latest = useRef(state);
  latest.current = state;
  const dispatch = useCallback((action: FormAction) => {
    latest.current = formReducer(latest.current, action);
    rawDispatch(action);
  }, []);
  const [saving, setSaving] = useState(0);
  const [banner, setBanner] = useState<null | {
    message: string;
    retry?: () => void;
    sessionGone?: boolean;
  }>(null);
  const [gps, setGps] = useState<GpsPrompt>(null);
  const [quitting, setQuitting] = useState(false);
  const [choosingLang, setChoosingLang] = useState(false);
  const [submitError, setSubmitError] = useState<string>('');
  const flushers = useRef(new Map<string, () => Promise<void>>());
  const previews = useRef(new Map<string, string>());
  const [, forcePreview] = useState(0);
  const dirty = useRef(false);

  const pages = pagesOf(state);
  const index = currentIndex(state);
  const page: Page | undefined = pages[index];
  const headingRef = useFocusOnChange<HTMLHeadingElement>(
    `${state.pageKey}|${state.review}`,
  );

  useEffect(() => {
    const warn = (e: BeforeUnloadEvent) => {
      if (!dirty.current) return;
      e.preventDefault();
      e.returnValue = '';
    };
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, []);

  useEffect(
    () => () => {
      previews.current.forEach((url) => URL.revokeObjectURL(url));
    },
    [],
  );

  const failed = useCallback((e: unknown, retry?: () => void) => {
    if (e instanceof ApiError && e.isSessionGone) {
      setBanner({ message: e.message, sessionGone: true });
    } else if (e instanceof ApiError) {
      setBanner({
        message: e.message,
        retry: e.retryable || e.isNetwork ? retry : undefined,
      });
    } else {
      setBanner({ message: "Your answer couldn't be saved.", retry });
    }
  }, []);

  const run = useCallback(
    async (op: () => Promise<any>, onOk: (resp: any) => void) => {
      setSaving((n) => n + 1);
      try {
        const resp = await op();
        setBanner(null);
        onOk(resp);
      } catch (e) {
        failed(e, () => void run(op, onOk));
      } finally {
        setSaving((n) => n - 1);
      }
    },
    [failed],
  );

  const handlers: QuestionHandlers = useMemo(
    () => ({
      answer: (ix: string, value: Answer) => {
        dirty.current = true;
        return run(
          () => client.answer(state.sessionId, ix, value),
          (resp) => dispatch({ type: 'answered', ix, resp }),
        );
      },
      photo: async (ix: string, file: File) => {
        dirty.current = true;
        let prepared;
        try {
          prepared = await preparePhoto(file, config.mediaMaxBytes);
        } catch (e) {
          dispatch({
            type: 'localError',
            ix,
            message:
              e instanceof ApiError
                ? e.message
                : "That photo couldn't be read.",
          });
          return;
        }
        await run(
          () =>
            client.answerMedia(
              state.sessionId,
              ix,
              prepared.blob,
              prepared.name,
            ),
          (resp) => {
            const old = previews.current.get(ix);
            if (old) URL.revokeObjectURL(old);
            previews.current.set(ix, URL.createObjectURL(prepared.blob));
            forcePreview((n) => n + 1);
            dispatch({ type: 'answered', ix, resp });
          },
        );
      },
      newRepeat: (ix: string) =>
        void run(
          () => client.newRepeat(state.sessionId, ix),
          (resp) => dispatch({ type: 'tree', resp }),
        ),
      deleteRepeat: (ix: string) =>
        void run(
          () => client.deleteRepeat(state.sessionId, ix),
          (resp) => dispatch({ type: 'tree', resp }),
        ),
      registerFlush: (ix, flush) => {
        if (flush) flushers.current.set(ix, flush);
        else flushers.current.delete(ix);
      },
      localError: (ix, message) =>
        dispatch({ type: 'localError', ix, message }),
      photoPreview: (ix) => previews.current.get(ix) || null,
    }),
    // Not `saving`: the handlers stay the same across saves (busy is BusyContext).
    [client, state.sessionId, run, config.mediaMaxBytes],
  );

  const flushAll = async () => {
    await Promise.all([...flushers.current.values()].map((f) => f()));
  };

  const next = async () => {
    await flushAll();
    dispatch({ type: 'next' });
  };

  const changeLang = (lang: string) =>
    void run(
      () => client.changeLocale(state.sessionId, lang),
      (resp) => dispatch({ type: 'lang', lang, resp }),
    );

  const setMode = (mode: 'paged' | 'all') => {
    try {
      localStorage.setItem(MODE_KEY, mode);
    } catch {
      /* private mode */
    }
    dispatch({ type: 'mode', mode });
  };

  const blocking = questions(state.tree).filter(
    (q) => isRequired(q) && UNSUPPORTED_WIDGETS.includes(widgetFor(q)),
  );

  const submit = async (location: string | null | undefined) => {
    setSubmitError('');
    dispatch({ type: 'submitting', value: true });
    try {
      // Connect hears about a submitted form only after HQ has it, so the progress read started
      // with the submit is still the "before" the opportunity page compares against.
      const baseline = client.progress().catch(() => null);
      const resp = await client.submit(
        state.sessionId,
        collectAnswers(latest.current.tree),
        location || null,
      );
      const before = await baseline;
      if (before) storeBaseline(config.opportunityId, before);
      if (resp.status === 'success') {
        dirty.current = false;
        onSubmitted(resp.submitResponseMessage || '');
        return;
      }
      if (resp.status === 'validation-error') {
        dispatch({ type: 'submitErrors', errors: resp.errors || {} });
        setSubmitError(
          'Some answers need attention before this form can be submitted.',
        );
        return;
      }
      dispatch({ type: 'submitting', value: false });
      if (resp.status === 'too-many-requests') {
        setSubmitError(
          'CommCare HQ is busy right now. Keep this page open and try again in a minute.',
        );
      } else if (resp.status === 'case-cycle-error') {
        setSubmitError(
          "This form would create a loop between cases, so CommCare HQ can't accept it. The app needs fixing.",
        );
      } else {
        const message =
          resp.notification?.message || 'CommCare HQ did not accept the form.';
        setSubmitError(`${message} Nothing was saved, so you can try again.`);
      }
    } catch (e) {
      dispatch({ type: 'submitting', value: false });
      if (e instanceof ApiError && e.isSessionGone)
        setBanner({ message: e.message, sessionGone: true });
      else
        setSubmitError(
          e instanceof ApiError
            ? e.message
            : 'The form could not be submitted. Try again.',
        );
    }
  };

  const startSubmit = async () => {
    await flushAll();
    // `review` refuses (and jumps to the first gap) if a required question is unanswered.
    dispatch({ type: 'review' });
    if (Object.keys(missingRequired(latest.current.tree)).length) return;
    try {
      const pos = await locate();
      await submit(metaLocation(pos.coords));
    } catch (err: any) {
      if (err instanceof ApiError) throw err;
      const reason =
        err && err.code === 1
          ? 'Location permission was refused.'
          : err && err.code === 3
            ? 'Finding the location took too long.'
            : "The location isn't available.";
      if (config.appKind === 'learn') {
        // A learn module doesn't need a location; don't make the worker deal with it.
        await submit(null);
      } else {
        setGps({ reason });
      }
    }
  };

  const paged = state.mode === 'paged';
  const atStart = paged && index === 0 && !state.review;
  const lastPage = paged && !state.review && index + 1 >= pages.length;
  // FormNavigationUI: completed / total questions (0 on the first), full at the end.
  const progress =
    !paged || state.review || !pages.length
      ? 100
      : Math.round((index / pages.length) * 100);
  const errorCount = Object.keys(state.errors).length;

  const quit = () => setQuitting(true);

  const overflow: OverflowItem[] = [];
  if (state.langs.length > 1)
    overflow.push({
      label: 'Change Language', // home.menu.locale.change
      onSelect: () => setChoosingLang(true),
    });
  overflow.push({
    label: paged ? 'Show all questions' : 'One question at a time',
    onSelect: () => setMode(paged ? 'all' : 'paged'),
    testId: 'cw-mode-toggle',
  });

  const finishing = state.review || !paged;
  const finishButton = finishing ? (
    <button
      type="button"
      className="cc-nav__finish"
      onClick={() => void startSubmit()}
      disabled={state.submitting || blocking.length > 0 || saving > 0}
      data-testid="cw-submit"
    >
      {/* form.entry.finish.button */}
      {state.submitting
        ? 'SUBMITTING…'
        : `FINISH${errorCount ? ` (${errorCount} to fix)` : ''}`}
      <Drawable name="ic_chevron_right" style={{ width: 8, height: 12 }} />
    </button>
  ) : lastPage ? (
    <button
      type="button"
      className="cc-nav__finish"
      onClick={() => void next()}
      disabled={state.submitting}
      data-testid="cw-next"
    >
      FINISH
      <Drawable name="ic_chevron_right" style={{ width: 8, height: 12 }} />
    </button>
  ) : null;

  // screen_form_entry.xml: nav_pane (✕ or ‹, nav_prog_bar, ›), then form_entry_group_label.
  const navBand = (
    <div className="cc-nav">
      {paged ? (
        <button
          type="button"
          className="cc-nav__btn cc-nav__btn--prev"
          onClick={() => (atStart ? quit() : dispatch({ type: 'back' }))}
          disabled={state.submitting}
          aria-label={atStart ? 'Leave the form' : 'Back'}
          data-testid="cw-prev"
        >
          {atStart ? (
            <Drawable
              name="icon_close_white"
              style={{ width: 14, height: 14 }}
            />
          ) : (
            <Drawable
              name="icon_chevron_left_white"
              style={{ width: 8, height: 12 }}
            />
          )}
        </button>
      ) : (
        <button
          type="button"
          className="cc-nav__btn cc-nav__btn--prev"
          onClick={quit}
          aria-label="Leave the form"
        >
          <Drawable name="icon_close_white" style={{ width: 14, height: 14 }} />
        </button>
      )}
      <div
        className="cc-nav__bar"
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={progress}
        aria-label="Progress through the form"
      >
        <span style={{ width: `${progress}%` }} />
      </div>
      <button
        type="button"
        className="cc-nav__btn cc-nav__btn--next"
        onClick={() => void next()}
        disabled={state.submitting || !paged || state.review || lastPage}
        aria-label="Next"
        data-testid={finishButton ? undefined : 'cw-next'}
      >
        <Drawable name="ic_chevron_right" style={{ width: 8, height: 12 }} />
      </button>
      {finishButton}
      <span className="cc-sr" aria-live="polite">
        {saving > 0 ? 'Saving…' : ''}
      </span>
    </div>
  );

  const label = paged && !state.review ? groupLabel(page) : '';

  if (skin) {
    const Form = skin.Form;
    return (
      <Form
        config={config}
        context={context}
        state={state}
        pages={pages}
        index={index}
        page={page}
        label={groupLabel(page)}
        atStart={atStart}
        lastPage={lastPage}
        progress={progress}
        errorCount={errorCount}
        saving={saving}
        busy={busy}
        banner={banner}
        blocking={blocking}
        submitError={submitError}
        handlers={handlers}
        dispatch={dispatch}
        next={next}
        startSubmit={startSubmit}
        gps={gps}
        clearGps={() => setGps(null)}
        submitWithoutLocation={() => {
          setGps(null);
          void submit(null);
        }}
        changeLang={changeLang}
        exit={() => {
          dirty.current = false;
          onExit();
        }}
        restart={onRestart}
        headingRef={headingRef}
      />
    );
  }

  return (
    <div className="cc-body" data-testid="cw-form" data-mode={state.mode}>
      <CcToolbar
        title={state.title || config.appName}
        nav="back"
        onNav={quit}
        busy={busy || saving > 0}
        overflow={overflow}
        below={
          <>
            {navBand}
            {label && <div className="cc-group">{label}</div>}
          </>
        }
      />

      <h2 ref={headingRef} tabIndex={-1} className="cc-sr">
        {state.review
          ? 'Ready to submit'
          : page
            ? `Question ${index + 1} of ${pages.length}`
            : 'Form'}
      </h2>

      {banner && (
        <div
          role="alert"
          className="cc-banner-msg"
          data-testid="cw-form-banner"
        >
          <p style={{ margin: '0 0 8px' }}>{banner.message}</p>
          {banner.retry && (
            <button
              type="button"
              onClick={banner.retry}
              className="cc-outlined"
            >
              Try again
            </button>
          )}
          {banner.sessionGone && (
            <button type="button" onClick={onRestart} className="cc-outlined">
              Start the form again
            </button>
          )}
        </div>
      )}

      {blocking.length > 0 && (
        <div className="cc-banner-msg cc-banner-msg--warn">
          This form has a required question the web can't capture yet (
          {blocking.map((q) => q.caption).join(', ')}), so it can't be submitted
          here.
        </div>
      )}

      {submitError && (
        <div
          role="alert"
          className="cc-banner-msg"
          data-testid="cw-submit-error"
        >
          {submitError}
        </div>
      )}

      <div className={`cc-pane${paged ? '' : ' cc-pane--all'}`}>
        {paged && state.review ? (
          <Review
            state={state}
            pages={pages}
            onGoto={(i) => dispatch({ type: 'goto', index: i })}
          />
        ) : (
          <BusyContext.Provider value={saving > 0}>
            {paged ? (
              page ? (
                <PageBody page={page} state={state} handlers={handlers} />
              ) : null
            ) : (
              pages.map((p) => (
                <PageBody
                  key={p.key}
                  page={p}
                  state={state}
                  handlers={handlers}
                  showLabel
                />
              ))
            )}
          </BusyContext.Provider>
        )}
        {!paged && (
          <Review
            state={state}
            pages={pages}
            onGoto={() => undefined}
            compact
          />
        )}
      </div>

      {quitting && (
        // choice_dialog_view.xml: quit_form_title, do_not_exit, do_not_save (strings.xml)
        <CcDialog
          title="Exit Form?"
          onCancel={() => setQuitting(false)}
          testId="cw-exit-dialog"
        >
          <button
            type="button"
            className="cc-dialog__choice"
            onClick={() => setQuitting(false)}
          >
            <span className="cc-dialog__choice-icon" aria-hidden="true">
              <svg width="14" height="24" viewBox="0 0 14 24">
                <path
                  d="M2 2l10 10-10 10"
                  fill="none"
                  stroke="#3843d0"
                  strokeWidth="2.2"
                />
              </svg>
            </span>
            <span className="cc-dialog__choice-text">STAY IN FORM</span>
          </button>
          <button
            type="button"
            className="cc-dialog__choice"
            onClick={() => {
              dirty.current = false;
              setQuitting(false);
              onExit();
            }}
            data-testid="cw-exit-without-saving"
          >
            <span className="cc-dialog__choice-icon" aria-hidden="true">
              <Drawable
                name="icon_exit_form"
                style={{ width: 26, height: 26 }}
              />
            </span>
            <span className="cc-dialog__choice-text">EXIT WITHOUT SAVING</span>
          </button>
        </CcDialog>
      )}

      {choosingLang && (
        <CcDialog
          title="Choose your Language" // home.menu.locale.select
          onCancel={() => setChoosingLang(false)}
        >
          {state.langs.map((l) => (
            <button
              key={l}
              type="button"
              className="cc-dialog__choice"
              aria-pressed={l === state.lang}
              onClick={() => {
                setChoosingLang(false);
                changeLang(l);
              }}
            >
              <span
                className="cc-dialog__choice-text"
                style={{ textTransform: 'none', textAlign: 'left', padding: 0 }}
              >
                {languageName(l)}
                {l === state.lang ? ' ✓' : ''}
              </span>
            </button>
          ))}
        </CcDialog>
      )}

      {gps && (
        <CcDialog
          title="No location for this visit"
          onCancel={() => setGps(null)}
          testId="cw-gps-prompt"
        >
          <p className="cc-dialog__body">
            {gps.reason} Without it, the opportunity may flag this visit as “GPS
            missing”. Allow location for this site and try again, or submit
            without it.
          </p>
          <div className="cc-dialog__buttons">
            <button
              type="button"
              onClick={() => {
                setGps(null);
                void submit(null);
              }}
            >
              Submit without location
            </button>
            <button
              type="button"
              onClick={() => {
                setGps(null);
                void startSubmit();
              }}
            >
              Try again
            </button>
          </div>
        </CcDialog>
      )}
    </div>
  );
}

export function PageBody({
  page,
  state,
  handlers,
  showLabel = false,
}: {
  page: Page;
  state: FormState;
  handlers: QuestionHandlers;
  /** On the all-questions page each screen carries its own group label. */
  showLabel?: boolean;
}) {
  const label = showLabel ? groupLabel(page) : '';
  return (
    <div data-page={page.key}>
      {label && <div className="cc-group">{label}</div>}
      {page.kind === 'repeat' ? (
        <RepeatView
          nodes={page.nodes}
          errors={state.errors}
          handlers={handlers}
        />
      ) : page.kind === 'group' ? (
        page.nodes.map((g) => (
          <section key={g.ix} aria-label={g.caption || undefined}>
            {/* The group's caption is the screen's group label (form_entry_group_label). */}
            {(g.children || []).map((child) => (
              <NodeView
                key={child.ix}
                node={child}
                errors={state.errors}
                handlers={handlers}
              />
            ))}
          </section>
        ))
      ) : (
        page.nodes.map((n) => (
          <NodeView
            key={n.ix}
            node={n}
            errors={state.errors}
            handlers={handlers}
          />
        ))
      )}
    </div>
  );
}

function Review({
  state,
  pages,
  onGoto,
  compact = false,
}: {
  state: FormState;
  pages: Page[];
  onGoto: (i: number) => void;
  compact?: boolean;
}) {
  const errorIx = Object.keys(state.errors);
  const withErrors = pages
    .map((p, i) => ({ p, i }))
    .filter(({ p }) => questions(p.nodes).some((q) => errorIx.includes(q.ix)));
  if (compact) {
    return errorIx.length ? (
      <p className="cc-banner-msg">
        {errorIx.length} answer{errorIx.length > 1 ? 's need' : ' needs'}{' '}
        attention above.
      </p>
    ) : null;
  }
  return (
    <div className="cc-end" data-testid="cw-review">
      <p>You've reached the end of the form.</p>
      <p
        style={{
          color: 'var(--cwa-cc-neutral)',
          fontSize: 16,
          lineHeight: '22px',
        }}
      >
        FINISH sends it to CommCare HQ with this device's location, as the phone
        app does. Go back (‹) to check your answers first.
      </p>
      {withErrors.map(({ p, i }) => (
        <button
          key={p.key}
          type="button"
          onClick={() => onGoto(i)}
          className="cc-end__fix"
        >
          <span style={{ flex: 1, minWidth: 0 }}>
            {questions(p.nodes).find((q) => errorIx.includes(q.ix))?.caption ||
              `Question ${i + 1}`}
          </span>
          <span>FIX</span>
        </button>
      ))}
    </div>
  );
}
