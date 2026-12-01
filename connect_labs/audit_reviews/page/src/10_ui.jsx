
  // ── Navigation and screen state (every hook here, so the order never changes) ──
  var sTab = React.useState(null);           // null until the world arrives: then Triage if decisions wait, else Reviews
  var tab = sTab[0], setTab = sTab[1];
  var sOpenRv = React.useState(null);        // review number open, or null
  var openRv = sOpenRv[0], setOpenRv = sOpenRv[1];
  // LLO call notes (45_calls.jsx): the calls the server listed, and the call open on the LLO calls tab.
  var sCalls = React.useState({ status: 'idle', list: [], llos: [], error: null });
  var callsData = sCalls[0], setCallsData = sCalls[1];
  var sOpenCall = React.useState(null);      // call id open, or null
  var openCall = sOpenCall[0], setOpenCall = sOpenCall[1];
  var sCallEdit = React.useState(null);      // the open call's date, title, attendees and notes being edited
  var callEdit = sCallEdit[0], setCallEdit = sCallEdit[1];
  var sItemEdits = React.useState({});       // {<point id>: {point, outcome}} typed but not yet saved
  var itemEdits = sItemEdits[0], setItemEdits = sItemEdits[1];
  var sCallF = React.useState({ llo: '', status: 'planned' });
  var callF = sCallF[0], setCallF = sCallF[1];
  // Drafts from a call's Gemini notes, {<call id>: {doc_name, points: {<point id>: {status, outcome}}, other_topics}}.
  // Never stored: they live here until staff use or dismiss them.
  var sCallDrafts = React.useState({});
  var callDrafts = sCallDrafts[0], setCallDrafts = sCallDrafts[1];
  var QF0 = { level: '', llo: '', metric: '', status: 'open', q: '', view: '', last: '', opt: '', owner: '' };
  var sQF = React.useState(QF0);
  var QF = sQF[0], setQF = sQF[1];
  var sPF = React.useState('all');           // Triage: all | open | close
  var propFilter = sPF[0], setPropFilter = sPF[1];
  var TF0 = { level: '', llo: '', metric: '', q: '' };
  var sTF = React.useState(TF0);             // Triage filters: decisions apply to the rows shown
  var TF = sTF[0], setTF = sTF[1];
  var sUnpicked = React.useState({});        // Triage rows the person unticked (every row starts ticked)
  var unpicked = sUnpicked[0], setUnpicked = sUnpicked[1];
  var sConfirmed = React.useState(null);     // {ri, opened, updated, nums: {num: cls}} after a multi-row confirm
  var lastConfirmed = sConfirmed[0], setLastConfirmed = sConfirmed[1];
  var sTl = React.useState('all');
  var tlFilter = sTl[0], setTlFilter = sTl[1];
  var sComment = React.useState('');
  var comment = sComment[0], setComment = sComment[1];
  var sModal = React.useState(null);         // {kind: 'action'|'close'|'addOption'|'copy', ...}
  var modal = sModal[0], setModal = sModal[1];
  var sLimit = React.useState(60);
  var queueLimit = sLimit[0], setQueueLimit = sLimit[1];
  // Reviews ticked in the Reviews list, for setting their owner together ({<review id>: true}).
  var sRvSel = React.useState({});
  var rvSel = sRvSel[0], setRvSel = sRvSel[1];
  var sBulkOwner = React.useState('');
  var bulkOwner = sBulkOwner[0], setBulkOwner = sBulkOwner[1];
  var sRange = React.useState(null);         // Program health: {from: ri, to: ri}
  var range = sRange[0], setRange = sRange[1];
  var sSetSec = React.useState('metrics');   // Settings section
  var setSec = sSetSec[0], setSetSec = sSetSec[1];
  var sDraft = React.useState(null);         // Settings being edited: {settings, changes: [text]}
  var draft = sDraft[0], setDraft = sDraft[1];
  var sDrawer = React.useState(null);        // metric id being edited
  var drawerMetric = sDrawer[0], setDrawerMetric = sDrawer[1];
  var sPreview = React.useState(null);       // {status, before, after, error} for the draft
  var preview = sPreview[0], setPreview = sPreview[1];
  var sDef = React.useState(null);           // metric id whose definition is open
  var defId = sDef[0], setDefId = sDef[1];
  var sLinks = React.useState({});         // url -> {status, title}: titles for link cards
  var linkTitles = sLinks[0], setLinkTitles = sLinks[1];
  var sDefCache = React.useState({});
  var defCache = sDefCache[0], setDefCache = sDefCache[1];
  // The metrics grid on a review shows as many weeks as fit its width.
  var sGridEl = React.useState(null);
  var gridEl = sGridEl[0], setGridEl = sGridEl[1];
  var sGridW = React.useState(0);
  var gridWidth = sGridW[0], setGridWidth = sGridW[1];
  React.useEffect(function () {
    if (!gridEl) return undefined;
    function measure() { setGridWidth(gridEl.clientWidth || 0); }
    measure();
    if (typeof ResizeObserver !== 'undefined') {
      var ro = new ResizeObserver(measure);
      ro.observe(gridEl);
      return function () { ro.disconnect(); };
    }
    window.addEventListener('resize', measure);
    return function () { window.removeEventListener('resize', measure); };
  }, [gridEl]);

  function triagePending() {
    if (!W) return [];
    return W.latestProposals.filter(function (p) { return p.pending && p.kind !== 'absent'; });
  }
  // The address says where you are: ?tab=triage|reviews|calls|health|settings, ?review=<n> for one review
  // and ?call=<id> for one LLO call. With none, land on Triage when decisions are waiting, else Reviews.
  var TABS = ['triage', 'reviews', 'calls', 'health', 'settings'];
  var addressSet = React.useRef(false);
  var sUrlRead = React.useState(false);
  var urlRead = sUrlRead[0], setUrlRead = sUrlRead[1];
  React.useEffect(function () {
    if (urlRead || !W) return;
    setUrlRead(true);
    var n = null, t = null;
    var c = null;
    try { var q = new URLSearchParams(window.location.search); n = q.get('review'); t = q.get('tab'); c = q.get('call'); } catch (e) { /* no address */ }
    var rv = n && W.reviews.filter(function (r) { return String(r.id) === String(n); })[0];
    if (rv) { setTab('reviews'); setOpenRv(rv.id); return; }
    if (t === 'calls' && c && /^\d+$/.test(c)) { setTab('calls'); setOpenCall(Number(c)); return; }
    if (TABS.indexOf(t) >= 0) { setTab(t); return; }
    setTab(triagePending().length ? 'triage' : 'reviews');
  }, [W, urlRead]);
  React.useEffect(function () {
    if (!urlRead || !W) return;
    try {
      var u = new URL(window.location.href);
      if (tab) u.searchParams.set('tab', tab);
      if (openRv && tab === 'reviews') u.searchParams.set('review', String(openRv)); else u.searchParams.delete('review');
      if (openCall && tab === 'calls') u.searchParams.set('call', String(openCall)); else u.searchParams.delete('call');
      // The first address fills in what you landed on; every move after it is a step Back can undo.
      if (u.toString() !== window.location.href) {
        if (addressSet.current) window.history.pushState(null, '', u.toString());
        else window.history.replaceState(null, '', u.toString());
      }
      addressSet.current = true;
    } catch (e) { /* the address cannot be changed here: links still work */ }
  }, [tab, openRv, openCall, urlRead, W]);
  // What the page's agent is told (view.shareSelection; a no-op unless the workflow shares its runs): the open
  // review and who it is about, so "this worker" needs no lookup. The agent reads the rest with workflow_run_reviews.
  React.useEffect(function () {
    if (!view || !view.shareSelection || !W) return;
    var rv = openRv && tab === 'reviews' ? W.reviews.filter(function (r) { return r.id === openRv; })[0] : null;
    var info = rv ? entOf(rv.ent) : {};
    var keys = rv && rv.type === 'flw' && info.username
      ? (info.opps || []).map(function (o) { return String(o) + '::' + info.username; }) : [];
    var opp = rv && rv.type === 'opportunity' ? Number(String(rv.ent).split(':')[1]) : null;
    view.shareSelection({
      visible_ids: keys,
      drilled: {
        review_id: rv ? rv.id : null,
        review_level: rv ? rv.type : null,
        review_entity: rv ? rv.ent : null,
        review_label: rv ? (rv.name || rv.ent) : null,
        worker_key: keys[0] || null,
        opportunity_id: opp !== null && isFinite(opp) ? opp : null,
      },
    });
  }, [W, openRv, tab]);
  // Titles for the links in the open review and in the comment being written (public pages only).
  var sComposeUrls = React.useState('');
  var composeUrls = sComposeUrls[0], setComposeUrls = sComposeUrls[1];
  React.useEffect(function () {
    var t = setTimeout(function () { setComposeUrls(urlsIn(comment).join(' ')); }, 600);
    return function () { clearTimeout(t); };
  }, [comment]);
  React.useEffect(function () {
    if (!W || !openRv) return;
    var rv = W.reviews.filter(function (r) { return r.id === openRv; })[0];
    if (!rv) return;
    var urls = composeUrls ? composeUrls.split(' ') : [];
    rv.events.forEach(function (e) {
      var p = e.payload || {};
      if (e.type === 'comment') urls = urls.concat(urlsIn(p.text));
      if (e.type === 'action') urls = urls.concat(urlsIn(p.note), urlsIn((p.fields || {}).doc));
    });
    var want = urls.filter(function (u, i) { return urls.indexOf(u) === i && /^https:/i.test(u) && !linkTitles[u]; }).slice(0, 20);
    if (!want.length) return;
    setLinkTitles(function (prev) { var n = Object.assign({}, prev); want.forEach(function (u) { n[u] = { status: 'loading' }; }); return n; });
    want.forEach(function (u) {
      fetch(API + 'link-preview/' + QS + '&url=' + encodeURIComponent(u), { credentials: 'same-origin' })
        .then(readJson)
        .then(function (j) { setLinkTitles(function (prev) { var n = Object.assign({}, prev); n[u] = { status: 'ready', title: j.title || null }; return n; }); })
        .catch(function () { setLinkTitles(function (prev) { var n = Object.assign({}, prev); n[u] = { status: 'error' }; return n; }); });
    });
  }, [W, openRv, composeUrls]);
  // Back / Forward: show what the address says. The address already matches, so nothing is pushed.
  React.useEffect(function () {
    function onPop() {
      if (!W) return;
      var n = null, t = null;
      var c = null;
      try { var q = new URLSearchParams(window.location.search); n = q.get('review'); t = q.get('tab'); c = q.get('call'); } catch (e) { return; }
      var rv = n && W.reviews.filter(function (r) { return String(r.id) === String(n); })[0];
      setModal(null); setDrawerMetric(null);
      if (rv) { setTab('reviews'); setOpenRv(rv.id); setOpenCall(null); return; }
      setOpenRv(null);
      if (t === 'calls' && c && /^\d+$/.test(c)) { setTab('calls'); setOpenCall(Number(c)); return; }
      setOpenCall(null);
      setTab(TABS.indexOf(t) >= 0 ? t : (triagePending().length ? 'triage' : 'reviews'));
    }
    window.addEventListener('popstate', onPop);
    return function () { window.removeEventListener('popstate', onPop); };
  }, [W]);

  function go(t, extra) {
    setTab(t); setOpenRv(null); setOpenCall(null); setModal(null); setDrawerMetric(null);
    if (extra) setQF(Object.assign({}, QF0, extra));
    try { window.scrollTo(0, 0); } catch (e) { /* in the frame */ }
  }
  function openReview(num) { setOpenRv(num); setModal(null); setComment(''); setTlFilter('all'); try { window.scrollTo(0, 0); } catch (e) { /* */ } }

  // ── Pieces ─────────────────────────────────────────────────────────────────────
  function stateChip(s, text, title) {
    var c = ST[s] || ST.na;
    return (
      <span title={title || STATE_HELP[s] || ''} className="inline-flex items-center rounded-full px-2.5 text-xs font-medium whitespace-nowrap"
        style={{ background: c.bg, color: c.fg, lineHeight: '20px', boxShadow: c.ring ? 'inset 0 0 0 1px ' + C.line : undefined }}>
        {text || STATE_LABEL[s] || s}
      </span>
    );
  }
  var PILLS = {
    open: [C.indigo, 'rgba(56,67,208,.1)'], closed: [C.muted, '#f3f4f6'], worsened: ['#991b1b', '#fee2e2'], stuck: ['#9d174d', '#fde7ef'],
    improved: ['#166534', '#dcfce7'], close: [C.muted, '#f3f4f6'], opened: [C.indigo, 'rgba(56,67,208,.1)'], level: [C.muted, '#f3f4f6'],
  };
  function pill(text, kind, title) {
    var p = PILLS[kind] || PILLS.level;
    return <span title={title || ''} className="inline-block rounded-full px-2.5 text-xs font-medium whitespace-nowrap" style={{ color: p[0], background: p[1], lineHeight: '20px' }}>{text}</span>;
  }
  function statusPill(s) { var st = STATUSES.filter(function (x) { return x.key === s; })[0]; return pill(st ? st.label : s, st && st.closed ? 'closed' : 'open'); }
  function actDot(key, title, size) {
    var a = ACTIONS.filter(function (x) { return x.key === key; })[0];
    var col = ACTION_COLOR[key] || ['#6b7280', '#fff'];
    var d = size || 18;
    return (
      <i title={title || (a ? a.label : key)} className="inline-flex items-center justify-center rounded-full not-italic font-semibold"
        style={{ width: d, height: d, fontSize: Math.round(d * 0.55), background: col[0], color: col[1] }}>{a ? a.short : '?'}</i>
    );
  }
  function btn(label, onClick, opts) {
    opts = opts || {};
    var primary = opts.primary;
    return (
      <button type="button" onClick={onClick} disabled={!!opts.disabled} title={opts.title || ''}
        className={'inline-flex items-center gap-1.5 whitespace-nowrap font-medium disabled:opacity-50 ' + (opts.small ? 'text-xs px-2.5 py-0.5' : 'text-sm px-4 py-1.5')}
        style={primary
          ? { background: C.indigo, color: '#fff', border: '1px solid ' + C.indigo, borderRadius: 8 }
          : { background: '#fff', color: C.deep, border: '1px solid #9ca3af', borderRadius: 999 }}>
        {label}
      </button>
    );
  }
  function seg(options, value, onChange, label) {
    return (
      <div role="group" aria-label={label || ''} className="inline-flex overflow-hidden" style={{ border: '1px solid ' + C.line, borderRadius: 999, background: '#fff' }}>
        {options.map(function (o) {
          var on = value === o[0];
          return (
            <button key={o[0]} type="button" aria-pressed={on} onClick={function () { onChange(o[0]); }}
              className="px-3.5 py-1 text-xs font-medium" style={on ? { background: C.indigo, color: '#fff' } : { color: C.muted }}>
              {o[1]}
            </button>
          );
        })}
      </div>
    );
  }
  function stat(k, v, sub, opts) {
    opts = opts || {};
    return (
      <div key={k} onClick={opts.onClick} title={opts.onClick ? 'See these reviews' : ''}
        className={'flex flex-col gap-0.5 px-4 py-3.5 ' + (opts.onClick ? 'cursor-pointer' : '')}
        style={Object.assign({}, CARD, opts.concern ? { borderLeft: '4px solid ' + C.concern } : {})}>
        <span className="text-xs" style={{ color: C.muted }}>{k}</span>
        <span style={{ color: C.deep, fontSize: 24, fontWeight: 600, lineHeight: 1.2 }}>{v}</span>
        {sub ? <span className="text-xs" style={{ color: C.hint }}>{sub}</span> : null}
      </div>
    );
  }
  function stats(children) {
    return <div className="grid gap-3" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))' }}>{children}</div>;
  }
  function note(children, kind) {
    var s = kind === 'warn' ? { background: C.warnBg, color: C.warnText } : { background: C.infoBg, color: C.infoText };
    return <div className="rounded-lg px-3 py-2.5 text-[13px]" style={s}>{children}</div>;
  }
  function panel(children, extra) {
    return <div className="p-5" style={Object.assign({}, CARD, extra || {})}>{children}</div>;
  }
  function link(label, onClick, title) {
    return <button type="button" onClick={onClick} title={title || ''} className="hover:underline" style={{ color: C.indigo }}>{label}</button>;
  }
  function stateKey() {
    return (
      <p className="text-xs mt-2" style={{ color: C.muted }}>
        <b style={{ color: C.fg, fontWeight: 500 }}>{STATE_LABEL.too_few}</b> — some data, but below the minimum number of cases, so no colour; neutral.{' '}
        <b style={{ color: C.fg, fontWeight: 500 }}>{STATE_LABEL.data_gap}</b> — expected data is missing (not recorded, or stopped after earlier data); counts as negative.
      </p>
    );
  }
  // The scope KC Pulse lives in: its program when config names one (KC Pulse 30534 is owned by program 46),
  // else the opportunity the reviews are read in.
  function kcScope() {
    var s = W.source || {};
    return cfgDef.audit_source_program_id ? '&program_id=' + cfgDef.audit_source_program_id : (s.opportunity_id ? '&opportunity_id=' + s.opportunity_id : '');
  }
  function kcPulseUrl(ri) {
    var s = W.source || {};
    return '/labs/workflow/' + s.source_workflow_id + '/run/?run_id=' + W.runs[ri].run_id + kcScope();
  }
  function kcLink(ri, label) {
    return <a href={kcPulseUrl(ri)} target="_blank" rel="noopener" className="hover:underline" style={{ color: C.indigo }} title="Open this saved KC Pulse run">{label} ↗</a>;
  }

  // ── Metric definitions: KC Pulse's own, from the registry (same reader, same dialog) ──
  // Read through the portal's own API, which looks KC Pulse up in its program server-side: the
  // sandbox refuses this page naming program 46 itself (it covers only the portal's opportunity).
  function defUrl(id, fmt) {
    return API + 'definitions/' + QS + '&indicators=' + encodeURIComponent(id) +
      '&scope=programme&format=' + (fmt || 'json');
  }
  function openDef(id) {
    setDefId(id);
    if (defCache[id] && defCache[id].status !== 'error') return;
    function put(v) { setDefCache(function (prev) { var n = Object.assign({}, prev); n[id] = v; return n; }); }
    put({ status: 'loading' });
    fetch(defUrl(id), { credentials: 'same-origin' })
      .then(function (r) { return r.json().catch(function () { return { error: 'Labs answered ' + r.status }; }); })
      .then(function (j) {
        if (j.error) throw new Error(j.error);
        var e = (j.indicators || [])[0];
        if (!e) throw new Error('no definition came back for ' + id);
        put({ status: 'ready', entry: e });
      })
      .catch(function (err) { put({ status: 'error', error: String((err && err.message) || err) }); });
  }
  // A metric's name, anywhere: selecting it opens its definition.
  function M(id, opts) {
    opts = opts || {};
    return (
      <button type="button" onClick={function (ev) { if (ev && ev.stopPropagation) ev.stopPropagation(); openDef(id); }} title="What is this metric?"
        className="text-left" style={{ textDecoration: 'underline dotted ' + C.hint, textUnderlineOffset: 3, color: 'inherit', fontWeight: opts.bold ? 600 : 'inherit' }}>
        {mTitle(id)}
      </button>
    );
  }
  function defModal() {
    if (!defId) return null;
    var st = defCache[defId] || { status: 'loading' };
    if (R && R.DefinitionModal) {
      return (
        <R.DefinitionModal id={defId} title={mTitle(defId)} state={st} entityPlural="FLWs"
          onClose={function () { setDefId(null); }} downloadUrl={defUrl(defId, 'sql') + '&download=1'} textUrl={defUrl(defId, 'md')}
          footer={<span style={{ color: C.muted }}>The same definition KC Pulse shows, from its registry.</span>} />
      );
    }
    var e = st.entry || {};
    return dialog(mTitle(defId), (
      <div className="text-sm space-y-2">
        {st.status === 'error' ? <div className="text-red-700">Could not read the definition: {st.error}</div>
          : st.status !== 'ready' ? <div style={{ color: C.muted }}>Reading the definition…</div>
            : <p>{(e.english && typeof e.english === 'object' ? (e.english.plain || e.english.definition) : e.english) || (e.meta && e.meta.plain) || e.plain || ''}</p>}
      </div>
    ), function () { setDefId(null); });
  }

  // ── Dialogs ──────────────────────────────────────────────────────────────────────
  var DIALOG_TOP = 80;   // room for Labs' header above a dialog
  function dialog(title, body, onClose, footer) {
    return (
      // Centred below Labs' header and never taller than the window: the title and the buttons stay in view, the form scrolls.
      <div className="fixed inset-0 z-50 flex items-center justify-center p-4" style={{ background: 'rgba(17,24,39,.4)', paddingTop: DIALOG_TOP, paddingBottom: 16 }}
        onClick={onClose}>
        <div role="dialog" aria-modal="true" aria-label={typeof title === 'string' ? title : undefined} className="flex w-full flex-col" onClick={function (ev) { ev.stopPropagation(); }}
          style={{ background: '#fff', borderRadius: 12, maxWidth: 560, maxHeight: 'calc(100vh - ' + (DIALOG_TOP + 16) + 'px)', boxShadow: '0 10px 30px rgba(0,0,0,.15)' }}>
          <h2 style={Object.assign({}, H2, { padding: '20px 24px 12px', flex: 'none' })}>{title}</h2>
          <div className="flex flex-col gap-3.5" style={{ padding: '2px 24px 4px', overflowY: 'auto', flex: '1 1 auto', minHeight: 0 }}>{body}</div>
          <div className="flex justify-end gap-2" style={{ padding: '14px 24px 18px', flex: 'none', borderTop: '1px solid ' + C.lineSoft }}>{footer || btn('Close', onClose, { primary: true })}</div>
        </div>
      </div>
    );
  }
  function field(label, control) {
    return <label className="flex flex-col gap-1 text-xs font-medium" style={{ color: C.muted }}>{label}{control}</label>;
  }
  var INPUT = 'border border-gray-300 rounded-lg px-2.5 text-sm bg-white';
  function toastView() {
    if (!toastMsg) return null;
    return (
      <div className="fixed right-4 bottom-4 z-50 rounded-lg px-4 py-2.5 text-[13px] text-white"
        style={{ background: toastMsg.error ? '#b91c1c' : C.indigo, boxShadow: '0 4px 12px rgba(22,0,109,.2)' }}>
        {toastMsg.msg}
      </div>
    );
  }
