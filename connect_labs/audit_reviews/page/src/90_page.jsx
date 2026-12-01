
  // ── Page ─────────────────────────────────────────────────────────────────────────────
  function pageHead(title, intro) {
    return (
      <div className="flex flex-col gap-1">
        <h1 style={H1}>{title}</h1>
        {intro ? <p className="m-0" style={{ color: C.muted, maxWidth: '75ch' }}>{intro}</p> : null}
      </div>
    );
  }
  function tabs() {
    var pend = triagePending().length;
    var items = [['triage', 'Triage'], ['reviews', 'Reviews'], ['calls', 'LLO calls'], ['health', 'Program health'], ['settings', 'Settings']];
    return (
      <nav className="flex flex-wrap gap-1" style={{ borderBottom: '1px solid ' + C.line }}>
        {items.map(function (it) {
          var on = tab === it[0];
          return (
            <button key={it[0]} type="button" aria-current={on ? 'page' : undefined} onClick={function () { go(it[0]); }}
              className="px-3.5 py-2.5 text-sm font-medium" style={{ color: on ? C.deep : C.muted, borderBottom: '2px solid ' + (on ? C.indigo : 'transparent'), marginBottom: -1 }}>
              {it[1]}
              {it[0] === 'triage' ? (pend
                ? <span className="ml-1.5 rounded-full px-1.5 text-[11px] font-semibold text-white" style={{ background: C.indigo }}>{pend}</span>
                : <span className="ml-1.5 text-xs" style={{ color: '#166534' }}>✓</span>) : null}
              {it[0] === 'reviews' ? <span className="ml-1.5 rounded-full px-1.5 text-[11px] font-semibold" style={{ background: '#f3f4f6', color: C.muted }}
                title="Open reviews">{W.reviews.filter(function (r) { return r.status === 'open'; }).length}</span> : null}
              {it[0] === 'calls' && callsData.list.some(function (c) { return c.status === 'planned'; }) ? <span className="ml-1.5 rounded-full px-1.5 text-[11px] font-semibold" style={{ background: '#f3f4f6', color: C.muted }}
                title="Planned calls">{callsData.list.filter(function (c) { return c.status === 'planned'; }).length}</span> : null}
              {it[0] === 'settings' && draft ? <span className="ml-1.5 inline-block rounded-full" style={{ width: 7, height: 7, background: '#f79009', verticalAlign: 2 }} /> : null}
            </button>
          );
        })}
      </nav>
    );
  }
  function banners() {
    if (!W) return null;
    return (
      <div className="flex flex-col gap-2">
        {W.preview ? note(<span><b>Preview, not live yet.</b> No go-live run is set, so nothing can be confirmed.</span>, 'warn')
          : W.source.mode === 'test' ? note(<span><b>Testing.</b> Live from the KC Pulse run for the {runLabel(W.goLiveIdx).replace('Week', 'week')}. Decisions saved here are test data and will be cleared before real go-live. KC Pulse itself is not changed.</span>)
            : null}
        {W.warnings.length ? (
          <details className="rounded-lg px-3 py-2.5 text-[13px]" style={{ background: C.warnBg, color: C.warnText }}>
            <summary className="cursor-pointer"><b>{W.warnings.length} {W.warnings.length === 1 ? 'measure was' : 'measures were'} set aside</b> because KC Pulse sent something these rules cannot read. Reviews still work; details below.</summary>
            <ul className="mt-2 list-disc pl-5">{W.warnings.map(function (w, i) { return <li key={i}>{w}</li>; })}</ul>
          </details>
        ) : null}
      </div>
    );
  }
  var body;
  if (remote.status === 'loading') body = <div className="p-7 text-center" style={Object.assign({}, CARD, { color: C.muted })}>Reading the reviews and KC Pulse’s weekly runs…</div>;
  else if (remote.status === 'error') body = <div className="rounded-lg p-4 text-sm" style={{ background: '#fee2e2', color: '#991b1b' }}>Could not read the reviews: {remote.error}</div>;
  else if (!W) body = <div className="p-7 text-center" style={Object.assign({}, CARD, { color: C.muted })}>No weekly KC Pulse run with 28-day figures yet.</div>;
  else if (!tab) body = null;
  else if (tab === 'reviews' && openRv) body = reviewPage();
  else body = tab === 'triage' ? triage() : tab === 'reviews' ? reviewsList() : tab === 'calls' ? callsView() : tab === 'health' ? health() : settingsView();

  return (
    <div className="font-sans" style={{ background: C.page, color: C.text, fontSize: 14, lineHeight: 1.45, fontVariantNumeric: 'tabular-nums', minHeight: '100%' }}>
      <div className="mx-auto flex flex-col gap-4 px-4 py-4" style={{ maxWidth: 1536 }}>
        <div className="flex flex-wrap items-baseline gap-x-2.5">
          <b style={{ color: C.deep, fontSize: 18, fontWeight: 500 }}>Connect KC Audit Review Portal</b>
          <span className="text-[13px]" style={{ color: C.muted }}>KC Pulse · weekly runs · last-28-days metrics</span>
        </div>
        {W ? tabs() : null}
        {banners()}
        {body}
      </div>
      {W ? modalView() : null}
      {W ? defModal() : null}
      {toastView()}
    </div>
  );
}
