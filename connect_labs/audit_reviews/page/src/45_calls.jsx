  // ══ LLO call notes ══════════════════════════════════════════════════════════════
  // Notes for calls with an LLO: points to raise, each taken from a review (a team comment or action,
  // or a metric's figures in one week) or typed on the call, and what was said. Internal to Dimagi.
  // Marking a call held records Share feedback · Call with LLO on every review with a discussed point.
  // Server: /labs/audit-reviews/api/<wf>/calls/ (connect_labs/audit_reviews/calls.py).
  var CALL_STATUS = { to_discuss: 'To discuss', discussed: 'Discussed', not_covered: 'Not covered' };

  function loadCalls() {
    setCallsData(function (prev) { return Object.assign({}, prev, { status: prev.status === 'ready' ? 'ready' : 'loading' }); });
    return fetch(API + 'calls/' + QS, { credentials: 'same-origin' })
      .then(readJson)
      .then(function (j) { setCallsData({ status: 'ready', list: j.calls || [], llos: j.llos || [], driveReader: j.drive_reader || null, error: null }); })
      .catch(function (e) { setCallsData(function (prev) { return Object.assign({}, prev, { status: 'error', error: String((e && e.message) || e) }); }); });
  }
  React.useEffect(function () { if (W) loadCalls(); }, [W ? 1 : 0, WF_ID, SCOPE_OPP, reloadKey]);

  // One change to a call. Resolves to the server's answer (null on failure, already toasted).
  function callOp(body, msg) {
    return save([['calls/', body]], msg).then(function (j) {
      if (j && j.calls) setCallsData(function (prev) { return Object.assign({}, prev, { status: 'ready', list: j.calls, error: null }); });
      return j;
    });
  }
  function callById(id) { return callsData.list.filter(function (c) { return c.id === id; })[0] || null; }
  function lloName(key) {
    var l = callsData.llos.filter(function (x) { return x.key === key; })[0];
    return l ? l.name : String(key || '').replace(/^llo:/, '');
  }
  function callLabel(c) {
    return 'Call #' + c.number + ' · ' + (c.llo_name || lloName(c.llo)) + (c.call_date ? ' · ' + fmtDate(d0(c.call_date)) : '') + (c.title ? ' · ' + c.title : '');
  }
  // Where a review's points go: an LLO review to itself, an FLW or opportunity review to the LLO above
  // it (null for the program review: any LLO).
  function callLloOf(rv) {
    if (rv.type === 'llo') return rv.ent;
    if (rv.type === 'program') return null;
    var p = entOf(rv.ent).parent;
    return p && /^llo:/.test(p) ? p : null;
  }
  // Points already on calls, by the comment or action they came from and by review, for the badges.
  var callRefs = React.useMemo(function () {
    var byEvent = {}, byMetric = {};
    callsData.list.forEach(function (c) {
      c.items.forEach(function (it) {
        if (it.event_id) (byEvent[it.event_id] = byEvent[it.event_id] || []).push(c);
        if (it.metric && it.review != null) (byMetric[it.review + '|' + it.metric] = byMetric[it.review + '|' + it.metric] || []).push(c);
      });
    });
    return { byEvent: byEvent, byMetric: byMetric };
  }, [callsData.list]);
  function openCallPage(id) {
    setTab('calls'); setOpenRv(null); setOpenCall(id); setModal(null); setCallEdit(null); setItemEdits({});
    try { window.scrollTo(0, 0); } catch (e) { /* in the frame */ }
  }
  function openReviewFromCall(num) { setTab('reviews'); setOpenCall(null); openReview(num); }

  // ── On a review: add a comment, an action or a metric to a call ─────────────────
  function callIcon() {
    return (
      <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M22 16.9v3a2 2 0 0 1-2.2 2 19.8 19.8 0 0 1-8.6-3.1 19.5 19.5 0 0 1-6-6A19.8 19.8 0 0 1 2.1 4.2 2 2 0 0 1 4.1 2h3a2 2 0 0 1 2 1.7c.1.9.4 1.8.7 2.7a2 2 0 0 1-.5 2.1L8 9.8a16 16 0 0 0 6 6l1.3-1.3a2 2 0 0 1 2.1-.4c.9.3 1.8.6 2.7.7a2 2 0 0 1 1.7 2z" />
      </svg>
    );
  }
  function startCallAdd(rv, item, point) {
    var llo = callLloOf(rv);
    var planned = callsData.list.filter(function (c) { return c.status === 'planned' && (!llo || c.llo === llo); });
    setModal({ kind: 'callAdd', review: rv.id, item: item, point: point, llo: llo || '', target: planned.length ? String(planned[planned.length - 1].id) : 'new', new_date: '' });
  }
  function callBtn(rv, x) {
    if (!x.team || !x.id || (x.type !== 'comment' && x.type !== 'action')) return null;
    var p = x.payload || {};
    var text = x.type === 'comment' ? p.text : [actLabel(p.action), p.note].filter(Boolean).join(': ');
    return (
      <button type="button" disabled={busy} title="Add to LLO call notes" aria-label="Add to LLO call notes"
        className="rounded-md p-1 hover:bg-gray-100" style={{ color: C.hint, flex: 'none' }}
        onClick={function () { startCallAdd(rv, { kind: 'event', event_id: x.id }, String(text || '').slice(0, 600)); }}>
        {callIcon()}
      </button>
    );
  }
  function metricCallBtn(rv, m) {
    var h = histAt(rv.ent, m, W.latestRi);
    var st = h ? h.state : 'na';
    var point = mTitle(m) + ': ' + (h && h.value != null ? fmtVal(m, h.value) : 'no figure') + ' (' + (STATE_LABEL[st] || st).toLowerCase() + '), ' + runLabel(W.latestRi).replace(/^Week/, 'week');
    var on = (callRefs.byMetric[rv.id + '|' + m] || []).length > 0;
    return (
      <button type="button" disabled={busy} title={on ? 'On a call already. Add it again' : 'Add this metric to LLO call notes'} aria-label="Add this metric to LLO call notes"
        className="ml-1 inline-flex rounded p-0.5 align-middle hover:bg-gray-100" style={{ color: on ? C.indigo : C.hint }}
        onClick={function () { startCallAdd(rv, { kind: 'metric', metric: m, run_id: W.runs[W.latestRi].run_id }, point); }}>
        {callIcon()}
      </button>
    );
  }
  // A whole review in one point: every metric under review as it stands, and the latest action.
  function reviewSummary(rv) {
    var ri = W.latestRi;
    var parts = rv.metrics.map(function (m) {
      var h = histAt(rv.ent, m, ri), st = h ? h.state : 'na';
      var runs = ['yellow', 'red', 'data_gap'].indexOf(st) >= 0 ? badStreak(rv.ent, m) : 0;
      return mTitle(m) + ' ' + (h && h.value != null ? fmtVal(m, h.value) : '–') + ' (' + (STATE_LABEL[st] || st).toLowerCase() + (runs > 1 ? ', ' + runs + ' runs' : '') + ')';
    });
    var acts = actionsOf(rv), last = acts[acts.length - 1];
    return 'All metrics under review, ' + runLabel(ri).replace(/^Week/, 'week') + ': ' + parts.join('; ') + '.' +
      (last ? ' Last action: ' + actLabel(last.payload.action) + ' on ' + fmtDate(last.t) + '.' : ' No action yet.');
  }
  // Every point this review sent to a call, as an automatic entry on its timeline (read from the calls,
  // so nothing more is stored).
  function callEventsFor(rv) {
    var out = [];
    callsData.list.forEach(function (c) {
      c.items.forEach(function (it) {
        if (it.review === rv.id) out.push({ id: 'callpt:' + it.id, t: it.at, type: 'call_point', actor: it.by, team: false, payload: { call: c, item: it } });
      });
    });
    return out;
  }
  function callPointText(e) {
    var c = e.payload.call, it = e.payload.item;
    var what = it.kind === 'review' ? 'The whole review' : it.kind === 'metric' ? mTitle(it.metric) : (it.snapshot || {}).type === 'action' ? 'An action' : 'A comment';
    return (
      <span>
        <span className="mr-1.5 inline-block rounded-full px-2 text-[11px] font-medium" style={{ color: '#0b6e4f', background: '#e6f6ef', lineHeight: '18px' }}>Call notes</span>
        {what} was added to {link(callLabel(c), function () { openCallPage(c.id); })}{it.by ? ' by ' + it.by : ''}
        {c.status === 'held' ? <span style={{ color: C.muted }}> · {CALL_STATUS[it.status] ? CALL_STATUS[it.status].toLowerCase() : it.status} on the call</span> : null}
        {it.point ? <div className="text-xs" style={{ color: C.muted }}>“{it.point.length > 240 ? it.point.slice(0, 240) + '…' : it.point}”</div> : null}
      </span>
    );
  }
  // Under a comment or action that is on a call: which call, and its state.
  function callBadges(x) {
    var cs = callRefs.byEvent[x.id] || [];
    if (!cs.length) return null;
    return (
      <div className="mt-1 flex flex-wrap gap-1.5 text-xs">
        {cs.map(function (c) {
          return (
            <button key={c.id} type="button" onClick={function () { openCallPage(c.id); }} title="Open the call notes"
              className="inline-flex items-center gap-1 rounded-full px-2 hover:underline" style={{ color: '#0b6e4f', background: '#e6f6ef', lineHeight: '20px' }}>
              {callIcon()} {c.status === 'held' ? 'Raised on' : 'To raise on'} {callLabel(c)}
            </button>
          );
        })}
      </div>
    );
  }
  function callAddDialog() {
    var rv = W.reviews.filter(function (r) { return r.id === modal.review; })[0];
    function upd(k, v) { var n = Object.assign({}, modal); n[k] = v; setModal(n); }
    function close() { setModal(null); }
    if (!rv) return null;
    var fixedLlo = callLloOf(rv);
    var llo = fixedLlo || modal.llo;
    var planned = callsData.list.filter(function (c) { return c.status === 'planned' && c.llo === llo; });
    var target = modal.target === 'new' || !planned.some(function (c) { return String(c.id) === modal.target; }) ? 'new' : modal.target;
    function submit() {
      if (!llo) { toast('Choose the LLO', true); return; }
      var item = Object.assign({ item_id: newId(), review: rv.id, point: (modal.point || '').trim() }, modal.item);
      var made = target === 'new'
        ? callOp({ op: 'save', llo: llo, call_date: modal.new_date || null }).then(function (j) { return j && j.call ? j.call.id : null; })
        : Promise.resolve(Number(target));
      made.then(function (id) {
        if (!id) return null;
        return callOp({ op: 'add_item', id: id, item: item }, 'Added to the call notes').then(function (j) { if (j) setModal(null); });
      });
    }
    return dialog('Add to LLO call notes', (
      <div className="flex flex-col gap-3.5 text-sm">
        <p className="m-0" style={{ color: C.muted }}>
          From review #{rv.id} · {LEVEL_LABEL[rv.type]} <b style={{ color: C.fg, fontWeight: 500 }}>{rv.name}</b>.
          The call notes keep a copy of what this shows today and link back to the review. They are for Dimagi staff only.
        </p>
        {fixedLlo ? field('LLO', <div className="text-sm" style={{ color: C.fg }}>{lloName(fixedLlo)}</div>)
          : field('LLO', (
            <select value={modal.llo} onChange={function (ev) { var n = Object.assign({}, modal, { llo: ev.target.value, target: 'new' }); setModal(n); }} className={INPUT} style={{ height: 38 }}>
              <option value="">Choose the LLO…</option>
              {callsData.llos.map(function (l) { return <option key={l.key} value={l.key}>{l.name}</option>; })}
            </select>
          ))}
        {llo ? field('Call', (
          <select value={target} onChange={function (ev) { upd('target', ev.target.value); }} className={INPUT} style={{ height: 38 }}>
            {planned.map(function (c) { return <option key={c.id} value={String(c.id)}>{callLabel(c)} ({c.items.length} {c.items.length === 1 ? 'point' : 'points'})</option>; })}
            <option value="new">A new call…</option>
          </select>
        )) : null}
        {llo && target === 'new' ? field('Date of the new call (optional)', <input type="date" value={modal.new_date || ''} onChange={function (ev) { upd('new_date', ev.target.value); }} className={INPUT} style={{ height: 38 }} />) : null}
        {field('Point to raise', <textarea value={modal.point || ''} rows={4} onChange={function (ev) { upd('point', ev.target.value); }} className={INPUT + ' py-2'} placeholder="What to raise with the LLO" />)}
      </div>
    ), close, [
      <span key="c">{btn('Cancel', close)}</span>,
      <span key="s">{btn('Add to call', submit, { primary: true, disabled: busy || !llo })}</span>,
    ]);
  }

  // ── The LLO calls tab ─────────────────────────────────────────────────────────────
  function callsView() {
    if (openCall) return callPage();
    var list = callsData.list.filter(function (c) {
      return (!callF.llo || c.llo === callF.llo) && (callF.status === 'all' || c.status === callF.status);
    });
    return (
      <div className="flex flex-col gap-4">
        <div className="flex flex-wrap items-end justify-between gap-3">
          {pageHead('LLO calls', 'Notes for calls with LLOs. Add points from any review (the phone button on a comment, an action or a metric), then mark the call held: each discussed point is recorded on its review as Share feedback · Call with LLO. For Dimagi staff only.')}
          {btn('New call', function () { setModal({ kind: 'callNew', llo: callF.llo || '', call_date: '' }); }, { primary: true, disabled: busy })}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <select value={callF.llo} onChange={function (ev) { setCallF(Object.assign({}, callF, { llo: ev.target.value })); }} className={INPUT} style={{ height: 32 }} aria-label="LLO">
            <option value="">All LLOs</option>
            {callsData.llos.map(function (l) { return <option key={l.key} value={l.key}>{l.name}</option>; })}
          </select>
          {seg([['planned', 'Planned'], ['held', 'Held'], ['all', 'All']], callF.status, function (v) { setCallF(Object.assign({}, callF, { status: v })); }, 'Status')}
        </div>
        {callsData.status === 'error' ? note('Could not read the calls: ' + callsData.error, 'warn') : null}
        {panel(
          callsData.status !== 'ready' && !callsData.list.length
            ? <div className="p-5 text-center" style={{ color: C.hint }}>Reading the calls…</div>
            : !list.length ? <div className="p-5 text-center" style={{ color: C.hint }}>No calls here yet. Start one with New call, or add a point from a review.</div>
              : (
                <table className="w-full text-sm">
                  <thead>
                    <tr className="text-left text-xs" style={{ color: C.muted }}>
                      <th className="py-2 font-medium">Call</th><th className="py-2 font-medium">LLO</th><th className="py-2 font-medium">Date</th>
                      <th className="py-2 font-medium">Points</th><th className="py-2 font-medium">Status</th>
                    </tr>
                  </thead>
                  <tbody>
                    {list.map(function (c) {
                      var done = c.items.filter(function (i) { return i.status === 'discussed'; }).length;
                      return (
                        <tr key={c.id} className="cursor-pointer hover:bg-gray-50" style={{ borderTop: '1px solid ' + C.lineSoft }} onClick={function () { openCallPage(c.id); }}>
                          <td className="py-2.5">{link('#' + c.number + (c.title ? ' · ' + c.title : ''), function () { openCallPage(c.id); })}</td>
                          <td className="py-2.5" style={{ color: C.fg }}>{c.llo_name || lloName(c.llo)}</td>
                          <td className="py-2.5">{c.call_date ? fmtDate(d0(c.call_date)) : <span style={{ color: C.hint }}>Not set</span>}</td>
                          <td className="py-2.5">{c.items.length}{c.status === 'held' ? <span style={{ color: C.muted }}> · {done} discussed</span> : null}</td>
                          <td className="py-2.5">{pill(c.status === 'held' ? 'Held' : 'Planned', c.status === 'held' ? 'closed' : 'open')}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              )
        )}
      </div>
    );
  }

  function callNewDialog() {
    function upd(k, v) { var n = Object.assign({}, modal); n[k] = v; setModal(n); }
    function close() { setModal(null); }
    function submit() {
      if (!modal.llo) { toast('Choose the LLO', true); return; }
      callOp({ op: 'save', llo: modal.llo, call_date: modal.call_date || null }, 'Call created').then(function (j) { if (j && j.call) openCallPage(j.call.id); });
    }
    return dialog('New call', (
      <div className="flex flex-col gap-3.5 text-sm">
        {field('LLO', (
          <select value={modal.llo} onChange={function (ev) { upd('llo', ev.target.value); }} className={INPUT} style={{ height: 38 }}>
            <option value="">Choose the LLO…</option>
            {callsData.llos.map(function (l) { return <option key={l.key} value={l.key}>{l.name}</option>; })}
          </select>
        ))}
        {field('Date (optional)', <input type="date" value={modal.call_date || ''} onChange={function (ev) { upd('call_date', ev.target.value); }} className={INPUT} style={{ height: 38 }} />)}
      </div>
    ), close, [
      <span key="c">{btn('Cancel', close)}</span>,
      <span key="s">{btn('Create call', submit, { primary: true, disabled: busy || !modal.llo })}</span>,
    ]);
  }

  // ── One call ──────────────────────────────────────────────────────────────────────
  function callPage() {
    var c = callById(openCall);
    if (!c) {
      return callsData.status === 'ready'
        ? <div className="p-7 text-center" style={Object.assign({}, CARD, { color: C.hint })}>Call not found. {link('Back to LLO calls', function () { setOpenCall(null); })}</div>
        : <div className="p-7 text-center" style={Object.assign({}, CARD, { color: C.muted })}>Reading the call…</div>;
    }
    var held = c.status === 'held';
    var ed = callEdit && callEdit.id === c.id ? callEdit : { id: c.id, version: c.version, call_date: c.call_date || '', title: c.title, attendees: c.attendees, notes: c.notes, notes_doc_url: c.notes_doc_url || '' };
    var dirty = ed.call_date !== (c.call_date || '') || ed.title !== c.title || ed.attendees !== c.attendees || ed.notes !== c.notes || ed.notes_doc_url !== (c.notes_doc_url || '');
    function updEd(k, v) { var n = Object.assign({}, ed); n[k] = v; setCallEdit(n); }
    function saveHeader() {
      callOp({ op: 'save', id: c.id, version: c.version, call_date: ed.call_date || null, title: ed.title, attendees: ed.attendees, notes: ed.notes, notes_doc_url: (ed.notes_doc_url || '').trim() }, 'Call saved')
        .then(function (j) { if (j) setCallEdit(null); });
    }
    function edOf(it) { return itemEdits[it.id] || { point: it.point, outcome: it.outcome }; }
    function updItem(it, k, v) { var n = Object.assign({}, itemEdits); n[it.id] = Object.assign({}, edOf(it)); n[it.id][k] = v; setItemEdits(n); }
    function saveItem(it, extra) {
      var e = edOf(it), change = Object.assign({ id: it.id }, extra || {});
      if (e.point !== it.point) change.point = e.point;
      if (e.outcome !== it.outcome) change.outcome = e.outcome;
      if (Object.keys(change).length === 1) return;
      callOp({ op: 'update_item', id: c.id, item: change }).then(function (j) {
        if (j) setItemEdits(function (prev) { var n = Object.assign({}, prev); delete n[it.id]; return n; });
      });
    }
    // The agenda: the LLO's own review first, then each review under it, then points typed on the call.
    var groups = [], byKey = {};
    c.items.forEach(function (it) {
      var k = it.review != null ? 'r' + it.review : 'typed';
      if (!byKey[k]) { byKey[k] = { key: k, review: it.review, name: it.entity_name, type: it.entity_type, items: [] }; groups.push(byKey[k]); }
      byKey[k].items.push(it);
    });
    var ORDER = { llo: 0, opportunity: 1, flw: 2, program: 3 };
    groups.sort(function (a, b) {
      if (a.key === 'typed' || b.key === 'typed') return a.key === 'typed' ? 1 : -1;
      return ((ORDER[a.type] == null ? 9 : ORDER[a.type]) - (ORDER[b.type] == null ? 9 : ORDER[b.type])) || String(a.name).localeCompare(String(b.name));
    });
    var movable = c.items.filter(function (i) { return i.status !== 'discussed'; });
    var drafts = callDrafts[c.id] || null;
    function draftOf(it) { return drafts && drafts.points ? drafts.points[String(it.id)] || null : null; }
    function dropDraft(ids) {
      setCallDrafts(function (prev) {
        var d = prev[c.id];
        if (!d) return prev;
        var pts = Object.assign({}, d.points);
        ids.forEach(function (id) { delete pts[String(id)]; });
        var n = Object.assign({}, prev); n[c.id] = Object.assign({}, d, { points: pts }); return n;
      });
    }
    function useDraft(it) {
      var d = draftOf(it);
      if (!d) return;
      callOp({ op: 'update_item', id: c.id, item: { id: it.id, status: d.status, outcome: d.outcome } }, 'Draft used').then(function (j) {
        if (!j) return;
        dropDraft([it.id]);
        setItemEdits(function (prev) { var n = Object.assign({}, prev); delete n[it.id]; return n; });
      });
    }
    function useAllDrafts() {
      var use = c.items.filter(function (it) { return draftOf(it); });
      if (!use.length) return;
      save(use.map(function (it) { var d = draftOf(it); return ['calls/', { op: 'update_item', id: c.id, item: { id: it.id, status: d.status, outcome: d.outcome } }]; }),
        use.length + (use.length === 1 ? ' draft used' : ' drafts used')).then(function (j) {
        if (j && j.calls) setCallsData(function (prev) { return Object.assign({}, prev, { status: 'ready', list: j.calls, error: null }); });
        if (j) { dropDraft(use.map(function (it) { return it.id; })); setItemEdits({}); }
      });
    }
    function importNotes() {
      callOp({ op: 'import_notes', id: c.id }).then(function (j) {
        if (!j || !j.drafts) return;
        var n = Object.keys(j.drafts.points || {}).length;
        setCallDrafts(function (prev) { var x = Object.assign({}, prev); x[c.id] = j.drafts; return x; });
        toast('Drafted ' + n + (n === 1 ? ' point' : ' points') + ' from ' + (j.drafts.doc_name || 'the notes') + '. Check each one before using it.');
      });
    }
    function draftBox(it) {
      var d = draftOf(it);
      if (!d) return null;
      return (
        <div className="flex flex-col gap-1.5 rounded-md px-2.5 py-2 text-[13px]" style={{ background: '#f3f0ff', border: '1px solid #ddd6fe' }}>
          <div className="text-xs font-medium" style={{ color: '#5b21b6' }}>From the Gemini notes · {d.status === 'discussed' ? 'Discussed' : 'Not mentioned'}</div>
          {d.outcome ? <div style={{ color: C.text }}>{d.outcome}</div> : null}
          <div className="flex gap-2">
            {btn('Use this', function () { useDraft(it); }, { small: true, primary: true, disabled: busy })}
            {btn('Dismiss', function () { dropDraft([it.id]); }, { small: true })}
          </div>
        </div>
      );
    }

    function snapshotView(it) {
      var s = it.snapshot || {};
      if (it.kind === 'metric') {
        return (
          <div className="flex flex-wrap items-center gap-1.5 text-xs">
            {stateChip(s.state || 'na', (s.label ? String(s.label).replace(/ \(last 28 days\)$/, '') : it.metric) + (s.value != null ? ': ' + fmtVal(it.metric, s.value) : ''))}
            <span style={{ color: C.muted }}>{s.week ? 'week to ' + fmtDate(d0(s.week)) : ''}{s.n != null ? ' · n=' + s.n : ''}</span>
          </div>
        );
      }
      if (it.kind === 'review') {
        return (
          <div className="flex flex-col gap-1 text-xs">
            <div style={{ color: C.muted }}>Whole review{s.week ? ' · week to ' + fmtDate(d0(s.week)) : ''}{s.last_action ? ' · last action ' + actLabel(s.last_action.action) + (s.last_action.at ? ' on ' + fmtDate(s.last_action.at) : '') : ' · no action yet'}</div>
            <div className="flex flex-wrap gap-1.5">
              {(s.metrics || []).map(function (r) {
                var label = String(r.label || r.metric).replace(/ \(last 28 days\)$/, '') + (r.value != null ? ': ' + fmtVal(r.metric, r.value) : '') + (r.runs > 1 ? ' · ' + r.runs + ' runs' : '');
                return <span key={r.metric} style={{ opacity: r.detail ? 0.75 : 1 }}>{stateChip(r.state || 'na', (r.detail ? '↳ ' : '') + label)}</span>;
              })}
            </div>
          </div>
        );
      }
      if (it.kind === 'event') {
        return (
          <div className="rounded-md px-2.5 py-1.5 text-[13px]" style={{ background: '#f9fafb', borderLeft: '3px solid ' + C.line, color: C.text }}>
            <div className="text-xs" style={{ color: C.hint }}>{s.type === 'action' ? 'Action · ' + actLabel(s.action) : 'Comment'} · {s.by || 'Staff'}{s.at ? ' · ' + fmtDT(s.at) : ''}</div>
            {s.text ? formatted(s.text) : null}
          </div>
        );
      }
      return null;
    }
    function itemRow(it) {
      var e = edOf(it);
      return (
        <li key={it.id} className="flex flex-col gap-2 py-3" style={{ borderTop: '1px solid ' + C.lineSoft }}>
          {snapshotView(it)}
          {held ? (
            <div className="flex flex-col gap-1 text-sm">
              {it.point ? <div><span className="text-xs" style={{ color: C.muted }}>Point: </span>{it.point}</div> : null}
              <div className="flex flex-wrap items-center gap-2">
                {pill(CALL_STATUS[it.status] || it.status, it.status === 'discussed' ? 'improved' : 'closed')}
                {it.recorded_event_id && it.review != null ? <span className="text-xs" style={{ color: C.muted }}>Recorded on {link('review #' + it.review, function () { openReviewFromCall(it.review); })}</span> : null}
              </div>
              {it.outcome ? <div><span className="text-xs" style={{ color: C.muted }}>What was said: </span>{it.outcome}</div> : null}
            </div>
          ) : (
            <div className="flex flex-col gap-2">
              {draftBox(it)}
              <textarea value={e.point} rows={2} aria-label="Point to raise" placeholder="Point to raise" className={INPUT + ' py-1.5'}
                onChange={function (ev) { updItem(it, 'point', ev.target.value); }} onBlur={function () { saveItem(it); }} />
              <div className="flex flex-wrap items-center justify-between gap-2">
                {seg([['to_discuss', 'To discuss'], ['discussed', 'Discussed'], ['not_covered', 'Not covered']], it.status, function (v) { saveItem(it, { status: v }); }, 'Status')}
                <button type="button" className="text-xs hover:underline" style={{ color: '#991b1b' }} disabled={busy}
                  onClick={function () { callOp({ op: 'remove_item', id: c.id, item: { id: it.id } }, 'Point removed'); }}>Remove</button>
              </div>
              {it.status !== 'to_discuss' ? (
                <textarea value={e.outcome} rows={2} aria-label="What was said" placeholder="What was said (recorded on the review when the call is marked held)" className={INPUT + ' py-1.5'}
                  onChange={function (ev) { updItem(it, 'outcome', ev.target.value); }} onBlur={function () { saveItem(it); }} />
              ) : null}
            </div>
          )}
        </li>
      );
    }

    return (
      <div className="flex flex-col gap-4">
        <div className="text-[13px]" style={{ color: C.muted }}>{link('LLO calls', function () { setOpenCall(null); setCallEdit(null); })} / Call #{c.number}</div>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2.5">
            {pill('LLO', 'level')}
            <h1 style={H1}>{c.llo_name || lloName(c.llo)}</h1>
            <span className="text-sm" style={{ color: C.muted }}>Call #{c.number}{c.call_date ? ' · ' + fmtDate(d0(c.call_date)) : ''}</span>
            {pill(held ? 'Held' : 'Planned', held ? 'closed' : 'open')}
          </div>
          <div className="flex flex-wrap gap-2">
            {movable.length ? btn('Move points to another call', function () {
              var ids = {}; c.items.forEach(function (i) { if (i.status !== 'discussed') ids[i.id] = true; });
              setModal({ kind: 'callCarry', id: c.id, picked: ids, to: 'new', new_date: '' });
            }, { disabled: busy }) : null}
            {!held ? btn('Mark call held', function () { setModal({ kind: 'callHeld', id: c.id, call_date: c.call_date || '' }); }, { primary: true, disabled: busy || dirty }) : null}
          </div>
        </div>
        {held ? note(<span>Held{c.held_by ? ' · marked by ' + c.held_by : ''}{c.held_at ? ' on ' + fmtDT(c.held_at) : ''}. Discussed points were recorded on their reviews as Share feedback · Call with LLO.</span>) : null}

        {panel(
          <div className="flex flex-col gap-3">
            <div className="grid gap-3" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))' }}>
              {field('Date', <input type="date" value={ed.call_date || ''} onChange={function (ev) { updEd('call_date', ev.target.value); }} className={INPUT} style={{ height: 36 }} />)}
              {field('Title', <input type="text" value={ed.title || ''} placeholder="e.g. Weekly check-in" onChange={function (ev) { updEd('title', ev.target.value); }} className={INPUT} style={{ height: 36 }} />)}
              {field('Attendees', <input type="text" value={ed.attendees || ''} placeholder="Who was on the call" onChange={function (ev) { updEd('attendees', ev.target.value); }} className={INPUT} style={{ height: 36 }} />)}
            </div>
            {field('Gemini notes (link to the Google Doc)', <input type="url" value={ed.notes_doc_url || ''} placeholder="https://docs.google.com/document/d/…" onChange={function (ev) { updEd('notes_doc_url', ev.target.value); }} className={INPUT} style={{ height: 36 }} />)}
            <div className="flex flex-col gap-1 text-xs font-medium" style={{ color: C.muted }}>
              Notes
              <RichTextEditor rteId={'call-notes-' + c.id} value={ed.notes || ''} onChange={function (v) { updEd('notes', v); }} onSubmit={saveHeader} disabled={busy}
                placeholder="Anything else from the call" ariaLabel="Call notes" minHeight={72} />
            </div>
            {dirty ? (
              <div className="flex justify-end gap-2">
                {btn('Discard', function () { setCallEdit(null); })}
                {btn('Save', saveHeader, { primary: true, disabled: busy })}
              </div>
            ) : null}
          </div>
        )}

        {panel(
          <div>
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <h2 style={H2}>Points to raise · {c.items.length}</h2>
              {!held ? <span className="text-xs" style={{ color: C.hint }}>Add more from any review with the phone button on a comment, an action or a metric.</span> : null}
            </div>
            {!held ? importBar(c, dirty, drafts, importNotes, useAllDrafts) : null}
            {!groups.length ? <p className="mt-3 text-sm" style={{ color: C.hint }}>No points yet.</p> : null}
            {groups.map(function (g) {
              return (
                <div key={g.key} className="mt-4">
                  <div className="flex flex-wrap items-center gap-2 text-sm">
                    {g.key === 'typed' ? <b style={{ color: C.fg, fontWeight: 500 }}>Other points</b> : (
                      <span>{pill(LEVEL_LABEL[g.type] || g.type, 'level')} <b style={{ color: C.fg, fontWeight: 500 }}>{g.name}</b>{' '}
                        {link('review #' + g.review, function () { openReviewFromCall(g.review); })}</span>
                    )}
                  </div>
                  <ul>{g.items.map(itemRow)}</ul>
                </div>
              );
            })}
            {!held && drafts && (drafts.other_topics || []).length ? otherTopics(c, drafts) : null}
            {!held ? typedPointForm(c) : null}
          </div>
        )}
      </div>
    );
  }
  // Gemini notes: import drafts for the call's points (the Doc is read, nothing is kept but its link).
  function importBar(c, dirty, drafts, importNotes, useAllDrafts) {
    var reader = callsData.driveReader;
    var waiting = drafts && drafts.points ? Object.keys(drafts.points).length : 0;
    return (
      <div className="mt-3 flex flex-col gap-2 rounded-lg px-3 py-2.5 text-[13px]" style={{ background: C.infoBg, color: C.infoText }}>
        {!c.notes_doc_url ? (
          <span>Took Gemini notes on the call? Paste the link to the notes Doc above and save, then import them here to draft what was said for each point.</span>
        ) : (
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span>
              {waiting ? <b>{waiting} {waiting === 1 ? 'draft' : 'drafts'} from {drafts.doc_name || 'the Gemini notes'}: check each one before using it. </b> : null}
              Labs reads the Doc only when you import, and keeps only its link.
              {reader ? <span> Share the Doc with <b style={{ wordBreak: 'break-all' }}>{reader}</b> (Viewer) first.</span> : null}
            </span>
            <span className="flex gap-2">
              {waiting ? btn('Use all drafts', useAllDrafts, { disabled: busy }) : null}
              {btn(waiting ? 'Import again' : 'Import from Gemini notes', importNotes, { primary: true, disabled: busy || dirty || !c.items.length, title: dirty ? 'Save the call first' : !c.items.length ? 'Add points first' : '' })}
            </span>
          </div>
        )}
      </div>
    );
  }
  function otherTopics(c, drafts) {
    return (
      <div className="mt-4 rounded-lg px-3 py-2.5 text-[13px]" style={{ background: '#f3f0ff', border: '1px solid #ddd6fe' }}>
        <div className="text-xs font-medium" style={{ color: '#5b21b6' }}>Also discussed, not on the agenda (from the Gemini notes)</div>
        <ul className="mt-1 flex flex-col gap-1">
          {drafts.other_topics.map(function (t, i) {
            return (
              <li key={i} className="flex flex-wrap items-center justify-between gap-2">
                <span style={{ color: C.text }}>{t}</span>
                {btn('Add as point', function () {
                  callOp({ op: 'add_item', id: c.id, item: { item_id: newId(), kind: 'point', point: t } }, 'Point added').then(function (j) {
                    if (j) setCallDrafts(function (prev) { var d = prev[c.id]; if (!d) return prev; var x = Object.assign({}, prev); x[c.id] = Object.assign({}, d, { other_topics: d.other_topics.filter(function (o, k) { return k !== i; }) }); return x; });
                  });
                }, { small: true, disabled: busy })}
              </li>
            );
          })}
        </ul>
      </div>
    );
  }
  function typedPointForm(c) {
    var v = (itemEdits['new:' + c.id] || {}).point || '';
    function set(x) { var n = Object.assign({}, itemEdits); n['new:' + c.id] = { point: x }; setItemEdits(n); }
    function add() {
      if (!v.trim()) return;
      callOp({ op: 'add_item', id: c.id, item: { item_id: newId(), kind: 'point', point: v.trim() } }, 'Point added').then(function (j) { if (j) set(''); });
    }
    return (
      <div className="mt-4 flex flex-wrap items-center gap-2" style={{ borderTop: '1px solid ' + C.lineSoft, paddingTop: 12 }}>
        <input type="text" value={v} placeholder="Add a point not tied to a review" aria-label="New point" className={INPUT} style={{ height: 36, flex: '1 1 280px' }}
          onChange={function (ev) { set(ev.target.value); }} onKeyDown={function (ev) { if (ev.key === 'Enter') { ev.preventDefault(); add(); } }} />
        {btn('Add point', add, { disabled: busy || !v.trim() })}
      </div>
    );
  }

  function callHeldDialog() {
    var c = callById(modal.id);
    function close() { setModal(null); }
    if (!c) return null;
    var discussed = c.items.filter(function (i) { return i.status === 'discussed' && i.review != null; });
    var nums = discussed.map(function (i) { return i.review; }).filter(function (n, i, a) { return a.indexOf(n) === i; });
    var open = c.items.filter(function (i) { return i.status === 'to_discuss'; }).length;
    function submit() {
      if (!modal.call_date) { toast('Give the date the call took place', true); return; }
      callOp({ op: 'held', id: c.id, version: c.version, call_date: modal.call_date }, nums.length ? 'Call held · recorded on ' + nums.length + (nums.length === 1 ? ' review' : ' reviews') : 'Call held')
        .then(function (j) { if (j) setModal(null); });
    }
    return dialog('Mark call #' + c.number + ' held', (
      <div className="flex flex-col gap-3 text-sm">
        {field('Date of the call', <input type="date" value={modal.call_date || ''} onChange={function (ev) { setModal(Object.assign({}, modal, { call_date: ev.target.value })); }} className={INPUT} style={{ height: 38 }} />)}
        {nums.length
          ? <p className="m-0">Records <b>Share feedback · Call with LLO</b> on {nums.length === 1 ? 'review' : 'reviews'} {nums.map(function (n) { return '#' + n; }).join(', ')}, with the date and what was said.</p>
          : <p className="m-0" style={{ color: C.muted }}>No point from a review is marked discussed, so nothing is recorded on a review.</p>}
        {open ? note(open + (open === 1 ? ' point is' : ' points are') + ' still “To discuss”. They stay on this call; you can move them to another call afterwards.', 'warn') : null}
        <p className="m-0 text-xs" style={{ color: C.muted }}>A held call takes no more points, and its points can no longer be changed.</p>
      </div>
    ), close, [
      <span key="c">{btn('Cancel', close)}</span>,
      <span key="s">{btn('Mark held', submit, { primary: true, disabled: busy || !modal.call_date })}</span>,
    ]);
  }

  function callCarryDialog() {
    var c = callById(modal.id);
    function close() { setModal(null); }
    if (!c) return null;
    var movable = c.items.filter(function (i) { return i.status !== 'discussed'; });
    var others = callsData.list.filter(function (x) { return x.status === 'planned' && x.llo === c.llo && x.id !== c.id; });
    var picked = movable.filter(function (i) { return modal.picked[i.id]; }).map(function (i) { return i.id; });
    function toggle(id) { var p = Object.assign({}, modal.picked); p[id] = !p[id]; setModal(Object.assign({}, modal, { picked: p })); }
    function submit() {
      if (!picked.length) { toast('Choose the points to move', true); return; }
      var body = { op: 'carry', id: c.id, items: picked };
      if (modal.to === 'new') body.new_call_date = modal.new_date || null; else body.to = Number(modal.to);
      callOp(body, 'Points moved').then(function (j) { if (j && j.call) openCallPage(j.call.id); });
    }
    return dialog('Move points to another call', (
      <div className="flex flex-col gap-3 text-sm">
        <p className="m-0" style={{ color: C.muted }}>The points are copied to the other call with {c.llo_name || lloName(c.llo)} and stay on this one as they are.</p>
        <ul className="flex flex-col gap-1.5">
          {movable.map(function (i) {
            return (
              <li key={i.id}>
                <label className="flex items-start gap-2">
                  <input type="checkbox" checked={!!modal.picked[i.id]} onChange={function () { toggle(i.id); }} style={{ marginTop: 3 }} />
                  <span>{i.point || (i.snapshot || {}).text || (i.snapshot || {}).label || 'Point'}{i.entity_name ? <span className="text-xs" style={{ color: C.muted }}> · {i.entity_name}</span> : null}</span>
                </label>
              </li>
            );
          })}
        </ul>
        {field('Move to', (
          <select value={modal.to} onChange={function (ev) { setModal(Object.assign({}, modal, { to: ev.target.value })); }} className={INPUT} style={{ height: 38 }}>
            {others.map(function (x) { return <option key={x.id} value={String(x.id)}>{callLabel(x)}</option>; })}
            <option value="new">A new call…</option>
          </select>
        ))}
        {modal.to === 'new' ? field('Date of the new call (optional)', <input type="date" value={modal.new_date || ''} onChange={function (ev) { setModal(Object.assign({}, modal, { new_date: ev.target.value })); }} className={INPUT} style={{ height: 38 }} />) : null}
      </div>
    ), close, [
      <span key="c">{btn('Cancel', close)}</span>,
      <span key="s">{btn('Move ' + picked.length + (picked.length === 1 ? ' point' : ' points'), submit, { primary: true, disabled: busy || !picked.length })}</span>,
    ]);
  }
