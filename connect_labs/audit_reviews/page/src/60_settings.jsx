
  // ── Settings ────────────────────────────────────────────────────────────────────────
  // Edits go into a draft. The save bar asks the server what the reviews would look like; nothing changes until Save.
  function cloneJ(x) { return JSON.parse(JSON.stringify(x || {})); }
  function curSettings() { return draft ? draft.settings : (W ? W.settings : {}); }
  function effMetric(id) {
    var base = Object.assign({}, (W.CFG.metrics || {})[id] || {});
    var s = ((curSettings().metrics) || {})[id];
    return s ? Object.assign(base, s) : base;
  }
  function effLevelActions(l) {
    var la = curSettings().levelActions;
    return la && la[l] != null ? la[l] : ((W.CFG.levelActions || {})[l] || []);
  }
  function effCloseAfter() { var s = curSettings(); return s.closeAfter != null ? s.closeAfter : W.CFG.closeAfter; }
  function edit(text, fn) {
    var next = draft ? { settings: cloneJ(draft.settings), changes: draft.changes.slice() } : { settings: cloneJ(W.settings), changes: [] };
    fn(next.settings);
    if (next.changes.indexOf(text) < 0) next.changes.push(text);
    setDraft(next);
  }
  function metricSet(s, id, patch) {
    s.metrics = s.metrics || {};
    s.metrics[id] = Object.assign({}, s.metrics[id] || {}, patch);
  }
  // Ask the server what the draft would do, a moment after the last change.
  React.useEffect(function () {
    if (!draft) { setPreview(null); return undefined; }
    var cancelled = false;
    setPreview({ status: 'loading' });
    var t = setTimeout(function () {
      fetch(API + 'settings/preview/' + QS, {
        method: 'POST', credentials: 'same-origin', headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ settings: draft.settings }),
      }).then(readJson).then(function (j) { if (!cancelled) setPreview({ status: 'ready', before: j.before, after: j.after }); })
        .catch(function (e) { if (!cancelled) setPreview({ status: 'error', error: String((e && e.message) || e) }); });
    }, 400);
    return function () { cancelled = true; clearTimeout(t); };
  }, [draft]);
  function saveDraft() {
    if (!draft) return;
    var ver = W.versions[0] ? W.versions[0].number : 0;
    save([['settings/', { settings: draft.settings, note: draft.changes.join(' · ').slice(0, 300), expected_version: ver }]], 'Settings saved')
      .then(function (j) { if (j) { setDraft(null); setDrawerMetric(null); } });
  }
  function undoLast() {
    var ver = W.versions[0] ? W.versions[0].number : 0;
    save([['settings/undo/', { expected_version: ver }]], 'Previous settings restored');
  }
  function levelList(ls) {
    var a = ls.map(function (l) { return l === 'program' ? 'the program' : l === 'opportunity' ? 'opportunities' : LEVEL_LABEL[l] + 's'; });
    return a.length <= 1 ? (a[0] || 'no level') : a.slice(0, -1).join(', ') + ' and ' + a[a.length - 1];
  }
  function triggerText(m) {
    var base = 'gets worse, stays yellow or red, or data goes missing';
    return (m.persistence || 1) > 1 ? base + ' for ' + m.persistence + ' runs in a row' : base;
  }
  function thresholdText(id) {
    var dm = W.D.metrics[id] || {};
    var b = dm.bands || [];
    var u = dm.unit === '%' ? '%' : '';
    if (dm.direction === 'mid2' && Array.isArray(b[0])) return 'Green ' + b[0][0] + '–' + b[0][1] + u + ' · yellow ' + b[1][0] + '–' + b[1][1] + u + ' · at least ' + (dm.min_den == null ? 10 : dm.min_den) + ' cases';
    if (b.length < 2) return 'No colour thresholds';
    var op = dm.direction === 'lower' ? '≤' : '≥';
    return 'Green ' + op + ' ' + b[0] + u + ' · yellow ' + op + ' ' + b[1] + u + ' · at least ' + (dm.min_den == null ? 10 : dm.min_den) + ' cases';
  }
  function allOptionsFor(actionKey) {
    var cat = optionsCatalog(curSettings());
    return stepsOf(actionKey, curSettings()).filter(function (k) { return cat[k]; }).map(function (k) { return cat[k]; });
  }

  function setMetrics() {
    var ids = Object.keys(W.CFG.metrics);
    var mains = ids.filter(function (id) { return effMetric(id).role === 'main'; });
    var unplaced = ids.filter(function (id) { var m = effMetric(id); return m.role !== 'main' && !(m.role === 'detail' && m.parent && mains.indexOf(m.parent) >= 0); });
    var others = unplaced.filter(function (id) { return !effMetric(id).figureOnly; });
    var figures = unplaced.filter(function (id) { return effMetric(id).figureOnly; });
    var known = curSettings().knownMetrics || W.D.knownMetrics || null;
    var fresh = ids.filter(function (id) { return W.CFG.metrics[id].autoAdded && !(known && known.indexOf(id) >= 0); });
    var cat = optionsCatalog(curSettings());
    function offered(id) {
      return metricOptions(id, curSettings()).filter(function (k) { return cat[k]; }).map(function (k) { return cat[k].label; });
    }
    function card(id) {
      var m = effMetric(id);
      var lv = LEVELS.filter(function (l) { return (m.levels || []).indexOf(l) >= 0 && effLevelActions(l).length; });
      var kids = ids.filter(function (d) { var x = effMetric(d); return x.role === 'detail' && x.parent === id; });
      var su = metricSetupId(id, curSettings()) ? setupById(metricSetupId(id, curSettings())) : null;
      return (
        <div key={id} className="flex flex-col gap-1.5 px-4.5 py-4" style={Object.assign({}, CARD, { padding: '16px 18px' })}>
          <div className="flex items-center justify-between gap-2"><h3 style={Object.assign({}, H3, { color: C.deep, fontSize: 15 })}>{M(id)}</h3>{btn('Edit', function () { setDrawerMetric(id); }, { small: true })}</div>
          <p className="m-0 text-[13.5px]" style={{ color: C.text }}>
            {lv.length ? <span>Opens a review for <b>{levelList(lv)}</b> when it <b>{triggerText(m)}</b>.</span> : <span style={{ color: '#854d0e' }}>Opens no reviews: no level selected.</span>}
          </p>
          <p className="m-0 text-xs" style={{ color: C.muted }}>Actions offered: {offered(id).join(', ') || 'none besides Other'}</p>
          {W.auditOn ? <p className="m-0 text-xs" style={{ color: C.muted }}>AI image audit: {su ? '“' + su.name + '”' : metricSetupId(id, curSettings()) ? 'setup #' + metricSetupId(id, curSettings()) + ' (no longer available)' : 'no setup, not offered'}</p> : null}
          <p className="m-0 text-xs" style={{ color: C.muted }}>{thresholdText(id)} <span style={{ color: C.hint }}>from the registry</span></p>
          {kids.length ? (
            <div className="mt-0.5 flex flex-wrap items-center gap-1.5 pt-2" style={{ borderTop: '1px solid ' + C.lineSoft }}>
              <span className="text-xs" style={{ color: C.muted }}>Supporting detail:</span>
              {kids.map(function (d) {
                return (
                  <button key={d} type="button" title={'Edit ' + mTitle(d)} onClick={function () { setDrawerMetric(d); }}
                    className="rounded-full px-2 text-xs hover:underline" style={{ background: '#f3f4f6', color: C.muted, border: 'none', cursor: 'pointer' }}>{mTitle(d)}</button>
                );
              })}
            </div>
          ) : null}
        </div>
      );
    }
    return (
      <div className="flex flex-col gap-3">
        <p className="m-0" style={{ color: C.muted }}>Metrics under review can open and update reviews. Supporting detail is shown on tickets to explain them. Select Edit to change one metric.</p>
        {fresh.length ? (
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg px-4 py-3" style={{ background: C.warnBg, border: '1px solid ' + C.warnBorder, borderLeft: '4px solid #f79009', color: C.warnText }}>
            <div><b>{fresh.length} new metric{fresh.length === 1 ? '' : 's'} from the registry</b>
              <div className="text-xs">Decide whether {fresh.length === 1 ? 'it' : 'they'} should open reviews: {fresh.map(mTitle).join(', ')}.</div></div>
            {btn('Mark as reviewed', function () {
              edit('Reviewed ' + fresh.length + ' new metric' + (fresh.length === 1 ? '' : 's'), function (s) { s.knownMetrics = (s.knownMetrics || W.D.knownMetrics || []).concat(fresh); });
            })}
          </div>
        ) : null}
        <h2 style={Object.assign({}, H2, { fontSize: 15, marginTop: 6 })}>Under review <span className="text-xs" style={{ color: C.hint }}>{mains.length}</span></h2>
        <div className="grid gap-3" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 360px), 1fr))' }}>{mains.map(card)}</div>
        {others.length ? <h2 style={Object.assign({}, H2, { fontSize: 15, marginTop: 6 })}>Other metrics <span className="text-xs" style={{ color: C.hint }}>{others.length}</span></h2> : null}
        {others.length ? (
          <div className="px-4.5 py-2" style={Object.assign({}, CARD, { padding: '8px 18px' })}>
            <ul>{others.map(function (id) {
              var m = effMetric(id);
              return (
                <li key={id} className="flex items-center justify-between gap-2 py-2" style={{ borderBottom: '1px solid ' + C.lineSoft }}>
                  <span>{M(id)} <span className="text-xs" style={{ color: C.muted }}>{m.role === 'off' ? 'off' : 'supporting detail'}</span>
                    {fresh.indexOf(id) >= 0 ? <span className="ml-1.5 rounded px-1.5 text-xs" style={{ background: '#fef3c7', color: '#92400e' }}>New</span> : null}</span>
                  {btn('Edit', function () { setDrawerMetric(id); }, { small: true })}
                </li>
              );
            })}</ul>
          </div>
        ) : null}
        {figures.length ? (
          <details className="px-4.5 py-2" style={Object.assign({}, CARD, { padding: '8px 18px' })}>
            <summary className="cursor-pointer py-1.5 text-sm font-semibold" style={{ color: C.deep }}>
              Figures without colour thresholds <span className="text-xs font-normal" style={{ color: C.hint }}>{figures.length}</span>
            </summary>
            <p className="m-0 py-1 text-xs" style={{ color: C.muted }}>Counts and other figures KC Pulse reports with no colours. They cannot open reviews, but any of them can be shown under a metric as supporting detail: select Edit, choose Supporting detail, then the metric to show it under.</p>
            <ul>{figures.map(function (id) {
              var m = effMetric(id);
              return (
                <li key={id} className="flex items-center justify-between gap-2 py-2" style={{ borderBottom: '1px solid ' + C.lineSoft }}>
                  <span>{M(id)} <span className="text-xs" style={{ color: C.muted }}>{m.role === 'off' ? 'off' : 'supporting detail, not shown under a metric'}</span></span>
                  {btn('Edit', function () { setDrawerMetric(id); }, { small: true })}
                </li>
              );
            })}</ul>
          </details>
        ) : null}
        <p className="m-0 rounded-lg px-3 py-2.5 text-xs" style={{ border: '1px dashed ' + C.line, color: C.muted }}>
          When the registry publishes a new banded last-28-days metric, it appears here as <b>New</b>. It starts as supporting detail, so it cannot open reviews until someone puts it under review.
        </p>
      </div>
    );
  }

  function metricDrawer() {
    var id = drawerMetric;
    if (!id || !W.CFG.metrics[id]) return null;
    var m = effMetric(id);
    var mains = Object.keys(W.CFG.metrics).filter(function (x) { return x !== id && effMetric(x).role === 'main'; });
    var opts = metricOptions(id, curSettings());
    var setupId = metricSetupId(id, curSettings());
    var setupNow = setupId ? setupById(setupId) : null;
    var DLAB = { fontSize: 12, fontWeight: 600, color: C.muted, textTransform: 'uppercase', letterSpacing: '.03em' };
    return (
      <div>
        <div className="fixed inset-0 z-40" style={{ background: 'rgba(17,24,39,.25)' }} onClick={function () { setDrawerMetric(null); }} />
        <aside role="dialog" aria-label={'Edit ' + mTitle(id)} className="fixed top-0 right-0 bottom-0 z-50 flex w-full flex-col gap-3.5 overflow-auto bg-white"
          style={{ maxWidth: 460, padding: '20px 22px 110px', boxShadow: '-8px 0 24px rgba(0,0,0,.12)' }}>
          <div className="flex items-center justify-between gap-2"><h2 style={H2}>{mTitle(id)}</h2>{btn('Done', function () { setDrawerMetric(null); }, { small: true })}</div>
          <p className="m-0 font-mono text-xs" style={{ color: C.muted }}>{id}</p>
          <div className="flex flex-col gap-1.5"><span style={DLAB}>Role</span>
            {seg((m.figureOnly ? [] : [['main', 'Under review']]).concat([['detail', 'Supporting detail'], ['off', 'Off']]), m.role, function (r) {
              edit(mTitle(id) + ': ' + ({ main: 'under review', detail: 'supporting detail', off: 'off' })[r], function (s) { metricSet(s, id, { role: r }); });
            }, 'Role')}
            {m.figureOnly ? <p className="m-0 text-xs" style={{ color: C.muted }}>This metric has no colour thresholds, so it cannot open reviews. As supporting detail it shows its figure each week under the metric you choose.</p> : null}
          </div>
          {m.role === 'main' ? (
            <div className="flex flex-col gap-3.5">
              <div className="flex flex-col gap-1.5"><span style={DLAB}>Opens reviews for</span>
                <div className="flex flex-wrap gap-x-3 gap-y-1">
                  {LEVELS.map(function (l) {
                    var on = (m.levels || []).indexOf(l) >= 0, can = effLevelActions(l).length > 0;
                    return (
                      <label key={l} className="flex items-center gap-1.5 text-[13.5px]" style={{ opacity: can ? 1 : 0.5 }}>
                        <input type="checkbox" checked={on} disabled={!can} onChange={function () {
                          edit(mTitle(id) + ': levels', function (s) {
                            var cur = (effMetric(id).levels || []).filter(function (x) { return x !== l; });
                            if (!on) cur.push(l);
                            metricSet(s, id, { levels: LEVELS.filter(function (x) { return cur.indexOf(x) >= 0; }) });
                          });
                        }} /> {LEVEL_LABEL[l]}
                      </label>
                    );
                  })}
                </div>
                {LEVELS.some(function (l) { return !effLevelActions(l).length; }) ? <p className="m-0 text-xs" style={{ color: C.muted }}>Greyed-out levels have no actions, so they open no reviews. Change that under {link('Actions', function () { setDrawerMetric(null); setSetSec('actions'); })}.</p> : null}
              </div>
              <div className="flex flex-col gap-1.5"><span style={DLAB}>Opens a review when</span>
                <p className="m-0 text-xs" style={{ color: C.muted }}>Negative = gets worse, stays yellow or red, or becomes a data gap.</p>
                <select value={m.persistence || 1} className={INPUT} style={{ height: 38 }} onChange={function (ev) {
                  var n = Number(ev.target.value);
                  edit(mTitle(id) + ': runs in a row', function (s) { metricSet(s, id, { persistence: n }); });
                }}>
                  {[1, 2, 3].map(function (n) { return <option key={n} value={n}>{n === 1 ? 'Any negative change' : 'Negative ' + n + ' runs in a row'}</option>; })}
                </select>
              </div>
              <div className="flex flex-col gap-1.5"><span style={DLAB}>Action options offered for this metric</span>
                <p className="m-0 text-xs" style={{ color: C.muted }}>“Other” is always offered.</p>
                {ACTIONS.filter(function (a) { return allOptionsFor(a.key).length; }).map(function (a) {
                  return (
                    <div key={a.key} className="mb-1.5 flex flex-col gap-1">
                      <span className="text-xs" style={{ color: C.muted }}>{a.label}</span>
                      {allOptionsFor(a.key).filter(function (o) { return o.key !== 'image_audit'; }).map(function (o) {
                        var on = opts.indexOf(o.key) >= 0;
                        return (
                          <label key={o.key} className="flex items-start gap-2 text-[13.5px]">
                            <input type="checkbox" checked={on} onChange={function () {
                              edit(mTitle(id) + ': options', function (s) {
                                var cur = metricOptions(id, s).filter(function (k) { return k !== o.key; });
                                if (!on) cur.push(o.key);
                                metricSet(s, id, { options: cur });
                              });
                            }} />
                            <span>{o.label} <span className="text-xs" style={{ color: C.muted }}>· {(o.levels || []).map(function (l) { return LEVEL_LABEL[l]; }).join(', ')}</span></span>
                          </label>
                        );
                      })}
                    </div>
                  );
                })}
              </div>
              {W.auditOn ? (
                <div className="flex flex-col gap-2"><span style={DLAB}>AI image audit for this metric</span>
                  <p className="m-0 text-xs" style={{ color: C.muted }}>
                    Investigate offers an AI image audit for this metric once it has a saved setup. The setup (which visits, photos, AI checker, pass mark)
                    is made once in Labs’ audit tool and reused for every audit from this metric.
                  </p>
                  {field('Setup', <select value={setupId ? String(setupId) : ''} className={INPUT} style={{ height: 38 }} onChange={function (ev) {
                    var v = ev.target.value ? Number(ev.target.value) : null;
                    edit(mTitle(id) + ': image audit setup', function (s) {
                      var cur = metricOptions(id, s).filter(function (k) { return k !== 'image_audit'; });
                      if (v) cur.push('image_audit');
                      metricSet(s, id, { auditSetup: v, options: cur });
                    });
                  }}>
                    <option value="">None: AI image audit not offered</option>
                    {setupId && !setupNow ? <option value={String(setupId)}>Setup #{setupId} (no longer available)</option> : null}
                    {W.auditSetups.map(function (x) { return <option key={x.id} value={String(x.id)}>{x.name}</option>; })}
                  </select>)}
                  {setupNow ? <p className="m-0 text-xs" style={{ color: C.text }}>{setupNow.summary}{setupNow.created_by ? ' · made by ' + setupNow.created_by : ''}</p> : null}
                  <p className="m-0 text-xs" style={{ color: C.muted }}>
                    <a href={'/audit/create/?setup_name=' + encodeURIComponent('KC · ' + mTitle(id))} target="_blank" rel="noopener" className="hover:underline" style={{ color: C.indigo }}>Make a new setup in the audit tool ↗</a>
                    {' '}then {link('refresh this list', function () { setReloadKey(reloadKey + 1); })}.
                  </p>
                </div>
              ) : null}
            </div>
          ) : m.role === 'detail' ? (
            <div className="flex flex-col gap-1.5"><span style={DLAB}>Shown under</span>
              <select value={m.parent || ''} className={INPUT} style={{ height: 38 }} onChange={function (ev) {
                var v = ev.target.value || null; edit(mTitle(id) + ': shown under', function (s) { metricSet(s, id, { parent: v }); });
              }}>
                <option value="">None</option>
                {mains.map(function (x) { return <option key={x} value={x}>{mTitle(x)}</option>; })}
              </select>
            </div>
          ) : <p className="m-0 text-xs" style={{ color: C.muted }}>This metric is not shown on reviews.</p>}
          <div className="flex flex-col gap-1"><span style={DLAB}>Thresholds</span>
            <p className="m-0 text-xs">{thresholdText(id)}</p>
            <p className="m-0 text-xs" style={{ color: C.muted }}>Set in the KC Pulse registry, not here. {link('See the definition', function () { openDef(id); })}</p>
          </div>
        </aside>
      </div>
    );
  }

  function setActions() {
    return (
      <div className="flex flex-col gap-3">
        <p className="m-0" style={{ color: C.muted }}>Choose which actions the team can take at each level. A level with no actions opens no reviews.</p>
        {panel(
          <div>
            {['flw', 'llo', 'program', 'opportunity'].map(function (l) {
              var on = effLevelActions(l);
              return (
                <div key={l} className="grid items-center gap-3 py-2.5" style={{ gridTemplateColumns: '150px minmax(0,1fr)', borderBottom: '1px solid ' + C.lineSoft }}>
                  <div className="flex flex-col"><b style={{ color: C.fg, fontWeight: 500 }}>{LEVEL_LABEL[l]}</b>
                    <span className="text-xs" style={{ color: C.muted }}>{on.length ? 'opens reviews' : 'opens no reviews'}</span></div>
                  <div className="flex flex-wrap gap-1.5">
                    {ACTIONS.filter(function (a) { return a.key !== 'escalate' || ESCALATE_LEVELS.indexOf(l) >= 0; }).map(function (a) {
                      var has = on.indexOf(a.key) >= 0;
                      return (
                        <button key={a.key} type="button" aria-pressed={has} className="rounded-full px-3 py-1 text-[13px]"
                          style={has ? { background: 'rgba(56,67,208,.1)', border: '1px solid #c7cbf5', color: C.indigo, fontWeight: 500 } : { background: '#fff', border: '1px solid ' + C.line, color: C.muted }}
                          onClick={function () {
                            edit(LEVEL_LABEL[l] + ': ' + (has ? 'no ' : '') + a.label.toLowerCase(), function (s) {
                              s.levelActions = s.levelActions || {};
                              var cur = effLevelActions(l).filter(function (x) { return x !== a.key; });
                              if (!has) cur.push(a.key);
                              s.levelActions[l] = ACTIONS.map(function (x) { return x.key; }).filter(function (k) { return cur.indexOf(k) >= 0; });
                            });
                          }}>
                          {has ? '✓ ' : ''}{a.label}
                        </button>
                      );
                    })}
                  </div>
                </div>
              );
            })}
          </div>
        )}
        <h2 style={Object.assign({}, H2, { fontSize: 15, marginTop: 6 })}>Options under each action</h2>
        <p className="m-0 text-xs" style={{ color: C.muted }}>Which metrics each option suits is set per metric, under {link('Metrics', function () { setSetSec('metrics'); })}.</p>
        {panel(
          <div>
            {ACTIONS.filter(function (a) { return a.steps.length || allOptionsFor(a.key).length; }).map(function (a) {
              return (
                <div key={a.key} className="grid items-center gap-3 py-2.5" style={{ gridTemplateColumns: '130px minmax(0,1fr) auto', borderBottom: '1px solid ' + C.lineSoft }}>
                  <b style={{ color: C.fg, fontWeight: 500 }}>{a.label}</b>
                  <span className="text-xs">
                    {allOptionsFor(a.key).map(function (o) { return o.label + ' (' + (o.levels || []).map(function (l) { return LEVEL_LABEL[l]; }).join(', ') + ')'; }).concat(['Other (all levels)']).join(' · ')}
                  </span>
                  {btn('+ Add option', function () { setModal({ kind: 'addOption', action: a.key, label: '', levels: ['program', 'llo', 'flw'], metrics: Object.keys(W.CFG.metrics).filter(function (x) { return effMetric(x).role === 'main'; }) }); }, { small: true })}
                </div>
              );
            })}
            <p className="mt-2.5 mb-0 text-xs" style={{ color: C.muted }}>Formal warning and Suspend apply to the FLW or LLO as a whole, not to a metric.</p>
          </div>
        )}
      </div>
    );
  }
  // ── Chatbot tasks: which Open Chat Studio bot each uses and where it is offered. No wording lives here. ──
  // The bots a person can pick are theirs in OCS, read once when the dialog first needs them.
  var sBots = React.useState({ status: 'idle', bots: [] });
  var botsState = sBots[0], setBotsState = sBots[1];
  function loadBots() {
    setBotsState({ status: 'loading', bots: [] });
    fetch(API + 'ocs-bots/' + QS, { credentials: 'same-origin' }).then(readJson)
      .then(function (j) { setBotsState(j.bots ? { status: 'ready', bots: j.bots } : { status: 'connect', bots: [], url: j.connect_url }); })
      .catch(function (e) { setBotsState({ status: 'error', bots: [], error: String((e && e.message) || e) }); });
  }
  function chatSetTasks(s, list) { s.chatbotTasks = list; }
  function setChatbots() {
    var tasks = chatTasks(curSettings());
    function levelsText(t) { return (t.levels || []).map(function (l) { return LEVEL_LABEL[l]; }).join(', '); }
    return (
      <div className="flex flex-col gap-3">
        <p className="m-0" style={{ color: C.muted }}>Each task uses a bot in Open Chat Studio, offered under Record action → Investigate. Labs sends the bot facts (the FLW’s figures, or a survey’s questions); what it says is set in the bot.</p>
        {chatActionOn() ? null : note('Sending needs the workflow’s chatbot action, which a Labs admin switches on. Tasks set up here are kept until then.', 'warn')}
        {panel(
          <div>
            {tasks.length ? tasks.map(function (t) {
              return (
                <div key={t.id} className="grid items-center gap-3 py-2.5" style={{ gridTemplateColumns: 'minmax(0,1fr) auto', borderBottom: '1px solid ' + C.lineSoft }}>
                  <div className="flex min-w-0 flex-col">
                    <b style={{ color: C.fg, fontWeight: 500 }}>{t.name}</b>
                    <span className="text-xs" style={{ color: C.muted }}>
                      {CHAT_KIND[t.kind] ? CHAT_KIND[t.kind].label : t.kind} · bot “{t.botName || t.bot}” · {levelsText(t)} reviews
                      {t.kind === 'survey' ? (t.askQuestions !== false ? ' · questions typed when sending' : ' · the bot has its own questions') : ''}
                    </span>
                  </div>
                  <span className="flex gap-1.5">
                    {btn('Edit', function () { if (botsState.status === 'idle') loadBots(); setModal(Object.assign(cloneJ(t), { kind: 'chatTask', editing: t.id, kind2: t.kind })); }, { small: true })}
                    {btn('Remove', function () { edit('Removed chatbot task ' + t.name, function (s) { chatSetTasks(s, chatTasks(s).filter(function (x) { return x.id !== t.id; })); }); }, { small: true })}
                  </span>
                </div>
              );
            }) : <p className="m-0 py-2 text-xs" style={{ color: C.muted }}>No chatbot tasks yet.</p>}
            <div className="pt-2.5">{btn('+ Add chatbot task', function () {
              if (botsState.status === 'idle') loadBots();
              setModal({ kind: 'chatTask', editing: null, name: '', kind2: 'investigation', bot: '', botName: '', levels: ['flw'], askQuestions: true });
            }, { small: true })}</div>
          </div>
        )}
      </div>
    );
  }
  function chatTaskDialog() {
    var kind = modal.kind2 || 'investigation';
    function upd(k, v) { var n = Object.assign({}, modal); n[k] = v; setModal(n); }
    function setKind(k) { setModal(Object.assign({}, modal, { kind2: k, levels: CHAT_KIND[k].levels.slice() })); }
    var levels = (modal.levels || []).filter(function (l) { return CHAT_KIND[kind].levels.indexOf(l) >= 0; });
    var bots = botsState.bots || [];
    var known = bots.some(function (b) { return b.id === modal.bot; });
    return dialog(modal.editing ? 'Edit chatbot task' : 'Add a chatbot task', (
      <div className="flex flex-col gap-3.5">
        {field('Name', <input type="text" value={modal.name || ''} placeholder={kind === 'survey' ? 'e.g. Quick survey' : 'e.g. FLW investigation'} onChange={function (ev) { upd('name', ev.target.value); }} className={INPUT} style={{ height: 38 }} />)}
        <fieldset className="flex flex-col gap-1.5 rounded-lg px-3 pt-2 pb-2.5" style={{ border: '1px solid ' + C.line }}>
          <legend className="px-1 text-xs font-medium" style={{ color: C.muted }}>Kind</legend>
          <label className="flex items-start gap-2 text-[13.5px]"><input type="radio" name="chatkind" checked={kind === 'investigation'} onChange={function () { setKind('investigation'); }} />
            <span>Investigation <span className="text-xs" style={{ color: C.muted }}>— one conversation with the FLW about the metrics on their review</span></span></label>
          <label className="flex items-start gap-2 text-[13.5px]"><input type="radio" name="chatkind" checked={kind === 'survey'} onChange={function () { setKind('survey'); }} />
            <span>Survey <span className="text-xs" style={{ color: C.muted }}>— sent to every FLW under an LLO, opportunity or the program</span></span></label>
        </fieldset>
        {field('Bot in Open Chat Studio', botsState.status === 'loading' ? <span className="text-xs" style={{ color: C.muted }}>Loading your bots…</span>
          : botsState.status === 'connect' ? <span className="text-xs">Connect Open Chat Studio to see your bots: <a href={botsState.url} target="_blank" rel="noopener" style={{ color: C.indigo }}>connect ↗</a>, then {link('try again', loadBots)}.</span>
          : botsState.status === 'error' ? <span className="text-xs" style={{ color: '#991b1b' }}>Could not list your bots ({botsState.error}). {link('Try again', loadBots)}</span>
          : (
            <select value={modal.bot || ''} className={INPUT} style={{ height: 38 }} onChange={function (ev) {
              var b = bots.filter(function (x) { return x.id === ev.target.value; })[0];
              setModal(Object.assign({}, modal, { bot: ev.target.value, botName: b ? b.name : '' }));
            }}>
              <option value="">Choose a bot…</option>
              {modal.bot && !known ? <option value={modal.bot}>{modal.botName || modal.bot} (not in your list)</option> : null}
              {bots.map(function (b) { return <option key={b.id} value={b.id}>{b.name || b.id}</option>; })}
            </select>
          ))}
        <fieldset className="flex flex-col gap-1.5 rounded-lg px-3 pt-2 pb-2.5" style={{ border: '1px solid ' + C.line }}>
          <legend className="px-1 text-xs font-medium" style={{ color: C.muted }}>Offered on</legend>
          {CHAT_KIND[kind].levels.map(function (l) {
            var on = levels.indexOf(l) >= 0;
            return <label key={l} className="flex items-center gap-2 text-[13.5px]"><input type="checkbox" checked={on} onChange={function () {
              upd('levels', on ? levels.filter(function (x) { return x !== l; }) : levels.concat([l]));
            }} /> {LEVEL_LABEL[l]} reviews</label>;
          })}
        </fieldset>
        {kind === 'survey' ? (
          <fieldset className="flex flex-col gap-1.5 rounded-lg px-3 pt-2 pb-2.5" style={{ border: '1px solid ' + C.line }}>
            <legend className="px-1 text-xs font-medium" style={{ color: C.muted }}>Questions</legend>
            <label className="flex items-start gap-2 text-[13.5px]"><input type="radio" name="chatq" checked={modal.askQuestions !== false} onChange={function () { upd('askQuestions', true); }} />
              <span>Typed each time it is sent <span className="text-xs" style={{ color: C.muted }}>— a one-off survey, through a general survey bot</span></span></label>
            <label className="flex items-start gap-2 text-[13.5px]"><input type="radio" name="chatq" checked={modal.askQuestions === false} onChange={function () { upd('askQuestions', false); }} />
              <span>Already in the bot <span className="text-xs" style={{ color: C.muted }}>— a standing survey</span></span></label>
          </fieldset>
        ) : null}
      </div>
    ), function () { setModal(null); }, [
      <span key="c">{btn('Cancel', function () { setModal(null); })}</span>,
      <span key="s">{btn(modal.editing ? 'Update' : 'Add', function () {
        var name = String(modal.name || '').trim();
        if (!name) { toast('Give the task a name', true); return; }
        if (!modal.bot) { toast('Choose its bot', true); return; }
        if (!levels.length) { toast('Pick at least one level', true); return; }
        var id = modal.editing || (name.toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '').slice(0, 20) || 'task') + '_' + Date.now().toString(36).slice(-6);
        var t = { id: id, name: name.slice(0, 60), kind: kind, bot: modal.bot, botName: modal.botName || '', levels: levels };
        if (kind === 'survey') t.askQuestions = modal.askQuestions !== false;
        edit((modal.editing ? 'Changed' : 'Added') + ' chatbot task ' + t.name, function (s) {
          var list = chatTasks(s).filter(function (x) { return x.id !== id; });
          var at = chatTasks(s).map(function (x) { return x.id; }).indexOf(id);
          if (at >= 0) list.splice(at, 0, t); else list.push(t);
          chatSetTasks(s, list);
        });
        setModal(null);
      }, { primary: true })}</span>,
    ]);
  }
  function addOptionDialog() {
    var a = ACTIONS.filter(function (x) { return x.key === modal.action; })[0];
    var mains = Object.keys(W.CFG.metrics).filter(function (x) { return effMetric(x).role === 'main'; });
    function upd(k, v) { var n = Object.assign({}, modal); n[k] = v; setModal(n); }
    function toggle(k, v) { var cur = (modal[k] || []).filter(function (x) { return x !== v; }); if ((modal[k] || []).indexOf(v) < 0) cur.push(v); upd(k, cur); }
    return dialog('Add an option under ' + a.label, (
      <div className="flex flex-col gap-3.5">
        {field('Name', <input type="text" value={modal.label} placeholder="e.g. Spot-check visit by LLO supervisor" onChange={function (ev) { upd('label', ev.target.value); }} className={INPUT} style={{ height: 38 }} />)}
        <fieldset className="flex flex-col gap-1.5 rounded-lg px-3 pt-2 pb-2.5" style={{ border: '1px solid ' + C.line }}>
          <legend className="px-1 text-xs font-medium" style={{ color: C.muted }}>Levels</legend>
          {LEVELS.map(function (l) { return <label key={l} className="flex items-center gap-2 text-[13.5px]"><input type="checkbox" checked={modal.levels.indexOf(l) >= 0} onChange={function () { toggle('levels', l); }} /> {LEVEL_LABEL[l]}</label>; })}
        </fieldset>
        <fieldset className="flex flex-col gap-1.5 rounded-lg px-3 pt-2 pb-2.5" style={{ border: '1px solid ' + C.line }}>
          <legend className="px-1 text-xs font-medium" style={{ color: C.muted }}>Suits these metrics</legend>
          {mains.map(function (m) { return <label key={m} className="flex items-center gap-2 text-[13.5px]"><input type="checkbox" checked={modal.metrics.indexOf(m) >= 0} onChange={function () { toggle('metrics', m); }} /> {mTitle(m)}</label>; })}
        </fieldset>
      </div>
    ), function () { setModal(null); }, [
      <span key="c">{btn('Cancel', function () { setModal(null); })}</span>,
      <span key="s">{btn('Add', function () {
        var label = String(modal.label || '').trim();
        if (!label) { toast('Give the option a name', true); return; }
        if (!modal.levels.length) { toast('Pick at least one level', true); return; }
        var key = 'custom_' + Date.now().toString(36);
        var chosen = modal.metrics.slice(), levels = modal.levels.slice(), action = a.key;
        edit('Added “' + label + '” under ' + a.label, function (s) {
          s.options = s.options || {};
          s.options[key] = { label: label, action: action, levels: levels, custom: true };
          chosen.forEach(function (m) { metricSet(s, m, { options: metricOptions(m, s).concat([key]) }); });
        });
        setModal(null);
      }, { primary: true })}</span>,
    ]);
  }
  function setRun() {
    var ca = effCloseAfter();
    var auto = !!curSettings().autoApply;
    var DT = { color: C.muted };
    return (
      <div className="flex flex-col gap-3">
        <p className="m-0" style={{ color: C.muted }}>When runs arrive and what happens to reviews automatically.</p>
        {panel(
          <dl className="grid gap-x-4 gap-y-3 text-[13.5px]" style={{ gridTemplateColumns: 'max-content 1fr' }}>
            <dt style={DT}>Runs arrive</dt><dd className="m-0">When KC Pulse saves a weekly run; the reviews update straight away.</dd>
            <dt style={DT}>Suggest closing after</dt>
            <dd className="m-0">
              <select value={ca} className={INPUT} style={{ height: 32 }} onChange={function (ev) { var n = Number(ev.target.value); edit('Close after ' + n + ' green runs', function (s) { s.closeAfter = n; }); }}>
                {[1, 2, 3, 4].map(function (n) { return <option key={n} value={n}>{n}</option>; })}
              </select> consecutive runs with every metric under review green
            </dd>
            <dt style={DT}>Applied automatically</dt><dd className="m-0">Reviews that stayed the same, improved or got worse are updated on their timeline. Worse ones are flagged in Reviews for the team.</dd>
            <dt style={DT}>Waits in Triage</dt>
            <dd className="m-0">Opening a new review and closing one.
              <label className="mt-1.5 flex items-start gap-2">
                <input type="checkbox" checked={auto} onChange={function () { edit(auto ? 'Confirm in Triage' : 'Apply automatically', function (s) { s.autoApply = !auto; }); }} />
                Apply these automatically too, without confirmation (recorded as “Automatic”)
              </label>
            </dd>
            <dt style={DT}>Coaching chatbot</dt><dd className="m-0">Started by the team. Can become automatic later.</dd>
          </dl>
        )}
        <p className="m-0 text-xs" style={{ color: C.muted }}>Source: KC Pulse (workflow {W.source.source_workflow_id}).</p>
      </div>
    );
  }
  function setRules() {
    var TD = 'px-2.5 py-1.5';
    return (
      <div className="flex flex-col gap-3">
        <p className="m-0" style={{ color: C.muted }}>How a KC Pulse run turns into review changes. Nothing to edit here.</p>
        <div className="grid gap-4" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 460px), 1fr))' }}>
          {panel(
            <div>
              <h2 style={H2}>Colours to states</h2>
              <table className="mt-2 w-full text-[13px]"><tbody>
                <tr style={{ borderBottom: '1px solid ' + C.lineSoft }}><td className={TD}>green · yellow · red</td><td className={TD}>same</td></tr>
                <tr style={{ borderBottom: '1px solid ' + C.lineSoft }}><td className={TD}>unrecorded, or no data after earlier data</td><td className={TD}>{stateChip('data_gap')}</td></tr>
                <tr style={{ borderBottom: '1px solid ' + C.lineSoft }}><td className={TD}>fewer cases than the minimum</td><td className={TD}>{stateChip('too_few')}</td></tr>
                <tr><td className={TD}>not in app · not credible · no thresholds</td><td className={TD}>ignored</td></tr>
              </tbody></table>
              {stateKey()}
            </div>
          )}
          {panel(
            <div>
              <h2 style={H2}>Changes between runs</h2>
              <table className="mt-2 w-full text-[13px]">
                <thead><tr className="text-left text-xs" style={{ background: C.th, color: C.muted }}><th className={TD + ' font-medium'}>Change</th><th className={TD + ' font-medium'}>Counts as</th></tr></thead>
                <tbody>{Object.keys(CHANGE_LABEL).filter(function (k) { return k !== 'na'; }).map(function (k) {
                  return <tr key={k} style={{ borderTop: '1px solid ' + C.lineSoft }}><td className={TD}>{CHANGE_LABEL[k]}</td>
                    <td className={TD}>{NEGATIVE.indexOf(k) >= 0 ? 'Negative' : k === 'too_few' || k === 'threshold_changed' ? 'Neutral' : 'Positive'}</td></tr>;
                })}</tbody>
              </table>
            </div>
          )}
        </div>
        {panel(
          <div>
            <h2 style={H2}>Rules of thumb</h2>
            <ul className="mt-2 flex list-disc flex-col gap-1.5 pl-5 text-[13.5px]">
              <li>A week with no colour (too few cases, not applicable, or missing from the run) breaks a run of weeks: yellow or red afterwards is <b>new</b>, not “stayed”.</li>
              <li>Staying yellow or red is a concern, not “no change”: those reviews are flagged every week in Reviews until performance improves.</li>
              <li>A review is suggested for closing after every metric under review has been green for {W.CFG.closeAfter} <b>consecutive</b> runs.</li>
              <li>One open review per entity. If it is flagged again after closing, a new review opens and links to the earlier one.</li>
              <li>FLW figures are pooled across the worker’s opportunities from the underlying counts.</li>
              <li>Changing these settings reruns the rules over every week. Reviews the team opened, and their actions, comments and closes, are always kept.</li>
            </ul>
          </div>
        )}
      </div>
    );
  }
  function saveBar() {
    if (!draft) return null;
    var n = draft.changes.length;
    var pv = preview || {};
    var b = pv.before || {}, a = pv.after || {};
    return (
      <div role="region" aria-label="Unsaved changes" className="fixed z-50 flex flex-wrap items-center justify-between gap-4 rounded-xl px-4 py-3 text-white"
        style={{ left: 16, right: 16, bottom: 16, background: C.deep, boxShadow: '0 8px 24px rgba(22,0,109,.3)' }}>
        <div>
          <b>{n} unsaved change{n === 1 ? '' : 's'}</b> <span className="text-xs" style={{ color: '#dfe2ff' }}>{draft.changes.join(' · ')}</span>
          <div className="text-xs" style={{ color: '#dfe2ff' }}>
            {pv.status === 'loading' ? 'Working out what would change…'
              : pv.status === 'error' ? <span style={{ color: '#fecaca' }}>{pv.error}</span>
                : pv.status === 'ready' ? <span>Open reviews would go from <b>{b.open_reviews}</b> to <b>{a.open_reviews}</b>{a.open_reviews === b.open_reviews ? ' (no change)' : ''}
                  {' '}· Triage: {b.triage_open_new} → {a.triage_open_new} to open, {b.triage_ready_to_close} → {a.triage_ready_to_close} ready to close.
                  {' '}Reviews the team opened are kept either way.</span> : null}
          </div>
        </div>
        <div className="flex gap-2">
          <button type="button" className="rounded-full px-4 py-1.5 text-sm font-medium" style={{ border: '1px solid #fff', color: '#fff' }} onClick={function () { setDraft(null); }}>Discard</button>
          <button type="button" disabled={busy || pv.status === 'error'} className="rounded-lg px-4 py-1.5 text-sm font-medium disabled:opacity-50"
            style={{ background: '#fff', color: C.deep }} onClick={saveDraft}>Save changes</button>
        </div>
      </div>
    );
  }
  function settingsView() {
    var secs = [['metrics', 'Metrics', 'What opens reviews'], ['actions', 'Actions', 'What the team can do']]
      .concat(W.chatOn ? [['chatbots', 'Chatbot tasks', 'Investigations and surveys']] : [])
      .concat([['run', 'Weekly run', 'Schedule and closing'], ['rules', 'How the rules work', 'Reference']]);
    var body = setSec === 'actions' ? setActions() : setSec === 'chatbots' && W.chatOn ? setChatbots() : setSec === 'run' ? setRun() : setSec === 'rules' ? setRules() : setMetrics();
    var v = W.versions;
    return (
      <div className="flex flex-col gap-4" style={{ paddingBottom: draft ? 90 : 0 }}>
        {pageHead('Settings')}
        <div className="grid items-start gap-5" style={{ gridTemplateColumns: 'minmax(0, 220px) minmax(0, 1fr)' }}>
          <nav aria-label="Settings sections" className="flex flex-col gap-1">
            {secs.map(function (s) {
              var on = setSec === s[0];
              return (
                <button key={s[0]} type="button" onClick={function () { setSetSec(s[0]); }} className="flex flex-col rounded-lg px-3 py-2.5 text-left"
                  style={on ? { background: '#fff', boxShadow: 'inset 3px 0 0 ' + C.indigo } : {}}>
                  <b style={{ color: on ? C.deep : C.fg, fontWeight: 500 }}>{s[1]}</b><span className="text-xs" style={{ color: C.hint }}>{s[2]}</span>
                </button>
              );
            })}
            <div className="p-3 text-xs leading-relaxed" style={{ color: C.muted }}>
              {v.length ? <span>Rules version {v[0].number}<br />Last change: {v[0].note || 'saved'}, {fmtDate(Date.parse(v[0].saved_at))}{v[0].saved_by ? ' by ' + v[0].saved_by : ''}</span> : 'Default rules (never changed)'}
              {v.length > 1 ? <div className="mt-1.5">{link('Undo the last change', undoLast)}</div> : null}
              {v.length ? (
                <details className="mt-1.5"><summary className="cursor-pointer" style={{ color: C.indigo }}>History</summary>
                  <ul className="mt-1 flex flex-col gap-1">{v.map(function (x) {
                    return <li key={x.number}>v{x.number} · {fmtDate(Date.parse(x.saved_at))}{x.saved_by ? ' · ' + x.saved_by : ''}<br /><span style={{ color: C.hint }}>{x.note}</span></li>;
                  })}</ul>
                </details>
              ) : null}
            </div>
          </nav>
          <div className="flex min-w-0 flex-col gap-3">{body}</div>
        </div>
        {metricDrawer()}
        {saveBar()}
      </div>
    );
  }
