
  // ── Program health ──────────────────────────────────────────────────────────────────
  var SEG = [['same', 'Too few cases to judge', '#d1d5db'], ['improved', 'Improved or green', '#7086f0'],
    ['stuck_better', 'Still yellow/red, improving', '#f6c3d6'], ['stuck_same', 'Still yellow/red, same', '#e87ba4'],
    ['stuck_worse', 'Still yellow/red, worsening', '#b83a6d'],
    ['worsened', 'Worsened', '#f79009'], ['opened', 'Opened', '#b54708']];
  var TREND_LABEL = { better: 'improving', same: 'same', worse: 'worsening' };
  // How far a value sits from green, in the units KC Pulse shows (0 = green). Higher = further away.
  function distFromGreen(id, v) {
    var dm = W.D.metrics[id] || {};
    var b = dm.bands || [];
    var x = v * (W.pf[id] || 1);
    if (dm.direction === 'mid2' && Array.isArray(b[0])) return x < b[0][0] ? b[0][0] - x : x > b[0][1] ? x - b[0][1] : 0;
    if (dm.direction === 'lower') return x;
    return -x;
  }
  // A value "moved" when it changed by at least 1 point (a percentage) or 2% of itself (anything else).
  function moved(id, a, b) {
    var dm = W.D.metrics[id] || {};
    var pf = W.pf[id] || 1;
    var d = Math.abs(a - b) * pf;
    return dm.unit === '%' ? d >= 1 : d >= 0.02 * Math.max(Math.abs(a * pf), Math.abs(b * pf), 1e-9);
  }
  // For a review still yellow or red at run ri: did its yellow/red metrics move toward green, away, or stay?
  // Worsening wins over improving when its metrics disagree.
  function stuckTrend(r, ri) {
    var better = false, worse = false;
    r.metrics.forEach(function (m) {
      var hs = hist(r.ent, m);
      var i = -1;
      for (var j = 0; j < hs.length; j++) if (hs[j].ri === ri) i = j;
      if (i < 0) return;
      var h = hs[i];
      if (['stayed_yellow', 'stayed_red'].indexOf(h.change) < 0 || h.value == null) return;
      var p = null;
      for (var q = i - 1; q >= 0; q--) if (hs[q].value != null && hs[q].state === h.state) { p = hs[q]; break; }
      if (!p || !moved(m, h.value, p.value)) return;
      if (distFromGreen(m, h.value) < distFromGreen(m, p.value)) better = true; else worse = true;
    });
    return worse ? 'worse' : better ? 'better' : 'same';
  }
  var CLOSED_COL = '#3843d0';
  function niceTicks(max) {
    var step = [1, 2, 5, 10, 20, 25, 50, 100, 200, 250, 500, 1000].filter(function (s) { return max / s <= 5; })[0] || Math.ceil(max / 5);
    var out = [];
    for (var v = 0; v <= max + step - 1e-9; v += step) out.push(v);
    if (out[out.length - 1] < max) out.push(out[out.length - 1] + step);
    return out;
  }
  function weekEnd(ri) { return ri < W.latestRi ? runTime(ri + 1) : Infinity; }
  function openAfterRun(ri) {
    var tEnd = weekEnd(ri);
    return W.reviews.filter(function (r) { return r.openedRi <= ri && (!r.closedAt || r.closedAt >= tEnd); });
  }
  function clsAt(r, ri) {
    var e = r.events.filter(function (x) { return x.type === 'run_update' && x.ri === ri; })[0];
    return e ? e.payload.cls : null;
  }
  function allActions() {
    var out = [];
    W.reviews.forEach(function (r) { actionsOf(r).forEach(function (e) { out.push(Object.assign({ rv: r }, e)); }); });
    return out;
  }
  function reviewWeeks(from, to) {
    var acts = allActions();
    var out = [];
    for (var ri = from; ri <= to; ri++) {
      var t0 = runTime(ri), t1 = ri < W.latestRi ? runTime(ri + 1) : nowT();
      var row = { ri: ri, same: 0, improved: 0, stuck: 0, stuck_better: 0, stuck_same: 0, stuck_worse: 0, worsened: 0, opened: 0, readyClose: 0, closed: 0, by: {} };
      openAfterRun(ri).forEach(function (r) {
        var cls = clsAt(r, ri);
        var k = r.openedRi === ri ? 'opened' : ({ worsened: 'worsened', stuck: 'stuck', improved: 'improved', close: 'improved' })[cls] || 'same';
        if (k === 'same' && r.metrics.some(function (m) { var h = histAt(r.ent, m, ri); return h && h.state === 'green'; })) k = 'improved';
        if (k === 'stuck') { row.stuck++; k = 'stuck_' + stuckTrend(r, ri); }
        row[k]++;
        if (cls === 'close') row.readyClose++;
        row.by[r.type] = (row.by[r.type] || 0) + 1;
      });
      row.closed = W.reviews.filter(function (r) { return r.closedAt && r.closedAt >= t0 && r.closedAt < t1; }).length;
      row.open = SEG.reduce(function (a, s) { return a + row[s[0]]; }, 0);
      row.actions = acts.filter(function (a) { return riAt(a.t) === ri; });
      row.pendingOpen = ri === W.latestRi ? triagePending().filter(function (p) { return p.cls === 'open'; }).length : 0;
      out.push(row);
    }
    return out;
  }
  function weeksChart(rows) {
    var Wd = 1000, H = 252, padL = 60, padB = 46, top = 18;
    var maxUp = Math.max.apply(null, [1].concat(rows.map(function (r) { return r.open; })));
    var maxDn = Math.max.apply(null, [0].concat(rows.map(function (r) { return r.closed; })));
    var ticks = niceTicks(maxUp), m = ticks[ticks.length - 1];
    var dnRoom = maxDn ? Math.max(28, (H - padB - top) * maxDn / (m + maxDn)) : 0;
    var sc = (H - padB - top - dnRoom) / m, base = top + m * sc;
    var slot = (Wd - padL - 8) / Math.max(1, rows.length), bw = Math.min(56, slot - 16);
    var T = { fontSize: 11, fill: C.muted, fontFamily: 'inherit' };
    return (
      <svg viewBox={'0 0 ' + Wd + ' ' + H} width="100%" role="img" aria-label="Open reviews after each weekly run, split by what the run did to them, with reviews closed that week below the line">
        {ticks.map(function (t) {
          return (
            <g key={'t' + t}>
              <line x1={padL} x2={Wd - 6} y1={base - t * sc} y2={base - t * sc} stroke={t ? C.lineSoft : '#9ca3af'} />
              <text x={padL - 6} y={base - t * sc + 4} textAnchor="end" style={T}>{t}</text>
            </g>
          );
        })}
        {rows.map(function (r, i) {
          var x = padL + 8 + i * slot + (slot - 16 - bw) / 2;
          var acc = 0;
          var tip = runLabel(r.ri) + ': ' + r.open + ' open after the run (' + Object.keys(r.by).map(function (l) { return r.by[l] + ' ' + LEVEL_LABEL[l]; }).join(', ') + ')\n' +
            SEG.slice().reverse().map(function (s) { return s[1] + ': ' + r[s[0]]; }).join(' · ') + (r.readyClose ? ' (' + r.readyClose + ' ready to close)' : '') +
            '\nClosed that week: ' + r.closed;
          var byA = {};
          r.actions.forEach(function (e) { var l = optLabel(optKey(e.payload)); byA[l] = (byA[l] || 0) + 1; });
          var aTip = r.actions.length ? 'Actions taken in the week after this run: ' + r.actions.length + '\n' +
            Object.keys(byA).sort(function (a, b) { return byA[b] - byA[a]; }).map(function (l) { return l + ': ' + byA[l]; }).join('\n') : 'No actions taken that week';
          var bars = SEG.map(function (s) {
            var v = r[s[0]];
            if (!v) return null;
            var h = v * sc;
            var el = <rect key={s[0]} x={x} width={bw} y={base - acc - h + 1} height={Math.max(1, h - 2)} rx="3" fill={s[2]} />;
            acc += h;
            return el;
          });
          return (
            <g key={r.ri}>
              <g>
                <title>{tip}</title>
                <rect x={x - 6} y={top} width={bw + 12} height={H - padB - top} fill="transparent" />
                {bars}
                <text x={x + bw / 2} y={base - acc - 5} textAnchor="middle" style={Object.assign({}, T, { fill: C.fg, fontWeight: 600 })}>{r.open}</text>
                {r.closed ? <rect x={x} width={bw} y={base + 1} height={Math.max(1, r.closed * sc - 1)} rx="3" fill={CLOSED_COL} /> : null}
                {r.closed ? <text x={x + bw / 2} y={base + r.closed * sc + 12} textAnchor="middle" style={Object.assign({}, T, { fill: C.fg })}>{'−' + r.closed}</text> : null}
              </g>
              <text x={x + bw / 2} y={H - 28} textAnchor="middle" style={T}>{runEnd(r.ri)}</text>
              <g>
                <title>{aTip}</title>
                <rect x={x - 6} y={H - 18} width={bw + 12} height="18" fill="transparent" />
                <text x={x + bw / 2} y={H - 5} textAnchor="middle" style={Object.assign({}, T, { fill: C.deep, fontWeight: 600 })}>{r.actions.length}</text>
              </g>
            </g>
          );
        })}
        <text x={padL - 6} y={H - 5} textAnchor="end" style={Object.assign({}, T, { fill: C.deep, fontWeight: 600 })}>Actions</text>
      </svg>
    );
  }
  function health() {
    var rg = range || { from: Math.max(0, W.latestRi - 1), to: W.latestRi };
    var from = Math.max(0, Math.min(rg.from, rg.to)), to = Math.max(rg.from, rg.to);
    var asOfT = to === W.latestRi ? nowT() : runTime(to + 1);
    var open = openAfterRun(to);
    var weekRows = reviewWeeks(from, to);
    var last = weekRows[weekRows.length - 1] || {};
    var worseN = open.filter(function (r) { return r.openedRi !== to && clsAt(r, to) === 'worsened'; }).length;
    var stuckN = open.filter(function (r) { return clsAt(r, to) === 'stuck'; }).length;
    var weekOpts = [];
    for (var i = 0; i <= W.latestRi; i++) {
      weekOpts.push([i, runLabel(i) + (i === W.latestRi ? ' (latest run)' : i === W.latestRi - 1 ? ' (previous run)' : '') + (i < W.goLiveIdx ? ' (before go-live)' : '')]);
    }
    var stuckTr = { better: 0, same: 0, worse: 0 };
    open.filter(function (r) { return clsAt(r, to) === 'stuck'; }).forEach(function (r) { stuckTr[stuckTrend(r, to)]++; });
    var atLatest = to === W.latestRi;

    // By last action, as of the end week
    function bucketAt(r) {
      var a = actionsOf(r).filter(function (e) { return e.t < asOfT; });
      a = a[a.length - 1];
      if (!a) return 'none';
      return asOfT - a.t > INACTIVE_DAYS * DAY ? 'inactive' : 'act:' + a.payload.action;
    }
    var lastRows = ACTIONS.filter(function (a) { return a.key !== 'suspend'; }).map(function (a) { return { k: 'act:' + a.key, label: a.label, col: ACTION_COLOR[a.key][0], dot: actDot(a.key) }; })
      .concat([{ k: 'inactive', label: 'Inactive: no team action in over ' + INACTIVE_DAYS + ' days', col: '#9ca3af', warn: true, mark: '!' },
        { k: 'none', label: 'No action yet', col: '#6b7280', warn: true, mark: '–' }])
      .map(function (x) { return Object.assign(x, { n: open.filter(function (r) { return bucketAt(r) === x.k; }).length }); });
    var maxLast = Math.max.apply(null, [1].concat(lastRows.map(function (x) { return x.n; })));

    // By LLO, as of the end week
    var llos = Object.keys(W.reviews.concat([]).reduce(function (a, r) { if (r.llo) a[r.llo] = 1; return a; }, {}));
    W.entityInfo.forEach(function (e) { if (e.type === 'llo' && llos.indexOf(e.name) < 0) llos.push(e.name); });
    llos.sort();
    var active = {};
    W.history.forEach(function (byM, k) {
      if (k.indexOf('flw:') !== 0) return;
      var here = Object.keys(byM).some(function (m) { return byM[m].some(function (h) { return h.ri === to; }); });
      if (here) { var e = entOf(k); active[e.llo] = (active[e.llo] || 0) + 1; }
    });
    var dist = llos.map(function (l) {
      var rs = open.filter(function (r) { return r.llo === l; });
      var flw = rs.filter(function (r) { return r.type === 'flw'; });
      var perOpp = {};
      flw.forEach(function (r) { (entOf(r.ent).opps || []).forEach(function (o) { perOpp[o] = (perOpp[o] || 0) + 1; }); });
      var topK = Object.keys(perOpp).sort(function (a, b) { return perOpp[b] - perOpp[a]; })[0];
      var act = active[l] || 0;
      return { l: l, lloR: rs.some(function (r) { return r.type === 'llo'; }), flw: flw.length, act: act, share: act ? flw.length / act : 0,
        top: topK, topShare: flw.length && topK ? perOpp[topK] / flw.length : 0 };
    });
    var maxShare = Math.max.apply(null, [0.01].concat(dist.map(function (d) { return d.share; })));

    // By metric, as of the end week
    var mains = Object.keys(W.CFG.metrics).filter(function (id) { return W.CFG.metrics[id].role === 'main'; });
    var mstats = mains.map(function (id) {
      var rs = open.filter(function (r) { return r.metrics.indexOf(id) >= 0; });
      var by = {};
      rs.forEach(function (r) { var h = histAt(r.ent, id, to); var s = h ? h.state : 'na'; by[s] = (by[s] || 0) + 1; });
      return { id: id, n: rs.length, by: by };
    }).sort(function (a, b) { return b.n - a.n; });
    var maxM = Math.max.apply(null, [1].concat(mstats.map(function (x) { return x.n; })));
    var TH = 'px-2.5 py-2 font-medium';
    function cell(v) { return <td className="px-2.5 py-1.5 text-right">{v || <span style={{ color: C.hint }}>0</span>}</td>; }

    return (
      <div className="flex flex-col gap-4">
        {pageHead('Program health', <span style={{ color: C.hint }}>As of the {runLabel(to).replace('Week', 'week')} run.</span>)}
        <div className="flex flex-wrap items-end gap-3 p-4" style={CARD}>
          {field('From', <select value={from} onChange={function (ev) { setRange({ from: Number(ev.target.value), to: to }); }} className={INPUT} style={{ height: 38 }}>
            {weekOpts.filter(function (o) { return o[0] <= to; }).map(function (o) { return <option key={o[0]} value={o[0]}>{o[1]}</option>; })}</select>)}
          {field('To', <select value={to} onChange={function (ev) { setRange({ from: from, to: Number(ev.target.value) }); }} className={INPUT} style={{ height: 38 }}>
            {weekOpts.filter(function (o) { return o[0] >= from; }).map(function (o) { return <option key={o[0]} value={o[0]}>{o[1]}</option>; })}</select>)}
          <span className="pb-2.5 text-xs" style={{ color: C.muted }}>
            {range ? link('Back to the default', function () { setRange(null); }) : <b style={{ color: C.fg, fontWeight: 500 }}>Default</b>}: the previous run to the latest run.
            {' '}The chart and weekly numbers show every week from From to To. The cards and the By last action, By LLO and By metric
            sections show where reviews stood after the To week’s run ({runLabel(to).replace('Week', 'week')}).
            {atLatest ? '' : ' Selecting a card or row opens the Reviews list as it is today, not as it was then.'}
          </span>
        </div>
        {stats([
          stat(atLatest ? 'Open now' : 'Open after the ' + runLabel(to).replace('Week', 'week') + ' run', open.length,
            LEVELS.filter(levelOn).map(function (l) { return open.filter(function (r) { return r.type === l; }).length + ' ' + LEVEL_LABEL[l]; }).join(' · '),
            { onClick: function () { go('reviews'); } }),
          stat('Got worse this week', worseN, 'open reviews', { concern: true, onClick: function () { go('reviews', { view: 'worsened' }); } }),
          stat('Still yellow or red', stuckN, stuckTr.better + ' improving · ' + stuckTr.same + ' same · ' + stuckTr.worse + ' worsening',
            { concern: true, onClick: function () { go('reviews', { view: 'stuck' }); } }),
        ])}
        {panel(
          <div>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 style={H2}>Open reviews, week by week</h2>
              <div className="flex flex-wrap gap-3 text-xs" style={{ color: C.muted }}>
                {SEG.slice().reverse().map(function (s) { return <span key={s[0]} className="inline-flex items-center gap-1"><i className="inline-block rounded-sm" style={{ width: 10, height: 10, background: s[2] }} />{s[1]}</span>; })}
                <span className="inline-flex items-center gap-1"><i className="inline-block rounded-sm" style={{ width: 10, height: 10, background: CLOSED_COL }} />Closed (below the line)</span>
              </div>
            </div>
            {weeksChart(weekRows)}
            <details className="mt-2">
              <summary className="cursor-pointer text-[13px] font-medium" style={{ color: C.indigo }}>Weekly numbers</summary>
              <div className="mt-2 overflow-x-auto" style={{ border: '1px solid #e2e8f0', borderRadius: 8 }}>
                <table className="w-full text-[13px]">
                  <thead><tr className="text-xs" style={{ background: C.th, color: C.muted }}>
                    <th className={TH + ' text-left'}>Run</th><th className={TH + ' text-right'}>Open after</th><th className={TH + ' text-right'}>Opened</th>
                    <th className={TH + ' text-right'}>Worsened</th><th className={TH + ' text-right'}>Still Y/R improving</th><th className={TH + ' text-right'}>Still Y/R same</th><th className={TH + ' text-right'}>Still Y/R worsening</th><th className={TH + ' text-right'}>Too few to judge</th>
                    <th className={TH + ' text-right'}>Improved or green</th><th className={TH + ' text-right'}>Ready to close</th><th className={TH + ' text-right'}>Closed</th>
                    {LEVELS.filter(levelOn).map(function (l) { return <th key={l} className={TH + ' text-right'}>{LEVEL_LABEL[l]}</th>; })}
                  </tr></thead>
                  <tbody>
                    {weekRows.slice().reverse().map(function (r) {
                      return (
                        <tr key={r.ri} style={{ borderTop: '1px solid ' + C.lineSoft }}>
                          <td className="px-2.5 py-1.5">{runEnd(r.ri)}{r.ri === W.goLiveIdx ? <span className="text-xs" style={{ color: C.muted }}> go-live</span> : null}</td>
                          <td className="px-2.5 py-1.5 text-right"><b>{r.open}</b></td>
                          {cell(r.opened)}{cell(r.worsened)}{cell(r.stuck_better)}{cell(r.stuck_same)}{cell(r.stuck_worse)}{cell(r.same)}{cell(r.improved)}{cell(r.readyClose)}{cell(r.closed)}
                          {LEVELS.filter(levelOn).map(function (l) { return <React.Fragment key={l}>{cell(r.by[l])}</React.Fragment>; })}
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </details>
            {atLatest && last.pendingOpen ? <p className="mt-1.5 text-xs" style={{ color: C.muted }}>Not yet counted: {last.pendingOpen} review{last.pendingOpen === 1 ? '' : 's'} the latest run would open, waiting in Triage.</p> : null}
          </div>
        )}
        <div className="grid gap-4" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 460px), 1fr))' }}>
          <div style={{ gridColumn: '1 / -1' }}>{panel(
            <div>
              <div className="flex items-center justify-between"><h2 style={H2}>By last action</h2><span className="text-xs" style={{ color: C.muted }}>{open.length} open reviews</span></div>
              <p className="mt-0.5 mb-2 text-xs" style={{ color: C.muted }}>
                Each open review counted once, under the most recent action the team recorded in the past {INACTIVE_DAYS} days; with none, it counts as inactive.
                Automatic updates from each run don’t count as activity. Select a row to see those reviews.
              </p>
              <div className="flex flex-col gap-1.5">
                {lastRows.map(function (x) {
                  return (
                    <div key={x.k} onClick={function () { go('reviews', { last: x.k }); }} className="grid cursor-pointer items-center gap-3 rounded-md px-1.5 py-1 hover:bg-gray-50"
                      style={{ gridTemplateColumns: 'minmax(200px, 280px) minmax(0, 1fr) 40px' }}>
                      <span className="flex items-center gap-2 text-[13.5px]" style={x.warn && x.n ? { color: '#9a3412', fontWeight: 500 } : {}}>
                        {x.dot || <i className="inline-flex items-center justify-center rounded-full not-italic text-white" style={{ width: 18, height: 18, fontSize: 10, background: x.col }}>{x.mark}</i>} {x.label}
                      </span>
                      <span className="block overflow-hidden rounded" style={{ height: 14, background: '#f3f4f6' }}>
                        <span className="block h-full rounded" style={{ width: (x.n / maxLast * 100).toFixed(1) + '%', background: x.col }} />
                      </span>
                      <span className="text-right font-semibold" style={{ color: C.deep }}>{x.n}</span>
                    </div>
                  );
                })}
              </div>
            </div>
          )}</div>
          {panel(
            <div>
              <h2 style={H2}>By LLO</h2>
              <p className="mt-0.5 mb-2 text-xs" style={{ color: C.muted }}>FLWs with an open review, out of FLWs in the run, and the opportunity holding most of them.</p>
              <div className="overflow-x-auto" style={{ border: '1px solid #e2e8f0', borderRadius: 8 }}>
                <table className="w-full text-[13px]">
                  <thead><tr className="text-left text-xs" style={{ background: C.th, color: C.muted }}><th className={TH}>LLO</th><th className={TH}>FLW reviews</th><th className={TH}>Most in one opportunity</th></tr></thead>
                  <tbody>
                    {dist.map(function (d) {
                      return (
                        <tr key={d.l} className="cursor-pointer hover:bg-gray-50" style={{ borderTop: '1px solid ' + C.lineSoft }} onClick={function () { go('reviews', { llo: d.l }); }}>
                          <td className="px-2.5 py-1.5"><b style={{ fontWeight: 500, color: C.fg }}>{d.l}</b>{d.lloR ? <span> {pill('LLO', 'open', 'This LLO has its own open review')}</span> : null}</td>
                          <td className="px-2.5 py-1.5">
                            <div className="flex items-center gap-2">
                              <span className="block overflow-hidden rounded-full" style={{ width: 70, height: 12, background: '#f3f4f6' }}>
                                <span className="block h-full" style={{ width: (d.share / maxShare * 100).toFixed(0) + '%', background: C.indigo }} />
                              </span>
                              <span>{d.flw} of {d.act}</span>
                            </div>
                          </td>
                          <td className="px-2.5 py-1.5 text-xs">{d.top ? <span>{oppName(d.top)}: <b>{(d.topShare * 100).toFixed(0)}%</b></span> : '–'}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          )}
          {panel(
            <div>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 style={H2}>By metric</h2>
                <div className="flex flex-wrap gap-3 text-xs" style={{ color: C.muted }}>
                  {['red', 'data_gap', 'yellow', 'green', 'too_few'].map(function (s) { return <span key={s} className="inline-flex items-center gap-1"><i className="inline-block rounded-sm" style={{ width: 10, height: 10, background: FILL[s].bg }} />{STATE_LABEL[s]}</span>; })}
                </div>
              </div>
              <p className="mt-0.5 mb-2 text-xs" style={{ color: C.muted }}>Open reviews tracking each main metric, by its state in that run.</p>
              <div className="overflow-x-auto" style={{ border: '1px solid #e2e8f0', borderRadius: 8 }}>
                <table className="w-full text-[13px]">
                  <thead><tr className="text-left text-xs" style={{ background: C.th, color: C.muted }}><th className={TH}>Metric</th><th className={TH + ' text-right'}>Open</th><th className={TH}>State</th></tr></thead>
                  <tbody>
                    {mstats.map(function (x) {
                      return (
                        <tr key={x.id} className="cursor-pointer hover:bg-gray-50" style={{ borderTop: '1px solid ' + C.lineSoft }} onClick={function () { go('reviews', { metric: x.id }); }}>
                          <td className="px-2.5 py-1.5">{M(x.id)}</td>
                          <td className="px-2.5 py-1.5 text-right">{x.n}</td>
                          <td className="px-2.5 py-1.5" style={{ width: '50%' }}>
                            <div className="flex overflow-hidden rounded-full" style={{ height: 12, width: (x.n / maxM * 100).toFixed(0) + '%', background: '#f3f4f6' }}>
                              {['red', 'data_gap', 'yellow', 'green', 'too_few', 'na'].map(function (s) {
                                return x.by[s] ? <span key={s} title={STATE_LABEL[s] + ': ' + x.by[s]} style={{ width: (x.by[s] / x.n * 100).toFixed(1) + '%', background: FILL[s].bg }} /> : null;
                              })}
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
              {stateKey()}
            </div>
          )}
        </div>
      </div>
    );
  }
