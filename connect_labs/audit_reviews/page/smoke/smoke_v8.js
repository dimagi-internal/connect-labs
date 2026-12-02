// The rebuilt page against a stand-in server: every screen, and what each action sends.
const fs = require('fs'), path = require('path');
const Babel = require('@babel/standalone');
const React = require('react');
const TR = require('react-test-renderer');

const src = fs.readFileSync(path.join(__dirname, '..', process.env.RENDER || 'render.jsx'), 'utf8');
const code = Babel.transform(src + '\n;module.exports = WorkflowUI;', { presets: ['react'] }).code;
const load = (f) => JSON.parse(fs.readFileSync(path.join(__dirname, f), 'utf8'));

const tick = (ms) => new Promise((r) => setTimeout(r, ms || 0));
const text = (n) => (typeof n === 'string' ? n : (n.children || []).map(text).join(''));
let failures = 0;
function check(c, msg) { if (!c) { console.error('FAIL: ' + msg); failures++; } else console.log('ok  ' + msg); }

function mount(world, href) {
  const calls = [];
  let current = world;
  // LLO call notes, as connect_labs/audit_reviews/calls.py answers them.
  const callList = [];
  let callSeq = 0, itemSeq = 0;
  const llos = Object.keys((world && world.entityInfo) || {}).filter((k) => world.entityInfo[k].type === 'llo')
    .map((k) => ({ key: k, name: world.entityInfo[k].name || k.slice(4) }));
  const callsServer = (url, method, body) => {
    const okj = (j) => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(j) });
    if (method === 'GET') return okj({ calls: callList, llos, drive_reader: 'reader@labs.iam.gserviceaccount.com' });
    const find = (id) => callList.filter((c) => c.id === id)[0];
    let c = null;
    if (body.op === 'save') {
      if (body.id == null) {
        callSeq += 1;
        c = { id: 700 + callSeq, number: callSeq, llo: body.llo, llo_name: (llos.filter((l) => l.key === body.llo)[0] || {}).name, call_date: body.call_date || null,
          title: '', attendees: '', notes: '', status: 'planned', version: 1, items: [] };
        callList.unshift(c);
      } else { c = find(body.id); Object.assign(c, { call_date: body.call_date, title: body.title, attendees: body.attendees, notes: body.notes, notes_doc_url: body.notes_doc_url || '' }); c.version += 1; }
    } else if (body.op === 'add_item') {
      c = find(body.id); itemSeq += 1;
      c.items.push(Object.assign({ id: 900 + itemSeq, status: 'to_discuss', outcome: '', by: 'Staff One', at: Date.parse('2026-12-01T10:00:00Z'),
        snapshot: body.item.kind === 'metric' ? { metric: body.item.metric, label: body.item.metric, value: 36, state: 'red', week: '2026-11-29' }
          : body.item.kind === 'review' ? { week: '2026-11-29', metrics: [{ metric: 'm_on_time_28d', label: 'On time', value: 52, state: 'yellow', runs: 3, detail: false }], last_action: null }
          : { type: 'comment', text: 'copied' } }, body.item));
      c.version += 1;
    } else if (body.op === 'update_item') {
      c = find(body.id); Object.assign(c.items.filter((i) => i.id === body.item.id)[0], body.item); c.version += 1;
    } else if (body.op === 'import_notes') {
      c = find(body.id);
      const pts = {};
      c.items.forEach((i, k) => { pts[String(i.id)] = k === 0 ? { status: 'discussed', outcome: 'She was on leave; back Monday.' } : { status: 'not_covered', outcome: '' }; });
      return okj({ call: c, calls: callList, drafts: { doc_name: 'PIPN - Notes by Gemini', points: pts, other_topics: ['Weighing scales stock'] } });
    } else if (body.op === 'held') {
      c = find(body.id); c.status = 'held'; c.call_date = body.call_date; c.version += 1;
      c.items.forEach((i) => { if (i.status === 'discussed') i.recorded_event_id = 'call' + c.id + '-r' + i.review; });
    }
    return okj({ call: c, calls: callList, recorded: [] });
  };
  let loc = href || 'https://labs.example.org/labs/workflow/30017/run/?run_id=30019&opportunity_id=1487';
  const stack = [loc];
  const pops = [];
  const fakeWindow = {
    get location() { const u = new URL(loc); return { href: loc, search: u.search }; },
    history: {
      replaceState: (_a, _b, url) => { loc = new URL(url, loc).href; stack[stack.length - 1] = loc; },
      pushState: (_a, _b, url) => { loc = new URL(url, loc).href; stack.push(loc); },
    },
    addEventListener(t, fn) { if (t === 'popstate') pops.push(fn); },
    removeEventListener(t, fn) { const i = pops.indexOf(fn); if (t === 'popstate' && i >= 0) pops.splice(i, 1); },
    scrollTo() {},
  };
  const nav = { clipboard: { writeText: (t) => { calls.push({ url: 'clipboard', body: t }); return Promise.resolve(); } } };
  const ok = (j) => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(j) });
  const fetchImpl = (url, opts) => {
    opts = opts || {};
    if (/\/files\//.test(url)) {
      // A document: uploaded as the body itself, read back as bytes.
      if (opts.method === 'POST') {
        const name = decodeURIComponent((/[?&]name=([^&]*)/.exec(url) || [])[1] || '');
        calls.push({ url, method: 'POST', upload: { name, size: opts.body.size, type: opts.headers['content-type'] } });
        return ok({ attachment: { id: 50 + calls.filter((c) => c.upload).length, name, size: opts.body.size, type: 'application/pdf' } });
      }
      calls.push({ url, method: 'GET' });
      return Promise.resolve({ ok: true, status: 200, blob: () => Promise.resolve(new Blob(['%PDF'])) });
    }
    const body = opts.body ? JSON.parse(opts.body) : null;
    calls.push({ url, method: opts.method || 'GET', body });
    if (/\/calls\//.test(url)) return callsServer(url, opts.method || 'GET', body);
    if (/(indicator-)?definitions\//.test(url)) {
      const ids = decodeURIComponent((/indicators=([^&]*)/.exec(url) || [])[1] || '').split(',');
      return ok({ indicators: ids.map((id) => ({
        indicator: id, title: 'Def', entity: { name: 'baby', plural: 'babies' }, meta: { plain: 'Plain words from the registry.' },
        english: { plain: 'Plain words from the registry.',
          definition: 'The number of babies where (first visit on time) and (in fv base), as a percentage of the number of babies where in fv base. Shown only when the denominator is at least 10.' },
      })) });
    }
    if (/link-preview/.test(url)) {
      const u = decodeURIComponent((/[?&]url=([^&]*)/.exec(url) || [])[1] || '');
      return ok({ url: u, title: /example\.org/.test(u) ? 'Weekly plan' : null });
    }
    if (/ocs-bots/.test(url)) return ok({ bots: [{ id: 'bot-inv', name: 'KC investigator' }, { id: 'bot-survey', name: 'General survey' }] });
    if (/settings\/preview/.test(url)) return ok({ before: { open_reviews: 12, triage_open_new: 3, triage_ready_to_close: 1 }, after: { open_reviews: 9, triage_open_new: 1, triage_ready_to_close: 1 } });
    if (!opts.method) return ok(current);
    // As the real server: a save answers with the review data only, without what the read adds around it.
    const { owner_candidates, me, opportunity_names, audit_setups, chatbot_kinds, ...bare } = current || {};
    return ok({ recorded: [], world: bare });
  };
  const mod = { exports: null };
  new Function('React', 'module', 'fetch', 'window', 'navigator', 'URL', 'URLSearchParams', code)(React, mod, fetchImpl, fakeWindow, nav, URL, URLSearchParams);
  // The browser's Back: the previous entry becomes the address, then popstate.
  const back = () => { if (stack.length > 1) stack.pop(); loc = stack[stack.length - 1]; pops.slice().forEach((fn) => fn({})); };
  return { WorkflowUI: mod.exports, calls, getLoc: () => loc, back, depth: () => stack.length };
}
async function render(m, props) {
  let r;
  const createNodeMock = (el) => (el.type === 'div' && /w-full/.test(el.props.className || '') && el.props.className.indexOf('mt-2.5') >= 0 ? { clientWidth: 1100 } : null);
  await TR.act(async () => {
    r = TR.create(React.createElement(m.WorkflowUI, {
      definition: { name: 'KC Audit reviews', config: {} },
      instance: { id: 30019, definition_id: 30017, opportunity_id: 1487, state: {} }, scope: { user: { name: 'Staff One' } },
      ...(props || {}),
    }), { createNodeMock });
  });
  await TR.act(async () => { await tick(); });
  await TR.act(async () => { await tick(); });
  return r;
}
const page = (r) => text(r.root.findByType('div'));
const buttons = (r, label) => r.root.findAll((n) => n.type === 'button' && text(n).trim().indexOf(label) === 0);
async function click(node, arg) { await TR.act(async () => { node.props.onClick(arg || { stopPropagation() {}, preventDefault() {} }); await tick(); }); }
async function change(node, value) { await TR.act(async () => { node.props.onChange({ target: { value } }); await tick(); }); }
// The formatted-text editor (000_editor.jsx) reports Markdown through onChange; typing itself is tested in a real browser.
const editor = (root, id) => root.findAll((n) => n.props && n.props.rteId === id && typeof n.props.onChange === 'function' && typeof n.type === 'function')[0];
async function typeIn(root, id, md) { await TR.act(async () => { editor(root, id).props.onChange(md); await tick(); }); }

(async () => {
  // ── Triage, with decisions waiting ──
  const w3 = load('world3.json');
  const pending = w3.latestProposals.filter((p) => p.pending).length;
  let m = mount(w3);
  let r = await render(m);
  check(/Triage this week’s run/.test(page(r)), 'lands on Triage when decisions are waiting');
  const tabTriage = r.root.findAll((n) => n.type === 'button' && /^Triage/.test(text(n)))[0];
  check(text(tabTriage).indexOf(String(pending)) >= 0, 'the Triage tab shows ' + pending + ' waiting');
  const boxes = () => r.root.findAll((n) => n.type === 'input' && n.props.type === 'checkbox' && !n.props['data-select-all']);
  check(boxes().length === pending && boxes().every((b) => b.props.checked), 'every Triage row starts ticked');
  check(/Open new/.test(page(r)) && /Ready to close/.test(page(r)) && !/Updated automatically, not listed here/.test(page(r)) && !/They were updated automatically/.test(page(r)),
    'tiles, without the automatic-update notes');
  const ths = r.root.findAll((n) => n.type === 'th').map((n) => text(n).trim());
  check(ths.indexOf('Recommendation') >= 0 && ths.indexOf('Decision') < 0 && ths.indexOf('Review') < 0, 'Triage columns: Recommendation, no Decision or Review column');
  const tables = r.root.findAll((n) => n.type === 'table' && n.props.style && n.props.style.tableLayout === 'fixed');
  check(tables.length >= 1 && tables.every((t) => JSON.stringify(t.findAll((n) => n.type === 'col').map((c) => c.props.style)) === JSON.stringify(tables[0].findAll((n) => n.type === 'col').map((c) => c.props.style))), 'every Triage section uses the same column widths (' + tables.length + ' sections)');
  check(/recommended new audit reviews? at (FLW|LLO|program|Opportunity) level/.test(page(r)), 'section headings say the number is recommended new audit reviews at that level');
  const defGet = m.calls.filter((c) => /definitions\//.test(c.url));
  check(defGet.length === 1 && /indicators=[^&]*%2C|indicators=[^&,]*(&|$)/.test(defGet[0].url), 'Triage reads the metric definitions in one call');
  const nSpan = r.root.findAll((n) => n.type === 'span' && /^n=\d+$/.test(text(n)) && n.props.title)[0];
  check(nSpan && /^n = \d+: the number of babies this figure is calculated over\.\n\nPlain words from the registry\.$/.test(nSpan.props.title), 'n has a registry tooltip: ' + JSON.stringify(nSpan && nSpan.props.title));
  const heads = () => r.root.findAll((n) => n.type === 'button' && n.props['aria-expanded'] != null);
  const before = boxes().length;
  await click(heads()[0]);
  check(heads()[0].props['aria-expanded'] === false && boxes().length < before, 'a section collapses');
  await click(heads()[0]);
  check(boxes().length === before, 'and opens again');
  {
    // Select / deselect all, per level, with the header checkbox (no words in the header any more).
    const firstTable = () => r.root.findAll((n) => n.type === 'table' && n.findAll((x) => x.type === 'input' && x.props['data-select-all']).length)[0];
    const allBox = () => firstTable().findAll((n) => n.type === 'input' && n.props['data-select-all'])[0];
    const levelRows = () => firstTable().findAll((n) => n.type === 'input' && n.props.type === 'checkbox' && !n.props['data-select-all']);
    const ticked = () => boxes().filter((b) => b.props.checked).length;
    const level = allBox().props['aria-label'].replace('Select all ', '').replace(' rows', '');
    check(allBox().props.checked === true && !/ of \d+ ticked/.test(page(r)) && !r.root.findAll((x) => x.type === 'button' && /^(Select|Deselect) all$/.test(text(x))).length,
      'a level whose rows are all ticked shows its header box ticked; no tick count or select-all links');
    const n = levelRows().length, before = ticked();
    await TR.act(async () => { allBox().props.onChange(); await tick(); });
    check(levelRows().every((b) => !b.props.checked) && ticked() === before - n && allBox().props.checked === false, 'the header box unticks that level (' + level + ') only');
    check(ticked() > 0, 'other levels stay ticked');
    await TR.act(async () => { allBox().props.onChange(); await tick(); });
    check(levelRows().every((b) => b.props.checked) && ticked() === before, 'the header box ticks the level again');
    const toggleBtn = heads()[0];
    check(text(toggleBtn).trim() === '' && /^(Collapse|Expand) /.test(toggleBtn.props['aria-label']) && toggleBtn.props.style.border === 'none', 'the collapse control is just an arrow, no words or circle (named for screen readers)');
  }
  check(/[?&]tab=triage(&|$)/.test(m.getLoc()), 'the address says tab=triage: ' + m.getLoc());
  for (const [label, key] of [['Program health', 'health'], ['Settings', 'settings'], ['Reviews', 'reviews']]) {
    await click(r.root.findAll((n) => n.type === 'button' && text(n).indexOf(label) === 0 && n.props['aria-current'] !== undefined || (n.type === 'button' && text(n).indexOf(label) === 0 && n.parent && n.parent.type === 'nav'))[0]);
    check(new RegExp('[?&]tab=' + key + '(&|$)').test(m.getLoc()), 'selecting ' + label + ' puts tab=' + key + ' in the address');
  }
  for (const key of ['health', 'settings', 'reviews', 'triage']) {
    const mm = mount(w3, 'https://labs.example.org/labs/workflow/30017/run/?run_id=30019&opportunity_id=1487&tab=' + key);
    const rr = await render(mm);
    const on = rr.root.findAll((n) => n.type === 'button' && n.props['aria-current'] === 'page')[0];
    check(on && text(on).toLowerCase().replace('program ', '').indexOf(key) === 0, 'opening ?tab=' + key + ' lands on that tab');
  }
  await click(r.root.findAll((n) => n.type === 'button' && text(n).indexOf('Triage') === 0)[0]);
  {
    const onTab = () => text(r.root.findAll((n) => n.type === 'button' && n.props['aria-current'] === 'page')[0] || { children: [] });
    const nav = (label) => click(r.root.findAll((n) => n.type === 'button' && text(n).indexOf(label) === 0 && n.parent && n.parent.type === 'nav')[0]);
    await nav('Program health'); await nav('Settings');
    await TR.act(async () => { m.back(); await tick(); });
    check(/^Program health/.test(onTab()) && /tab=health/.test(m.getLoc()), 'Back returns to the previous tab (Program health)');
    await TR.act(async () => { m.back(); await tick(); });
    check(/^Triage/.test(onTab()) && /tab=triage/.test(m.getLoc()), 'Back again returns to Triage');
    const depth = m.depth();
    await TR.act(async () => { await tick(); });
    check(m.depth() === depth, 'going Back adds no new history entry');
  }
  {
    // Filter to one LLO, set its rows aside: only that LLO's rows (its own and its FLWs') are sent.
    const pend = w3.latestProposals.filter((p) => p.pending && p.kind !== 'absent');
    const info = (k) => w3.entityInfo[k] || {};
    const lloOfE = (e) => (e.type === 'llo' ? e.name : e.type === 'program' ? '' : e.llo || '');
    const llo = pend.map((p) => lloOfE(info(p.ent))).filter(Boolean)[0];
    const want = pend.filter((p) => lloOfE(info(p.ent)) === llo).map((p) => p.ent).sort();
    const lloSel = r.root.findAll((n) => n.type === 'select' && n.findAll((o) => o.type === 'option' && o.props.value === llo).length)[0];
    await change(lloSel, llo);
    check(/Showing \d+ of \d+/.test(page(r)) && boxes().length === want.length, 'filtering Triage by LLO ' + llo + ' shows its ' + want.length + ' rows');
    const before = m.calls.filter((c) => /decisions/.test(c.url)).length;
    await click(buttons(r, 'Not this week')[0]);
    check(/Why \(required\)/.test(text(r.root)) && m.calls.filter((c) => /decisions/.test(c.url)).length === before,
      'Not this week asks why first (required for proposed new reviews) and saves nothing yet');
    await click(buttons(r, 'Set aside').filter((b) => text(b) === 'Set aside')[0]);
    check(/Say why/.test(text(r.root)) && m.calls.filter((c) => /decisions/.test(c.url)).length === before, 'without a reason nothing is set aside');
    const why = r.root.findAll((n) => n.type === 'textarea' && /Why no review/.test(n.props.placeholder || ''))[0];
    await change(why, 'LLO lead on leave; revisit next run');
    await click(buttons(r, 'Set aside').filter((b) => text(b) === 'Set aside')[0]);
    const sent = m.calls.filter((c) => /decisions/.test(c.url)).pop();
    check(sent && sent.body.decisions.every((d) => d.kind === 'dismiss' && d.note === 'LLO lead on leave; revisit next run') &&
      sent.body.decisions.map((d) => d.entity).sort().join() === want.join(), 'Not this week sets aside exactly that LLO rows, each with the reason');
    const metric = pend[0].metrics[0];
    check(!r.root.findAll((n) => n.type === 'button' && text(n) === 'Clear filters').length && boxes().length === pend.length && /filters cleared/.test(text(r.root)),
      'setting aside every row the filter showed clears the filter, so what is left shows');
    const mSel = r.root.findAll((n) => n.type === 'select' && n.findAll((o) => o.type === 'option' && o.props.value === metric).length)[0];
    await change(mSel, metric);
    check(boxes().length === pend.filter((p) => p.metrics.indexOf(metric) >= 0).length, 'filtering by metric shows the rows about it');
    await click(r.root.findAll((n) => n.type === 'button' && text(n) === 'Clear filters')[0]);
  }
  await TR.act(async () => { boxes()[0].props.onChange(); });
  await click(buttons(r, 'Confirm selected')[0]);
  let post = m.calls.filter((c) => /decisions/.test(c.url)).pop();
  check(post && post.body.decisions.length === pending - 1 && post.body.run_id === w3.runs[w3.latestRi].run_id, 'confirm sends the ticked rows only, with the run shown');

  {
    // A server without owners yet: no owner column, filter, view or picker.
    const mm = mount(w3, 'https://labs.example.org/labs/workflow/30017/run/?run_id=30019&opportunity_id=1487&tab=reviews');
    const rr = await render(mm);
    const ths = rr.root.findAll((n) => n.type === 'th').map((n) => text(n).trim());
    check(ths.indexOf('Owner') < 0 && !rr.root.findAll((n) => n.type === 'button' && /^Mine/.test(text(n))).length && !/Anyone/.test(text(rr.root)),
      'without owners on the server, the list shows no owner column, filter or Mine view');
  }
  {
    const w = JSON.parse(JSON.stringify(w3));
    const p0 = w.latestProposals.find((p) => p.pending && p.cls === 'open');
    p0.pending = false; p0.decided = 'dismissed';
    w.set_aside = [{ entity: p0.ent, note: 'Not convinced yet', by: 'Ann Owner', at: Date.now() }];
    const mm = mount(w);
    const rr = await render(mm);
    check(/Set aside this week/.test(text(rr.root)) && /Not convinced yet/.test(text(rr.root)) && /Ann Owner/.test(text(rr.root)),
      'Triage lists what was set aside this week, with why and by whom');
    await click(rr.root.findAll((n) => n.type === 'button' && text(n) === 'Undo')[0]);
    check(/Set aside because: .Not convinced yet./.test(text(rr.root)), 'Undo shows the original reason');
    await click(rr.root.findAll((n) => n.type === 'button' && text(n) === 'Put back in Triage')[0]);
    const u = mm.calls.filter((c) => /decisions/.test(c.url)).pop();
    check(u && u.body.decisions[0].kind === 'undo_dismiss' && u.body.decisions[0].entity === p0.ent, 'Undo puts the proposal back in Triage');
    const plain = mount(w3);
    const pr = await render(plain);
    check(!/Set aside this week/.test(text(pr.root)), 'without the list from the server, nothing extra shows');
  }
  {
    // Filter to an LLO and set aside only some of its rows, while the server's answer says nothing of
    // that LLO is left waiting (decided elsewhere meanwhile): the stale filter must not hide the rest.
    const w = JSON.parse(JSON.stringify(w3));
    const mm = mount(w);
    const rr = await render(mm);
    const info = (k) => w.entityInfo[k] || {};
    const lloOfP = (p) => { const e = info(p.ent); return e.type === 'llo' ? e.name : e.llo; };
    const llo = w.latestProposals.filter((p) => p.pending && p.cls === 'open').map(lloOfP).filter(Boolean)[0];
    const sel = rr.root.findAll((n) => n.type === 'select' && n.findAll((o) => o.type === 'option' && o.props.value === llo).length)[0];
    await change(sel, llo);
    const rowBoxes = () => rr.root.findAll((n) => n.type === 'input' && n.props.type === 'checkbox' && !n.props['data-select-all']);
    if (rowBoxes().length > 1) await TR.act(async () => { rowBoxes()[0].props.onChange(); });
    w.latestProposals.forEach((p) => { if (lloOfP(p) === llo) { p.pending = false; p.decided = 'dismissed'; } });
    await click(rr.root.findAll((n) => n.type === 'button' && /^Not this week/.test(text(n)))[0]);
    await change(rr.root.findAll((n) => n.type === 'textarea' && /Why/.test(n.props.placeholder || ''))[0], 'covered elsewhere');
    await click(rr.root.findAll((n) => n.type === 'button' && text(n) === 'Set aside')[0]);
    await TR.act(async () => { await tick(); });
    const left = w.latestProposals.filter((p) => p.pending && p.kind !== 'absent').length;
    check(left > 0 && rowBoxes().length === left, 'a filter for an LLO with nothing left waiting never hides the rest (' + rowBoxes().length + ' of ' + left + ' shown)');
  }
  // ── Reviews, with nothing waiting ──
  const w2 = load('world2.json');
  w2.owner_candidates = [{ id: 7, name: 'Ann Owner' }, { id: 8, name: 'Ben Lead' }];
  w2.me = { id: 7, name: 'Ann Owner' };
  {
    const rv = w2.reviews.find((x) => x.id === 1004);
    const team = rv.events.filter((e) => e.team);
    team.forEach((e, i) => { e.id = 'ev' + i; });
    team[1].payload.text = 'Following up. Notes: https://docs.google.com/document/d/abc123/edit and https://example.org/plan.';
    rv.pinned = ['ev1'];
    rv.owner = { user_id: 8, name: 'Ben Lead' };
    w2.reviews.find((x) => x.id !== 1004 && x.status === 'open').owner = { user_id: 7, name: 'Ann Owner' };
  }
  m = mount(w2);
  r = await render(m);
  check(/Open now/.test(page(r)) && !/Record what was done/.test(page(r)), 'lands on Reviews when nothing waits in Triage, without the intro line');
  check(!/Needs the team’s attention/.test(page(r)), 'no attention banner on Reviews');
  const nOpen = w2.reviews.filter((x) => x.status === 'open').length;
  const tabRev = r.root.findAll((n) => n.type === 'button' && /^Reviews/.test(text(n)))[0];
  check(text(tabRev).trim() === 'Reviews' + nOpen, 'the Reviews tab shows ' + nOpen + ' open');
  check(/Opened from the week to \d+ [A-Z][a-z]{2} run/.test(page(r)) && /Closed since \d+ [A-Z][a-z]{2}/.test(page(r)), 'the cards name their dates');
  check(/Worse this week \(\d+\)/.test(page(r)) && /Still yellow or red \(\d+\)/.test(page(r)), 'the views show their counts');
  check(/✓/.test(text(r.root.findAll((n) => n.type === 'button' && /^Triage/.test(text(n)))[0])), 'Triage tab shows a tick when empty');
  const search = r.root.findAll((n) => n.type === 'input' && n.props.placeholder === 'Name or #id')[0];
  await change(search, '#1004');
  const rows = r.root.findAll((n) => n.type === 'tr' && typeof n.props.onClick === 'function');
  check(rows.length === 1 && /#1004/.test(text(rows[0])), 'search by #id finds review 1004');
  check(/Weeks open/.test(page(r)) && /Last action/.test(page(r)) && /Owner/.test(page(r)), 'the list has an Owner column');
  await change(search, '');
  check(/Ben Lead/.test(page(r)) && /Ann Owner \(me\)/.test(page(r)), 'owners show in the list, mine marked');
  await click(r.root.findAll((n) => n.type === 'button' && /^Mine/.test(text(n)))[0]);
  const mine = r.root.findAll((n) => n.type === 'tr' && typeof n.props.onClick === 'function');
  check(mine.length === 1 && /Ann Owner/.test(text(mine[0])), 'the Mine view lists only my reviews');
  await click(r.root.findAll((n) => n.type === 'button' && /^All open/.test(text(n)))[0]);
  const ownerFilter = r.root.findAll((n) => n.type === 'select' && /Anyone/.test(text(n)))[0];
  await change(ownerFilter, 'none');
  check(r.root.findAll((n) => n.type === 'tr' && typeof n.props.onClick === 'function').every((t) => /Unassigned/.test(text(t))), 'the Owner filter shows unassigned reviews');
  await change(ownerFilter, '');
  await change(r.root.findAll((n) => n.type === 'input' && n.props.placeholder === 'Name or #id')[0], '#1004');
  await click(r.root.findAll((n) => n.type === 'tr' && typeof n.props.onClick === 'function')[0]);
  check(/Record action/.test(page(r)) && /Week by week/.test(page(r)) && /Metrics under review/.test(page(r)) && /Timeline/.test(page(r)), 'review page sections');
  check(/Why/.test(page(r)) && /Opened/.test(page(r)), 'opened and why');
  check(/review=1004/.test(m.getLoc()), 'the address follows the open review');

  // owner, pins, link cards
  await TR.act(async () => { await tick(30); });
  const ownerSel = r.root.findAll((n) => n.type === 'select' && n.props['aria-labelledby'] === 'owner-1004')[0];
  {
    const heads = r.root.findAll((n) => n.type === 'select' && n.props['aria-labelledby'] === 'owner-1004');
    const pill = r.root.findAll((n) => n.type === 'span' && n.props.id === 'owner-1004')[0];
    check(heads.length === 1 && heads[0].props.value === '8' && pill && pill.parent.findAll((x) => x === heads[0]).length === 1 && !/Keeps it updated and sees it closed/.test(page(r)),
      'the owner is shown and chosen in the ticket heading (no picker in the summary box)');
  }
  check(ownerSel && ownerSel.props.value === '8' && /Unassigned/.test(text(ownerSel)) && /Ann Owner \(me\)/.test(text(ownerSel)), 'the owner picker shows the owner, me first, and Unassigned');
  await change(ownerSel, '7');
  check(r.root.findAll((n) => n.type === 'select' && n.props['aria-labelledby'] === 'owner-1004').length === 1 && /Owner:/.test(page(r)),
    'after a save (whose answer has no owner list) the owner controls stay');
  post = m.calls.filter((c) => /events/.test(c.url)).pop();
  check(post && post.body.type === 'owner' && post.body.payload.user_id === 7, 'choosing an owner saves an owner event');
  await change(ownerSel, '');
  post = m.calls.filter((c) => /events/.test(c.url)).pop();
  check(post && post.body.type === 'owner' && post.body.payload.user_id === null, 'Unassigned clears the owner');
  check(/Pinned · 1/.test(page(r)), 'the pinned strip shows the pinned comment');
  const pins = r.root.findAll((n) => n.type === 'button' && (n.props['aria-label'] === 'Pin' || n.props['aria-label'] === 'Unpin'));
  check(pins.length >= 3 && pins.filter((b) => b.props['aria-pressed']).length === 2, 'team items have pin buttons; the pinned one shows pressed in the strip and the timeline');
  await click(pins.find((b) => !b.props['aria-pressed']));
  post = m.calls.filter((c) => /events/.test(c.url)).pop();
  check(post && post.body.type === 'pin' && post.body.payload.target === 'ev0', 'pinning saves a pin event naming the item');
  await click(pins.find((b) => b.props['aria-pressed']));
  post = m.calls.filter((c) => /events/.test(c.url)).pop();
  check(post && post.body.type === 'unpin' && post.body.payload.target === 'ev1', 'unpinning saves an unpin event');
  const cards = () => r.root.findAll((n) => n.type === 'button' && /^Copy link to /.test(n.props['aria-label'] || ''));
  check(cards().length >= 2 && cards().some((b) => /Google Doc/.test(text(b)) && /docs\.google\.com/.test(text(b))), 'links in comments become cards with their type and site');
  const lp = m.calls.filter((c) => /link-preview/.test(c.url));
  check(lp.length === 2 && lp.every((c) => /url=https%3A/.test(c.url)) && lp.every((c) => /opportunity_id=1487/.test(c.url)), 'titles are asked for each link once, in scope');
  check(cards().some((b) => /Weekly plan/.test(text(b))) && !cards().some((b) => /Sign/.test(text(b))), 'a public page shows its title; a private doc shows its type');
  await click(cards().find((b) => /Weekly plan/.test(text(b))));
  check(m.calls.some((c) => c.url === 'clipboard' && c.body === 'https://example.org/plan'), 'selecting a card copies the link (it never opens another site)');
  check(/Link copied/.test(text(r.root)), 'and says it was copied');
  await typeIn(r.root, 'rv-comment', 'See https://drive.google.com/file/d/xyz/view');
  check(cards().some((b) => /Google Drive file/.test(text(b))), 'a link being typed shows its card before saving');
  await typeIn(r.root, 'rv-comment', '');

  {
    const h1 = r.root.findAll((n) => n.type === 'h1')[0];
    const kids = h1.parent.children.filter((c) => typeof c !== 'string');
    const at = (pred) => kids.findIndex(pred);
    const iName = at((c) => c === h1), iId = at((c) => c.props && c.props.title === 'Copy a link to this review');
    const iStatus = at((c) => c !== h1 && /^(Open|Closed)/.test(text(c))), iOwner = at((c) => /Owner:/.test(text(c)));
    check(iName < iId && iId < iStatus && iStatus < iOwner, 'the heading reads name, #number (copy link), status, owner');
  }
  // copy link
  await click(r.root.findAll((n) => n.type === 'button' && n.props.title === 'Copy a link to this review')[0]);
  check(m.calls.some((c) => c.url === 'clipboard' && /review=1004/.test(c.body)), 'the #id copies a link to the review');

  // definitions
  const metricBtn = r.root.findAll((n) => n.type === 'button' && n.props.title === 'What is this metric?')[0];
  await click(metricBtn);
  await TR.act(async () => { await tick(); });
  const defCall = m.calls.filter((c) => /definitions\//.test(c.url)).pop();
  check(defCall && /^\/labs\/audit-reviews\/api\/30017\/definitions\/\?opportunity_id=1487&indicators=/.test(defCall.url), 'a metric name asks the portal’s own definitions endpoint');
  check(/Plain words from the registry/.test(text(r.root)), 'and shows the definition');
  await click(buttons(r, 'Close').filter((b) => !b.props.title)[0]);

  // record an action
  await click(buttons(r, 'Record action')[0]);
  {
    const dlg = r.root.findAll((n) => n.type === 'div' && n.props.role === 'dialog')[0];
    const scroller = dlg.findAll((n) => n.type === 'div' && n.props.style && n.props.style.overflowY === 'auto')[0];
    check(/^calc\(100vh - \d+px\)$/.test(dlg.props.style.maxHeight) && !!scroller && dlg.parent.props.style.paddingTop >= 64,
      'the Record action dialog fits the window below the header; its form scrolls, its title and buttons stay in view');
  }
  const actionSel = r.root.findAll((n) => n.type === 'select').filter((s) => s.props.children && JSON.stringify(text(s)).indexOf('Investigate') >= 0)[0];
  await change(actionSel, 'share_feedback');
  await click(buttons(r, 'Save').filter((b) => text(b) === 'Save')[0]);
  check(/Choose a step/.test(text(r.root)) && /Which step are you recording\?/.test(text(r.root)) && !/What did you do/.test(text(r.root)), 'the step is asked as one being started or taken; saving without one is refused');
  const radio = r.root.findAll((n) => n.type === 'input' && n.props.type === 'radio' && !n.props.disabled);
  const call = radio.find((x) => /Call with the LLO/.test(text(x.parent)));
  await TR.act(async () => { call.props.onChange(); await tick(); });
  check(/Call held\?/.test(text(r.root)) && /Date of call/.test(text(r.root)), 'a call asks held? and when, with labels');
  const held = r.root.findAll((n) => n.type === 'select' && /Yes/.test(text(n)))[0];
  await change(held, 'no');
  await click(buttons(r, 'Save').filter((b) => text(b) === 'Save')[0]);
  await TR.act(async () => { await tick(); });
  post = m.calls.filter((c) => /events/.test(c.url)).pop();
  check(post && post.body.type === 'action' && post.body.payload.option === 'call_llo' && post.body.payload.fields.call_done === false, 'the action is saved with its option and call held = no');

  // close review
  await click(buttons(r, 'Close review')[0]);
  const statusSel = r.root.findAll((n) => n.type === 'select' && /Closed – suspended/.test(text(n)))[0];
  check(!!statusSel && ['closed_improved', 'closed_suspended', 'closed_other'].every((k) => statusSel.findAll((n) => n.type === 'option' && n.props.value === k).length === 1), 'close dialog offers all three closing statuses');
  await change(statusSel, 'closed_other');
  await click(buttons(r, 'Save').filter((b) => text(b) === 'Save')[0]);
  check(/needs a reason/.test(text(r.root)), 'Closed – other needs a reason');
  const reason = r.root.findAll((n) => n.type === 'textarea').pop();
  await change(reason, 'Left the programme');
  await click(buttons(r, 'Save').filter((b) => text(b) === 'Save')[0]);
  await TR.act(async () => { await tick(); });
  post = m.calls.filter((c) => /decisions/.test(c.url)).pop();
  check(post && post.body.decisions[0].status === 'closed_other' && post.body.decisions[0].note === 'Left the programme', 'close is saved with its reason');

  // timeline filter (re-open the review)
  await click(r.root.findAll((n) => n.type === 'tr' && typeof n.props.onClick === 'function' && /#1004/.test(text(n)))[0] || buttons(r, 'Reviews')[0]);
  if (!/Timeline/.test(page(r))) { await change(r.root.findAll((n) => n.type === 'input' && n.props.placeholder === 'Name or #id')[0], '#1004'); await click(r.root.findAll((n) => n.type === 'tr' && typeof n.props.onClick === 'function')[0]); }
  const tlItems = () => r.root.findAll((n) => n.type === 'li' && n.props.style && n.props.style.gridTemplateColumns === '34px minmax(0, 1fr) auto').length;
  const all = tlItems();
  await click(buttons(r, 'Team').pop());
  const team = tlItems();
  await click(buttons(r, 'Automatic').pop());
  const auto = tlItems();
  check(team >= 2 && auto >= 1 && team + auto === all, `timeline everything ${all} = team ${team} + automatic ${auto}`);
  await click(buttons(r, 'Everything').pop());
  check(/Call with the LLO · call held/.test(page(r)) && /Following up/.test(page(r)), 'timeline shows the call and the comment');

  // ── Program health ──
  await click(buttons(r, 'Program health')[0]);
  check(/Open reviews, week by week/.test(page(r)) && r.root.findAll((n) => n.type === 'svg').length >= 1, 'program health chart');
  check(/By last action/.test(page(r)) && /By LLO/.test(page(r)) && /By metric/.test(page(r)), 'breakdowns');
  check(!/How many reviews are open, how they changed/.test(page(r)), 'no intro line on Program health');
  const weekSels = () => r.root.findAll((n) => n.type === 'select').filter((s) => (s.props.children || []).length && /Week to/.test(text(s)));
  check(weekSels()[0].props.value === w2.latestRi - 1 && weekSels()[1].props.value === w2.latestRi && /Default: the previous run to the latest run/.test(page(r)),
    'the range defaults to the previous run → latest run, and says so');
  check(/\(previous run\)/.test(text(weekSels()[0])) && /\(latest run\)/.test(text(weekSels()[1])), 'the week options name the previous and latest runs');
  check(['Still yellow/red, improving', 'Still yellow/red, same', 'Still yellow/red, worsening'].every((s) => page(r).indexOf(s) >= 0) && !/>Still yellow or red</.test(page(r)),
    'the chart splits still yellow/red into improving, same and worsening');
  check(/\d+ improving · \d+ same · \d+ worsening/.test(page(r)), 'the still yellow or red tile shows the split');
  check(/Open now/.test(page(r)) && !/reviews open/.test(page(r)) && !/Total open/.test(page(r)) && /\d+ Program · \d+ LLO · \d+ FLW/.test(page(r)),
    'Program health has one Open now card with the levels underneath');
  check(/Still Y\/R improving/.test(page(r)) && /Still Y\/R worsening/.test(page(r)), 'the weekly table has the three columns');
  const toSel = weekSels()[1];
  const opts = toSel.findAll((n) => n.type === 'option');
  await change(toSel, String(opts[0].props.value));
  check(/As of the week to/.test(page(r)) && /Back to the default/.test(page(r)), 'the range changes what health shows');
  const tile = r.root.findAll((n) => n.type === 'div' && n.props.title === 'See these reviews')[0];
  await click(tile);
  check(/Open now/.test(page(r)), 'a tile opens the filtered list');

  // ── Settings ──
  await click(buttons(r, 'Settings')[0]);
  check(/What opens reviews/.test(page(r)) && /Under review/.test(page(r)) && /Rules version 1/.test(page(r)), 'settings: metrics section and version');
  await click(buttons(r, 'Edit')[0]);
  await click(buttons(r, 'Supporting detail')[0]);
  await TR.act(async () => { await tick(450); });
  await TR.act(async () => { await tick(); });
  check(m.calls.some((c) => /settings\/preview/.test(c.url)), 'an edit asks for a preview');
  check(/Open reviews would go from 12 to 9/.test(text(r.root)), 'the save bar shows the preview');
  await click(buttons(r, 'Save changes')[0]);
  await TR.act(async () => { await tick(); });
  post = m.calls.filter((c) => /\/settings\/\?/.test(c.url)).pop();
  const anyMetric = post && Object.keys(post.body.settings.metrics || {}).find((k) => post.body.settings.metrics[k].role === 'detail');
  check(post && anyMetric && post.body.expected_version === 1 && post.body.note, 'save sends the settings, the version edited and a note');
  await click(buttons(r, 'Actions')[0]);
  check(/Choose which actions the team can take/.test(page(r)), 'actions section');
  await click(buttons(r, '+ Add option')[0]);
  await change(r.root.findAll((n) => n.type === 'input' && n.props.placeholder && /Spot-check/.test(n.props.placeholder))[0], 'Home visit');
  await click(buttons(r, 'Add')[0]);
  check(/Added “Home visit”/.test(text(r.root)), 'adding an option makes a draft change');
  await click(buttons(r, 'Weekly run')[0]);
  check(/Suggest closing after/.test(page(r)) && /Apply these automatically too/.test(page(r)), 'weekly run section');
  await click(buttons(r, 'How the rules work')[0]);
  check(/Changes between runs/.test(page(r)), 'rules reference');

  // ── AI image audit: a metric's saved setup, created through Labs' confirm dialog ──
  {
    const base = load('world2.json');
    const SETUP = { id: 42, name: 'KC weight photos', summary: '25 most recent visits per worker · photos: upload weight image (scale validation)' };
    const withAudits = (mode) => {
      const w = JSON.parse(JSON.stringify(base));
      w.audit_setups = [SETUP];
      w.settings.metrics = { m_on_time_28d: { auditSetup: 42 } };
      w.source.mode = mode;
      return w;
    };
    const declared = { name: 'KC Audit Review Portal', config: { actions: [{ key: 'create_image_audit', type: 'create_audit', label: 'AI image audit' }] } };
    async function open(w, def, runAction) {
      const mm = mount(w, 'https://labs.example.org/labs/workflow/30017/run/?run_id=30019&opportunity_id=1487&tab=reviews&review=1004');
      let rr;
      await TR.act(async () => {
        rr = TR.create(React.createElement(mm.WorkflowUI, {
          definition: def, instance: { id: 30019, definition_id: 30017, opportunity_id: 1487, state: {} },
          scope: { user: { name: 'Staff One' } }, actions: runAction ? { runAction } : undefined,
        }), { createNodeMock: () => ({ clientWidth: 1100 }) });
      });
      await TR.act(async () => { await tick(); });
      await TR.act(async () => { await tick(); });
      return { mm, rr };
    }
    async function pickAudit(rr) {
      const b = (label) => rr.root.findAll((n) => n.type === 'button' && text(n).trim().indexOf(label) === 0);
      await click(b('Record action')[0]);
      const sel = rr.root.findAll((n) => n.type === 'select').filter((x) => /Investigate/.test(text(x)))[0];
      await change(sel, 'investigate');
      return rr.root.findAll((n) => n.type === 'input' && n.props.type === 'radio').find((x) => /AI image audit/.test(text(x.parent)));
    }

    // Not offered until the workflow declares the action.
    let o = await open(withAudits('live'), { name: 'x', config: {} }, async () => null);
    let radio = await pickAudit(o.rr);
    check(radio && radio.props.disabled, 'AI image audit is not offered until the workflow has the create_audit action');

    // Offered with a setup and the action: Save goes through Labs' dialog, then the result is recorded.
    const asked = [];
    const exec = (args) => ({ id: 9, status: 'completed', results: { [args.workers[0].key]: { status: 'ok', setup: 42, sessions: [{ id: 501, visits: 25 }] } } });
    o = await open(withAudits('live'), declared, async (key, args) => { asked.push([key, args]); return exec(args); });
    radio = await pickAudit(o.rr);
    check(radio && !radio.props.disabled, 'with a setup and the action, AI image audit is offered');
    await TR.act(async () => { radio.props.onChange(); await tick(); });
    check(/KC weight photos/.test(text(o.rr.root)) && /Labs’ confirm dialog/.test(text(o.rr.root)), 'the dialog names the metric’s setup and says Labs will confirm');
    await click(o.rr.root.findAll((n) => n.type === 'button' && text(n) === 'Save')[0]);
    await TR.act(async () => { await tick(); await tick(); });
    check(asked.length === 1 && asked[0][0] === 'create_image_audit' && asked[0][1].setup === 42 && asked[0][1].dry_run === false &&
      asked[0][1].workers[0].key === '10303::worker01' && JSON.stringify(asked[0][1].workers[0].opportunities) === '[10303]',
      'Save asks Labs to create the audit for this FLW from setup 42: ' + JSON.stringify(asked[0] && asked[0][1]));
    const ev = o.mm.calls.filter((c) => /events/.test(c.url)).pop();
    check(ev && ev.body.payload.option === 'image_audit' && ev.body.payload.audit[0].sessions[0].id === 501 && ev.body.payload.audit[0].setup_name === 'KC weight photos',
      'the action is recorded with the audit Labs created');

    // Cancelled in Labs' dialog: nothing recorded.
    o = await open(withAudits('live'), declared, async () => null);
    radio = await pickAudit(o.rr);
    await TR.act(async () => { radio.props.onChange(); await tick(); });
    await click(o.rr.root.findAll((n) => n.type === 'button' && text(n) === 'Save')[0]);
    await TR.act(async () => { await tick(); await tick(); });
    check(!o.mm.calls.some((c) => /events/.test(c.url)) && /Cancelled: nothing was recorded/.test(text(o.rr.root)), 'cancelling the confirm records nothing');

    // Test mode: the request says dry_run.
    const asked2 = [];
    o = await open(withAudits('test'), declared, async (key, args) => { asked2.push(args); return exec(args); });
    radio = await pickAudit(o.rr);
    await TR.act(async () => { radio.props.onChange(); await tick(); });
    check(/creates nothing/.test(text(o.rr.root)), 'in test mode the dialog says nothing will be created');
    await click(o.rr.root.findAll((n) => n.type === 'button' && text(n) === 'Save')[0]);
    await TR.act(async () => { await tick(); await tick(); });
    check(asked2.length === 1 && asked2[0].dry_run === true, 'in test mode Labs is asked for a dry run');

    // The timeline shows the audit as a link.
    const w = withAudits('live');
    const rv = w.reviews.find((x) => x.id === 1004);
    rv.events.push({ t: Date.now(), type: 'action', team: true, id: 'evA', actor: 'Ann', payload: { action: 'investigate', option: 'image_audit', metrics: ['m_on_time_28d'],
      audit: [{ setup: 42, setup_name: 'KC weight photos', status: 'ok', sessions: [{ id: 501, visits: 25 }] }] } });
    o = await open(w, declared, async () => null);
    const link = o.rr.root.findAll((n) => n.type === 'a' && n.props.href === '/audit/501/bulk/')[0];
    check(!!link && /Open audit/.test(text(link)), 'the timeline links to the audit Labs created');

    // Settings: the metric's setup is chosen from the saved ones; choosing none stops offering it.
    o = await open(w, declared, async () => null);
    await click(o.rr.root.findAll((n) => n.type === 'button' && /^Settings/.test(text(n)))[0]);
    const edits = o.rr.root.findAll((n) => n.type === 'button' && text(n) === 'Edit');
    await click(edits[0]);
    const setupSel = o.rr.root.findAll((n) => n.type === 'select' && n.findAll((x) => x.type === 'option' && x.props.value === '42').length)[0];
    check(!!setupSel && setupSel.props.value === '42' && /Make a new setup in the audit tool/.test(text(o.rr.root)), 'a metric’s setup is chosen in Settings, with a link to make one');
    await change(setupSel, '');
    const prev = o.mm.calls.filter((c) => /settings\/preview/.test(c.url)).length;
    await TR.act(async () => { await new Promise((res) => setTimeout(res, 500)); });
    const pv = o.mm.calls.filter((c) => /settings\/preview/.test(c.url)).pop();
    check(pv && pv.body.settings.metrics.m_on_time_28d.auditSetup === null && pv.body.settings.metrics.m_on_time_28d.options.indexOf('image_audit') < 0 && o.mm.calls.filter((c) => /settings\/preview/.test(c.url)).length > prev,
      'choosing no setup stops offering AI image audit for the metric');
  }

  // ── Chatbot tasks: set up in Settings, sent through the workflow's start_ocs_outreach action ──
  {
    const base = load('world2.json');
    const INV = { id: 'kc_inv', name: 'FLW investigation', kind: 'investigation', bot: 'bot-inv', botName: 'KC investigator', levels: ['flw'] };
    const SURVEY = { id: 'quick', name: 'Quick survey', kind: 'survey', bot: 'bot-survey', botName: 'General survey', levels: ['llo', 'program'], askQuestions: true };
    const withChat = (mode, tasks) => {
      const w = JSON.parse(JSON.stringify(base));
      w.chatbot_kinds = ['investigation', 'survey'];
      w.settings.chatbotTasks = tasks || [INV, SURVEY];
      w.source.mode = mode;
      return w;
    };
    const declared = { name: 'KC Audit Review Portal', config: { actions: [{ key: 'chatbot_task', type: 'start_ocs_outreach', label: 'Chatbot task' }] } };
    async function open(w, def, runAction, review) {
      const mm = mount(w, 'https://labs.example.org/labs/workflow/30017/run/?run_id=30019&opportunity_id=1487&tab=reviews&review=' + (review || 1004));
      let rr;
      await TR.act(async () => {
        rr = TR.create(React.createElement(mm.WorkflowUI, {
          definition: def, instance: { id: 30019, definition_id: 30017, opportunity_id: 1487, state: {} },
          scope: { user: { name: 'Staff One' } }, actions: runAction ? { runAction } : undefined,
        }), { createNodeMock: () => ({ clientWidth: 1100 }) });
      });
      await TR.act(async () => { await tick(); });
      await TR.act(async () => { await tick(); });
      return { mm, rr };
    }
    async function pick(rr, name) {
      const b = (label) => rr.root.findAll((n) => n.type === 'button' && text(n).trim().indexOf(label) === 0);
      await click(b('Record action')[0]);
      const sel = rr.root.findAll((n) => n.type === 'select').filter((x) => /Investigate/.test(text(x)))[0];
      await change(sel, 'investigate');
      return rr.root.findAll((n) => n.type === 'input' && n.props.type === 'radio').find((x) => text(x.parent).indexOf(name) === 0);
    }
    const save = async (rr) => {
      await click(rr.root.findAll((n) => n.type === 'button' && text(n) === 'Save')[0]);
      await TR.act(async () => { await tick(); await tick(); await tick(); });
    };
    const okExec = (args, id) => ({ id: id || 7, status: 'completed', results: Object.fromEntries(args.workers.map((x, i) => [x.key, { status: 'ok', task_id: 700 + i, session_id: 's' + i }])) });

    // Not offered until the workflow declares the chatbot action.
    let o = await open(withChat('live'), { name: 'x', config: {} }, async () => null);
    let radio = await pick(o.rr, 'FLW investigation');
    check(radio && radio.props.disabled && /chatbot action is not switched on/.test(text(o.rr.root)), 'a chatbot task is not offered until the workflow has the start_ocs_outreach action');
    check(!(await pick(o.rr, 'Quick survey')), 'a survey is not offered on an FLW review');

    // FLW investigation: one conversation, a briefing of this FLW's ticked metrics, through Labs' dialog.
    const asked = [];
    o = await open(withChat('live'), declared, async (key, args, opts) => { asked.push([key, args, opts]); return okExec(args); });
    radio = await pick(o.rr, 'FLW investigation');
    check(radio && !radio.props.disabled, 'with the action, the FLW investigation is offered under Investigate');
    await TR.act(async () => { radio.props.onChange(); await tick(); });
    check(/Starts a chatbot investigation with this FLW/.test(text(o.rr.root)) && /KC investigator/.test(text(o.rr.root)), 'the dialog says what the investigation does and names its bot');
    await typeIn(o.rr.root, 'rv-action-note', 'Check how she weighs babies');
    await save(o.rr);
    const a0 = asked[0] || [];
    const w0 = (a0[1] || { workers: [{}] }).workers[0];
    check(asked.length === 1 && a0[0] === 'chatbot_task' && a0[1].bot === 'bot-inv' && a0[1].workers.length === 1 && !a0[2],
      'Save sends one conversation through the chatbot action, with the task’s bot: ' + JSON.stringify(a0[1] && { bot: a0[1].bot, n: a0[1].workers.length }));
    check(/^BRIEFING \(system text — do not show to the worker\)\nProgramme: .+\nWorker: Worker 1\nTopics, most important first:\n1\. .+ \[m_\w+\] — .+, band \w+\n2\. .+ \[m_\w+\] — .+, band \w+\nFollow your conversation steps from the opening\.\nProgramme team's note:\nThis is an investigation from KC audit review #1004/.test(w0.prompt || ''),
      'the bot gets a briefing in the coaching format: this FLW’s metrics, then the facts');
    check(/Staff note: Check how she weighs babies/.test(w0.prompt) && /LLO: /.test(w0.prompt) && JSON.stringify(w0.indicators.slice().sort()) === '["m_on_time_28d","m_visits_28d"]',
      'the briefing carries the staff note and LLO, and the conversation records the metrics');
    if (process.env.BRIEFING_OUT) fs.writeFileSync(process.env.BRIEFING_OUT, w0.prompt || '');
    const ev = o.mm.calls.filter((c) => /events/.test(c.url)).pop();
    check(ev && ev.body.payload.option === 'chat:kc_inv' && ev.body.payload.chatbot.tasks[0].task_id === 700 && ev.body.payload.chatbot.batches[0].sent === 1,
      'the action is recorded with the Labs task it created');
    const again = await pick(o.rr, 'FLW investigation');
    check(again && !again.props.disabled, 'after a save (whose answer lacks chatbot_kinds) the investigation is still offered');
    await click(o.rr.root.findAll((n) => n.type === 'button' && text(n) === 'Cancel')[0]);

    // A survey on an LLO review: the questions are required, and every FLW of the LLO gets one.
    const asked2 = [];
    o = await open(withChat('live'), declared, async (key, args, opts) => { asked2.push([args, opts]); return okExec(args, 8); }, 1003);
    radio = await pick(o.rr, 'Quick survey');
    await TR.act(async () => { radio.props.onChange(); await tick(); });
    check(/Sends a chatbot survey to 3 FLWs of CHARLIE/.test(text(o.rr.root)), 'the survey says how many FLWs of the LLO it goes to');
    await save(o.rr);
    check(asked2.length === 0 && /Type the survey questions/.test(text(o.rr.root)), 'a one-off survey needs its questions');
    const qBox = o.rr.root.findAll((n) => n.type === 'textarea' && /far away/.test(n.props.placeholder || ''))[0];
    await change(qBox, '1. What makes weighing hard?\nHow far are the homes?');
    await save(o.rr);
    const sv = (asked2[0] || [{ workers: [] }])[0];
    const names = sv.workers.map((x) => (/\nWorker: (.*)\n/.exec(x.prompt) || [])[1]);
    check(asked2.length === 1 && sv.workers.length === 3 && sv.bot === 'bot-survey' && new Set(names).size === 3,
      'the survey goes to the LLO’s 3 FLWs in one confirm, each briefing naming its own FLW: ' + names.join(', '));
    check(sv.workers.every((x) => /Ask these questions one at a time and record each answer:\n1\. What makes weighing hard\?\n2\. How far are the homes\?/.test(x.prompt) && !x.indicators),
      'each survey briefing carries the questions, numbered once');
    const ev2 = o.mm.calls.filter((c) => /events/.test(c.url)).pop();
    check(ev2 && ev2.body.payload.chatbot.recipients === 3 && ev2.body.payload.chatbot.batches[0].sent === 3 && ev2.body.payload.chatbot.questions.length === 2,
      'the survey is recorded with how many it reached and the questions');

    // Test mode: Labs' dialog offers only "Send to me", for one conversation.
    const asked3 = [];
    o = await open(withChat('test'), declared, async (key, args, opts) => { asked3.push([args, opts]); return okExec(args); }, 1003);
    radio = await pick(o.rr, 'Quick survey');
    await TR.act(async () => { radio.props.onChange(); await tick(); });
    check(/Test mode:/.test(text(o.rr.root)) && /Send to me/.test(text(o.rr.root)), 'in test mode the dialog says it goes to you only');
    await change(o.rr.root.findAll((n) => n.type === 'textarea' && /far away/.test(n.props.placeholder || ''))[0], 'Q1');
    await save(o.rr);
    check(asked3.length === 1 && asked3[0][0].workers.length === 1 && asked3[0][1] && asked3[0][1].qaOnly === true,
      'in test mode one conversation is sent, through Send to me only');

    // A big group goes out in batches of up to 200, each confirmed; cancelling a later batch keeps what was sent.
    const big = withChat('live');
    const tmpl = big.entityInfo['flw:worker01'];
    for (let i = 0; i < 250; i++) {
      const k = 'flw:bulk' + i;
      big.entityInfo[k] = Object.assign({}, tmpl, { key: k, name: 'Bulk ' + i, username: 'bulk' + i, llo: 'CHARLIE' });
      big.history[k] = { m_on_time_28d: [{ ri: big.latestRi, band: 'green', state: 'green', value: 0.9, n: 10 }] };
    }
    const sizes = [];
    o = await open(big, declared, async (key, args) => { sizes.push(args.workers.length); return sizes.length === 1 ? okExec(args) : null; }, 1003);
    radio = await pick(o.rr, 'Quick survey');
    await TR.act(async () => { radio.props.onChange(); await tick(); });
    check(/in 2 batches of up to 200/.test(text(o.rr.root)), 'a survey to more than 200 FLWs says it goes in batches');
    await change(o.rr.root.findAll((n) => n.type === 'textarea' && /far away/.test(n.props.placeholder || ''))[0], 'Q1');
    await save(o.rr);
    const ev3 = o.mm.calls.filter((c) => /events/.test(c.url)).pop();
    check(JSON.stringify(sizes) === '[200,53]' && ev3 && ev3.body.payload.chatbot.batches.length === 1 && ev3.body.payload.chatbot.cancelledFrom === 2,
      'batches of 200 then 53; cancelling the second keeps the first on record: ' + JSON.stringify(sizes));

    // The timeline: what was sent, with a link to the task.
    const w = withChat('live');
    w.reviews.find((x) => x.id === 1004).events.push({ t: Date.now(), type: 'action', team: true, id: 'evC', actor: 'Ann', payload: { action: 'investigate', option: 'chat:kc_inv', metrics: ['m_on_time_28d'],
      chatbot: { task: 'kc_inv', name: 'FLW investigation', kind: 'investigation', bot: 'bot-inv', botName: 'KC investigator', recipients: 1, batches: [{ execution: 7, sent: 1, failed: 0 }], tasks: [{ task_id: 77 }] } } });
    o = await open(w, declared, async () => null);
    const tl = o.rr.root.findAll((n) => n.type === 'a' && n.props.href === '/tasks/77/edit/')[0];
    check(!!tl && /FLW investigation/.test(text(o.rr.root)) && /Bot “KC investigator”: conversation started/.test(text(o.rr.root)), 'the timeline says the conversation started and links to its task');

    // Settings: add a task with a bot picked from my Open Chat Studio bots.
    o = await open(withChat('live', []), declared, async () => null);
    await click(o.rr.root.findAll((n) => n.type === 'button' && /^Settings/.test(text(n)))[0]);
    await click(o.rr.root.findAll((n) => n.type === 'button' && /^Chatbot tasks/.test(text(n)))[0]);
    check(/No chatbot tasks yet/.test(text(o.rr.root)), 'Settings has a Chatbot tasks section');
    await click(o.rr.root.findAll((n) => n.type === 'button' && text(n) === '+ Add chatbot task')[0]);
    await TR.act(async () => { await tick(); await tick(); });
    check(o.mm.calls.some((c) => /ocs-bots/.test(c.url)), 'adding a task lists my Open Chat Studio bots');
    await change(o.rr.root.findAll((n) => n.type === 'input' && /FLW investigation/.test(n.props.placeholder || ''))[0], 'Deep dive');
    const kindSurvey = o.rr.root.findAll((n) => n.type === 'input' && n.props.name === 'chatkind')[1];
    await TR.act(async () => { kindSurvey.props.onChange(); await tick(); });
    const botSel = o.rr.root.findAll((n) => n.type === 'select' && n.findAll((x) => x.type === 'option' && x.props.value === 'bot-survey').length)[0];
    await change(botSel, 'bot-survey');
    await click(o.rr.root.findAll((n) => n.type === 'button' && text(n) === 'Add')[0]);
    await TR.act(async () => { await new Promise((res) => setTimeout(res, 500)); });
    const pv = o.mm.calls.filter((c) => /settings\/preview/.test(c.url)).pop();
    const t = pv && pv.body.settings.chatbotTasks && pv.body.settings.chatbotTasks[0];
    check(t && t.name === 'Deep dive' && t.kind === 'survey' && t.bot === 'bot-survey' && t.botName === 'General survey' &&
      JSON.stringify(t.levels) === '["llo","opportunity","program"]' && t.askQuestions === true && /^deep_dive_/.test(t.id),
      'the new task goes into the settings draft: ' + JSON.stringify(t));
  }

  // ── Escalate: to the entity's parent, with the record of it attached ──
  {
    const withEsc = () => {
      const w = load('world2.json');
      w.CFG.levelActions.flw = w.CFG.levelActions.flw.concat(['escalate']);
      w.CFG.levelActions.llo = w.CFG.levelActions.llo.concat(['escalate']);
      return w;
    };
    async function open(w, review) {
      const mm = mount(w, 'https://labs.example.org/labs/workflow/30017/run/?run_id=30019&opportunity_id=1487&tab=reviews&review=' + review);
      const rr = await render(mm);
      return { mm, rr };
    }
    const b = (rr, label) => rr.root.findAll((n) => n.type === 'button' && text(n).trim().indexOf(label) === 0);
    async function pickEscalate(rr) {
      await click(b(rr, 'Record action')[0]);
      const sel = rr.root.findAll((n) => n.type === 'select').filter((x) => /Investigate/.test(text(x)))[0];
      check(sel && sel.findAll((n) => n.type === 'option' && n.props.value === 'escalate').length === 1, 'Escalate is offered in the Record action dialog');
      await change(sel, 'escalate');
    }

    let o = await open(withEsc(), 1004);
    await pickEscalate(o.rr);
    const dlg = text(o.rr.root);
    check(/Records that this FLW was escalated to their LLO, BRAVO\./.test(dlg) && /also shows on BRAVO’s open review/.test(dlg),
      'the dialog names the parent it goes to, and that it shows on its open review');
    check(/Record of the escalation/.test(dlg) && /up to 4 MB each/.test(dlg) && /About which metrics\?/.test(dlg), 'it asks for the record (a file) and which metrics');
    const fileIn = o.rr.root.findAll((n) => n.type === 'input' && n.props.type === 'file')[0];
    const letter = new File(['%PDF-1.4 letter'], 'escalation letter.pdf', { type: 'application/pdf' });
    const huge = { name: 'huge.pdf', size: 5 * 1024 * 1024 };
    await TR.act(async () => { fileIn.props.onChange({ target: { files: [letter, huge], value: 'x' } }); await tick(); });
    check(/escalation letter\.pdf/.test(text(o.rr.root)) && !/huge\.pdf ·/.test(text(o.rr.root)) && /huge\.pdf: over 4 MB/.test(text(o.rr.root)),
      'a picked file is listed; one over 4 MB is turned away with a reason');
    await change(o.rr.root.findAll((n) => n.type === 'input' && n.props.type === 'date')[0], '2026-11-26');
    await change(o.rr.root.findAll((n) => n.type === 'input' && /LLO programme lead/.test(n.props.placeholder || ''))[0], 'Grace, BRAVO lead');
    await typeIn(o.rr.root, 'rv-action-note', 'No improvement after two calls');
    await click(o.rr.root.findAll((n) => n.type === 'button' && text(n) === 'Save')[0]);
    await TR.act(async () => { await tick(); await tick(); await tick(); });
    const up = o.mm.calls.filter((c) => c.upload);
    const ev = o.mm.calls.filter((c) => /events/.test(c.url)).pop();
    check(up.length === 1 && up[0].upload.name === 'escalation letter.pdf' && /\/files\/\?opportunity_id=1487&name=/.test(up[0].url) && up[0].upload.type === 'application/octet-stream',
      'the document is uploaded first, as the request body');
    check(ev && ev.body.payload.action === 'escalate' && JSON.stringify(ev.body.payload.attachments) === '[' + 51 + ']' &&
      ev.body.payload.fields.date === '2026-11-26' && ev.body.payload.fields.escalated_to === 'Grace, BRAVO lead' && ev.body.payload.note === 'No improvement after two calls',
      'then the action is saved naming it: ' + JSON.stringify(ev && ev.body.payload));
    check(o.mm.calls.indexOf(up[0]) < o.mm.calls.indexOf(ev), 'upload before the action');

    // The timeline: where it went, on the FLW's review; where it came from, on the LLO's.
    const w = withEsc();
    const att = { id: 51, name: 'escalation letter.pdf', size: 2048, type: 'application/pdf' };
    const t0 = Date.parse('2026-11-26T10:00:00Z');
    const pl = { action: 'escalate', option: null, metrics: [], note: 'No improvement', fields: { date: '2026-11-26', escalated_to: 'Grace', doc: '' },
      attachments: [att], escalation: { to: 'llo:BRAVO', to_name: 'BRAVO', to_type: 'llo', review: 1013 }, type: 'action', by: 'Staff One', at: t0 };
    w.reviews.find((x) => x.id === 1004).events.push({ id: 'esc1', t: t0, type: 'action', actor: 'Staff One', team: true, payload: pl });
    w.reviews.find((x) => x.id === 1013).events.push({ id: 'esc1:in', t: t0, type: 'escalated_in', actor: 'Staff One', team: true,
      payload: { type: 'escalated_in', from_review: 1004, from: 'flw:worker01', from_name: 'Worker 1', from_type: 'flw', metrics: [], note: 'No improvement',
        fields: pl.fields, attachments: [att], by: 'Staff One', at: t0 } });
    o = await open(w, 1004);
    check(/Escalate to LLO BRAVO \(review #1013\)/.test(text(o.rr.root)) && /escalation letter\.pdf · 2 KB/.test(text(o.rr.root)),
      'the FLW review’s timeline says where it went and lists the document');
    let createdA = null;
    const realCreate = global.document;
    global.document = { createElement: () => (createdA = { click() { this.clicked = true; }, remove() {} }), body: { appendChild() {} } };
    global.URL.createObjectURL = () => 'blob:x'; global.URL.revokeObjectURL = () => {};
    await click(o.rr.root.findAll((n) => n.type === 'button' && /Download escalation letter/.test(n.props.title || ''))[0]);
    await TR.act(async () => { await tick(); await tick(); });
    check(o.mm.calls.some((c) => /\/files\/51\/\?opportunity_id=1487$/.test(c.url)) && createdA && createdA.clicked && createdA.download === 'escalation letter.pdf',
      'selecting the document downloads it from Labs');
    global.document = realCreate;
    o = await open(w, 1013);
    check(/Escalated here from FLW Worker 1 \(review #1004\)/.test(text(o.rr.root)) && /escalation letter\.pdf/.test(text(o.rr.root)),
      'the LLO review’s timeline shows the escalation from the FLW, with the document');
    check(!o.rr.root.findAll((n) => n.type === 'button' && /^Pin/.test(n.props['aria-label'] || '') && text(n.parent).indexOf('Escalated here') >= 0).length,
      'an incoming escalation cannot be pinned (it is not this review’s own item)');

    // No Escalate where there is nothing above, and Settings never offers it for the program.
    const wp = withEsc();
    wp.CFG.levelActions.program = wp.CFG.levelActions.program.concat(['escalate']);
    const prog = wp.reviews.find((x) => x.type === 'program' && x.status === 'open');
    if (prog) {
      o = await open(wp, prog.id);
      await click(b(o.rr, 'Record action')[0]);
      check(!o.rr.root.findAll((n) => n.type === 'option' && n.props.value === 'escalate').length, 'a program review offers no Escalate');
    }
    o = await open(withEsc(), 1004);
    const mm2 = mount(withEsc(), 'https://labs.example.org/labs/workflow/30017/run/?run_id=30019&opportunity_id=1487&tab=settings');
    const rs = await render(mm2);
    await click(rs.root.findAll((n) => n.type === 'button' && text(n).trim().indexOf('Actions') === 0)[0]);
    const rowsOf = (lv) => rs.root.findAll((n) => n.type === 'div' && n.props.style && /150px/.test(n.props.style.gridTemplateColumns || '') && text(n).indexOf(lv) === 0)[0];
    check(rowsOf('FLW') && /Escalate/.test(text(rowsOf('FLW'))) && rowsOf('Program') && !/Escalate/.test(text(rowsOf('Program'))),
      'Settings offers Escalate for FLWs, never for the program');
  }

  // ── Figures with no colour thresholds, shown as supporting detail ──
  {
    const w = load('world2.json');
    w.D.metrics.c_on_time_28d.kind = 'count';
    const fig = { role: 'detail', parent: 'm_on_time_28d', levels: ['program', 'llo', 'opportunity', 'flw'], initiateOn: [], persistence: 1, pool: 'sum', figureOnly: true, autoAdded: false, confirmed: true };
    w.CFG.metrics.c_on_time_28d = fig;
    w.CFG.metrics.c_visits_28d = Object.assign({}, fig, { role: 'off', parent: null });
    w.history['flw:worker01'].c_on_time_28d = w.history['flw:worker01'].m_on_time_28d.map((h) => ({ ri: h.ri, band: 'unbanded', state: 'na', value: 17, n: 24, change: 'na' }));
    const mm = mount(w, 'https://labs.example.org/labs/workflow/30017/run/?run_id=30019&opportunity_id=1487&tab=reviews&review=1004');
    const rr = await render(mm);
    const figRow = rr.root.findAll((n) => n.type === 'tr' && /↳/.test(text(n)) && /figure only/.test(text(n)))[0];
    const cells = figRow ? figRow.findAll((n) => n.type === 'div' && n.props.title !== undefined) : [];
    // A week before the figure's first run shows · (not in that run); every other week shows exactly 17.
    check(cells.filter((c) => text(c).trim() === '17').length >= 3 && cells.every((c) => ['17', '·'].indexOf(text(c).trim()) >= 0), 'a figure with no thresholds shows its value in every week under its metric (' + cells.map((c) => text(c).trim()).join(',') + ')');
    const ms = mount(w, 'https://labs.example.org/labs/workflow/30017/run/?run_id=30019&opportunity_id=1487&tab=settings');
    const rs = await render(ms);
    check(/Figures without colour thresholds/.test(text(rs.root)), 'Settings lists the figures with no colour thresholds');
    const chip = rs.root.findAll((n) => n.type === 'button' && text(n).trim() !== 'Edit' && n.props.title === 'Edit ' + text(n).trim())[0];
    if (chip) {
      await click(chip);
      const d1 = rs.root.findAll((n) => n.type === 'aside')[0];
      check(!!d1 && /Shown under/.test(text(d1)), 'a figure shown under a metric opens its own drawer from the chip');
      await click(rs.root.findAll((n) => n.type === 'button' && text(n).trim() === 'Done')[0]);
    } else {
      check(false, 'the supporting detail chip opens the figure (found no chip)');
    }
    const figList = rs.root.findAll((n) => n.type === 'details' && /Figures without colour thresholds/.test(text(n)))[0];
    const editBtns = figList ? figList.findAll((n) => n.type === 'button' && text(n).trim() === 'Edit') : [];
    if (editBtns.length) {
      await click(editBtns[0]);
      const dlg = rs.root.findAll((n) => n.type === 'aside')[0];
      check(dlg && !/Under review/.test(text(dlg).split('Thresholds')[0].replace(/This metric has no colour/, '')) && /cannot open reviews/.test(text(dlg)), 'a figure cannot be put under review');
    } else {
      check(false, 'Settings offers Edit on a figure (found none)');
    }
  }

  // ── A portal owned by a program (moved from opportunity 1487 to program 46) reads its API there ──
  {
    const w = load('world2.json');
    const mm = mount(w, 'https://labs.example.org/labs/workflow/30900/run/?run_id=30901&program_id=46&tab=reviews');
    const rr = await render(mm, {
      definition: { id: 30900, name: 'KC Audit reviews', program_id: 46, config: { audit_source_opportunity_id: 1487, audit_source_program_id: 46 } },
      instance: { id: 30901, definition_id: 30900, program_id: 46, state: {} },
    });
    const worldCall = mm.calls.find((c) => /\/world\//.test(c.url));
    check(!!worldCall && /^\/labs\/audit-reviews\/api\/30900\/world\/\?program_id=46$/.test(worldCall.url), 'a program-owned portal asks its API in its program: ' + (worldCall && worldCall.url));
    check(!mm.calls.some((c) => /audit-reviews/.test(c.url) && /opportunity_id=/.test(c.url)), 'and never names an opportunity');
    check(/Reviews/.test(text(rr.root)), 'and the page draws');
  }

  // ── KC Pulse in its program (30534, program 46): links and definitions name the program ──
  {
    const w = load('world2.json');
    w.source.source_workflow_id = 30534;
    const mm = mount(w, 'https://labs.example.org/labs/workflow/30017/run/?run_id=30019&opportunity_id=1487&tab=reviews&review=1004');
    let rr;
    await TR.act(async () => {
      rr = TR.create(React.createElement(mm.WorkflowUI, {
        definition: { name: 'KC Audit reviews', config: { audit_source_workflow_id: 30534, audit_source_program_id: 46 } },
        instance: { id: 30019, definition_id: 30017, opportunity_id: 1487, state: {} }, scope: { user: { name: 'Staff One' } },
      }), { createNodeMock: () => ({ clientWidth: 1100 }) });
    });
    await TR.act(async () => { await tick(); });
    await TR.act(async () => { await tick(); });
    const kc = rr.root.findAll((n) => n.type === 'a' && /\/labs\/workflow\/30534\/run\//.test(n.props.href || ''))[0];
    check(kc && /&program_id=46$/.test(kc.props.href) && !/opportunity_id/.test(kc.props.href), 'the KC Pulse run link opens 30534 in program 46: ' + (kc && kc.props.href));
    const w3k = load('world3.json');
    w3k.source.source_workflow_id = 30534;
    const mt = mount(w3k, 'https://labs.example.org/labs/workflow/30017/run/?run_id=30019&opportunity_id=1487&tab=triage');
    await TR.act(async () => {
      TR.create(React.createElement(mt.WorkflowUI, {
        definition: { name: 'KC Audit reviews', config: { audit_source_workflow_id: 30534, audit_source_program_id: 46 } },
        instance: { id: 30019, definition_id: 30017, opportunity_id: 1487, state: {} }, scope: { user: { name: 'Staff One' } },
      }), { createNodeMock: () => ({ clientWidth: 1100 }) });
    });
    await TR.act(async () => { await tick(); });
    await TR.act(async () => { await tick(); });
    const defs = mt.calls.filter((c) => /definitions\//.test(c.url));
    check(defs.length && defs.every((c) => /^\/labs\/audit-reviews\/api\/30017\/definitions\/\?opportunity_id=1487&/.test(c.url) && !/program_id/.test(c.url)),
      'metric definitions are read through the portal, which finds KC Pulse in its program (the page never names program 46): ' + (defs[0] && defs[0].url));
    const api = mm.calls.filter((c) => /audit-reviews/.test(c.url));
    check(api.length && api.every((c) => /opportunity_id=1487/.test(c.url)), 'the reviews themselves are still read in the audit workflow’s opportunity');
  }

  // ── Formatting in comments and notes; one icon size on the timeline ──
  {
    const w = load('world2.json');
    const rv = w.reviews.find((x) => x.id === 1004);
    const t0 = Date.parse('2026-11-27T10:00:00Z');
    rv.events.push({ id: 'fmt1', t: t0, type: 'comment', actor: 'Staff One', team: true,
      payload: { type: 'comment', text: 'Spoke to **the lead** about *weights*, `m_on_time`, ~~old plan~~.\n- call Monday\n- check scales\n1. first\n2. second\nSee https://example.org/plan', by: 'Staff One', at: t0 } });
    const mm = mount(w, 'https://labs.example.org/labs/workflow/30017/run/?run_id=30019&opportunity_id=1487&tab=reviews&review=1004');
    const rr = await render(mm);
    const li = rr.root.findAll((n) => n.type === 'li' && /Spoke to/.test(text(n)))[0];
    const has = (type, t) => li && li.findAll((n) => n.type === type && text(n) === t).length > 0;
    check(has('strong', 'the lead') && has('em', 'weights') && has('code', 'm_on_time') && has('s', 'old plan'), 'a comment shows bold, italic, code and struck text');
    check(li && li.findAll((n) => n.type === 'ul').some((u) => u.findAll((x) => x.type === 'li').length === 2) && li.findAll((n) => n.type === 'ol').some((o) => /first/.test(text(o)) && /second/.test(text(o))),
      'lines starting "- " and "1. " become a bulleted and a numbered list');
    check(li && !/\*\*|~~/.test(text(li)) && /Weekly plan|example\.org/.test(text(li)), 'no formatting marks are left showing, and the link still becomes a card');
    const sizes = rr.root.findAll((n) => n.type === 'li' && n.props.style && /34px/.test(n.props.style.gridTemplateColumns || ''))
      .map((r) => { const ic = r.children[0].findAll((n) => (n.type === 'span' || n.type === 'i') && n.props.style && n.props.style.width)[0]; return ic && ic.props.style.width + 'x' + ic.props.style.height; });
    check(sizes.length > 3 && sizes.every((x) => x === '24x24'), 'every timeline icon is the same size (24px): ' + Array.from(new Set(sizes)).join(', '));
    const tb = rr.root.findAll((n) => n.props && n.props.role === 'toolbar' && n.props['aria-label'] === 'Formatting')[0];
    const labels = tb ? tb.findAll((n) => n.type === 'button').map((b) => b.props['aria-label']) : [];
    check(JSON.stringify(labels) === JSON.stringify(['Bold', 'Italic', 'Strikethrough', 'Code', 'Link', 'Bulleted list', 'Numbered list', 'Quote']),
      'the comment editor has a formatting toolbar: ' + labels.join(', '));
    check(tb.findAll((n) => n.type === 'button').every((b) => /\((Ctrl\+|⌘)/.test(b.props.title)), 'each button names its shortcut');
    const box = rr.root.findAll((n) => n.props && n.props.role === 'textbox' && n.props.id === 'rv-comment')[0];
    check(box && box.props.contentEditable === true && box.props['aria-multiline'] === 'true', 'the comment box is an editable formatted-text box');
    await typeIn(rr.root, 'rv-comment', '**Urgent**: see scales\n- call Monday');
    const n0 = mm.calls.filter((c) => /events/.test(c.url)).length;
    await click(rr.root.findAll((n) => n.type === 'button' && text(n) === 'Save comment')[0]);
    await TR.act(async () => { await tick(); await tick(); });
    const sent = mm.calls.filter((c) => /events/.test(c.url)).slice(n0)[0];
    check(sent && sent.body.type === 'comment' && sent.body.payload.text === '**Urgent**: see scales\n- call Monday', 'Save comment sends the Markdown the editor wrote');
  }

  // ── Owners from the Reviews list: a row's dropdown, and several rows at once ──
  {
    const w = load('world2.json');
    w.owner_candidates = [{ id: 7, name: 'Ann Owner' }, { id: 8, name: 'Ben Lead' }];
    w.me = { id: 7, name: 'Ann Owner' };
    const openIds = w.reviews.filter((x) => x.status === 'open').map((x) => x.id);
    w.reviews.find((x) => x.id === openIds[1]).owner = { user_id: 8, name: 'Ben Lead' };
    const mm = mount(w, 'https://labs.example.org/labs/workflow/30017/run/?run_id=30019&opportunity_id=1487&tab=reviews');
    const rr = await render(mm);
    const rowSel = (id) => rr.root.findAll((n) => n.type === 'select' && new RegExp('^Owner of #' + id + ' ').test(n.props['aria-label'] || ''))[0];
    const first = rowSel(openIds[0]);
    check(first && first.props.value === '' && /Unassigned/.test(text(first)) && /Ann Owner \(me\)/.test(text(first)) && /Ben Lead/.test(text(first)),
      'each row has an owner dropdown: Unassigned, me, then the others');
    const before = mm.getLoc();
    await change(first, '8');
    await TR.act(async () => { await tick(); await tick(); });
    let ev = mm.calls.filter((c) => /events/.test(c.url));
    check(ev.length === 1 && ev[0].body.type === 'owner' && ev[0].body.payload.user_id === 8 && /^flw:|^llo:|^program|^opp:/.test(ev[0].body.review_key),
      'changing it saves an owner change for that review: ' + JSON.stringify(ev[0] && ev[0].body.payload));
    check(!/review=/.test(mm.getLoc()) && mm.getLoc() === before, 'and stays on the list (the row does not open)');
    const ownerTd = first.parent;
    let opened = false;
    const tr = ownerTd.parent;
    check(typeof ownerTd.props.onClick === 'function' && typeof tr.props.onClick === 'function', 'the owner cell stops the click reaching the row');

    // Bulk: tick two rows, choose an owner, apply.
    const box = (id) => rr.root.findAll((n) => n.type === 'input' && n.props.type === 'checkbox' && new RegExp('^Select #' + id + ' ').test(n.props['aria-label'] || ''))[0];
    check(!rr.root.findAll((n) => n.props && n.props.role === 'region' && /selected reviews/.test(n.props['aria-label'] || '')).length, 'no bulk bar until a row is ticked');
    await TR.act(async () => { box(openIds[0]).props.onChange(); await tick(); });
    await TR.act(async () => { box(openIds[1]).props.onChange(); await tick(); });
    const bar = () => rr.root.findAll((n) => n.props && n.props.role === 'region' && /selected reviews/.test(n.props['aria-label'] || ''))[0];
    check(bar() && /2 selected/.test(text(bar())), 'ticking two rows shows "2 selected" with an owner choice');
    await change(bar().findAll((n) => n.type === 'select')[0], '8');
    const n0 = mm.calls.filter((c) => /events/.test(c.url)).length;
    await click(bar().findAll((n) => n.type === 'button' && /^Apply to 2/.test(text(n)))[0]);
    await TR.act(async () => { await tick(); await tick(); await tick(); });
    ev = mm.calls.filter((c) => /events/.test(c.url)).slice(n0);
    // The stand-in server does not record owners, so both rows still read as before; the second already had Ben.
    check(ev.length === 1 && ev[0].body.payload.user_id === 8, 'Apply records one owner change per review that needs it, skipping one that already has that owner (' + ev.length + ' sent)');
    check(!bar(), 'after saving, the selection clears');
    await TR.act(async () => { rr.root.findAll((n) => n.type === 'input' && n.props['data-select-all-reviews'])[0].props.onChange(); await tick(); });
    const shownRows = rr.root.findAll((n) => n.type === 'input' && n.props.type === 'checkbox' && /^Select #/.test(n.props['aria-label'] || ''));
    check(shownRows.length > 2 && shownRows.every((b) => b.props.checked) && new RegExp(shownRows.length + ' selected').test(text(bar())), 'the header box selects every listed review (' + shownRows.length + ')');
    await click(bar().findAll((n) => n.type === 'button' && /Clear selection/.test(text(n)))[0]);
    check(!bar(), 'Clear selection empties it');
  }

  // ── LLO call notes ──
  {
    const w = load('world2.json');
    const flw = w.reviews.filter((x) => x.status === 'open' && x.type === 'flw')[0];
    const llo = w.entityInfo[flw.ent].parent;
    const lloName = w.entityInfo[llo].name;
    const mc = mount(w, 'https://labs.example.org/labs/workflow/30017/run/?run_id=30019&opportunity_id=1487&tab=reviews&review=' + flw.id);
    const rc = await render(mc);
    const dlg = () => rc.root.findAll((n) => n.props && n.props.role === 'dialog')[0];
    const inDlg = (label) => buttons(rc, label).filter((b) => dlg() && dlg().findAll((n) => n === b).length)[0];
    check(buttons(rc, 'LLO calls').length === 1, 'there is an LLO calls tab');
    const mBtns = rc.root.findAll((n) => n.type === 'button' && n.props['aria-label'] === 'Add this metric to LLO call notes');
    check(mBtns.length >= flw.metrics.length, 'each metric row on a review can be added to call notes (' + mBtns.length + ')');
    await click(mBtns[0]);
    check(dlg() && /Add to LLO call notes/.test(text(dlg())) && text(dlg()).indexOf(lloName) >= 0, 'the dialog names the FLW’s own LLO');
    const pointBox = dlg().findAll((n) => n.type === 'textarea')[0];
    check(pointBox && /\(.+\), week to /.test(pointBox.props.value), 'and suggests the point from the metric’s figure: ' + JSON.stringify(pointBox && pointBox.props.value));
    await click(inDlg('Add to call'));
    await TR.act(async () => { await tick(); });
    const posts = mc.calls.filter((c) => /\/calls\//.test(c.url) && c.method === 'POST');
    check(posts.length === 2 && posts[0].body.op === 'save' && posts[0].body.llo === llo, 'with no planned call, it makes one with that LLO');
    check(posts[1] && posts[1].body.op === 'add_item' && posts[1].body.item.kind === 'metric' && posts[1].body.item.review === flw.id && posts[1].body.item.run_id,
      'then adds the metric from this review, for the latest run');
    check(!dlg(), 'and the dialog closes');

    // A team comment can go to a call too.
    const withComment = w.reviews.filter((x) => x.events.some((e) => e.team && e.type === 'comment'))[0];
    if (withComment) {
      // Comments the server saved always carry an id (this fixture's predates them).
      withComment.events.forEach((e, i) => { if (e.team && e.type === 'comment' && !e.id) e.id = 'cmt' + i; });
      const mc2 = mount(w, 'https://labs.example.org/labs/workflow/30017/run/?run_id=30019&opportunity_id=1487&tab=reviews&review=' + withComment.id);
      const rc2 = await render(mc2);
      const cBtns = rc2.root.findAll((n) => n.type === 'button' && n.props['aria-label'] === 'Add to LLO call notes');
      check(cBtns.length >= 1, 'a team comment has an Add to LLO call notes button');
    }

    // The LLO calls tab: the call, its point, discussed, held.
    await click(buttons(rc, 'LLO calls')[0]);
    check(/tab=calls/.test(mc.getLoc()), 'the tab is in the address');
    const row = rc.root.findAll((n) => n.type === 'tr' && typeof n.props.onClick === 'function')[0];
    check(row && text(row).indexOf(lloName) >= 0, 'the planned call is listed');
    await click(row);
    check(/call=\d+/.test(mc.getLoc()) && /Points to raise · 1/.test(text(rc.root)), 'opening it shows its one point, and the address names the call');
    await click(rc.root.findAll((n) => n.type === 'button' && text(n) === 'Discussed')[0]);
    const upd = mc.calls.filter((c) => c.body && c.body.op === 'update_item').pop();
    check(upd && upd.body.item.status === 'discussed', 'marking a point discussed saves it');
    await click(buttons(rc, 'Mark call held')[0]);
    check(dlg() && /Share feedback · Call with LLO/.test(text(dlg())) && text(dlg()).indexOf('#' + flw.id) >= 0, 'holding it says which reviews get Call with LLO');
    await change(dlg().findAll((n) => n.type === 'input' && n.props.type === 'date')[0], '2026-12-03');
    await click(inDlg('Mark held'));
    const held = mc.calls.filter((c) => c.body && c.body.op === 'held').pop();
    check(held && held.body.call_date === '2026-12-03', 'Mark held sends the call date');
    check(/Recorded on/.test(text(rc.root)), 'the held call shows where each discussed point was recorded');
    mc.back();
    await TR.act(async () => { await tick(); });
    check(/LLO calls/.test(text(rc.root)) && !/Points to raise/.test(text(rc.root)), 'Back returns to the list of calls');
  }

  // ── A whole review as one call point; what went to a call shows on the review's timeline ──
  {
    const w = load('world2.json');
    const flw = w.reviews.filter((x) => x.status === 'open' && x.type === 'flw')[0];
    const mw = mount(w, 'https://labs.example.org/labs/workflow/30017/run/?run_id=30019&opportunity_id=1487&tab=reviews&review=' + flw.id);
    const rw = await render(mw);
    const dlg = () => rw.root.findAll((n) => n.props && n.props.role === 'dialog')[0];
    const inDlg = (label) => buttons(rw, label).filter((b) => dlg() && dlg().findAll((n) => n === b).length)[0];
    const whole = rw.root.findAll((n) => n.type === 'button' && /Add to call notes/.test(text(n)) && /whole review/.test(n.props.title || ''))[0];
    check(!!whole, 'a review has an “Add to call notes” button for the whole review');
    await click(whole);
    const box = dlg() && dlg().findAll((n) => n.type === 'textarea')[0];
    check(box && /^All metrics under review, week to .+: .+\./.test(box.props.value) && flw.metrics.every((m) => box.props.value.indexOf('(') > 0),
      'the suggested point sums up every metric under review: ' + JSON.stringify(box && box.props.value));
    await click(inDlg('Add to call'));
    await TR.act(async () => { await tick(); });
    const add = mw.calls.filter((c) => c.body && c.body.op === 'add_item').pop();
    check(add && add.body.item.kind === 'review' && add.body.item.review === flw.id && add.body.item.run_id, 'it is added as one “review” point for the latest run');
    check(/Call notes/.test(text(rw.root)) && /The whole review was added to Call #1/.test(text(rw.root)), 'the review’s timeline shows it went to the call');
    const callLink = rw.root.findAll((n) => n.type === 'button' && /^Call #1/.test(text(n)))[0];
    await click(callLink);
    check(/tab=calls/.test(mw.getLoc()) && /Whole review/.test(text(rw.root)) && /On time: 52/.test(text(rw.root)), 'the timeline entry opens the call, which lists the review’s metrics');

    // Gemini notes: the link, the import, the drafts.
    const urlIn = rw.root.findAll((n) => n.type === 'input' && n.props.type === 'url')[0];
    check(!!urlIn && /paste the link to the notes Doc/i.test(text(rw.root)), 'the call asks for its Gemini notes link');
    await change(urlIn, 'https://docs.google.com/document/d/1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789/edit');
    await click(buttons(rw, 'Save').filter((b) => !dlg())[0]);
    const saved = mw.calls.filter((c) => c.body && c.body.op === 'save').pop();
    check(saved && /docs\.google\.com\/document/.test(saved.body.notes_doc_url), 'saving keeps the link');
    check(/reader@labs\.iam\.gserviceaccount\.com/.test(text(rw.root)), 'it says which address to share the Doc with');
    await click(buttons(rw, 'Import from Gemini notes')[0]);
    check(mw.calls.some((c) => c.body && c.body.op === 'import_notes'), 'Import asks the server to read the notes');
    check(/From the Gemini notes · Discussed/.test(text(rw.root)) && /She was on leave; back Monday\./.test(text(rw.root)), 'each point shows its draft');
    check(/Weighing scales stock/.test(text(rw.root)), 'and topics not on the agenda are listed');
    await click(buttons(rw, 'Use this')[0]);
    const used = mw.calls.filter((c) => c.body && c.body.op === 'update_item').pop();
    check(used && used.body.item.status === 'discussed' && used.body.item.outcome === 'She was on leave; back Monday.', 'Use this saves the draft’s status and what was said');
    check(!/From the Gemini notes · Discussed/.test(text(rw.root)), 'and the draft goes away');
    await click(buttons(rw, 'Add as point')[0]);
    const added = mw.calls.filter((c) => c.body && c.body.op === 'add_item').pop();
    check(added && added.body.item.kind === 'point' && added.body.item.point === 'Weighing scales stock', 'a topic not on the agenda can be added as a point');
  }

  // ── What the agent panel is told: the open review and who it is about ──
  {
    const w = load('world2.json');
    const flw = w.reviews.filter((x) => x.type === 'flw')[0];
    const info = w.entityInfo[flw.ent];
    const shared = [];
    const ms = mount(w, 'https://labs.example.org/labs/workflow/30017/run/?run_id=30019&opportunity_id=1487&tab=reviews&review=' + flw.id);
    await render(ms, { view: { shareSelection: (s) => shared.push(s) } });
    const last = shared[shared.length - 1] || { drilled: {} };
    const key = String(info.opps[0]) + '::' + info.username;
    check(last.drilled.review_id === flw.id && last.drilled.review_level === 'flw', 'the open review is shared with the agent: ' + JSON.stringify(last.drilled));
    check(last.drilled.worker_key === key && last.visible_ids[0] === key, 'with its worker key ' + key);
    const mn = mount(w, 'https://labs.example.org/labs/workflow/30017/run/?run_id=30019&opportunity_id=1487&tab=reviews');
    const none = [];
    await render(mn, { view: { shareSelection: (s) => none.push(s) } });
    check(none.length && none[none.length - 1].drilled.review_id === null, 'with no review open, none is shared');
  }

  console.log(failures ? failures + ' FAILED' : 'V8 SMOKE OK');
  process.exit(failures ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
