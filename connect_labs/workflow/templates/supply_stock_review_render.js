function WorkflowUI({
  definition,
  instance,
  workers,
  pipelines,
  supply,
  links,
  actions,
  onUpdateState,
  view,
}) {
  // ══ Stock in field workers' hands (workflow/templates/supply_stock_review.py) ══
  //
  // Reads supply sources (workflow/supply_sources.py), never computes a total of
  // its own: `supply.stock.rows` is one row per worker (issued, given out,
  // counted, on hand, pace, days left), `supply.stock.rollup` the server's totals
  // (counts summed, rates recomputed), `supply.stores.rows` the stores. Sachets
  // lead. Workers are listed soonest-to-run-out first: a date, not a verdict.
  // ES5 dialect (Babel transpiles JSX only).
  var cfg = (definition && definition.config) || {};
  var base = (view && view.supply) || supply || {};

  // ---- which item, and which day ----
  // The page opens on the first item as it stands today (the eager sources). Another item
  // (`config.items`) or an earlier day is asked of the same sources through querySupply, and kept.
  var items =
    cfg.items && cfg.items.length
      ? cfg.items
      : [{ item: cfg.item, label: '', course_size: cfg.course_size }];
  var sItem = React.useState(0);
  var itemIndex = sItem[0];
  var setItemIndex = sItem[1];
  var sAsOf = React.useState('');
  var asOf = sAsOf[0];
  var setAsOf = sAsOf[1];
  var sAsked = React.useState({});
  var asked = sAsked[0];
  var setAsked = sAsked[1];
  var picked = items[itemIndex] || items[0];
  var aliases = picked.sources || {
    stock: 'stock',
    stores: 'stores',
    days: 'days',
    forecast: 'forecast',
    worker: 'worker',
  };
  var declared = ((definition && definition.supply_sources) || []).map(
    function (one) {
      return one.alias;
    },
  );
  // A saved run shows what was saved; a live one (whose `view.supply` is the live data) can ask.
  var saved = !!((view && view.isCompleted) || (instance && instance.snapshot));
  var canAsk = !!(actions && actions.querySupply) && !saved;
  var askKey = itemIndex + '|' + asOf;
  var opening = itemIndex === 0 && !asOf;
  React.useEffect(
    function () {
      if (opening || !canAsk || asked[askKey]) return undefined;
      var gone = false;
      var names = ['stock', 'stores', 'days', 'forecast'].filter(function (n) {
        return aliases[n] && declared.indexOf(aliases[n]) !== -1;
      });
      Promise.all(
        names.map(function (n) {
          return actions.querySupply(aliases[n], asOf ? { as_of: asOf } : {});
        }),
      )
        .then(function (found) {
          if (gone) return;
          var got = {};
          names.forEach(function (n, i) {
            got[n] = found[i];
          });
          setAsked(function (prev) {
            var next = Object.assign({}, prev);
            next[askKey] = got;
            return next;
          });
        })
        .catch(function (e) {
          if (gone) return;
          setAsked(function (prev) {
            var next = Object.assign({}, prev);
            next[askKey] = { error: String(e.message || e) };
            return next;
          });
        });
      return function () {
        gone = true;
      };
    },
    [askKey],
  );
  var src = opening ? base : asked[askKey] || {};
  var asking = !opening && !asked[askKey];
  var stock = src.stock;
  var stores = src.stores;
  var courseLabel = picked.course_label || cfg.course_label || 'courses';
  // One course, the same one the Forecast page uses: the expected course
  // (measured from the children who finished) when the forecast has one, else
  // the protocol's, else this report's own setting. A course taken from the
  // setting alone read "52 children's courses" here beside the Forecast's
  // 40-sachet expected course (supply_stock_forecast).
  var forecastCourse =
    (src.forecast &&
      src.forecast.rows &&
      src.forecast.rows[0] &&
      src.forecast.rows[0].basis &&
      src.forecast.rows[0].basis.course) ||
    null;
  var courseSize = 0;
  var courseNote = '';
  var forecastSize =
    forecastCourse && forecastCourse.size !== null
      ? Number(forecastCourse.size)
      : 0;
  if (forecastSize > 0) {
    courseSize = forecastSize;
    courseNote =
      (forecastCourse.chosen === 'low'
        ? 'low estimate of ' +
          Math.round(forecastSize) +
          ', from the ' +
          forecastCourse.completed_cases +
          ' children who finished'
        : forecastCourse.basis === 'protocol'
          ? 'protocol (high) estimate of ' +
            Math.round(forecastSize) +
            ', as only ' +
            (forecastCourse.completed_cases || 0) +
            ' children have finished'
          : 'assumed course of ' + Math.round(forecastSize)) +
      (forecastCourse.low !== null &&
      forecastCourse.low !== undefined &&
      forecastCourse.chosen !== 'low'
        ? ' (low estimate ' + Math.round(Number(forecastCourse.low)) + ')'
        : '');
  } else if (Number(picked.course_size || cfg.course_size) > 0) {
    courseSize = Number(picked.course_size || cfg.course_size);
    courseNote = 'assumed course of ' + Math.round(courseSize);
  }

  var sFilter = React.useState(null);
  var filter = sFilter[0];
  var setFilter = sFilter[1];
  var sOpen = React.useState(null);
  var open = sOpen[0];
  var setOpen = sOpen[1];
  var sLine = React.useState({});
  var lines = sLine[0];
  var setLines = sLine[1];

  // Stock over time: the store whose workers are shown, the day under the pointer, and the list's length.
  var sStore = React.useState(null);
  var storeId = sStore[0];
  var setStoreId = sStore[1];
  var sHover = React.useState(null);
  var hover = sHover[0];
  var setHover = sHover[1];
  var sAll = React.useState(false);
  var allWorkers = sAll[0];
  var setAllWorkers = sAll[1];

  function amount(cell) {
    if (cell === null || cell === undefined || cell === '') return null;
    var v = typeof cell === 'object' ? cell.amount : cell;
    if (v === null || v === undefined || v === '') return null;
    var n = Number(v);
    return isFinite(n) ? n : null;
  }
  function fmt(n) {
    if (n === null || n === undefined) return '—';
    return Math.round(n).toLocaleString();
  }
  function day(iso) {
    if (!iso) return '';
    var d = new Date(String(iso).slice(0, 10) + 'T00:00:00');
    return d.toLocaleDateString('en-GB', {
      day: 'numeric',
      month: 'short',
      year: 'numeric',
    });
  }
  // A run-out date counts from the day the figures were measured on: the
  // page's as-of day when rewound, else the server's today. Never the
  // browser's clock -- a viewer whose day had already turned (or not yet)
  // saw every date a day off from the days left beside it.
  var fromDay =
    (stock &&
      stock.metadata &&
      (stock.metadata.as_of || stock.metadata.today)) ||
    null;
  function addDays(n) {
    if (!fromDay) return '';
    var d = new Date(String(fromDay).slice(0, 10) + 'T00:00:00');
    d.setDate(d.getDate() + Math.floor(n));
    return d.toLocaleDateString('en-GB', {
      day: 'numeric',
      month: 'short',
      year: 'numeric',
    });
  }
  // Whole days still in hand, never rounded up: the count Workers, a worker's
  // page and Stock show (days_text). Rounded here, 9.85 read "10 days left"
  // beside "9 days" there, and 6.6 read "7 days" under "Under a week".
  function daysLeft(n) {
    if (n < 1) return 'under a day left';
    var whole = Math.floor(n);
    return whole + (whole === 1 ? ' day left' : ' days left');
  }

  // The day shown, and which item: ordinary controls, above everything they change.
  var today =
    (base.stock && base.stock.metadata && base.stock.metadata.today) || '';
  var controls = canAsk && (
    <div className="flex flex-wrap items-center gap-3">
      {items.length > 1 && (
        <div
          className="inline-flex rounded-md border border-gray-300 bg-white overflow-hidden"
          role="group"
          aria-label="Item"
        >
          {items.map(function (one, i) {
            var on = i === itemIndex;
            return (
              <button
                key={one.item}
                type="button"
                aria-pressed={on}
                onClick={function () {
                  setItemIndex(i);
                  setOpen(null);
                }}
                className={
                  'px-3 py-1.5 text-sm ' +
                  (on ? 'bg-gray-900 text-white' : 'text-gray-700')
                }
              >
                {one.label || one.item}
              </button>
            );
          })}
        </div>
      )}
      <label className="inline-flex items-center gap-2 text-sm text-gray-700">
        Stock as of
        <input
          type="date"
          value={asOf || today}
          max={today}
          onChange={function (e) {
            var v = e.target.value;
            if (v && v.length === 10) {
              setAsOf(v >= today ? '' : v);
              setOpen(null);
            }
          }}
          className="rounded-md border border-gray-300 px-2 py-1 text-sm"
        />
      </label>
      {asOf && (
        <button
          type="button"
          className="text-sm text-brand-indigo underline"
          onClick={function () {
            setAsOf('');
          }}
        >
          Back to today
        </button>
      )}
    </div>
  );

  if (!stock) {
    var err = src && src.stock === undefined;
    return (
      <div className="space-y-4">
        {controls}
        <div className="p-6 text-sm text-gray-600">
          {src.error
            ? src.error
            : asking || err
              ? 'Loading stock…'
              : 'No stock source on this workflow.'}
        </div>
      </div>
    );
  }

  var unit = (stock.rows[0] && stock.rows[0].unit) || picked.unit || 'sachet';
  var units = unit + 's';
  var rollup = stock.rollup || {};
  var totals = (rollup.by_unit || {})[unit] || {};
  var perOpp = (stock.metadata && stock.metadata.per_opp) || {};
  var oppErrors = Object.keys(perOpp).filter(function (k) {
    return perOpp[k] && perOpp[k].error;
  });
  var multi =
    ((stock.metadata && stock.metadata.opportunity_ids) || []).length > 1;

  // ---- per worker, read once ----
  var BANDS = [
    ['out', 'Out of stock', 'bg-red-600'],
    ['under_week', 'Under a week', 'bg-orange-500'],
    ['one_to_three_weeks', '1–3 weeks', 'bg-amber-400'],
    ['three_to_six_weeks', '3–6 weeks', 'bg-teal-500'],
    ['over_six_weeks', 'Over 6 weeks', 'bg-sky-500'],
    // No days left to show: too few days given out to measure a rate (a new
    // worker), or none given out at all. Each row says which.
    ['not_yet', 'No run-out date yet', 'bg-gray-300'],
    // Stopped, and gave back what was left: not running out, whatever they hold.
    ['handed_back', 'Handed stock back', 'bg-teal-600'],
  ];
  // How long it lasts leads with the CASELOAD method: the forecast's run-dry date
  // for each worker, from the children they are treating (supply_stock_forecast).
  // A worker the forecast has no children for, or a page with no forecast source,
  // falls back to the pace of their last days, and the row says so.
  var forecastRow =
    (src.forecast && src.forecast.rows && src.forecast.rows[0]) || null;
  var forecastBy = {};
  ((forecastRow && forecastRow.workers) || []).forEach(function (w) {
    forecastBy[w.opportunity_id + ':' + w.supply_point_id] = w;
  });
  function daysBetween(fromIso, toIso) {
    var a = new Date(String(fromIso).slice(0, 10) + 'T00:00:00');
    var b = new Date(String(toIso).slice(0, 10) + 'T00:00:00');
    return Math.round((b - a) / 86400000);
  }
  var forecastWeeks = (forecastRow && forecastRow.horizon_weeks) || 8;
  // {days, method, children, beyond}: days null when nothing can be said.
  function runway(r) {
    if (r.handed_back_on) return { days: null, method: 'pace' };
    var f = forecastBy[r.opportunity_id + ':' + r.supply_point_id];
    var onHand = amount(r.on_hand);
    var base = (forecastRow && forecastRow.anchor) || fromDay;
    // The forecast's own run_out is the one answer (forecast.worker_run_out): read it, never recompute.
    if (f && f.run_out && f.stock_known && base) {
      var ro = f.run_out;
      if (ro.method === 'children') {
        if (ro.date)
          return {
            days: Math.max(0, daysBetween(base, ro.date)),
            method: 'children',
            children: ro.children,
          };
        return {
          days: forecastWeeks * 7,
          method: 'children',
          children: ro.children,
          beyond: true,
        };
      }
      if (ro.date)
        return {
          days: Math.max(0, daysBetween(base, ro.date)),
          method: 'pace',
        };
    }
    return { days: amount(r.days_to_stockout), method: 'pace' };
  }
  function bandOf(r, days) {
    var onHand = amount(r.on_hand);
    if (r.handed_back_on) return 'handed_back';
    if (onHand !== null && onHand <= 0) return 'out';
    if (days === null) return 'not_yet';
    if (days < 7) return 'under_week';
    if (days < 21) return 'one_to_three_weeks';
    if (days < 42) return 'three_to_six_weeks';
    return 'over_six_weeks';
  }
  var rows = stock.rows.map(function (r) {
    var amc = amount(r.amc);
    var run = runway(r);
    return {
      raw: r,
      key: r.opportunity_id + ':' + r.supply_point_id,
      name: r.name,
      opp: r.opportunity_id,
      onHand: amount(r.on_hand),
      official:
        forecastBy[r.opportunity_id + ':' + r.supply_point_id] &&
        forecastBy[r.opportunity_id + ':' + r.supply_point_id].official_stock,
      issued: amount(r.issued),
      given: amount(r.dispensed),
      unapproved: amount(r.unapproved),
      counted: amount(r.reported),
      countedOn: r.reported_on,
      ledgerOnCount: amount(r.ledger_on_count_day),
      gap: amount(r.variance_reported_minus_ledger),
      noAnswer: r.no_answer_visits || 0,
      perDay: amc !== null ? amc / 30 : amount(r.rate_per_day_so_far),
      rateDays: r.rate_days,
      rateWindow: r.rate_window_days,
      days: run.days,
      method: run.method,
      children: run.children,
      beyond: !!run.beyond,
      band: bandOf(r, run.days),
    };
  });
  var bandCounts = {};
  rows.forEach(function (r) {
    bandCounts[r.band] = (bandCounts[r.band] || 0) + 1;
  });
  var usesChildren = rows.some(function (r) {
    return r.method === 'children';
  });
  rows.sort(function (a, b) {
    var da = a.band === 'out' ? -1 : a.days === null ? 1e9 : a.days;
    var db = b.band === 'out' ? -1 : b.days === null ? 1e9 : b.days;
    return da - db || String(a.name).localeCompare(String(b.name));
  });
  var shown = filter
    ? rows.filter(function (r) {
        return r.band === filter;
      })
    : rows;
  var perDayTotal = rows.reduce(function (s, r) {
    return s + (r.perDay || 0);
  }, 0);
  // The window every worker's pace is averaged over (resupply.window_for), as the
  // supply pages say it: one pace per worker, everywhere (#2342).
  var paceWindow =
    rows.reduce(function (w, r) {
      return Math.max(w, r.rateWindow || 0);
    }, 0) || 14;
  var maxDays = 60;

  function openWorker(r) {
    if (open === r.key) return setOpen(null);
    setOpen(r.key);
    var lineKey = askKey + ':' + r.key;
    if (lines[lineKey] || !actions || !actions.querySupply) return;
    actions
      .querySupply(aliases.worker || 'worker', {
        args: { supply_point_id: r.raw.supply_point_id },
        opportunity_id: r.opp,
        as_of: asOf || undefined,
      })
      .then(function (res) {
        var one = res.rows && res.rows[0];
        setLines(function (prev) {
          var next = Object.assign({}, prev);
          next[lineKey] = (one && one.timeline) || { days: [], counts: [] };
          return next;
        });
      })
      .catch(function (e) {
        setLines(function (prev) {
          var next = Object.assign({}, prev);
          next[lineKey] = { error: String(e.message || e) };
          return next;
        });
      });
  }

  function Spark(props) {
    var line = props.line;
    if (!line)
      return <div className="text-xs text-gray-500 py-2">Loading…</div>;
    if (line.error)
      return <div className="text-xs text-red-700 py-2">{line.error}</div>;
    var days = line.days || [];
    if (!days.length)
      return (
        <div className="text-xs text-gray-500 py-2">Nothing recorded yet.</div>
      );
    var W = 640,
      H = 120,
      P = 6;
    var t0 = new Date(days[0].on).getTime();
    var t1 = new Date(days[days.length - 1].on).getTime();
    (line.counts || []).forEach(function (c) {
      var t = new Date(c.on).getTime();
      if (t > t1) t1 = t;
    });
    var span = Math.max(t1 - t0, 86400000);
    var top = 1;
    days.forEach(function (d) {
      top = Math.max(top, Number(d.balance), Number(d.before));
    });
    (line.counts || []).forEach(function (c) {
      top = Math.max(top, Number(c.quantity));
    });
    function x(iso) {
      return P + ((new Date(iso).getTime() - t0) / span) * (W - 2 * P);
    }
    function y(v) {
      return H - P - (Number(v) / top) * (H - 2 * P);
    }
    var path = '';
    days.forEach(function (d, i) {
      path +=
        (i ? 'L' : 'M') +
        x(d.on) +
        ',' +
        y(d.before) +
        'L' +
        x(d.on) +
        ',' +
        y(d.balance);
    });
    return (
      <svg
        viewBox={'0 0 ' + W + ' ' + (H + 14)}
        className="w-full max-w-2xl h-32"
      >
        <text x={P} y={10} fontSize="10" fill="#6b7280">
          {fmt(top) + ' ' + units}
        </text>
        <text x={P} y={H + 12} fontSize="10" fill="#6b7280">
          {day(days[0].on)}
        </text>
        <text
          x={W - P}
          y={H + 12}
          fontSize="10"
          fill="#6b7280"
          textAnchor="end"
        >
          {day(new Date(t1).toISOString())}
        </text>
        <line x1={P} x2={W - P} y1={H - P} y2={H - P} stroke="#e5e7eb" />
        <path d={path} fill="none" stroke="#4f46e5" strokeWidth="2" />
        {(line.counts || []).map(function (c, i) {
          return (
            <circle
              key={i}
              cx={x(c.on)}
              cy={y(c.quantity)}
              r="4"
              fill="#f59e0b"
            >
              <title>
                {'Counted ' + fmt(Number(c.quantity)) + ' on ' + day(c.on)}
              </title>
            </circle>
          );
        })}
      </svg>
    );
  }

  // ══ Stock over time: every worker's bag, day by day ══
  //
  // `days` (worker_stock_days) is the ledger's own daily figures per worker; this only adds
  // them up by store and draws them. Held is a line, a hand-out a column in the same unit, so
  // one axis serves both and each re-supply shows as the column that lifts the line.
  var HELD = '#4f46e5';
  var HANDED = '#0d9488';
  var DAY = 86400000;
  function ms(iso) {
    return Date.parse(String(iso).slice(0, 10) + 'T00:00:00Z');
  }
  function shortDay(iso) {
    return new Date(ms(iso)).toLocaleDateString('en-GB', {
      day: 'numeric',
      month: 'short',
      timeZone: 'UTC',
    });
  }
  var dayRows = ((src.days && src.days.rows) || []).filter(function (w) {
    return w.days.length > 0 || w.opening > 0;
  });
  var axis = [];
  if (dayRows.length) {
    var firstMs = Math.min.apply(
      null,
      dayRows.map(function (w) {
        return w.days.length ? ms(w.days[0].on) : ms(fromDay);
      }),
    );
    for (var t = firstMs; t <= ms(fromDay); t += DAY)
      axis.push(new Date(t).toISOString().slice(0, 10));
  }
  var rowByKey = {};
  rows.forEach(function (r) {
    rowByKey[r.key] = r;
  });
  // One worker's days on the shared axis, with the days they had nothing.
  var held = dayRows.map(function (w) {
    var on = {};
    w.days.forEach(function (d) {
      on[d.on] = d;
    });
    var bag = Number(w.opening) || 0;
    var started = bag > 0;
    var got = [];
    var empty = 0;
    var own = rowByKey[w.opportunity_id + ':' + w.supply_point_id];
    var back = own && own.raw.handed_back_on;
    var series = axis.map(function (iso) {
      var d = on[iso];
      var received = d ? Number(d.received) || 0 : 0;
      if (received > 0) {
        got.push({ on: iso, quantity: received, first: !started });
        started = true;
      }
      if (d) bag = Number(d.held);
      // Holding nothing after handing the stock back is not a day without stock.
      var none = started && bag <= 0 && !(back && iso >= back);
      if (none) empty += 1;
      return {
        on: iso,
        held: bag,
        received: received,
        started: started,
        none: none,
      };
    });
    return {
      key: w.opportunity_id + ':' + w.supply_point_id,
      name: w.name,
      opp: w.opportunity_id,
      store: w.store_id,
      storeName: w.store_name || 'No store',
      series: series,
      got: got,
      empty: empty,
      row: rowByKey[w.opportunity_id + ':' + w.supply_point_id],
    };
  });
  var groups = [];
  held.forEach(function (w) {
    var g = groups.filter(function (x) {
      return x.id === w.store;
    })[0];
    if (!g) {
      g = { id: w.store, name: w.storeName, workers: [] };
      groups.push(g);
    }
    g.workers.push(w);
  });
  groups.forEach(function (g) {
    g.series = axis.map(function (iso, i) {
      return g.workers.reduce(
        function (sum, w) {
          sum.held += w.series[i].held;
          sum.received += w.series[i].received;
          if (w.series[i].received > 0) sum.workers += 1;
          if (w.series[i].none) sum.empty += 1;
          return sum;
        },
        { on: iso, held: 0, received: 0, workers: 0, empty: 0 },
      );
    });
  });
  groups.sort(function (a, b) {
    return b.workers.length - a.workers.length || a.name.localeCompare(b.name);
  });

  function niceTop(v) {
    var power = Math.pow(10, Math.floor(Math.log(Math.max(v, 1)) / Math.LN10));
    var steps = [1, 1.5, 2, 3, 4, 5, 6, 8, 10];
    for (var i = 0; i < steps.length; i++)
      if (v <= steps[i] * power) return steps[i] * power;
    return 10 * power;
  }
  function compact(v, top) {
    return top >= 10000 && v
      ? (v / 1000).toLocaleString() + 'K'
      : v.toLocaleString();
  }

  // One store's workers added up. `big` is the store picked; four small ones share a row otherwise.
  function StoreChart(g, big) {
    var W = big ? 1120 : 560;
    var H = big ? 270 : 210;
    var L = 46;
    var R = 14;
    var T = 14;
    var B = 26;
    var n = axis.length;
    var slot = (W - L - R) / Math.max(n, 1);
    var top = niceTop(
      Math.max.apply(
        null,
        g.series.map(function (d) {
          return Math.max(d.held, d.received);
        }),
      ),
    );
    function x(i) {
      return L + slot * (i + 0.5);
    }
    function y(v) {
      return H - B - (Math.max(v, 0) / top) * (H - T - B);
    }
    var line = g.series
      .map(function (d, i) {
        return (i ? 'L' : 'M') + x(i).toFixed(1) + ',' + y(d.held).toFixed(1);
      })
      .join('');
    var area =
      line + 'L' + x(n - 1) + ',' + y(0) + 'L' + x(0) + ',' + y(0) + 'Z';
    var barW = Math.min(slot * 0.62, 24);
    var every = Math.max(1, Math.ceil(n / (big ? 14 : 7)));
    var at = hover && hover.group === g.id ? hover.i : null;
    var d = at !== null ? g.series[at] : null;
    var last = g.series[n - 1];
    var left = at !== null && at > n / 2;
    return (
      <div className="relative">
        <svg
          viewBox={'0 0 ' + W + ' ' + H}
          className="w-full h-auto"
          role="img"
          aria-label={
            g.name +
            ': ' +
            units +
            " in workers' hands each day, and " +
            units +
            ' handed out'
          }
          onMouseLeave={function () {
            setHover(null);
          }}
        >
          {[0, 0.5, 1].map(function (f) {
            return (
              <g key={f}>
                <line
                  x1={L}
                  x2={W - R}
                  y1={y(top * f)}
                  y2={y(top * f)}
                  stroke={f ? '#eef0f3' : '#d1d5db'}
                />
                <text
                  x={L - 6}
                  y={y(top * f) + 4}
                  fontSize="11"
                  fill="#6b7280"
                  textAnchor="end"
                >
                  {compact(top * f, top)}
                </text>
              </g>
            );
          })}
          <path d={area} fill={HELD} fillOpacity="0.1" />
          {g.series.map(function (one, i) {
            if (!one.received) return null;
            var h = Math.max(y(0) - y(one.received), 1);
            var r = Math.min(4, h, barW / 2);
            var x0 = x(i) - barW / 2;
            return (
              <path
                key={one.on}
                fill={HANDED}
                d={
                  'M' +
                  x0 +
                  ',' +
                  y(0) +
                  'V' +
                  (y(0) - h + r) +
                  'Q' +
                  x0 +
                  ',' +
                  (y(0) - h) +
                  ' ' +
                  (x0 + r) +
                  ',' +
                  (y(0) - h) +
                  'H' +
                  (x0 + barW - r) +
                  'Q' +
                  (x0 + barW) +
                  ',' +
                  (y(0) - h) +
                  ' ' +
                  (x0 + barW) +
                  ',' +
                  (y(0) - h + r) +
                  'V' +
                  y(0) +
                  'Z'
                }
              />
            );
          })}
          <path
            d={line}
            fill="none"
            stroke={HELD}
            strokeWidth="2"
            strokeLinejoin="round"
            strokeLinecap="round"
          />
          <circle
            cx={x(n - 1)}
            cy={y(last.held)}
            r="4"
            fill={HELD}
            stroke="#fff"
            strokeWidth="2"
          />
          {axis.map(function (iso, i) {
            if (i % every) return null;
            return (
              <text
                key={iso}
                x={x(i)}
                y={H - 8}
                fontSize="11"
                fill="#6b7280"
                textAnchor="middle"
              >
                {shortDay(iso)}
              </text>
            );
          })}
          {at !== null && (
            <line
              x1={x(at)}
              x2={x(at)}
              y1={T}
              y2={y(0)}
              stroke="#6b7280"
              strokeWidth="1"
            />
          )}
          {axis.map(function (iso, i) {
            return (
              <rect
                key={iso}
                x={x(i) - slot / 2}
                y={0}
                width={slot}
                height={H}
                fill="transparent"
                onMouseEnter={function () {
                  setHover({ group: g.id, i: i });
                }}
              />
            );
          })}
        </svg>
        {d && (
          <div
            className="absolute rounded-md border border-gray-200 bg-white shadow-lg px-3 py-2 text-xs text-gray-700 pointer-events-none"
            style={{
              top: 8,
              left: left ? undefined : ((x(at) + 10) / W) * 100 + '%',
              right: left ? ((W - x(at) + 10) / W) * 100 + '%' : undefined,
              zIndex: 5,
            }}
          >
            <div className="font-semibold text-gray-900">{day(d.on)}</div>
            <div>
              {fmt(d.held) + ' ' + units + ' held at the end of the day'}
            </div>
            {d.received > 0 && (
              <div>
                {fmt(d.received) +
                  ' handed out to ' +
                  d.workers +
                  (d.workers === 1 ? ' worker' : ' workers')}
              </div>
            )}
            {d.empty > 0 && (
              <div>
                {d.empty +
                  (d.empty === 1 ? ' worker with none' : ' workers with none')}
              </div>
            )}
          </div>
        )}
      </div>
    );
  }

  // One worker's bag, small: the same line, a dot on each re-supply, a red foot on days with none.
  function WorkerLine(w, top) {
    var W = 620;
    var H = 58;
    var n = axis.length;
    var step = (W - 12) / Math.max(n - 1, 1);
    function x(i) {
      return 6 + i * step;
    }
    function y(v) {
      return H - 6 - (Math.max(v, 0) / top) * (H - 14);
    }
    var path = '';
    var begun = false;
    w.series.forEach(function (d, i) {
      if (!d.started) return;
      path +=
        (begun ? 'L' : 'M') + x(i).toFixed(1) + ',' + y(d.held).toFixed(1);
      begun = true;
    });
    return (
      <svg
        viewBox={'0 0 ' + W + ' ' + H}
        className="w-full h-auto"
        role="img"
        aria-label={
          w.name +
          ': re-supplied ' +
          w.got
            .filter(function (g) {
              return !g.first;
            })
            .map(function (g) {
              return shortDay(g.on);
            })
            .join(', ')
        }
      >
        <line x1="6" x2={W - 6} y1={y(0)} y2={y(0)} stroke="#e5e7eb" />
        <path
          d={path}
          fill="none"
          stroke={HELD}
          strokeWidth="2"
          strokeLinejoin="round"
        />
        {w.series.map(function (d, i) {
          if (!d.none) return null;
          return (
            <rect
              key={d.on}
              x={x(i) - step / 2}
              y={y(0) - 2}
              width={step}
              height="5"
              fill="#dc2626"
            >
              <title>{shortDay(d.on) + ': none left'}</title>
            </rect>
          );
        })}
        {w.series.map(function (d, i) {
          if (!d.received) return null;
          return (
            <circle
              key={d.on}
              cx={x(i)}
              cy={y(d.held)}
              r="4.5"
              fill={HANDED}
              stroke="#fff"
              strokeWidth="2"
            >
              <title>
                {shortDay(d.on) + ': given ' + fmt(d.received) + ' ' + units}
              </title>
            </circle>
          );
        })}
      </svg>
    );
  }

  function StockOverTime() {
    var shownGroups = storeId
      ? groups.filter(function (g) {
          return g.id === storeId;
        })
      : groups;
    if (!shownGroups.length) shownGroups = groups;
    var team = shownGroups.reduce(function (all, g) {
      return all.concat(g.workers);
    }, []);
    // Soonest to run out first, as in the list below; then the days they had none.
    team.sort(function (a, b) {
      var da = a.row && a.row.band !== 'out' ? a.row.days : -1;
      var db = b.row && b.row.band !== 'out' ? b.row.days : -1;
      if (da === null) da = 1e9;
      if (db === null) db = 1e9;
      return da - db || b.empty - a.empty || a.name.localeCompare(b.name);
    });
    var most = Math.max.apply(
      null,
      team.map(function (w) {
        return Math.max.apply(
          null,
          w.series.map(function (d) {
            return d.held;
          }),
        );
      }),
    );
    var list = allWorkers ? team : team.slice(0, 10);
    return (
      <div>
        <div className="flex flex-wrap items-center gap-2 mb-2">
          <span className="text-sm font-semibold text-gray-900 mr-1">
            Stock in workers' hands, day by day
          </span>
          {groups.length > 1 &&
            [{ id: null, name: 'All stores' }].concat(groups).map(function (g) {
              var on = storeId === g.id;
              return (
                <button
                  key={String(g.id)}
                  type="button"
                  aria-pressed={on}
                  onClick={function () {
                    setStoreId(g.id);
                    setAllWorkers(false);
                  }}
                  className={
                    'rounded-full border px-2.5 py-1 text-xs ' +
                    (on
                      ? 'border-gray-900 bg-gray-900 text-white'
                      : 'border-gray-300 bg-white text-gray-700')
                  }
                >
                  {g.name}
                </button>
              );
            })}
          <span className="inline-flex items-center gap-1.5 text-xs text-gray-600 ml-auto">
            <span
              style={{ width: 16, height: 2, background: HELD }}
              className="inline-block"
            ></span>
            {'held at the end of the day'}
          </span>
          <span className="inline-flex items-center gap-1.5 text-xs text-gray-600">
            <span
              style={{ width: 10, height: 10, background: HANDED }}
              className="inline-block rounded-sm"
            ></span>
            {'handed out that day'}
          </span>
        </div>
        <div
          className={
            shownGroups.length > 1
              ? 'grid grid-cols-1 lg:grid-cols-2 gap-3'
              : ''
          }
        >
          {shownGroups.map(function (g) {
            var now = g.series[g.series.length - 1];
            var pace = g.workers.reduce(function (sum, w) {
              return sum + ((w.row && w.row.perDay) || 0);
            }, 0);
            return (
              <div
                key={String(g.id)}
                className="rounded-lg border border-gray-200 bg-white p-3"
              >
                <div className="flex flex-wrap items-baseline justify-between gap-2 mb-1">
                  <span className="text-sm font-medium text-gray-900">
                    {g.name}
                  </span>
                  <span className="text-xs text-gray-600">
                    {g.workers.length +
                      (g.workers.length === 1 ? ' worker' : ' workers') +
                      ' · ' +
                      fmt(now.held) +
                      ' ' +
                      units +
                      ' held' +
                      (pace > 0
                        ? ' · ' + daysLeft(now.held / pace) + ' at recent pace'
                        : '')}
                  </span>
                </div>
                {StoreChart(g, shownGroups.length === 1)}
              </div>
            );
          })}
        </div>
        {shownGroups.length > 1 && (
          <div className="text-xs text-gray-500 mt-1">
            {'In ' + units + '. Each chart has its own scale.'}
          </div>
        )}

        <div className="mt-4 rounded-lg border border-gray-200 bg-white">
          <div className="px-4 py-2 text-xs text-gray-600 border-b border-gray-100">
            Each worker, soonest to run out first. A dot is a hand-out; red is a
            day that ended with none.
          </div>
          <div className="divide-y divide-gray-100">
            {list.map(function (w) {
              var again = w.got.filter(function (g) {
                return !g.first;
              });
              var r = w.row;
              return (
                <div
                  key={w.key}
                  className="px-4 py-1.5 flex flex-col gap-1 sm:flex-row sm:items-center sm:gap-3"
                >
                  <div className="sm:w-40 shrink-0">
                    <div className="text-sm font-medium text-gray-900">
                      {w.name}
                    </div>
                    <div className="text-xs text-gray-500">
                      {groups.length > 1 && !storeId
                        ? w.storeName
                        : multi
                          ? 'opportunity ' + w.opp
                          : ''}
                    </div>
                  </div>
                  <div className="flex-1 min-w-0" style={{ flexGrow: 2 }}>
                    {WorkerLine(w, most)}
                  </div>
                  <div className="sm:w-40 shrink-0 text-xs text-gray-700">
                    <div className="font-medium text-gray-900">
                      {fmt(w.series[w.series.length - 1].held) + ' ' + units}
                    </div>
                    <div>
                      {r && r.band === 'out'
                        ? 'none left'
                        : r && r.band === 'handed_back'
                          ? 'handed stock back'
                          : r && r.days !== null && r.days !== undefined
                            ? daysLeft(r.days)
                            : 'no run-out date yet'}
                    </div>
                  </div>
                  <div className="flex-1 min-w-0 text-xs text-gray-700">
                    <div>
                      {again.length
                        ? 'Re-supplied ' +
                          again
                            .map(function (g) {
                              return (
                                shortDay(g.on) + ' (' + fmt(g.quantity) + ')'
                              );
                            })
                            .join(', ')
                        : 'Starting stock only'}
                    </div>
                    {w.empty > 0 && (
                      <div className="text-red-700">
                        {'None in hand on ' +
                          w.empty +
                          (w.empty === 1 ? ' day' : ' days')}
                      </div>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
          {team.length > 10 && (
            <button
              type="button"
              className="w-full px-4 py-2 text-xs text-brand-indigo border-t border-gray-100"
              onClick={function () {
                setAllWorkers(!allWorkers);
              }}
            >
              {allWorkers
                ? 'Show the first 10'
                : 'Show all ' + team.length + ' workers'}
            </button>
          )}
        </div>
      </div>
    );
  }

  var storeRows = ((stores && stores.rows) || []).filter(function (s) {
    return s.kind !== 'user_held';
  });

  return (
    <div className="space-y-6">
      {controls}
      {oppErrors.length > 0 && (
        <div className="rounded-md border border-red-200 bg-red-50 px-4 py-2 text-sm text-red-800">
          {oppErrors.map(function (k) {
            return (
              <div key={k}>{'Opportunity ' + k + ': ' + perOpp[k].error}</div>
            );
          })}
        </div>
      )}

      {/* The one headline for workers in trouble, worded by the server
          (belief.below_minimum_line) so Network, the map and Overview say the
          same count in the same words (#2344). The bands further down are how
          long stock lasts, a different measure, and are labelled so. */}
      {forecastRow && forecastRow.data_to && (
        <div className="text-xs text-gray-600" data-testid="stock-as-of">
          {'Based on visits up to ' + day(forecastRow.data_to) + '.'}
        </div>
      )}
      {rollup.below_minimum && rollup.below_minimum.workers > 0 && (
        <div
          className={
            'rounded-md border px-4 py-2 text-sm font-medium ' +
            (rollup.below_minimum.below
              ? 'border-amber-200 bg-amber-50 text-amber-900'
              : 'border-gray-200 bg-white text-gray-700')
          }
        >
          {rollup.below_minimum.line}
        </div>
      )}

      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        <div className="rounded-lg border border-gray-200 bg-white p-3">
          <div className="text-xs uppercase tracking-wide text-gray-500">
            With workers
          </div>
          <div className="text-2xl font-semibold text-gray-900">
            {fmt(totals.on_hand)}{' '}
            <span className="text-sm font-normal text-gray-500">{units}</span>
          </div>
          {courseSize > 0 && totals.on_hand !== undefined && (
            <div className="text-xs text-gray-500">
              {'≈ ' +
                fmt(totals.on_hand / courseSize) +
                ' ' +
                courseLabel +
                ' (' +
                courseNote +
                ')'}
            </div>
          )}
        </div>
        <div className="rounded-lg border border-gray-200 bg-white p-3">
          <div className="text-xs uppercase tracking-wide text-gray-500">
            Given out at visits
          </div>
          <div className="text-2xl font-semibold text-gray-900">
            {fmt(totals.dispensed)}{' '}
            <span className="text-sm font-normal text-gray-500">{units}</span>
          </div>
          {totals.unapproved_share !== null &&
            totals.unapproved_share !== undefined && (
              <div className="text-xs text-gray-500">
                {(totals.unapproved_share > 0 && totals.unapproved_share < 0.5
                  ? 'under 1'
                  : Math.round(totals.unapproved_share)) +
                  '% on visits not yet approved'}
              </div>
            )}
        </div>
        <div className="rounded-lg border border-gray-200 bg-white p-3">
          <div className="text-xs uppercase tracking-wide text-gray-500">
            Going out, a day
          </div>
          <div className="text-2xl font-semibold text-gray-900">
            {fmt(perDayTotal)}{' '}
            <span className="text-sm font-normal text-gray-500">{units}</span>
          </div>
          <div className="text-xs text-gray-500">
            {"each worker's last " + paceWindow + ' days, added'}
          </div>
        </div>
        <div className="rounded-lg border border-gray-200 bg-white p-3">
          <div className="text-xs uppercase tracking-wide text-gray-500">
            Workers
          </div>
          <div className="text-2xl font-semibold text-gray-900">
            {rollup.workers || 0}
          </div>
          <div className="text-xs text-gray-500">
            {(rollup.never_counted || 0) +
              ' never counted · ' +
              (rollup.no_answer_visits || 0) +
              ' visits did not say'}
          </div>
        </div>
      </div>

      {dayRows.length > 0 && StockOverTime()}

      <div>
        <div className="flex flex-wrap items-center gap-2 mb-2">
          <span className="text-sm font-semibold text-gray-900 mr-1">
            How long it lasts
          </span>
          <span className="text-xs text-gray-600 mr-2">
            {src.forecast
              ? "Days until each FLW runs out, based on the children they're treating."
              : "Days until each FLW runs out, at each FLW's own pace over their last " +
                paceWindow +
                ' days.'}
            {src.forecast &&
              rows.some(function (r) {
                return r.method === 'pace';
              }) &&
              (usesChildren
                ? ' Where we do not know their children yet, it is their recent pace instead, marked on the row.'
                : " We do not know their children yet, so this is each FLW's recent pace (their last " +
                  paceWindow +
                  ' days).')}
          </span>
          {BANDS.map(function (b) {
            var n = bandCounts[b[0]] || 0;
            if (!n) return null;
            var on = filter === b[0];
            return (
              <button
                key={b[0]}
                type="button"
                onClick={function () {
                  setFilter(on ? null : b[0]);
                }}
                className={
                  'inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs ' +
                  (on
                    ? 'border-gray-900 bg-gray-900 text-white'
                    : 'border-gray-300 bg-white text-gray-700')
                }
              >
                <span
                  className={'inline-block w-2 h-2 rounded-full ' + b[2]}
                ></span>
                {b[1] + ' · ' + n}
              </button>
            );
          })}
          {filter && (
            <button
              type="button"
              className="text-xs text-brand-indigo underline"
              onClick={function () {
                setFilter(null);
              }}
            >
              show all
            </button>
          )}
        </div>
        <div className="rounded-lg border border-gray-200 bg-white divide-y divide-gray-100">
          {shown.map(function (r) {
            var band = BANDS.filter(function (b) {
              return b[0] === r.band;
            })[0];
            var width =
              r.band === 'out'
                ? 0
                : r.days === null
                  ? 0
                  : (Math.min(r.days, maxDays) / maxDays) * 100;
            var early =
              r.rateDays !== null && r.rateDays !== undefined && r.rateDays < 7;
            return (
              <div key={r.key}>
                <button
                  type="button"
                  onClick={function () {
                    openWorker(r);
                  }}
                  className="w-full text-left px-4 py-2.5 hover:bg-gray-50"
                >
                  <div className="flex flex-col gap-1 sm:flex-row sm:items-center sm:gap-3">
                    <div className="sm:w-40 shrink-0">
                      <div className="text-sm font-medium text-gray-900">
                        {r.name}
                      </div>
                      {multi && (
                        <div className="text-xs text-gray-500">
                          {'opportunity ' + r.opp}
                        </div>
                      )}
                    </div>
                    <div className="flex-1 min-w-0">
                      <div className="h-3 rounded bg-gray-100 overflow-hidden">
                        <div
                          className={'h-3 ' + band[2]}
                          style={{ width: width + '%' }}
                        ></div>
                      </div>
                      <div className="mt-1 text-xs text-gray-600">
                        {fmt(r.onHand) + ' ' + units + ' held'}
                        {r.band === 'out'
                          ? ' · out of stock'
                          : r.band === 'handed_back'
                            ? ' · handed stock back ' +
                              addDays(
                                daysBetween(fromDay, r.raw.handed_back_on),
                              )
                            : r.beyond
                              ? ' · lasts beyond the ' +
                                forecastWeeks +
                                ' weeks looked at, for ' +
                                r.children +
                                ' children'
                              : r.days !== null
                                ? ' · ' +
                                  daysLeft(r.days) +
                                  (fromDay
                                    ? ', runs out ' + addDays(r.days)
                                    : '') +
                                  (r.method === 'children'
                                    ? ', for ' + r.children + ' children'
                                    : ', at recent pace')
                                : r.rateDays
                                  ? ' · given out on ' +
                                    r.rateDays +
                                    (r.rateDays === 1 ? ' day' : ' days') +
                                    ' so far, ' +
                                    (r.raw.rate_days_needed || 7) +
                                    ' needed for a run-out date'
                                  : ' · nothing given out lately, so no run-out date'}
                        {r.perDay !== null && (
                          <span className={early ? 'text-gray-400' : ''}>
                            {' · ' +
                              (r.perDay < 1
                                ? r.perDay.toFixed(1)
                                : fmt(r.perDay)) +
                              ' a day' +
                              (r.rateDays
                                ? ' (over ' + r.rateDays + ' days)'
                                : ' so far')}
                          </span>
                        )}
                      </div>
                    </div>
                    <div className="sm:w-48 shrink-0 sm:text-right text-xs text-gray-600">
                      {r.counted !== null ? (
                        <span>
                          {'counted ' +
                            fmt(r.counted) +
                            ' on ' +
                            day(r.countedOn)}
                          {r.gap !== null && r.gap !== 0 && (
                            <span
                              className={
                                r.gap < 0
                                  ? 'text-red-700 font-medium'
                                  : 'text-gray-700 font-medium'
                              }
                            >
                              {' (' + (r.gap > 0 ? '+' : '') + fmt(r.gap) + ')'}
                            </span>
                          )}
                        </span>
                      ) : (
                        <span className="text-gray-400">never counted</span>
                      )}
                    </div>
                  </div>
                </button>
                {open === r.key && (
                  <div className="px-4 pb-3 bg-gray-50">
                    <div className="text-xs text-gray-600 pt-2">
                      Stock held, day by day (deliveries step it up, visits step
                      it down); orange dots are their counts.
                    </div>
                    <Spark line={lines[askKey + ':' + r.key]} />
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </div>

      <div>
        <div className="text-sm font-semibold text-gray-900 mb-2">
          Does it add up?
        </div>
        {/* On a phone, one card per worker with the count and its gap first:
            the table scrolled sideways and hid both off the right edge (#2350
            made the supply pages' own tables cards; this one is the review's). */}
        {/* lg, not sm: render code is never scanned by Tailwind, and the built
            stylesheet has lg:hidden / lg:block but no sm:hidden -- with it the
            cards showed beside the table on a desktop. */}
        <div className="lg:hidden rounded-lg border border-gray-200 bg-white divide-y divide-gray-100">
          {rows
            .slice()
            .sort(function (a, b) {
              return String(a.name).localeCompare(String(b.name));
            })
            .map(function (r) {
              return (
                <div key={r.key} className="px-3 py-2 text-sm">
                  <div className="flex items-baseline justify-between gap-2">
                    <span className="font-medium text-gray-900">{r.name}</span>
                    <span
                      className={
                        'tabular-nums ' +
                        (r.gap
                          ? r.gap < 0
                            ? 'text-red-700 font-medium'
                            : 'text-gray-900 font-medium'
                          : 'text-gray-500')
                      }
                    >
                      {r.gap !== null
                        ? 'gap ' + (r.gap > 0 ? '+' : '') + fmt(r.gap)
                        : 'never counted'}
                    </span>
                  </div>
                  {r.counted !== null && (
                    <div className="text-xs text-gray-700 tabular-nums">
                      {'counted ' +
                        fmt(r.counted) +
                        (r.countedOn ? ' on ' + day(r.countedOn) : '') +
                        ' · ledger that day ' +
                        fmt(r.ledgerOnCount)}
                    </div>
                  )}
                  <div className="text-xs text-gray-500 tabular-nums">
                    {'issued ' +
                      fmt(r.issued) +
                      ' · given out ' +
                      fmt(r.given) +
                      ' · held ' +
                      fmt(r.onHand)}
                    {r.noAnswer
                      ? ' · ' + r.noAnswer + " visits didn't say"
                      : ''}
                    {r.given && r.unapproved
                      ? ' · ' +
                        Math.round(((r.unapproved || 0) / r.given) * 100) +
                        '% on unapproved visits'
                      : ''}
                  </div>
                </div>
              );
            })}
        </div>
        <div className="hidden lg:block overflow-x-auto rounded-lg border border-gray-200 bg-white">
          <table className="min-w-full text-sm">
            <thead className="bg-gray-50 text-xs uppercase tracking-wide text-gray-500">
              <tr>
                <th className="text-left px-3 py-2">Worker</th>
                <th className="text-right px-3 py-2">Issued</th>
                <th className="text-right px-3 py-2">Given out</th>
                <th className="text-right px-3 py-2">Official figure</th>
                <th className="text-right px-3 py-2">Ledger says held</th>
                <th className="text-right px-3 py-2">They counted</th>
                <th className="text-right px-3 py-2">Ledger that day</th>
                <th className="text-right px-3 py-2">Gap</th>
                <th className="text-right px-3 py-2">Visits that didn't say</th>
                <th className="text-right px-3 py-2">On unapproved visits</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-gray-100">
              {rows
                .slice()
                .sort(function (a, b) {
                  return String(a.name).localeCompare(String(b.name));
                })
                .map(function (r) {
                  return (
                    <tr key={r.key}>
                      <td className="px-3 py-1.5 text-gray-900">{r.name}</td>
                      <td className="px-3 py-1.5 text-right tabular-nums">
                        {fmt(r.issued)}
                      </td>
                      <td className="px-3 py-1.5 text-right tabular-nums">
                        {fmt(r.given)}
                      </td>
                      <td className="px-3 py-1.5 text-right tabular-nums">
                        {r.official ? fmt(amount(r.official.amount)) : '—'}
                        {r.official && (
                          <div
                            className={
                              'text-xs ' +
                              (r.official.differs
                                ? 'text-amber-800'
                                : 'text-gray-500')
                            }
                            title={r.official.note}
                          >
                            {(r.official.source === 'phone'
                              ? 'phone balance'
                              : 'Supply records') +
                              (r.official.differs ? ', differs' : '')}
                          </div>
                        )}
                      </td>
                      <td className="px-3 py-1.5 text-right tabular-nums">
                        {fmt(r.onHand)}
                      </td>
                      <td className="px-3 py-1.5 text-right tabular-nums">
                        {r.counted !== null ? fmt(r.counted) : '—'}
                        {r.counted !== null && r.countedOn && (
                          <div className="text-xs text-gray-500">
                            {day(r.countedOn)}
                          </div>
                        )}
                      </td>
                      {/* The gap is against the ledger on the count day, not
                          the held figure beside it: a delivery after the
                          count (28 Sep, counted 27 Sep) read 269 held · 97
                          counted · gap 0 -- a row that did not add up. */}
                      <td className="px-3 py-1.5 text-right tabular-nums">
                        {r.ledgerOnCount !== null ? fmt(r.ledgerOnCount) : '—'}
                      </td>
                      <td
                        className={
                          'px-3 py-1.5 text-right tabular-nums ' +
                          (r.gap
                            ? r.gap < 0
                              ? 'text-red-700'
                              : 'text-gray-900'
                            : 'text-gray-400')
                        }
                      >
                        {r.gap !== null
                          ? (r.gap > 0 ? '+' : '') + fmt(r.gap)
                          : '—'}
                      </td>
                      <td className="px-3 py-1.5 text-right tabular-nums">
                        {r.noAnswer || '—'}
                      </td>
                      <td className="px-3 py-1.5 text-right tabular-nums">
                        {r.given
                          ? Math.round(((r.unapproved || 0) / r.given) * 100) +
                            '%'
                          : '—'}
                      </td>
                    </tr>
                  );
                })}
            </tbody>
          </table>
        </div>
        <div className="text-xs text-gray-500 mt-1">
          Gap is what they counted minus the ledger that day: negative means
          fewer in the bag than the records say.
        </div>
      </div>

      {storeRows.length > 0 && (
        <div>
          <div className="text-sm font-semibold text-gray-900 mb-2">
            Behind them: the stores
          </div>
          <div className="rounded-lg border border-gray-200 bg-white divide-y divide-gray-100">
            {storeRows.map(function (s) {
              var base = amount(s.on_hand_in_base);
              var packs = amount(s.on_hand);
              var packUnit = s.on_hand && s.on_hand.unit;
              return (
                <div
                  key={s.program_id + ':' + s.supply_point_id}
                  className="flex items-center justify-between px-4 py-2 text-sm"
                >
                  <div className="text-gray-900">
                    {s.name}
                    <span className="text-xs text-gray-500">
                      {' · ' + String(s.kind || '').replace(/_/g, ' ')}
                    </span>
                  </div>
                  <div className="text-gray-700 tabular-nums">
                    {base !== null
                      ? fmt(base) + ' ' + units
                      : fmt(packs) + ' ' + (packUnit || '')}
                    {base !== null &&
                    packs !== null &&
                    packUnit &&
                    packUnit !== unit ? (
                      <span className="text-xs text-gray-500">
                        {' · ' + fmt(packs) + ' ' + packUnit + 's'}
                      </span>
                    ) : null}
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}
