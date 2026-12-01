
  // ── Reviews list ─────────────────────────────────────────────────────────────────
  var VIEWS_ALL = [['', 'All open'], ['mine', 'Mine'], ['worsened', 'Worse this week'], ['stuck', 'Still yellow or red'], ['close', 'Ready to close']];
  function isMine(r) { return !!(r.owner && W.me && r.owner.user_id === W.me.id); }
  function ownerOk(r) {
    if (!QF.owner) return true;
    if (QF.owner === 'me') return isMine(r);
    if (QF.owner === 'none') return !r.owner;
    return !!r.owner && String(r.owner.user_id) === QF.owner;
  }
  function optKey(p) { return p.option === 'other' ? p.action + ':other' : (p.option || p.action); }
  function optLabel(k) {
    if (/:other$/.test(k)) return 'Other';
    var cat = optionsCatalog(W.settings);
    return (cat[k] && cat[k].label) || actLabel(k);
  }
  function inView(r) {
    if (!QF.view) return true;
    if (QF.view === 'confirmed') return !!(lastConfirmed && lastConfirmed.nums[r.id]);
    if (r.status !== 'open') return false;
    var a = attention(r);
    if (QF.view === 'noaction') return !!a && a.key === 'noaction';
    if (QF.view === 'close') return isReady(r);
    if (QF.view === 'worsened') return isWorse(r);
    if (QF.view === 'stuck') return isStuck(r);
    if (QF.view === 'mine') return isMine(r);
    return true;
  }
  function filteredReviews() {
    var q = QF.q.trim().toLowerCase().replace(/^#/, '');
    return W.reviews.filter(function (r) {
      return inView(r) &&
        (!QF.level || r.type === QF.level) && (!QF.llo || r.llo === QF.llo) && (!QF.metric || r.metrics.indexOf(QF.metric) >= 0) &&
        (QF.status === 'all' || (QF.status === 'open' ? r.status === 'open' : r.status !== 'open')) &&
        (!QF.opt || actionsOf(r).some(function (e) { return optKey(e.payload) === QF.opt; })) &&
        (!QF.last || (r.status === 'open' && lastActBucket(r) === QF.last)) && ownerOk(r) &&
        (!q || (String(r.name) + ' ' + r.id + ' ' + String(entOf(r.ent).username || '')).toLowerCase().indexOf(q) >= 0);
    });
  }
  function setF(k, v) { var n = Object.assign({}, QF); n[k] = v; setQF(n); setQueueLimit(60); }
  function reviewTags(r) {
    var out = [];
    if (r.status !== 'open') out.push(<span key="s"> {statusPill(r.status)}</span>);
    if (isWorse(r)) out.push(<span key="w"> {pill('Worse this week', 'worsened', 'Got worse in the latest run: decide what action to take')}</span>);
    if (isStuck(r)) {
      var st = reviewStreak(r);
      out.push(<span key="k"> {pill('Still ' + (st.state === 'data_gap' ? 'data gap' : st.state) + ' · ' + st.n + ' runs', 'stuck', 'No improvement: still ' + stateWord(st.state) + ' in the latest run')}</span>);
    }
    if (QF.view === 'confirmed' && lastConfirmed && lastConfirmed.nums[r.id]) {
      var c = lastConfirmed.nums[r.id];
      out.push(<span key="c"> {pill(c === 'open' ? 'Opened' : 'Ready to close', c === 'open' ? 'opened' : 'close')}</span>);
    }
    return out;
  }
  // ── Owners from the list: one row's dropdown, or several ticked rows at once ──
  // The choices: Unassigned, me, then everyone else who may own reviews (and anyone who owns one now).
  function ownerChoices(extra) {
    var opts = W.owners.slice();
    (extra || []).forEach(function (o) { if (o && !opts.some(function (x) { return x.id === o.id; })) opts.push(o); });
    var out = [['', 'Unassigned']];
    if (W.me && opts.some(function (o) { return o.id === W.me.id; })) out.push([String(W.me.id), W.me.name + ' (me)']);
    opts.filter(function (o) { return !W.me || o.id !== W.me.id; }).sort(function (a, b) { return String(a.name).localeCompare(b.name); })
      .forEach(function (o) { out.push([String(o.id), o.name]); });
    return out;
  }
  function ownerStep(r, v) {
    return ['events/', { review_key: r.key, id: newId(), type: 'owner', payload: { user_id: v ? Number(v) : null } }];
  }
  function setRowOwner(r, v) {
    var cur = r.owner ? String(r.owner.user_id) : '';
    if (v === cur) return;
    save([ownerStep(r, v)], v ? 'Owner of #' + r.id + ' set' : 'Owner of #' + r.id + ' removed');
  }
  // One owner change per review (so each timeline says who changed it); reviews that already have it are skipped.
  function setBulkOwners(rows, v) {
    var todo = rows.filter(function (r) { return (r.owner ? String(r.owner.user_id) : '') !== v; });
    if (!todo.length) { toast('They already have that owner'); return; }
    var who = v ? (ownerChoices().filter(function (o) { return o[0] === v; })[0] || [v, 'the owner'])[1].replace(' (me)', '') : null;
    save(todo.map(function (r) { return ownerStep(r, v); }),
      (who ? who + ' now owns ' : 'Owner removed from ') + todo.length + ' review' + (todo.length === 1 ? '' : 's'))
      .then(function (j) { if (j) { setRvSel({}); setBulkOwner(''); } });
  }
  function reviewsList() {
    var open = W.reviews.filter(function (r) { return r.status === 'open'; });
    var prevT = W.latestRi > 0 ? runTime(W.latestRi - 1) : 0;
    var newThis = triagePending().filter(function (p) { return p.cls === 'open'; }).length;
    var openedLast = W.reviews.filter(function (r) { return r.openedRi === W.latestRi; }).length;
    var closedLast = W.reviews.filter(function (r) { return r.closedAt && r.closedAt > prevT; }).length;
    var llos = Object.keys(W.reviews.reduce(function (a, r) { if (r.llo) a[r.llo] = 1; return a; }, {})).sort();
    // People who own a review now, for the Owner filter.
    var owners = [];
    W.reviews.forEach(function (r) { if (r.owner && !owners.some(function (o) { return o.id === r.owner.user_id; })) owners.push({ id: r.owner.user_id, name: r.owner.name }); });
    owners.sort(function (a, b) { return String(a.name).localeCompare(b.name); });
    var cOrd = { open: 0, close: 1 };
    var list = filteredReviews().sort(function (a, b) {
      return (QF.view === 'confirmed' ? (cOrd[lastConfirmed.nums[a.id]] || 9) - (cOrd[lastConfirmed.nums[b.id]] || 9) : 0) ||
        ((b.status === 'open') - (a.status === 'open')) || ((ORDER[worstState(b)] || 0) - (ORDER[worstState(a)] || 0)) || (a.openedAt - b.openedAt);
    });
    var w = open.filter(isWorse).length, k = open.filter(isStuck).length;
    var mains = Object.keys(W.CFG.metrics).filter(function (id) { return W.CFG.metrics[id].role === 'main'; });
    var VIEWS = VIEWS_ALL.filter(function (v) { return v[0] !== 'mine' || W.ownersOn; });
    var views = lastConfirmed ? VIEWS.concat([['confirmed', 'Just confirmed']]) : VIEWS;
    var shown = list.slice(0, queueLimit);
    var picked = list.filter(function (r) { return rvSel[r.id]; });
    var allShown = shown.length > 0 && shown.every(function (r) { return rvSel[r.id]; });
    function toggleRow(r) { var n = Object.assign({}, rvSel); if (n[r.id]) delete n[r.id]; else n[r.id] = true; setRvSel(n); }
    function toggleAll() {
      var n = Object.assign({}, rvSel);
      shown.forEach(function (r) { if (allShown) delete n[r.id]; else n[r.id] = true; });
      setRvSel(n);
    }
    var stop = function (ev) { if (ev && ev.stopPropagation) ev.stopPropagation(); };
    var sel = function (key, opts) {
      return (
        <select value={QF[key]} onChange={function (ev) { setF(key, ev.target.value); }} className={INPUT} style={{ height: 38 }}>
          {opts.map(function (o) { return <option key={o[0]} value={o[0]}>{o[1]}</option>; })}
        </select>
      );
    };
    return (
      <div className="flex flex-col gap-4">
        {pageHead('Reviews')}
        {stats([
          stat('Open now', open.length, LEVELS.filter(levelOn).map(function (l) { return open.filter(function (r) { return r.type === l; }).length + ' ' + LEVEL_LABEL[l]; }).join(' · ')),
          stat('Opened from the ' + runLabel(W.latestRi).replace('Week', 'week') + ' run', openedLast,
            'the latest KC Pulse run' + (newThis ? ' · ' + newThis + ' more waiting in Triage' : '')),
          stat(prevT ? 'Closed since ' + fmtDate(prevT) : 'Closed', closedLast,
            (prevT ? fmtDate(prevT) + ' to today, ' : '') + 'all closing reasons'),
        ])}
        {QF.view === 'confirmed' && lastConfirmed ? note(
          <span>
            <b>You confirmed {lastConfirmed.opened + lastConfirmed.updated} decision{lastConfirmed.opened + lastConfirmed.updated === 1 ? '' : 's'} from the {runLabel(lastConfirmed.ri).replace('Week', 'week')} run:</b>{' '}
            {lastConfirmed.opened} review{lastConfirmed.opened === 1 ? '' : 's'} opened, {lastConfirmed.updated} updated. They are listed below.
            {triagePending().length ? <span> {link('Back to Triage (' + triagePending().length + ' left)', function () { go('triage'); })}</span> : null}
          </span>) : null}
        {QF.view === 'noaction' ? note(<span>Showing open reviews that need an action: none recorded yet, worse since the last one, or none for over two weeks. {link('Clear', function () { setQF(QF0); })}</span>) : null}
        {QF.last ? note(
          <span>
            Showing open reviews {QF.last === 'none' ? 'with no action yet' : QF.last === 'inactive' ? 'with no team action in over ' + INACTIVE_DAYS + ' days (automatic updates don’t count)'
              : <span>whose last action (in the past {INACTIVE_DAYS} days) was <b>{actLabel(QF.last.slice(4))}</b></span>}. {link('Clear', function () { setQF(QF0); })}
          </span>) : null}
        {QF.opt ? note(<span>Showing reviews where <b>{optLabel(QF.opt)}</b> was used (open and closed). {link('Clear', function () { setQF(QF0); })}</span>) : null}
        <div>{seg(views.map(function (v) {
          var n = v[0] === 'worsened' ? w : v[0] === 'stuck' ? k : v[0] === 'close' ? open.filter(isReady).length : null;
          return n == null ? v : [v[0], v[1] + ' (' + n + ')'];
        }), QF.view, function (v) { setQF(Object.assign({}, QF, { view: v, status: v === 'confirmed' ? 'all' : (QF.status === 'all' && QF.view === 'confirmed' ? 'open' : QF.status) })); }, 'Views')}</div>
        <div className="flex flex-wrap items-end gap-3 p-4" style={CARD}>
          {field('Search', <input type="text" value={QF.q} placeholder="Name or #id" onChange={function (ev) { setF('q', ev.target.value); }} className={INPUT} style={{ height: 38 }} />)}
          {field('Level', sel('level', [['', 'All']].concat(LEVELS.filter(levelOn).map(function (l) { return [l, LEVEL_LABEL[l]]; }))))}
          {field('LLO', sel('llo', [['', 'All']].concat(llos.map(function (l) { return [l, l]; }))))}
          {field('Metric', sel('metric', [['', 'All']].concat(mains.map(function (m) { return [m, mTitle(m)]; }))))}
          {W.ownersOn ? field('Owner', sel('owner', [['', 'Anyone'], ['me', 'Me'], ['none', 'Unassigned']].concat(owners.map(function (o) { return [String(o.id), o.name]; })))) : null}
          {field('Status', sel('status', [['open', 'Open'], ['closed', 'Closed'], ['all', 'All']]))}
          <span className="text-xs pb-2.5" style={{ color: C.muted }}>{list.length} review{list.length === 1 ? '' : 's'}</span>
        </div>
        {W.ownersOn && picked.length ? (
          <div className="flex flex-wrap items-center gap-2.5 rounded-lg px-3.5 py-2.5" role="region" aria-label="Set the owner of the selected reviews"
            style={{ background: C.infoBg, border: '1px solid #c7cbf5', color: C.infoText }}>
            <b style={{ fontWeight: 600 }}>{picked.length} selected</b>
            <span>Set owner</span>
            <select aria-label="New owner for the selected reviews" value={bulkOwner} disabled={busy} onChange={function (ev) { setBulkOwner(ev.target.value); }} className={INPUT} style={{ height: 34, width: 'auto' }}>
              {ownerChoices(picked.map(function (r) { return r.owner && { id: r.owner.user_id, name: r.owner.name }; })).map(function (o) { return <option key={o[0]} value={o[0]}>{o[1]}</option>; })}
            </select>
            {btn('Apply to ' + picked.length, function () { setBulkOwners(picked, bulkOwner); }, { primary: true, disabled: busy })}
            {link('Clear selection', function () { setRvSel({}); })}
          </div>
        ) : null}
        <div className="overflow-x-auto" style={{ border: '1px solid #e2e8f0', borderRadius: 8, background: '#fff' }}>
          <table className="w-full text-[13.5px]">
            <thead><tr className="text-left text-xs" style={{ background: C.th, color: C.muted }}>
              {W.ownersOn ? <th className="py-2 pl-3 pr-0" style={{ width: 30 }}>
                <input type="checkbox" data-select-all-reviews="1" aria-label="Select every review listed" checked={allShown} onChange={toggleAll} />
              </th> : null}
              <th className="px-2.5 py-2 font-medium">Review</th>
              <th className="px-2.5 py-2 font-medium">Metrics under review <span style={{ color: C.hint }}>(colour = latest run)</span></th>
              {W.ownersOn ? <th className="px-2.5 py-2 font-medium">Owner</th> : null}
              <th className="px-2.5 py-2 font-medium">Last action</th><th className="px-2.5 py-2 font-medium text-right">Weeks open</th>
            </tr></thead>
            <tbody>
              {shown.map(function (r) {
                var e = entOf(r.ent);
                return (
                  <tr key={r.id} className="cursor-pointer align-top hover:bg-gray-50" style={{ borderTop: '1px solid ' + C.lineSoft, background: rvSel[r.id] ? 'rgba(56,67,208,.05)' : undefined }}
                    onClick={function () { openReview(r.id); }}>
                    {W.ownersOn ? <td className="py-2 pl-3 pr-0" onClick={stop}>
                      <input type="checkbox" aria-label={'Select #' + r.id + ' ' + r.name} checked={!!rvSel[r.id]} onChange={function () { toggleRow(r); }} />
                    </td> : null}
                    <td className="px-2.5 py-2" style={{ minWidth: 200 }}>
                      <b style={{ color: C.fg, fontWeight: 500 }}>{r.name}</b>{reviewTags(r)}
                      <div className="text-xs" style={{ color: C.muted }}>{LEVEL_LABEL[r.type]}{lloOf(e) ? ' · ' + lloOf(e) : ''} · #{r.id}</div>
                    </td>
                    <td className="px-2.5 py-2" style={{ minWidth: 200 }}>
                      <div className="flex flex-wrap gap-1">
                        {r.metrics.map(function (m) { var s = lastState(r.ent, m); return <span key={m}>{stateChip(s, mTitle(m), STATE_LABEL[s] + ' in the latest run')}</span>; })}
                      </div>
                    </td>
                    {W.ownersOn ? <td className="px-2.5 py-1.5 whitespace-nowrap" onClick={stop}>
                      <select aria-label={'Owner of #' + r.id + ' ' + r.name} title="Change the owner" value={r.owner ? String(r.owner.user_id) : ''} disabled={busy}
                        onChange={function (ev) { setRowOwner(r, ev.target.value); }}
                        className="rounded-md py-1 pl-1.5 pr-6 text-[13px] hover:bg-white"
                        style={{ border: '1px solid transparent', background: 'transparent', color: !r.owner ? C.hint : isMine(r) ? C.deep : C.fg, fontWeight: isMine(r) ? 600 : 400, maxWidth: 200, cursor: 'pointer' }}
                        onFocus={function (ev) { ev.target.style.borderColor = C.line; }} onBlur={function (ev) { ev.target.style.borderColor = 'transparent'; }}>
                        {ownerChoices(r.owner ? [{ id: r.owner.user_id, name: r.owner.name }] : []).map(function (o) { return <option key={o[0]} value={o[0]}>{o[1]}</option>; })}
                      </select>
                    </td> : null}
                    <td className="px-2.5 py-2 whitespace-nowrap">{lastActionText(r)}</td>
                    <td className="px-2.5 py-2 text-right">{weeksOpen(r)}</td>
                  </tr>
                );
              })}
              {!list.length ? <tr><td colSpan={W.ownersOn ? 6 : 4} className="p-7 text-center" style={{ color: C.hint }}>No reviews match these filters.</td></tr> : null}
            </tbody>
          </table>
        </div>
        {list.length > queueLimit ? <div>{btn('Show ' + Math.min(60, list.length - queueLimit) + ' more', function () { setQueueLimit(queueLimit + 60); })}</div> : null}
      </div>
    );
  }
