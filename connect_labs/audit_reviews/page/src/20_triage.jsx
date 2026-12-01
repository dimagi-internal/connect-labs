
  // ── Triage ──────────────────────────────────────────────────────────────────────
  // What "n" counts for a metric, read from the registry's definition sentence (the same text KC Pulse shows):
  // the part after "as a percentage of" / "divided by", or what a mean or count is taken over.
  function nMeaning(id) {
    var st = defCache[id];
    var e = st && st.status === 'ready' ? st.entry : null;
    var en = e && e.english;
    var def = String((en && typeof en === 'object' ? en.definition : en) || '').replace(/\s*Shown only when[\s\S]*$/, '').trim();
    if (!def) return null;
    var base = (def.match(/, (?:as a percentage of|divided by) ([\s\S]*)$/) || [])[1] ||
      (def.match(/ over ([a-z][\s\S]*)$/i) || [])[1] || def;
    base = base.replace(/ \([^()\s]*\)\.?$/, '').replace(/\.$/, '');
    var noun = (base.match(/^(?:the )?(?:number|sum) of (?:n )?([a-z][a-z ]*?) (?:where|over)\b/i) ||
      base.match(/^(?:the )?(?:number|sum) of (?:n )?([a-z][a-z ]*)$/i) || base.match(/^([a-z][a-z ]*?) where\b/i) || [])[1];
    return { noun: noun || (e.entity && e.entity.plural) || null, base: base, plain: (en && en.plain) || (e.meta && e.meta.plain) || e.plain || '' };
  }
  function nTip(id, n) {
    var x = nMeaning(id);
    if (!x) return 'n = ' + n + ': the number of cases this figure is calculated over. (Reading the registry definition…)';
    return 'n = ' + n + ': the number of ' + (x.noun || 'cases') + ' this figure is calculated over.' + (x.plain ? '\n\n' + x.plain : '');
  }
  // Read the definitions of the metrics Triage names, in one call, so the n tooltips are ready on hover.
  var triageMetricIds = (W && tab === 'triage') ? Object.keys(triagePending().reduce(function (a, p) {
    (p.metrics || []).forEach(function (m) { a[m] = 1; }); return a;
  }, {})).sort().join(',') : '';
  React.useEffect(function () {
    if (!triageMetricIds) return;
    var want = triageMetricIds.split(',').filter(function (id) { return !defCache[id] || defCache[id].status === 'error'; });
    if (!want.length) return;
    fetch(defUrl(want.join(',')), { credentials: 'same-origin' })
      .then(function (r) { return r.json().catch(function () { return {}; }); })
      .then(function (j) {
        var got = {};
        (j.indicators || []).forEach(function (e) { var id = e.indicator || e.id || e.measure; if (id) got[id] = e; });
        setDefCache(function (prev) {
          var n = Object.assign({}, prev);
          want.forEach(function (id) {
            var e = got[id] || (want.length === 1 ? (j.indicators || [])[0] : null);
            if (e && !(n[id] && n[id].status === 'ready')) n[id] = { status: 'ready', entry: e };
          });
          return n;
        });
      })
      .catch(function () { /* the tooltips fall back to a generic line */ });
  }, [triageMetricIds]);
  var sCollapsed = React.useState({});      // Triage sections folded away, by level
  var collapsed = sCollapsed[0], setCollapsed = sCollapsed[1];
  // Plain-language reason for a proposal, from the metrics that moved.
  function reasonLines(p) {
    var cls = p.cls;
    if (cls === 'close') return [<span key="c">Every metric under review green for {W.CFG.closeAfter} consecutive runs.</span>];
    var want = cls === 'improved' ? BETTER : cls === 'open' ? WORSE.concat(NEGATIVE) : WORSE;
    var ms = p.metrics.filter(function (m) { return want.indexOf((p.changes[m] || {}).change) >= 0 || (p.added || []).indexOf(m) >= 0; });
    return (ms.length ? ms : p.metrics).slice(0, 3).map(function (m) {
      var c = p.changes[m] || {};
      var h = histAt(p.ent, m, p.ri);
      var from = c.prev ? (STATE_LABEL[c.prev] || c.prev).toLowerCase() : null;
      return (
        <div key={m} style={{ lineHeight: '28px' }}>
          <b style={{ color: C.fg, fontWeight: 500 }}>{M(m)}</b> {from ? 'went from ' + from + ' to' : 'is'} {stateChip(c.state)}
          {h && h.value != null ? <span style={{ color: C.muted }}> ({fmtVal(m, h.value)},{' '}
            <span title={nTip(m, h.n)} style={{ textDecoration: 'underline dotted', textUnderlineOffset: 3, cursor: 'help' }}>n={h.n}</span>)</span> : null}
        </div>
      );
    });
  }
  function confirmTriage(kind, note) {
    var rows = triageShown().filter(function (p) { return !unpicked[p.ent]; });
    if (!rows.length) return;
    // "Not this week" first asks why (required when a new review is among them), then saves.
    if (kind === 'dismiss' && note == null) {
      setModal({ kind: 'dismiss', n: rows.length, newOnes: rows.filter(function (p) { return p.cls === 'open'; }).length, note: '' });
      return;
    }
    var allShown = rows.length === triageShown().length;
    var decisions = rows.map(function (p) {
      if (kind === 'dismiss') return { kind: 'dismiss', entity: p.ent, note: note };
      return p.cls === 'open' ? { kind: 'open', entity: p.ent } : { kind: 'close', entity: p.ent, status: 'closed_improved' };
    });
    var before = {};
    W.reviews.forEach(function (r) { before[r.id] = r.status; });
    var ri = W.latestRi;
    save([['decisions/', { run_id: Number(W.runs[ri].run_id), decisions: decisions }]]).then(function (j) {
      if (!j) return;
      setUnpicked({});
      if (kind === 'dismiss') {
        if (allShown) { setTF(TF0); setPropFilter('all'); }
        toast('Set aside ' + rows.length + ' for this week' + (allShown ? '; filters cleared' : ''));
        return;
      }
      var after = (j.world && j.world.reviews) || [];
      var nums = {};
      var opened = 0, updated = 0;
      after.forEach(function (r) {
        if (before[r.id] == null) { nums[r.id] = 'open'; opened++; }
        else if (before[r.id] === 'open' && r.status !== 'open') { nums[r.id] = 'close'; updated++; }
      });
      if (rows.length === 1 && Object.keys(nums).length === 1) {
        toast(opened ? 'Review opened' : 'Review closed');
        go('reviews'); openReview(Number(Object.keys(nums)[0]));
        return;
      }
      toast(opened + ' opened · ' + updated + ' updated');
      setLastConfirmed({ ri: ri, opened: opened, updated: updated, nums: nums });
      go('reviews', { view: 'confirmed', status: 'all' });
      setQueueLimit(200);
    });
  }
  // The filters as they apply: a level, LLO or metric nothing is waiting for any more (all set aside, say)
  // is dropped, so it never hides everything while its list no longer offers it.
  function activeTF() {
    var pend = triagePending(), f = Object.assign({}, TF);
    if (f.level && !pend.some(function (p) { return entOf(p.ent).type === f.level; })) f.level = '';
    if (f.llo && !pend.some(function (p) { return lloOf(entOf(p.ent)) === f.llo; })) f.llo = '';
    if (f.metric && !pend.some(function (p) { return (p.metrics || []).indexOf(f.metric) >= 0; })) f.metric = '';
    return f;
  }
  function triageMatches(p) {
    var e = entOf(p.ent), F = activeTF();
    var q = F.q.trim().toLowerCase();
    return (!F.level || e.type === F.level) &&
      (!F.llo || lloOf(e) === F.llo) &&
      (!F.metric || (p.metrics || []).indexOf(F.metric) >= 0) &&
      (!q || (String(e.name) + ' ' + String(e.username || '') + ' ' + lloOf(e)).toLowerCase().indexOf(q) >= 0);
  }
  function triageShown() {
    return triagePending().filter(function (p) { return (propFilter === 'all' || p.cls === propFilter) && triageMatches(p); });
  }
  function triage() {
    var all = W.latestProposals;
    var pend = triagePending();
    var nOpen = pend.filter(function (p) { return p.cls === 'open'; }).length;
    var nClose = pend.filter(function (p) { return p.cls === 'close'; }).length;
    var autoN = all.filter(function (p) { return p.auto && p.cls === 'nochange'; }).length;
    var autoI = all.filter(function (p) { return p.auto && p.cls === 'improved'; }).length;
    var autoW = all.filter(function (p) { return p.auto && p.cls === 'worsened'; }).length;
    var autoS = all.filter(function (p) { return p.auto && p.cls === 'stuck'; }).length;
    var shown = triageShown();
    var picked = shown.filter(function (p) { return !unpicked[p.ent]; }).length;
    var AF = activeTF();
    var filtered = !!(AF.level || AF.llo || AF.metric || AF.q.trim() || propFilter !== 'all');
    var tLlos = Object.keys(pend.reduce(function (a, p) { var l = lloOf(entOf(p.ent)); if (l) a[l] = 1; return a; }, {})).sort();
    var tMetrics = Object.keys(pend.reduce(function (a, p) { (p.metrics || []).forEach(function (m) { a[m] = 1; }); return a; }, {}))
      .sort(function (a, b) { return mTitle(a).localeCompare(mTitle(b)); });
    function tsel(key, opts) {
      return (
        <select value={AF[key]} onChange={function (ev) { var n = Object.assign({}, AF); n[key] = ev.target.value; setTF(n); }} className={INPUT} style={{ height: 38 }}>
          {opts.map(function (o) { return <option key={o[0]} value={o[0]}>{o[1]}</option>; })}
        </select>
      );
    }
    var ver = W.versions[0];
    function row(p) {
      var e = entOf(p.ent);
      var on = !unpicked[p.ent];
      return (
        <tr key={p.ent} className="align-top" style={{ borderTop: '1px solid ' + C.lineSoft }}>
          <td className="px-2.5 py-2">
            <input type="checkbox" checked={on} aria-label={'Select ' + e.name}
              onChange={function () { var n = Object.assign({}, unpicked); if (on) n[p.ent] = true; else delete n[p.ent]; setUnpicked(n); }} />
          </td>
          <td className="px-2.5 py-2">{pill(CLS_LABEL[p.cls] || p.cls, p.cls === 'open' ? 'open' : 'close')}</td>
          <td className="px-2.5 py-2">
            <b style={{ color: C.fg, fontWeight: 500 }}>{e.name}</b>
            {e.type === 'flw' ? <div className="text-xs" style={{ color: C.muted }}>{e.llo}</div> : null}
          </td>
          <td className="px-2.5 py-2">
            {reasonLines(p)}
            {(p.added || []).length ? <div className="text-xs" style={{ color: C.muted }}>Adds {p.added.map(mTitle).join(', ')} to the review</div> : null}
          </td>
        </tr>
      );
    }
    function section(l) {
      var xs = shown.filter(function (p) { return entOf(p.ent).type === l; });
      if (!xs.length) return null;
      xs.sort(function (a, b) { return String(lloOf(entOf(a.ent))).localeCompare(lloOf(entOf(b.ent))) || String(entOf(a.ent).name).localeCompare(entOf(b.ent).name); });
      var nNew = xs.filter(function (p) { return p.cls === 'open'; }).length;
      var nCl = xs.length - nNew;
      var nOn = xs.filter(function (p) { return !unpicked[p.ent]; }).length;
      var shut = !!collapsed[l];
      var what = [];
      if (nNew || !nCl) what.push(nNew + ' recommended new audit review' + (nNew === 1 ? '' : 's') + ' at ' + (l === 'program' ? 'program' : LEVEL_LABEL[l]) + ' level');
      if (nCl) what.push(nCl + ' ready to close');
      var allOn = nOn === xs.length, someOn = nOn > 0 && !allOn;
      // Tick or untick every row of this level that the filters show.
      function setAll(on) {
        var n = Object.assign({}, unpicked);
        xs.forEach(function (p) { if (on) delete n[p.ent]; else n[p.ent] = true; });
        setUnpicked(n);
      }
      function toggle() { var n = Object.assign({}, collapsed); n[l] = !shut; setCollapsed(n); }
      return (
        <div key={l} className="flex flex-col gap-2">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2" style={{ marginTop: 6 }}>
            <button type="button" aria-expanded={!shut} aria-label={(shut ? 'Expand ' : 'Collapse ') + LEVEL_LABEL[l]} onClick={toggle}
              title={shut ? 'Show these rows' : 'Hide these rows'} className="inline-flex items-center justify-center"
              style={{ width: 20, height: 20, padding: 0, border: 'none', background: 'transparent', color: C.indigo }}>
              <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"
                style={{ transform: shut ? 'rotate(-90deg)' : 'none', transition: 'transform .15s' }}>
                <path d="M6 9l6 6 6-6" />
              </svg>
            </button>
            <span style={Object.assign({}, H3, { fontSize: 15 })}>{LEVEL_LABEL[l]}</span>
            <span className="text-[13px]" style={{ color: C.muted }}>{what.join(' · ')}</span>
          </div>
          {shut ? null : (
            <div className="overflow-x-auto" style={{ border: '1px solid #e2e8f0', borderRadius: 8, background: '#fff' }}>
              <table className="w-full text-[13.5px]" style={{ tableLayout: 'fixed', minWidth: 640 }}>
                <colgroup><col style={{ width: 40 }} /><col style={{ width: 160 }} /><col style={{ width: '26%' }} /><col /></colgroup>
                <thead><tr className="text-left text-xs" style={{ background: C.th, color: C.muted }}>
                  <th className="px-2.5 py-2 font-medium">
                    <input type="checkbox" data-select-all={l} checked={allOn} aria-label={'Select all ' + LEVEL_LABEL[l] + ' rows'}
                      ref={function (el) { if (el) el.indeterminate = someOn; }} onChange={function () { setAll(!allOn); }} />
                  </th><th className="px-2.5 py-2 font-medium">Recommendation</th>
                  <th className="px-2.5 py-2 font-medium">Entity</th><th className="px-2.5 py-2 font-medium">Why</th>
                </tr></thead>
                <tbody>{xs.map(row)}</tbody>
              </table>
            </div>
          )}
        </div>
      );
    }
    return (
      <div className="flex flex-col gap-4">
        {pageHead('Triage this week’s run')}
        {stats([
          stat('Open new', nOpen, 'a new review would open'),
          stat('Ready to close', nClose, 'green ' + W.CFG.closeAfter + '+ runs'),
        ])}
        <div className="flex flex-col gap-3 p-4" style={CARD}>
        <div className="flex flex-wrap items-end gap-3">
          {field('Search', <input type="text" value={TF.q} placeholder="Name" onChange={function (ev) { setTF(Object.assign({}, TF, { q: ev.target.value })); }} className={INPUT} style={{ height: 38 }} />)}
          {field('Level', tsel('level', [['', 'All']].concat(LEVELS.filter(function (l) { return pend.some(function (p) { return entOf(p.ent).type === l; }); }).map(function (l) { return [l, LEVEL_LABEL[l]]; }))))}
          {field('LLO', tsel('llo', [['', 'All']].concat(tLlos.map(function (l) { return [l, l]; }))))}
          {field('Metric', tsel('metric', [['', 'All']].concat(tMetrics.map(function (m) { return [m, mTitle(m)]; }))))}
          <span className="pb-2.5 text-xs" style={{ color: C.muted }}>
            {filtered ? <span>Showing {shown.length} of {pend.length} · {link('Clear filters', function () { setTF(TF0); setPropFilter('all'); })}</span> : pend.length + ' waiting'}
          </span>
        </div>
        <div className="flex flex-wrap items-center justify-between gap-3">
          {seg([['all', 'All'], ['open', 'Open new'], ['close', 'Ready to close']], propFilter, setPropFilter, 'Show')}
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs" style={{ color: C.muted }}>{ver ? 'Rules version ' + ver.number : 'Default rules'}{filtered ? ' · applies to the ticked rows shown' : ''}</span>
            {btn('Not this week' + (picked ? ' (' + picked + ')' : ''), function () { confirmTriage('dismiss'); }, { disabled: !picked || busy || W.preview, title: 'Set the ticked proposals aside; if still flagged next week they are proposed again' })}
            {btn('Confirm selected' + (picked ? ' (' + picked + ')' : ''), function () { confirmTriage('confirm'); }, { primary: true, disabled: !picked || busy || W.preview })}
          </div>
        </div>
        </div>
        {pend.length && !shown.length
          ? <div className="p-7 text-center" style={Object.assign({}, CARD, { color: C.hint })}>No proposals match these filters. {link('Clear filters', function () { setTF(TF0); setPropFilter('all'); })}</div>
          : pend.length
          ? LEVELS.map(section)
          : <div className="p-7 text-center" style={Object.assign({}, CARD, { color: C.hint })}>Nothing left to decide for this run. The next decisions arrive after the next KC Pulse run.</div>}
        {setAsideList()}
      </div>
    );
  }
  // What was set aside this week and why. Undo puts a proposal back above, so it can be confirmed after all.
  function setAsideList() {
    if (!W.setAsideOn || !W.setAside.length) return null;
    var props = {};
    W.latestProposals.forEach(function (p) { props[p.ent] = p; });
    var shut = !!collapsed.__aside;
    return (
      <div className="flex flex-col gap-2">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2" style={{ marginTop: 6 }}>
          <button type="button" aria-expanded={!shut} aria-label={(shut ? 'Expand' : 'Collapse') + ' set aside this week'}
            title={shut ? 'Show these rows' : 'Hide these rows'} onClick={function () { var n = Object.assign({}, collapsed); n.__aside = !shut; setCollapsed(n); }}
            className="inline-flex items-center justify-center"
            style={{ width: 20, height: 20, padding: 0, border: 'none', background: 'transparent', color: C.indigo }}>
            <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"
              style={{ transform: shut ? 'rotate(-90deg)' : 'none', transition: 'transform .15s' }}><path d="M6 9l6 6 6-6" /></svg>
          </button>
          <span style={Object.assign({}, H3, { fontSize: 15 })}>Set aside this week</span>
          <span className="text-[13px]" style={{ color: C.muted }}>{W.setAside.length} not opened or closed this week. Undo puts one back above to confirm.</span>
        </div>
        {shut ? null : (
          <div className="overflow-x-auto" style={{ border: '1px solid #e2e8f0', borderRadius: 8, background: '#fff' }}>
            <table className="w-full text-[13.5px]" style={{ tableLayout: 'fixed', minWidth: 640 }}>
              <colgroup><col style={{ width: 160 }} /><col style={{ width: '24%' }} /><col /><col style={{ width: 170 }} /><col style={{ width: 90 }} /></colgroup>
              <thead><tr className="text-left text-xs" style={{ background: C.th, color: C.muted }}>
                <th className="px-2.5 py-2 font-medium">Recommendation</th><th className="px-2.5 py-2 font-medium">Entity</th>
                <th className="px-2.5 py-2 font-medium">Why it was set aside</th><th className="px-2.5 py-2 font-medium">By</th><th className="px-2.5 py-2 font-medium" />
              </tr></thead>
              <tbody>
                {W.setAside.map(function (a) {
                  var e = entOf(a.entity), p = props[a.entity] || {};
                  return (
                    <tr key={a.entity} className="align-top" style={{ borderTop: '1px solid ' + C.lineSoft }}>
                      <td className="px-2.5 py-2">{pill(CLS_LABEL[p.cls] || 'Proposal', p.cls === 'open' ? 'open' : 'close')}</td>
                      <td className="px-2.5 py-2"><b style={{ color: C.fg, fontWeight: 500 }}>{e.name}</b>
                        <div className="text-xs" style={{ color: C.muted }}>{LEVEL_LABEL[e.type] || ''}{lloOf(e) && e.type !== 'llo' ? ' · ' + lloOf(e) : ''}</div></td>
                      <td className="px-2.5 py-2" style={{ whiteSpace: 'pre-wrap', color: a.note ? C.text : C.hint }}>{a.note || 'No reason given'}</td>
                      <td className="px-2.5 py-2 text-xs" style={{ color: C.muted }}>{a.by || 'Staff'}<div>{fmtDT(a.at)}</div></td>
                      <td className="px-2.5 py-2 text-right">{btn('Undo', function () { setModal({ kind: 'undoDismiss', entity: a.entity, name: e.name, reason: a.note, note: '' }); }, { small: true, disabled: busy || W.preview, title: 'Put this back in Triage so it can be confirmed' })}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    );
  }
