// The Data page's page actions: what the page's agent can do on the screen. Joined to the page by
// data.js, last, when everything they call is there.
window.LabsDataParts = window.LabsDataParts || {};
window.LabsDataParts.actions = function (page) {
  'use strict';
  const {
    $,
    cfg,
    openQueryTab,
    openSavedInTab,
    openVisit,
    run,
    showTab,
    space,
  } = page;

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
          await page.artifactsLoading;
          if (!space || !page.findSpaceArtifact(n))
            throw new Error(
              space
                ? 'No such artifact in this space.'
                : 'Artifacts are kept in a data space; this page has none open.',
            );
          const out = await page.openSpaceArtifact(n, { byAgent: true });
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
        if (space && page.findSpaceItem(n)) {
          const out = await page.openSpaceItem(n);
          return {
            ok: true,
            opened: true,
            tab: out.tab,
            outcome: out.ok ? 'shown_to_person' : 'error_shown_to_person',
          };
        }
        const mine = page.mySaved.find((q) => q.id === n);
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
        const out = await page.openArtifactDraft(draft);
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
        if (page.saving)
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
          page.openTableSaveDialog({ name, sql });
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
          if (!page.drawnDrafts.has(page.draftKey(artifact)))
            throw new Error(
              'Propose saving only a draft the person has seen drawn: show exactly this code and these queries with page_showArtifactDraft first (over data that is not synthetic, the person draws it).',
            );
          page.openArtifactSaveDialog(artifact);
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
        const target = page.openSaveDialog({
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
};
