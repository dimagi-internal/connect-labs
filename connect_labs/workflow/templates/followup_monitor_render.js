function WorkflowUI({ definition, instance, scope, view }) {
  // ══ A follow-up study's monitor (workflow/templates/followup_monitor.py) ══
  //
  // Live (in-progress run): reads followup/monitor/data/ as the viewer, the same
  // content the monitor page shows. Completed: reads view.state.monitor, frozen
  // by the template's build_snapshot hook, and never re-reads, so a saved run is
  // the study exactly as it stood when the run was completed.
  // ES5 dialect (Babel transpiles JSX only). Inline styles: no purged classes.
  var cfg = (definition && definition.config) || {};
  var st = (view && view.state) || {};
  var completed = !!(view && view.isCompleted);
  var s = scope || {};
  var programId =
    (instance && instance.program_id) ||
    (s.program && s.program.id) ||
    (s.type === 'program' ? s.key : null) ||
    cfg.program_id;
  var planId = st.plan_id || cfg.plan_id;

  var liveState = React.useState({
    loading: !completed,
    data: null,
    error: null,
  });
  var live = liveState[0];
  var setLive = liveState[1];

  React.useEffect(
    function () {
      if (completed || !programId || !planId) return;
      var url =
        '/microplans/program/' +
        programId +
        '/plan/' +
        planId +
        '/followup/monitor/data/';
      fetch(url, { credentials: 'same-origin' })
        .then(function (r) {
          if (!r.ok)
            throw new Error(
              'The monitor could not be read (' + r.status + ').',
            );
          return r.json();
        })
        .then(function (d) {
          setLive({ loading: false, data: d, error: null });
        })
        .catch(function (e) {
          setLive({
            loading: false,
            data: null,
            error: String(e.message || e),
          });
        });
    },
    [completed, programId, planId],
  );

  var m = completed ? st.monitor : live.data;
  // workflow_save_snapshot stores its snapshot_name on the snapshot.
  var runName =
    (instance && instance.snapshot && instance.snapshot.name) ||
    (instance && instance.name) ||
    '';
  var rolling = m && m.rolling_batches ? m.rolling_batches : [];

  function pct(v) {
    if (v === null || v === undefined) return '—';
    return Math.round(Number(v) * 100) + '%';
  }
  function width(v) {
    if (v === null || v === undefined) return 0;
    return Math.max(0, Math.min(100, Math.round(Number(v) * 100)));
  }
  function pts(v) {
    if (v === null || v === undefined) return '—';
    var n = Math.round(Number(v) * 100);
    return (n > 0 ? '+' : '') + n + ' pts';
  }
  function when(iso) {
    if (!iso) return '';
    var d = new Date(iso);
    return d.toISOString().slice(0, 16).replace('T', ' ') + ' UTC';
  }

  var card = {
    background: '#fff',
    borderRadius: '0.75rem',
    boxShadow: '0 1px 2px rgba(0,0,0,.06)',
    padding: '1rem',
    marginTop: '0.75rem',
    minWidth: 0,
  };
  var small = { fontSize: '0.75rem', color: '#6b7280' };
  var bar = {
    height: '0.45rem',
    background: '#eef2ff',
    borderRadius: '999px',
    overflow: 'hidden',
    marginTop: '0.2rem',
  };
  var table = { width: '100%', borderCollapse: 'collapse', fontSize: '0.8rem' };
  var cell = {
    padding: '0.35rem 0.2rem',
    borderBottom: '1px solid #f3f4f6',
    textAlign: 'right',
    overflowWrap: 'anywhere',
  };
  var first = Object.assign({}, cell, { textAlign: 'left' });
  var flagStyle = {
    pass: { background: '#dcfce7', color: '#166534' },
    fail: { background: '#fee2e2', color: '#991b1b' },
    too_few: { background: '#f3f4f6', color: '#6b7280' },
  };
  function flag(status, text) {
    return (
      <span
        style={Object.assign(
          {
            display: 'inline-block',
            fontSize: '0.7rem',
            fontWeight: 600,
            borderRadius: '0.35rem',
            padding: '0.05rem 0.4rem',
          },
          flagStyle[status] || flagStyle.too_few,
        )}
      >
        {text}
      </span>
    );
  }

  var wrap = {
    maxWidth: '72rem',
    margin: '0 auto',
    padding: '1rem 0.75rem 3rem',
  };

  if (!planId) {
    return (
      <div style={wrap}>
        <div style={card}>
          This run names no plan. Create runs with state {'{'}plan_id{'}'}, or
          set the workflow's config.plan_id.
        </div>
      </div>
    );
  }
  if (!m) {
    return (
      <div style={wrap}>
        <div style={card}>
          {completed
            ? 'This saved run has no monitor in it.'
            : live.error || 'Reading the monitor…'}
        </div>
      </div>
    );
  }

  var mon = m.monitor || {};
  var total = mon.total || {};
  var urls = m.urls || {};
  var bc = m.backchecks || {};
  var enumerators = bc.enumerators || [];
  var qs = (enumerators[0] && enumerators[0].questions) || [];

  return (
    <div style={wrap} data-followup-monitor={completed ? 'saved' : 'live'}>
      <div style={small}>
        <a style={{ textDecoration: 'underline' }} href={urls.review}>
          ← {(m.plan && m.plan.name) || 'Plan ' + planId}
        </a>
      </div>
      <h1 style={{ fontSize: '1.25rem', fontWeight: 700, color: '#3b0764' }}>
        Follow-up survey: fieldwork by group
      </h1>
      <section
        aria-label="Run"
        style={Object.assign({}, card, {
          background: completed ? '#eef2ff' : '#f9fafb',
          border: '1px solid ' + (completed ? '#c7d2fe' : '#e5e7eb'),
          fontSize: '0.85rem',
        })}
      >
        {completed ? (
          <span>
            <b>Saved run{runName ? ': ' + runName : ''}.</b> The study exactly
            as it stood when this run was saved (
            {when(st.frozen_at || view.asOf)}). It does not change.{' '}
            <a style={{ textDecoration: 'underline' }} href={urls.monitor}>
              Open the study now
            </a>
            .
          </span>
        ) : (
          <span>
            <b>Live.</b> Save this run to keep the study as it stands now.
          </span>
        )}
      </section>

      {m.recurring ? (
        <section
          aria-label="Continuous monitoring"
          style={Object.assign({}, card, { fontSize: '0.85rem' })}
        >
          <b>Continuous monitoring.</b> A quarterly sample issued as monthly
          batches.{' '}
          {rolling.length
            ? 'The groups below pool the rolling quarter: batch' +
              (rolling.length === 1 ? ' ' : 'es ') +
              rolling.join(', ') +
              '.'
            : 'No batch issued yet.'}{' '}
          Visits read from{' '}
          {m.monitor_source === 'connect'
            ? 'Connect' +
              (m.connect && m.connect.survey_opportunity_id
                ? ': survey opportunity ' + m.connect.survey_opportunity_id
                : '') +
              (m.connect && m.connect.backcheck_opportunity_id
                ? ', back-check opportunity ' +
                  m.connect.backcheck_opportunity_id
                : '')
            : 'labs (no Connect opportunity set yet)'}
          .
        </section>
      ) : null}

      <section aria-label="Overall progress" style={card}>
        <div
          style={{
            display: 'flex',
            flexWrap: 'wrap',
            justifyContent: 'space-between',
            gap: '0.5rem',
          }}
        >
          <div>
            <div
              style={Object.assign({}, small, { textTransform: 'uppercase' })}
            >
              Households visited
            </div>
            <div style={{ fontSize: '1.5rem', fontWeight: 700 }}>
              {total.visited}{' '}
              <span
                style={{ fontSize: '1rem', fontWeight: 400, color: '#6b7280' }}
              >
                of {total.assigned}
              </span>{' '}
              <span style={{ fontSize: '1rem', color: '#4f46e5' }}>
                {pct(total.completion)}
              </span>
            </div>
          </div>
          <div style={{ fontSize: '0.85rem', color: '#4b5563', minWidth: 0 }}>
            {mon.firm ? (
              <span>
                Survey firm: <b>{mon.firm.name}</b>
                {mon.firm.demonstration_award ? ' (demonstration award)' : ''}
                {urls.call ? (
                  <span>
                    {' · '}
                    <a style={{ textDecoration: 'underline' }} href={urls.call}>
                      the call
                    </a>
                  </span>
                ) : null}
              </span>
            ) : (
              'No firm awarded yet.'
            )}
            {mon.last_visit_at ? (
              <div style={small}>
                Last visit {String(mon.last_visit_at).slice(0, 10)}
              </div>
            ) : null}
          </div>
        </div>
        <div style={bar}>
          <span
            style={{
              display: 'block',
              height: '100%',
              background: '#4f46e5',
              width: width(total.completion) + '%',
            }}
          />
        </div>
      </section>

      <div
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fit, minmax(14rem, 1fr))',
          gap: '0.75rem',
        }}
      >
        {(m.groups || []).map(function (g) {
          return (
            <section
              key={g.group}
              aria-label={g.label}
              data-group={g.group}
              style={card}
            >
              <h2 style={{ fontWeight: 600 }}>{g.label}</h2>
              <div style={small}>{g.blurb}</div>
              <div style={{ fontSize: '0.85rem', marginTop: '0.55rem' }}>
                Visited{' '}
                <span style={small}>
                  {g.visited} of {g.assigned}
                </span>{' '}
                <b style={{ float: 'right' }}>{pct(g.completion)}</b>
                <div style={bar}>
                  <span
                    style={{
                      display: 'block',
                      height: '100%',
                      background: '#4f46e5',
                      width: width(g.completion) + '%',
                    }}
                  />
                </div>
              </div>
              {(g.headline || []).map(function (h) {
                return (
                  <div
                    key={h.question}
                    style={{
                      fontSize: '0.85rem',
                      marginTop: '0.55rem',
                      color: h.few ? '#9ca3af' : undefined,
                    }}
                  >
                    {h.label}{' '}
                    <span style={small}>
                      n={h.n}
                      {h.few ? ', few answers' : ''}
                    </span>{' '}
                    <b style={{ float: 'right' }}>{pct(h.share)}</b>
                    <div style={bar}>
                      <span
                        style={{
                          display: 'block',
                          height: '100%',
                          background: h.few ? '#d1d5db' : '#0d9488',
                          width: width(h.share) + '%',
                        }}
                      />
                    </div>
                  </div>
                );
              })}
            </section>
          );
        })}
      </div>

      {(m.reach || []).length ? (
        <section aria-label="Programme reach" style={card}>
          <h2 style={{ fontWeight: 600 }}>
            Programme reach: intervention vs comparison ward
          </h2>
          <div style={{ overflowX: 'auto' }}>
            <table style={table}>
              <thead>
                <tr>
                  <th style={first}>Answer</th>
                  <th style={cell}>Interv.</th>
                  <th style={cell}>Comp.</th>
                  <th style={cell}>Diff.</th>
                </tr>
              </thead>
              <tbody>
                {m.reach.map(function (r) {
                  return (
                    <tr
                      key={r.label}
                      style={{ color: r.few ? '#9ca3af' : undefined }}
                    >
                      <td style={first}>{r.label}</td>
                      <td style={cell}>{pct(r.intervention)}</td>
                      <td style={cell}>{pct(r.comparison)}</td>
                      <td style={cell}>{pts(r.diff)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>
      ) : null}

      {m.recurring ? (
        <section aria-label="Monthly LQAS flags" style={card}>
          <h2 style={{ fontWeight: 600 }}>
            Monthly alarms (LQAS) on the list groups
          </h2>
          <div style={{ overflowX: 'auto' }}>
            <table style={table}>
              <thead>
                <tr>
                  <th style={first}>Batch</th>
                  <th style={cell}>Visited</th>
                  <th style={first}>Indicator</th>
                  <th style={cell}>Yes / n</th>
                  <th style={cell}>Rule</th>
                  <th style={cell}>Flag</th>
                </tr>
              </thead>
              <tbody>
                {(m.months || []).length === 0 ? (
                  <tr>
                    <td style={first} colSpan={6}>
                      No batch issued yet.
                    </td>
                  </tr>
                ) : null}
                {(m.months || []).map(function (mo) {
                  return (mo.lqas || []).map(function (f, i) {
                    return (
                      <tr
                        key={mo.number + '-' + f.group}
                        data-batch={mo.number}
                        data-group={f.group}
                      >
                        <td style={first}>{i === 0 ? mo.number : ''}</td>
                        <td style={cell}>
                          {i === 0 ? mo.visited + '/' + mo.assigned : ''}
                        </td>
                        <td style={first}>
                          {(f.group === 'treated'
                            ? 'Treated'
                            : 'Screened, not treated') +
                            ': ' +
                            f.indicator}
                        </td>
                        <td style={cell}>
                          {f.yes} / {f.n}
                        </td>
                        <td style={cell}>
                          {f.decision_rule === null ||
                          f.decision_rule === undefined
                            ? '—'
                            : '≥' + f.decision_rule}
                        </td>
                        <td style={cell}>
                          {flag(
                            f.status,
                            f.status === 'too_few' ? 'too few' : f.status,
                          )}
                        </td>
                      </tr>
                    );
                  });
                })}
              </tbody>
            </table>
          </div>
        </section>
      ) : null}

      {m.recurring ? (
        <section aria-label="Back checks" style={card}>
          <h2 style={{ fontWeight: 600 }}>Back checks by enumerator</h2>
          <div style={small}>
            {bc.drawn || 0} drawn, {bc.revisited || 0} re-visited. More than 15%
            disagreement is flagged for a supervisor visit.
          </div>
          <div style={{ overflowX: 'auto' }}>
            <table style={table}>
              <thead>
                <tr>
                  <th style={first}>Enumerator</th>
                  <th style={cell}>Re-visited</th>
                  {qs.map(function (q) {
                    return (
                      <th key={q.question || q.label} style={cell}>
                        {q.label}
                      </th>
                    );
                  })}
                  <th style={cell}>Overall</th>
                </tr>
              </thead>
              <tbody>
                {enumerators.length === 0 ? (
                  <tr>
                    <td style={first} colSpan={3 + qs.length}>
                      No back checks drawn yet.
                    </td>
                  </tr>
                ) : null}
                {enumerators.map(function (e) {
                  return (
                    <tr
                      key={e.enumerator || 'unknown'}
                      data-enumerator={e.enumerator}
                      style={{ color: e.flag ? '#b91c1c' : undefined }}
                    >
                      <td style={first}>
                        {e.enumerator || '(unknown)'}{' '}
                        {e.flag ? flag('fail', 'flag') : null}
                      </td>
                      <td style={cell}>
                        {e.revisited} / {e.drawn}
                      </td>
                      {(e.questions || []).map(function (q) {
                        return (
                          <td key={q.question || q.label} style={cell}>
                            {pct(q.share)} <span style={small}>n={q.n}</span>
                          </td>
                        );
                      })}
                      <td style={cell}>
                        <b>{pct(e.overall && e.overall.share)}</b>{' '}
                        <span style={small}>n={e.overall && e.overall.n}</span>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>
      ) : null}

      <section style={Object.assign({}, card, small)}>
        Shares are weighted by each household's design weight and count the
        households asked the question. A share from fewer than 20 answers is
        greyed.{' '}
        <a style={{ textDecoration: 'underline' }} href={urls.monitor}>
          Monitor page
        </a>
        {' · '}
        <a style={{ textDecoration: 'underline' }} href={urls.review}>
          Study plan
        </a>
      </section>
    </div>
  );
}
