function WorkflowUI({ definition, instance, scope, actions, view }) {
  // ══ Audit reviews ═══════════════════════════════════════════════════════════
  // Follow-up tickets for the program, LLOs and FLWs that KC Pulse shows as yellow or red.
  // The rules run on the server (connect_labs/audit_reviews); this page shows what
  // /labs/audit-reviews/api/<this workflow>/world/ answers and posts decisions, actions,
  // comments and settings back. Built from src/*.jsx by build.py; edit those, not render.jsx.
  var cfgDef = (definition && definition.config) || {};
  var WF_ID = (definition && (definition.id || definition.definition_id)) || (instance && instance.definition_id);
  // The workflow's own scope: an opportunity, or a program (the portal moved to program 46).
  var OWN_PROGRAM = (instance && instance.program_id) || (definition && definition.program_id) || null;
  var SCOPE_OPP = (instance && instance.opportunity_id) || (definition && definition.opportunity_id) ||
    (OWN_PROGRAM ? null : cfgDef.audit_source_opportunity_id);
  // A worker key names an opportunity; a program-owned portal falls back to the configured one.
  var WORKER_OPP = SCOPE_OPP || cfgDef.audit_source_opportunity_id;
  var API = '/labs/audit-reviews/api/' + WF_ID + '/';
  var QS = SCOPE_OPP ? '?opportunity_id=' + SCOPE_OPP : '?program_id=' + OWN_PROGRAM;
  var R = (typeof window !== 'undefined' && window.LabsReport) || null;

  // ── Look: Labs' own brand tokens (tailwind/tailwind.css), set inline so they always render ──
  var C = {
    deep: '#16006d', indigo: '#3843d0', cornflower: '#5d70d2', sky: '#8ea1ff',
    page: '#f5f5f4', line: '#e5e7eb', lineSoft: '#f3f4f6', th: '#f9fafb', fg: '#111827', text: '#374151', muted: '#4b5563', hint: '#9ca3af',
    infoBg: '#eef0ff', infoText: '#3a42c7', warnBg: '#fff7ed', warnBorder: '#fed7aa', warnText: '#7c2d12', concern: '#e87ba4',
  };
  var CARD = { background: '#fff', borderRadius: 8, boxShadow: '0 1px 2px rgba(0,0,0,.05)' };
  var H1 = { color: C.deep, fontSize: 20, fontWeight: 500, margin: 0 };
  var H2 = { color: C.deep, fontSize: 18, fontWeight: 500, margin: 0 };
  var H3 = { color: C.fg, fontSize: 14, fontWeight: 500, margin: 0 };
  // State colours: chips (st-*) and the strong/pale fills of the grids (c-*), as in the prototype.
  var ST = {
    green: { bg: '#bbf7d0', fg: '#166534' }, yellow: { bg: '#fef08a', fg: '#854d0e' }, red: { bg: '#fecaca', fg: '#991b1b' },
    data_gap: { bg: '#ddd6fe', fg: '#5b21b6' }, too_few: { bg: '#f3f4f6', fg: '#4b5563' }, na: { bg: '#fff', fg: '#9ca3af', ring: true },
  };
  var FILL = {
    green: { bg: '#86efac', fg: '#14532d' }, yellow: { bg: '#fde047', fg: '#713f12' }, red: { bg: '#fca5a5', fg: '#7f1d1d' },
    data_gap: { bg: '#c4b5fd', fg: '#3b0764' }, too_few: { bg: '#e5e7eb', fg: '#374151' }, na: { bg: '#f9fafb', fg: '#9ca3af' },
  };
  var PALE = {
    green: { bg: '#ecfdf3', fg: '#3f7a57' }, yellow: { bg: '#fefbe8', fg: '#8a6a1f' }, red: { bg: '#fef1f1', fg: '#a14d4d' },
    data_gap: { bg: '#f5f2fe', fg: '#6d5a9c' }, too_few: { bg: '#f9fafb', fg: '#9ca3af' }, na: { bg: '#fff', fg: '#d1d5db' },
  };

  // ── Words ────────────────────────────────────────────────────────────────────
  var LEVELS = ['program', 'llo', 'opportunity', 'flw'];
  var LEVEL_LABEL = { program: 'Program', llo: 'LLO', opportunity: 'Opportunity', flw: 'FLW' };
  var STATE_LABEL = { green: 'Green', yellow: 'Yellow', red: 'Red', data_gap: 'Data gap', too_few: 'Too few cases', na: 'n/a' };
  var STATE_HELP = {
    too_few: 'Too few cases: there is data, but fewer cases than the metric’s minimum (usually 10), so no colour is given. Neutral: it never opens or worsens a review, but it breaks a run of weeks.',
    data_gap: 'Data gap: data that should be there is missing. KC Pulse marked it unrecorded, or it had data in earlier runs and now has none. Counts as negative and can open a review.',
    na: 'Not applicable: this metric does not apply here, or there has never been data for it.',
  };
  var CHANGE_LABEL = {
    new_yellow: 'New yellow', new_red: 'New red', worsened_to_yellow: 'Worsened to yellow', worsened_to_red: 'Worsened to red',
    stayed_yellow: 'Stayed yellow', stayed_red: 'Stayed red', became_data_gap: 'Became data gap', stayed_data_gap: 'Stayed data gap',
    improved_to_yellow: 'Improved to yellow', improved_to_green: 'Improved to green', stayed_green: 'Stayed green',
    too_few: 'Too few to judge', na: 'Not applicable', threshold_changed: 'Threshold changed',
  };
  var NEGATIVE = ['new_yellow', 'new_red', 'worsened_to_yellow', 'worsened_to_red', 'stayed_yellow', 'stayed_red', 'became_data_gap', 'stayed_data_gap'];
  var WORSE = ['new_yellow', 'new_red', 'worsened_to_yellow', 'worsened_to_red', 'became_data_gap'];
  var BETTER = ['improved_to_yellow', 'improved_to_green'];
  var CLS_LABEL = { stuck: 'Still yellow or red', open: 'Open new', worsened: 'Worsened', improved: 'Improved', close: 'Ready to close' };
  var STATUSES = [
    { key: 'open', label: 'Open', closed: false }, { key: 'closed_improved', label: 'Closed – improved', closed: true },
    { key: 'closed_suspended', label: 'Closed – suspended', closed: true }, { key: 'closed_other', label: 'Closed – other', closed: true },
  ];
  function statusLabel(k) { var s = STATUSES.filter(function (x) { return x.key === k; })[0]; return s ? s.label : k; }

  // Actions are a toolbox, not a pathway: staff pick whichever fits, in any order.
  var ACTIONS = [
    { key: 'investigate', short: 'I', label: 'Investigate', steps: ['image_audit', 'data_analysis'] },
    { key: 'share_feedback', short: 'F', label: 'Share feedback', steps: ['coach_chatbot', 'relearn', 'call_llo', 'email_llo'] },
    { key: 'assess_progress', short: 'A', label: 'Assess progress', steps: [] },
    { key: 'formal_warning', short: 'W', label: 'Formal warning', steps: [], fields: true },
    { key: 'suspend', short: 'S', label: 'Suspend', steps: [] },
    { key: 'escalate', short: 'E', label: 'Escalate', steps: [] },
  ];
  // Escalate hands a review up to the entity's parent: FLW or opportunity to its LLO, LLO to the program.
  var ESCALATE_LEVELS = ['llo', 'opportunity', 'flw'];
  var ACTION_COLOR = { investigate: ['#2a78d6', '#fff'], share_feedback: ['#1baf7a', '#0b2e22'], assess_progress: ['#e87ba4', '#3b0a1e'],
    formal_warning: ['#eda100', '#3a2600'], suspend: ['#eb6834', '#2b0d00'], escalate: ['#7c3aed', '#fff'] };
  var ENTITY_WIDE = { formal_warning: true, suspend: true };
  var STEP_DEFAULTS = {
    image_audit: { label: 'AI image audit', levels: ['flw'], task: true, hint: 'Creates an AI image audit for this FLW from each metric’s saved setup.' },
    data_analysis: { label: 'Data analysis', levels: ['program', 'llo', 'opportunity', 'flw'], hint: 'Look at the breakdown behind the flagged metrics (by opportunity, worker or week) and note what you found.' },
    coach_chatbot: { label: 'Start the coaching chatbot now', levels: ['flw'], task: true, hint: 'Will create a Labs task for this FLW and start the coaching chatbot about the metrics you tick. Recorded only for now: the task link comes in a later version.' },
    relearn: { label: 'Assign relearn module', levels: ['flw'], task: true, hint: 'Assigns the Learn module mapped to the metric. Recorded only for now: the task link comes in a later version.' },
    call_llo: { label: 'Call with the LLO', levels: ['llo', 'flw'], call: true, hint: 'Record whether the call was held and when.' },
    email_llo: { label: 'Email to the LLO', levels: ['llo', 'flw'], email: true, hint: 'Record the date and who it went to.' },
  };
  var OTHER = { label: 'Other', levels: LEVELS, other: true, hint: 'Describe the step.' };
  var INACTIVE_DAYS = 7, DAY = 864e5;
  var MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

  // ── The server's answer ──────────────────────────────────────────────────────
  var sReload = React.useState(0);
  var reloadKey = sReload[0], setReloadKey = sReload[1];
  var sRemote = React.useState({ status: 'loading', payload: null, error: null });
  var remote = sRemote[0], setRemote = sRemote[1];
  function readJson(r) {
    return r.json().catch(function () { return {}; }).then(function (j) {
      if (!r.ok) throw new Error(j.error || ('Labs answered ' + r.status));
      return j;
    });
  }
  React.useEffect(function () {
    var cancelled = false;
    fetch(API + 'world/' + QS, { credentials: 'same-origin' })
      .then(readJson)
      .then(function (j) { if (!cancelled) setRemote({ status: 'ready', payload: j, error: null }); })
      .catch(function (e) { if (!cancelled) setRemote({ status: 'error', payload: null, error: String((e && e.message) || e) }); });
    return function () { cancelled = true; };
  }, [WF_ID, QS, reloadKey]);

  // ── Toasts, and saving ─────────────────────────────────────────────────────────
  var sToast = React.useState(null);
  var toastMsg = sToast[0], setToastMsg = sToast[1];
  var toastTimer = React.useRef(null);
  function toast(msg, isError) {
    setToastMsg({ msg: msg, error: !!isError });
    if (toastTimer.current) clearTimeout(toastTimer.current);
    toastTimer.current = setTimeout(function () { setToastMsg(null); }, isError ? 6000 : 2600);
  }
  var sBusy = React.useState(false);
  var busy = sBusy[0], setBusy = sBusy[1];
  function post(path, body) {
    return fetch(API + path + QS, {
      method: 'POST', credentials: 'same-origin', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body),
    }).then(readJson).then(function (j) {
      // A save answers with the review data only: keep what the first read added around it (who may own
      // reviews, who is asking, opportunity names, audit setups), or those parts of the page would vanish.
      if (j.world) setRemote(function (prev) {
        var keep = {}, was = (prev && prev.payload) || {};
        ['owner_candidates', 'me', 'opportunity_names', 'audit_setups', 'chatbot_kinds'].forEach(function (k) { if (j.world[k] === undefined && was[k] !== undefined) keep[k] = was[k]; });
        return { status: 'ready', payload: Object.assign({}, j.world, keep), error: null };
      });
      return j;
    });
  }
  // Runs the writes in order; toasts `note` when all are saved. Resolves to the last answer, or null on failure.
  function save(steps, note) {
    setBusy(true);
    var last = null;
    return steps.reduce(function (p, step) {
      return p.then(function () { return post(step[0], step[1]).then(function (j) { last = j; return j; }); });
    }, Promise.resolve())
      .then(function () { setBusy(false); if (note) toast(note); return last; })
      .catch(function (e) { setBusy(false); toast('Could not save: ' + String((e && e.message) || e), true); return null; });
  }
  // Documents attached to an action: uploaded one at a time as the request body (at most 4 MB, the
  // most the sandbox bridge carries), then named by id in the action. Read back as a download.
  var MAX_DOC_BYTES = 4 * 1024 * 1024;
  var DOC_ACCEPT = '.pdf,.doc,.docx,.odt,.rtf,.txt,.csv,.xls,.xlsx,.ppt,.pptx,.png,.jpg,.jpeg,.eml,.msg';
  function uploadDoc(file) {
    return fetch(API + 'files/' + QS + '&name=' + encodeURIComponent(file.name), {
      method: 'POST', credentials: 'same-origin', headers: { 'content-type': 'application/octet-stream' }, body: file,
    }).then(readJson).then(function (j) { return j.attachment; });
  }
  function downloadDoc(att) {
    fetch(API + 'files/' + att.id + '/' + QS, { credentials: 'same-origin' })
      .then(function (r) { if (!r.ok) throw new Error('Labs answered ' + r.status); return r.blob(); })
      .then(function (b) {
        var u = URL.createObjectURL(b), a = document.createElement('a');
        a.href = u; a.download = att.name || 'document'; document.body.appendChild(a); a.click(); a.remove();
        setTimeout(function () { URL.revokeObjectURL(u); }, 60000);
      })
      .catch(function (e) { toast('Could not download ' + (att.name || 'the document') + ': ' + String((e && e.message) || e), true); });
  }
  function docSize(n) { return n >= 1048576 ? (n / 1048576).toFixed(1) + ' MB' : Math.max(1, Math.round(n / 1024)) + ' KB'; }
  function newId() { return Date.now().toString(36) + Math.random().toString(36).slice(2, 6); }

  // ── The world ─────────────────────────────────────────────────────────────────
  var world = React.useMemo(function () {
    var P = remote.payload;
    if (remote.status !== 'ready' || !P || !(P.runs || []).length) return null;
    var history = new Map(Object.keys(P.history || {}).map(function (k) { return [k, P.history[k]]; }));
    var entityInfo = new Map(Object.keys(P.entityInfo || {}).map(function (k) { return [k, P.entityInfo[k]]; }));
    (P.reviews || []).forEach(function (rv) { (rv.events || []).forEach(function (e) { if (e.payload == null) e.payload = {}; }); });
    var latestProps = {};
    (P.latestProposals || []).forEach(function (p) { latestProps[p.ent] = p; });
    return {
      P: P, D: P.D || { metrics: {} }, CFG: P.CFG || { metrics: {}, levelActions: {}, closeAfter: 2 }, settings: P.settings || {},
      runs: P.runs, latestRi: P.latestRi, goLiveIdx: P.goLiveIdx, pf: P.pf || {}, reviews: P.reviews || [],
      history: history, entityInfo: entityInfo, latestProps: latestProps, latestProposals: P.latestProposals || [],
      preview: !!P.preview, warnings: P.warnings || [], source: P.source || {}, oppNames: P.opportunity_names || {},
      versions: P.settings_history || [],
      // This week's "Not this week" decisions (with why), once the server sends them; they can be undone.
      setAsideOn: Array.isArray(P.set_aside), setAside: P.set_aside || [],
      // Owners exist once the server answers with who may own reviews (audit_reviews owners).
      auditOn: Array.isArray(P.audit_setups), auditSetups: P.audit_setups || [],
      // Chatbot tasks can be set up once the server says which kinds there are (audit_reviews CHATBOT_KINDS).
      chatOn: Array.isArray(P.chatbot_kinds),
      ownersOn: Array.isArray(P.owner_candidates), owners: P.owner_candidates || [], me: P.me || null,
    };
  }, [remote]);
  var W = world;

  // ── Small helpers ───────────────────────────────────────────────────────────────
  function d0(s) { return Date.parse(String(s).slice(0, 10) + 'T00:00:00Z'); }
  function fmtDate(t) { var d = new Date(t); return d.getUTCDate() + ' ' + MONTHS[d.getUTCMonth()]; }
  function fmtDT(t) {
    if (!t) return '';
    var d = new Date(t);
    return fmtDate(t) + ' ' + String(d.getUTCHours()).padStart(2, '0') + ':' + String(d.getUTCMinutes()).padStart(2, '0');
  }
  function runEnd(ri) { return fmtDate(d0(W.runs[ri].period_end)); }
  function runLabel(ri) { return 'Week to ' + runEnd(ri); }
  // A run "happens" the day after its week ends, 06:00 UTC (as on the server).
  function runTime(ri) { return d0(W.runs[ri].period_end) + DAY + 6 * 36e5; }
  function riAt(t) { var ri = 0; for (var i = 0; i < W.runs.length; i++) if (runTime(i) <= t) ri = i; return ri; }
  function nowT() { return runTime(W.latestRi) + 2 * 36e5; }
  function mTitle(id) { var m = W && W.D.metrics[id]; return String((m && m.title) || id).replace(/ \(last 28 days\)$/, ''); }
  function fmtVal(id, v) {
    if (v == null) return '–';
    var m = W.D.metrics[id] || {};
    var x = v * (W.pf[id] || 1);
    if (m.kind === 'count') return String(Math.round(x));
    return m.unit === '%' ? x.toFixed(0) + '%' : Math.abs(x) < 100 ? x.toFixed(1) : String(Math.round(x));
  }
  function hist(ent, m) { return ((W.history.get(ent) || {})[m]) || []; }
  function histAt(ent, m, ri) { return hist(ent, m).filter(function (x) { return x.ri === ri; })[0] || null; }
  function lastState(ent, m) { var h = hist(ent, m); var x = h[h.length - 1]; return x ? x.state : 'na'; }
  var ORDER = { red: 4, data_gap: 3, yellow: 2, green: 1, too_few: 0, na: -1 };
  function worstAt(rv, ri) {
    var w = 'na';
    rv.metrics.forEach(function (m) { var h = histAt(rv.ent, m, ri); if (h && (ORDER[h.state] == null ? -1 : ORDER[h.state]) > ORDER[w]) w = h.state; });
    return w;
  }
  function worstState(rv) {
    var w = 'na';
    rv.metrics.forEach(function (m) { var s = lastState(rv.ent, m); if ((ORDER[s] == null ? -1 : ORDER[s]) > ORDER[w]) w = s; });
    return w;
  }
  function streakOf(arr, ok) {
    var n = 0, want = null;
    for (var i = (arr || []).length - 1; i >= 0; i--) { var x = arr[i]; if (!ok(x.state) || (want !== null && x.ri !== want)) break; n++; want = x.ri - 1; }
    return n;
  }
  function greenRun(ent, m) { return streakOf(hist(ent, m), function (s) { return s === 'green'; }); }
  function badStreak(ent, m) { return streakOf(hist(ent, m), function (s) { return s === 'yellow' || s === 'red' || s === 'data_gap'; }); }
  function reviewStreak(rv) {
    var best = { n: 0, state: 'na', m: null };
    rv.metrics.forEach(function (m) { var n = badStreak(rv.ent, m); if (n > best.n) best = { n: n, m: m, state: lastState(rv.ent, m) }; });
    return best;
  }
  function stateWord(st) { return ({ yellow: 'yellow', red: 'red', data_gap: 'a data gap' })[st] || st; }
  function entOf(k) { return W.entityInfo.get(k) || { name: k, type: '?' }; }
  // Who a review would be escalated to: the entity's parent, or null for the program.
  function parentOf(rv) {
    var pk = rv && entOf(rv.ent).parent;
    if (!pk || rv.type === 'program') return null;
    var p = W.entityInfo.get(pk);
    return { key: pk, name: p ? p.name : (pk === 'program' ? 'the program' : String(pk).replace(/^llo:/, '')), type: p ? p.type : (pk === 'program' ? 'program' : 'llo') };
  }
  function lloOf(e) { return e.type === 'llo' ? e.name : e.type === 'program' ? '' : e.llo || ''; }
  function oppName(id) { return W.oppNames[String(id)] || 'Opportunity ' + id; }
  function levelOn(l) { return ((W.CFG.levelActions || {})[l] || []).length > 0; }
  // Actions the team recorded. Automatic updates from each run are never actions, so they never count as activity.
  function actionsOf(rv) { return rv.events.filter(function (e) { return e.type === 'action' && e.team; }); }
  function latestCls(ent) { var p = W.latestProps[ent]; return p ? p.cls : null; }
  function isWorse(rv) { return rv.status === 'open' && rv.openedRi !== W.latestRi && latestCls(rv.ent) === 'worsened'; }
  function isStuck(rv) { return rv.status === 'open' && latestCls(rv.ent) === 'stuck'; }
  function isReady(rv) { return rv.status === 'open' && latestCls(rv.ent) === 'close'; }
  function weeksOpen(rv) { return Math.max(0, Math.round(((rv.closedAt || nowT()) - rv.openedAt) / (7 * DAY))); }
  function lastActBucket(rv) {
    var a = actionsOf(rv); a = a[a.length - 1];
    if (!a) return 'none';
    return nowT() - a.t > INACTIVE_DAYS * DAY ? 'inactive' : 'act:' + a.payload.action;
  }
  function actLabel(k) { var a = ACTIONS.filter(function (x) { return x.key === k; })[0]; return a ? a.label : k; }
  function lastActionText(rv) { var a = actionsOf(rv); a = a[a.length - 1]; return a ? actLabel(a.payload.action) + ' · ' + fmtDate(a.t) : 'None yet'; }
  function improvementCheck(rv) {
    var missing = rv.metrics.filter(function (m) { return greenRun(rv.ent, m) < W.CFG.closeAfter; }).map(function (m) {
      var g = greenRun(rv.ent, m), st = lastState(rv.ent, m);
      return mTitle(m) + ' is ' + (g ? 'green for ' + g + ' run' + (g === 1 ? '' : 's') : (STATE_LABEL[st] || st).toLowerCase() + ' now');
    });
    return { ok: !missing.length, missing: missing };
  }
  // Why a review needs someone's attention now (or null). Actions follow no fixed order.
  function attention(rv) {
    if (rv.status !== 'open') return null;
    if (isReady(rv)) return { key: 'close', text: 'Every metric under review has been green for ' + W.CFG.closeAfter + ' consecutive runs. Decide whether to close.' };
    var acts = actionsOf(rv);
    var st = reviewStreak(rv);
    if (!acts.length) return { key: 'noaction', text: 'No action recorded yet.' + (isStuck(rv) ? ' Still ' + stateWord(st.state) + ' for ' + st.n + ' runs in a row.' : '') };
    var lastAct = acts[acts.length - 1].t, runT = runTime(W.latestRi);
    if (isWorse(rv) && lastAct < runT) return { key: 'noaction', text: 'Got worse in the latest run, after the last action (' + fmtDate(lastAct) + ').' };
    if (runT - lastAct > 14 * DAY) return { key: 'noaction', text: 'No action for over two weeks (last one ' + fmtDate(lastAct) + ').' };
    if (isStuck(rv)) return { key: 'stuck', text: 'Still ' + stateWord(st.state) + ' for ' + st.n + ' runs in a row' + (st.m ? ' (' + mTitle(st.m) + ')' : '') + '. No improvement: look into why and decide what else to try.' };
    return null;
  }

  // ── Action options: the defaults plus what Settings adds, and which metrics each suits ──
  function optionsCatalog(settings) {
    var custom = (settings && settings.options) || {};
    var out = {};
    Object.keys(STEP_DEFAULTS).forEach(function (k) { out[k] = Object.assign({ key: k }, STEP_DEFAULTS[k]); });
    Object.keys(custom).forEach(function (k) { out[k] = Object.assign({ key: k, hint: '' }, custom[k]); });
    return out;
  }
  function stepsOf(actionKey, settings) {
    var a = ACTIONS.filter(function (x) { return x.key === actionKey; })[0];
    var custom = (settings && settings.options) || {};
    var keys = (a ? a.steps.slice() : []);
    Object.keys(custom).forEach(function (k) { if (custom[k].action === actionKey && keys.indexOf(k) < 0) keys.push(k); });
    return keys;
  }
  // Options offered for a metric: Settings' list, else the defaults (relearn only where a module exists: first visits).
  // An AI image audit is offered only where the metric has a saved setup to make it from.
  function metricOptions(id, settings) {
    var s = ((settings && settings.metrics) || {})[id];
    var list = (s && s.options) ? s.options
      : Object.keys(STEP_DEFAULTS).filter(function (k) { return k !== 'relearn' || /first_visit_on_time_28d$/.test(id); });
    return list.filter(function (k) { return k !== 'image_audit' || !!metricSetupId(id, settings); });
  }
  // AI image audits are made from a saved setup in Labs' audit app (connect_labs/audit/setups.py), one per
  // metric, by the workflow's create_audit action (Labs' own confirm dialog). Nothing here says how to audit.
  var AUDIT_ACTION_KEY = 'create_image_audit';
  function metricSetupId(id, settings) { var s = ((settings && settings.metrics) || {})[id]; return (s && s.auditSetup) || null; }
  function setupById(sid) { return ((W && W.auditSetups) || []).filter(function (x) { return x.id === sid; })[0] || null; }
  // The workflow offers the action and the server lists setups: until both, AI image audit is not offered.
  function auditActionOn() {
    return !!(W && W.auditOn && actions && actions.runAction &&
      (cfgDef.actions || []).some(function (x) { return x && x.key === AUDIT_ACTION_KEY && x.type === 'create_audit'; }));
  }

  // ── Chatbot tasks ────────────────────────────────────────────────────────────────
  // Each task (Settings) names an Open Chat Studio bot and where it is offered. Sending one is the workflow's
  // start_ocs_outreach action, through Labs' own confirm dialog. Labs sends FACTS, never wording: each FLW's
  // conversation gets a briefing in the session state, in the format Labs' coaching bot already reads
  // (workflow/coach_briefing.py), and the bot's own prompt, in OCS, decides what to say.
  var CHAT_ACTION_KEY = 'chatbot_task';
  var CHAT_BATCH = 200; // Labs' most workers per action (workflow/actions.py MAX_WORKERS)
  var CHAT_KIND = { investigation: { label: 'Chatbot investigation', levels: ['flw'] },
    survey: { label: 'Chatbot survey', levels: ['llo', 'opportunity', 'program'] } };
  function chatTasks(settings) { return ((settings || (W && W.settings) || {}).chatbotTasks) || []; }
  function chatTaskById(id) { return chatTasks().filter(function (t) { return t.id === id; })[0] || null; }
  function chatActionOn() {
    return !!(W && W.chatOn && actions && actions.runAction &&
      (cfgDef.actions || []).some(function (x) { return x && x.key === CHAT_ACTION_KEY && x.type === 'start_ocs_outreach'; }));
  }
  // The roster key Labs knows an FLW by: "<opportunity>::<username>" (their first opportunity).
  function flwKey(ent) {
    var e = entOf(ent);
    var opps = (e.opps || []).map(Number).filter(Boolean);
    return (opps[0] || WORKER_OPP) + '::' + (e.username || String(ent).replace(/^flw:/, ''));
  }
  function inLatestRun(k) {
    var h = W.history.get(k) || {};
    return Object.keys(h).some(function (m) { return (h[m] || []).some(function (x) { return x.ri === W.latestRi; }); });
  }
  // Who a survey on this review goes to: every FLW under its LLO, opportunity or the program in the latest run.
  function surveyRecipients(rv) {
    var e = entOf(rv.ent), out = [];
    var opp = String(rv.ent).replace(/^opp:/, '');
    W.entityInfo.forEach(function (x, k) {
      if (x.type !== 'flw' || !inLatestRun(k)) return;
      var under = rv.type === 'program' ? true
        : rv.type === 'llo' ? String(x.llo) === String(e.name)
        : rv.type === 'opportunity' ? (x.opps || []).map(String).indexOf(opp) >= 0 : false;
      if (under) out.push(k);
    });
    return out.sort(function (a, b) { return String(entOf(a).name).localeCompare(String(entOf(b).name)); });
  }
  // One topic line, as the coaching bot parses it: "1. <label> [<id>] — <figure>, band <colour>".
  function briefTopic(ent, m, i) {
    var h = histAt(ent, m, W.latestRi);
    var fig = h && h.value != null ? fmtVal(m, h.value) + (h.n ? ' (n=' + h.n + ')' : '') : 'no figure this week';
    return (i + 1) + '. ' + mTitle(m) + ' [' + m + '] — ' + fig + ', band ' + (h ? h.state : 'na');
  }
  function briefing(worker, topicLines, noteLines) {
    var lines = ['BRIEFING (system text — do not show to the worker)', 'Programme: ' + (entOf('program').name || 'Kangaroo Care'),
      'Worker: ' + worker, 'Topics, most important first:'].concat(topicLines, ['Follow your conversation steps from the opening.']);
    var note = noteLines.filter(Boolean).join('\n').trim();
    if (note) lines.push("Programme team's note:", note);
    return lines.join('\n').slice(0, 4000);
  }
  // What an FLW investigation tells the bot: this FLW's metrics under review (as of the latest run), most
  // urgent first, how long each has been yellow or red, and the staff member's note.
  function investigationBriefing(rv, metrics, staffNote) {
    var e = entOf(rv.ent);
    var rank = function (m) { var st = (histAt(rv.ent, m, W.latestRi) || {}).state; return ORDER[st] == null ? -1 : ORDER[st]; };
    var ms = metrics.slice().sort(function (a, b) { return rank(b) - rank(a); });
    var streaks = ms.map(function (m) { var n = badStreak(rv.ent, m); return n ? mTitle(m) + ': ' + n + ' run' + (n > 1 ? 's' : '') : null; }).filter(Boolean);
    return briefing(e.name || e.username, ms.map(function (m, i) { return briefTopic(rv.ent, m, i); }), [
      'This is an investigation from KC audit review #' + rv.id + ' (FLW level), open since ' + fmtDate(rv.openedAt) +
        '. Figures are from the KC Pulse run for the week to ' + runEnd(W.latestRi) + '.',
      lloOf(e) ? 'LLO: ' + lloOf(e) + '.' : '',
      (e.opps || []).length ? 'Opportunit' + (e.opps.length > 1 ? 'ies' : 'y') + ': ' + e.opps.map(oppName).join(', ') + '.' : '',
      streaks.length ? 'Runs in a row yellow, red or with a data gap: ' + streaks.join('; ') + '.' : '',
      staffNote ? 'Staff note: ' + staffNote : '',
    ]);
  }
  function questionList(text) { return String(text || '').split('\n').map(function (q) { return q.replace(/^\s*\d+[.)]\s*/, '').trim(); }).filter(Boolean); }
  // What a survey tells the bot, the same for every FLW but their name: who it is for, why, and (a one-off
  // survey) the questions typed when sending. A standing survey's bot already has its questions.
  function surveyBriefing(rv, flwEnt, metrics, questions, staffNote) {
    var e = entOf(rv.ent), f = entOf(flwEnt);
    var qs = questionList(questions);
    var group = rv.type === 'program' ? 'in the program' : 'of the ' + (rv.type === 'llo' ? 'LLO ' : 'opportunity ') + e.name;
    return briefing(f.name || f.username, [], [
      'This is a survey sent to every FLW ' + group + ', from KC audit review #' + rv.id + ' (' + LEVEL_LABEL[rv.type] +
        ' level). Metrics under review: ' + metrics.map(mTitle).join(', ') + '.',
      qs.length ? 'Ask these questions one at a time and record each answer:\n' + qs.map(function (q, i) { return (i + 1) + '. ' + q; }).join('\n') : '',
      staffNote ? 'Staff note: ' + staffNote : '',
    ]);
  }
