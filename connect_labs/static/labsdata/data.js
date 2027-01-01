// The Data page (/labs/data/). Talks to /labs/data/api/{describe,query,visits,workflows}/
// -- the same service the data_* MCP tools call -- and keeps the canopy panel's page
// state on the selection so the agent works on what you see.
//
// The selection is programs and opportunities, or one workflow (which brings its own
// opportunities and its pipelines as tables). Only ids live here: the server checks
// every one, every time, against what the person holds.
//
// On a data space's page (/labs/data/space/<id>/, labsdata/spaces.py) the selection IS
// the space: every call sends `space_id` alone and the server opens the space as the
// person. Three regions: the left rail (#ex-rail: space, sources, tables, saved
// queries), the canvas (#ex-canvas: one thing at a time, with a tab strip keeping the
// last few, so the agent switching the canvas never loses the person's editor), and
// canopy's docked panel. The agent switches the canvas with page actions
// (registerAgentActions, below), which run here, as the person, and return no rows.
(function () {
  'use strict';
  const cfg = window.LABSDATA;
  // The workflow sandbox artifacts are drawn in ({src, origin, mode}), or null when it is off.
  if (cfg.sandbox === undefined) {
    const node = document.getElementById('ex-artifact-sandbox');
    try {
      cfg.sandbox = node ? JSON.parse(node.textContent) : null;
    } catch (e) {
      cfg.sandbox = null;
    }
  }
  const options = JSON.parse(
    document.getElementById('labsdata-options').textContent,
  );
  const $ = (id) => document.getElementById(id);
  let lastResult = null;
  let lastSql = '';
  // What it was run over: the selection on screen may have changed since.
  let lastSelection = null;
  // Runs and estimates share the result box, and answers can come back out of order: only
  // the latest one asked for is shown.
  let resultSeq = 0;
  let described = null;
  // Clicking a cell opens the rows behind it; ``trail`` is how to get back. Each
  // entry is a result as it was shown: its SQL, its rows, and the line above it.
  const trail = [];
  let banner = null;
  const opportunityById = new Map(options.opportunities.map((o) => [o.id, o]));
  const programById = new Map(options.programs.map((p) => [p.id, p]));
  const state = {
    programs: [...(options.initial.program_ids || [])],
    opps: [...(options.initial.opportunity_ids || [])],
    workflow: options.initial.workflow || null, // {id, opportunity_id|program_id, name?}
    // On a space's page, true while the person edits its sources (Update sources).
    editingSources: false,
  };
  // The space this page is, or null: {id, name, sources, opportunity_ids, program_ids,
  // workflow, new_in_programs, changed}.
  const space = options.space || null;
  // Spaces the person may open (GET spaces), flat; filled by loadSpaces.
  let openable = [];
  // Saved queries on the page: the space's (latest of each name, with versions) and
  // the person's own. page_openItem opens only these.
  let spaceItems = [];
  let mySaved = [];
  // The canvas's tabs: the editor (always first, never closed) and the last few things
  // shown -- a saved query, the agent's query, a visit. {id, kind, title, pane}.
  const tabs = [];
  let activeTab = 'editor';
  let tabSeq = 0;
  const MAX_TABS = 6;

  function idUrl(base, id) {
    return base.replace(/\/0\/$/, `/${Number(id)}/`);
  }

  // The space's own sources as an editable selection (Update sources starts from them).
  function seedFromSpace() {
    if (!space) return;
    const w = space.workflow;
    state.workflow = w
      ? {
          ...w,
          name: (space.sources.workflow && space.sources.workflow.name) || '',
        }
      : null;
    state.programs = w ? [] : [...(space.program_ids || [])];
    const inPrograms = new Set(space.program_ids || []);
    state.opps = w
      ? []
      : (space.sources.opportunities || [])
          .filter((o) => !inPrograms.has(o.program_id))
          .map((o) => o.id);
  }
  seedFromSpace();

  // Whether calls read the space (not a selection being edited).
  function inSpace() {
    return !!space && !state.editingSources;
  }

  // What the server needs to resolve the selection.
  function selectionBody() {
    if (inSpace()) return { space_id: space.id };
    if (state.workflow) {
      const { id, opportunity_id, program_id, registry, pipelines } =
        state.workflow;
      return {
        workflow: {
          ...(opportunity_id ? { id, opportunity_id } : { id, program_id }),
          ...(registry ? { registry } : {}),
          ...(pipelines && pipelines.length ? { pipelines } : {}),
        },
      };
    }
    return { opportunity_ids: state.opps, program_ids: state.programs };
  }

  function hasSelection() {
    return (
      inSpace() ||
      !!state.workflow ||
      state.opps.length > 0 ||
      state.programs.length > 0
    );
  }

  // The opportunities the last describe resolved the selection to.
  function selected() {
    return described
      ? described.opportunities.map((o) => o.opportunity_id)
      : [];
  }

  // Whether the person is one of this space's managers (the server decides every write).
  function isManager() {
    return !!space && !!space.is_manager;
  }

  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    Object.entries(attrs || {}).forEach(([k, v]) => {
      if (k === 'class') node.className = v;
      else if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
      else node.setAttribute(k, v);
    });
    children
      .flat()
      .forEach((c) =>
        node.append(
          c instanceof Node
            ? c
            : document.createTextNode(c == null ? '' : String(c)),
        ),
      );
    return node;
  }

  // How a result is shown: the labels a result card (or a saved query) brought with it
  // (`labsdata/display.py`). The raw column name stays on hover.
  // It belongs to the SQL it came with: another query's columns can share a name and mean
  // something else, so an edited or replaced query is shown without it.
  let display = null;
  let displaySql = '';
  // As the editor holds it: a textarea turns \r\n into \n.
  const asEdited = (sql) => sql.replace(/\r\n?/g, '\n').trim();
  function setDisplay(shown, sql) {
    display = shown || null;
    displaySql = asEdited(sql);
  }
  function displayFor(sql) {
    return asEdited(sql) === displaySql ? display : null;
  }

  async function post(url, body) {
    const res = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': cfg.csrf },
      body: JSON.stringify(body),
    });
    const data = await res
      .json()
      .catch(() => ({ error: 'bad_response', message: `HTTP ${res.status}` }));
    if (!res.ok) throw data;
    return data;
  }

  function workflowParam(w) {
    return w.opportunity_id
      ? `${w.id}:opp:${w.opportunity_id}`
      : `${w.id}:program:${w.program_id}`;
  }

  function syncUrlAndPanel() {
    // A space's page is its own address: the selection is not in the URL.
    if (!space) {
      const url = new URL(window.location.href);
      ['opps', 'programs', 'workflow'].forEach((k) =>
        url.searchParams.delete(k),
      );
      if (state.workflow)
        url.searchParams.set('workflow', workflowParam(state.workflow));
      if (state.programs.length)
        url.searchParams.set('programs', state.programs.join(','));
      if (state.opps.length) url.searchParams.set('opps', state.opps.join(','));
      window.history.replaceState(null, '', url);
    }
    pushPageState();
  }

  // Tell labs what the plain page now shows, in the person's own session: the page's agent
  // reads only that (labsdata/page_holds.py). Only the latest change matters.
  //
  // Reachable ONLY from the person's own gesture: it takes the DOM event of their click
  // (or key, or change) and refuses anything else. A page action (the agent, through
  // canopy) is called with plain JSON and holds no such event, so nothing the agent does
  // can widen what it may read -- not by opening a saved query, not by naming sources.
  // Labs signed the page's first selection when it drew it, so loading reports nothing.
  const GESTURES = new Set([
    'click',
    'keydown',
    'keyup',
    'change',
    'input',
    'submit',
    'pointerup',
  ]);
  function isGesture(e) {
    return (
      !!e &&
      typeof window.Event === 'function' &&
      e instanceof window.Event &&
      GESTURES.has(e.type)
    );
  }
  let reported = ''; // the last selection labs confirmed
  let toReport = null; // the latest one it has not been told
  let reporting = false;
  let reportSeq = 0;
  function reportSelection(gesture) {
    if (!isGesture(gesture))
      throw new Error(
        'The selection changes only by the person’s own click; it reports nothing otherwise.',
      );
    if (space || !cfg.pageHoldsUrl || !cfg.panelPageToken) return;
    toReport = {
      page_token: cfg.panelPageToken,
      page_holds: cfg.panelHolds,
      ...selectionBody(),
    };
    if (!reporting) sendReports();
  }

  // One report at a time, the latest last, tried three times. Until labs confirms one the
  // agent can still read what was chosen before, so a report that keeps failing is said.
  const REPORT_TRIES = 3;
  const REPORT_WAIT_MS = 15000;
  async function sendReports() {
    reporting = true;
    for (let tries = 0; toReport;) {
      const body = toReport;
      const key = JSON.stringify(body);
      if (key === reported) {
        toReport = null;
        break;
      }
      // Rises across reloads of one drawing too, so labs can tell an older report
      // (page_holds.update_from_page).
      reportSeq = Math.max(reportSeq + 1, Date.now());
      try {
        // One that never answers must not hold back the next, which may read less.
        await Promise.race([
          post(cfg.pageHoldsUrl, { ...body, seq: reportSeq }),
          new Promise((_, reject) => setTimeout(reject, REPORT_WAIT_MS)),
        ]);
        reported = key;
        tries = 0;
      } catch (e) {
        reported = ''; // labs may have taken it all the same
        if (toReport !== body) tries = 0;
        else if (++tries >= REPORT_TRIES) break;
        else await new Promise((resolve) => setTimeout(resolve, 1000 * tries));
        continue;
      }
      if (toReport === body) toReport = null;
    }
    reporting = false;
    show('ex-hold-error', !!toReport);
  }

  // The panel's page state: what the person is looking at, as ids. On a space's page
  // `filters.space_id` is what the agent passes to every data_* call. The resource
  // was set by the server that drew the page; canopyHost keeps it.
  function pushPageState() {
    const ids = space
      ? (space.opportunity_ids || []).slice()
      : selected().length
        ? selected()
        : [];
    if (window.canopyHost && window.canopyHost.updatePageState) {
      const tab = tabs.find((t) => t.id === activeTab);
      window.canopyHost.updatePageState({
        visible_ids: ids,
        filters: {
          opportunity_ids: ids,
          ...(space ? { space_id: space.id } : selectionBody()),
          canvas: tab ? `${tab.kind}: ${tab.title}` : 'editor',
        },
      });
    }
  }

  // ---- the selection: chips, the add picker, the workflow list -------------

  // A chip; with no onRemove it is locked (a space's source, outside Update sources).
  function chip(label, sub, onRemove, extraClass) {
    return el(
      'span',
      {
        class:
          'ex-chip' +
          (extraClass ? ' ' + extraClass : '') +
          (onRemove ? '' : ' locked'),
      },
      label,
      sub ? el('small', {}, sub) : '',
      onRemove
        ? el(
            'button',
            {
              type: 'button',
              title: 'Remove',
              'aria-label': `Remove ${label}`,
              onclick: onRemove,
            },
            '×',
          )
        : '',
    );
  }

  function show(id, visible) {
    const node = $(id);
    if (node) node.hidden = !visible;
  }

  function renderChips() {
    const box = $('ex-chips');
    box.replaceChildren();
    const locked = inSpace();
    if (state.workflow) {
      const w = state.workflow;
      const n = described && described.workflow ? selected().length : null;
      box.append(
        chip(
          `Workflow: ${w.name || '#' + w.id}`,
          n ? `${n} opp${n === 1 ? '' : 's'}` : '',
          locked
            ? null
            : (e) => {
                state.workflow = null;
                // Taken from the indicator offer: give back what it replaced.
                if (replacedByOffer) {
                  state.opps = replacedByOffer.opps;
                  state.programs = replacedByOffer.programs;
                }
                changed(e);
              },
          'wf',
        ),
      );
      // Pipelines the space adds to the workflow's own, each under its alias.
      (w.pipelines || []).forEach((p) =>
        box.append(
          chip(
            `Pipeline: ${p.name || '#' + p.pipeline_id}`,
            `as ${p.alias}`,
            locked
              ? null
              : (e) => {
                  state.workflow = {
                    ...state.workflow,
                    pipelines: (state.workflow.pipelines || []).filter(
                      (x) => x.alias !== p.alias,
                    ),
                  };
                  changed(e);
                },
            'wf',
          ),
        ),
      );
      // A semantic registry read with the workflow's pipelines (its sem_* relations).
      const r = w.registry;
      if (r)
        box.append(
          chip(
            `Registry: ${r.name || '#' + r.registry_id}`,
            `#${r.registry_id}`,
            locked
              ? null
              : (e) => {
                  state.workflow = { ...state.workflow, registry: null };
                  changed(e);
                },
            'wf',
          ),
        );
    }
    state.programs.forEach((pid) => {
      const p = programById.get(pid);
      box.append(
        chip(
          p ? p.name : `Program ${pid}`,
          'program',
          locked
            ? null
            : (e) => {
                state.programs = state.programs.filter((x) => x !== pid);
                changed(e);
              },
        ),
      );
    });
    state.opps.forEach((oid) => {
      const o = opportunityById.get(oid);
      box.append(
        chip(
          o ? o.name : `Opportunity ${oid}`,
          `#${oid}`,
          locked
            ? null
            : (e) => {
                state.opps = state.opps.filter((x) => x !== oid);
                changed(e);
              },
        ),
      );
    });
    if (!box.childNodes.length)
      box.append(
        el('span', { class: 'ex-muted text-sm' }, 'Nothing chosen yet.'),
      );
    // A space's sources are fixed until the person chooses Update sources.
    const picker = $('ex-add').closest('.ex-picker');
    if (picker) picker.hidden = locked;
    // Only a space's managers change its sources (spaces.require_manager decides; this
    // only hides what a member could not do).
    show('ex-sources-edit', isManager() && !state.editingSources);
    show('ex-space-more', isManager() && !state.editingSources);
    show('ex-sources-save', !!space && state.editingSources);
    show('ex-sources-cancel', !!space && state.editingSources);
    // With a workflow the box adds pipelines and a semantic registry (a workflow brings
    // its own opportunities, so programs and opportunities are not offered beside it).
    const hasRegistry = !!(state.workflow && state.workflow.registry);
    $('ex-add').disabled = false;
    $('ex-add').placeholder = !state.workflow
      ? 'add a program or opportunity…'
      : hasRegistry
        ? 'add a pipeline…'
        : 'add a pipeline or semantic registry…';
    $('ex-wf-btn').hidden = !!state.workflow || locked;
    $('ex-wf-hint').textContent =
      state.workflow || locked
        ? ''
        : hasSelection()
          ? 'from the programs and opportunities chosen'
          : 'choose a program or opportunity first';
    $('ex-wf-btn').disabled = !hasSelection();
  }

  // Semantic registries the person can read (GET registries), loaded once on first use.
  let registryList = null;
  let registryError = '';
  async function loadRegistries() {
    if (registryList || !cfg.registriesUrl) return;
    try {
      registryList = (await getJson(cfg.registriesUrl)).registries || [];
      registryError = '';
    } catch (e) {
      registryError = e.message || 'Could not list registries.';
    }
  }

  // Pipelines the person can read to add to the workflow (GET pipelines), per workflow.
  let pipelineList = null;
  let pipelineError = '';
  let pipelineFor = '';
  function workflowKey(w) {
    return `${w.id}:${w.opportunity_id || ''}:${w.program_id || ''}`;
  }
  async function loadPipelines(w) {
    if (!cfg.pipelinesUrl) return;
    const key = workflowKey(w);
    if (pipelineFor === key && (pipelineList || pipelineError)) return;
    pipelineFor = key;
    pipelineList = null;
    pipelineError = '';
    const params = new URLSearchParams({ workflow_id: w.id });
    if (w.opportunity_id) params.set('opportunity_id', w.opportunity_id);
    else if (w.program_id) params.set('program_id', w.program_id);
    try {
      pipelineList =
        (await getJson(`${cfg.pipelinesUrl}?${params}`)).pipelines || [];
    } catch (e) {
      pipelineError = e.message || 'Could not list pipelines.';
    }
  }

  // An alias suggestion from a pipeline's name: lower-case letters, digits and _.
  function aliasFrom(name) {
    const a = (name || '')
      .toLowerCase()
      .replace(/[^a-z0-9_]+/g, '_')
      .replace(/^[^a-z]+|_+$/g, '');
    return a.slice(0, 60) || 'pipeline';
  }

  // Add a pipeline under the alias the person types: a semantic registry reads its
  // pipelines by alias (the KMC registries read `children` and `visits`).
  function addPipeline(p, e) {
    const alias = (
      window.prompt(
        `Add “${p.name}” as which alias? A semantic registry finds its pipelines by alias ` +
          '(the KMC registries read “children”, and “visits” for weight).',
        aliasFrom(p.name),
      ) || ''
    )
      .trim()
      .toLowerCase();
    if (!alias) return;
    const others = (state.workflow.pipelines || []).filter(
      (x) => x.alias !== alias,
    );
    state.workflow = {
      ...state.workflow,
      pipelines: [...others, { ...p.pipeline, alias }],
    };
    closePicker();
    changed(e);
  }

  // With a workflow chosen, the box offers pipelines to add to it and registries to
  // read with its pipelines.
  function renderRegistryPicker(box, q) {
    const w = state.workflow;
    const pipelinesPending =
      cfg.pipelinesUrl &&
      (pipelineFor !== workflowKey(w) || (!pipelineList && !pipelineError));
    if ((!registryList && !registryError) || pipelinesPending) {
      box.append(
        el(
          'p',
          { class: 'px-3 py-2 text-sm ex-muted' },
          'Finding pipelines and registries…',
        ),
      );
      box.hidden = false;
      Promise.all([loadRegistries(), loadPipelines(w)]).then(() => {
        if (document.activeElement === $('ex-add')) renderPicker();
      });
      return;
    }
    const hit = (text) => !q || text.toLowerCase().includes(q);
    if (pipelineError)
      box.append(el('div', { class: 'ex-error' }, pipelineError));
    const added = new Set((w.pipelines || []).map((p) => p.pipeline_id));
    (pipelineList || [])
      .filter((p) => !p.in_workflow && !added.has(p.id))
      .filter((p) => hit(`${p.name} ${p.id} ${p.where}`))
      .slice(0, 40)
      .forEach((p) =>
        box.append(
          el(
            'button',
            {
              type: 'button',
              class: 'ex-option',
              onclick: (e) => addPipeline(p, e),
            },
            el('span', { class: 'kind' }, 'Pipeline'),
            p.name,
            el('small', {}, `#${p.id} · ${p.where}`),
          ),
        ),
      );
    if (w.registry) {
      if (!box.childNodes.length)
        box.append(
          el('p', { class: 'px-3 py-2 text-sm ex-muted' }, 'No match.'),
        );
      box.hidden = false;
      return;
    }
    if (registryError) {
      box.append(el('div', { class: 'ex-error' }, registryError));
      box.hidden = false;
      return;
    }
    registryList
      .filter((r) => hit(`${r.name} ${r.id}`))
      .slice(0, 60)
      .forEach((r) =>
        box.append(
          el(
            'button',
            {
              type: 'button',
              class: 'ex-option',
              onclick: (e) => {
                state.workflow = { ...state.workflow, registry: r.registry };
                closePicker();
                changed(e);
              },
            },
            el('span', { class: 'kind' }, 'Registry'),
            r.name || `Registry ${r.id}`,
            el('small', {}, `#${r.id}${r.is_shared ? ' · shared' : ''}`),
          ),
        ),
      );
    if (!box.childNodes.length)
      box.append(el('p', { class: 'px-3 py-2 text-sm ex-muted' }, 'No match.'));
    box.hidden = false;
  }

  function renderPicker() {
    const box = $('ex-add-results');
    const q = $('ex-add').value.trim().toLowerCase();
    box.replaceChildren();
    if (state.workflow) {
      renderRegistryPicker(box, q);
      return;
    }
    const hit = (text) => !q || text.toLowerCase().includes(q);
    const programs = options.programs
      .filter((p) => !state.programs.includes(p.id) && hit(`${p.name} ${p.id}`))
      .slice(0, 30);
    const opps = options.opportunities
      .filter(
        (o) => !state.opps.includes(o.id) && hit(`${o.name} ${o.llo} ${o.id}`),
      )
      .slice(0, 60);
    programs.forEach((p) =>
      box.append(
        el(
          'button',
          {
            type: 'button',
            class: 'ex-option',
            onclick: (e) => {
              state.programs.push(p.id);
              closePicker();
              changed(e);
            },
          },
          el('span', { class: 'kind' }, 'Program'),
          p.name || `Program ${p.id}`,
          el(
            'small',
            {},
            `${p.opportunities} opportunit${p.opportunities === 1 ? 'y' : 'ies'} you hold`,
          ),
        ),
      ),
    );
    opps.forEach((o) =>
      box.append(
        el(
          'button',
          {
            type: 'button',
            class: 'ex-option',
            onclick: (e) => {
              state.opps.push(o.id);
              closePicker();
              changed(e);
            },
          },
          el('span', { class: 'kind' }, 'Opp'),
          o.name,
          el('small', {}, `${o.llo || '—'} · #${o.id}`),
        ),
      ),
    );
    if (!box.childNodes.length)
      box.append(el('p', { class: 'px-3 py-2 text-sm ex-muted' }, 'No match.'));
    box.hidden = false;
  }

  function closePicker() {
    $('ex-add').value = '';
    $('ex-add-results').hidden = true;
  }

  async function showWorkflows() {
    const box = $('ex-wf-list');
    box.hidden = false;
    box.replaceChildren(
      el('p', { class: 'px-3 py-2 text-sm ex-muted' }, 'Finding workflows…'),
    );
    try {
      const data = await post(cfg.workflowsUrl, {
        opportunity_ids: state.opps,
        program_ids: state.programs,
      });
      box.replaceChildren();
      const list = el('div');
      if (data.workflows.length > 8) {
        const filter = el('input', {
          class: 'ex-search',
          placeholder: 'filter workflows',
          'aria-label': 'Filter workflows',
        });
        filter.addEventListener('input', () => {
          const q = filter.value.trim().toLowerCase();
          list.querySelectorAll('.ex-option').forEach((b) => {
            b.hidden = !!q && !b.textContent.toLowerCase().includes(q);
          });
        });
        box.append(el('div', { class: 'p-2' }, filter));
        setTimeout(() => filter.focus());
      }
      box.append(list);
      data.workflows.forEach((w) =>
        list.append(
          el(
            'button',
            {
              type: 'button',
              class: 'ex-option',
              onclick: (e) => {
                state.workflow = { id: w.id, name: w.name, ...w.scope };
                state.opps = [];
                state.programs = [];
                box.hidden = true;
                changed(e);
              },
            },
            w.name || `Workflow ${w.id}`,
            el(
              'small',
              {},
              `#${w.id} · ${w.pipelines} pipeline${w.pipelines === 1 ? '' : 's'}`,
            ),
          ),
        ),
      );
      if (!data.workflows.length)
        box.append(
          el(
            'p',
            { class: 'px-3 py-2 text-sm ex-muted' },
            'No workflows in these programs or opportunities.',
          ),
        );
      if (data.scopes_not_searched.length)
        box.append(
          el(
            'p',
            { class: 'px-3 py-2 text-xs ex-muted' },
            `Searched the first ${data.scopes_searched.length} programs and opportunities only; narrow the selection to see the rest.`,
          ),
        );
    } catch (e) {
      box.replaceChildren(
        el(
          'div',
          { class: 'ex-error' },
          e.message || 'Could not list workflows.',
        ),
      );
    }
  }

  // What the person had chosen before taking a workflow from the indicator offer: removing
  // that workflow gives it back.
  let replacedByOffer = null;

  // Workflows that already define the program's indicators for the opportunities chosen.
  // Only the person takes one as the page's selection. The assistant may read one that covers
  // nothing else without that (labsdata/access.py), so the page says which. A space's sources are
  // fixed, so there the offer only says what the assistant can already use.
  let offerSeq = 0;
  async function offerIndicators() {
    const box = $('ex-indicator-offer');
    if (!box) return;
    const seq = ++offerSeq;
    box.hidden = true;
    box.replaceChildren();
    if (
      !cfg.indicatorWorkflowsUrl ||
      state.workflow ||
      !hasSelection() ||
      (inSpace() && (space.workflow || !cfg.panelPageToken))
    )
      return;
    const fixed = inSpace();
    let offers;
    try {
      offers = (
        await post(
          cfg.indicatorWorkflowsUrl,
          fixed ? { opportunity_ids: space.opportunity_ids } : selectionBody(),
        )
      ).workflows;
    } catch (e) {
      return; // An offer only: without it the page works as it did.
    }
    if (seq !== offerSeq || !offers) return;
    if (fixed) offers = offers.filter((w) => !w.also_reads);
    if (!offers.length) return;
    const { chosen, covers } = offers[0];
    const which = fixed ? 'in this space' : 'you chose';
    const some =
      covers.length < chosen
        ? `for ${covers.length} of the ${chosen} opportunities ${which}`
        : chosen === 1
          ? 'for this opportunity'
          : `for all ${chosen} opportunities ${which}`;
    box.append(
      el(
        'div',
        {},
        `${offers.length === 1 ? 'A workflow already defines' : 'These workflows already define'} the program’s indicators ${some}. ` +
          (fixed
            ? 'Ask the assistant for an indicator by name.'
            : `Use ${offers.length === 1 ? 'it' : 'one'} to query them by name.`),
      ),
    );
    offers.forEach((w) =>
      box.append(
        el(
          'div',
          { class: 'mt-2' },
          el('b', {}, w.name),
          el(
            'div',
            {},
            `${w.indicators} indicator${w.indicators === 1 ? '' : 's'}` +
              (w.also_reads
                ? `. Also reads ${w.also_reads} opportunit${w.also_reads === 1 ? 'y' : 'ies'} you did not choose` +
                  (cfg.panelPageToken
                    ? ', so the assistant uses it only if you do'
                    : '')
                : cfg.panelPageToken && !fixed
                  ? '. The assistant can already use it'
                  : ''),
          ),
          fixed
            ? null
            : el(
                'button',
                {
                  type: 'button',
                  class: 'ex-btn ghost mt-1',
                  'aria-label': `Use this workflow: ${w.name}`,
                  onclick: (e) => takeWorkflow(w, e),
                },
                'Use this workflow',
              ),
        ),
      ),
    );
    box.hidden = false;
  }

  // The person takes a workflow as the page's selection (`gesture`: their click).
  function takeWorkflow({ id, name, scope }, gesture) {
    const before = { opps: state.opps, programs: state.programs };
    state.workflow = { id, name, ...scope };
    state.opps = [];
    state.programs = [];
    changed(gesture);
    replacedByOffer = before;
  }

  // The person takes a query's own sources as the page's selection (`gesture`: their click).
  function takeSelection(sel, gesture) {
    state.workflow = sel.workflow || null;
    state.opps = state.workflow ? [] : [...(sel.opportunity_ids || [])];
    state.programs = state.workflow ? [] : [...(sel.program_ids || [])];
    changed(gesture);
  }

  // The person changed the selection (`gesture`: their click). On a space's page while
  // its sources are edited nothing is reported: the space's agent is held to the space.
  function changed(gesture) {
    $('ex-wf-list').hidden = true;
    replacedByOffer = null;
    described = null;
    renderChips();
    reportSelection(gesture);
    describe(false);
  }

  // Opportunities a load found with no visits at Connect (loaded_visits 0, no error).
  const emptyAtConnect = new Set();
  function nameOf(id) {
    const o = ((described && described.opportunities) || []).find(
      (x) => x.opportunity_id === id,
    );
    return o && o.opportunity_name ? o.opportunity_name : `#${id}`;
  }

  function renderCache(opps, loaded) {
    (loaded || []).forEach((l) => {
      if (!l.error && l.loaded_visits === 0)
        emptyAtConnect.add(l.opportunity_id);
      else emptyAtConnect.delete(l.opportunity_id);
    });
    const box = $('ex-cache');
    box.replaceChildren();
    const total = opps.reduce((n, o) => n + (o.cached_visits || 0), 0);
    if (opps.length > 1)
      box.append(
        el(
          'div',
          { class: 'mb-1' },
          el('b', {}, `${opps.length} opportunities`),
          ` — ${total.toLocaleString()} visits cached`,
        ),
      );
    opps.slice(0, opps.length > 6 ? 0 : 6).forEach((o) => {
      const line = el(
        'div',
        {},
        el('b', {}, o.opportunity_name),
        ` — ${o.cached_visits.toLocaleString()} visits cached`,
        o.latest_visit_date ? `, latest ${o.latest_visit_date}` : '',
      );
      box.append(line);
    });
    // An opportunity a load found empty at Connect is not "missing": loading it again
    // cannot change anything, so it is named as empty instead of offered a button.
    const missing = opps.filter(
      (o) => !o.cached_visits && !emptyAtConnect.has(o.opportunity_id),
    );
    const empty = opps.filter(
      (o) => !o.cached_visits && emptyAtConnect.has(o.opportunity_id),
    );
    // Said by name whatever the count: with more than six sources the lines above are
    // not drawn, and "Load 1" alone does not say which one.
    const names = (list) =>
      list.map((o) => o.opportunity_name || `#${o.opportunity_id}`).join(', ');
    if (empty.length)
      box.append(
        el(
          'div',
          { class: 'mt-2 ex-muted' },
          `Connect has no visits yet for ${names(empty)}, so there is nothing to load; it counts as zero.`,
        ),
      );
    if (missing.length) {
      box.append(
        el('div', { class: 'mt-2 ex-muted' }, `Not loaded: ${names(missing)}.`),
        el(
          'button',
          { class: 'ex-btn ghost mt-2', onclick: () => describe(true) },
          `Load ${missing.length} from Connect`,
        ),
      );
    }
    (loaded || [])
      .filter((l) => l.error)
      .forEach((l) =>
        box.append(
          el(
            'div',
            { class: 'ex-error mt-2' },
            `${nameOf(l.opportunity_id)}: ${l.error}`,
          ),
        ),
      );
  }

  // "09:42", or with the day when it was not today.
  function clock(iso) {
    const at = new Date(iso);
    if (!iso || Number.isNaN(at.getTime())) return '';
    const time = at.toLocaleTimeString('en-GB', {
      hour: '2-digit',
      minute: '2-digit',
    });
    return at.toDateString() === new Date().toDateString()
      ? time
      : `${at.toLocaleDateString('en-GB', { day: 'numeric', month: 'short' })}, ${time}`;
  }
  const plural = (n, one, many = `${one}s`) =>
    `${n.toLocaleString()} ${n === 1 ? one : many}`;

  // Where the data comes from: what was loaded from Connect, each pipeline the workflow
  // stores and when it was built, and which of the two the indicators are read from.
  // `note` says how a change the person just made here went.
  function renderOrigin(data, note = '') {
    const card = $('ex-origin-card');
    const pipes = Object.entries(data.relations || {}).filter(
      ([, rel]) => rel.pipeline && rel.rows_by_opportunity,
    );
    card.hidden = !pipes.length;
    if (!pipes.length) return;
    const opps = data.opportunities || [];
    const loaded = opps.filter((o) => o.cached_at);
    const line = (name, state, code) =>
      el(
        'li',
        {},
        el('b', {}, name),
        code ? [' ', el('code', {}, code)] : '',
        el('div', { class: 'meta' }, state),
      );
    const oldest = loaded.map((o) => o.cached_at).sort()[0];
    const visits = opps.reduce((n, o) => n + (o.cached_visits || 0), 0);
    let unbuilt = 0;
    const lines = pipes.map(([name, rel]) => {
      const all = Object.keys(rel.rows_by_opportunity).length;
      const without = (rel.stale_opportunities || []).filter(
        (id) => !opps.some((o) => o.opportunity_id === id && !o.cached_visits),
      ).length;
      unbuilt += without;
      const built = rel.built_at ? `Built ${clock(rel.built_at)}` : '';
      return line(
        rel.pipeline.name || name,
        !without
          ? built || 'Nothing to build yet'
          : without === all
            ? 'Not built'
            : `${built}. Not built for ${without} of ${all} opportunities`,
        name,
      );
    });
    const rows = (data.semantic || {}).stored_rows;
    const titles = Object.fromEntries(
      ((data.semantic || {}).indicators || []).map((m) => [
        m.indicator,
        m.title || m.indicator,
      ]),
    );
    const named = (ids) => ids.map((id) => titles[id] || id).join(', ');
    $('ex-origin').replaceChildren(
      el(
        'ul',
        { class: 'ex-origin-list' },
        line(
          'Connect visits',
          oldest
            ? `${plural(visits, 'visit')}, loaded ${clock(oldest)}`
            : 'Not loaded',
          'visits',
        ),
        lines,
      ),
      unbuilt
        ? el(
            'button',
            {
              type: 'button',
              class: 'ex-btn ghost mt-2',
              onclick: async (e) => {
                const button = e.currentTarget;
                button.disabled = true;
                button.textContent = 'Building…';
                await describe(true);
                // Still here: it failed, and the sources card says why.
                button.disabled = false;
                button.textContent = 'Build now';
              },
            },
            'Build now',
          )
        : '',
      rows ? indicatorSource(rows, named) : '',
      note ? el('div', { class: 'ex-notice', role: 'status' }, note) : '',
      rows && rows.suggestion ? suggestion(rows.suggestion, named) : '',
    );
  }

  // Which indicators are read from the pipelines' stored rows, in one sentence.
  function indicatorSource(rows, named) {
    const n = (rows.stored || []).length;
    const rest = (rows.live || []).length;
    const text = {
      not_built:
        'Indicators are worked out from the visits until the pipelines are built.',
      checking:
        'Checking the pipelines against the visits. Until then, indicators are worked out from the visits.',
      failed: 'Indicators are worked out from the visits.',
      ready: !n
        ? 'Indicators are worked out from the visits.'
        : !rest
          ? `All ${n} indicators are read from these pipelines.`
          : `${n} of ${n + rest} indicators are read from these pipelines. The other ${rest} are worked out from the visits.`,
    }[rows.state];
    return el(
      'div',
      { class: 'mt-2' },
      text || '',
      n && rest
        ? el(
            'details',
            {},
            el('summary', { class: 'ex-link' }, 'See which'),
            el('div', { class: 'mt-1' }, el('b', {}, 'From the pipelines: ')),
            named(rows.stored),
            el('div', { class: 'mt-1' }, el('b', {}, 'From the visits: ')),
            named(rows.live),
          )
        : '',
      differs(rows),
    );
  }

  // Values the pipelines record otherwise than the indicators define them: for whoever owns the
  // pipeline to judge, so it is a closed line and never a warning.
  function differs(rows) {
    const list = rows.differs || [];
    if (!list.length) return '';
    return el(
      'details',
      {},
      el(
        'summary',
        { class: 'ex-link' },
        'Where the pipelines and the indicators differ',
      ),
      el(
        'p',
        { class: 'mt-1' },
        'The pipelines record these values differently from the indicators’ definitions, so indicators that need them are not read from the pipelines:',
      ),
      el(
        'ul',
        { class: 'mt-1' },
        ...list.map((d) =>
          el(
            'li',
            {},
            el('code', {}, d.name),
            ` for ${Number(d.entities).toLocaleString()} of ${Number(d.of).toLocaleString()}`,
          ),
        ),
      ),
    );
  }

  // One change to the workflow's pipeline that would make more indicators fast. Closed until
  // the person opens it, and gone for good, on this browser, once they hide it.
  const HIDDEN = 'labsdata:hidden-suggestions';
  function hiddenSuggestions() {
    try {
      return JSON.parse(window.localStorage.getItem(HIDDEN)) || [];
    } catch (e) {
      return [];
    }
  }
  function suggestion(more, named) {
    const key = `${more.pipeline.id}:${more.add_fields.join(',')}`;
    if (hiddenSuggestions().includes(key)) return '';
    const n = more.indicators.length;
    const fields = plural(more.add_fields.length, 'field');
    const error = el('div', {
      class: 'ex-error mt-2',
      role: 'alert',
      hidden: '',
    });
    const box = el(
      'details',
      { class: 'ex-suggestion' },
      el(
        'summary',
        { class: 'ex-link' },
        `Make ${plural(n, 'more indicator', 'more indicators')} fast`,
      ),
      el(
        'p',
        { class: 'mt-1' },
        `Add ${fields} to `,
        el('b', {}, more.pipeline.name),
        ': ',
        more.add_fields.flatMap((f, i) => [i ? ', ' : '', el('code', {}, f)]),
        more.copy_from ? `, copied from ${more.copy_from.name}` : '',
        '.',
      ),
      el('p', { class: 'meta mt-1' }, `Speeds up: ${named(more.indicators)}.`),
      el(
        'div',
        { class: 'mt-2 flex flex-wrap items-center gap-2' },
        el(
          'button',
          {
            type: 'button',
            class: 'ex-btn ghost',
            onclick: (e) => addFields(more, box, e.currentTarget, error),
          },
          `Add ${fields}`,
        ),
        el(
          'button',
          {
            type: 'button',
            class: 'ex-link',
            onclick: () => {
              try {
                window.localStorage.setItem(
                  HIDDEN,
                  JSON.stringify([...hiddenSuggestions(), key].slice(-50)),
                );
              } catch (e) {
                // Private browsing: hidden until the page is opened again.
              }
              box.remove();
              const card = $('ex-origin-card');
              card.tabIndex = -1;
              card.focus();
            },
          },
          'Hide',
        ),
      ),
      error,
    );
    return box;
  }

  async function addFields(more, box, button, error) {
    const names = more.add_fields.join(', ');
    if (
      !window.confirm(
        `Add ${names} to ${more.pipeline.name}?\n\nEveryone who uses this pipeline gets the new ` +
          `${more.add_fields.length === 1 ? 'field' : 'fields'}, and it is built again for every opportunity.`,
      )
    )
      return;
    button.disabled = true;
    error.hidden = true;
    try {
      await post(cfg.pipelineFieldsUrl, {
        ...selectionBody(),
        pipeline_id: more.pipeline.id,
        fields: more.add_fields,
      });
    } catch (e) {
      error.textContent = e.message || 'The pipeline was not changed.';
      error.hidden = false;
      button.disabled = false;
      return;
    }
    const added = `Added ${names} to ${more.pipeline.name}.`;
    // The build can take minutes: say so where they clicked, at once.
    box.replaceWith(
      el(
        'div',
        { class: 'ex-notice', role: 'status' },
        `${added} Building it now…`,
      ),
    );
    await describe(
      true,
      `${added} The indicators are fast once it is built and checked.`,
    );
  }

  // A result's source, in one line; why, and what would make it faster, are one click away.
  function resultOrigin(data) {
    const from = data.origin;
    if (!from || !(from.read || []).length) return '';
    const when = (r) =>
      r.as_of
        ? `, ${r.kind === 'visits' ? 'loaded' : 'built'} ${clock(r.as_of)}`
        : '';
    const facts = from.indicators;
    const more = facts && facts.suggestion;
    return el(
      'div',
      { class: 'ex-status ex-origin-line' },
      'From ',
      from.read.flatMap((r, i) => [
        i ? '; ' : '',
        el('b', {}, r.name),
        when(r),
      ]),
      facts
        ? el(
            'details',
            {},
            el('summary', { class: 'ex-link' }, 'Details'),
            el('p', { class: 'mt-1' }, facts.why),
            more
              ? el(
                  'p',
                  { class: 'mt-1' },
                  'Adding ',
                  more.add_fields.flatMap((f, i) => [
                    i ? ', ' : '',
                    el('code', {}, f),
                  ]),
                  ` to ${more.pipeline.name} would make this query fast.`,
                )
              : '',
          )
        : '',
    );
  }

  function insertAtCursor(text) {
    const ta = $('ex-sql');
    const start = ta.selectionStart;
    ta.value =
      ta.value.slice(0, start) + text + ta.value.slice(ta.selectionEnd);
    ta.focus();
    ta.selectionStart = ta.selectionEnd = start + text.length;
  }

  // The relations the selection can query: the programme's indicators where its workflow
  // brings them, visits, and a workflow's pipelines. A name inserts the relation, a column
  // inserts the column, an indicator inserts its name as SQL text.
  function renderTables(data) {
    const box = $('ex-tables');
    box.replaceChildren();
    const semantic = data.semantic || {};
    const indicators = semantic.indicators || [];
    // Indicators first: they are what the rest would otherwise be used to rebuild.
    const rels = [
      ...Object.entries(semantic.relations || {}).reverse(),
      ...Object.entries(data.relations || {}),
    ];
    rels.forEach(([name, rel], i) => {
      const cols = rel.columns.map((c) =>
        el(
          'button',
          {
            type: 'button',
            class: 'ex-col',
            title: [c.type, c.means].filter(Boolean).join(' — '),
            onclick: () => insertAtCursor(c.name),
          },
          c.name,
        ),
      );
      const head = el(
        'summary',
        {},
        el(
          'button',
          {
            type: 'button',
            class: 'ex-name',
            onclick: (e) => {
              e.preventDefault();
              insertAtCursor(name);
            },
          },
          name,
        ),
        el(
          'span',
          { class: 'meta' },
          ` ${rel.pipeline ? rel.pipeline.name + ' · ' : ''}${rel.grain}`,
        ),
      );
      const stale = (rel.stale_opportunities || []).length;
      box.append(
        el(
          'details',
          {
            class: 'ex-table-entry',
            ...(i === 0 && rels.length === 1 ? { open: '' } : {}),
          },
          head,
          name === 'sem_indicators' && indicators.length
            ? el(
                'div',
                { class: 'mt-1' },
                el(
                  'div',
                  { class: 'meta' },
                  `${indicators.length} indicators, for the indicator column:`,
                ),
                indicators.map((m) =>
                  el(
                    'button',
                    {
                      type: 'button',
                      class: 'ex-col',
                      title: [m.title, m.plain || m.definition]
                        .filter(Boolean)
                        .join(' — '),
                      onclick: () =>
                        insertAtCursor(`'${m.indicator.replace(/'/g, "''")}'`),
                    },
                    m.indicator,
                  ),
                ),
                el('div', { class: 'meta mt-1' }, 'Columns:'),
              )
            : '',
          el('div', { class: 'mt-1' }, cols),
          stale
            ? el(
                'div',
                { class: 'ex-warn' },
                `Not built for ${stale} of ${Object.keys(rel.rows_by_opportunity).length} opportunities, so a query leaves them out.`,
              )
            : '',
        ),
      );
    });
    (data.pipelines_not_offered || []).forEach((p) =>
      box.append(
        el(
          'div',
          { class: 'ex-table-entry ex-muted' },
          `${p.name || p.alias || '#' + p.pipeline_id}: not offered — ${p.reason}`,
        ),
      ),
    );
    const names = rels.map(([n]) => n);
    $('ex-tables-hint').replaceChildren(
      'Query ',
      ...names.flatMap((n, i) => [i ? ', ' : '', el('code', {}, n)]),
      '.',
    );
  }

  // A load from Connect in flight (describe with load_missing), and the warnings that
  // say a result is not a real zero, repainted when it starts and ends.
  let loading = false;
  let loadsDone = 0;
  let describeSeq = 0;
  const loadWatchers = [];
  function watchLoad(node, paint) {
    loadWatchers.push({ node, paint });
  }
  function repaintLoadWatchers() {
    for (let i = loadWatchers.length - 1; i >= 0; i--) {
      if (!loadWatchers[i].node.isConnected) loadWatchers.splice(i, 1);
      else loadWatchers[i].paint();
    }
  }

  // Labs answers a load within a few seconds and carries on with the rest in the
  // background; the page asks again after a pause, longer once the load has proved a long
  // one, until a little past its longest job (30 minutes). The pause is here and not in the
  // request, because a waiting request holds one of the few threads the site has.
  const LOAD_FOLLOW_MS = 31 * 60 * 1000;
  const loadPause = (calls) =>
    new Promise((resolve) => setTimeout(resolve, calls <= 6 ? 5000 : 15000));
  function stillLoading(d) {
    const visits = (d.loaded || []).filter((l) => l.pending).length;
    const pipelines = ((d.pipelines_rebuilt || {}).pending || []).length;
    return visits || pipelines ? { visits, pipelines } : null;
  }

  async function describe(loadMissing, note = '') {
    syncUrlAndPanel();
    if (!loadMissing) offerIndicators();
    // Taken even with nothing chosen, so a read still under way cannot fill the rail.
    const seq = ++describeSeq;
    if (!hasSelection()) {
      $('ex-cache').textContent =
        'Choose programs, opportunities or a workflow.';
      $('ex-tables').replaceChildren(
        el('p', { class: 'px-3 pb-3 text-sm ex-muted' }, '—'),
      );
      $('ex-origin-card').hidden = true;
      return;
    }
    const missing = described
      ? described.opportunities.filter((o) => !o.cached_visits).length
      : 0;
    $('ex-cache').textContent = loadMissing
      ? missing
        ? `Loading ${missing} opportunit${missing === 1 ? 'y' : 'ies'} from Connect… You can keep working; a result run before this finishes leaves ${missing === 1 ? 'it' : 'them'} out.`
        : 'Loading from Connect…'
      : 'Reading…';
    if (loadMissing) {
      loading = true;
      repaintLoadWatchers();
    }
    let got;
    try {
      got = await post(cfg.describeUrl, {
        ...selectionBody(),
        load_missing: !!loadMissing,
      });
      const followUntil = Date.now() + LOAD_FOLLOW_MS;
      for (let calls = 1; loadMissing && Date.now() < followUntil; calls++) {
        const left = stillLoading(got);
        if (!left || seq !== describeSeq) break;
        const n = left.visits || left.pipelines;
        const opps = `${n} opportunit${n === 1 ? 'y' : 'ies'}`;
        $('ex-cache').textContent = left.visits
          ? `Still loading ${opps} from Connect… You can keep working; a result run before this finishes leaves ${n === 1 ? 'it' : 'them'} out.`
          : `Still rebuilding the workflow's tables for ${opps}… You can keep working.`;
        await loadPause(calls);
        if (seq !== describeSeq) break;
        got = await post(cfg.describeUrl, {
          ...selectionBody(),
          load_missing: true,
        });
      }
    } catch (e) {
      if (seq === describeSeq)
        $('ex-cache').replaceChildren(
          el(
            'div',
            { class: 'ex-error', role: 'alert' },
            e.message || 'Could not read this selection.',
            ' ',
            el(
              'button',
              {
                type: 'button',
                class: 'ex-link',
                onclick: () => describe(loadMissing),
              },
              'Try again',
            ),
          ),
        );
      return;
    } finally {
      if (loadMissing) {
        loading = false;
        loadsDone += 1;
        // Kept before repainting, so "loaded" is judged on what the load reported.
        if (got && seq === describeSeq) described = got;
        repaintLoadWatchers();
      }
    }
    // A later describe (the selection changed meanwhile) owns the rail.
    if (seq !== describeSeq) return;
    described = got;
    if (described.workflow && state.workflow)
      state.workflow.name = described.workflow.name;
    renderChips();
    syncUrlAndPanel();
    renderCache(described.opportunities, described.loaded);
    renderOrigin(described, note);
    renderTables(described);
    followCheck(seq);
  }

  // Labs is comparing the pipelines with the visits, which takes seconds: look again until it
  // has, a few times, without redrawing anything else.
  async function followCheck(seq) {
    const checking = (d) =>
      ((d.semantic || {}).stored_rows || {}).state === 'checking';
    for (let calls = 1; checking(described) && calls <= 8; calls++) {
      await loadPause(calls + 2);
      if (seq !== describeSeq) return;
      let got;
      try {
        got = await post(cfg.describeUrl, selectionBody());
      } catch (e) {
        return;
      }
      if (seq !== describeSeq) return;
      described = got;
      if (!checking(got)) renderOrigin(got);
    }
  }

  // Opening a space loads what its sources have not loaded yet, as the person, once: a
  // teammate following a link should see real numbers, not zeros. It never holds the page
  // up -- the rail says it is loading, and a result run meanwhile says it is not a real
  // zero. A load that fails says so in the rail, with "Try again".
  let loadedOnOpen = false;
  async function loadMissingOnOpen() {
    if (!inSpace() || loadedOnOpen || !described) return;
    if (!described.opportunities.some((o) => !o.cached_visits)) return;
    loadedOnOpen = true;
    await describe(true);
  }

  function renderResult(data) {
    const box = $('ex-result');
    box.replaceChildren();
    const drillable = (data.drill && data.drill.columns) || [];
    const shown = displayFor(lastSql);
    const table = resultTable(data, {
      drillable,
      onDrill: drillInto,
      labels: shown,
    });
    appendResultCard(box, data, table, {
      trail: renderTrail(),
      drillable,
      shown,
      // Rows behind a cell are read again from where the cell was, not from the chips.
      rerun: () =>
        run({ keepTrail: true, over: trail.length ? lastSelection : null }),
    });
    $('ex-csv').disabled = !data.rows.length;
  }

  // The chart a result's display asked for (`display.chart`), drawn by the module the
  // results card draws with (result_chart.js, the same SVG), or '' when there is none to
  // draw: no chart asked for, or none that fits the rows.
  function chartOf(data, shown, width) {
    const C = window.LabsResultChart;
    if (!C || !shown || !shown.chart || !data.rows || !data.rows.length)
      return '';
    const view = C.view(data, shown);
    const axes = view.axes();
    if (!axes.fromDisplay) return '';
    return view.draw({ ...axes, rows: data.rows, width });
  }

  // Chart | Table, as the results card has them: the chart first when the display asked
  // for one (it is what whoever saved it meant to be seen), the table one click away.
  function chartAndTable(data, shown, tableWrap) {
    const html = chartOf(data, shown, chartWidth());
    if (!html) return [tableWrap];
    const chartBox = el('div', { class: 'ex-chart' });
    // Every value in it was escaped by the module (result_chart.js esc).
    chartBox.innerHTML = html;
    tableWrap.hidden = true;
    const tabs = el('div', { class: 'ex-viewtabs', role: 'tablist' });
    const pick = (which) => {
      chartBox.hidden = which !== 'chart';
      tableWrap.hidden = which !== 'table';
      tabs
        .querySelectorAll('button')
        .forEach((b) =>
          b.setAttribute('aria-selected', String(b.dataset.view === which)),
        );
    };
    ['chart', 'table'].forEach((which) =>
      tabs.append(
        el(
          'button',
          {
            type: 'button',
            role: 'tab',
            'data-view': which,
            'aria-selected': String(which === 'chart'),
            onclick: () => pick(which),
          },
          which === 'chart' ? 'Chart' : 'Table',
        ),
      ),
    );
    return [tabs, chartBox, tableWrap];
  }

  // The width a chart has: the canvas's, less the card's padding.
  function chartWidth() {
    const canvas = $('ex-canvas') || $('ex-panes');
    const w = canvas && canvas.clientWidth;
    return w ? Math.max(320, w - 26) : 800;
  }

  // A result's footer line: rows, time, and what it was over.
  function appendResultCard(
    box,
    data,
    table,
    {
      trail: trailEl,
      drillable,
      shown = null,
      rerun = null,
      ownSources = false,
    },
  ) {
    const n = data.opportunities.length;
    const opps = data.workflow
      ? `${data.workflow.name} (${n} opportunit${n === 1 ? 'y' : 'ies'})`
      : data.opportunities.length > 3
        ? `${data.opportunities.length} opportunities`
        : data.opportunities.map((o) => o.name).join(', ');
    // A result over opportunities with nothing cached is not a result about them: a 0
    // here means "not loaded", and it must say so where the number is, not only in the
    // Sources card further down the rail.
    const unloaded = (data.opportunities || []).filter(
      (o) => 'cached_at' in o && !o.cached_at && !emptyAtConnect.has(o.id),
    );
    let notLoaded = '';
    if (unloaded.length) {
      const action = el('span');
      const loadsBefore = loadsDone;
      // What to do about it, as the load stands: loading now (a space loads its sources
      // when it opens), loaded since this ran (run it again), or not loaded (load them).
      const paint = () => {
        const loaded =
          loadsDone > loadsBefore &&
          !!described &&
          unloaded.every((o) =>
            described.opportunities.some(
              (d) => d.opportunity_id === o.id && d.cached_visits > 0,
            ),
          );
        // The page loads its own sources, not another query's.
        if (ownSources)
          action.replaceChildren(
            space
              ? 'Open this query on the Data page to load them.'
              : 'Open it in the editor to load them.',
          );
        else if (loading)
          action.replaceChildren('They are loading from Connect now…');
        else if (loaded && rerun)
          action.replaceChildren(
            'They have loaded now: ',
            el(
              'button',
              { type: 'button', class: 'ex-link', onclick: rerun },
              'run it again',
            ),
            '.',
          );
        else
          action.replaceChildren(
            el(
              'button',
              {
                type: 'button',
                class: 'ex-link',
                onclick: () => describe(true),
              },
              'Load them from Connect',
            ),
            ', then run it again.',
          );
      };
      paint();
      notLoaded = el(
        'div',
        { class: 'ex-warn', style: 'margin: 8px 12px' },
        unloaded.length === n
          ? `None of these ${n} opportunities is loaded yet, so this result counts nothing — it is not a real zero. `
          : `${unloaded.length} of ${n} opportunities aren't loaded yet, so this result leaves out their visits. `,
        action,
      );
      watchLoad(notLoaded, paint);
    }
    box.append(
      el(
        'div',
        { class: 'ex-card' },
        trailEl || '',
        notLoaded,
        ...chartAndTable(
          data,
          shown,
          el('div', { class: 'ex-table-wrap' }, table),
        ),
        el(
          'div',
          { class: 'ex-status' },
          el('b', {}, `${data.row_count.toLocaleString()} rows`),
          data.truncated ? ' (truncated — raise max rows or aggregate)' : '',
          ` · ${data.elapsed_ms} ms · over ${space && !ownSources ? space.name + ': ' : ''}${opps}`,
          (drillable || []).some(Boolean)
            ? ' · click a number to see the rows behind it'
            : '',
        ),
        resultOrigin(data),
      ),
    );
  }

  // A cell as the result's display says (labsdata/display.py FORMATS): number_N,
  // percent_N (a fraction), currency_N, compact_N, date, month. No format: as before.
  function formatValue(v, format, currency) {
    if (!format) return typeof v === 'number' ? v.toLocaleString() : v;
    if (format === 'date' || format === 'month') {
      const d = new Date(String(v).length === 10 ? `${v}T00:00:00Z` : v);
      if (Number.isNaN(d.getTime())) return v;
      const opts =
        format === 'month'
          ? { month: 'short', year: 'numeric', timeZone: 'UTC' }
          : {
              day: 'numeric',
              month: 'short',
              year: 'numeric',
              timeZone: 'UTC',
            };
      return d.toLocaleDateString('en-GB', opts);
    }
    const n = typeof v === 'number' ? v : Number(v);
    if (v === '' || Number.isNaN(n)) return v;
    const [kind, places] = format.split('_');
    const digits = Math.max(0, Math.min(4, Number(places) || 0));
    const opts = {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    };
    try {
      if (kind === 'percent')
        return n.toLocaleString(undefined, { ...opts, style: 'percent' });
      if (kind === 'currency')
        return n.toLocaleString(undefined, {
          ...opts,
          style: 'currency',
          currency,
        });
      if (kind === 'compact')
        return n.toLocaleString(undefined, { ...opts, notation: 'compact' });
      return n.toLocaleString(undefined, opts);
    } catch (e) {
      return n.toLocaleString();
    }
  }

  // The table of a result. `drillable` cells open the rows behind them (the editor
  // only); a visit_id opens the visit in a tab. `labels` is the result's display.
  function resultTable(
    data,
    { drillable = [], onDrill = null, labels = null, ownSources = false },
  ) {
    const label = (c) => {
      const spec = labels && labels.columns && labels.columns[c];
      return (spec && spec.label) || c;
    };
    const formats = data.columns.map(
      (c) =>
        (labels &&
          labels.columns &&
          labels.columns[c] &&
          labels.columns[c].format) ||
        null,
    );
    const currency = (labels && labels.currency) || 'USD';
    const table = el('table', { class: 'ex-table' });
    table.append(
      el(
        'thead',
        {},
        el(
          'tr',
          {},
          data.columns.map((c) => {
            const shown = label(c);
            return el('th', shown === c ? {} : { title: c }, shown);
          }),
        ),
      ),
    );
    const tbody = el('tbody');
    const visitCol = data.columns.indexOf('visit_id');
    data.rows.forEach((r) =>
      tbody.append(
        el(
          'tr',
          {},
          r.map((v, i) => {
            const drill = onDrill && drillable[i] && i !== visitCol;
            const shown =
              v === null
                ? el('span', { class: 'ex-muted' }, 'null')
                : i === visitCol
                  ? el(
                      'button',
                      {
                        class: 'ex-link',
                        title: 'Open this visit, form and all',
                        onclick: () =>
                          openVisit(
                            String(v),
                            (data.opportunities || []).map((o) => o.id),
                            ownSources,
                          ),
                      },
                      String(v),
                    )
                  : typeof v === 'object'
                    ? JSON.stringify(v)
                    : formatValue(v, formats[i], currency);
            // A button fills the cell, so the rows behind it open from the keyboard too.
            return drill
              ? el(
                  'td',
                  { class: 'ex-drill' },
                  el(
                    'button',
                    {
                      type: 'button',
                      title:
                        'See the rows behind this, and the SQL that selects them',
                      onclick: () => onDrill(r, i, data.columns[i]),
                    },
                    shown,
                  ),
                )
              : el(
                  'td',
                  {
                    title:
                      typeof v === 'object' && v !== null
                        ? JSON.stringify(v)
                        : String(v ?? ''),
                  },
                  shown,
                );
          }),
        ),
      ),
    );
    table.append(tbody);
    return table;
  }

  // What the shown result is, when it was reached by clicking a cell, and the way back.
  function renderTrail() {
    if (!banner && !trail.length) return '';
    const parts = [];
    if (trail.length)
      parts.push(
        el(
          'button',
          { type: 'button', class: 'ex-link', onclick: back },
          '← Back to your query',
        ),
      );
    if (banner) {
      parts.push(
        el(
          'span',
          {},
          `Rows behind ${banner.column} = `,
          el('b', {}, formatCell(banner.value)),
          banner.group ? ` for ${banner.group}` : '',
          `: ${banner.rows_behind.toLocaleString()} row${banner.rows_behind === 1 ? '' : 's'}`,
        ),
      );
      if (banner.matches === true)
        parts.push(el('span', { class: 'ok' }, '✓ matches the cell'));
      else if (banner.matches === false)
        parts.push(
          el(
            'span',
            { class: 'off' },
            `✗ the cell says ${formatCell(banner.value)} — check the query's conditions`,
          ),
        );
      else
        parts.push(
          el('span', { class: 'ex-muted' }, `(${banner.description})`),
        );
    }
    return el('div', { class: 'ex-trail' }, parts);
  }

  function formatCell(v) {
    if (v === null || v === undefined) return 'null';
    return typeof v === 'number' ? v.toLocaleString() : String(v);
  }

  async function drillInto(row, column, columnName) {
    const seq = resultSeq;
    try {
      const d = await post(cfg.drillUrl, {
        ...lastSelection,
        sql: lastSql,
        row,
        column,
      });
      // Something else was run meanwhile: it owns the editor and the result.
      if (seq !== resultSeq) return;
      const groupCols = (lastResult.drill.kinds || [])
        .map((kind, i) => (kind === 'group' && i !== column ? i : -1))
        .filter((i) => i >= 0)
        .map((i) => `${lastResult.columns[i]} = ${formatCell(row[i])}`);
      trail.push({
        sql: lastSql,
        selection: lastSelection,
        result: lastResult,
        banner,
      });
      banner = {
        column: columnName,
        value: row[column],
        group: groupCols.join(', '),
        rows_behind: d.rows_behind,
        matches: d.matches,
        description: d.description,
      };
      $('ex-sql').value = d.sql;
      await run({ keepTrail: true, over: lastSelection });
    } catch (e) {
      if (seq !== resultSeq) return;
      $('ex-result').prepend(
        el(
          'div',
          { class: 'ex-error mb-2' },
          e.message || 'Could not open the rows behind that cell.',
        ),
      );
    }
  }

  function back() {
    const prev = trail.pop();
    if (!prev) return;
    resultSeq += 1;
    banner = prev.banner;
    lastSql = prev.sql;
    lastSelection = prev.selection;
    lastResult = prev.result;
    $('ex-sql').value = prev.sql;
    renderResult(prev.result);
  }

  // ---- the canvas: tabs -----------------------------------------------------

  function renderTabs() {
    const strip = $('ex-tabs');
    if (!strip) return;
    const focused = strip.contains(document.activeElement);
    strip.replaceChildren(
      ...tabs.map((t) =>
        el(
          'div',
          {
            class: `ex-tab${t.id === activeTab ? ' on' : ''}`,
            'data-tab': t.id,
          },
          t.kind === 'editor' ? '' : el('span', { class: 'kind' }, t.kind),
          el(
            'button',
            {
              type: 'button',
              class: 'ex-tab-open',
              title: t.title,
              ...(t.id === activeTab ? { 'aria-current': 'true' } : {}),
              onclick: () => showTab(t.id),
            },
            el('span', {}, t.title),
          ),
          t.kind === 'editor'
            ? ''
            : el(
                'button',
                {
                  type: 'button',
                  class: 'x',
                  title: 'Close',
                  'aria-label': `Close ${t.title}`,
                  onclick: () => closeTab(t.id),
                },
                '×',
              ),
        ),
      ),
    );
    // Drawing the strip again must not drop the keyboard's place in it.
    const now = strip.querySelector('[aria-current]');
    if (focused && now) now.focus();
  }

  function showTab(id) {
    if (!tabs.some((t) => t.id === id)) id = 'editor';
    activeTab = id;
    tabs.forEach((t) => (t.pane.hidden = t.id !== id));
    renderTabs();
    pushPageState();
  }

  // A new tab (kind: query | saved | visit) with an empty pane; the oldest non-editor
  // tab goes once there are more than MAX_TABS.
  function openTab(kind, title) {
    const id = `t${++tabSeq}`;
    const pane = el('div', {
      class: 'ex-pane flex flex-col gap-4',
      'data-tab': id,
    });
    $('ex-panes').append(pane);
    const tab = { id, kind, title: String(title || kind).slice(0, 120), pane };
    tabs.push(tab);
    while (tabs.length > MAX_TABS + 1) {
      const oldest = tabs.findIndex((t) => t.kind !== 'editor');
      dropTab(tabs[oldest]);
      tabs.splice(oldest, 1);
    }
    showTab(id);
    return tab;
  }

  // A tab's pane goes, and whatever it drew with it (an artifact's sandboxed frame).
  function dropTab(tab) {
    if (tab.destroy) tab.destroy();
    tab.pane.remove();
  }

  function closeTab(id) {
    const i = tabs.findIndex((t) => t.id === id && t.kind !== 'editor');
    if (i < 0) return;
    dropTab(tabs[i]);
    tabs.splice(i, 1);
    if (activeTab === id) showTab('editor');
    else renderTabs();
  }

  // A tab opened from the rail (a saved query, low on a long rail or above the canvas
  // on a phone) is out of sight: bring the canvas's tab strip into view.
  function revealCanvas() {
    const strip = $('ex-tabs');
    if (!strip || typeof strip.getBoundingClientRect !== 'function') return;
    const r = strip.getBoundingClientRect();
    if (r.top < 0 || r.top > window.innerHeight * 0.6)
      strip.scrollIntoView({ block: 'start' });
  }

  // A query shown in its own tab: run here, as the person, over the page's selection
  // (or the given one: a personal saved query brings its own). No drill-down -- "Open
  // in editor" for that -- and the person's editor is left as it was.
  async function openQueryTab({
    kind = 'query',
    title,
    sql,
    display: shown = null,
    max_rows,
    selection = null,
    through = null,
  }) {
    const tab = openTab(kind, title || 'Query');
    const rows = Number(max_rows) || Number($('ex-max').value) || 500;
    // `through`: a workflow the person has not chosen, whose tables this query names. On a
    // space's page the space is read through it (the server refuses one reading more).
    const body = {
      ...(through
        ? { ...(inSpace() ? { space_id: space.id } : {}), workflow: through }
        : selection || selectionBody()),
      sql,
      max_rows: rows,
    };
    const out = el(
      'div',
      {},
      el('p', { class: 'text-sm ex-muted' }, 'Running…'),
    );
    tab.pane.append(
      el(
        'div',
        { class: 'ex-card' },
        el(
          'div',
          { class: 'ex-pane-head' },
          el('h2', {}, tab.title),
          el(
            'button',
            {
              type: 'button',
              class: 'ex-btn ghost',
              // The editor reads the page's selection, which lacks a `through` workflow's
              // tables, or is not the query's own `selection`: opening it there takes
              // those sources. A space's sources are fixed.
              ...(space && (through || selection) ? { hidden: '' } : {}),
              onclick: (e) => {
                if (through) {
                  const { id, ...scope } = through;
                  takeWorkflow({ id, name: '', scope }, e);
                } else if (selection) takeSelection(selection, e);
                $('ex-sql').value = sql;
                $('ex-max').value = rows;
                setDisplay(shown, sql);
                showTab('editor');
                run();
              },
            },
            through
              ? 'Use its workflow and open in editor'
              : selection
                ? 'Use its sources and open in editor'
                : 'Open in editor',
          ),
          space && selection
            ? el(
                'span',
                { class: 'text-xs ex-muted' },
                'Reads its own sources, not this space’s, so it can’t open in the editor here.',
              )
            : '',
          el(
            'button',
            {
              type: 'button',
              class: 'ex-btn ghost',
              ...(through ? { hidden: '' } : {}),
              onclick: () =>
                openSaveDialog({
                  name: title || '',
                  sql,
                  display: shown,
                  max_rows: rows,
                  selection,
                }),
            },
            'Save…',
          ),
        ),
        el(
          'details',
          {},
          el('summary', { class: 'px-3 py-1 text-xs ex-muted' }, 'SQL'),
          el('pre', { class: 'ex-pane-sql' }, sql),
        ),
      ),
      out,
    );
    revealCanvas();
    const ran = await runInto(out, body, shown, !!selection);
    // Layout above the canvas can still move while the query runs; look again.
    if (ran.ok) revealCanvas();
    return { ...ran, tab: tab.id };
  }

  // A tab's query, run (again) into its result box. `ownSources`: it reads its own, not
  // the page's.
  async function runInto(out, body, shown, ownSources) {
    try {
      const data = await post(cfg.queryUrl, body);
      out.replaceChildren();
      const table = resultTable(data, { labels: shown, ownSources });
      appendResultCard(out, data, table, {
        shown,
        ownSources,
        rerun: () => {
          out.replaceChildren(
            el('p', { class: 'text-sm ex-muted' }, 'Running…'),
          );
          runInto(out, body, shown, ownSources);
        },
      });
      return { ok: true };
    } catch (e) {
      out.replaceChildren(
        el('div', { class: 'ex-error' }, e.message || 'The query failed.'),
      );
      return { ok: false, error: e.error || 'query_failed' };
    }
  }

  // The visit laid out for reading (visit_view.js), over the record it was read from.
  function visitBody(visit, scopeOf) {
    const { facts } = window.LabsVisitView;
    const form = el('div', {}, visitForm(visit));
    relabel(visit, scopeOf, form);
    return el(
      'div',
      { class: 'ex-visit' },
      el(
        'dl',
        { class: 'ex-facts' },
        facts(visit).map(([k, v]) =>
          el('div', {}, el('dt', {}, k), el('dd', {}, v)),
        ),
      ),
      form,
      el(
        'details',
        {},
        el('summary', {}, 'The record as stored'),
        el('pre', { class: 'ex-json' }, JSON.stringify(visit, null, 2)),
      ),
    );
  }

  // The submitted form's sections; `labels` is the form's own words, once they are read.
  function visitForm(visit, labels) {
    const { sections } = window.LabsVisitView;
    const pairs = (rows) =>
      el(
        'dl',
        { class: 'ex-pairs' },
        rows
          .map((r) => [
            // Where the answer sits in form_json (and a cut label in full) stays on hover.
            el('dt', { title: r.hint }, r.label),
            el(
              'dd',
              {},
              Array.isArray(r.value)
                ? el(
                    'ul',
                    {},
                    r.value.map((v) => el('li', {}, v)),
                  )
                : r.value,
            ),
          ])
          .flat(),
      );
    const all = sections(visit, labels);
    return [
      el(
        'div',
        { class: 'ex-sections' },
        all
          .filter((s) => !s.folded)
          .map((s) =>
            el(
              'section',
              {},
              el('h3', { title: s.hint || '' }, s.title),
              pairs(s.rows),
            ),
          ),
      ),
      ...all
        .filter((s) => s.folded)
        .map((s) =>
          el(
            'details',
            { class: 'ex-folded' },
            el('summary', {}, `${s.title} (${s.rows.length})`),
            pairs(s.rows),
          ),
        ),
    ];
  }

  // The visit is drawn at once; the form's own words replace its question ids when they
  // arrive. They can take a few seconds the first time (the app is read from CommCare HQ).
  async function relabel(visit, scopeOf, into) {
    const form = (visit.form_json || {}).form;
    if (!form || !cfg.questionLabelsUrl) return;
    try {
      const labels = await post(cfg.questionLabelsUrl, {
        ...scopeOf,
        opportunity_id: visit.opportunity_id,
        xmlns: form['@xmlns'] || '',
      });
      if (labels.available)
        into.replaceChildren(...visitForm(visit, labels.questions));
    } catch (e) {
      // The names already shown stay.
    }
  }

  // Row level: the whole visit -- every column and the full submitted form -- in a tab,
  // so a number can be checked against the visits behind it.
  async function openVisit(visitId, opportunityIds, ownSources = false) {
    const tab = openTab('visit', `Visit ${visitId}`);
    tab.pane.append(el('p', { class: 'text-sm ex-muted' }, 'Loading visit…'));
    const scopeOf =
      inSpace() && !ownSources
        ? { space_id: space.id }
        : {
            // The opportunities the shown result came from, not the current ticks: the
            // person may have changed the selection since running it.
            opportunity_ids:
              opportunityIds && opportunityIds.length
                ? opportunityIds
                : lastResult && lastResult.opportunities
                  ? lastResult.opportunities.map((o) => o.id)
                  : selected(),
          };
    try {
      const data = await post(cfg.visitsUrl, {
        ...scopeOf,
        visit_ids: [visitId],
      });
      const visit = data.visits[0];
      tab.pane.replaceChildren(
        el(
          'div',
          { class: 'ex-card' },
          el('div', { class: 'ex-bar' }, el('b', {}, `Visit ${visitId}`)),
          visit
            ? visitBody(visit, scopeOf)
            : el(
                'div',
                { class: 'ex-error' },
                'Not in these opportunities’ cached visits.',
              ),
        ),
      );
      return { ok: true, tab: tab.id };
    } catch (e) {
      tab.pane.replaceChildren(
        el(
          'div',
          { class: 'ex-error' },
          e.message || 'Could not load the visit.',
        ),
      );
      return { ok: false, tab: tab.id, error: e.error || 'visit_failed' };
    }
  }

  // Runs the editor's query over the page's selection, or `over` the given one. Answers
  // whether its result is the one now shown.
  let runSeq = 0;
  async function run({ keepTrail = false, over = null } = {}) {
    const seq = ++resultSeq;
    if (!keepTrail) {
      // A query of the person's own starts a new trail.
      trail.length = 0;
      banner = null;
    }
    if (!over && !hasSelection()) {
      $('ex-result').replaceChildren(
        el(
          'div',
          { class: 'ex-error' },
          'Choose a program, an opportunity or a workflow.',
        ),
      );
      return false;
    }
    runSeq = seq;
    $('ex-run').disabled = true;
    $('ex-result').replaceChildren(
      el('p', { class: 'text-sm ex-muted' }, 'Running…'),
    );
    try {
      const sql = $('ex-sql').value;
      const selection = over || selectionBody();
      const data = await post(cfg.queryUrl, {
        ...selection,
        sql,
        max_rows: Number($('ex-max').value) || 500,
      });
      if (seq !== resultSeq) return false;
      lastResult = data;
      lastSql = sql;
      lastSelection = selection;
      renderResult(lastResult);
      return true;
    } catch (e) {
      if (seq !== resultSeq) return false;
      lastResult = null;
      $('ex-csv').disabled = true;
      $('ex-result').replaceChildren(
        el('div', { class: 'ex-error' }, e.message || 'The query failed.'),
      );
      return false;
    } finally {
      if (seq === runSeq) $('ex-run').disabled = false;
    }
  }

  // What a query would read and whether it fits the time limit, without running it
  // (labsdata/explain.py). Shown where a result goes; nothing is run, so the last result
  // is left as it was for the CSV button.
  const VERDICT_TEXT = {
    fits: 'Should fit the time limit.',
    close:
      'Close to the time limit — consider the rewrite below before running.',
    over: 'Likely to time out — rewrite it before running.',
  };
  function renderExplain(out) {
    const est = out.estimate || {};
    const lines = [
      el(
        'p',
        { class: 'text-sm' },
        el('b', {}, VERDICT_TEXT[est.verdict] || ''),
      ),
    ];
    if (est.seconds !== undefined) {
      lines.push(
        el(
          'p',
          { class: 'text-sm ex-muted' },
          `About ${est.seconds}s of ${est.time_limit_seconds}s: ${Number(
            est.visits_in_scope || 0,
          ).toLocaleString()} visits, each form unpacked ${
            est.form_unpacks_per_visit
          } time(s)${
            est.form_fields_read_by_labs
              ? `, plus ${est.form_fields_read_by_labs} form fields Labs reads to work out the indicators`
              : ''
          }. Reads ${(out.relations || []).join(', ') || '—'}.`,
        ),
      );
    }
    ((out.plan && out.plan.warnings) || [])
      .concat(out.hints || [])
      .forEach((h) => lines.push(el('div', { class: 'ex-warn' }, h)));
    lines.push(el('p', { class: 'text-xs ex-muted' }, est.basis || ''));
    $('ex-result').replaceChildren(
      el('div', { class: 'flex flex-col gap-2 p-3' }, lines),
    );
  }
  async function estimate() {
    if (!hasSelection()) return run();
    const seq = ++resultSeq;
    $('ex-explain').disabled = true;
    $('ex-result').replaceChildren(
      el('p', { class: 'text-sm ex-muted' }, 'Estimating…'),
    );
    try {
      const out = await post(cfg.explainUrl, {
        ...selectionBody(),
        sql: $('ex-sql').value,
        max_rows: Number($('ex-max').value) || 500,
      });
      if (seq === resultSeq) renderExplain(out);
    } catch (e) {
      if (seq !== resultSeq) return;
      $('ex-result').replaceChildren(
        el(
          'div',
          { class: 'ex-error' },
          e.message || 'Could not estimate the query.',
        ),
      );
    } finally {
      $('ex-explain').disabled = false;
    }
  }

  // A cell as Excel and Sheets will read it (OWASP CSV injection, as Scout's
  // frontend/src/lib/csv.ts): form answers are typed by field workers, and a text cell
  // starting with = + - @, a tab or a CR -- or their fullwidth forms, which some CJK
  // spreadsheets also treat as formulas -- would run as a formula, so it gets a leading
  // '. A number, or text that is only a number, cannot be a formula and is left alone.
  const FORMULA_PREFIX = /^[=+\-@\t\r]/;
  const PLAIN_NUMBER = /^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$/;
  function csvCell(v) {
    if (v === null || v === undefined) return '';
    let s = typeof v === 'object' ? JSON.stringify(v) : String(v);
    const numeric = typeof v === 'number' || PLAIN_NUMBER.test(s);
    if (!numeric && FORMULA_PREFIX.test(s.normalize('NFKC'))) s = `'${s}`;
    return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  }
  function toCsv(columns, rows) {
    return (
      [columns, ...rows].map((r) => r.map(csvCell).join(',')).join('\r\n') +
      '\r\n'
    );
  }
  function csv() {
    if (!lastResult) return;
    const stamp = new Date()
      .toISOString()
      .slice(0, 19)
      .replace(/[-:]/g, '')
      .replace('T', '-');
    const a = el('a', {
      href: URL.createObjectURL(
        // The BOM makes Excel read the file as UTF-8 (names and answers in any script).
        new Blob(['\ufeff', toCsv(lastResult.columns, lastResult.rows)], {
          type: 'text/csv;charset=utf-8',
        }),
      ),
      download: `labs-data-${stamp}.csv`,
    });
    a.click();
  }
  window.LABSDATA_CSV = { csvCell, toCsv };

  // ---- saved queries: a space's, and the person's own ("My queries") ----------
  // The query, never its rows (labsdata/models.py). Opening one runs it again, live, as
  // the person -- what they may see now.

  function savedRow(
    q,
    {
      onOpen,
      onDelete,
      versions,
      onOpenVersion = openSpaceItem,
      title = q.sql,
      what = 'saved query',
      idAttr = 'data-query-id',
    },
  ) {
    const row = el(
      'div',
      { class: 'ex-saved-row', [idAttr]: q.id },
      el(
        'button',
        { class: 'open', title, onclick: (e) => onOpen(q, e) },
        q.name,
        q.version > 1 ? el('small', {}, ` v${q.version}`) : '',
        q.saved_by ? el('small', {}, ` · ${q.saved_by}`) : '',
      ),
      // A space's item says whether this person may delete it (managers: any; members:
      // their own). A personal query is always the person's own.
      q.can_delete === false
        ? ''
        : el(
            'button',
            {
              class: 'del',
              title: `Delete this ${what} (every version)`,
              onclick: () => onDelete(q),
            },
            '✕',
          ),
    );
    if (!versions || versions.length < 2) return row;
    return el(
      'div',
      {},
      row,
      el(
        'details',
        { class: 'ex-versions' },
        el('summary', {}, `${versions.length} versions`),
        ...versions.map((v) =>
          el(
            'div',
            {},
            el(
              'button',
              {
                type: 'button',
                onclick: () => onOpenVersion(v.id),
              },
              `v${v.version}`,
            ),
            ` · ${v.saved_by || ''} · ${(v.created_at || '').slice(0, 10)}`,
          ),
        ),
      ),
    );
  }

  function emptyLine(text) {
    return el('p', { class: 'px-3 pb-3 text-sm ex-muted' }, text);
  }

  async function getJson(url) {
    const res = await fetch(url, { headers: { Accept: 'application/json' } });
    const data = await res
      .json()
      .catch(() => ({ error: 'bad_response', message: `HTTP ${res.status}` }));
    if (!res.ok) throw data;
    return data;
  }

  async function loadSaved() {
    if (!cfg.savedUrl) return;
    const box = $('ex-saved');
    try {
      const data = await getJson(cfg.savedUrl);
      mySaved = data.saved || [];
      box.replaceChildren();
      // On a space's page "My queries" shows only when the person has some: empty, it
      // reads as if the space had nothing in it.
      if (space) show('ex-saved-card', mySaved.length > 0);
      if (!mySaved.length) {
        box.append(emptyLine('None yet. Save a query to run it again.'));
        return;
      }
      mySaved.forEach((q) =>
        box.append(savedRow(q, { onOpen: openSaved, onDelete: deleteSaved })),
      );
    } catch (e) {
      box.replaceChildren(emptyLine('Could not load saved queries.'));
    }
  }

  // A personal query's own selection, as a call body names it.
  function savedSelection(q) {
    const sel = q.selection || {};
    return sel.workflow
      ? { workflow: sel.workflow }
      : {
          opportunity_ids: sel.opportunity_ids || [],
          program_ids: sel.program_ids || [],
        };
  }

  // A personal query in a canvas tab over its own selection, leaving the page's selection
  // -- and what the page's agent may read -- as it is.
  function openSavedInTab(q) {
    return openQueryTab({
      kind: 'saved',
      title: q.name,
      sql: q.sql,
      display: q.display || null,
      max_rows: q.max_rows,
      selection: savedSelection(q),
    });
  }

  // A personal query brings its own selection. Clicked on the plain Data page it becomes
  // the page's selection, in the editor (`gesture`: the person's click, which is what
  // lets the page tell labs its new selection); on a space's page it opens in a tab over
  // its own selection, leaving the space's as it is.
  async function openSaved(q, gesture) {
    if (space) return openSavedInTab(q);
    const sel = q.selection || {};
    // Refused before anything changes: only the person's own click moves the selection.
    if (!isGesture(gesture))
      throw new Error(
        'Only the person’s own click opens a saved query as the page’s selection.',
      );
    $('ex-sql').value = q.sql;
    $('ex-max').value = q.max_rows;
    setDisplay(q.display, q.sql);
    takeSelection(sel, gesture);
    showTab('editor');
    return { ok: await run() };
  }
  async function deleteSaved(q) {
    if (!window.confirm(`Delete the saved query “${q.name}”?`)) return;
    await changeList('ex-saved', loadSaved, `${cfg.savedUrl}${q.id}/delete/`);
  }

  // Change something a rail list shows, then read the list again. A refusal is said above
  // the list until the next change: nothing else on the page would show it.
  async function changeList(listId, reload, url) {
    const list = $(listId);
    const said = list.previousElementSibling;
    if (said && said.classList.contains('ex-error')) said.remove();
    try {
      await post(url, {});
    } catch (e) {
      list.before(
        el(
          'div',
          { class: 'ex-error mx-3 mb-2', role: 'alert' },
          e.message || 'That did not work. Try again.',
        ),
      );
    }
    reload();
  }

  function spaceApi(id, suffix) {
    return idUrl(cfg.spaceApiUrl, id) + (suffix || '');
  }

  async function loadSpaceItems() {
    if (!space) return;
    const box = $('ex-space-items');
    try {
      const data = await getJson(spaceApi(space.id, 'items/'));
      spaceItems = data.items || [];
      box.replaceChildren();
      if (!spaceItems.length) {
        box.append(
          emptyLine(
            'Nothing saved in this space yet. Save a query here and everyone who can open the space sees it.',
          ),
        );
        return;
      }
      spaceItems.forEach((q) =>
        box.append(
          savedRow(q, {
            onOpen: (item) => openSpaceItem(item.id),
            onDelete: deleteSpaceItem,
            versions: q.versions,
          }),
        ),
      );
    } catch (e) {
      box.replaceChildren(emptyLine(e.message || 'Could not load this space.'));
    }
  }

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
      onSave: () => openArtifactSaveDialog({ name, code, queries }),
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

  // ---- saved dataspace tables: a query's rows the space keeps, read as t_<name> ------------
  // Built on the worker as the person who saved (or rebuilt) it; readable only by a query
  // that holds every opportunity it was built from. The page lists what each one is and
  // whether its sources moved on since; it never shows a table's rows except by running a
  // query over it, as the person.
  let keptTables = [];
  let keptPoll = null;

  function keptLine(t) {
    if (t.status === 'failed')
      return `Build failed: ${t.error || 'see the space'}`;
    if ((t.status === 'queued' || t.status === 'building') && t.expired)
      return 'Expired with its source data · rebuilding…';
    if (t.status === 'queued' || t.status === 'building')
      return t.built_at
        ? `Rebuilding… (${t.row_count} rows kept)`
        : 'Building…';
    if (t.expired)
      return 'Expired with its source data · rebuilt when the space is opened';
    const when = (t.built_at || '').slice(0, 16).replace('T', ' ');
    const until = (t.expires_at || '').slice(11, 16);
    return `${(t.row_count || 0).toLocaleString()} rows · built ${when}${until ? ` · expires ${until}` : ''}`;
  }

  function keptRow(t) {
    const buttons = [
      el(
        'button',
        {
          type: 'button',
          class: 'ex-btn ghost',
          title: 'Build it again from its sources now',
          onclick: () => rebuildKeptTable(t),
        },
        'Rebuild',
      ),
    ];
    if (t.can_change)
      buttons.push(
        el(
          'button',
          {
            class: 'del',
            title: 'Delete this table and its rows',
            onclick: () => deleteKeptTable(t),
          },
          '✕',
        ),
      );
    return el(
      'div',
      { class: 'ex-saved-row', 'data-table-id': t.id },
      el(
        'button',
        {
          class: 'open',
          title: t.sql || '',
          onclick: () =>
            openQueryTab({
              kind: 'query',
              title: t.name,
              sql: `SELECT * FROM ${t.name} LIMIT 500`,
            }),
        },
        t.name,
        el('small', {}, ` · ${keptLine(t)}`),
        t.stale
          ? el(
              'small',
              {
                class: 'ex-warn',
                title: (t.stale_reasons || []).join('\n'),
              },
              ' · stale',
            )
          : '',
      ),
      ...buttons,
    );
  }

  async function loadKeptTables() {
    const box = $('ex-kept-tables');
    if (!space || !box) return;
    clearTimeout(keptPoll);
    try {
      const data = await getJson(spaceApi(space.id, 'tables/'));
      keptTables = data.tables || [];
      box.replaceChildren();
      if (!keptTables.length)
        box.append(
          emptyLine(
            'None yet. Save a query as a dataspace table (Save, then “Save as a dataspace table”) and later queries read it by name.',
          ),
        );
      keptTables.forEach((t) => box.append(keptRow(t)));
      // A build runs on the worker: look again until none is pending.
      if (
        keptTables.some((t) => t.status === 'queued' || t.status === 'building')
      )
        keptPoll = setTimeout(loadKeptTables, 5000);
    } catch (e) {
      box.replaceChildren(emptyLine(e.message || 'Could not load the tables.'));
    }
  }

  async function rebuildKeptTable(t) {
    await changeList(
      'ex-kept-tables',
      loadKeptTables,
      spaceApi(space.id, `tables/${t.id}/rebuild/`),
    );
  }

  async function deleteKeptTable(t) {
    if (
      !window.confirm(
        `Delete the table “${t.name}” and its rows? Queries that read it will stop working.`,
      )
    )
      return;
    await changeList(
      'ex-kept-tables',
      loadKeptTables,
      spaceApi(space.id, `tables/${t.id}/delete/`),
    );
  }

  // ---- saved conversations: pointers to canopy chat sessions -------------------
  // A pointer is canopy's session id, a label the person typed, who saved it and when --
  // never the conversation's words (a private one is sealed to its people; labs is not one
  // of them). The panel reports the conversation it has open as {id, resource, private}
  // (canopy's embedding guide §5e); only one started on THIS space's page may be saved
  // here. Opening one asks canopy to open it in the panel, as the person: canopy's session
  // ACL decides, and someone not in a private one is offered to ask to join.

  let spaceConversations = [];
  // The last `canopy:session` report (SDK >= 0.22.1); older panels are read on demand.
  let panelSession = null;

  function panelHost() {
    return window.canopyHost || null;
  }

  function openPanelSession() {
    const host = panelHost();
    if (!host) return panelSession;
    if (typeof host.session === 'function') return host.session();
    const w = host.widget;
    return w && typeof w.currentSession === 'function'
      ? w.currentSession()
      : panelSession;
  }

  function spaceResource() {
    return space ? `labs-data-space://${space.id}` : '';
  }

  function defaultConversationLabel() {
    const d = new Date();
    return `Conversation, ${d.getDate()} ${d.toLocaleString('en-GB', { month: 'short' })} ${d.getFullYear()}`;
  }

  function renderConversationSave() {
    const btn = $('ex-conversation-save');
    const hint = $('ex-conversation-hint');
    if (!btn || !hint) return;
    const s = openPanelSession();
    let ok = false;
    let text;
    if (!s) text = 'Start or open a conversation in the panel to save it here.';
    else if (s.resource !== spaceResource())
      text =
        'The conversation open in the panel was started on another page. Only one started on this space can be saved here.';
    else if (spaceConversations.some((c) => c.session_id === s.id))
      text = 'The conversation open in the panel is saved here.';
    else {
      ok = true;
      text =
        'Saves a link to the conversation open in the panel, never its words. Whoever opens it sees it only if canopy lets them.';
    }
    btn.disabled = !ok;
    hint.textContent = text;
    const label = $('ex-conversation-label');
    if (label && !label.placeholder)
      label.placeholder = defaultConversationLabel();
  }

  function conversationRow(c) {
    return el(
      'div',
      { class: 'ex-saved-row', 'data-conversation-id': c.id },
      el(
        'button',
        {
          class: 'open',
          title: 'Open in the panel',
          onclick: () => openConversation(c),
        },
        c.label,
        el(
          'small',
          {},
          ` · ${c.saved_by || ''} · ${(c.created_at || '').slice(0, 10)}`,
        ),
      ),
      c.can_delete
        ? el(
            'button',
            {
              class: 'del',
              title:
                'Remove from this space (the conversation itself stays in canopy)',
              onclick: () => deleteConversation(c),
            },
            '✕',
          )
        : '',
    );
  }

  async function loadConversations() {
    const box = $('ex-conversations');
    if (!space || !box) return;
    try {
      const data = await getJson(spaceApi(space.id, 'conversations/'));
      spaceConversations = data.conversations || [];
      box.replaceChildren();
      if (!spaceConversations.length)
        box.append(
          el(
            'p',
            { class: 'text-sm ex-muted' },
            'No conversations saved here yet. Ask the agent in the panel, then save the conversation for your team.',
          ),
        );
      spaceConversations.forEach((c) => box.append(conversationRow(c)));
    } catch (e) {
      box.replaceChildren(
        el(
          'p',
          { class: 'text-sm ex-muted' },
          e.message || 'Could not load conversations.',
        ),
      );
    }
    renderConversationSave();
  }

  function conversationError(message) {
    const box = $('ex-conversation-error');
    if (!box) return;
    box.textContent = message || '';
    box.hidden = !message;
  }

  async function saveConversation() {
    const s = openPanelSession();
    if (!s) return renderConversationSave();
    conversationError('');
    const label = $('ex-conversation-label');
    try {
      // The pointer and the label the person typed; nothing of the conversation.
      await post(spaceApi(space.id, 'conversations/'), {
        session_id: s.id,
        resource: s.resource,
        label: (label && label.value.trim()) || defaultConversationLabel(),
      });
      if (label) label.value = '';
    } catch (e) {
      conversationError(e.message || 'Could not save the conversation.');
    }
    await loadConversations();
  }

  async function deleteConversation(c) {
    if (
      !window.confirm(
        `Remove “${c.label}” from this space? The conversation itself stays in canopy.`,
      )
    )
      return;
    conversationError('');
    try {
      await post(spaceApi(space.id, `conversations/${c.id}/delete/`), {});
    } catch (e) {
      conversationError(e.message || 'Could not remove it.');
    }
    await loadConversations();
  }

  function openConversation(c) {
    conversationError('');
    const host = panelHost();
    const opened =
      host &&
      (typeof host.openSession === 'function'
        ? host.openSession(c.session_id)
        : host.widget && typeof host.widget.openSession === 'function'
          ? (host.widget.openSession(c.session_id), true)
          : false);
    if (!opened)
      conversationError(
        'The agent panel cannot open saved conversations here yet. Reload the page and try again.',
      );
  }

  // A saved query of this space (any version), as {name, version, sql, display, max_rows}.
  function findSpaceItem(id) {
    for (const q of spaceItems) {
      const v = (q.versions || []).find((x) => x.id === id);
      if (v) return { ...v, name: q.name };
      if (q.id === id) return q;
    }
    return null;
  }

  // In a tab, run over the space.
  function openSpaceItem(id) {
    const q = findSpaceItem(Number(id));
    if (!q) return Promise.resolve({ ok: false, error: 'not_found' });
    return openQueryTab({
      kind: 'saved',
      title: q.version > 1 ? `${q.name} (v${q.version})` : q.name,
      sql: q.sql,
      display: q.display || null,
      max_rows: q.max_rows,
    });
  }

  async function deleteSpaceItem(q) {
    if (
      !window.confirm(
        `Delete “${q.name}” from this space, every version? Everyone who can open the space loses it.`,
      )
    )
      return;
    await changeList(
      'ex-space-items',
      loadSpaceItems,
      spaceApi(space.id, `items/${q.id}/delete/`),
    );
  }

  // ---- spaces: the switcher, a new space, Update sources, archive -------------

  async function loadSpaces() {
    const select = $('ex-space-switch');
    if (!select || !cfg.spacesUrl) return;
    try {
      const data = await getJson(cfg.spacesUrl);
      openable = (data.groups || []).flatMap((g) =>
        g.spaces.map((s) => ({ ...s, group: g.label })),
      );
      select.replaceChildren(
        el(
          'option',
          { value: '' },
          space
            ? 'Leave this space (an unsaved one from my selection)'
            : 'Not saved — save this selection as a space',
        ),
        ...(data.groups || []).map((g) =>
          el(
            'optgroup',
            { label: g.label },
            ...g.spaces.map((s) =>
              el('option', { value: String(s.id) }, s.name),
            ),
          ),
        ),
      );
      select.value = space ? String(space.id) : '';
      renderSaveTargets();
    } catch (e) {
      openable = [];
    }
  }

  function goToSpace(id) {
    window.location.assign(id ? idUrl(cfg.spacePageUrl, id) : cfg.indexUrl);
  }

  async function newSpace() {
    if (!hasSelection()) {
      window.alert('Choose programs, opportunities or a workflow first.');
      return;
    }
    const name = window.prompt(
      'Name the space. Everyone who holds every one of these sources will see it and what is saved in it:',
      '',
    );
    if (!name || !name.trim()) return;
    try {
      const out = await post(cfg.spacesUrl, {
        name: name.trim(),
        ...selectionBody(),
      });
      goToSpace(out.space.id);
    } catch (e) {
      window.alert(e.message || 'Could not make the space.');
    }
  }

  function startEditingSources() {
    closeMore();
    state.editingSources = true;
    seedFromSpace();
    described = null;
    renderChips();
    describe(false);
    // Chosen from the menu at the top of the rail: the editing happens in Sources.
    const card = $('ex-sources-card');
    if (card && typeof card.scrollIntoView === 'function')
      card.scrollIntoView({ block: 'nearest' });
  }

  function cancelEditingSources() {
    state.editingSources = false;
    seedFromSpace();
    described = null;
    renderChips();
    describe(false);
  }

  // The one dangerous write: the person's own click, after this warning, in their
  // own session. No page action reaches it.
  async function saveSources() {
    if (!hasSelection()) {
      window.alert('A space needs at least one source.');
      return;
    }
    const ok = window.confirm(
      'Change this space’s sources?\n\n' +
        'Anyone who does not hold every new source loses the whole space and everything saved in it. ' +
        'Labs cannot tell you who that is. Its saved queries will run over the new sources.',
    );
    if (!ok) return;
    try {
      await post(spaceApi(space.id, 'sources/'), {
        confirm: true,
        ...selectionBody(),
      });
      window.location.reload();
    } catch (e) {
      window.alert(e.message || 'Could not change the sources.');
    }
  }

  // The manager's "More" menu closes once a choice is made from it.
  function closeMore() {
    const more = $('ex-space-more');
    if (more) more.open = false;
  }

  async function archiveSpace() {
    closeMore();
    if (
      !window.confirm(
        `Archive “${space.name}”? It disappears for everyone who can open it.`,
      )
    )
      return;
    try {
      await post(spaceApi(space.id, 'archive/'), {});
      goToSpace(null);
    } catch (e) {
      window.alert(e.message || 'Could not archive the space.');
    }
  }

  // ---- who can open the space, and its managers ------------------------------
  // Managers' own clicks, in their own session (CSRF), audited server-side. No page action
  // reaches any of these (tests/test_spaces_gate.py): an agent can never change who can
  // open a space or who manages it.
  const AUDIENCE_TEXT = {
    holders: 'Anyone with access to the sources',
    private: 'Only managers',
  };

  function accessError(e) {
    const box = $('ex-access-error');
    if (!box) return;
    box.hidden = !e;
    box.textContent = e ? e.message || 'That did not work.' : '';
  }

  function renderAccess() {
    if (!space || !$('ex-access-card')) return;
    const manager = isManager();
    show('ex-space-archive', manager);
    show('ex-audience', manager);
    show('ex-audience-text', !manager);
    $('ex-audience').value = space.audience;
    $('ex-audience-text').textContent =
      AUDIENCE_TEXT[space.audience] || space.audience;
    if ($('ex-timeout')) {
      show('ex-timeout', manager);
      show('ex-timeout-text', !manager);
      const chosen = space.statement_timeout_custom
        ? String(space.statement_timeout_s)
        : '';
      // The API takes any whole second from 20 to the cap; show a stored value the
      // list does not offer (e.g. 45) instead of falling back to the first option.
      if (
        chosen &&
        ![...$('ex-timeout').options].some((o) => o.value === chosen)
      ) {
        const extra = document.createElement('option');
        extra.value = chosen;
        extra.textContent = `${chosen} seconds`;
        $('ex-timeout').append(extra);
      }
      $('ex-timeout').value = chosen;
      $('ex-timeout-text').textContent =
        `${space.statement_timeout_s || 20} seconds` +
        (space.statement_timeout_custom ? '' : ' (default)');
    }
    const box = $('ex-managers');
    box.replaceChildren(
      ...(space.managers || []).map((m) =>
        el(
          'div',
          { class: 'flex items-center justify-between gap-2' },
          el('span', {}, m.username),
          // The last manager cannot be removed (spaces.LastManager): don't offer it.
          manager && (space.managers || []).length > 1
            ? el(
                'button',
                {
                  class: 'ex-btn ghost',
                  type: 'button',
                  title: 'Stop being a manager of this space',
                  onclick: () => manageRemoveManager(m),
                },
                'Remove',
              )
            : '',
        ),
      ),
    );
    if (!(space.managers || []).length)
      box.append(
        el(
          'span',
          { class: 'ex-muted' },
          'No managers. A labs admin can add one.',
        ),
      );
    show('ex-manager-add', manager);
    show('ex-manager-admin', !manager && !!options.can_admin_assign);
  }

  function manageDone(out) {
    if (out && out.space) Object.assign(space, out.space);
    accessError(null);
    renderAccess();
    renderChips();
  }

  async function manageSetAudience(audience) {
    if (
      audience === 'private' &&
      !window.confirm(
        'Only this space’s managers will be able to open it. Everyone else loses it and everything saved in it.',
      )
    ) {
      renderAccess();
      return;
    }
    try {
      manageDone(await post(spaceApi(space.id, 'audience/'), { audience }));
    } catch (e) {
      accessError(e);
      renderAccess();
    }
  }

  // One change at a time: a second pick while the first is saving would let the
  // replies land out of order and show a limit that is not the stored one.
  let timeoutSaving = false;
  async function manageSetTimeout(value) {
    if (timeoutSaving) return;
    timeoutSaving = true;
    $('ex-timeout').disabled = true;
    try {
      manageDone(
        await post(spaceApi(space.id, 'timeout/'), {
          seconds: value ? Number(value) : null,
        }),
      );
    } catch (e) {
      accessError(e);
      renderAccess();
    } finally {
      timeoutSaving = false;
      $('ex-timeout').disabled = false;
    }
  }

  async function manageAddManager() {
    const person = $('ex-manager-person').value.trim();
    if (!person) return;
    try {
      manageDone(await post(spaceApi(space.id, 'managers/'), { person }));
      $('ex-manager-person').value = '';
    } catch (e) {
      accessError(e);
    }
  }

  async function manageRemoveManager(m) {
    if (!window.confirm(`Stop ${m.username} managing this space?`)) return;
    try {
      manageDone(
        await post(spaceApi(space.id, `managers/${m.id}/remove/`), {}),
      );
    } catch (e) {
      accessError(e);
    }
  }

  async function manageAdminAddManager() {
    const person = $('ex-manager-admin-person').value.trim();
    if (!person) return;
    try {
      await post(spaceApi(space.id, 'admin/managers/'), { person });
      window.location.reload();
    } catch (e) {
      accessError(e);
    }
  }

  // What the space says about itself: a program that has gained opportunities, or a
  // workflow that moved under it.
  function renderSpaceNotice() {
    const box = $('ex-space-notice');
    if (!box || !space) return;
    box.replaceChildren();
    (space.new_in_programs || []).forEach((p) => {
      const prog = programById.get(p.program_id);
      const n = p.opportunity_ids.length;
      box.append(
        el(
          'div',
          { class: 'ex-notice' },
          `${prog ? prog.name : 'Program ' + p.program_id} has ${n} opportunit${n === 1 ? 'y' : 'ies'} you hold that this space does not include. Update sources to add ${n === 1 ? 'it' : 'them'}.`,
        ),
      );
    });
    if (space.changed)
      box.append(el('div', { class: 'ex-warn' }, space.changed.message));
  }

  // ---- the Save dialog -------------------------------------------------------
  // Fills from the editor, a tab's query, or the agent (page_proposeSave). Nothing is
  // saved until the person clicks Save: the page's own POST, as them, behind CSRF.
  let pendingSave = null;

  // The space whose sources are the current selection, if one exists (a card's Save
  // lands on the Data page with the card's selection).
  function matchingSpace() {
    if (space) return space;
    const opps = new Set(selected());
    if (!opps.size) return null;
    const same = (a, b) =>
      a.length === b.size && a.every((x) => b.has(Number(x)));
    return (
      openable.find((s) =>
        state.workflow
          ? s.workflow &&
            ['id', 'opportunity_id', 'program_id'].every(
              (k) =>
                Number(s.workflow[k] || 0) === Number(state.workflow[k] || 0),
            )
          : !s.workflow &&
            same(s.opportunity_ids, opps) &&
            same(s.program_ids, new Set(state.programs)),
      ) || null
    );
  }

  function renderSaveTargets() {
    const select = $('ex-save-target');
    if (!select) return;
    const current = select.value;
    // A query with sources of its own is not offered the spaces: saved in one, it would
    // read that space's sources instead.
    const own = !!(pendingSave && pendingSave.selection);
    select.replaceChildren(
      el('option', { value: '' }, 'My queries (only you)'),
      ...(own ? [] : openable).map((s) =>
        el('option', { value: String(s.id) }, `Space: ${s.name}`),
      ),
      // Off a space's page: a space made from this selection, then the query saved in it.
      ...(space
        ? []
        : [
            el(
              'option',
              { value: 'new' },
              own
                ? 'A new space from its sources…'
                : 'A new space from this selection…',
            ),
          ]),
    );
    if (space && !own && !openable.some((s) => s.id === space.id))
      select.append(
        el('option', { value: String(space.id) }, `Space: ${space.name}`),
      );
    if (current) select.value = current;
  }

  // Set when the page came from a results card's Save (`?save=1`): the dialog offers a new
  // space when none holds the selection.
  let offerSpace = false;

  function showNewSpaceName() {
    const box = $('ex-save-space');
    if (box) box.hidden = $('ex-save-target').value !== 'new';
  }

  // `selection`: the query's own sources, when they are not the page's; it is saved with them.
  function openSaveDialog({
    name = '',
    sql,
    display: shown = null,
    max_rows,
    selection = null,
  }) {
    pendingSave = {
      sql,
      display: shown,
      max_rows: Number(max_rows) || Number($('ex-max').value) || 500,
      ...(selection ? { selection } : {}),
    };
    renderSaveTargets();
    saveDialogFor('query');
    const target = selection ? null : matchingSpace();
    // A card's "Save to a space" with no space holding its selection: offer to make one.
    $('ex-save-target').value = target
      ? String(target.id)
      : offerSpace && hasSelection()
        ? 'new'
        : '';
    showNewSpaceName();
    $('ex-save-name').value = name;
    if ($('ex-save-space-name')) $('ex-save-space-name').value = '';
    $('ex-save-sql').textContent = sql;
    $('ex-save-error').hidden = true;
    showSaveDialog();
    return target;
  }

  // Focus stays in the dialog while it is open, and goes back where it was after.
  let beforeSave = null;
  function showSaveDialog() {
    if ($('ex-save-dialog').hidden) beforeSave = document.activeElement;
    $('ex-save-dialog').hidden = false;
    $('ex-save-name').focus();
  }

  function closeSaveDialog() {
    $('ex-save-dialog').hidden = true;
    pendingSave = null;
    saveDialogFor('query');
    if (beforeSave && beforeSave.isConnected) beforeSave.focus();
    beforeSave = null;
  }

  function saveDialogKeys(e) {
    if (e.key === 'Escape') cancelSave();
    if (e.key !== 'Tab') return;
    const stops = [
      ...$('ex-save-dialog').querySelectorAll('input, select, button'),
    ].filter((n) => !n.disabled && !n.closest('[hidden]'));
    const [first, last] = [stops[0], stops[stops.length - 1]];
    if (!first || document.activeElement !== (e.shiftKey ? first : last))
      return;
    e.preventDefault();
    (e.shiftKey ? last : first).focus();
  }

  // The dialog's words: a query's (most of the time) or an artifact's.
  const SAVE_QUERY_HINT = $('ex-save-hint')
    ? $('ex-save-hint').textContent
    : '';
  function saveDialogFor(kind) {
    const artifact = kind === 'artifact';
    const table = kind === 'table';
    if ($('ex-save-title'))
      $('ex-save-title').textContent = artifact
        ? 'Save artifact'
        : table
          ? 'Save as a dataspace table'
          : 'Save query';
    if ($('ex-save-hint'))
      $('ex-save-hint').textContent = artifact
        ? 'The artifact is saved, never its rows: opening it runs its queries again, as whoever opens it, and draws it in the sandbox.'
        : table
          ? 'Its rows are saved in this space as a table: later queries here read it by name (SELECT … FROM t_name). Labs builds it as you, rebuilds it when its sources move on, and only people who hold every source can read it. The rows last only as long as the source data they were built from (about an hour, kept going while someone works in the space); opening the space rebuilds an expired one. Names: t_ then lower case, digits and _.'
          : SAVE_QUERY_HINT;
    $('ex-save-target').disabled = artifact || table;
    // "Keep as a table" is offered for a query on a space's page, over the space's sources.
    const opt = $('ex-save-table-opt');
    const own = !!(pendingSave && pendingSave.selection);
    if (opt) opt.hidden = artifact || !space || own;
    if ($('ex-save-as-table')) $('ex-save-as-table').checked = table;
  }

  // The dialog for a saved dataspace table: the space is the only place it can go.
  function openTableSaveDialog({ name = '', sql }) {
    if (!space) return null;
    pendingSave = { kind: 'table', sql };
    renderSaveTargets();
    $('ex-save-target').value = String(space.id);
    saveDialogFor('table');
    $('ex-save-name').value = name;
    $('ex-save-sql').textContent = sql;
    $('ex-save-error').hidden = true;
    showSaveDialog();
    return space;
  }

  // The person ticks "Keep as a table" on a query's dialog, or unticks it.
  function toggleSaveAsTable() {
    if (!pendingSave || pendingSave.kind === 'artifact' || !space) return;
    if ($('ex-save-as-table').checked) {
      pendingSave.kind = 'table';
      $('ex-save-target').value = String(space.id);
      showNewSpaceName();
    } else delete pendingSave.kind;
    saveDialogFor(pendingSave.kind || 'query');
  }

  // The same dialog for an artifact: its code and named queries, kept in THIS space (an
  // artifact belongs to a space). Nothing is saved until the person clicks Save.
  function openArtifactSaveDialog({ name = '', code, queries }) {
    if (!space) return null;
    pendingSave = { kind: 'artifact', code, queries };
    renderSaveTargets();
    $('ex-save-target').value = String(space.id);
    saveDialogFor('artifact');
    $('ex-save-name').value = name;
    // Everything that will be kept: the queries, then the code the frame will run.
    $('ex-save-sql').textContent =
      queries.map((q) => `-- ${q.name}\n${q.sql}`).join('\n\n') +
      `\n\n// code\n${code}`;
    $('ex-save-error').hidden = true;
    showSaveDialog();
    return space;
  }

  // A personal query keeps the selection it ran over: the space's sources when saved
  // from a space's page.
  function personalSelection() {
    if (!inSpace()) return selectionBody();
    if (space.workflow) return { workflow: space.workflow };
    return {
      opportunity_ids: space.opportunity_ids,
      program_ids: [],
    };
  }

  // One save at a time: a second Enter would save twice, and a save that finished after its
  // dialog was closed would close whatever dialog came next.
  let saving = false;
  function setSaving(on) {
    saving = on;
    $('ex-save-confirm').disabled = on;
    $('ex-save-cancel').disabled = on;
  }

  function cancelSave() {
    if (!saving) closeSaveDialog();
  }

  async function confirmSave() {
    if (!pendingSave || saving) return;
    const name = $('ex-save-name').value.trim();
    if (!name) {
      $('ex-save-error').textContent =
        pendingSave.kind === 'artifact'
          ? 'Give the artifact a name.'
          : pendingSave.kind === 'table'
            ? 'Give the table a name: t_ then lower case, digits and _.'
            : 'Give the query a name.';
      $('ex-save-error').hidden = false;
      return;
    }
    setSaving(true);
    try {
      await sendSave(name);
    } finally {
      setSaving(false);
      // The button pressed was off while it saved, which drops the focus on it.
      const dialog = $('ex-save-dialog');
      if (!dialog.hidden && !dialog.contains(document.activeElement))
        $('ex-save-confirm').focus();
    }
  }

  async function sendSave(name) {
    const target = $('ex-save-target').value;
    if (pendingSave.kind === 'table') {
      try {
        await post(spaceApi(space.id, 'tables/'), {
          name,
          sql: pendingSave.sql,
        });
        closeSaveDialog();
        loadKeptTables();
      } catch (e) {
        $('ex-save-error').textContent =
          e.message || 'Could not save the table.';
        $('ex-save-error').hidden = false;
      }
      return;
    }
    if (pendingSave.kind === 'artifact') {
      try {
        const { code, queries } = pendingSave;
        await post(spaceApi(space.id, 'artifacts/'), { name, code, queries });
        closeSaveDialog();
        loadSpaceArtifacts();
      } catch (e) {
        $('ex-save-error').textContent =
          e.message || 'Could not save the artifact.';
        $('ex-save-error').hidden = false;
      }
      return;
    }
    try {
      const { selection: own, ...query } = pendingSave;
      const body = { name, ...query };
      if (target === 'new') {
        // The person's own two writes: the space from this selection, then the query in it.
        const spaceName = (
          ($('ex-save-space-name') && $('ex-save-space-name').value) ||
          ''
        ).trim();
        if (!spaceName) throw { message: 'Name the new space.' };
        const made = await post(cfg.spacesUrl, {
          name: spaceName,
          ...(own || selectionBody()),
        });
        // The space exists now: a retry saves into it, never makes a second one.
        openable.push({ id: made.space.id, name: spaceName });
        renderSaveTargets();
        $('ex-save-target').value = String(made.space.id);
        showNewSpaceName();
        await post(spaceApi(made.space.id, 'items/'), body);
        closeSaveDialog();
        goToSpace(made.space.id);
        return;
      }
      const out = target
        ? await post(spaceApi(target, 'items/'), body)
        : await post(cfg.savedUrl, {
            ...body,
            ...(own || personalSelection()),
          });
      closeSaveDialog();
      $('ex-save').classList.remove('ready');
      $('ex-save').textContent =
        out.saved.version > 1 ? `Saved (v${out.saved.version})` : 'Saved';
      setTimeout(() => ($('ex-save').textContent = 'Save query'), 2500);
      if (target && space && Number(target) === space.id) loadSpaceItems();
      else loadSaved();
    } catch (e) {
      $('ex-save-error').textContent = e.message || 'Could not save the query.';
      $('ex-save-error').hidden = false;
    }
  }

  function save() {
    if (!hasSelection()) {
      $('ex-result').replaceChildren(
        el(
          'div',
          { class: 'ex-error' },
          'Choose a program, an opportunity or a workflow to save the query over.',
        ),
      );
      return;
    }
    openSaveDialog({
      sql: $('ex-sql').value,
      display: displayFor($('ex-sql').value),
      max_rows: Number($('ex-max').value) || 500,
    });
  }

  // ---- wiring ----------------------------------------------------------------

  function on(id, event, fn) {
    const node = $(id);
    if (node) node.addEventListener(event, fn);
  }

  on('ex-save', 'click', save);
  on('ex-save-confirm', 'click', confirmSave);
  on('ex-save-cancel', 'click', cancelSave);
  on('ex-save-target', 'change', showNewSpaceName);
  on('ex-save-as-table', 'change', toggleSaveAsTable);
  on('ex-save-name', 'keydown', (e) => {
    if (e.key === 'Enter') confirmSave();
  });
  on('ex-save-dialog', 'keydown', saveDialogKeys);
  on('ex-space-switch', 'change', (e) => goToSpace(e.target.value));
  on('ex-space-new', 'click', newSpace);
  on('ex-space-archive', 'click', archiveSpace);
  on('ex-sources-edit', 'click', startEditingSources);
  on('ex-sources-cancel', 'click', cancelEditingSources);
  on('ex-sources-save', 'click', saveSources);
  on('ex-audience', 'change', (e) => manageSetAudience(e.target.value));
  on('ex-timeout', 'change', (e) => manageSetTimeout(e.target.value));
  on('ex-manager-add-btn', 'click', manageAddManager);
  on('ex-manager-person', 'keydown', (e) => {
    if (e.key === 'Enter') manageAddManager();
  });
  on('ex-manager-admin-btn', 'click', manageAdminAddManager);
  on('ex-conversation-save', 'click', saveConversation);
  on('ex-conversation-label', 'keydown', (e) => {
    if (e.key === 'Enter') saveConversation();
  });
  // The panel reports the conversation it has open (SDK >= 0.22.1); an older panel is
  // asked when the person comes to save (focus).
  document.addEventListener('canopy:session', (e) => {
    panelSession = e.detail || null;
    renderConversationSave();
  });
  on('ex-conversation-label', 'focus', renderConversationSave);
  on('ex-conversations-card', 'mouseenter', renderConversationSave);
  $('ex-add').addEventListener('input', renderPicker);
  $('ex-add').addEventListener('focus', renderPicker);
  $('ex-add').addEventListener('keydown', (e) => {
    if (e.key === 'Escape') closePicker();
  });
  document.addEventListener('click', (e) => {
    if (!e.target.closest('.ex-picker')) $('ex-add-results').hidden = true;
    if (!e.target.closest('.ex-more')) closeMore();
  });
  on('ex-hold-retry', 'click', reportSelection);
  $('ex-wf-btn').addEventListener('click', showWorkflows);
  $('ex-run').addEventListener('click', () => run());
  if ($('ex-explain')) $('ex-explain').addEventListener('click', estimate);
  $('ex-csv').addEventListener('click', csv);
  $('ex-sql').addEventListener('keydown', (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') {
      e.preventDefault();
      run();
    }
  });
  if ($('ex-panes')) {
    tabs.push({
      id: 'editor',
      kind: 'editor',
      title: 'Editor',
      pane: $('ex-pane-editor') || $('ex-panes').firstElementChild,
    });
    renderTabs();
  }
  renderChips();
  renderSpaceNotice();
  renderAccess();
  // Opened from a result card (`service.open_on_page_url`): the query, its selection
  // and its row cap are already in place. `run` runs it as the person, once;
  // `download` then highlights Download CSV. Nothing downloads without a click.
  const intent = (() => {
    try {
      return JSON.parse($('ex-open-intent').textContent) || {};
    } catch (e) {
      return {};
    }
  })();
  setDisplay(intent.display, $('ex-sql').value);
  const describedReady = hasSelection() ? describe(false) : Promise.resolve();
  describedReady.then(loadMissingOnOpen);
  loadSaved();
  loadSpaceItems();
  loadSpaceArtifacts();
  loadKeptTables();
  loadConversations();
  // A card's Save: highlight Save and, once the spaces are known, open the dialog on
  // the space matching the card's selection (or My queries). Nothing saves by itself.
  const spacesLoaded = loadSpaces();
  if (intent.save) {
    offerSpace = !space;
    $('ex-save').classList.add('ready');
    $('ex-save').focus();
    if ($('ex-save-dialog'))
      spacesLoaded.then(() =>
        describedReady.then(() =>
          openSaveDialog({
            sql: $('ex-sql').value,
            display: displayFor($('ex-sql').value),
            max_rows: Number($('ex-max').value) || 500,
          }),
        ),
      );
  }
  if (intent.run && hasSelection()) {
    run().then(() => {
      if (intent.download && lastResult && lastResult.rows.length) {
        $('ex-csv').classList.add('ready');
        $('ex-csv').focus();
      }
    });
  } else if (intent.download) {
    $('ex-run').focus();
  }

  // ---- page actions: how the agent switches the canvas -------------------------
  // canopy turns each into an agent tool `page_<name>` (canopy-web embedding guide §7);
  // the callback runs in THIS tab, as the person. Each returns only an acknowledgement
  // -- never rows, counts, answers or a query's error text (a cast error can quote a
  // value) -- so sensitive data stays in the person's browser and never travels back
  // through canopy. Each checks its input and throws to refuse. None of them saves
  // anything, changes a space's sources or changes the plain page's selection: those
  // are the person's own clicks. The selection decides what the page's agent may read
  // (labsdata/page_holds.py), so reportSelection takes a click's DOM event, which no
  // page action holds -- an action that names other sources shows them in a tab.

  // labsdata/limits.py MAX_SQL_CHARS (tests/test_sql_length_limit.py keeps them equal).
  const MAX_SQL = 100000;

  function checkSql(sql) {
    if (typeof sql !== 'string' || !sql.trim())
      throw new Error(
        'sql is required: one SELECT, as you would give data_query',
      );
    if (sql.length > MAX_SQL)
      throw new Error(`sql is longer than ${MAX_SQL} characters`);
    return sql;
  }

  // A workflow named beside a query, as {id, opportunity_id | program_id}; null when none is.
  function checkWorkflow(workflow) {
    if (workflow === undefined || workflow === null) return null;
    const id = Number(workflow.id);
    const opp = Number(workflow.opportunity_id) || null;
    const program = Number(workflow.program_id) || null;
    if (!Number.isInteger(id) || id <= 0 || !opp === !program)
      throw new Error(
        'workflow must be {id, opportunity_id} or {id, program_id}, as given to data_query',
      );
    return opp ? { id, opportunity_id: opp } : { id, program_id: program };
  }

  function checkText(value, field, max, required) {
    if (value === undefined || value === null || value === '') {
      if (required) throw new Error(`${field} is required`);
      return '';
    }
    if (typeof value !== 'string') throw new Error(`${field} must be a string`);
    const text = value.trim();
    if (required && !text) throw new Error(`${field} is required`);
    if (text.length > max)
      throw new Error(`${field} is longer than ${max} characters`);
    return text;
  }

  // A display as data_query takes it (labsdata/display.py): an object, checked again by
  // the server when it is saved. Here only its shape.
  function checkDisplay(value) {
    if (value === undefined || value === null) return null;
    if (typeof value !== 'object' || Array.isArray(value))
      throw new Error('display must be an object (as data_query takes it)');
    if (JSON.stringify(value).length > 20000)
      throw new Error('display is too large');
    return value;
  }

  // An artifact as an agent hands it over (page_showArtifactDraft, page_proposeSave):
  // {name, code, queries: [{name, sql, max_rows}]}. Its shape here; labs checks every query
  // against the space again when it runs or is saved, and the frame compiles the code.
  const MAX_CODE = 512 * 1024;
  const MAX_ARTIFACT_QUERIES = 8;
  const QUERY_NAME = /^[A-Za-z_][A-Za-z0-9_]{0,63}$/;

  function checkArtifact({ name, code, queries } = {}) {
    const label = checkText(name, 'name', 200, true);
    if (typeof code !== 'string' || !code.trim())
      throw new Error(
        'code is required: JSX render code, as a workflow’s render_code',
      );
    if (new Blob([code]).size > MAX_CODE)
      throw new Error('code is longer than 512 KB');
    if (!Array.isArray(queries) || !queries.length)
      throw new Error(
        'queries is required: [{name, sql, max_rows}], each read as pipelines.<name>.rows',
      );
    if (queries.length > MAX_ARTIFACT_QUERIES)
      throw new Error(`at most ${MAX_ARTIFACT_QUERIES} queries`);
    const seen = new Set();
    const checked = queries.map((q) => {
      if (!q || typeof q !== 'object' || Array.isArray(q))
        throw new Error('each query is {name, sql, max_rows}');
      const extra = Object.keys(q).filter(
        (k) => !['name', 'sql', 'max_rows'].includes(k),
      );
      // An artifact reads its space: a query names no sources of its own.
      if (extra.length)
        throw new Error(
          `a query is {name, sql, max_rows}; it cannot carry ${extra.join(', ')}`,
        );
      if (typeof q.name !== 'string' || !QUERY_NAME.test(q.name))
        throw new Error(
          'a query’s name is how the code reads it (pipelines.<name>): letters, digits and _',
        );
      if (seen.has(q.name)) throw new Error(`two queries are named ${q.name}`);
      seen.add(q.name);
      checkSql(q.sql);
      const rows = q.max_rows === undefined ? undefined : Number(q.max_rows);
      if (rows !== undefined && !(Number.isInteger(rows) && rows > 0))
        throw new Error('max_rows must be a positive integer');
      return {
        name: q.name,
        sql: q.sql,
        ...(rows ? { max_rows: rows } : {}),
      };
    });
    return { name: label, code, queries: checked };
  }

  const ACTIONS = {
    showQuery: [
      async ({ sql, display: shown, title, workflow } = {}) => {
        checkSql(sql);
        const through = checkWorkflow(workflow);
        const name =
          checkText(title, 'title', 200, false) || 'Query from the agent';
        const out = await openQueryTab({
          kind: 'query',
          title: name,
          sql,
          display: checkDisplay(shown),
          through,
        });
        // On a phone the chat covers the page: bring the result to the top, so it is
        // what the person sees when they close the panel.
        if (
          window.matchMedia &&
          window.matchMedia('(max-width: 640px)').matches
        ) {
          const canvas = $('ex-canvas');
          if (canvas) canvas.scrollIntoView({ block: 'start' });
        }
        return {
          ok: true,
          shown: true,
          tab: out.tab,
          outcome: out.ok ? 'shown_to_person' : 'error_shown_to_person',
          ...(out.ok
            ? {}
            : {
                error: out.error,
                hint: 'Check the SQL with data_validate (pass space_id on a space) and show it again.',
              }),
        };
      },
      {
        description:
          'Show a query in the Data page canvas and run it there, in the person’s browser, as them. Use it instead of handing ' +
          'SQL back in the chat. Opens a new canvas tab (the person’s editor is untouched). Returns only an acknowledgement: ' +
          'the rows are shown to the person, never returned to you. Validate the SQL with data_validate first.',
        parameters: {
          type: 'object',
          properties: {
            sql: {
              type: 'string',
              description:
                'One SELECT over `visits` (and, with a workflow, its pipelines p_<alias>). Runs over the page’s selection or space.',
            },
            workflow: {
              type: 'object',
              description:
                'Only for a query over a workflow the person has not chosen (its sem_ or p_ tables): that workflow, as {id, opportunity_id} or {id, program_id}, as given to data_query. The page’s selection is unchanged.',
              properties: {
                id: { type: 'integer' },
                opportunity_id: { type: 'integer' },
                program_id: { type: 'integer' },
              },
              required: ['id'],
            },
            title: {
              type: 'string',
              description:
                'A short plain-words title for the tab, e.g. "Visits per worker, last 30 days".',
            },
            display: {
              type: 'object',
              description:
                'How to show the result, as data_query’s `display`: column labels and formats ({columns: {col: {label, format}}}).',
            },
          },
          required: ['sql'],
        },
      },
    ],
    openItem: [
      async ({ kind, id } = {}) => {
        if (kind !== 'query' && kind !== 'artifact')
          throw new Error('kind must be "query" or "artifact"');
        const n = Number(id);
        if (!Number.isInteger(n) || n <= 0)
          throw new Error(`id must be a saved ${kind} id`);
        if (kind === 'artifact') {
          await artifactsLoading;
          if (!space || !findSpaceArtifact(n))
            throw new Error(
              space
                ? 'No such artifact in this space.'
                : 'Artifacts are kept in a data space; this page has none open.',
            );
          const out = await openSpaceArtifact(n, { byAgent: true });
          return {
            ok: true,
            opened: true,
            tab: out.tab,
            outcome: out.waiting
              ? 'waiting_for_person'
              : out.ok
                ? 'shown_to_person'
                : 'error_shown_to_person',
            ...(out.failed && out.failed.length
              ? { queries_failed: out.failed }
              : {}),
          };
        }
        if (space && findSpaceItem(n)) {
          const out = await openSpaceItem(n);
          return {
            ok: true,
            opened: true,
            tab: out.tab,
            outcome: out.ok ? 'shown_to_person' : 'error_shown_to_person',
          };
        }
        const mine = mySaved.find((q) => q.id === n);
        if (!mine)
          throw new Error(
            space
              ? 'No such saved query in this space or in the person’s own queries.'
              : 'No such saved query among the person’s own queries.',
          );
        // In its own tab, over its own selection: the page's selection -- what you may
        // read -- stays the person's to change.
        const out = await openSavedInTab(mine);
        return {
          ok: true,
          opened: true,
          tab: out.tab,
          outcome: out.ok ? 'shown_to_person' : 'error_shown_to_person',
        };
      },
      {
        description:
          'Open a saved query or an artifact in a new Data page canvas tab, run as the person: one of this space’s queries ' +
          '(any version) or one of the person’s own ("My queries", over its own saved selection), or one of this space’s ' +
          'artifacts (any version), drawn in the sandbox. It never changes the page’s selection, so it never changes what ' +
          'you may read: only the person does that. Returns only an acknowledgement.',
        parameters: {
          type: 'object',
          properties: {
            kind: {
              type: 'string',
              enum: ['query', 'artifact'],
              description: 'What to open: a saved query, or an artifact.',
            },
            id: {
              type: 'integer',
              description:
                'The saved query’s or artifact’s id (or a version’s id): data_describe with space_id lists them under space.items.',
            },
          },
          required: ['kind', 'id'],
        },
      },
    ],
    showArtifactDraft: [
      async (input = {}) => {
        const draft = checkArtifact(input);
        if (!cfg.sandbox)
          throw new Error(
            'Artifacts are drawn only in the page sandbox, which is off on this server.',
          );
        const out = await openArtifactDraft(draft);
        return {
          ok: true,
          shown: !out.waiting && out.ok,
          tab: out.tab,
          saved: false,
          outcome: out.waiting
            ? 'waiting_for_person'
            : out.ok
              ? 'shown_to_person'
              : 'error_shown_to_person',
          ...(out.waiting
            ? {
                note: 'This data is not synthetic: the person draws your draft with a click, so its code never runs over their data unasked.',
              }
            : {}),
          ...(out.error ? { error: out.error } : {}),
          ...(out.failed && out.failed.length
            ? {
                queries_failed: out.failed,
                hint: 'Check each query with data_validate (pass space_id on a space) and draft again.',
              }
            : {}),
        };
      },
      {
        description:
          'Draw a DRAFT artifact -- a small dashboard: JSX render code plus the named queries it reads -- in the Data page ' +
          'canvas, in the workflow sandbox, over this page’s data, as the person. Nothing is saved. The code is written as a ' +
          'workflow’s render code (function WorkflowUI({ pipelines }), with React, window.LabsReport and Chart.js available) and reads each ' +
          'query’s rows as pipelines.<name>.rows (objects keyed by column). Validate each SQL with data_validate first. ' +
          'Returns only an acknowledgement, never rows; offer to keep it with page_proposeSave (kind "artifact").',
        parameters: {
          type: 'object',
          properties: {
            name: {
              type: 'string',
              description:
                'A short plain-words name, e.g. "Visits per month by opportunity".',
            },
            code: {
              type: 'string',
              description:
                'JSX render code, as a workflow’s: function WorkflowUI({ pipelines }) { ... } reading pipelines.<query name>.rows.',
            },
            queries: {
              type: 'array',
              description:
                'The named queries it reads, at most 8: one SELECT each over the page’s data (as data_query takes it).',
              items: {
                type: 'object',
                properties: {
                  name: {
                    type: 'string',
                    description:
                      'How the code reads it: pipelines.<name>.rows. Letters, digits and _.',
                  },
                  sql: { type: 'string' },
                  max_rows: { type: 'integer' },
                },
                required: ['name', 'sql'],
              },
            },
          },
          required: ['name', 'code', 'queries'],
        },
      },
    ],
    proposeSave: [
      async ({
        kind = 'query',
        name,
        sql,
        display: shown,
        code,
        queries,
      } = {}) => {
        if (!['query', 'artifact', 'table'].includes(kind))
          throw new Error('kind must be "query", "artifact" or "table"');
        if (saving)
          throw new Error(
            'The person is saving something now; propose this again in a moment.',
          );
        if (kind === 'table') {
          if (!space)
            throw new Error(
              'A saved dataspace table lives in a data space, and this page has none open: the person can save this selection as a space first.',
            );
          if (typeof name !== 'string' || !/^t_[a-z0-9_]{1,40}$/.test(name))
            throw new Error(
              'name a table t_ then lower case letters, digits and _ (at most 40), e.g. t_households',
            );
          checkSql(sql);
          openTableSaveDialog({ name, sql });
          return {
            ok: true,
            proposed: true,
            saved: false,
            target: `space ${space.id}`,
            note: 'Nothing is kept until the person clicks Save; then labs builds it (data_table says its status).',
          };
        }
        if (kind === 'artifact') {
          const artifact = checkArtifact({ name, code, queries });
          if (!space)
            throw new Error(
              'An artifact is kept in a data space, and this page has none open: the person can save this selection as a space first.',
            );
          // Only what the person has seen drawn: the same code and queries, as a draft.
          if (!drawnDrafts.has(draftKey(artifact)))
            throw new Error(
              'Propose saving only a draft the person has seen drawn: show exactly this code and these queries with page_showArtifactDraft first (over data that is not synthetic, the person draws it).',
            );
          openArtifactSaveDialog(artifact);
          return {
            ok: true,
            proposed: true,
            saved: false,
            target: `space ${space.id}`,
            note: 'Nothing is saved until the person clicks Save.',
          };
        }
        const label = checkText(name, 'name', 200, true);
        checkSql(sql);
        const target = openSaveDialog({
          name: label,
          sql,
          display: checkDisplay(shown),
        });
        return {
          ok: true,
          proposed: true,
          saved: false,
          // Where the dialog will save unless the person picks otherwise.
          target: target ? `space ${target.id}` : 'the person’s own queries',
          note: 'Nothing is saved until the person clicks Save.',
        };
      },
      {
        description:
          'Fill the Data page’s Save dialog for the person to keep a query (in this space, by default); with kind ' +
          '"artifact", an artifact in this space (its name, code and queries, as page_showArtifactDraft takes them); or, ' +
          'with kind "table", a saved dataspace table in this space (name t_<name>, sql): its rows are kept and later queries read it ' +
          'by name. Nothing is saved until they click Save; they can rename it. A query or artifact is kept, never its rows.',
        parameters: {
          type: 'object',
          properties: {
            kind: {
              type: 'string',
              enum: ['query', 'artifact', 'table'],
              description:
                'What to save: a query (the default), an artifact, or a saved dataspace table.',
            },
            name: {
              type: 'string',
              description: 'A name for the saved query or artifact.',
            },
            sql: {
              type: 'string',
              description:
                'A query: the SELECT to save (validated again when saved).',
            },
            display: {
              type: 'object',
              description:
                'A query: how to show its result, as data_query’s `display`.',
            },
            code: {
              type: 'string',
              description: 'An artifact: its JSX render code.',
            },
            queries: {
              type: 'array',
              description:
                'An artifact: its named queries, [{name, sql, max_rows}].',
              items: { type: 'object' },
            },
          },
          required: ['name'],
        },
      },
    ],
    showVisit: [
      async ({ visit_id } = {}) => {
        const id = typeof visit_id === 'number' ? String(visit_id) : visit_id;
        if (typeof id !== 'string' || !/^[A-Za-z0-9_.:-]{1,100}$/.test(id))
          throw new Error(
            'visit_id must be a Connect visit id (the visit_id column)',
          );
        const out = await openVisit(id);
        return {
          ok: true,
          shown: true,
          tab: out.tab,
          outcome: out.ok ? 'shown_to_person' : 'error_shown_to_person',
        };
      },
      {
        description:
          'Open one visit -- every column and the full submitted form -- in the Data page canvas, for the person. Returns only an acknowledgement.',
        parameters: {
          type: 'object',
          properties: {
            visit_id: {
              type: 'string',
              description: 'The Connect visit id (the `visit_id` column).',
            },
          },
          required: ['visit_id'],
        },
      },
    ],
    // The older way to hand SQL back (`page_data_set_query`): puts it in the editor and
    // optionally runs it. On a space's page the selection is the space's.
    data_set_query: [
      async ({
        sql,
        opportunity_ids,
        program_ids,
        workflow,
        run: runIt,
      } = {}) => {
        checkSql(sql);
        const ids = (xs) =>
          Array.isArray(xs) ? xs.map(Number).filter(Number.isFinite) : [];
        const names =
          (workflow && workflow.id) ||
          ids(opportunity_ids).length ||
          ids(program_ids).length;
        if (space && names)
          throw new Error(
            'This page is a data space: its sources are fixed. Send sql alone (or use page_showQuery).',
          );
        if (names) {
          // Sources of its own: shown in a tab over them, as the person. The page's
          // selection -- and what you may read -- is the person's alone to change.
          const selection =
            workflow && workflow.id
              ? {
                  workflow: {
                    id: Number(workflow.id),
                    ...(workflow.opportunity_id
                      ? { opportunity_id: Number(workflow.opportunity_id) }
                      : { program_id: Number(workflow.program_id) }),
                  },
                }
              : {
                  opportunity_ids: ids(opportunity_ids),
                  program_ids: ids(program_ids),
                };
          const out = await openQueryTab({
            kind: 'query',
            title: 'Query from the agent',
            sql,
            selection,
          });
          return {
            ok: true,
            placed: true,
            ran: true,
            tab: out.tab,
            outcome: out.ok ? 'shown_to_person' : 'error_shown_to_person',
            note: 'Shown in its own tab over the sources you named; the page’s selection is unchanged.',
          };
        }
        showTab('editor');
        $('ex-sql').value = sql;
        $('ex-sql').focus();
        if (!runIt) return { ok: true, placed: true, ran: false };
        const shown = await run();
        return {
          ok: true,
          placed: true,
          ran: true,
          outcome: shown ? 'shown_to_person' : 'error_shown_to_person',
        };
      },
      {
        description:
          'Put a SQL query into the Data page editor for the person (and optionally run it in their browser). Given sources ' +
          'of its own, it is shown and run in its own canvas tab over them instead, and the page’s selection is left as it is. ' +
          'Prefer page_showQuery, which shows it in its own canvas tab. Returns only an acknowledgement: the result is shown to the person, never returned to you.',
        parameters: {
          type: 'object',
          properties: {
            sql: {
              type: 'string',
              description:
                'One SELECT over `visits`. Validate it with data_validate first.',
            },
            opportunity_ids: {
              type: 'array',
              items: { type: 'integer' },
              description:
                'Optional (not on a space’s page): run it in its own tab over these opportunities (the person must hold them).',
            },
            program_ids: {
              type: 'array',
              items: { type: 'integer' },
              description:
                'Optional (not on a space’s page): query these programs -- every opportunity of each the person holds.',
            },
            workflow: {
              type: 'object',
              description:
                'Optional (not on a space’s page), instead of opportunities and programs: a workflow, as {id, opportunity_id} or {id, program_id}. Its pipelines become tables p_<alias>.',
              properties: {
                id: { type: 'integer' },
                opportunity_id: { type: 'integer' },
                program_id: { type: 'integer' },
              },
              required: ['id'],
            },
            run: {
              type: 'boolean',
              description: 'Run it now so the person sees the result.',
            },
          },
          required: ['sql'],
        },
      },
    ],
  };
  // For tests and the page harness: call an action as canopy would.
  window.LABSDATA_ACTIONS = Object.fromEntries(
    Object.entries(ACTIONS).map(([name, [fn]]) => [name, fn]),
  );

  function registerAgentActions(host) {
    if (!host || !host.widget || !host.widget.registerAction) return;
    Object.entries(ACTIONS).forEach(([name, [fn, spec]]) =>
      host.widget.registerAction(name, fn, spec),
    );
  }
  if (window.canopyHost) registerAgentActions(window.canopyHost);
  else
    document.addEventListener(
      'canopy:ready',
      (e) => registerAgentActions(e.detail),
      { once: true },
    );
})();
