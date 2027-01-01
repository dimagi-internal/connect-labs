// The Data page (/labs/data/): its CSV export guards against formula injection and
// opens in Excel as UTF-8, and a link from a result card (?run=1&download=1) runs the
// query once and highlights Download CSV -- never downloading by itself. On a data
// space's page every call sends the space alone, and the agent's page actions switch
// the canvas, as the person, returning no rows.
import { describe, it, expect } from 'vitest';
import { readFileSync } from 'node:fs';
import { Window } from 'happy-dom';

const read = (name) =>
  readFileSync(new URL(`./${name}`, import.meta.url), 'utf8');
// The page's own files, in the order the template loads them.
const FILES = [
  ...readFileSync(
    new URL('../../templates/labsdata/index.html', import.meta.url),
    'utf8',
  ).matchAll(/'labsdata\/(data\w*\.js)'/g),
].map((m) => m[1]);
const ACTIONS_FILE = read('data_actions.js');
// The chart module the page loads before data.js (the results card's own, inlined there).
const CHART = readFileSync(
  new URL('./result_chart.js', import.meta.url),
  'utf8',
);
const VISIT_VIEW = readFileSync(
  new URL('./visit_view.js', import.meta.url),
  'utf8',
);

function tick() {
  return new Promise((resolve) => setTimeout(resolve, 0));
}

async function settle() {
  for (let i = 0; i < 12; i++) await tick();
}

const SPACE = {
  id: 42,
  name: 'Team space',
  description: '',
  sources: {
    programs: [],
    opportunities: [{ id: 7, name: 'Opp', llo: 'LLO', program_id: null }],
    workflow: null,
  },
  opportunity_ids: [7],
  program_ids: [],
  workflow: null,
  new_in_programs: [],
  changed: null,
  audience: 'holders',
  managers: [{ id: 3, username: 'ana' }],
  is_manager: true,
};
// The same space as one of its members (not a manager) sees it.
const MEMBER_SPACE = { ...SPACE, is_manager: false };

const RESULT = {
  columns: ['name', 'n'],
  rows: [['=cmd', 1]],
  row_count: 1,
  truncated: false,
  elapsed_ms: 2,
  opportunities: [{ id: 7, name: 'Opp' }],
};

function mount({
  intent = {},
  selected = true,
  result,
  saved,
  space = null,
  groups = [],
  items = [],
  queryFails = false,
  panel = false,
  canAdminAssign = false,
  conversations = [],
  // The visit a read finds, and the answer to a read of its form's own words.
  visit = { visit_id: 'v1' },
  labels = null,
  // The opportunities' cached visit counts, as describe reports them: before a load from
  // Connect, and after one.
  cached = 3,
  cachedAfterLoad = 3,
  // What a load from Connect reports per opportunity (describe's `loaded`).
  loadedReport = [],
  // Hold a load from Connect until the test releases it (mount returns releaseLoad).
  holdLoad = false,
  // The space's artifacts (GET artifacts/), and whether a draft's data is all synthetic.
  artifacts = [],
  // What running an artifact's queries answers, when not the one good query.
  artifactResults = null,
  // The space's kept tables (GET tables/).
  tables = [],
  draftGenerated = true,
  // The reports that bring the programme's indicators (POST indicator-workflows/).
  offers = [],
  // What describe says the selection can query, beyond opportunities.
  describes = {},
  // The workflow sandbox host (static/js/space-artifact.tsx), or none (switched off).
  sandbox = { src: '/labs/sandbox/render/', origin: 'https://labs.example' },
} = {}) {
  const window = new Window({ url: 'https://labs.example/labs/data/' });
  const document = window.document;
  const options = {
    opportunities: [{ id: 7, name: 'Opp', llo: 'LLO', program_id: null }],
    programs: [],
    initial: {
      workflow: null,
      opportunity_ids: selected && !space ? [7] : [],
      program_ids: [],
    },
    space,
    can_admin_assign: canAdminAssign,
  };
  document.body.innerHTML = `
    <script type="application/json" id="labsdata-options">${JSON.stringify(options)}</script>
    <select id="ex-space-switch"></select><button id="ex-space-new">New</button>
    <details id="ex-space-more" class="ex-more" hidden><summary>More</summary>
      <button id="ex-sources-edit">Update</button><button id="ex-space-archive">Archive</button></details>
    <div id="ex-space-notice"></div>
    <div id="ex-chips"></div><div id="ex-hold-error" hidden><button id="ex-hold-retry">Try again</button></div><div class="ex-picker"><input id="ex-add"><div id="ex-add-results"></div></div>
    <button id="ex-wf-btn">Workflow</button><span id="ex-wf-hint"></span><div id="ex-wf-list"></div>
    <div id="ex-indicator-offer" hidden></div>
    <div id="ex-sources-card"></div><button id="ex-sources-save" hidden>Save</button>
    <button id="ex-sources-cancel" hidden>Cancel</button>
    <div id="ex-cache"></div><div id="ex-origin-card" hidden><div id="ex-origin"></div></div><div id="ex-tables"></div><span id="ex-tables-hint"></span>
    <div id="ex-space-items"></div><div id="ex-artifacts"></div><div id="ex-kept-tables"></div><div id="ex-saved-card"${space ? ' hidden' : ''}><div id="ex-saved"></div></div>
    <div id="ex-conversations-card"><div id="ex-conversations"></div>
      <input id="ex-conversation-label"><button id="ex-conversation-save" disabled>Save this conversation</button>
      <p id="ex-conversation-hint"></p><div id="ex-conversation-error" hidden></div></div>
    <div id="ex-access-card"><select id="ex-audience" hidden><option value="holders"></option>
      <option value="private"></option></select><p id="ex-audience-text"></p>
      <div id="ex-managers"></div>
      <div id="ex-manager-add" hidden><input id="ex-manager-person"><button id="ex-manager-add-btn">Add</button></div>
      <div id="ex-manager-admin" hidden><input id="ex-manager-admin-person"><button id="ex-manager-admin-btn">Assign</button></div>
      <div id="ex-access-error" hidden></div></div>
    <div id="ex-tabs"></div>
    <div id="ex-panes"><div id="ex-pane-editor" data-tab="editor">
      <textarea id="ex-sql">SELECT 1</textarea>
      <button id="ex-run">Run</button><button id="ex-explain">Estimate</button><input id="ex-max" value="500">
      <button id="ex-save" class="ex-btn ghost">Save query</button>
      <button id="ex-csv" class="ex-btn ghost" disabled>Download CSV</button>
      <div id="ex-result"></div>
    </div></div>
    <div id="ex-save-dialog" hidden><h2 id="ex-save-title">Save query</h2><p id="ex-save-hint">The query is saved.</p><input id="ex-save-name"><select id="ex-save-target"></select>
      <label id="ex-save-table-opt" hidden><input type="checkbox" id="ex-save-as-table"></label>
      <label id="ex-save-space" hidden><input id="ex-save-space-name"></label>
      <pre id="ex-save-sql"></pre><div id="ex-save-error" hidden></div>
      <button id="ex-save-cancel">Cancel</button><button id="ex-save-confirm">Save</button></div>
    <script type="application/json" id="ex-open-intent">${JSON.stringify(intent)}</script>`;
  const posts = [];
  const gets = [];
  let releaseLoad = null;
  window.LABSDATA = {
    describeUrl: '/d',
    pipelineFieldsUrl: '/pf',
    queryUrl: '/q',
    explainUrl: '/ex',
    visitsUrl: '/v',
    questionLabelsUrl: '/ql',
    savedUrl: '/s/',
    indexUrl: '/labs/data/',
    spacesUrl: '/sp/',
    spacePageUrl: '/labs/data/space/0/',
    spaceApiUrl: '/sp/0/',
    indicatorWorkflowsUrl: '/iw/',
    registriesUrl: '/r/',
    pipelinesUrl: '/pl/',
    artifactDraftUrl: '/draft',
    sandbox,
    csrf: 't',
    ...(panel
      ? {
          pageHoldsUrl: '/ph',
          panelPageToken: 'page-token',
          panelHolds: 'signed',
        }
      : {}),
  };
  const ok = (body) => ({ ok: true, status: 200, json: async () => body });
  window.fetch = async (url, init) => {
    if (!init || !init.body) {
      gets.push(url);
      if (url === '/sp/') return ok({ groups });
      if (url === '/r/')
        return ok({
          registries: [
            {
              id: 28030,
              name: 'KMC working copy',
              is_shared: true,
              registry: {
                registry_id: 28030,
                name: 'KMC working copy',
                public: true,
              },
            },
          ],
        });
      if (url.startsWith('/pl/?'))
        return ok({
          pipelines: [
            {
              id: 19776,
              name: 'KMC children',
              where: 'shared',
              in_workflow: false,
              pipeline: {
                pipeline_id: 19776,
                name: 'KMC children',
                home_scope: { public: true },
              },
            },
            {
              id: 11,
              name: 'kmc base',
              where: 'Opp',
              in_workflow: true,
              pipeline: { pipeline_id: 11, name: 'kmc base' },
            },
          ],
        });
      if (url === '/sp/42/items/') return ok({ space_id: 42, items });
      if (url === '/sp/42/conversations/')
        return ok({ space_id: 42, conversations });
      if (url === '/sp/42/artifacts/') return ok({ space_id: 42, artifacts });
      if (url === '/sp/42/tables/') return ok({ space_id: 42, tables });
      return ok({ saved: saved || [] });
    }
    posts.push({ url, body: JSON.parse(init.body) });
    if (holdLoad && url === '/d' && JSON.parse(init.body).load_missing)
      await new Promise((resolve) => (releaseLoad = resolve));
    if (url.endsWith('/conversations/'))
      return ok({
        conversation: { id: 9, session_id: JSON.parse(init.body).session_id },
      });
    if (url === '/iw/') return ok({ workflows: offers });
    if (url === '/sp/') return ok({ space: { id: 77 } });
    if (url === '/s/' || url.endsWith('/items/') || url.endsWith('/artifacts/'))
      return ok({ saved: { id: 1, version: 2 } });
    if (url === '/draft')
      return ok({
        results: { by_month: { columns: ['n'], rows: [[3]] } },
        all_generated: draftGenerated,
      });
    if (/\/artifacts\/\d+\/run\/$/.test(url))
      return ok({
        artifact: {
          id: 6,
          name: 'Saved art',
          version: 1,
          code: 'function A() { return <b>saved</b>; }',
          queries: [{ name: 'by_month', sql: 'SELECT 6', max_rows: 50 }],
        },
        results: artifactResults || {
          by_month: { columns: ['n'], rows: [[6]] },
        },
        all_generated: draftGenerated,
      });
    if (url === '/q' && queryFails)
      return {
        ok: false,
        status: 400,
        json: async () => ({
          error: 'sql',
          message: 'invalid input syntax for type numeric: "a secret"',
        }),
      };
    if (url === '/ex')
      return ok({
        estimate: { verdict: 'fits', seconds: 0, time_limit_seconds: 30 },
        relations: ['visits'],
      });
    if (url === '/v') return ok({ visits: [visit], not_found: [] });
    if (url === '/ql')
      return labels
        ? ok(labels)
        : { ok: false, status: 500, json: async () => ({}) };
    const body =
      url === '/q'
        ? result || RESULT
        : {
            opportunities: [
              {
                opportunity_id: 7,
                opportunity_name: 'Opp',
                cached_visits: JSON.parse(init.body).load_missing
                  ? cachedAfterLoad
                  : cached,
              },
            ],
            // A list of lists: one report per load call, in turn.
            loaded: !JSON.parse(init.body).load_missing
              ? []
              : Array.isArray((loadedReport || [])[0])
                ? loadedReport.shift()
                : loadedReport,
            relations: {},
            fields: [],
            sampled_visits: 0,
            ...describes,
          };
    return ok(body);
  };
  // The pauses between two calls of one load, held until the test ends one.
  const pauses = [];
  const realSetTimeout = window.setTimeout.bind(window);
  window.setTimeout = (fn, ms, ...rest) =>
    ms >= 5000 ? pauses.push({ ms, end: fn }) : realSetTimeout(fn, ms, ...rest);
  const clicks = [];
  window.URL.createObjectURL = () => 'blob:x';
  window.HTMLAnchorElement.prototype.click = function () {
    clicks.push(this.getAttribute('download'));
  };
  // The sandbox host the space-artifact bundle publishes: what it was asked to draw.
  const drawn = [];
  window.LabsArtifact = {
    mount: (container, input) => {
      drawn.push({ container, input });
      return { update() {}, destroy() {} };
    },
  };
  window.eval(CHART);
  window.eval(VISIT_VIEW);
  for (const name of FILES) window.eval(read(name));
  return {
    window,
    document,
    posts,
    gets,
    clicks,
    drawn,
    pauses,
    releaseLoad: () => releaseLoad && releaseLoad(),
  };
}

describe('the tables a selection can query', () => {
  const visits = {
    grain: 'one row per visit',
    columns: [{ name: 'visit_id', type: 'text' }],
  };
  const semantic = {
    relations: {
      sem_baby: { grain: 'one row per baby', columns: [{ name: 'age_days' }] },
      sem_indicators: {
        grain: 'one row per indicator and grain',
        columns: [{ name: 'value', type: 'numeric', means: 'The figure' }],
      },
    },
    indicators: [
      { indicator: 'lost_by_day_28', title: 'Lost', plain: 'Babies not seen.' },
    ],
  };

  it('lists the indicators first, each by name', async () => {
    const { document } = mount({
      describes: { relations: { visits }, semantic },
    });
    await settle();
    const names = [...document.querySelectorAll('#ex-tables .ex-name')];
    expect(names.map((n) => n.textContent)).toEqual([
      'sem_indicators',
      'sem_baby',
      'visits',
    ]);
    expect(document.getElementById('ex-tables-hint').textContent).toContain(
      'sem_indicators',
    );
    const lost = [...document.querySelectorAll('#ex-tables .ex-col')].find(
      (b) => b.textContent === 'lost_by_day_28',
    );
    expect(lost.title).toBe('Lost — Babies not seen.');
    document.getElementById('ex-sql').value = '';
    lost.click();
    expect(document.getElementById('ex-sql').value).toBe("'lost_by_day_28'");
  });

  it('shows a column with no type without saying undefined', async () => {
    const { document } = mount({ describes: { semantic } });
    await settle();
    expect(document.getElementById('ex-tables').innerHTML).not.toContain(
      'undefined',
    );
  });

  it('lists only visits when no workflow brings indicators', async () => {
    const { document } = mount({ describes: { relations: { visits } } });
    await settle();
    expect(document.querySelectorAll('#ex-tables .ex-name').length).toBe(1);
  });
});

describe('the CSV export', () => {
  const { window } = mount();
  const { csvCell, toCsv } = window.LABSDATA_CSV;

  it('prefixes a text cell that would run as a formula', () => {
    for (const s of ['=SUM(A1)', '+1+1', '-2+3', '@cmd', '\tx', '\rx'])
      expect(csvCell(s).replace(/^"|"$/g, '').startsWith("'")).toBe(true);
    // Fullwidth forms some spreadsheets also evaluate.
    expect(csvCell('＝1+1')).toBe("'＝1+1");
  });

  it('leaves numbers, and text that is only a number, alone', () => {
    expect(csvCell(-12.5)).toBe('-12.5');
    expect(csvCell('-12.5')).toBe('-12.5');
    expect(csvCell('+3e5')).toBe('+3e5');
    expect(csvCell('home')).toBe('home');
    expect(csvCell(null)).toBe('');
  });

  it('quotes commas, quotes and line breaks, with CRLF rows', () => {
    expect(csvCell('a,"b"')).toBe('"a,""b"""');
    expect(toCsv(['a', 'b'], [[1, 'x\ny']])).toBe('a,b\r\n1,"x\ny"\r\n');
  });
});

describe('a link from a result card', () => {
  it('runs the query once on open and highlights Download CSV, downloading nothing', async () => {
    const { document, posts, clicks } = mount({
      intent: { run: true, download: true },
    });
    await settle();
    const runs = posts.filter((p) => p.url === '/q');
    expect(runs).toHaveLength(1);
    expect(runs[0].body).toMatchObject({
      opportunity_ids: [7],
      sql: 'SELECT 1',
      max_rows: 500,
    });
    const button = document.getElementById('ex-csv');
    expect(button.disabled).toBe(false);
    expect(button.classList.contains('ready')).toBe(true);
    expect(clicks).toEqual([]);
    button.click();
    expect(clicks).toHaveLength(1);
    expect(clicks[0]).toMatch(/^labs-data-\d{8}-\d{6}\.csv$/);
  });

  it('runs nothing without the run hint', async () => {
    const { posts } = mount({ intent: { run: false, download: true } });
    await settle();
    expect(posts.filter((p) => p.url === '/q')).toHaveLength(0);
  });
});

describe('saving a query', () => {
  it('a card link opens the Save dialog and saves nothing until the person names it', async () => {
    const display = { columns: { n: { label: 'Visits' } } };
    const { document, posts } = mount({
      intent: { save: true, display },
    });
    await settle();
    const button = document.getElementById('ex-save');
    expect(button.classList.contains('ready')).toBe(true);
    expect(document.getElementById('ex-save-dialog').hidden).toBe(false);
    expect(posts.filter((p) => p.url === '/s/')).toHaveLength(0);
    // No space holds this selection: the dialog offers to make one; the person keeps it
    // in their own queries instead.
    expect(document.getElementById('ex-save-target').value).toBe('new');
    expect(document.getElementById('ex-save-space').hidden).toBe(false);
    document.getElementById('ex-save-target').value = '';
    document.getElementById('ex-save-name').value = 'Visits by place';
    document.getElementById('ex-save-confirm').click();
    await settle();
    const saves = posts.filter((p) => p.url === '/s/');
    expect(saves).toHaveLength(1);
    // The query, its opportunities, row cap and display -- never rows.
    expect(saves[0].body).toEqual({
      name: 'Visits by place',
      sql: 'SELECT 1',
      opportunity_ids: [7],
      program_ids: [],
      max_rows: 500,
      display,
    });
  });

  it('a card link with no space for its selection makes one, then saves the query in it', async () => {
    const { window, document, posts } = mount({ intent: { save: true } });
    await settle();
    const assigned = [];
    window.location.assign = (u) => assigned.push(u);
    document.getElementById('ex-save-name').value = 'Visits by place';
    document.getElementById('ex-save-confirm').click();
    await settle();
    // Unnamed, nothing is made.
    expect(document.getElementById('ex-save-error').textContent).toMatch(
      /Name the new space/,
    );
    expect(posts.filter((p) => p.url === '/sp/')).toHaveLength(0);
    document.getElementById('ex-save-space-name').value = 'My programme';
    document.getElementById('ex-save-confirm').click();
    await settle();
    expect(posts.filter((p) => p.url === '/sp/').pop().body).toEqual({
      name: 'My programme',
      opportunity_ids: [7],
      program_ids: [],
    });
    expect(
      posts.filter((p) => p.url === '/sp/77/items/').pop().body,
    ).toMatchObject({
      name: 'Visits by place',
      sql: 'SELECT 1',
    });
    expect(assigned).toEqual(['/labs/data/space/77/']);
  });

  it('a card link defaults to the space whose sources match its selection', async () => {
    const { document, posts } = mount({
      intent: { save: true },
      groups: [
        {
          key: 'opportunity:7',
          label: 'Opportunity: Opp',
          spaces: [
            {
              id: 42,
              name: 'Team space',
              opportunity_ids: [7],
              program_ids: [],
              workflow: null,
            },
          ],
        },
      ],
    });
    await settle();
    expect(document.getElementById('ex-save-target').value).toBe('42');
    document.getElementById('ex-save-name').value = 'Into the space';
    document.getElementById('ex-save-confirm').click();
    await settle();
    const saves = posts.filter((p) => p.url === '/sp/42/items/');
    expect(saves).toHaveLength(1);
    expect(saves[0].body).toEqual({
      name: 'Into the space',
      sql: 'SELECT 1',
      max_rows: 500,
      display: null,
    });
  });

  it('opening a saved query runs it again, as the person, with its labels', async () => {
    const { document, posts } = mount({
      selected: false,
      saved: [
        {
          id: 3,
          name: 'By place',
          sql: 'SELECT place, n FROM x',
          selection: { opportunity_ids: [7], program_ids: [], workflow: null },
          max_rows: 50,
          display: { columns: { n: { label: 'Visits' } } },
          version: 1,
        },
      ],
      result: {
        columns: ['place', 'n'],
        rows: [['home', 3]],
        row_count: 1,
        truncated: false,
        elapsed_ms: 1,
        opportunities: [{ id: 7, name: 'Opp' }],
      },
    });
    await settle();
    document.querySelector('#ex-saved button.open').click();
    await settle();
    const runs = posts.filter((p) => p.url === '/q');
    expect(runs).toHaveLength(1);
    expect(runs[0].body).toEqual({
      opportunity_ids: [7],
      program_ids: [],
      sql: 'SELECT place, n FROM x',
      max_rows: 50,
    });
    const th = document.querySelectorAll('#ex-result th');
    expect(th[1].textContent).toBe('Visits');
    expect(th[1].getAttribute('title')).toBe('n');
  });

  it('a result over opportunities with nothing cached says it is not a real zero', async () => {
    const { document } = mount({
      selected: false,
      saved: [
        {
          id: 5,
          name: 'Count',
          sql: 'SELECT count(*) AS n FROM visits',
          selection: { opportunity_ids: [7], program_ids: [], workflow: null },
          max_rows: 50,
          display: null,
          version: 1,
        },
      ],
      result: {
        columns: ['n'],
        rows: [[0]],
        row_count: 1,
        truncated: false,
        elapsed_ms: 1,
        opportunities: [{ id: 7, name: 'Opp', cached_at: null }],
      },
    });
    await settle();
    document.querySelector('#ex-saved button.open').click();
    await settle();
    const warn = document.querySelector('#ex-result .ex-warn');
    expect(warn.textContent).toContain('not a real zero');
    expect(warn.textContent).toContain('Load them from Connect');
  });

  it('a saved display formats its cells: a month as a month, a fraction as a percent', async () => {
    const { document } = mount({
      selected: false,
      saved: [
        {
          id: 4,
          name: 'Monthly',
          sql: 'SELECT m, r, n FROM x',
          selection: { opportunity_ids: [7], program_ids: [], workflow: null },
          max_rows: 50,
          display: {
            columns: {
              m: { label: 'Month', format: 'month' },
              r: { label: 'Rate', format: 'percent_1' },
              n: { label: 'Visits', format: 'number_0' },
            },
          },
          version: 1,
        },
      ],
      result: {
        columns: ['m', 'r', 'n'],
        rows: [['2025-05-01T00:00:00+00:00', 0.253, '1234.4']],
        row_count: 1,
        truncated: false,
        elapsed_ms: 1,
        opportunities: [{ id: 7, name: 'Opp' }],
      },
    });
    await settle();
    document.querySelector('#ex-saved button.open').click();
    await settle();
    const td = [...document.querySelectorAll('#ex-result td')].map(
      (c) => c.textContent,
    );
    expect(td[0]).toBe('May 2025');
    expect(td[1]).toMatch(/^25\.3\s?%$/);
    expect(td[2]).toBe((1234).toLocaleString());
  });
});

describe("the page's agent reads what is on screen", () => {
  const MINE = {
    id: 3,
    name: 'Elsewhere',
    sql: 'SELECT 3',
    selection: { opportunity_ids: [9], program_ids: [], workflow: null },
    max_rows: 50,
    display: null,
    version: 1,
  };
  const told = (posts) => posts.filter((p) => p.url === '/ph');
  const chips = (document) =>
    [...document.querySelectorAll('#ex-chips .ex-chip')].map((c) =>
      c.textContent.replace('×', '').trim(),
    );

  it('loading tells labs nothing: labs signed the selection it drew', async () => {
    const { posts } = mount({ panel: true });
    await settle();
    expect(told(posts)).toEqual([]);
  });

  it("the person's own click tells labs the new selection, in their own session", async () => {
    const { document, posts } = mount({ panel: true });
    await settle();
    document.querySelector('#ex-chips button').click();
    await settle();
    expect(told(posts)).toHaveLength(1);
    expect(told(posts)[0].body).toEqual({
      page_token: 'page-token',
      page_holds: 'signed',
      opportunity_ids: [],
      program_ids: [],
      seq: expect.any(Number),
    });
  });

  it('tells labs one change at a time, the latest last and numbered higher', async () => {
    const { window, document } = mount({ panel: true, saved: [MINE] });
    await settle();
    const asked = [];
    const answers = [];
    answering(window, '/ph', (body) => {
      asked.push(body);
      return new Promise((resolve) => answers.push(() => resolve(json({}))));
    });
    document.querySelector('#ex-saved button.open').click();
    document.querySelector('#ex-chips button').click();
    await settle();
    // The narrower choice waits for the first report: sent beside it, it could be undone.
    expect(asked.map((b) => b.opportunity_ids)).toEqual([[9]]);
    answers[0]();
    await settle();
    expect(asked.map((b) => b.opportunity_ids)).toEqual([[9], []]);
    expect(asked[1].seq).toBeGreaterThan(asked[0].seq);
  });

  it('tries a refused change again, then says the assistant still reads the old choice', async () => {
    const { window, document } = mount({ panel: true });
    await settle();
    const later = window.setTimeout;
    window.setTimeout = (fn, ms) => later(fn, ms < 5000 ? 0 : ms);
    let refuse = true;
    let asked = 0;
    answering(window, '/ph', () => {
      asked += 1;
      return refuse ? json({}, 500) : json({});
    });
    const error = document.getElementById('ex-hold-error');
    document.querySelector('#ex-chips button').click();
    await settle();
    expect(asked).toBe(3);
    expect(error.hidden).toBe(false);
    refuse = false;
    document.getElementById('ex-hold-retry').click();
    await settle();
    expect(asked).toBe(4);
    expect(error.hidden).toBe(true);
  });

  it("the person's click on one of their saved queries makes it the page's selection", async () => {
    const { document, posts } = mount({ panel: true, saved: [MINE] });
    await settle();
    document.querySelector('#ex-saved button.open').click();
    await settle();
    expect(told(posts).map((p) => p.body.opportunity_ids)).toEqual([[9]]);
  });

  it("the agent's openItem opens a saved query in its own tab and never widens the page", async () => {
    const { window, document, posts } = mount({ panel: true, saved: [MINE] });
    await settle();
    const before = chips(document);
    const ack = await window.LABSDATA_ACTIONS.openItem({
      kind: 'query',
      id: 3,
    });
    await settle();
    expect(ack).toMatchObject({
      ok: true,
      opened: true,
      outcome: 'shown_to_person',
    });
    expect(ack.tab).toBeTruthy();
    // Run in the tab over the query's own selection, as the person...
    expect(posts.filter((p) => p.url === '/q').pop().body).toEqual({
      opportunity_ids: [9],
      program_ids: [],
      sql: 'SELECT 3',
      max_rows: 50,
    });
    // ...while the page's selection, and what its agent may read, stay as they were.
    expect(told(posts)).toEqual([]);
    expect(chips(document)).toEqual(before);
    expect(new URL(window.location.href).searchParams.get('opps')).not.toBe(
      '9',
    );
  });

  it("the agent's data_set_query with sources of its own shows them in a tab, the page untouched", async () => {
    const { window, document, posts } = mount({ panel: true });
    await settle();
    const before = chips(document);
    const ack = await window.LABSDATA_ACTIONS.data_set_query({
      sql: 'SELECT 1',
      opportunity_ids: [9],
      program_ids: [4],
    });
    await settle();
    expect(ack).toMatchObject({ ok: true, outcome: 'shown_to_person' });
    expect(posts.filter((p) => p.url === '/q').pop().body).toMatchObject({
      opportunity_ids: [9],
      program_ids: [4],
    });
    const wf = await window.LABSDATA_ACTIONS.data_set_query({
      sql: 'SELECT 2',
      workflow: { id: 5, program_id: 4 },
    });
    expect(wf).toMatchObject({ ok: true });
    expect(posts.filter((p) => p.url === '/q').pop().body).toMatchObject({
      workflow: { id: 5, program_id: 4 },
    });
    expect(told(posts)).toEqual([]);
    expect(chips(document)).toEqual(before);
  });

  it('no page action reaches the selection: none touches it or reports it', () => {
    // Structural: the page actions' code never names what changes or reports the selection.
    const actions = ACTIONS_FILE.slice(
      ACTIONS_FILE.indexOf('const ACTIONS = {'),
      ACTIONS_FILE.indexOf('window.LABSDATA_ACTIONS ='),
    );
    expect(actions.length).toBeGreaterThan(1000);
    for (const forbidden of [
      'reportSelection(',
      'changed(',
      'openSaved(',
      'takeSelection(',
      'takeWorkflow(',
      'state.opps =',
      'state.programs =',
      'state.workflow =',
    ])
      expect(actions).not.toContain(forbidden);
  });

  it('a space page never tells labs: its selection is the space', async () => {
    const { posts } = mount({ panel: true, space: SPACE });
    await settle();
    expect(told(posts)).toEqual([]);
  });

  it('without a panel there is nothing to tell', async () => {
    const { document, posts } = mount();
    await settle();
    document.querySelector('#ex-chips button').click();
    await settle();
    expect(told(posts)).toEqual([]);
  });
});

describe('a data space page', () => {
  it('reads the space alone: every call sends space_id, and its sources are locked', async () => {
    const { document, posts } = mount({ space: SPACE });
    await settle();
    const described = posts.filter((p) => p.url === '/d');
    expect(described[0].body).toEqual({ space_id: 42, load_missing: false });
    document.getElementById('ex-run').click();
    await settle();
    const run = posts.find((p) => p.url === '/q');
    expect(run.body).toEqual({ space_id: 42, sql: 'SELECT 1', max_rows: 500 });
    // A source chip has no remove button; Update sources is offered instead.
    expect(document.querySelector('#ex-chips button')).toBeNull();
    expect(document.getElementById('ex-sources-edit').hidden).toBe(false);
    expect(document.querySelector('.ex-picker').hidden).toBe(true);
  });

  it('Update sources asks before changing them, and sends the confirm', async () => {
    const { window, document, posts } = mount({ space: SPACE });
    await settle();
    document.getElementById('ex-sources-edit').click();
    await settle();
    // Editing: chips can be removed, and the describe reads the edited selection.
    expect(document.querySelector('#ex-chips button')).not.toBeNull();
    window.confirm = () => false;
    document.getElementById('ex-sources-save').click();
    await settle();
    expect(posts.filter((p) => p.url.endsWith('/sources/'))).toHaveLength(0);
    window.confirm = () => true;
    window.location.reload = () => {};
    document.getElementById('ex-sources-save').click();
    await settle();
    const changed = posts.filter((p) => p.url === '/sp/42/sources/');
    expect(changed).toHaveLength(1);
    expect(changed[0].body).toEqual({
      confirm: true,
      opportunity_ids: [7],
      program_ids: [],
    });
  });
});

describe('a workflow space: Update sources adds a semantic registry', () => {
  const WF_SPACE = {
    ...SPACE,
    sources: {
      programs: [],
      opportunities: [{ id: 7, name: 'Opp', llo: 'LLO', program_id: null }],
      workflow: { id: 5, opportunity_id: 7, name: 'KC Pulse' },
    },
    workflow: { id: 5, opportunity_id: 7 },
  };

  it('the box is typeable with a workflow, offers registries, and saves the one chosen', async () => {
    const { window, document, posts } = mount({ space: WF_SPACE });
    await settle();
    document.getElementById('ex-sources-edit').click();
    await settle();
    const add = document.getElementById('ex-add');
    expect(add.disabled).toBe(false);
    expect(add.placeholder).toBe('add a pipeline or semantic registry…');
    add.dispatchEvent(new window.Event('focus'));
    add.focus();
    await settle();
    const option = [
      ...document.querySelectorAll('#ex-add-results .ex-option'),
    ].find((b) => b.textContent.includes('KMC working copy'));
    expect(option).toBeTruthy();
    option.click();
    await settle();
    expect(document.getElementById('ex-chips').textContent).toContain(
      'Registry: KMC working copy',
    );
    expect(add.disabled).toBe(false);
    expect(add.placeholder).toBe('add a pipeline…');
    window.confirm = () => true;
    window.location.reload = () => {};
    document.getElementById('ex-sources-save').click();
    await settle();
    const changed = posts.filter((p) => p.url === '/sp/42/sources/');
    expect(changed).toHaveLength(1);
    expect(changed[0].body).toEqual({
      confirm: true,
      workflow: {
        id: 5,
        opportunity_id: 7,
        registry: {
          registry_id: 28030,
          name: 'KMC working copy',
          public: true,
        },
      },
    });
  });

  it('adds a pipeline the workflow lacks under the alias typed, and saves it', async () => {
    const { window, document, posts, gets } = mount({ space: WF_SPACE });
    await settle();
    document.getElementById('ex-sources-edit').click();
    await settle();
    const add = document.getElementById('ex-add');
    add.dispatchEvent(new window.Event('focus'));
    add.focus();
    await settle();
    expect(gets).toContain('/pl/?workflow_id=5&opportunity_id=7');
    const options = [
      ...document.querySelectorAll('#ex-add-results .ex-option'),
    ].map((b) => b.textContent);
    // A pipeline the workflow already reads is not offered again.
    expect(options.some((t) => t.includes('kmc base'))).toBe(false);
    const option = [
      ...document.querySelectorAll('#ex-add-results .ex-option'),
    ].find((b) => b.textContent.includes('KMC children'));
    expect(option).toBeTruthy();
    window.prompt = () => 'Children';
    option.click();
    await settle();
    expect(document.getElementById('ex-chips').textContent).toContain(
      'Pipeline: KMC children',
    );
    expect(document.getElementById('ex-chips').textContent).toContain(
      'as children',
    );
    window.confirm = () => true;
    window.location.reload = () => {};
    document.getElementById('ex-sources-save').click();
    await settle();
    const changed = posts.filter((p) => p.url === '/sp/42/sources/');
    expect(changed).toHaveLength(1);
    expect(changed[0].body.workflow.pipelines).toEqual([
      {
        pipeline_id: 19776,
        name: 'KMC children',
        home_scope: { public: true },
        alias: 'children',
      },
    ]);
  });
});

describe('who can open a space, and its managers', () => {
  it('a member sees the audience and managers read-only, and no management buttons', async () => {
    const { document } = mount({
      space: MEMBER_SPACE,
      items: [
        {
          id: 5,
          name: 'Mine',
          sql: 'SELECT 1',
          can_delete: true,
          versions: [],
        },
        {
          id: 6,
          name: 'Theirs',
          sql: 'SELECT 1',
          can_delete: false,
          versions: [],
        },
      ],
    });
    await settle();
    expect(document.getElementById('ex-audience').hidden).toBe(true);
    expect(document.getElementById('ex-audience-text').textContent).toBe(
      'Anyone with access to the sources',
    );
    expect(document.getElementById('ex-managers').textContent).toContain('ana');
    expect(document.querySelector('#ex-managers button')).toBeNull();
    expect(document.getElementById('ex-manager-add').hidden).toBe(true);
    expect(document.getElementById('ex-manager-admin').hidden).toBe(true);
    expect(document.getElementById('ex-space-archive').hidden).toBe(true);
    expect(document.getElementById('ex-sources-edit').hidden).toBe(true);
    // Delete only on the item they saved.
    const rows = document.querySelectorAll('#ex-space-items .ex-saved-row');
    expect(rows[0].querySelector('.del')).not.toBeNull();
    expect(rows[1].querySelector('.del')).toBeNull();
  });

  it('a labs admin who is not a manager is offered Assign', async () => {
    const { document } = mount({ space: MEMBER_SPACE, canAdminAssign: true });
    await settle();
    expect(document.getElementById('ex-manager-admin').hidden).toBe(false);
  });

  it('a manager sets the audience (after a confirm) and adds and removes managers', async () => {
    const { window, document, posts } = mount({ space: SPACE });
    await settle();
    expect(document.getElementById('ex-audience').hidden).toBe(false);
    expect(document.getElementById('ex-space-archive').hidden).toBe(false);
    const audience = document.getElementById('ex-audience');
    window.confirm = () => false;
    audience.value = 'private';
    audience.dispatchEvent(new window.Event('change'));
    await settle();
    expect(posts.filter((p) => p.url.endsWith('/audience/'))).toHaveLength(0);
    window.confirm = () => true;
    audience.value = 'private';
    audience.dispatchEvent(new window.Event('change'));
    await settle();
    expect(posts.find((p) => p.url === '/sp/42/audience/').body).toEqual({
      audience: 'private',
    });
    document.getElementById('ex-manager-person').value = 'bo@invented.example';
    document.getElementById('ex-manager-add-btn').click();
    await settle();
    expect(posts.find((p) => p.url === '/sp/42/managers/').body).toEqual({
      person: 'bo@invented.example',
    });
    // The only manager cannot be removed (the server says last_manager): not offered.
    expect(document.querySelector('#ex-managers button')).toBeNull();
  });

  it('a manager removes another manager', async () => {
    const two = {
      ...SPACE,
      managers: [
        { id: 3, username: 'ana' },
        { id: 4, username: 'bo' },
      ],
    };
    const { window, document, posts } = mount({ space: two });
    await settle();
    window.confirm = () => true;
    document.querySelector('#ex-managers button').click();
    await settle();
    expect(posts.some((p) => p.url === '/sp/42/managers/3/remove/')).toBe(true);
  });
});

describe('page actions (the agent switching the canvas)', () => {
  it('showQuery runs the query in a new tab as the person and returns no rows', async () => {
    const { window, document, posts } = mount({ space: SPACE });
    await settle();
    const ack = await window.LABSDATA_ACTIONS.showQuery({
      sql: 'SELECT 2',
      title: 'Two',
      display: { columns: { n: { label: 'Visits' } } },
    });
    expect(ack).toMatchObject({
      ok: true,
      shown: true,
      outcome: 'shown_to_person',
    });
    expect(JSON.stringify(ack)).not.toContain('=cmd');
    const run = posts.filter((p) => p.url === '/q').pop();
    expect(run.body).toEqual({ space_id: 42, sql: 'SELECT 2', max_rows: 500 });
    // The editor is untouched; the result is in the new tab.
    expect(document.getElementById('ex-sql').value).toBe('SELECT 1');
    const tabs = document.querySelectorAll('#ex-tabs .ex-tab');
    expect(tabs).toHaveLength(2);
    expect(tabs[1].classList.contains('on')).toBe(true);
    expect(document.getElementById('ex-pane-editor').hidden).toBe(true);
    const pane = document.querySelector(`#ex-panes [data-tab="${ack.tab}"]`);
    expect(pane.querySelectorAll('th')[1].textContent).toBe('Visits');
  });

  it('showQuery reads through a workflow the person has not chosen, and leaves the selection', async () => {
    const workflow = { id: 9, program_id: 40 };
    const inSpace = mount({ space: SPACE });
    await settle();
    await inSpace.window.LABSDATA_ACTIONS.showQuery({ sql: 'S', workflow });
    expect(inSpace.posts.filter((p) => p.url === '/q').pop().body).toEqual({
      space_id: 42,
      workflow,
      sql: 'S',
      max_rows: 500,
    });

    const { window, document, posts } = mount({ panel: true });
    await settle();
    const ack = await window.LABSDATA_ACTIONS.showQuery({ sql: 'S', workflow });
    expect(posts.filter((p) => p.url === '/q').pop().body).toEqual({
      workflow,
      sql: 'S',
      max_rows: 500,
    });
    expect(posts.some((p) => p.url === '/ph')).toBe(false);
    expect(document.querySelector('#ex-chips .ex-chip.wf')).toBeNull();
    // Opening it in the editor is the person's click, and takes the workflow with it.
    const buttons = [
      ...document.querySelectorAll(`#ex-panes [data-tab="${ack.tab}"] button`),
    ].filter((b) => !b.hasAttribute('hidden'));
    expect(buttons.map((b) => b.textContent)).not.toContain('Save…');
    buttons
      .find((b) => b.textContent === 'Use its workflow and open in editor')
      .click();
    await settle();
    expect(posts.find((p) => p.url === '/ph').body.workflow).toEqual(workflow);
    expect(posts.filter((p) => p.url === '/q').pop().body.workflow).toEqual(
      workflow,
    );
  });

  it('showQuery refuses a workflow without its one scope', async () => {
    const { window } = mount();
    await settle();
    for (const workflow of [
      { id: 9 },
      { program_id: 40 },
      { id: 9, program_id: 40, opportunity_id: 7 },
    ])
      await expect(
        window.LABSDATA_ACTIONS.showQuery({ sql: 'S', workflow }),
      ).rejects.toThrow(/workflow must be/);
  });

  it('a failed showQuery tells the agent only the error code, never the message', async () => {
    const { window } = mount({ space: SPACE, queryFails: true });
    await settle();
    const ack = await window.LABSDATA_ACTIONS.showQuery({
      sql: 'SELECT x::numeric',
    });
    expect(ack.outcome).toBe('error_shown_to_person');
    expect(ack.error).toBe('sql');
    expect(JSON.stringify(ack)).not.toContain('a secret');
  });

  it('refuses bad input by throwing', async () => {
    const { window } = mount({ space: SPACE });
    await settle();
    const a = window.LABSDATA_ACTIONS;
    await expect(a.showQuery({ sql: '  ' })).rejects.toThrow(/sql/);
    await expect(
      a.showQuery({ sql: 'SELECT 1', display: 'x' }),
    ).rejects.toThrow(/display/);
    await expect(a.openItem({ kind: 'artifact', id: 1 })).rejects.toThrow(
      /No such artifact/,
    );
    await expect(a.openItem({ kind: 'query', id: 999 })).rejects.toThrow(
      /No such/,
    );
    await expect(a.showVisit({ visit_id: '../x' })).rejects.toThrow(/visit_id/);
    await expect(a.proposeSave({ sql: 'SELECT 1' })).rejects.toThrow(/name/);
    // On a space's page the sources are fixed.
    await expect(
      a.data_set_query({ sql: 'SELECT 1', opportunity_ids: [8] }),
    ).rejects.toThrow(/data space/);
  });

  it('proposeSave fills the dialog for this space and saves nothing', async () => {
    const { window, document, posts } = mount({ space: SPACE });
    await settle();
    const ack = await window.LABSDATA_ACTIONS.proposeSave({
      name: 'Weekly visits',
      sql: 'SELECT 3',
    });
    expect(ack).toMatchObject({ ok: true, proposed: true, saved: false });
    expect(document.getElementById('ex-save-dialog').hidden).toBe(false);
    expect(document.getElementById('ex-save-name').value).toBe('Weekly visits');
    expect(document.getElementById('ex-save-target').value).toBe('42');
    expect(posts.filter((p) => p.url.endsWith('/items/'))).toHaveLength(0);
  });

  it('proposeSave a table fills the dialog to keep it in this space and keeps nothing', async () => {
    const { window, document, posts } = mount({ space: SPACE });
    await settle();
    const a = window.LABSDATA_ACTIONS;
    await expect(
      a.proposeSave({ kind: 'table', name: 'Households', sql: 'SELECT 1' }),
    ).rejects.toThrow(/t_/);
    const ack = await a.proposeSave({
      kind: 'table',
      name: 't_households',
      sql: 'SELECT 3',
    });
    expect(ack).toMatchObject({ ok: true, proposed: true, saved: false });
    expect(document.getElementById('ex-save-title').textContent).toBe(
      'Save as a dataspace table',
    );
    expect(document.getElementById('ex-save-target').disabled).toBe(true);
    expect(posts.filter((p) => p.url.endsWith('/tables/'))).toHaveLength(0);
    // The person's click keeps it: the page's own POST, in this space.
    document.getElementById('ex-save-confirm').click();
    await settle();
    const kept = posts.filter((p) => p.url === '/sp/42/tables/');
    expect(kept).toEqual([
      {
        url: '/sp/42/tables/',
        body: { name: 't_households', sql: 'SELECT 3' },
      },
    ]);
  });

  it('a table is kept only on a space page', async () => {
    const { window } = mount({});
    await settle();
    await expect(
      window.LABSDATA_ACTIONS.proposeSave({
        kind: 'table',
        name: 't_x',
        sql: 'SELECT 1',
      }),
    ).rejects.toThrow(/data space/);
  });

  it('lists kept tables with their freshness, and a member rebuilds but cannot delete another’s', async () => {
    const tables = [
      {
        id: 5,
        name: 't_base',
        status: 'ready',
        row_count: 1200,
        built_at: '2026-12-10T09:00:00',
        stale: true,
        stale_reasons: ['visits reloaded'],
        can_change: false,
        sql: 'SELECT 1',
      },
    ];
    const { document, posts } = mount({ space: MEMBER_SPACE, tables });
    await settle();
    const row = document.querySelector('[data-table-id="5"]');
    expect(row.textContent).toContain('t_base');
    expect(row.textContent).toContain('stale');
    expect(row.querySelector('.del')).toBeNull();
    [...row.querySelectorAll('button')]
      .find((b) => b.textContent === 'Rebuild')
      .click();
    await settle();
    expect(posts.map((p) => p.url)).toContain('/sp/42/tables/5/rebuild/');
  });

  it('openItem opens a space query in a tab; showVisit opens a visit over the space', async () => {
    const { window, posts } = mount({
      space: SPACE,
      items: [
        {
          id: 5,
          name: 'Kept',
          sql: 'SELECT 5',
          max_rows: 20,
          display: null,
          version: 2,
          versions: [
            { id: 5, version: 2, sql: 'SELECT 5', max_rows: 20, display: null },
            { id: 4, version: 1, sql: 'SELECT 4', max_rows: 20, display: null },
          ],
        },
      ],
    });
    await settle();
    const ack = await window.LABSDATA_ACTIONS.openItem({
      kind: 'query',
      id: 4,
    });
    expect(ack).toMatchObject({ ok: true, opened: true });
    expect(posts.filter((p) => p.url === '/q').pop().body).toEqual({
      space_id: 42,
      sql: 'SELECT 4',
      max_rows: 20,
    });
    const visit = await window.LABSDATA_ACTIONS.showVisit({ visit_id: 'v1' });
    expect(visit).toMatchObject({ ok: true, shown: true });
    expect(JSON.stringify(visit)).not.toContain('visit_id');
    expect(posts.filter((p) => p.url === '/v').pop().body).toEqual({
      space_id: 42,
      visit_ids: ['v1'],
    });
  });

  it('registers every action with canopy', async () => {
    const { window, document } = mount({ space: SPACE });
    const names = [];
    const host = { widget: { registerAction: (name) => names.push(name) } };
    document.dispatchEvent(
      new window.CustomEvent('canopy:ready', { detail: host }),
    );
    expect(names.sort()).toEqual(
      [
        'data_set_query',
        'openItem',
        'proposeSave',
        'showArtifactDraft',
        'showQuery',
        'showVisit',
      ].sort(),
    );
  });
});

describe('saved conversations (pointers to canopy chat sessions)', () => {
  const SID = '0f8fad5b-d9cb-469f-a165-70867728950e';
  const tellOpen = (window, document, session) =>
    document.dispatchEvent(
      new window.CustomEvent('canopy:session', { detail: session }),
    );

  it('saves only a conversation started on this space, and sends a pointer and a label alone', async () => {
    const { window, document, posts } = mount({ space: SPACE });
    await settle();
    const btn = document.getElementById('ex-conversation-save');
    expect(btn.disabled).toBe(true);

    tellOpen(window, document, {
      id: SID,
      resource: 'labs-data-space://99',
      private: true,
    });
    expect(btn.disabled).toBe(true);
    expect(
      document.getElementById('ex-conversation-hint').textContent,
    ).toContain('another page');

    tellOpen(window, document, {
      id: SID,
      resource: 'labs-data-space://42',
      private: true,
    });
    expect(btn.disabled).toBe(false);
    document.getElementById('ex-conversation-label').value = 'Why O2 dipped';
    btn.click();
    await settle();
    const saved = posts.filter((p) => p.url === '/sp/42/conversations/');
    expect(saved).toHaveLength(1);
    expect(saved[0].body).toEqual({
      session_id: SID,
      resource: 'labs-data-space://42',
      label: 'Why O2 dipped',
    });
  });

  it('a blank label saves as "Conversation, <date>"', async () => {
    const { window, document, posts } = mount({ space: SPACE });
    await settle();
    tellOpen(window, document, {
      id: SID,
      resource: 'labs-data-space://42',
      private: false,
    });
    document.getElementById('ex-conversation-save').click();
    await settle();
    const [saved] = posts.filter((p) => p.url === '/sp/42/conversations/');
    expect(saved.body.label).toMatch(/^Conversation, \d{1,2} \w+ \d{4}$/);
  });

  it("lists the space's conversations and opens one in the panel by its id", async () => {
    const { window, document } = mount({
      space: MEMBER_SPACE,
      conversations: [
        {
          id: 1,
          session_id: SID,
          label: 'Mine',
          saved_by: 'bob',
          created_at: '2026-10-24T10:00:00Z',
          can_delete: true,
        },
        {
          id: 2,
          session_id: 'x',
          label: 'Hers',
          saved_by: 'ana',
          created_at: '2026-10-24T09:00:00Z',
          can_delete: false,
        },
      ],
    });
    const opened = [];
    window.canopyHost = {
      openSession: (id) => (opened.push(id), true),
      session: () => null,
    };
    await settle();
    const rows = document.querySelectorAll('[data-conversation-id]');
    expect(rows).toHaveLength(2);
    // A member may delete their own pointer only.
    expect(rows[0].querySelector('.del')).not.toBeNull();
    expect(rows[1].querySelector('.del')).toBeNull();
    rows[0].querySelector('.open').click();
    expect(opened).toEqual([SID]);
  });

  it('an already-saved conversation is not offered again', async () => {
    const { window, document } = mount({
      space: SPACE,
      conversations: [
        {
          id: 1,
          session_id: SID,
          label: 'Mine',
          saved_by: 'ana',
          created_at: '',
          can_delete: true,
        },
      ],
    });
    await settle();
    tellOpen(window, document, {
      id: SID,
      resource: 'labs-data-space://42',
      private: false,
    });
    expect(document.getElementById('ex-conversation-save').disabled).toBe(true);
    expect(
      document.getElementById('ex-conversation-hint').textContent,
    ).toContain('is saved here');
  });
});

describe("a saved query's chart, on the canvas", () => {
  const MONTHS = {
    columns: ['opp', 'visits'],
    rows: [
      ['North', 30],
      ['South', 10],
      ['East', 20],
    ],
    row_count: 3,
    truncated: false,
    elapsed_ms: 1,
    opportunities: [{ id: 7, name: 'Opp' }],
  };
  const item = (display) => ({
    id: 5,
    name: 'Visits by opp',
    sql: 'SELECT opp, visits FROM x',
    max_rows: 50,
    display,
    version: 1,
    versions: [],
  });

  it('opens on the chart its display asked for, drawn as the card draws it, the table one click away', async () => {
    const { document } = mount({
      space: SPACE,
      result: MONTHS,
      items: [
        item({
          columns: { visits: { label: 'Visits' } },
          chart: { type: 'bar', x: 'opp', y: ['visits'] },
        }),
      ],
    });
    await settle();
    document.querySelector('#ex-space-items button.open').click();
    await settle();
    const pane = document.querySelector('.ex-pane[data-tab="t1"]');
    const tabs = [...pane.querySelectorAll('.ex-viewtabs button')];
    expect(tabs.map((b) => b.textContent)).toEqual(['Chart', 'Table']);
    expect(tabs[0].getAttribute('aria-selected')).toBe('true');
    const chart = pane.querySelector('.ex-chart');
    expect(chart.hidden).toBe(false);
    // One bar per row, largest first, as the results card draws them.
    expect(chart.querySelectorAll('rect').length).toBe(3);
    expect(chart.querySelector('rect title').textContent).toContain('North');
    expect(chart.querySelector('.legend').textContent).toBe('Visits');
    expect(pane.querySelector('.ex-table-wrap').hidden).toBe(true);
    tabs[1].click();
    expect(pane.querySelector('.ex-table-wrap').hidden).toBe(false);
    expect(chart.hidden).toBe(true);
    expect(tabs[1].getAttribute('aria-selected')).toBe('true');
  });

  it('draws a line for a line chart, and nothing for a query saved without one', async () => {
    const line = mount({
      space: SPACE,
      result: MONTHS,
      items: [item({ chart: { type: 'line', x: 'opp', y: ['visits'] } })],
    });
    await settle();
    line.document.querySelector('#ex-space-items button.open').click();
    await settle();
    expect(line.document.querySelectorAll('.ex-chart polyline').length).toBe(1);

    const plain = mount({ space: SPACE, result: MONTHS, items: [item(null)] });
    await settle();
    plain.document.querySelector('#ex-space-items button.open').click();
    await settle();
    expect(plain.document.querySelector('.ex-viewtabs')).toBeNull();
    expect(plain.document.querySelector('.ex-chart')).toBeNull();
    expect(plain.document.querySelector('.ex-table-wrap').hidden).toBe(false);
  });
});

describe('an estimate over opportunities that are not loaded', () => {
  const opp = (id, cached_visits) => ({
    opportunity_id: id,
    opportunity_name: `Opp ${id}`,
    cached_visits,
  });
  const estimateFor = async (options) => {
    const { document } = mount(options);
    await settle();
    document.getElementById('ex-explain').click();
    await settle();
    return document.getElementById('ex-result').textContent;
  };

  it('says there is nothing to estimate yet, not that the query is quick', async () => {
    const text = await estimateFor({ cached: 0 });
    expect(text).toContain('None of this data is loaded yet');
    expect(text).not.toContain('Should fit the time limit');
  });

  it('says which opportunities the figure leaves out when some are loaded', async () => {
    const text = await estimateFor({
      describes: { opportunities: [opp(7, 40), opp(8, 0)] },
    });
    expect(text).toContain('Should fit the time limit');
    expect(text).toContain('leaves out 1 opportunity not loaded yet');
  });

  it('adds nothing when everything is loaded', async () => {
    const text = await estimateFor({ cached: 40 });
    expect(text).toContain('Should fit the time limit');
    expect(text).not.toContain('not loaded');
  });
});

describe('opening a space loads what its sources have not loaded', () => {
  const UNLOADED = {
    ...RESULT,
    columns: ['n'],
    rows: [[0]],
    opportunities: [{ id: 7, name: 'Opp', cached_at: null }],
  };

  it('loads them once, as the person, without holding the page up, and says so', async () => {
    const { document, posts, releaseLoad } = mount({
      space: SPACE,
      cached: 0,
      cachedAfterLoad: 40,
      holdLoad: true,
      result: UNLOADED,
    });
    await settle();
    const described = posts.filter((p) => p.url === '/d');
    expect(described.map((p) => p.body)).toEqual([
      { space_id: 42, load_missing: false },
      { space_id: 42, load_missing: true },
    ]);
    expect(document.getElementById('ex-cache').textContent).toContain(
      'Loading 1 opportunity from Connect',
    );
    // The page works meanwhile; a result run now says it is not a real zero.
    document.getElementById('ex-run').click();
    await settle();
    const warn = document.querySelector('#ex-result .ex-warn');
    expect(warn.textContent).toContain('not a real zero');
    expect(warn.textContent).toContain('loading from Connect now');
    releaseLoad();
    await settle();
    expect(document.getElementById('ex-cache').textContent).toContain(
      '40 visits cached',
    );
    expect(warn.textContent).toContain('They have loaded now');
    const runs = posts.filter((p) => p.url === '/q').length;
    warn.querySelector('button').click();
    await settle();
    expect(posts.filter((p) => p.url === '/q').length).toBe(runs + 1);
    // Once: nothing more is loaded.
    expect(
      posts.filter((p) => p.url === '/d' && p.body.load_missing),
    ).toHaveLength(1);
  });

  it('asks again, after a pause, while labs is still loading, and only then says they have loaded', async () => {
    const { document, posts, releaseLoad, pauses } = mount({
      space: SPACE,
      cached: 0,
      cachedAfterLoad: 40,
      holdLoad: true,
      loadedReport: [
        [{ opportunity_id: 7, pending: true }],
        [{ opportunity_id: 7, loaded_visits: 40 }],
      ],
      result: UNLOADED,
    });
    const loadCalls = () =>
      posts.filter((p) => p.url === '/d' && p.body.load_missing).length;
    const rail = document.getElementById('ex-cache');
    await settle();
    document.getElementById('ex-run').click();
    await settle();
    releaseLoad();
    await settle();
    // Between two calls the page holds no request: labs has few threads to hold them with.
    expect(loadCalls()).toBe(1);
    expect(pauses.map((p) => p.ms)).toEqual([5000]);
    expect(rail.textContent).toContain(
      'Still loading 1 opportunity from Connect',
    );
    pauses[0].end();
    await settle();
    expect(loadCalls()).toBe(2);
    const warn = document.querySelector('#ex-result .ex-warn');
    expect(warn.textContent).toContain('loading from Connect now');
    releaseLoad();
    await settle();
    expect(rail.textContent).toContain('40 visits cached');
    expect(warn.textContent).toContain('They have loaded now');
    expect(loadCalls()).toBe(2);
  });

  it('an opportunity Connect has no visits for is named as empty, not offered for loading again', async () => {
    const { document } = mount({
      space: SPACE,
      cached: 0,
      cachedAfterLoad: 0,
      loadedReport: [{ opportunity_id: 7, loaded_visits: 0 }],
      result: UNLOADED,
    });
    await settle();
    const rail = document.getElementById('ex-cache');
    expect(rail.textContent).toContain('Connect has no visits yet for Opp');
    expect(rail.textContent).not.toContain('from Connect');
    expect(rail.querySelector('button')).toBeNull();
    document.getElementById('ex-run').click();
    await settle();
    expect(document.querySelector('#ex-result .ex-warn')).toBeNull();
  });

  it('an unloaded opportunity is named in the rail and its load failure is named too', async () => {
    const { document } = mount({
      space: SPACE,
      cached: 0,
      cachedAfterLoad: 0,
      loadedReport: [{ opportunity_id: 7, error: 'boom' }],
    });
    await settle();
    const rail = document.getElementById('ex-cache');
    expect(rail.textContent).toContain('Not loaded: Opp.');
    expect(rail.textContent).toContain('Opp: boom');
    expect(rail.querySelector('button').textContent).toBe(
      'Load 1 from Connect',
    );
  });

  it('a space whose sources are loaded loads nothing', async () => {
    const { posts } = mount({ space: SPACE });
    await settle();
    expect(posts.filter((p) => p.url === '/d')).toHaveLength(1);
  });

  it('the plain page never loads by itself', async () => {
    const { posts } = mount({ cached: 0 });
    await settle();
    const described = posts.filter((p) => p.url === '/d');
    expect(described).toHaveLength(1);
    expect(described[0].body.load_missing).toBe(false);
  });
});

describe("a space's rail", () => {
  it("keeps a manager's rare actions in More, and shows no More to a member", async () => {
    const manager = mount({ space: SPACE });
    await settle();
    expect(manager.document.getElementById('ex-space-more').hidden).toBe(false);
    const member = mount({ space: MEMBER_SPACE });
    await settle();
    expect(member.document.getElementById('ex-space-more').hidden).toBe(true);
  });

  it('shows "My queries" only when the person has some', async () => {
    const empty = mount({ space: SPACE, saved: [] });
    await settle();
    expect(empty.document.getElementById('ex-saved-card').hidden).toBe(true);
    const some = mount({
      space: SPACE,
      saved: [{ id: 1, name: 'Mine', sql: 'SELECT 1', version: 1 }],
    });
    await settle();
    expect(some.document.getElementById('ex-saved-card').hidden).toBe(false);
  });

  it('off a space, the switcher says in plain words that the selection is not saved', async () => {
    const { document } = mount();
    await settle();
    expect(document.querySelector('#ex-space-switch option').textContent).toBe(
      'Not saved — save this selection as a space',
    );
    expect(document.getElementById('ex-saved-card').hidden).toBe(false);
  });
});

describe('artifacts', () => {
  const CODE =
    'function A({ pipelines }) { return <b>{pipelines.by_month.rows.length}</b>; }';
  const QUERIES = [{ name: 'by_month', sql: 'SELECT 3' }];
  const ARTIFACTS = [
    {
      id: 6,
      name: 'Saved art',
      version: 2,
      queries: [{ name: 'by_month', sql: 'SELECT 6', max_rows: 50 }],
      saved_by: 'ana',
      can_delete: true,
      versions: [
        { id: 6, version: 2, queries: ['by_month'] },
        { id: 5, version: 1, queries: ['by_month'] },
      ],
    },
  ];

  it('showArtifactDraft runs its queries over the space and hands the frame code and rows', async () => {
    const { window, document, posts, drawn } = mount({ space: SPACE });
    await settle();
    const ack = await window.LABSDATA_ACTIONS.showArtifactDraft({
      name: 'Visits per month',
      code: CODE,
      queries: QUERIES,
    });
    expect(ack).toMatchObject({
      ok: true,
      shown: true,
      saved: false,
      outcome: 'shown_to_person',
    });
    // An acknowledgement only: no rows, no numbers.
    expect(JSON.stringify(ack)).not.toContain('rows');
    expect(posts.filter((p) => p.url === '/draft').pop().body).toEqual({
      space_id: 42,
      queries: QUERIES,
    });
    expect(drawn).toHaveLength(1);
    expect(drawn[0].input.artifact).toMatchObject({ code: CODE, draft: true });
    expect(drawn[0].input.results.by_month.rows).toEqual([[3]]);
    expect(drawn[0].input.labsOrigin).toBe('https://labs.example');
    // The code never went to labs, and nothing was saved.
    expect(
      posts.some((p) => JSON.stringify(p.body).includes('pipelines')),
    ).toBe(false);
    expect(posts.filter((p) => p.url.endsWith('/artifacts/'))).toHaveLength(0);
    expect(
      document.querySelector('[data-tab].ex-tab.on').textContent,
    ).toContain('Visits per month');
  });

  it('over data that is not synthetic, the person draws the agent’s draft', async () => {
    const { window, document, drawn } = mount({
      space: SPACE,
      draftGenerated: false,
    });
    await settle();
    const ack = await window.LABSDATA_ACTIONS.showArtifactDraft({
      name: 'Visits per month',
      code: CODE,
      queries: QUERIES,
    });
    expect(ack).toMatchObject({
      ok: true,
      shown: false,
      outcome: 'waiting_for_person',
    });
    expect(drawn).toHaveLength(0);
    document.querySelector('[data-testid="artifact-draw"]').click();
    await settle();
    expect(drawn).toHaveLength(1);
  });

  it('refuses a draft that is not an artifact, or names sources of its own', async () => {
    const { window, posts } = mount({ space: SPACE });
    await settle();
    const a = window.LABSDATA_ACTIONS;
    const ok = { name: 'A', code: CODE, queries: QUERIES };
    await expect(a.showArtifactDraft({ ...ok, code: ' ' })).rejects.toThrow(
      /code/,
    );
    await expect(a.showArtifactDraft({ ...ok, queries: [] })).rejects.toThrow(
      /queries/,
    );
    await expect(
      a.showArtifactDraft({
        ...ok,
        queries: [{ name: '1x', sql: 'SELECT 1' }],
      }),
    ).rejects.toThrow(/name/);
    await expect(
      a.showArtifactDraft({
        ...ok,
        queries: [{ ...QUERIES[0], opportunity_ids: [8] }],
      }),
    ).rejects.toThrow(/opportunity_ids/);
    await expect(
      a.showArtifactDraft({ ...ok, queries: [QUERIES[0], QUERIES[0]] }),
    ).rejects.toThrow(/two queries/);
    expect(posts.filter((p) => p.url === '/draft')).toHaveLength(0);
  });

  it('is never drawn when the sandbox is off', async () => {
    const { window, drawn } = mount({ space: SPACE, sandbox: null });
    await settle();
    await expect(
      window.LABSDATA_ACTIONS.showArtifactDraft({
        name: 'A',
        code: CODE,
        queries: QUERIES,
      }),
    ).rejects.toThrow(/sandbox/);
    expect(drawn).toHaveLength(0);
  });

  it('proposeSave with kind artifact fills the dialog; only the person’s click saves it', async () => {
    const { window, document, posts } = mount({ space: SPACE });
    await settle();
    // Only a draft the person has seen drawn may be proposed.
    await expect(
      window.LABSDATA_ACTIONS.proposeSave({
        kind: 'artifact',
        name: 'Visits per month',
        code: CODE,
        queries: QUERIES,
      }),
    ).rejects.toThrow(/page_showArtifactDraft first/);
    await window.LABSDATA_ACTIONS.showArtifactDraft({
      name: 'Visits per month',
      code: CODE,
      queries: QUERIES,
    });
    // A different code than the one drawn is refused too.
    await expect(
      window.LABSDATA_ACTIONS.proposeSave({
        kind: 'artifact',
        name: 'Visits per month',
        code: CODE + ' ',
        queries: QUERIES,
      }),
    ).rejects.toThrow(/drawn/);
    const ack = await window.LABSDATA_ACTIONS.proposeSave({
      kind: 'artifact',
      name: 'Visits per month',
      code: CODE,
      queries: QUERIES,
    });
    expect(ack).toMatchObject({
      ok: true,
      proposed: true,
      saved: false,
      target: 'space 42',
    });
    expect(document.getElementById('ex-save-dialog').hidden).toBe(false);
    expect(document.getElementById('ex-save-target').disabled).toBe(true);
    expect(document.getElementById('ex-save-sql').textContent).toContain(
      'SELECT 3',
    );
    // The person sees the code that will be kept, not only the SQL.
    expect(document.getElementById('ex-save-sql').textContent).toContain(CODE);
    expect(posts.filter((p) => p.url.endsWith('/artifacts/'))).toHaveLength(0);
    document.getElementById('ex-save-confirm').click();
    await settle();
    expect(
      posts.filter((p) => p.url === '/sp/42/artifacts/').pop().body,
    ).toEqual({
      name: 'Visits per month',
      code: CODE,
      queries: QUERIES,
    });
    expect(document.getElementById('ex-save-dialog').hidden).toBe(true);
    // A query's save afterwards is a query's dialog again.
    await window.LABSDATA_ACTIONS.proposeSave({ name: 'Q', sql: 'SELECT 1' });
    expect(document.getElementById('ex-save-target').disabled).toBe(false);
  });

  it('an artifact is kept only in a space', async () => {
    const { window } = mount();
    await settle();
    await expect(
      window.LABSDATA_ACTIONS.proposeSave({
        kind: 'artifact',
        name: 'A',
        code: CODE,
        queries: QUERIES,
      }),
    ).rejects.toThrow(/data space/);
  });

  it('the rail lists the space’s artifacts; openItem and a click draw one, run as the person', async () => {
    const { window, document, posts, drawn } = mount({
      space: SPACE,
      artifacts: ARTIFACTS,
    });
    await settle();
    const rows = document.querySelectorAll('#ex-artifacts .ex-saved-row');
    expect(rows).toHaveLength(1);
    expect(rows[0].textContent).toContain('Saved art');
    const ack = await window.LABSDATA_ACTIONS.openItem({
      kind: 'artifact',
      id: 5,
    });
    expect(ack).toMatchObject({
      ok: true,
      opened: true,
      outcome: 'shown_to_person',
    });
    expect(posts.pop().url).toBe('/sp/42/artifacts/5/run/');
    expect(drawn[0].input.artifact.code).toContain('saved');
    expect(drawn[0].input.results.by_month.rows).toEqual([[6]]);
    document.querySelector('#ex-artifacts button.open').click();
    await settle();
    expect(posts.pop().url).toBe('/sp/42/artifacts/6/run/');
    expect(drawn).toHaveLength(2);
  });
});

describe('an artifact whose query timed out', () => {
  // The run answers HTTP 200 with the failure beside empty rows and columns: drawn as
  // an empty table, it read as the data being gone (15 Dec 2026).
  const TIMED_OUT = {
    columns: [],
    rows: [],
    row_count: 0,
    error: {
      code: 'timeout',
      message:
        'The query ran past 20s. Filter by date or opportunity, or aggregate.',
    },
  };
  const GOOD = { columns: ['n'], rows: [[6]], row_count: 1 };
  const open = async (artifactResults) => {
    const page = mount({
      space: SPACE,
      artifacts: [
        { id: 6, name: 'Saved art', version: 1, queries: [], versions: [] },
      ],
      artifactResults,
    });
    await settle();
    page.document.querySelector('#ex-artifacts button.open').click();
    await settle();
    return page;
  };

  it('says so, with the limit, instead of drawing it empty', async () => {
    const { document, drawn } = await open({ by_month: TIMED_OUT });
    expect(drawn).toHaveLength(0);
    const said = document.querySelector('[data-testid="artifact-failed"]');
    expect(said.textContent).toContain('by_month');
    expect(said.textContent).toContain('ran past 20s');
    expect(said.textContent).toContain('Filter by date or opportunity');
    expect(said.textContent).toMatch(/not .*no data/i);
    expect(document.body.textContent).not.toContain('Running its queries…');
  });

  it('says it above the frame when its other queries ran', async () => {
    const { document, drawn } = await open({ a: GOOD, by_month: TIMED_OUT });
    expect(drawn).toHaveLength(1);
    const said = document.querySelector('[data-testid="artifact-failed"]');
    expect(said.textContent).toContain('ran past 20s');
    expect(said.nextElementSibling.className).toContain('ex-artifact-frame');
  });

  it('a query that ran and found nothing is no failure', async () => {
    const empty = { columns: ['n'], rows: [], row_count: 0 };
    const { document, drawn } = await open({ by_month: empty });
    expect(drawn).toHaveLength(1);
    expect(document.querySelector('[data-testid="artifact-failed"]')).toBe(
      null,
    );
  });
});

describe('artifacts over data that is not synthetic', () => {
  const CODE = 'function WorkflowUI() { return <b>x</b>; }';
  const QUERIES = [{ name: 'by_month', sql: 'SELECT 3' }];
  const ARTIFACTS = [
    { id: 6, name: 'Saved art', version: 1, queries: QUERIES, versions: [] },
  ];

  it('one the agent opens waits for the person; one the person clicks draws at once', async () => {
    const { window, document, drawn } = mount({
      space: SPACE,
      artifacts: ARTIFACTS,
      draftGenerated: false,
    });
    await settle();
    const ack = await window.LABSDATA_ACTIONS.openItem({
      kind: 'artifact',
      id: 6,
    });
    expect(ack).toMatchObject({ ok: true, outcome: 'waiting_for_person' });
    expect(drawn).toHaveLength(0);
    const draw = document.querySelector('[data-testid="artifact-draw"]');
    draw.click();
    draw.click(); // a double click draws it once
    await settle();
    expect(drawn).toHaveLength(1);
    document.querySelector('#ex-artifacts button.open').click();
    await settle();
    expect(drawn).toHaveLength(2);
  });

  it('a draft the person has not drawn cannot be proposed; once drawn, it can', async () => {
    const { window, document } = mount({ space: SPACE, draftGenerated: false });
    await settle();
    const a = window.LABSDATA_ACTIONS;
    const draft = { name: 'D', code: CODE, queries: QUERIES };
    await a.showArtifactDraft(draft);
    await expect(a.proposeSave({ kind: 'artifact', ...draft })).rejects.toThrow(
      /drawn/,
    );
    document.querySelector('[data-testid="artifact-draw"]').click();
    await settle();
    expect(await a.proposeSave({ kind: 'artifact', ...draft })).toMatchObject({
      proposed: true,
    });
  });

  it('closing its tab tears the frame down', async () => {
    const { window, document, drawn } = mount({ space: SPACE });
    await settle();
    let destroyed = 0;
    window.LabsArtifact.mount = (container, input) => {
      drawn.push({ container, input });
      return { update() {}, destroy: () => destroyed++ };
    };
    await window.LABSDATA_ACTIONS.showArtifactDraft({
      name: 'D',
      code: CODE,
      queries: QUERIES,
    });
    document.querySelector('.ex-tab.on button.x').click();
    expect(destroyed).toBe(1);
  });
});

describe('a visit opened for reading', () => {
  const visit = {
    visit_id: 'v1',
    opportunity_id: 7,
    form_json: {
      form: { '@xmlns': 'x/visit', child: { signs: 'hot cough', band: '2' } },
    },
  };
  const open = async (labels) => {
    const { window, document, posts } = mount({ space: SPACE, visit, labels });
    await settle();
    await window.LABSDATA_ACTIONS.showVisit({ visit_id: 'v1' });
    await settle();
    return { record: document.querySelector('.ex-visit'), posts };
  };

  it('is redrawn in the words of its form, over what the visit was read from', async () => {
    const { record, posts } = await open({
      available: true,
      questions: {
        'form.child': { label: 'About the child', group: true },
        'form.child.signs': {
          label: 'Which signs?',
          multiple: true,
          options: { hot: 'Hot skin', cough: 'Cough' },
        },
        'form.child.band': { label: '', unasked: true },
      },
    });
    expect(posts.filter((p) => p.url === '/ql').map((p) => p.body)).toEqual([
      { space_id: 42, opportunity_id: 7, xmlns: 'x/visit' },
    ]);
    expect(record.querySelector('h3').textContent).toBe('About the child');
    const asked = record.querySelector('.ex-sections dt');
    expect(asked.textContent).toBe('Which signs?');
    expect(asked.getAttribute('title')).toBe('form.child.signs');
    expect(
      [...record.querySelectorAll('.ex-sections li')].map((l) => l.textContent),
    ).toEqual(['Hot skin', 'Cough']);
    const folded = record.querySelector('details.ex-folded');
    expect(folded.open).toBeFalsy();
    expect(folded.querySelector('dt').textContent).toBe('Band');
  });

  it('keeps its question ids as words when the form cannot be read', async () => {
    for (const labels of [null, { available: false, questions: {} }]) {
      const { record } = await open(labels);
      expect(record.querySelector('h3').textContent).toBe('Child');
      expect(
        record.querySelector('dt[title="form.child.signs"]').textContent,
      ).toBe('Signs');
      expect(record.querySelector('.ex-folded')).toBeNull();
    }
  });
});

describe('the offer of a report that defines the indicators', () => {
  const OFFER = {
    id: 9,
    name: 'KMC programme report',
    scope: { program_id: 40 },
    covers: [7],
    chosen: 1,
    also_reads: 2,
    indicators: 12,
  };
  const box = (document) => document.getElementById('ex-indicator-offer');
  const described = (posts) =>
    posts.filter((p) => p.url === '/d').map((p) => p.body);

  it('says what the report brings, and that it reads more than was chosen', async () => {
    const { document, posts } = mount({ offers: [OFFER] });
    await settle();
    expect(posts.find((p) => p.url === '/iw/').body.opportunity_ids).toEqual([
      7,
    ]);
    expect(box(document).hidden).toBe(false);
    expect(box(document).textContent).toContain('KMC programme report');
    expect(box(document).textContent).toContain('12 indicators');
    expect(box(document).textContent).toContain(
      'Also reads 2 opportunities you did not choose',
    );
  });

  it('is taken only by the person, and removing it gives back what they chose', async () => {
    const { document, posts } = mount({ offers: [OFFER] });
    await settle();
    expect(described(posts).some((b) => b.workflow)).toBe(false);
    box(document).querySelector('button').click();
    await settle();
    expect(described(posts).at(-1).workflow).toMatchObject({
      id: 9,
      program_id: 40,
    });
    expect(described(posts).at(-1).opportunity_ids || []).toEqual([]);
    expect(box(document).hidden).toBe(true);
    document.querySelector('#ex-chips .ex-chip.wf button').click();
    await settle();
    expect(described(posts).at(-1).opportunity_ids).toEqual([7]);
    expect(box(document).hidden).toBe(false);
  });

  it('says which one the assistant can already use, where there is an assistant', async () => {
    const inside = { ...OFFER, also_reads: 0 };
    const text = async (options) => {
      const { document } = mount(options);
      await settle();
      return box(document).textContent;
    };
    expect(await text({ offers: [inside], panel: true })).toContain(
      'The assistant can already use it',
    );
    expect(await text({ offers: [OFFER], panel: true })).toContain(
      'so the assistant uses it only if you do',
    );
    expect(await text({ offers: [inside, OFFER] })).not.toContain('assistant');
  });

  it('is not shown when there is none', async () => {
    const none = mount({ offers: [] });
    await settle();
    expect(box(none.document).hidden).toBe(true);
  });

  it('on a space only says what the assistant can use: its sources are fixed', async () => {
    const inside = { ...OFFER, name: 'Inside', also_reads: 0 };
    const shown = mount({ offers: [OFFER, inside], space: SPACE, panel: true });
    await settle();
    expect(
      shown.posts.find((p) => p.url === '/iw/').body.opportunity_ids,
    ).toEqual([7]);
    expect(box(shown.document).hidden).toBe(false);
    expect(box(shown.document).textContent).toContain('Inside');
    expect(box(shown.document).textContent).not.toContain(OFFER.name);
    expect(box(shown.document).querySelector('button')).toBeNull();
    // Nothing to say when it reads more than the space, or with no assistant to ask.
    for (const options of [
      { offers: [OFFER], panel: true },
      { offers: [inside] },
    ]) {
      const quiet = mount({ ...options, space: SPACE });
      await settle();
      expect(box(quiet.document).hidden).toBe(true);
    }
  });
});

describe('where the data comes from', () => {
  const pipeline = (id, name, extra = {}) => ({
    grain: 'one row per baby',
    columns: [],
    pipeline: { id, name, alias: name },
    rows_by_opportunity: { 7: 12 },
    stale_opportunities: [],
    built_at: '2026-03-02T09:42:00Z',
    ...extra,
  });
  const visits = { grain: 'one row per visit', columns: [] };
  const suggestion = {
    pipeline: { id: 12, name: 'Weights' },
    add_fields: ['death_visits'],
    copy_from: { id: 11, name: 'Children' },
    indicators: ['growth_a', 'growth_b'],
  };
  const describes = (stored = {}, weights = {}) => ({
    opportunities: [
      {
        opportunity_id: 7,
        opportunity_name: 'Opp',
        cached_visits: 1200,
        cached_at: '2026-03-02T09:12:00Z',
      },
    ],
    relations: {
      visits,
      p_children: pipeline(11, 'Children'),
      p_weights: pipeline(12, 'Weights', weights),
    },
    semantic: {
      relations: {},
      indicators: [{ indicator: 'growth_a', title: 'Slow growth' }],
      stored_rows: {
        state: 'ready',
        stored: ['deaths'],
        live: ['growth_a', 'growth_b'],
        suggestion,
        ...stored,
      },
    },
  });
  const card = (document) => document.getElementById('ex-origin-card');
  const button = (document, name) =>
    [...card(document).querySelectorAll('button')].find(
      (b) => b.textContent === name,
    );

  it('says, closed, where a pipeline records a value the indicators define otherwise', async () => {
    const { document } = mount({
      describes: describes({
        stored: [],
        differs: [{ name: 'reg_date', entities: 1006, of: 13435 }],
      }),
    });
    await settle();
    const line = [...card(document).querySelectorAll('details')].find((d) =>
      d.textContent.includes('Where the pipelines and the indicators differ'),
    );
    expect(line.open).toBe(false);
    expect(line.textContent).toContain('reg_date for 1,006 of 13,435');
  });

  it('names the visits and each pipeline, when each was read, and which indicators use them', async () => {
    const { document } = mount({ describes: describes() });
    await settle();
    const text = card(document).textContent;
    expect(card(document).hidden).toBe(false);
    expect(text).toContain('Connect visits');
    expect(text).toMatch(/1,200 visits, loaded 2 Mar, \d\d:12/);
    expect(text).toMatch(/Children p_children\s*Built 2 Mar, \d\d:42/);
    expect(text).toContain(
      '1 of 3 indicators are read from these pipelines. The other 2 are worked out from the visits',
    );
    expect(button(document, 'Build now')).toBeUndefined();
  });

  it('is not there without a workflow', async () => {
    const { document } = mount({ describes: { relations: { visits } } });
    await settle();
    expect(card(document).hidden).toBe(true);
  });

  it('offers to build only what is not built, and builds it', async () => {
    const { document, posts } = mount({
      describes: describes(
        { state: 'not_built', stored: undefined, suggestion: null },
        { stale_opportunities: [7], built_at: null },
      ),
    });
    await settle();
    expect(card(document).textContent).toContain('Not built');
    expect(card(document).textContent).toContain(
      'worked out from the visits until the pipelines are built',
    );
    button(document, 'Build now').click();
    await settle();
    expect(
      posts.filter((p) => p.url === '/d' && p.body.load_missing).length,
    ).toBe(1);
  });

  it('looks again while labs is still checking the pipelines', async () => {
    const told = describes({ state: 'checking' });
    const { document, posts, pauses } = mount({ describes: told });
    await settle();
    expect(card(document).textContent).toContain('Checking the pipelines');
    expect(pauses.length).toBe(1);
    told.semantic.stored_rows.state = 'ready';
    pauses[0].end();
    await settle();
    expect(card(document).textContent).toContain('1 of 3 indicators');
    expect(pauses.length).toBe(1);
    expect(posts.filter((p) => p.url === '/d').length).toBe(2);
  });

  it('keeps the suggestion closed, and hides it for good when asked', async () => {
    const { document, window } = mount({ describes: describes() });
    await settle();
    const more = card(document).querySelector('.ex-suggestion');
    expect(more.hasAttribute('open')).toBe(false);
    expect(more.querySelector('summary').textContent).toBe(
      'Make 2 more indicators fast',
    );
    expect(more.textContent).toContain(
      'Add 1 field to Weights: death_visits, copied from Children.',
    );
    expect(more.textContent).toContain('Speeds up: Slow growth, growth_b.');
    button(document, 'Hide').click();
    expect(card(document).querySelector('.ex-suggestion')).toBeNull();
    expect(
      window.localStorage.getItem('labsdata:hidden-suggestions'),
    ).toContain('12:death_visits');
  });

  it('changes the pipeline only when the person says yes, then builds it', async () => {
    const { document, posts, window } = mount({ describes: describes() });
    await settle();
    const asked = [];
    window.confirm = (text) => asked.push(text) && false;
    button(document, 'Add 1 field').click();
    await settle();
    expect(asked[0]).toContain('Add death_visits to Weights?');
    expect(posts.some((p) => p.url === '/pf')).toBe(false);
    window.confirm = () => true;
    button(document, 'Add 1 field').click();
    await settle();
    const sent = posts.find((p) => p.url === '/pf').body;
    expect(sent.pipeline_id).toBe(12);
    expect(sent.fields).toEqual(['death_visits']);
    expect(posts[posts.length - 1].body.load_missing).toBe(true);
    expect(card(document).textContent).toContain(
      'Added death_visits to Weights.',
    );
  });

  it('a result says in one line what it was read from, with why one click away', async () => {
    const { document } = mount({
      result: {
        ...RESULT,
        origin: {
          read: [
            {
              kind: 'pipeline',
              name: 'Children',
              as_of: '2026-03-02T09:42:00Z',
            },
            {
              kind: 'visits',
              name: 'Connect visits',
              as_of: '2026-03-02T09:12:00Z',
            },
          ],
          indicators: {
            from: 'visits',
            reason: 'not_stored',
            why: 'The pipelines do not hold it.',
            suggestion,
          },
        },
      },
    });
    await settle();
    document.getElementById('ex-run').click();
    await settle();
    const line = document.querySelector('#ex-result .ex-origin-line');
    expect(line.textContent).toMatch(
      /^From Children, built 2 Mar, \d\d:42; Connect visits, loaded 2 Mar, \d\d:12/,
    );
    const details = line.querySelector('details');
    expect(details.hasAttribute('open')).toBe(false);
    expect(details.textContent).toContain('The pipelines do not hold it.');
    expect(details.textContent).toContain(
      'Adding death_visits to Weights would make this query fast.',
    );
  });

  it('a result with nothing known about its source says nothing', async () => {
    const { document } = mount();
    await settle();
    document.getElementById('ex-run').click();
    await settle();
    expect(document.querySelector('.ex-origin-line')).toBeNull();
  });
});

// Answer one URL differently from here on: `answer` gets the posted body.
const json = (body, status = 200) => ({
  ok: status < 400,
  status,
  json: async () => body,
});
function answering(window, url, answer) {
  const before = window.fetch;
  window.fetch = async (asked, init) =>
    asked === url && init && init.body
      ? answer(JSON.parse(init.body))
      : before(asked, init);
}
const named = (root, text) =>
  [...root.querySelectorAll('button')].find((b) => b.textContent === text);
const toEditor = (pane) =>
  [...pane.querySelectorAll('button')].find((b) =>
    /open in editor$/i.test(b.textContent),
  );
const sent = (posts, url) => posts.filter((p) => p.url === url).pop().body;

describe('a query with sources of its own', () => {
  const ELSEWHERE = {
    id: 3,
    name: 'Elsewhere',
    sql: 'SELECT 3',
    selection: { opportunity_ids: [9], program_ids: [], workflow: null },
    max_rows: 50,
    display: null,
    version: 1,
  };
  const OVER_9 = {
    ...RESULT,
    columns: ['visit_id'],
    rows: [['v1']],
    opportunities: [{ id: 9, name: 'Other' }],
  };

  it('on a space page keeps them: saved with them, its visits read from them, never moved to the space', async () => {
    const { document, posts } = mount({
      space: SPACE,
      saved: [ELSEWHERE],
      result: OVER_9,
    });
    await settle();
    document.querySelector('#ex-saved button.open').click();
    await settle();
    const pane = document.querySelector('.ex-pane[data-tab="t1"]');
    expect(toEditor(pane).hidden).toBe(true);
    expect(pane.textContent).toContain('can’t open in the editor here');
    expect(pane.textContent).not.toContain('Team space: ');

    named(pane, 'Save…').click();
    // Saved in a space it would read that space's sources, so none is offered.
    const targets = [...document.querySelectorAll('#ex-save-target option')];
    expect(targets.map((o) => o.value)).toEqual(['']);
    document.getElementById('ex-save-name').value = 'Mine';
    document.getElementById('ex-save-confirm').click();
    await settle();
    expect(sent(posts, '/s/')).toMatchObject({ opportunity_ids: [9] });
    expect(sent(posts, '/s/')).not.toHaveProperty('selection');

    named(pane, 'v1').click();
    await settle();
    expect(sent(posts, '/v')).toEqual({
      opportunity_ids: [9],
      visit_ids: ['v1'],
    });
  });

  it('off a space, opening it in the editor takes its sources', async () => {
    const { window, document, posts } = mount({ saved: [ELSEWHERE] });
    await settle();
    await window.LABSDATA_ACTIONS.openItem({ kind: 'query', id: 3 });
    const pane = document.querySelector('.ex-pane[data-tab="t1"]');
    toEditor(pane).click();
    await settle();
    expect(sent(posts, '/q')).toMatchObject({
      opportunity_ids: [9],
      sql: 'SELECT 3',
    });
    expect(document.getElementById('ex-chips').textContent).toContain('#9');
  });
});

describe("a query's labels", () => {
  const RATE = {
    id: 3,
    name: 'Rate',
    sql: 'SELECT 3',
    selection: { opportunity_ids: [7], program_ids: [], workflow: null },
    max_rows: 50,
    display: {
      columns: { n: { label: 'Approval rate', format: 'percent_0' } },
    },
    version: 1,
  };

  it('stay with the SQL they came with: another query is neither shown nor saved with them', async () => {
    const { window, document, posts } = mount({
      saved: [RATE],
      result: { ...RESULT, rows: [['a', 12]] },
    });
    const shown = () => document.querySelector('#ex-result table').textContent;
    await settle();
    document.querySelector('#ex-saved button.open').click();
    await settle();
    expect(shown()).toBe('nameApproval ratea1,200%');

    await window.LABSDATA_ACTIONS.data_set_query({
      sql: 'SELECT 4',
      run: true,
    });
    expect(shown()).toBe('namena12');
    document.getElementById('ex-save').click();
    document.getElementById('ex-save-name').value = 'Count';
    document.getElementById('ex-save-confirm').click();
    await settle();
    expect(sent(posts, '/s/')).toMatchObject({
      sql: 'SELECT 4',
      display: null,
    });
  });
});

describe('answers that come back late', () => {
  const drillable = (sql) => ({
    ...RESULT,
    columns: ['q', 'n'],
    rows: [[sql, 5]],
    drill: { columns: [false, true], kinds: ['group', 'agg'] },
  });

  it('only the last run is shown, whichever answers first', async () => {
    const { window, document } = mount();
    await settle();
    const waiting = {};
    answering(window, '/q', ({ sql }) =>
      new Promise((resolve) => (waiting[sql] = resolve)).then(() =>
        json(drillable(sql)),
      ),
    );
    const editor = document.getElementById('ex-sql');
    for (const sql of ['OLD', 'NEW']) {
      editor.value = sql;
      editor.dispatchEvent(
        new window.KeyboardEvent('keydown', { key: 'Enter', ctrlKey: true }),
      );
    }
    waiting.OLD();
    await settle();
    // The run still wanted has not answered: Run stays off, and nothing old is shown.
    expect(document.getElementById('ex-run').disabled).toBe(true);
    expect(document.getElementById('ex-result').textContent).toBe('Running…');
    waiting.NEW();
    await settle();
    expect(document.querySelector('#ex-result td').textContent).toBe('NEW');
    expect(document.getElementById('ex-run').disabled).toBe(false);
  });

  it('a cell opens its rows from what the result was run over, not from the chips now', async () => {
    const { window, document, posts } = mount({ result: drillable('a') });
    await settle();
    window.LABSDATA.drillUrl = '/dr';
    const drilled = [];
    answering(window, '/dr', (body) => {
      drilled.push(body);
      return json({ sql: 'ROWS', rows_behind: 5, matches: true });
    });
    document.getElementById('ex-run').click();
    await settle();
    document.querySelector('#ex-chips button').click();
    await settle();
    document.querySelector('#ex-result .ex-drill button').click();
    await settle();
    expect(drilled[0].opportunity_ids).toEqual([7]);
    expect(sent(posts, '/q')).toMatchObject({
      opportunity_ids: [7],
      sql: 'ROWS',
    });
  });

  it('a load under way when the last source is removed leaves the rail empty', async () => {
    const { document, releaseLoad } = mount({
      cached: 0,
      cachedAfterLoad: 40,
      holdLoad: true,
    });
    await settle();
    document.querySelector('#ex-cache button').click();
    await settle();
    document.querySelector('#ex-chips button').click();
    releaseLoad();
    await settle();
    expect(document.getElementById('ex-chips').textContent).toBe(
      'Nothing chosen yet.',
    );
    expect(document.getElementById('ex-cache').textContent).toBe(
      'Choose programs, opportunities or a workflow.',
    );
  });
});

describe('a save under way', () => {
  it('is sent once, however often Enter is pressed, and its dialog waits for it', async () => {
    const { window, document } = mount({ space: SPACE });
    await settle();
    let release;
    let saves = 0;
    answering(window, '/sp/42/items/', () => {
      saves += 1;
      return new Promise((resolve) => {
        release = () => resolve(json({ saved: { id: 1, version: 1 } }));
      });
    });
    const dialog = document.getElementById('ex-save-dialog');
    const name = document.getElementById('ex-save-name');
    const press = (key) =>
      name.dispatchEvent(new window.KeyboardEvent('keydown', { key }));
    document.getElementById('ex-save').click();
    name.value = 'Mine';
    press('Enter');
    press('Enter');
    press('Escape');
    expect(saves).toBe(1);
    expect(dialog.hidden).toBe(false);
    // The assistant's proposal would be closed by the save that is finishing.
    await expect(
      window.LABSDATA_ACTIONS.proposeSave({ name: 'Other', sql: 'SELECT 2' }),
    ).rejects.toThrow('saving something now');
    release();
    await settle();
    expect(dialog.hidden).toBe(true);
    expect(document.getElementById('ex-save-confirm').disabled).toBe(false);
  });
});

describe('what labs refuses', () => {
  const item = { id: 5, name: 'Kept', sql: 'S', version: 1, versions: [] };
  const table = { id: 6, name: 't_a', status: 'ready', can_change: true };

  it.each([
    ['ex-space-items', '.del', '/sp/42/items/5/delete/'],
    ['ex-artifacts', '.del', '/sp/42/artifacts/5/delete/'],
    ['ex-saved', '.del', '/s/5/delete/'],
    ['ex-kept-tables', '.del', '/sp/42/tables/6/delete/'],
    ['ex-kept-tables', '.ex-btn', '/sp/42/tables/6/rebuild/'],
  ])('is said by its list (%s %s)', async (id, button, url) => {
    const { window, document } = mount({
      space: SPACE,
      items: [item],
      artifacts: [item],
      saved: [item],
      tables: [table],
    });
    await settle();
    window.confirm = () => true;
    let refused = true;
    answering(window, url, () =>
      refused ? json({ message: 'Not yours to change.' }, 403) : json({}),
    );
    const errors = () =>
      [...document.querySelectorAll('.ex-error[role="alert"]')].map(
        (e) => e.textContent,
      );
    document.querySelector(`#${id} ${button}`).click();
    await settle();
    expect(errors()).toEqual(['Not yours to change.']);
    expect(document.getElementById(id).textContent).not.toBe('');
    refused = false;
    document.querySelector(`#${id} ${button}`).click();
    await settle();
    expect(errors()).toEqual([]);
  });

  it('a load that fails can be tried again', async () => {
    const { window, document } = mount({ cached: 0, cachedAfterLoad: 40 });
    await settle();
    const rail = document.getElementById('ex-cache');
    const answer = window.fetch;
    answering(window, '/d', () => json({ message: 'Took too long.' }, 504));
    rail.querySelector('button').click();
    await settle();
    expect(rail.textContent).toBe('Took too long. Try again');
    window.fetch = answer;
    named(rail, 'Try again').click();
    await settle();
    expect(rail.textContent).toContain('40 visits');
  });
});

describe('without a mouse', () => {
  const press = (window, node, key, shiftKey = false) =>
    node.dispatchEvent(
      new window.KeyboardEvent('keydown', {
        key,
        shiftKey,
        bubbles: true,
        cancelable: true,
      }),
    );

  it('a cell opens its rows from a real button', async () => {
    const { window, document, posts } = mount({
      result: {
        ...RESULT,
        drill: { columns: [false, true], kinds: ['group', 'agg'] },
      },
    });
    await settle();
    window.LABSDATA.drillUrl = '/dr';
    answering(window, '/dr', () =>
      json({ sql: 'ROWS', rows_behind: 1, matches: true }),
    );
    document.getElementById('ex-run').click();
    await settle();
    const button = document.querySelector('#ex-result td.ex-drill > button');
    expect(button.type).toBe('button');
    expect(button.textContent).toBe('1');
    button.click();
    await settle();
    expect(sent(posts, '/q').sql).toBe('ROWS');
  });

  it('the canvas tabs say which is open and keep the focus', async () => {
    const { window, document } = mount({ space: SPACE });
    await settle();
    await window.LABSDATA_ACTIONS.showQuery({ sql: 'SELECT 2' });
    const editor = document.querySelector('.ex-tab[data-tab="editor"] button');
    editor.focus();
    editor.click();
    const open = document.querySelectorAll('#ex-tabs [aria-current="true"]');
    expect(open).toHaveLength(1);
    expect(open[0].closest('.ex-tab').dataset.tab).toBe('editor');
    expect(document.activeElement).toBe(open[0]);
  });

  it('the save box holds the focus, closes on Escape and gives it back', async () => {
    const { document, window } = mount();
    await settle();
    const save = document.getElementById('ex-save');
    save.focus();
    save.click();
    const name = document.getElementById('ex-save-name');
    const confirm = document.getElementById('ex-save-confirm');
    expect(document.activeElement).toBe(name);
    press(window, name, 'Tab', true);
    expect(document.activeElement).toBe(confirm);
    press(window, confirm, 'Tab');
    expect(document.activeElement).toBe(name);
    press(window, confirm, 'Escape');
    expect(document.getElementById('ex-save-dialog').hidden).toBe(true);
    expect(document.activeElement).toBe(save);
  });

  it('every field on the page has a name', () => {
    const page = readFileSync(
      new URL('../../templates/labsdata/index.html', import.meta.url),
      'utf8',
    );
    const { document } = new Window();
    document.body.innerHTML = page.slice(page.indexOf('{% block content %}'));
    const unnamed = [...document.querySelectorAll('input, select, textarea')]
      .filter(
        (n) =>
          !n.hasAttribute('aria-label') &&
          !n.closest('label') &&
          !document.querySelector(`label[for="${n.id}"]`),
      )
      .map((n) => n.id);
    expect(unnamed).toEqual([]);
  });
});
