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
// (data_actions.js), which run here, as the person, and return no rows.
//
// This file holds the selection, the canvas and running a query, and puts the others together
// (`page`, near the end): data_format, data_origin, data_results, data_artifacts,
// data_space_items, data_space, data_save and data_actions.
(function () {
  'use strict';
  const cfg = window.LABSDATA;
  const { csvCell, formatCell, toCsv } = window.LabsDataFormat;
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
  const notLoadedYet = (o) =>
    !o.cached_visits && !emptyAtConnect.has(o.opportunity_id);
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
    const missing = opps.filter(notLoadedYet);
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
    page.renderOrigin(described, note);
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
      if (!checking(got)) page.renderOrigin(got);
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
    const table = page.resultTable(data, {
      drillable,
      onDrill: drillInto,
      labels: shown,
    });
    page.appendResultCard(box, data, table, {
      trail: renderTrail(),
      drillable,
      shown,
      // Rows behind a cell are read again from where the cell was, not from the chips.
      rerun: () =>
        run({ keepTrail: true, over: trail.length ? lastSelection : null }),
    });
    $('ex-csv').disabled = !data.rows.length;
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
                page.openSaveDialog({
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
      const table = page.resultTable(data, { labels: shown, ownSources });
      page.appendResultCard(out, data, table, {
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
    // The figure counts the visits held here, so visits not loaded yet cost nothing in it.
    const opps = (described && described.opportunities) || [];
    const missing = opps.filter(notLoadedYet).length;
    const noneLoaded = missing > 0 && !opps.some((o) => o.cached_visits);
    const lines = [
      el(
        'p',
        { class: 'text-sm' },
        el(
          'b',
          {},
          noneLoaded
            ? 'None of this data is loaded yet, so there is nothing to estimate. Load it, then estimate again.'
            : VERDICT_TEXT[est.verdict] || '',
        ),
      ),
    ];
    if (missing && !noneLoaded)
      lines.push(
        el(
          'div',
          { class: 'ex-warn' },
          `This leaves out ${missing} opportunit${missing === 1 ? 'y' : 'ies'} not loaded yet; the query will take longer once ${missing === 1 ? 'it is' : 'they are'} loaded.`,
        ),
      );
    if (est.seconds !== undefined && !noneLoaded) {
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
      onOpenVersion = page.openSpaceItem,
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
            onOpen: (item) => page.openSpaceItem(item.id),
            onDelete: page.deleteSpaceItem,
            versions: q.versions,
          }),
        ),
      );
    } catch (e) {
      box.replaceChildren(emptyLine(e.message || 'Could not load this space.'));
    }
  }

  // ---- the other files --------------------------------------------------------
  // What they share. A function or a fixed thing is taken from it once; what changes is read from
  // it each time (the accessors), and so is anything another of the files gives it.
  const page = {
    $,
    cfg,
    changeList,
    describe,
    get described() {
      return described;
    },
    set described(value) {
      described = value;
    },
    displayFor,
    el,
    emptyAtConnect,
    emptyLine,
    getJson,
    hasSelection,
    idUrl,
    inSpace,
    isManager,
    loadSaved,
    loadSpaceItems,
    get loading() {
      return loading;
    },
    get loadsDone() {
      return loadsDone;
    },
    get mySaved() {
      return mySaved;
    },
    openQueryTab,
    openSavedInTab,
    openTab,
    openVisit,
    get openable() {
      return openable;
    },
    set openable(value) {
      openable = value;
    },
    options,
    post,
    programById,
    renderChips,
    revealCanvas,
    run,
    savedRow,
    seedFromSpace,
    selected,
    selectionBody,
    show,
    showTab,
    space,
    spaceApi,
    get spaceItems() {
      return spaceItems;
    },
    state,
    watchLoad,
  };
  const join = (given) =>
    Object.defineProperties(
      page,
      Object.getOwnPropertyDescriptors(given || {}),
    );
  const parts = window.LabsDataParts;
  join(parts.origin(page));
  join(parts.results(page));
  join(parts.artifacts(page));
  join(parts.spaceItems(page));
  join(parts.space(page));
  join(parts.save(page));

  // ---- wiring ----------------------------------------------------------------

  function on(id, event, fn) {
    const node = $(id);
    if (node) node.addEventListener(event, fn);
  }

  on('ex-save', 'click', page.save);
  on('ex-save-confirm', 'click', page.confirmSave);
  on('ex-save-cancel', 'click', page.cancelSave);
  on('ex-save-target', 'change', page.showNewSpaceName);
  on('ex-save-as-table', 'change', page.toggleSaveAsTable);
  on('ex-save-name', 'keydown', (e) => {
    if (e.key === 'Enter') page.confirmSave();
  });
  on('ex-save-dialog', 'keydown', page.saveDialogKeys);
  on('ex-space-switch', 'change', (e) => page.goToSpace(e.target.value));
  on('ex-space-new', 'click', page.newSpace);
  on('ex-space-archive', 'click', page.archiveSpace);
  on('ex-sources-edit', 'click', page.startEditingSources);
  on('ex-sources-cancel', 'click', page.cancelEditingSources);
  on('ex-sources-save', 'click', page.saveSources);
  on('ex-audience', 'change', (e) => page.manageSetAudience(e.target.value));
  on('ex-timeout', 'change', (e) => page.manageSetTimeout(e.target.value));
  on('ex-manager-add-btn', 'click', page.manageAddManager);
  on('ex-manager-person', 'keydown', (e) => {
    if (e.key === 'Enter') page.manageAddManager();
  });
  on('ex-manager-admin-btn', 'click', page.manageAdminAddManager);
  on('ex-conversation-save', 'click', page.saveConversation);
  on('ex-conversation-label', 'keydown', (e) => {
    if (e.key === 'Enter') page.saveConversation();
  });
  // The panel reports the conversation it has open (SDK >= 0.22.1); an older panel is
  // asked when the person comes to save (focus).
  document.addEventListener('canopy:session', (e) => {
    page.panelSession = e.detail || null;
    page.renderConversationSave();
  });
  on('ex-conversation-label', 'focus', page.renderConversationSave);
  on('ex-conversations-card', 'mouseenter', page.renderConversationSave);
  $('ex-add').addEventListener('input', renderPicker);
  $('ex-add').addEventListener('focus', renderPicker);
  $('ex-add').addEventListener('keydown', (e) => {
    if (e.key === 'Escape') closePicker();
  });
  document.addEventListener('click', (e) => {
    if (!e.target.closest('.ex-picker')) $('ex-add-results').hidden = true;
    if (!e.target.closest('.ex-more')) page.closeMore();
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
  page.renderSpaceNotice();
  page.renderAccess();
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
  page.loadSpaceArtifacts();
  page.loadKeptTables();
  page.loadConversations();
  // A card's Save: highlight Save and, once the spaces are known, open the dialog on
  // the space matching the card's selection (or My queries). Nothing saves by itself.
  const spacesLoaded = page.loadSpaces();
  if (intent.save) {
    page.offerSpace = !space;
    $('ex-save').classList.add('ready');
    $('ex-save').focus();
    if ($('ex-save-dialog'))
      spacesLoaded.then(() =>
        describedReady.then(() =>
          page.openSaveDialog({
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

  parts.actions(page);
})();
