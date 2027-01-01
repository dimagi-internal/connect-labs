// A data space's artifacts on the Data page: listed, drawn in the sandbox, deleted. Joined to the
// page by data.js.
window.LabsDataParts = window.LabsDataParts || {};
window.LabsDataParts.artifacts = function (page) {
  'use strict';
  const {
    $,
    cfg,
    changeList,
    el,
    emptyLine,
    getJson,
    openTab,
    post,
    revealCanvas,
    savedRow,
    selectionBody,
    space,
    spaceApi,
  } = page;

  // ---- artifacts: small labs pages kept in the space ---------------------------
  // JSX render code and the named queries it reads (labsdata/models.py SpaceArtifact),
  // drawn ONLY in the workflow sandbox: the opaque-origin frame workflows and pages draw
  // in (components/workflow/sandbox/artifact.tsx, published by the space-artifact bundle
  // as window.LabsArtifact). This page never compiles or runs an artifact's code: it asks
  // labs to run the queries over the space, as the person, and hands the frame the rows.

  let spaceArtifacts = [];
  let artifactsLoading = Promise.resolve();

  function loadSpaceArtifacts() {
    artifactsLoading = fetchSpaceArtifacts();
    return artifactsLoading;
  }

  async function fetchSpaceArtifacts() {
    const box = $('ex-artifacts');
    if (!space || !box) return;
    try {
      const data = await getJson(spaceApi(space.id, 'artifacts/'));
      spaceArtifacts = data.artifacts || [];
      box.replaceChildren();
      if (!spaceArtifacts.length) {
        box.append(
          emptyLine(
            'None yet. Ask the agent for a small dashboard over this space, then save it here.',
          ),
        );
        return;
      }
      spaceArtifacts.forEach((a) =>
        box.append(
          savedRow(a, {
            onOpen: (item) => openSpaceArtifact(item.id),
            onDelete: deleteSpaceArtifact,
            versions: a.versions,
            onOpenVersion: openSpaceArtifact,
            title: `Reads ${(a.queries || []).map((q) => q.name).join(', ')}`,
            what: 'artifact',
            idAttr: 'data-artifact-id',
          }),
        ),
      );
    } catch (e) {
      box.replaceChildren(
        emptyLine(e.message || 'Could not load the artifacts.'),
      );
    }
  }

  // An artifact of this space, any version: {id, name, version}.
  function findSpaceArtifact(id) {
    for (const a of spaceArtifacts) {
      const v = (a.versions || []).find((x) => x.id === id);
      if (v) return { ...v, name: a.name };
      if (a.id === id) return a;
    }
    return null;
  }

  // The sandbox host, once its bundle has loaded (deferred); refused when it never does.
  const HOST_WAIT_MS = 20000;
  let artifactHost = null;
  function whenArtifactHost() {
    if (window.LabsArtifact) return Promise.resolve(window.LabsArtifact);
    if (!artifactHost)
      artifactHost = new Promise((resolve, reject) => {
        const timer = setTimeout(() => {
          artifactHost = null;
          reject(
            new Error(
              'The sandbox that draws artifacts did not load. Reload the page.',
            ),
          );
        }, HOST_WAIT_MS);
        document.addEventListener(
          'labs-artifact:ready',
          () => {
            clearTimeout(timer);
            resolve(window.LabsArtifact);
          },
          { once: true },
        );
      });
    return artifactHost;
  }

  // Draw an artifact into `box` in the sandbox's frame: its code and its rows, nothing else.
  async function drawArtifact(tab, box, artifact, results) {
    if (!cfg.sandbox) {
      box.replaceChildren(
        el(
          'div',
          { class: 'ex-error' },
          'Artifacts are drawn only in the page sandbox, which is switched off on this server.',
        ),
      );
      return false;
    }
    let host;
    try {
      host = await whenArtifactHost();
    } catch (e) {
      box.replaceChildren(el('div', { class: 'ex-error' }, e.message));
      return false;
    }
    if (!box.isConnected) return false; // its tab was closed meanwhile
    box.replaceChildren();
    const mounted = host.mount(box, {
      labsOrigin: cfg.sandbox.origin || window.location.origin,
      artifact,
      results,
      space: space ? { id: space.id, name: space.name } : null,
      pageUrl: window.location.href,
    });
    tab.destroy = () => mounted.destroy();
    return true;
  }

  // What failed, by query name and code only: a database error can quote a value.
  function failedQueries(results) {
    return Object.entries(results || {})
      .filter(([, r]) => r && r.error)
      .map(([name, r]) => ({ query: name, error: r.error.code || 'failed' }));
  }

  // A tab for an artifact: its head (name, the queries it reads, Save for a draft), then
  // the frame. `run` fetches {artifact, results}; `consent`, when set, is a question the
  // person answers before the frame is drawn.
  async function openArtifactTab({ kind, title, queries, run, onSave }) {
    const tab = openTab(kind, title);
    const reads = el('details', {});
    const showQueries = (list) =>
      reads.replaceChildren(
        el(
          'summary',
          { class: 'px-3 py-1 text-xs ex-muted' },
          `Reads ${list.map((q) => q.name).join(', ') || '…'}`,
        ),
        ...list.map((q) =>
          el('pre', { class: 'ex-pane-sql' }, `-- ${q.name}\n${q.sql}`),
        ),
      );
    const box = el(
      'div',
      { class: 'ex-artifact-frame' },
      el('p', { class: 'text-sm ex-muted px-3 py-2' }, 'Running its queries…'),
    );
    tab.pane.append(
      el(
        'div',
        { class: 'ex-card' },
        el(
          'div',
          { class: 'ex-pane-head' },
          el('h2', {}, tab.title),
          onSave
            ? el(
                'button',
                { type: 'button', class: 'ex-btn ghost', onclick: onSave },
                'Save…',
              )
            : '',
        ),
        reads,
        box,
      ),
    );
    showQueries(queries);
    revealCanvas();
    let out;
    try {
      out = await run();
      // A saved version says what it reads itself.
      if (out.artifact && Array.isArray(out.artifact.queries))
        showQueries(out.artifact.queries);
    } catch (e) {
      box.replaceChildren(
        el(
          'div',
          { class: 'ex-error' },
          e.message || 'Its queries could not run.',
        ),
      );
      return { ok: false, tab: tab.id, error: e.error || 'artifact_failed' };
    }
    const failed = failedQueries(out.results);
    if (failed.length) {
      // Above the frame, with each reason: a failed query reaches the artifact as no rows,
      // which its code draws as an empty table, and that reads as the data being gone.
      const all = failed.length === Object.keys(out.results).length;
      box.before(
        el(
          'div',
          { class: 'ex-error mx-3 my-2', 'data-testid': 'artifact-failed' },
          ...failed.map((f) =>
            el(
              'p',
              {},
              `${f.query}: ${out.results[f.query].error.message || 'the query failed.'}`,
            ),
          ),
          el(
            'p',
            {},
            all
              ? 'So there is nothing to draw. This does not mean there is no data.'
              : 'The rest is drawn below. An empty table there does not mean there is no data.',
          ),
        ),
      );
      if (all) {
        box.replaceChildren();
        return {
          ok: false,
          tab: tab.id,
          error: failed[0].error,
          failed,
        };
      }
    }
    const draw = () => drawArtifact(tab, box, out.artifact, out.results);
    if (out.consent) {
      // An agent's draft over production data: its code is the agent's, and what the
      // frame is handed can leave it (the sandbox's stated residual risk), so the person
      // draws it, not the agent.
      box.replaceChildren(
        el(
          'div',
          { class: 'ex-notice mx-3 my-2' },
          out.consent,
          ' ',
          el(
            'button',
            {
              type: 'button',
              class: 'ex-btn ghost ml-2',
              'data-testid': 'artifact-draw',
              onclick: (e) => {
                const button = e.currentTarget;
                button.disabled = true;
                draw().then((drawn) => {
                  if (drawn && out.onDrawn) out.onDrawn();
                  // Not drawn (the sandbox did not load): the person may try again.
                  if (!drawn) button.disabled = false;
                });
              },
            },
            'Draw it',
          ),
        ),
      );
      return { ok: true, tab: tab.id, waiting: true, failed };
    }
    const drawn = await draw();
    if (drawn && out.onDrawn) out.onDrawn();
    return { ok: drawn, tab: tab.id, failed };
  }

  // What the frame is handed can leave it (the sandbox's stated residual risk), so over
  // data that is not synthetic an artifact's code reaches the person's rows only on THEIR
  // click: a draft the agent shows waits for "Draw it", one the agent opens does too, and the
  // agent may propose saving only a draft the person drew (`drawnDrafts`).
  const CONSENT =
    'The agent opened this. Its code runs in the sandbox over your data, which is not synthetic.';
  const drawnDrafts = new Set();
  function draftKey({ code, queries }) {
    return JSON.stringify([
      code,
      queries.map((q) => [q.name, q.sql, q.max_rows || null]),
    ]);
  }

  // A saved artifact (any version): its code and its queries' rows, run over the space as
  // the person, checked again as at its save. `byAgent`: the agent asked (page_openItem).
  function openSpaceArtifact(id, { byAgent = false } = {}) {
    const a = findSpaceArtifact(Number(id));
    if (!a) return Promise.resolve({ ok: false, error: 'not_found' });
    return openArtifactTab({
      kind: 'artifact',
      title: a.version > 1 ? `${a.name} (v${a.version})` : a.name,
      queries: [],
      run: async () => {
        const out = await post(
          spaceApi(space.id, `artifacts/${Number(id)}/run/`),
          {},
        );
        return {
          ...out,
          consent: byAgent && !out.all_generated ? CONSENT : null,
        };
      },
    });
  }

  // An agent's draft: never saved. Its queries run over what the page reads, as the person;
  // its code goes from here straight into the frame.
  function openArtifactDraft({ name, code, queries }) {
    return openArtifactTab({
      kind: 'draft',
      title: name,
      queries,
      onSave: () => page.openArtifactSaveDialog({ name, code, queries }),
      run: async () => {
        const data = await post(cfg.artifactDraftUrl, {
          ...selectionBody(),
          queries,
        });
        return {
          artifact: { name, code, draft: true },
          results: data.results,
          consent: data.all_generated
            ? null
            : 'The agent drafted this artifact. Its code runs in the sandbox over your data, which is not synthetic.',
          onDrawn: () => drawnDrafts.add(draftKey({ code, queries })),
        };
      },
    });
  }

  async function deleteSpaceArtifact(a) {
    if (
      !window.confirm(
        `Delete the artifact “${a.name}” from this space, every version? Everyone who can open the space loses it.`,
      )
    )
      return;
    await changeList(
      'ex-artifacts',
      loadSpaceArtifacts,
      spaceApi(space.id, `artifacts/${a.id}/delete/`),
    );
  }

  return {
    get artifactsLoading() {
      return artifactsLoading;
    },
    draftKey,
    drawnDrafts,
    findSpaceArtifact,
    loadSpaceArtifacts,
    openArtifactDraft,
    openSpaceArtifact,
  };
};
