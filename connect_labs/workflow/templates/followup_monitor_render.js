function WorkflowUI({ definition, instance, scope, view }) {
  // ══ A follow-up study's fieldwork monitor (workflow/templates/followup_monitor.py) ══
  //
  // Laid out like the rooftop Verified Monitoring dashboard (verified_monitoring_render.js):
  // a trend hero across the top whose points pick the moment the page shows, a period
  // switch (day / week, the rounds of a short study), a map, then one block of drillable
  // checks, an enumerator scorecard whose cells turn rose past their threshold, and the
  // back checks. What is new for fieldwork: the map colours every household by where it
  // stands (to go, visited, not reached, back-checked) per enumerator, the walk each
  // enumerator was planned and actually made per day is checked for distance, and the
  // study's fieldwork actions (issue, assign, back checks) sit on the page.
  //
  // Live (in-progress run): reads followup/monitor/data/ as the viewer. Completed: reads
  // view.state.monitor, frozen by the template's build_snapshot, and never re-reads.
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
    n: 0,
  });
  var live = liveState[0];
  var setLive = liveState[1];
  var periodState = React.useState('day');
  var period = periodState[0];
  var setPeriod = periodState[1];
  var selState = React.useState(null); // selected date (day view) or week number
  var sel = selState[0];
  var setSel = selState[1];
  var enumState = React.useState(''); // enumerator filter for the map + distance panel
  var selEnum = enumState[0];
  var setSelEnum = enumState[1];
  var drillState = React.useState('completed'); // which check's trend the hero shows
  var drill = drillState[0];
  var setDrill = drillState[1];
  // The steps about one person: whose work, why, and who takes over.
  var teamState = React.useState({ who: '', note: '', people: '' });
  var teamForm = teamState[0],
    setTeamForm = teamState[1];
  var actState = React.useState({
    busy: false,
    preview: null,
    result: null,
    error: null,
  });
  var act = actState[0];
  var setAct = actState[1];

  var base =
    programId && planId
      ? '/microplans/program/' + programId + '/plan/' + planId + '/followup/'
      : null;

  React.useEffect(
    function () {
      if (completed || !base) return;
      fetch(base + 'monitor/data/', { credentials: 'same-origin' })
        .then(function (r) {
          if (!r.ok)
            throw new Error(
              'The monitor could not be read (' + r.status + ').',
            );
          return r.json();
        })
        .then(function (d) {
          setLive({ loading: false, data: d, error: null, n: live.n });
        })
        .catch(function (e) {
          setLive({
            loading: false,
            data: null,
            error: String(e.message || e),
            n: live.n,
          });
        });
    },
    [completed, base, live.n],
  );

  var m = completed ? st.monitor : live.data;
  var runName =
    (instance && instance.snapshot && instance.snapshot.name) ||
    (instance && instance.name) ||
    '';

  // ---- palette (the rooftop dashboard's) ----
  var INDIGO = '#4f46e5';
  var AMBER = '#d97706';
  var INK = '#111827';
  var SUB = '#6b7280';
  var ROSE_BG = '#ffe4e6';
  var ROSE = '#9f1239';
  var STATUS = {
    locked: { color: '#ffffff', label: 'Not unlocked yet', ring: '#94a3b8' },
    to_go: { color: '#cbd5e1', label: 'To go' },
    visited: { color: '#16a34a', label: 'Interviewed' },
    not_reached: {
      color: '#f97316',
      label: 'Not reached (not home, refused, not found)',
    },
    back_check_due: { color: '#a78bfa', label: 'Interviewed, back check due' },
    back_checked: { color: '#6d28d9', label: 'Interviewed and back-checked' },
    redo: { color: '#e11d48', label: 'In doubt, to be interviewed again' },
    redone: { color: '#0d9488', label: 'Interviewed again by somebody else' },
  };
  var ENUM_COLORS = [
    '#2563eb',
    '#db2777',
    '#059669',
    '#d97706',
    '#7c3aed',
    '#0891b2',
    '#65a30d',
    '#dc2626',
  ];

  function pct(v) {
    if (v === null || v === undefined) return '—';
    return Math.round(Number(v) * 100) + '%';
  }
  function num(v, d) {
    if (v === null || v === undefined) return '—';
    return Number(v).toFixed(d || 0);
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
  function dayLabel(iso) {
    if (!iso) return '';
    var d = new Date(iso + 'T12:00:00Z');
    var mon = [
      'Jan',
      'Feb',
      'Mar',
      'Apr',
      'May',
      'Jun',
      'Jul',
      'Aug',
      'Sep',
      'Oct',
      'Nov',
      'Dec',
    ][d.getUTCMonth()];
    return d.getUTCDate() + ' ' + mon;
  }

  var card = {
    background: '#fff',
    borderRadius: '0.75rem',
    boxShadow: '0 1px 2px rgba(0,0,0,.06)',
    padding: '1rem',
    marginTop: '0.75rem',
    minWidth: 0,
  };
  var small = { fontSize: '0.75rem', color: SUB };
  var h2 = { fontWeight: 700, fontSize: '1rem', color: INK, margin: 0 };
  var table = { width: '100%', borderCollapse: 'collapse', fontSize: '0.8rem' };
  var cell = {
    padding: '0.35rem 0.3rem',
    borderBottom: '1px solid #f3f4f6',
    textAlign: 'right',
    overflowWrap: 'anywhere',
  };
  var first = Object.assign({}, cell, { textAlign: 'left' });
  var head = Object.assign({}, cell, {
    color: SUB,
    fontWeight: 600,
    fontSize: '0.72rem',
    overflowWrap: 'normal',
  });
  var headFirst = Object.assign({}, head, { textAlign: 'left' });
  var scroll = { overflowX: 'auto', maxWidth: '100%' };
  var wrap = {
    maxWidth: '76rem',
    margin: '0 auto',
    padding: '1rem 0.75rem 3rem',
  };
  var flagStyle = {
    pass: { background: '#dcfce7', color: '#166534' },
    fail: { background: '#fee2e2', color: '#991b1b' },
    too_few: { background: '#f3f4f6', color: '#6b7280' },
    ok: { background: '#dcfce7', color: '#166534' },
    review: { background: '#fef3c7', color: '#92400e' },
    flag: { background: '#fee2e2', color: '#991b1b' },
  };
  function chip(status, text) {
    return (
      <span
        style={Object.assign(
          {
            display: 'inline-block',
            fontSize: '0.7rem',
            fontWeight: 600,
            borderRadius: '0.35rem',
            padding: '0.05rem 0.4rem',
            whiteSpace: 'nowrap',
          },
          flagStyle[status] || flagStyle.too_few,
        )}
      >
        {text}
      </span>
    );
  }
  function linkBtn(href, text, primary) {
    return (
      <a
        href={href}
        style={{
          display: 'inline-block',
          padding: '0.35rem 0.7rem',
          borderRadius: '0.5rem',
          fontSize: '0.8rem',
          fontWeight: 600,
          textDecoration: 'none',
          background: primary ? INDIGO : '#eef2ff',
          color: primary ? '#fff' : '#3730a3',
          marginRight: '0.4rem',
          marginTop: '0.3rem',
        }}
      >
        {text}
      </a>
    );
  }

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

  var urls = m.urls || {};
  var fw = m.fieldwork || null;
  var bc = m.backchecks || {};
  var bcEnumerators = bc.enumerators || [];
  var qs = (bcEnumerators[0] && bcEnumerators[0].questions) || [];
  var periodWord =
    (fw && fw.period_label) || (m.cadence === 'week' ? 'Week' : 'Month');
  var pages = m.connect_pages || {};

  // ── header ────────────────────────────────────────────────────────────────
  var header = (
    <div>
      <div style={small}>
        <a style={{ textDecoration: 'underline' }} href={urls.review}>
          ← {(m.plan && m.plan.name) || 'Plan ' + planId}
        </a>
      </div>
      <h1
        style={{
          fontSize: '1.3rem',
          fontWeight: 800,
          color: '#3b0764',
          margin: '0.25rem 0 0',
        }}
      >
        Follow-up survey: fieldwork monitor
      </h1>
      <div style={Object.assign({}, small, { marginTop: '0.2rem' })}>
        {completed ? (
          <span>
            <b>Saved run{runName ? ': ' + runName : ''}</b>, the study as it
            stood when saved ({when(st.frozen_at || (view && view.asOf))}). It
            does not change.{' '}
            <a style={{ textDecoration: 'underline' }} href={urls.monitor}>
              Open the study now
            </a>
          </span>
        ) : (
          <span>
            <b>Live.</b> Save a run to keep the study as it stands now.
          </span>
        )}
        {fw && fw.as_of ? ' Fieldwork data to ' + dayLabel(fw.as_of) + '.' : ''}
        {' Visits read from ' +
          (m.monitor_source === 'connect' ? 'Connect.' : 'Labs.')}
      </div>
    </div>
  );

  // ── where the work is done: Connect's management pages ────────────────────
  var connectBox =
    (pages.survey && pages.survey.length) ||
    (pages.backcheck && pages.backcheck.length) ? (
      <section
        aria-label="Manage in Connect"
        style={Object.assign({}, card, {
          background: '#f5f3ff',
          border: '1px solid #ddd6fe',
        })}
      >
        <h2 style={h2}>Manage the work in Connect</h2>
        <div style={small}>
          The fieldwork actions upload and assign work areas in Connect as you.
          These open its pages for this study's opportunities.
        </div>
        <div>
          {(pages.survey || []).map(function (p, i) {
            return (
              <span key={'s' + i}>{linkBtn(p.url, p.label, i === 0)}</span>
            );
          })}
        </div>
        <div>
          {(pages.backcheck || []).map(function (p, i) {
            return <span key={'b' + i}>{linkBtn(p.url, p.label, false)}</span>;
          })}
        </div>
      </section>
    ) : null;

  if (!fw) {
    return (
      <div style={wrap}>
        {header}
        {connectBox}
        <div style={card}>
          This study is not run as continuous monitoring, so it has no fieldwork
          checks.
        </div>
      </div>
    );
  }

  var daily = fw.daily || [];
  var weekly = fw.weekly || [];
  var series = period === 'day' ? daily : weekly;
  var selIndex = -1;
  for (var si = 0; si < series.length; si++) {
    var key = period === 'day' ? series[si].date : series[si].week;
    if (key === sel) selIndex = si;
  }
  if (selIndex < 0) {
    // Default to the last period with any fieldwork.
    for (var sj = series.length - 1; sj >= 0; sj--) {
      if (series[sj].attempted) {
        selIndex = sj;
        break;
      }
    }
    // No visits yet: leave no day selected. The last PLANNED day would read as a team
    // that is behind before it has started.
    if (selIndex < 0 && fw.as_of) selIndex = series.length - 1;
  }
  var beforeFieldwork = !fw.as_of;
  var cur = series[selIndex] || {};
  var curTo = period === 'day' ? cur.date : cur.to;

  // ── the checks a day (or week) is read on; each has a trend ──────────────
  var CHECKS = [
    {
      key: 'completed',
      label: 'Interviews completed',
      get: function (r) {
        return r.completed;
      },
      fmt: function (v) {
        return num(v);
      },
      note: 'Against the work plan: ',
    },
    {
      key: 'response_rate',
      label: 'Household response',
      get: function (r) {
        return r.response_rate;
      },
      fmt: pct,
      note: "Completed ÷ attempted (DHS's household response rate).",
    },
    {
      key: 'refused',
      label: 'Refusals',
      get: function (r) {
        return r.refused;
      },
      fmt: function (v) {
        return num(v);
      },
      note: 'Households that refused. Not home and not found are counted apart.',
    },
    {
      key: 'median_minutes',
      label: 'Median interview',
      get: function (r) {
        return r.median_minutes;
      },
      fmt: function (v) {
        return v === null || v === undefined ? '—' : num(v) + ' min';
      },
      note: 'Form opened to form finished, completed interviews.',
    },
    {
      key: 'short_share',
      label: 'Interviews under 10 min',
      get: function (r) {
        return r.short_share;
      },
      fmt: pct,
      note: 'Speeding: "extremely short surveys might be an indication that the surveyor fabricated the data" (J-PAL).',
    },
    {
      key: 'gps_away_share',
      label: 'GPS over 15 m from the household',
      get: function (r) {
        return r.gps_away_share;
      },
      fmt: pct,
      note: "The rooftop dashboard's 15 m check; no published survey threshold exists.",
    },
    {
      key: 'dont_know_share',
      label: '"Don\'t know" answers',
      get: function (r) {
        return r.dont_know_share;
      },
      fmt: pct,
      note: 'Share of asked questions answered "don\'t know".',
    },
  ];
  var drillCheck = CHECKS[0];
  for (var ci = 0; ci < CHECKS.length; ci++)
    if (CHECKS[ci].key === drill) drillCheck = CHECKS[ci];

  // ── hero: the trend across the study, clickable ───────────────────────────
  function trendChart() {
    var W = 900;
    var H = 230;
    var L = 44;
    var R = 12;
    var T = 18;
    var B = 34;
    var n = series.length;
    if (!n) return <div style={small}>No batch is issued yet.</div>;
    var cumulative = drill === 'completed';
    // Nothing is known after the last day with fieldwork data: the line stops there.
    var asOf = fw.as_of || '';
    var vals = series.map(function (r) {
      var start = period === 'day' ? r.date : r.from;
      if (!asOf || start > asOf) return null;
      return cumulative ? r.cumulative_completed : drillCheck.get(r);
    });
    var plan = series.map(function (r) {
      return r.cumulative_planned;
    });
    var isShare = /share|rate/.test(drill);
    var max = 1;
    vals.concat(cumulative ? plan : []).forEach(function (v) {
      if (v !== null && v !== undefined && v > max) max = v;
    });
    if (isShare) max = Math.max(max, 0.2);
    // Whole-number axes: an even maximum, so the middle tick is a whole number too.
    else max = Math.max(2, Math.ceil(max / 2) * 2);
    var step = (W - L - R) / Math.max(1, n);
    function x(i) {
      return L + step * i + step / 2;
    }
    function y(v) {
      return T + (H - T - B) * (1 - v / max);
    }
    function line(arr) {
      var d = '';
      arr.forEach(function (v, i) {
        if (v === null || v === undefined) return;
        d += (d ? ' L' : 'M') + x(i).toFixed(1) + ' ' + y(v).toFixed(1);
      });
      return d;
    }
    var ticks = [0, 0.5, 1].map(function (f) {
      return f * max;
    });
    return (
      <svg
        viewBox={'0 0 ' + W + ' ' + H}
        style={{ width: '100%', height: 'auto', display: 'block' }}
        role="img"
        aria-label={drillCheck.label + ' by ' + period}
      >
        {ticks.map(function (t, i) {
          return (
            <g key={'t' + i}>
              <line x1={L} x2={W - R} y1={y(t)} y2={y(t)} stroke="#eef2f7" />
              <text
                x={L - 6}
                y={y(t) + 4}
                fontSize="11"
                textAnchor="end"
                fill={SUB}
              >
                {isShare ? Math.round(t * 100) + '%' : Math.round(t)}
              </text>
            </g>
          );
        })}
        {series.map(function (r, i) {
          var on = i === selIndex;
          return (
            <g
              key={'c' + i}
              style={{ cursor: 'pointer' }}
              onClick={function () {
                setSel(period === 'day' ? r.date : r.week);
              }}
            >
              <rect
                x={x(i) - step / 2}
                y={T}
                width={step}
                height={H - T - B}
                fill={on ? '#eef2ff' : 'transparent'}
              />
              {!cumulative && vals[i] !== null && vals[i] !== undefined ? (
                <rect
                  x={x(i) - Math.min(14, step / 3)}
                  y={y(vals[i])}
                  width={Math.min(28, (2 * step) / 3)}
                  height={Math.max(0, H - B - y(vals[i]))}
                  fill={on ? INDIGO : '#a5b4fc'}
                  rx="2"
                />
              ) : null}
              {period === 'day' ? (
                <text
                  x={x(i)}
                  y={H - B + 14}
                  fontSize="10"
                  textAnchor="middle"
                  fill={on ? INK : SUB}
                >
                  {n > 16 && i % 2 ? '' : dayLabel(r.date)}
                </text>
              ) : (
                <text
                  x={x(i)}
                  y={H - B + 14}
                  fontSize="11"
                  textAnchor="middle"
                  fill={on ? INK : SUB}
                >
                  {'Week ' + r.week}
                </text>
              )}
              {period === 'day' && r.weekday === 'Sun' ? (
                <text
                  x={x(i)}
                  y={H - B + 26}
                  fontSize="9"
                  textAnchor="middle"
                  fill="#9ca3af"
                >
                  rest
                </text>
              ) : null}
            </g>
          );
        })}
        {cumulative ? (
          <path
            d={line(plan)}
            fill="none"
            stroke="#94a3b8"
            strokeWidth="2"
            strokeDasharray="5 4"
          />
        ) : null}
        {cumulative ? (
          <path d={line(vals)} fill="none" stroke={INDIGO} strokeWidth="3" />
        ) : null}
        {cumulative
          ? vals.map(function (v, i) {
              return v === null || v === undefined ? null : (
                <circle
                  key={'p' + i}
                  cx={x(i)}
                  cy={y(v)}
                  r={i === selIndex ? 5 : 3}
                  fill={INDIGO}
                />
              );
            })
          : null}
      </svg>
    );
  }

  function spark(check) {
    // Days still to come have no value: the line ends at the last day of data.
    var arr = daily.map(function (d) {
      return fw.as_of && d.date > fw.as_of ? null : check.get(d);
    });
    var mx = 0;
    arr.forEach(function (v) {
      if (v !== null && v !== undefined && v > mx) mx = v;
    });
    if (!mx) mx = 1;
    var w = 120;
    var h = 26;
    var d = '';
    arr.forEach(function (v, i) {
      if (v === null || v === undefined) return;
      var px = (w * i) / Math.max(1, arr.length - 1);
      var py = h - 2 - ((h - 4) * v) / mx;
      d += (d ? ' L' : 'M') + px.toFixed(1) + ' ' + py.toFixed(1);
    });
    return (
      <svg
        viewBox={'0 0 ' + w + ' ' + h}
        style={{ width: '100%', height: '26px', display: 'block' }}
        aria-hidden="true"
      >
        <path d={d} fill="none" stroke={INDIGO} strokeWidth="1.5" />
      </svg>
    );
  }

  var hero = (
    <section aria-label="Trend" style={card}>
      <div
        style={{
          display: 'flex',
          flexWrap: 'wrap',
          justifyContent: 'space-between',
          alignItems: 'baseline',
          gap: '0.5rem',
        }}
      >
        <h2 style={h2}>
          {drill === 'completed'
            ? 'Interviews completed against the work plan'
            : drillCheck.label}
          <span style={Object.assign({}, small, { fontWeight: 400 })}>
            {drill === 'completed'
              ? '  (solid: done to date; dashed: planned to date)'
              : '  by ' + period}
          </span>
        </h2>
        <div role="tablist" aria-label="Period">
          {['day', 'week'].map(function (p) {
            var on = period === p;
            return (
              <button
                key={p}
                role="tab"
                aria-selected={on}
                onClick={function () {
                  setPeriod(p);
                  setSel(null);
                }}
                style={{
                  border: '1px solid ' + (on ? INDIGO : '#e5e7eb'),
                  background: on ? INDIGO : '#fff',
                  color: on ? '#fff' : INK,
                  borderRadius: '0.5rem',
                  padding: '0.25rem 0.7rem',
                  marginLeft: '0.3rem',
                  fontSize: '0.8rem',
                  fontWeight: 600,
                }}
              >
                {p === 'day' ? 'Daily' : 'Weekly'}
              </button>
            );
          })}
        </div>
      </div>
      {trendChart()}
      <div style={small}>Click a {period} to read the page as of then.</div>
    </section>
  );

  // ── before the first visit: what is issued, who has it, and when it is planned ──
  var plannedDays = (fw.distance && fw.distance.planned) || [];
  var issuedPoints = (fw.map && fw.map.points) || [];
  var assignedCount = issuedPoints.filter(function (p) {
    return p.enumerator;
  }).length;
  var plannedWho = [];
  var plannedDates = [];
  plannedDays.forEach(function (d) {
    if (plannedWho.indexOf(d.enumerator) < 0) plannedWho.push(d.enumerator);
    if (plannedDates.indexOf(d.date) < 0) plannedDates.push(d.date);
  });
  plannedWho.sort();
  plannedDates.sort();
  var readyBlock = (
    <section aria-label="Before fieldwork" style={card}>
      <h2 style={h2}>No visits yet</h2>
      <div style={{ marginTop: '0.3rem', fontSize: '0.9rem' }}>
        {issuedPoints.length}
        {' households issued' +
          (fw.first_issue ? ' on ' + dayLabel(fw.first_issue) : '') +
          '. '}
        {assignedCount
          ? assignedCount +
            ' assigned to ' +
            plannedWho.length +
            (plannedWho.length === 1 ? ' enumerator' : ' enumerators') +
            (plannedDates.length
              ? ', with visits planned from ' +
                dayLabel(plannedDates[0]) +
                ' to ' +
                dayLabel(plannedDates[plannedDates.length - 1]) +
                '.'
              : '.')
          : 'None assigned to an enumerator yet, so there is no work plan.'}
      </div>
      <div style={small}>
        The daily checks, back checks and answers appear with the first visit.
      </div>
    </section>
  );

  // ── the whole plan, confirmed before fieldwork: each week against it ──────
  var fullPlan = fw.plan || null;
  var period1 = fw.period_label || 'Week';
  var planBlock = fullPlan ? (
    <section aria-label="The plan" style={card}>
      <h2 style={h2}>
        {fullPlan.completed + ' of ' + fullPlan.households + ' interviewed'}
      </h2>
      <div style={small}>
        {'One plan for all ' +
          fullPlan.households +
          ' households, ' +
          dayLabel(fullPlan.first_day) +
          ' to ' +
          dayLabel(fullPlan.last_day) +
          ', confirmed on ' +
          dayLabel(String(fullPlan.confirmed_at).slice(0, 10)) +
          '. Each ' +
          period1.toLowerCase() +
          "'s households appear in the enumerators' app when it is unlocked."}
      </div>
      <div style={scroll}>
        <table style={Object.assign({}, table, { marginTop: '0.4rem' })}>
          <thead>
            <tr>
              <th style={headFirst}>{period1}</th>
              <th style={head}>Unlock</th>
              <th style={head}>Planned visits</th>
              <th style={head}>Households</th>
              <th style={head}>Visited</th>
              <th style={head}>Interviewed</th>
              <th style={head}>Field days needed</th>
            </tr>
          </thead>
          <tbody>
            {(fullPlan.weeks || []).map(function (w) {
              return (
                <tr key={w.number}>
                  <td style={first}>{period1 + ' ' + w.number}</td>
                  <td style={cell}>
                    {w.unlocked_at
                      ? 'Unlocked ' +
                        dayLabel(String(w.unlocked_at).slice(0, 10))
                      : 'Due ' + dayLabel(w.unlocks)}
                  </td>
                  <td style={cell}>
                    {dayLabel(w.first_day) + ' to ' + dayLabel(w.last_day)}
                  </td>
                  <td style={cell}>{w.households}</td>
                  <td style={cell}>{w.attempted}</td>
                  <td style={cell}>{w.completed}</td>
                  <td style={cell}>
                    {w.enumerator_days +
                      (w.enumerator_days_available
                        ? ' of ' + w.enumerator_days_available
                        : '')}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  ) : null;

  // ── the checks for the selected period, each opening its trend ────────────
  var checks = (
    <section aria-label="Checks" style={card}>
      <h2 style={h2}>
        {period === 'day'
          ? dayLabel(cur.date) + ' (' + (cur.weekday || '') + ')'
          : 'Week ' +
            cur.week +
            ': ' +
            dayLabel(cur.from) +
            ' to ' +
            dayLabel(cur.to)}
      </h2>
      <div
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fill, minmax(10.5rem, 1fr))',
          gap: '0.5rem',
          marginTop: '0.5rem',
        }}
      >
        {CHECKS.map(function (c) {
          var on = c.key === drill;
          var v = c.get(cur);
          return (
            <button
              key={c.key}
              onClick={function () {
                setDrill(c.key);
              }}
              aria-pressed={on}
              style={{
                textAlign: 'left',
                border: '1px solid ' + (on ? INDIGO : '#e5e7eb'),
                background: on ? '#eef2ff' : '#fff',
                borderRadius: '0.6rem',
                padding: '0.5rem',
                cursor: 'pointer',
              }}
            >
              <div style={small}>{c.label}</div>
              <div style={{ fontSize: '1.2rem', fontWeight: 800, color: INK }}>
                {c.fmt(v)}
                {c.key === 'completed' ? (
                  <span style={Object.assign({}, small, { fontWeight: 400 })}>
                    {' of ' + (cur.planned || 0) + ' planned'}
                  </span>
                ) : null}
              </div>
              {spark(c)}
            </button>
          );
        })}
      </div>
      <div style={Object.assign({}, small, { marginTop: '0.4rem' })}>
        {drillCheck.key === 'completed'
          ? 'Done to date: ' +
            (cur.cumulative_completed || 0) +
            ' of ' +
            (cur.cumulative_planned || 0) +
            ' planned to date. ' +
            (period === 'day'
              ? 'On this day: not home '
              : 'In this week: not home ') +
            (cur.not_home || 0) +
            ', refused ' +
            (cur.refused || 0) +
            ', not found ' +
            (cur.not_found || 0) +
            '.'
          : drillCheck.note}
      </div>
    </section>
  );

  // ── map: every household, by where it stands ─────────────────────────────
  var points = (fw.map && fw.map.points) || [];
  // Everyone with visits, then everyone in the work plan who has none yet.
  var enumRows = (fw.enumerators || []).slice();
  plannedWho.forEach(function (name) {
    var known = enumRows.some(function (e) {
      return e.enumerator === name;
    });
    if (!known) enumRows.push({ enumerator: name, attempted: 0, flags: [] });
  });
  enumRows.sort(function (a, b) {
    return a.enumerator < b.enumerator
      ? -1
      : a.enumerator > b.enumerator
        ? 1
        : 0;
  });
  var enumNames = enumRows.map(function (e) {
    return e.enumerator;
  });
  var assignedTo = {};
  // A week still locked is planned, not assigned: nobody has it in their app yet.
  var lockedCount = 0;
  points.forEach(function (p) {
    if (p.status === 'locked') lockedCount += 1;
    else if (p.enumerator)
      assignedTo[p.enumerator] = (assignedTo[p.enumerator] || 0) + 1;
  });
  // Before fieldwork every household is "to go", so the map shows who has which instead.
  var colourByEnum = beforeFieldwork && assignedCount > 0;
  // Once a week is unlocked, the ones that are not stay hollow.
  var showLocked =
    colourByEnum && lockedCount > 0 && lockedCount < points.length;
  var plannedFor = {};
  points.forEach(function (p) {
    if (p.enumerator)
      plannedFor[p.enumerator] = (plannedFor[p.enumerator] || 0) + 1;
  });
  function enumColor(name) {
    var i = enumNames.indexOf(name);
    return ENUM_COLORS[(i < 0 ? 0 : i) % ENUM_COLORS.length];
  }
  // A household's standing as of the selected moment: visits after it don't count yet.
  function statusAt(p) {
    if (p.status === 'locked') return 'locked';
    if (!curTo || !p.visited || p.visited <= curTo) return p.status;
    return 'to_go';
  }
  function wardPolys(f) {
    return f.geometry.type === 'Polygon'
      ? [f.geometry.coordinates]
      : f.geometry.coordinates;
  }
  function insideRing(x, y, ring) {
    var inside = false;
    for (var i = 0, j = ring.length - 1; i < ring.length; j = i++) {
      if (
        ring[i][1] > y !== ring[j][1] > y &&
        x <
          ((ring[j][0] - ring[i][0]) * (y - ring[i][1])) /
            (ring[j][1] - ring[i][1]) +
            ring[i][0]
      )
        inside = !inside;
    }
    return inside;
  }
  // Where a ward's name goes: the emptiest spot inside it, clear of its boundary and
  // of the households. Everything here is in the drawing's own units.
  function labelSpot(rings, dots, W, H, half) {
    var best = null;
    var clear = -1;
    for (var gx = half + 6; gx <= W - half - 6; gx += 18) {
      for (var gy = 20; gy <= H - 14; gy += 14) {
        var least = 1e9;
        // The text is wide: its two ends and its middle must all be inside and clear.
        for (var e = -1; e <= 1 && least > clear; e++) {
          var tx = gx + e * half;
          var inWard = rings.some(function (g) {
            return insideRing(tx, gy, g);
          });
          if (!inWard) {
            least = -1;
            break;
          }
          for (var a = 0; a < rings.length; a++) {
            for (var b = 0; b < rings[a].length; b++) {
              least = Math.min(
                least,
                Math.hypot(rings[a][b][0] - tx, rings[a][b][1] - gy),
              );
            }
          }
          for (var c = 0; c < dots.length; c++) {
            least = Math.min(
              least,
              Math.hypot(dots[c][0] - tx, dots[c][1] - gy),
            );
          }
        }
        if (least > clear) {
          clear = least;
          best = [gx, gy];
        }
      }
    }
    return best;
  }
  function mapSvg() {
    var wards = (m.map_wards && m.map_wards.features) || [];
    var minX = 999;
    var maxX = -999;
    var minY = 999;
    var maxY = -999;
    function grow(lon, lat) {
      if (lon < minX) minX = lon;
      if (lon > maxX) maxX = lon;
      if (lat < minY) minY = lat;
      if (lat > maxY) maxY = lat;
    }
    points.forEach(function (p) {
      grow(p.lon, p.lat);
    });
    // The view is the households plus the wards around them, but a ward much larger than
    // the sample may add at most a third of the sample's span on each side.
    var box = [minX, maxX, minY, maxY];
    wards.forEach(function (f) {
      wardPolys(f).forEach(function (poly) {
        poly[0].forEach(function (c) {
          grow(c[0], c[1]);
        });
      });
    });
    if (points.length) {
      var roomX = (box[1] - box[0]) / 3;
      var roomY = (box[3] - box[2]) / 3;
      minX = Math.max(minX, box[0] - roomX);
      maxX = Math.min(maxX, box[1] + roomX);
      minY = Math.max(minY, box[2] - roomY);
      maxY = Math.min(maxY, box[3] + roomY);
    }
    if (minX > maxX) return <div style={small}>Nothing to map yet.</div>;
    var padX = (maxX - minX) * 0.06 + 0.002;
    var padY = (maxY - minY) * 0.06 + 0.002;
    minX -= padX;
    maxX += padX;
    minY -= padY;
    maxY += padY;
    var W = 900;
    var k = Math.cos(((minY + maxY) / 2) * (Math.PI / 180));
    var H = Math.max(
      260,
      Math.min(620, (W * (maxY - minY)) / ((maxX - minX) * k)),
    );
    function px(lon) {
      return ((lon - minX) / (maxX - minX)) * W;
    }
    function py(lat) {
      return H - ((lat - minY) / (maxY - minY)) * H;
    }
    function ring(r) {
      return (
        r
          .map(function (c, i) {
            return (
              (i ? 'L' : 'M') + px(c[0]).toFixed(1) + ' ' + py(c[1]).toFixed(1)
            );
          })
          .join(' ') + ' Z'
      );
    }
    var routes = ((fw.distance && fw.distance.planned) || []).filter(
      function (d) {
        return (
          selEnum && d.enumerator === selEnum && (!curTo || d.date <= curTo)
        );
      },
    );
    return (
      <svg
        viewBox={'0 0 ' + W + ' ' + H}
        style={{
          width: '100%',
          height: 'auto',
          display: 'block',
          background: '#f8fafc',
          borderRadius: '0.5rem',
        }}
        role="img"
        aria-label="Households by status"
      >
        {wards.map(function (f, i) {
          var polys =
            f.geometry.type === 'Polygon'
              ? [f.geometry.coordinates]
              : f.geometry.coordinates;
          var inter = f.properties.arm === 'intervention';
          return (
            <g key={'w' + i}>
              {polys.map(function (poly, j) {
                return (
                  <path
                    key={j}
                    d={poly.map(ring).join(' ')}
                    fill={
                      inter ? 'rgba(79,70,229,0.07)' : 'rgba(217,119,6,0.07)'
                    }
                    stroke={inter ? INDIGO : AMBER}
                    strokeWidth="1.5"
                  />
                );
              })}
            </g>
          );
        })}
        {routes.map(function (d, i) {
          var path = d.path || [];
          return (
            <polyline
              key={'r' + i}
              points={path
                .map(function (c) {
                  return px(c[0]).toFixed(1) + ',' + py(c[1]).toFixed(1);
                })
                .join(' ')}
              fill="none"
              stroke={enumColor(d.enumerator)}
              strokeWidth="1.6"
              strokeOpacity="0.8"
            />
          );
        })}
        {points.map(function (p) {
          var stNow = statusAt(p);
          var dim = selEnum && p.enumerator !== selEnum;
          var byEnum = colourByEnum && !(showLocked && p.status === 'locked');
          return (
            <circle
              key={p.id}
              cx={px(p.lon)}
              cy={py(p.lat)}
              r={dim ? 2.5 : 4.2}
              fill={
                byEnum && p.enumerator
                  ? enumColor(p.enumerator)
                  : STATUS[stNow]
                    ? STATUS[stNow].color
                    : '#cbd5e1'
              }
              stroke={
                selEnum && !dim
                  ? enumColor(p.enumerator)
                  : !byEnum && (STATUS[stNow] || {}).ring
                    ? STATUS[stNow].ring
                    : '#ffffff'
              }
              strokeWidth={selEnum && !dim ? 1.6 : 0.8}
              opacity={dim ? 0.35 : 1}
            >
              <title>
                {p.id +
                  ' · ' +
                  (STATUS[stNow] || {}).label +
                  (p.enumerator ? ' · ' + p.enumerator : '') +
                  (p.planned ? ' · planned ' + dayLabel(p.planned) : '')}
              </title>
            </circle>
          );
        })}
        {wards.map(function (f, i) {
          var name =
            f.properties.ward +
            (f.properties.arm === 'intervention'
              ? ' (intervention)'
              : ' (comparison)');
          var at = labelSpot(
            wardPolys(f).map(function (poly) {
              return poly[0].map(function (c) {
                return [px(c[0]), py(c[1])];
              });
            }),
            points.map(function (p) {
              return [px(p.lon), py(p.lat)];
            }),
            W,
            H,
            name.length * 3.4,
          );
          var first0 = wardPolys(f)[0][0][0];
          return (
            <text
              key={'l' + i}
              x={at ? at[0] : Math.max(90, Math.min(W - 90, px(first0[0])))}
              y={at ? at[1] : Math.max(14, Math.min(H - 6, py(first0[1])))}
              textAnchor="middle"
              fontSize="12"
              fontWeight="700"
              stroke="#ffffff"
              strokeWidth="3"
              paintOrder="stroke"
              fill={f.properties.arm === 'intervention' ? INDIGO : AMBER}
            >
              {name}
            </text>
          );
        })}
      </svg>
    );
  }
  var counts = {};
  points.forEach(function (p) {
    var k2 = statusAt(p);
    counts[k2] = (counts[k2] || 0) + 1;
  });
  var mapBlock = (
    <section aria-label="Map" style={card}>
      <div
        style={{
          display: 'flex',
          flexWrap: 'wrap',
          justifyContent: 'space-between',
          alignItems: 'baseline',
          gap: '0.5rem',
        }}
      >
        <h2 style={h2}>
          {colourByEnum
            ? 'Who visits which household'
            : 'Where the work stands' + (curTo ? ', ' + dayLabel(curTo) : '')}
        </h2>
        {enumNames.length ? (
          <label style={small}>
            Enumerator{' '}
            <select
              value={selEnum}
              onChange={function (e) {
                setSelEnum(e.target.value);
              }}
              style={{
                fontSize: '0.8rem',
                border: '1px solid #e5e7eb',
                borderRadius: '0.4rem',
                padding: '0.15rem 0.3rem',
              }}
            >
              <option value="">Everyone</option>
              {enumNames.map(function (n2) {
                return (
                  <option key={n2} value={n2}>
                    {n2}
                  </option>
                );
              })}
            </select>
          </label>
        ) : null}
      </div>
      <div
        style={{
          display: 'flex',
          flexWrap: 'wrap',
          gap: '0.75rem',
          margin: '0.4rem 0',
          fontSize: '0.78rem',
        }}
      >
        {(colourByEnum
          ? enumNames
              .map(function (n3) {
                return {
                  key: n3,
                  color: enumColor(n3),
                  label: n3,
                  count: (showLocked ? assignedTo : plannedFor)[n3] || 0,
                };
              })
              .concat(
                showLocked
                  ? [
                      {
                        key: 'locked',
                        color: STATUS.locked.color,
                        ring: STATUS.locked.ring,
                        label: STATUS.locked.label,
                        count: lockedCount,
                      },
                    ]
                  : [],
              )
          : Object.keys(STATUS)
              .filter(function (k3) {
                return k3 !== 'locked' || counts.locked;
              })
              .map(function (k3) {
                return {
                  key: k3,
                  color: STATUS[k3].color,
                  ring: STATUS[k3].ring,
                  label: STATUS[k3].label,
                  count: counts[k3] || 0,
                };
              })
        ).map(function (row) {
          return (
            <span key={row.key} style={{ whiteSpace: 'nowrap' }}>
              <span
                style={{
                  display: 'inline-block',
                  width: '0.7rem',
                  height: '0.7rem',
                  borderRadius: '999px',
                  background: row.color,
                  border: row.ring ? '1px solid ' + row.ring : 0,
                  boxSizing: 'border-box',
                  marginRight: '0.3rem',
                  verticalAlign: 'middle',
                }}
              />
              {row.label} <b>{row.count}</b>
            </span>
          );
        })}
      </div>
      {mapSvg()}
      <div style={small}>
        {selEnum
          ? 'Lines: ' +
            selEnum +
            "'s planned route for each field day to date. "
          : enumNames.length
            ? 'Pick an enumerator to see their households and planned routes. '
            : ''}
        Intervention ward outlined in indigo, comparison ward in amber.
      </div>
    </section>
  );

  // ── fieldwork actions (live runs only) ───────────────────────────────────
  // The study is planned whole, then unlocked a week (or month) at a time. A study already running
  // the older way (issued a batch at a time, no plan) keeps its two buttons.
  var ACTIONS = (
    fullPlan
      ? fullPlan.next
        ? [
            {
              key: 'unlock_batch',
              label: 'Unlock ' + period1.toLowerCase() + ' ' + fullPlan.next,
            },
            { key: 'confirm_plan', label: 'Change the plan' },
          ]
        : []
      : fw.first_issue
        ? [
            { key: 'issue_batch', label: 'Issue the next batch' },
            { key: 'assign', label: 'Assign work areas' },
          ]
        : [{ key: 'confirm_plan', label: 'Make the full plan' }]
  ).concat([
    { key: 'draw_backchecks', label: 'Draw back checks' },
    { key: 'assign_backchecks', label: 'Suggest who goes' },
    { key: 'check_backcheck_assignment', label: 'Check who was assigned' },
    { key: 'close_fieldwork', label: 'Close fieldwork' },
  ]);
  function post(step, body) {
    return fetch(base + 'action/' + step + '/', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }).then(function (r) {
      return r.json().then(function (d) {
        if (!r.ok)
          throw new Error(
            d.error || 'The action could not run (' + r.status + ').',
          );
        return d;
      });
    });
  }
  function previewAction(key, more) {
    var keep = more ? act.preview : null;
    setAct({ busy: true, preview: keep, result: null, error: null });
    post('preview', Object.assign({ action: key }, more || {}))
      .then(function (d) {
        setAct({ busy: false, preview: d, result: null, error: null });
      })
      .catch(function (e) {
        setAct({
          busy: false,
          preview: keep,
          result: null,
          error: String(e.message || e),
        });
      });
  }
  function runAction() {
    var p = act.preview;
    setAct({ busy: true, preview: p, result: null, error: null });
    post('run', {
      action: p.action,
      batch: p.batch,
      draw: p.draw,
      enumerators: p.enumerators,
      backcheckers: p.backcheckers,
      start: p.start,
      enumerator: p.enumerator,
      note: p.note,
    })
      .then(function (d) {
        setAct({ busy: false, preview: null, result: d, error: null });
        setLive({ loading: true, data: live.data, error: null, n: live.n + 1 });
      })
      .catch(function (e) {
        setAct({
          busy: false,
          preview: p,
          result: null,
          error: String(e.message || e),
        });
      });
  }
  var pv = act.preview;
  var TEAM_ACTIONS = [
    { key: 'watch_enumerator', label: 'Check more of their work' },
    { key: 'take_off_enumerator', label: 'Take them off the study' },
    { key: 'redo_interviews', label: 'Redo their interviews' },
  ];
  function teamField(field, value) {
    var next = Object.assign({}, teamForm);
    next[field] = value;
    setTeamForm(next);
  }
  function teamActions() {
    var box = {
      display: 'block',
      width: '100%',
      boxSizing: 'border-box',
      border: '1px solid #d1d5db',
      borderRadius: '0.4rem',
      padding: '0.3rem 0.5rem',
      fontSize: '0.85rem',
      marginTop: '0.15rem',
    };
    var who = teamForm.who || selEnum;
    return (
      <div
        style={{
          marginTop: '0.7rem',
          borderTop: '1px solid #e5e7eb',
          paddingTop: '0.5rem',
        }}
      >
        <div style={{ fontWeight: 700, fontSize: '0.85rem' }}>
          When somebody's work is in doubt
        </div>
        <div
          style={{
            display: 'flex',
            flexWrap: 'wrap',
            gap: '0.6rem',
            marginTop: '0.3rem',
          }}
        >
          <label style={{ flex: '1 1 10rem', fontSize: '0.8rem' }}>
            Whose
            <select
              value={who}
              onChange={function (e) {
                teamField('who', e.target.value);
              }}
              style={box}
            >
              <option value="">Choose an enumerator</option>
              {enumNames.map(function (n) {
                return (
                  <option key={n} value={n}>
                    {n}
                  </option>
                );
              })}
            </select>
          </label>
          <label style={{ flex: '2 1 16rem', fontSize: '0.8rem' }}>
            Why (kept on the study)
            <input
              type="text"
              value={teamForm.note}
              onChange={function (e) {
                teamField('note', e.target.value);
              }}
              style={box}
            />
          </label>
          <label style={{ flex: '2 1 16rem', fontSize: '0.8rem' }}>
            Who takes over (empty: the rest of the team)
            <input
              type="text"
              value={teamForm.people}
              onChange={function (e) {
                teamField('people', e.target.value);
              }}
              style={box}
            />
          </label>
        </div>
        {TEAM_ACTIONS.map(function (a) {
          return (
            <button
              key={a.key}
              disabled={act.busy || !who}
              onClick={function () {
                previewAction(a.key, {
                  enumerator: who,
                  note: teamForm.note,
                  enumerators: teamForm.people,
                });
              }}
              style={{
                border: '1px solid #fecdd3',
                background: '#fff1f2',
                color: ROSE,
                borderRadius: '0.5rem',
                padding: '0.35rem 0.7rem',
                marginRight: '0.4rem',
                marginTop: '0.4rem',
                fontSize: '0.8rem',
                fontWeight: 600,
                cursor: who ? 'pointer' : 'not-allowed',
                opacity: who ? 1 : 0.5,
              }}
            >
              {a.label}
            </button>
          );
        })}
      </div>
    );
  }
  // The full plan's two choices, edited in the preview, then checked again.
  function planChoice(field, value) {
    var next = Object.assign({}, pv, { edited: true });
    next[field] = value;
    if (field === 'start') next.start_chosen = true;
    setAct({ busy: false, preview: next, result: null, error: null });
  }
  function planChoices() {
    var box = {
      display: 'block',
      width: '100%',
      boxSizing: 'border-box',
      border: '1px solid #d1d5db',
      borderRadius: '0.4rem',
      padding: '0.3rem 0.5rem',
      fontSize: '0.85rem',
      marginTop: '0.15rem',
    };
    return (
      <div
        style={{
          display: 'flex',
          flexWrap: 'wrap',
          gap: '0.6rem',
          alignItems: 'flex-end',
          marginTop: '0.5rem',
        }}
      >
        <label style={{ flex: '1 1 18rem', fontSize: '0.8rem' }}>
          Enumerators' Connect usernames, separated by commas
          <input
            type="text"
            value={(pv.enumerators || []).join(', ')}
            onChange={function (e) {
              planChoice(
                'enumerators',
                e.target.value.split(',').map(function (x) {
                  return x.replace(/^\s/, '');
                }),
              );
            }}
            style={box}
          />
        </label>
        <label style={{ flex: '0 1 11rem', fontSize: '0.8rem' }}>
          {'First ' + pv.period + ' unlocks on'}
          <input
            type="date"
            value={pv.start}
            onChange={function (e) {
              planChoice('start', e.target.value);
            }}
            style={box}
          />
        </label>
        <button
          disabled={act.busy}
          onClick={function () {
            previewAction('confirm_plan', {
              enumerators: pv.enumerators,
              // A date nobody chose is worked out again for the team just typed.
              start: pv.start_chosen ? pv.start : undefined,
            });
          }}
          style={{
            border: '1px solid #c7d2fe',
            background: '#eef2ff',
            color: '#3730a3',
            borderRadius: '0.5rem',
            padding: '0.35rem 0.7rem',
            fontSize: '0.8rem',
            fontWeight: 600,
            cursor: 'pointer',
          }}
        >
          Check again
        </button>
      </div>
    );
  }
  var cannotRun = Boolean(
    pv && (pv.edited || pv.fits === false || pv.can_run === false),
  );
  var ASSIGNED = {
    ok: ['ok', 'OK'],
    original: ['flag', 'Did the interview'],
    unassigned: ['review', 'Not assigned'],
    not_in_connect: ['review', 'Not in Connect'],
  };
  var actionsBlock = completed ? null : (
    <section aria-label="Fieldwork actions" style={card}>
      <h2 style={h2}>Fieldwork actions</h2>
      <div style={small}>
        Labs makes the plan, uploads the work areas to Connect and assigns them
        to workers as you. It also draws the back checks; the organisation
        decides who does each one, anyone but the enumerator who did the
        interview. When Labs cannot act in Connect, the preview says why, and
        the action prepares the file and links to the page in Connect.
      </div>
      <div style={{ marginTop: '0.4rem' }}>
        {ACTIONS.map(function (a) {
          return (
            <button
              key={a.key}
              disabled={act.busy}
              onClick={function () {
                previewAction(a.key);
              }}
              style={{
                border: '1px solid #c7d2fe',
                background: '#eef2ff',
                color: '#3730a3',
                borderRadius: '0.5rem',
                padding: '0.35rem 0.7rem',
                marginRight: '0.4rem',
                marginTop: '0.3rem',
                fontSize: '0.8rem',
                fontWeight: 600,
                cursor: 'pointer',
              }}
            >
              {a.label}
            </button>
          );
        })}
      </div>
      {enumNames.length ? teamActions() : null}
      {act.error ? (
        <div style={{ marginTop: '0.5rem', color: ROSE, fontSize: '0.85rem' }}>
          {act.error}
        </div>
      ) : null}
      {pv ? (
        <div
          style={{
            marginTop: '0.6rem',
            border: '1px solid #e5e7eb',
            borderRadius: '0.6rem',
            padding: '0.6rem',
          }}
        >
          <div style={{ fontWeight: 700 }}>{pv.label}</div>
          <div style={{ fontSize: '0.85rem', marginTop: '0.2rem' }}>
            {pv.edited
              ? 'Check again to see whether this team and date fit.'
              : pv.summary}
          </div>
          {pv.weeks ? planChoices() : null}
          {pv.weeks && !pv.edited ? (
            <div style={scroll}>
              <table style={Object.assign({}, table, { marginTop: '0.4rem' })}>
                <thead>
                  <tr>
                    <th style={headFirst}>When</th>
                    <th style={head}>Unlocks</th>
                    <th style={head}>Visits</th>
                    <th style={head}>Households</th>
                    <th style={head}>Field days, each enumerator</th>
                    <th style={head}>Days with a long walk</th>
                  </tr>
                </thead>
                <tbody>
                  {pv.weeks.map(function (w) {
                    return (
                      <tr key={w.batch}>
                        <td style={first}>{w.label}</td>
                        <td style={cell}>{dayLabel(w.unlocks)}</td>
                        <td style={cell}>
                          {dayLabel(w.first_day) +
                            ' to ' +
                            dayLabel(w.last_day)}
                        </td>
                        <td style={cell}>{w.households}</td>
                        <td style={cell}>
                          {w.enumerators
                            .map(function (e) {
                              return e.days;
                            })
                            .join(', ') +
                            ' (of ' +
                            w.days_available +
                            ')'}
                        </td>
                        <td style={cell}>{w.flagged_days}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          ) : null}
          {pv.by_day && pv.by_day.length ? (
            <div style={scroll}>
              <table style={Object.assign({}, table, { marginTop: '0.4rem' })}>
                <thead>
                  <tr>
                    <th style={headFirst}>Day</th>
                    <th style={headFirst}>Who</th>
                    <th style={head}>Households added</th>
                  </tr>
                </thead>
                <tbody>
                  {pv.by_day.map(function (d, i) {
                    return (
                      <tr key={i}>
                        <td style={first}>{dayLabel(d.date)}</td>
                        <td style={first}>{d.enumerator}</td>
                        <td style={cell}>{d.households}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          ) : null}
          {pv.days && pv.days.length ? (
            <div style={scroll}>
              <table style={Object.assign({}, table, { marginTop: '0.4rem' })}>
                <thead>
                  <tr>
                    <th style={headFirst}>Who</th>
                    <th style={head}>Day</th>
                    <th style={head}>Households</th>
                    <th style={head}>Route km</th>
                    <th style={head}>Longest hop km</th>
                    <th style={head}>Hours</th>
                    <th style={head}>Check</th>
                  </tr>
                </thead>
                <tbody>
                  {pv.days.map(function (d, i) {
                    return (
                      <tr key={i}>
                        <td style={first}>{d.enumerator}</td>
                        <td style={cell}>{d.day}</td>
                        <td style={cell}>{(d.households || []).length}</td>
                        <td style={cell}>{num(d.route_km, 1)}</td>
                        <td style={cell}>{num(d.max_hop_km, 2)}</td>
                        <td style={cell}>{num(d.hours, 1)}</td>
                        <td style={cell}>
                          {chip(
                            d.status,
                            d.status === 'ok'
                              ? 'OK'
                              : d.status === 'review'
                                ? 'Review'
                                : 'Flag',
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          ) : null}
          {pv.assignments ? (
            <div style={scroll}>
              <table style={Object.assign({}, table, { marginTop: '0.4rem' })}>
                <thead>
                  <tr>
                    <th style={headFirst}>Back check</th>
                    <th style={headFirst}>Cannot be sent</th>
                    <th style={headFirst}>Assigned to</th>
                    <th style={head}>Do by</th>
                    <th style={head}>Visited</th>
                    <th style={head}>Check</th>
                  </tr>
                </thead>
                <tbody>
                  {pv.assignments.map(function (a) {
                    var s = a.also_interviews
                      ? ['review', 'Also interviews']
                      : ASSIGNED[a.status] || ['review', a.status];
                    return (
                      <tr key={a.id}>
                        <td style={first}>{a.id}</td>
                        <td style={first}>{a.do_not_send || '—'}</td>
                        <td style={first}>{a.assigned_to || '—'}</td>
                        <td style={cell}>{a.do_by || '—'}</td>
                        <td style={cell}>{a.visited ? 'Yes' : 'No'}</td>
                        <td style={cell}>{chip(s[0], s[1])}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          ) : null}
          {pv.assignment_csv ? (
            <a
              download={
                'assignment-' +
                pv.action +
                '-' +
                (pv.batch || pv.draw || '') +
                '.csv'
              }
              href={
                'data:text/csv;charset=utf-8,' +
                encodeURIComponent(pv.assignment_csv)
              }
              style={{
                display: 'inline-block',
                marginTop: '0.4rem',
                fontSize: '0.8rem',
                textDecoration: 'underline',
              }}
            >
              {pv.action === 'assign_backchecks'
                ? 'Download the suggestion (back check, username, day, order)'
                : 'Download the assignment (work area, username, day, order)'}
            </a>
          ) : null}
          {pv.handoff ? (
            <div style={Object.assign({}, small, { marginTop: '0.3rem' })}>
              In Connect: {pv.handoff}
            </div>
          ) : null}
          <div>
            {(pv.connect_pages || []).slice(0, 1).map(function (p, i) {
              return <span key={i}>{linkBtn(p.url, p.label, false)}</span>;
            })}
          </div>
          <div style={{ marginTop: '0.5rem' }}>
            <button
              disabled={act.busy || cannotRun}
              onClick={runAction}
              style={{
                border: 0,
                background: INDIGO,
                color: '#fff',
                borderRadius: '0.5rem',
                padding: '0.4rem 0.9rem',
                fontWeight: 700,
                fontSize: '0.85rem',
                cursor: cannotRun ? 'not-allowed' : 'pointer',
                opacity: cannotRun ? 0.5 : 1,
              }}
            >
              {act.busy ? 'Working…' : pv.label}
            </button>
            <button
              onClick={function () {
                setAct({
                  busy: false,
                  preview: null,
                  result: null,
                  error: null,
                });
              }}
              style={{
                border: 0,
                background: 'transparent',
                color: SUB,
                marginLeft: '0.5rem',
                fontSize: '0.85rem',
              }}
            >
              Not now
            </button>
          </div>
        </div>
      ) : null}
      {act.result ? (
        <div
          style={{ marginTop: '0.5rem', fontSize: '0.85rem', color: '#166534' }}
        >
          Done: {act.result.summary}
          {act.result.org_csv ? (
            <div>
              <a
                download={'back-checks-' + act.result.draw + '.csv'}
                href={
                  'data:text/csv;charset=utf-8,' +
                  encodeURIComponent(act.result.org_csv)
                }
                style={{ textDecoration: 'underline' }}
              >
                Download the list for the organisation (who cannot be sent, and
                the last day)
              </a>
            </div>
          ) : null}
        </div>
      ) : null}
    </section>
  );

  // ── response by group, and differential non-response ─────────────────────
  var att = fw.attrition || {};
  var groupsBlock = (
    <section aria-label="Response by group" style={card}>
      <h2 style={h2}>Response by group</h2>
      <div style={scroll}>
        <table style={table}>
          <thead>
            <tr>
              <th style={headFirst}>Group</th>
              <th style={head}>Assigned</th>
              <th style={head}>To go</th>
              <th style={head}>Attempted</th>
              <th style={head}>Completed</th>
              <th style={head}>Not home</th>
              <th style={head}>Refused</th>
              <th style={head}>Not found</th>
              <th style={head}>Response</th>
            </tr>
          </thead>
          <tbody>
            {(fw.groups || []).map(function (g) {
              return (
                <tr key={g.group}>
                  <td style={first}>{g.label}</td>
                  <td style={cell}>{g.assigned}</td>
                  <td style={cell}>{g.to_go}</td>
                  <td style={cell}>{g.attempted}</td>
                  <td style={cell}>{g.completed}</td>
                  <td style={cell}>{g.not_home}</td>
                  <td style={cell}>{g.refused}</td>
                  <td style={cell}>{g.not_found}</td>
                  <td style={cell}>{pct(g.response_rate)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <div style={{ marginTop: '0.4rem', fontSize: '0.82rem' }}>
        {(att.pairs || []).map(function (p, i) {
          return (
            <div key={i}>
              {p.label}:{' '}
              {p.points === null || p.points === undefined
                ? '—'
                : (p.points > 0 ? '+' : '') + p.points + ' points'}{' '}
              {p.points === null || p.points === undefined
                ? null
                : p.flag
                  ? chip('flag', 'Differential non-response')
                  : chip('ok', 'Within ' + att.review_over_points + ' points')}
            </div>
          );
        })}
        <div style={small}>{att.source}</div>
      </div>
    </section>
  );

  // ── enumerator scorecard (rose = past its threshold) ──────────────────────
  function rose(on) {
    return on ? { background: ROSE_BG, color: ROSE, fontWeight: 700 } : {};
  }
  var enumBlock = (
    <section aria-label="Enumerators" style={card}>
      <h2 style={h2}>Enumerators</h2>
      <div style={small}>
        Each enumerator against the others (IPA's 1.5 × IQR rule) and the
        study's thresholds. Click a row to show their households and routes on
        the map.
      </div>
      <div style={scroll}>
        <table style={table}>
          <thead>
            <tr>
              <th style={headFirst}>Enumerator</th>
              <th style={head}>Assigned</th>
              <th style={head}>Attempted</th>
              <th style={head}>Per day</th>
              <th style={head}>Median min</th>
              <th style={head}>Under 10 min</th>
              <th style={head}>GPS over 15 m</th>
              <th style={head}>Don't know</th>
              <th style={head}>Non-response</th>
              <th style={head}>Back-check disagree</th>
              <th style={headFirst}>Flags</th>
            </tr>
          </thead>
          <tbody>
            {enumRows.map(function (e) {
              var on = selEnum === e.enumerator;
              return (
                <tr
                  key={e.enumerator}
                  style={{
                    cursor: 'pointer',
                    background: on ? '#eef2ff' : undefined,
                  }}
                  onClick={function () {
                    setSelEnum(on ? '' : e.enumerator);
                  }}
                >
                  <td style={first}>
                    <span
                      style={{
                        display: 'inline-block',
                        width: '0.6rem',
                        height: '0.6rem',
                        borderRadius: '999px',
                        background: enumColor(e.enumerator),
                        marginRight: '0.3rem',
                      }}
                    />
                    {e.enumerator}{' '}
                    {e.status === 'off'
                      ? chip('flag', 'Off the study')
                      : e.status === 'watched'
                        ? chip('review', 'Watched')
                        : null}
                  </td>
                  <td style={cell}>{assignedTo[e.enumerator] || 0}</td>
                  <td style={cell}>{e.attempted}</td>
                  <td style={cell}>{num(e.per_day, 1)}</td>
                  <td
                    style={Object.assign(
                      {},
                      cell,
                      rose(e.flags.join(' ').indexOf('short') >= 0),
                    )}
                  >
                    {num(e.median_minutes, 0)}
                  </td>
                  <td
                    style={Object.assign({}, cell, rose(e.short_share > 0.2))}
                  >
                    {pct(e.short_share)}
                  </td>
                  <td
                    style={Object.assign(
                      {},
                      cell,
                      rose(e.gps_away_share > 0.2),
                    )}
                  >
                    {pct(e.gps_away_share)}
                  </td>
                  <td
                    style={Object.assign(
                      {},
                      cell,
                      rose(e.flags.join(' ').indexOf("don't know") >= 0),
                    )}
                  >
                    {pct(e.dont_know_share)}
                  </td>
                  <td
                    style={Object.assign(
                      {},
                      cell,
                      rose(e.flags.join(' ').indexOf('non-response') >= 0),
                    )}
                  >
                    {pct(e.nonresponse_share)}
                  </td>
                  <td
                    style={Object.assign(
                      {},
                      cell,
                      rose(e.backcheck_disagreement > 0.1),
                    )}
                  >
                    {e.backcheck_n
                      ? pct(e.backcheck_disagreement) +
                        ' of ' +
                        e.backcheck_n +
                        (e.backcheck_n === 1 ? ' answer' : ' answers')
                      : '—'}
                  </td>
                  <td style={Object.assign({}, first, { fontSize: '0.72rem' })}>
                    {e.flags.length
                      ? e.flags.join('; ')
                      : e.attempted
                        ? chip('ok', 'None')
                        : '—'}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );

  // ── what was done about somebody's work, and how the redoing goes ─────────
  var team = m.team || {};
  var redo = team.redo;
  var DID = {
    watch_enumerator: 'More of their work checked',
    take_off_enumerator: 'Taken off the study',
    redo_interviews: 'Interviews opened again',
  };
  var teamBlock = (team.log || []).length ? (
    <section aria-label="Steps taken" style={card}>
      <h2 style={h2}>What was done about it</h2>
      {redo ? (
        <div style={{ fontSize: '0.85rem', marginTop: '0.2rem' }}>
          <b>
            {redo.redone} of {redo.opened} interviews done again
          </b>
          {redo.to_go ? ', ' + redo.to_go + ' to go' : ''}
          {redo.not_possible
            ? ', ' + redo.not_possible + ' refused or not found again'
            : ''}
          . A redone interview takes the first one's place in the results; one
          still in doubt is left out.
        </div>
      ) : null}
      <div style={scroll}>
        <table style={table}>
          <thead>
            <tr>
              <th style={headFirst}>When</th>
              <th style={headFirst}>Who</th>
              <th style={headFirst}>What</th>
              <th style={headFirst}>Why</th>
            </tr>
          </thead>
          <tbody>
            {team.log.map(function (s, i) {
              return (
                <tr key={i}>
                  <td style={first}>{when(s.at)}</td>
                  <td style={first}>{s.enumerator}</td>
                  <td
                    style={Object.assign({}, first, { whiteSpace: 'normal' })}
                  >
                    <b>{DID[s.action] || s.action}.</b>{' '}
                    {s.action === 'take_off_enumerator'
                      ? s.moved + ' households moved to other people.'
                      : s.action === 'redo_interviews'
                        ? s.to_redo + ' to do again.'
                        : ''}
                  </td>
                  <td
                    style={Object.assign({}, first, { whiteSpace: 'normal' })}
                  >
                    {s.note || '—'}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  ) : null;

  // ── distance QA: planned and walked, per enumerator per day ──────────────
  var dist = fw.distance || {};
  var actualBy = {};
  (dist.actual || []).forEach(function (d) {
    actualBy[d.enumerator + '|' + d.date] = d;
  });
  var distRows = (dist.planned || []).filter(function (d) {
    return (
      (!selEnum || d.enumerator === selEnum) && (!curTo || d.date <= curTo)
    );
  });
  var th = dist.thresholds || {};
  var distanceBlock = (
    <section aria-label="Distances" style={card}>
      <h2 style={h2}>Walking distance per enumerator per day</h2>
      <div style={small}>
        Planned: the work plan's route through the day's households. Walked: the
        same measure through the day's GPS points, in visit order. Review over{' '}
        {th.route_km_review} km, flag over {th.route_km_flag} km, a single walk
        over {th.hop_km_flag} km, or a day over {th.hours_flag} hours (walking
        at {th.speed_kmh} km/h plus {th.interview_min + th.overhead_min} minutes
        a household). Straight lines, so the real walk is longer. {dist.source}
      </div>
      <div style={scroll}>
        <table style={table}>
          <thead>
            <tr>
              <th style={headFirst}>Enumerator</th>
              <th style={headFirst}>Day</th>
              <th style={head}>Households</th>
              <th style={head}>Planned km</th>
              <th style={head}>Walked km</th>
              <th style={head}>Longest walk km</th>
              <th style={head}>Hours</th>
              <th style={head}>Check</th>
            </tr>
          </thead>
          <tbody>
            {distRows.map(function (d, i) {
              var a = actualBy[d.enumerator + '|' + d.date];
              var status = a && a.status === 'flag' ? 'flag' : d.status;
              return (
                <tr key={i}>
                  <td style={first}>{d.enumerator}</td>
                  <td style={first}>{dayLabel(d.date)}</td>
                  <td style={cell}>
                    {(d.households || []).length +
                      (a ? ' (' + a.visits + ' visited)' : '')}
                  </td>
                  <td style={cell}>{num(d.route_km, 1)}</td>
                  <td
                    style={Object.assign(
                      {},
                      cell,
                      rose(a && a.status === 'flag'),
                    )}
                  >
                    {a ? num(a.route_km, 1) : '—'}
                  </td>
                  <td style={cell}>
                    {num(Math.max(d.max_hop_km || 0, a ? a.max_hop_km : 0), 2)}
                  </td>
                  <td style={cell}>{num(d.hours, 1)}</td>
                  <td style={cell}>
                    {chip(
                      status,
                      status === 'ok'
                        ? 'OK'
                        : status === 'review'
                          ? 'Review'
                          : 'Flag',
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <div style={small}>
        {dist.planned_flagged || 0} planned day(s) flagged;{' '}
        {dist.actual_flagged || 0} walked day(s) flagged.
      </div>
    </section>
  );

  // ── the rooftop dashboard's quality screens, on this study ───────────────
  var q = fw.quality || {};
  var qKeys = Object.keys(q);
  var qualityBlock = qKeys.length ? (
    <section aria-label="Quality screens" style={card}>
      <h2 style={h2}>Quality screens</h2>
      <div style={small}>
        The same algorithms as the rooftop verified-monitoring dashboard
        (survey_quality).
      </div>
      <div style={scroll}>
        <table style={table}>
          <tbody>
            {qKeys.map(function (k4) {
              var r = q[k4];
              return (
                <tr key={k4}>
                  <td style={first}>{r.label}</td>
                  <td style={cell}>
                    {r.unit === 'pct' ? num(r.value, 0) + '%' : num(r.value, 0)}
                  </td>
                  <td style={cell}>
                    {r.passed === null || r.passed === undefined
                      ? ''
                      : r.passed
                        ? chip('pass', 'Pass')
                        : chip('fail', 'Check')}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  ) : null;

  // ── LQAS by period and back checks by enumerator (the study's own) ────────
  var months = m.months || [];
  var lqasBlock = months.length ? (
    <section aria-label="LQAS" style={card}>
      <h2 style={h2}>{periodWord}ly pass/fail on the list groups (LQAS)</h2>
      <div style={scroll}>
        <table style={table}>
          <thead>
            <tr>
              <th style={headFirst}>{periodWord}</th>
              <th style={headFirst}>Group</th>
              <th style={head}>Answered</th>
              <th style={head}>Yes</th>
              <th style={head}>Rule</th>
              <th style={head}>Result</th>
            </tr>
          </thead>
          <tbody>
            {months.map(function (mo) {
              return (mo.lqas || []).map(function (f, i) {
                return (
                  <tr key={mo.number + '-' + i}>
                    <td style={first}>
                      {i === 0 ? periodWord + ' ' + mo.number : ''}
                    </td>
                    <td style={first}>{f.indicator}</td>
                    <td style={cell}>{f.n}</td>
                    <td style={cell}>{f.yes}</td>
                    <td style={cell}>
                      {f.decision_rule === null || f.decision_rule === undefined
                        ? '—'
                        : f.decision_rule + '+'}
                    </td>
                    <td style={cell}>
                      {chip(
                        f.status,
                        f.status === 'too_few'
                          ? 'Too few'
                          : f.status === 'pass'
                            ? 'Pass'
                            : 'Fail',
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
  ) : null;

  var samePerson = (m.backchecks && m.backchecks.same_person) || [];
  var backcheckBlock = (
    <section aria-label="Back checks" style={card}>
      <h2 style={h2}>Back checks</h2>
      <div style={small}>
        {(fw.backchecks && fw.backchecks.drawn) || 0} drawn (
        {pct(fw.backchecks && fw.backchecks.share_drawn)} of completed
        interviews), {(fw.backchecks && fw.backchecks.revisited) || 0} visited
        {fw.backchecks && fw.backchecks.reached !== undefined
          ? ', ' + fw.backchecks.reached + ' found somebody home'
          : ''}
        . Done by somebody else from the same organisation, never the enumerator
        who did the interview. Over 10% disagreement is a red flag, and so is a
        family that says nobody came.
        {bc.why && bc.why.watched
          ? ' ' +
            bc.why.watched +
            ' were added because the enumerator is being watched.'
          : ''}
        {bc.why && bc.why.missed
          ? ' ' + bc.why.missed + ' are visits that had found nobody.'
          : ''}
      </div>
      {(bc.questions || []).some(function (x) {
        return x.ask_again;
      }) ? (
        <div style={{ fontSize: '0.85rem', marginTop: '0.3rem' }}>
          Look at the question itself:{' '}
          {bc.questions
            .filter(function (x) {
              return x.ask_again;
            })
            .map(function (x) {
              return x.label;
            })
            .join('; ')}
          . Families of enumerators nobody doubts also answer it differently the
          second time.
        </div>
      ) : null}
      {bc.next_draw && bc.next_draw.since_last ? (
        <div style={{ fontSize: '0.85rem', marginTop: '0.3rem' }}>
          <b>Next draw by {dayLabel(bc.next_draw.draw_by)}:</b>{' '}
          {bc.next_draw.since_last} interview
          {bc.next_draw.since_last === 1 ? '' : 's'} finished since the last
          one.
        </div>
      ) : null}
      {bc.by_interviewers ? (
        <div style={{ color: ROSE, fontSize: '0.85rem', marginTop: '0.3rem' }}>
          {bc.by_interviewers} done by people who also do interviews. The
          organisation should name one or two people who only do back checks.
        </div>
      ) : null}
      {samePerson.length ? (
        <div style={{ color: ROSE, fontSize: '0.85rem', marginTop: '0.3rem' }}>
          {samePerson.length} done by the enumerator who did the interview, so
          not counted:{' '}
          {samePerson
            .map(function (b) {
              return b.id;
            })
            .join(', ')}
          . The next draw replaces {samePerson.length === 1 ? 'it' : 'them'}.
        </div>
      ) : null}
      <div style={scroll}>
        <table style={table}>
          <thead>
            <tr>
              <th style={headFirst}>Enumerator checked</th>
              <th style={head}>Drawn</th>
              <th style={head}>Somebody home</th>
              <th style={head}>Say somebody came</th>
              {qs.map(function (qq) {
                return (
                  <th key={qq.question} style={head}>
                    {qq.label}
                  </th>
                );
              })}
              <th style={head}>Agreement</th>
              <th style={head}>Answers</th>
              <th style={headFirst}>Next step</th>
            </tr>
          </thead>
          <tbody>
            {bcEnumerators.map(function (e) {
              return (
                <tr key={e.enumerator}>
                  <td style={first}>{e.enumerator || '—'}</td>
                  <td style={cell}>{e.drawn}</td>
                  <td style={cell}>{e.revisited}</td>
                  <td style={Object.assign({}, cell, rose(e.refuted > 0))}>
                    {e.confirm && e.confirm.asked
                      ? e.confirm.yes + '/' + e.confirm.asked
                      : '—'}
                  </td>
                  {(e.questions || []).map(function (qq) {
                    return (
                      <td key={qq.question} style={cell}>
                        {qq.n ? qq.agree + '/' + qq.n : '—'}
                      </td>
                    );
                  })}
                  <td
                    style={Object.assign(
                      {},
                      cell,
                      rose(
                        e.overall &&
                          e.overall.n > 0 &&
                          1 - e.overall.share > 0.1,
                      ),
                    )}
                  >
                    {pct(e.overall && e.overall.share)}
                  </td>
                  <td style={cell}>{(e.overall && e.overall.n) || 0}</td>
                  <td style={first}>{e.next_step || '—'}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );

  // ── estimates by group (the rolling round) ───────────────────────────────
  var estimatesBlock = (
    <section aria-label="Estimates" style={card}>
      <h2 style={h2}>Answers by group so far</h2>
      <div style={small}>
        Design-weighted shares over the households interviewed. Under 20
        answers, a share is shown but not a finding.
      </div>
      <div
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fill, minmax(15rem, 1fr))',
          gap: '0.6rem',
          marginTop: '0.4rem',
        }}
      >
        {(m.groups || []).map(function (g) {
          return (
            <div
              key={g.group}
              style={{
                border: '1px solid #f1f5f9',
                borderRadius: '0.6rem',
                padding: '0.5rem',
              }}
            >
              <div style={{ fontWeight: 700, fontSize: '0.85rem' }}>
                {g.label}
              </div>
              {(g.headline || []).map(function (h) {
                return (
                  <div
                    key={h.question}
                    style={{ marginTop: '0.25rem', fontSize: '0.78rem' }}
                  >
                    <div
                      style={{
                        display: 'flex',
                        justifyContent: 'space-between',
                      }}
                    >
                      <span>{h.label}</span>
                      <span style={{ color: h.few ? SUB : INK }}>
                        {pct(h.share)}
                      </span>
                    </div>
                    <div
                      style={{
                        height: '0.35rem',
                        background: '#eef2ff',
                        borderRadius: '999px',
                        overflow: 'hidden',
                      }}
                    >
                      <div
                        style={{
                          width: width(h.share) + '%',
                          height: '100%',
                          background: h.few ? '#c7d2fe' : INDIGO,
                        }}
                      />
                    </div>
                  </div>
                );
              })}
            </div>
          );
        })}
      </div>
      {(m.reach || []).length ? (
        <div style={{ marginTop: '0.5rem', fontSize: '0.8rem' }}>
          <b>Intervention vs comparison ward:</b>{' '}
          {m.reach
            .map(function (r) {
              return (
                r.label +
                ' ' +
                pct(r.intervention) +
                ' vs ' +
                pct(r.comparison) +
                ' (' +
                pts(r.diff) +
                ')'
              );
            })
            .join('; ')}
        </div>
      ) : null}
    </section>
  );

  var analysisBlock = m.analysis ? FollowupAnalysis(m.analysis) : null;

  return (
    <div style={wrap} data-followup-monitor={completed ? 'saved' : 'live'}>
      {header}
      {connectBox}
      {planBlock || (beforeFieldwork ? readyBlock : null)}
      {plannedDays.length || !beforeFieldwork ? hero : null}
      {beforeFieldwork ? null : checks}
      {mapBlock}
      {actionsBlock}
      {groupsBlock}
      {enumRows.length ? enumBlock : null}
      {teamBlock}
      {plannedDays.length ? distanceBlock : null}
      {beforeFieldwork ? null : backcheckBlock}
      {beforeFieldwork ? null : qualityBlock}
      {beforeFieldwork ? null : lqasBlock}
      {beforeFieldwork ? null : estimatesBlock}
      {beforeFieldwork ? null : analysisBlock}
    </div>
  );

  // The final dataset and its analysis (monitor.analysis): interim until fieldwork is closed.
  function FollowupAnalysis(a) {
    function ci(x) {
      if (!x || x.share === null || x.share === undefined) return '—';
      return pct(x.share) + ' (' + pct(x.low) + '–' + pct(x.high) + ')';
    }
    var questions = [];
    (a.estimates || []).forEach(function (e) {
      (e.indicators || []).forEach(function (ind) {
        if (questions.indexOf(ind.question) < 0) questions.push(ind.question);
      });
    });
    function ind(e, q2) {
      var found = null;
      (e.indicators || []).forEach(function (x) {
        if (x.question === q2) found = x;
      });
      return found;
    }
    function labelOf(q2) {
      var l = q2;
      (a.estimates || []).forEach(function (e) {
        var x = ind(e, q2);
        if (x) l = x.label;
      });
      return l;
    }
    var c = a.cleaning || {};
    var oc = c.outcomes || {};
    return (
      <div>
        <section
          aria-label="Final dataset"
          style={Object.assign({}, card, {
            border: a.closed ? '2px solid ' + INDIGO : '1px dashed #c7d2fe',
          })}
        >
          <div
            style={{
              display: 'flex',
              flexWrap: 'wrap',
              justifyContent: 'space-between',
              gap: '0.5rem',
              alignItems: 'baseline',
            }}
          >
            <h2 style={h2}>
              {a.closed
                ? 'The final dataset'
                : 'The dataset so far (interim: fieldwork is open)'}
            </h2>
            <div>
              {linkBtn(urls.final_dataset, 'Download the dataset (CSV)', true)}
              {linkBtn(urls.final_codebook, 'Codebook (CSV)', false)}
            </div>
          </div>
          <div style={Object.assign({}, small, { marginTop: '0.2rem' })}>
            {a.summary}
            {a.closed && a.closed_at
              ? ' Fieldwork closed ' + when(a.closed_at) + '.'
              : ''}
          </div>

          <div
            style={{
              marginTop: '0.6rem',
              fontWeight: 700,
              fontSize: '0.85rem',
            }}
          >
            The dataset
          </div>
          <div style={{ fontSize: '0.8rem' }}>
            {c.households} households, {c.variables} variables:{' '}
            {oc.completed || 0} interviewed, {oc.not_home || 0} not home,{' '}
            {oc.refused || 0} refused, {oc.not_found || 0} not found,{' '}
            {oc.not_attempted || 0} never attempted. Weights: design weight from
            the draw, adjusted for non-response within each group. Kept and
            flagged: {c.flag_short || 0} interviews under 10 minutes,{' '}
            {c.flag_gps_far || 0} finished over 15 m from the household,{' '}
            {c.flag_enumerator_backcheck || 0} by an enumerator whose back
            checks disagree on over 10%. {c.backchecked || 0} back-checked,{' '}
            {c.backcheck_disagree || 0} of them disagreeing.
            {c.redone || c.left_out
              ? ' ' +
                (c.redone || 0) +
                ' interviews were done again by somebody else and replace the first ones; ' +
                (c.left_out || 0) +
                ' still in doubt are left out.'
              : ''}
          </div>
        </section>
        <section
          aria-label="Analysis"
          style={Object.assign({}, card, {
            border: a.closed ? '2px solid ' + INDIGO : '1px dashed #c7d2fe',
          })}
        >
          <h2 style={h2}>
            {a.closed
              ? 'Analysis of the final dataset'
              : 'Analysis so far (interim: fieldwork is open)'}
          </h2>
          <div
            style={{
              marginTop: '0.4rem',
              fontWeight: 700,
              fontSize: '0.85rem',
            }}
          >
            Estimates by group (weighted share, 95% interval)
          </div>
          <div style={scroll}>
            <table style={table}>
              <thead>
                <tr>
                  <th style={headFirst}></th>
                  {(a.estimates || []).map(function (e) {
                    return (
                      <th key={e.group} style={head}>
                        {e.label}
                        <div style={{ fontWeight: 400 }}>
                          {e.interviewed +
                            ' interviewed, response ' +
                            pct(e.response_rate)}
                        </div>
                      </th>
                    );
                  })}
                </tr>
              </thead>
              <tbody>
                {questions.map(function (q2) {
                  return (
                    <tr key={q2}>
                      <td style={first}>{labelOf(q2)}</td>
                      {(a.estimates || []).map(function (e) {
                        var x = ind(e, q2);
                        return (
                          <td
                            key={e.group}
                            style={Object.assign({}, cell, {
                              color: x && x.n < 20 ? SUB : INK,
                            })}
                          >
                            {ci(x)}
                            <div style={{ fontSize: '0.68rem', color: SUB }}>
                              {x
                                ? 'n ' +
                                  x.n +
                                  (x.deff ? ', deff ' + num(x.deff, 1) : '')
                                : ''}
                            </div>
                          </td>
                        );
                      })}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          <div
            style={{
              marginTop: '0.7rem',
              fontWeight: 700,
              fontSize: '0.85rem',
            }}
          >
            Intervention ward vs comparison ward
          </div>
          <div style={scroll}>
            <table style={table}>
              <thead>
                <tr>
                  <th style={headFirst}></th>
                  <th style={head}>Intervention</th>
                  <th style={head}>Comparison</th>
                  <th style={head}>Difference (95% interval)</th>
                  <th style={head}>p</th>
                </tr>
              </thead>
              <tbody>
                {(a.comparison || [])
                  .filter(function (r) {
                    // A difference on a handful of answers is not worth a row.
                    return r.n_intervention >= 5 && r.n_comparison >= 5;
                  })
                  .map(function (r) {
                    var clear = r.low > 0 || r.high < 0;
                    return (
                      <tr key={r.question}>
                        <td style={first}>{r.label}</td>
                        <td style={cell}>{pct(r.intervention)}</td>
                        <td style={cell}>{pct(r.comparison)}</td>
                        <td
                          style={Object.assign({}, cell, {
                            fontWeight: clear ? 700 : 400,
                          })}
                        >
                          {pts(r.difference) +
                            ' (' +
                            pts(r.low) +
                            ' to ' +
                            pts(r.high) +
                            ')'}
                        </td>
                        <td style={cell}>
                          {r.p_value === null || r.p_value === undefined
                            ? '—'
                            : r.p_value < 0.001
                              ? '<0.001'
                              : num(r.p_value, 3)}
                        </td>
                      </tr>
                    );
                  })}
              </tbody>
            </table>
          </div>

          {a.as_first_recorded ? (
            <div>
              <div
                style={{
                  marginTop: '0.7rem',
                  fontWeight: 700,
                  fontSize: '0.85rem',
                }}
              >
                What the redone interviews changed (as first recorded → now)
              </div>
              <div style={scroll}>
                <table style={table}>
                  <thead>
                    <tr>
                      <th style={headFirst}></th>
                      {(a.estimates || []).map(function (e) {
                        return (
                          <th key={e.group} style={head}>
                            {e.label}
                          </th>
                        );
                      })}
                    </tr>
                  </thead>
                  <tbody>
                    {questions.map(function (q2) {
                      return (
                        <tr key={q2}>
                          <td style={first}>{labelOf(q2)}</td>
                          {(a.estimates || []).map(function (e) {
                            var now = ind(e, q2);
                            var was = null;
                            (a.as_first_recorded.estimates || []).forEach(
                              function (o) {
                                if (o.group === e.group) was = ind(o, q2);
                              },
                            );
                            return (
                              <td key={e.group} style={cell}>
                                {pct(was && was.share) +
                                  ' → ' +
                                  pct(now && now.share)}
                              </td>
                            );
                          })}
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          ) : null}

          <div
            style={{
              marginTop: '0.7rem',
              fontWeight: 700,
              fontSize: '0.85rem',
            }}
          >
            The programme's records against what households say
          </div>
          <div style={scroll}>
            <table style={table}>
              <thead>
                <tr>
                  <th style={headFirst}>Group</th>
                  <th style={headFirst}>Question</th>
                  <th style={head}>Record says</th>
                  <th style={head}>Answered</th>
                  <th style={head}>Household agrees (95% interval)</th>
                </tr>
              </thead>
              <tbody>
                {(a.programme_records || []).map(function (r, i) {
                  return (
                    <tr key={i}>
                      <td style={first}>{r.label}</td>
                      <td style={first}>{r.question.replace('_', ' ')}</td>
                      <td style={cell}>{r.record_says}</td>
                      <td style={cell}>{r.answered}</td>
                      <td style={cell}>
                        {ci({
                          share: r.share_matching,
                          low: r.low,
                          high: r.high,
                        })}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <div style={Object.assign({}, small, { marginTop: '0.4rem' })}>
            {a.method}
          </div>
          <details style={{ marginTop: '0.4rem', fontSize: '0.78rem' }}>
            <summary style={{ cursor: 'pointer', color: '#3730a3' }}>
              Codebook ({(a.codebook || []).length} variables)
            </summary>
            <div style={scroll}>
              <table style={table}>
                <tbody>
                  {(a.codebook || []).map(function (v) {
                    return (
                      <tr key={v.variable}>
                        <td style={first}>
                          <code>{v.variable}</code>
                        </td>
                        <td style={first}>{v.label}</td>
                        <td style={first}>{v.type}</td>
                        <td style={first}>{v.values}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </details>
        </section>
      </div>
    );
  }
}
