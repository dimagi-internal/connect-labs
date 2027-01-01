// A query's result on the Data page: its table, its chart, and the card around them. Joined to the
// page by data.js, which runs the query and follows a click on a cell.
window.LabsDataParts = window.LabsDataParts || {};
window.LabsDataParts.results = function (page) {
  'use strict';
  const { formatValue } = window.LabsDataFormat;
  const { $, describe, el, emptyAtConnect, openVisit, space, watchLoad } = page;

  // The chart a result's display asked for (`display.chart`), drawn by the module the
  // results card draws with (result_chart.js, the same SVG), or '' when there is none to
  // draw: no chart asked for, or none that fits the rows.
  function chartOf(data, shown, width) {
    const C = window.LabsResultChart;
    if (!C || !shown || !shown.chart || !data.rows || !data.rows.length)
      return '';
    const view = C.view(data, shown);
    const axes = view.axes();
    if (!axes.fromDisplay) return '';
    return view.draw({ ...axes, rows: data.rows, width });
  }

  // Chart | Table, as the results card has them: the chart first when the display asked
  // for one (it is what whoever saved it meant to be seen), the table one click away.
  function chartAndTable(data, shown, tableWrap) {
    const html = chartOf(data, shown, chartWidth());
    if (!html) return [tableWrap];
    const chartBox = el('div', { class: 'ex-chart' });
    // Every value in it was escaped by the module (result_chart.js esc).
    chartBox.innerHTML = html;
    tableWrap.hidden = true;
    const tabs = el('div', { class: 'ex-viewtabs', role: 'tablist' });
    const pick = (which) => {
      chartBox.hidden = which !== 'chart';
      tableWrap.hidden = which !== 'table';
      tabs
        .querySelectorAll('button')
        .forEach((b) =>
          b.setAttribute('aria-selected', String(b.dataset.view === which)),
        );
    };
    ['chart', 'table'].forEach((which) =>
      tabs.append(
        el(
          'button',
          {
            type: 'button',
            role: 'tab',
            'data-view': which,
            'aria-selected': String(which === 'chart'),
            onclick: () => pick(which),
          },
          which === 'chart' ? 'Chart' : 'Table',
        ),
      ),
    );
    return [tabs, chartBox, tableWrap];
  }

  // The width a chart has: the canvas's, less the card's padding.
  function chartWidth() {
    const canvas = $('ex-canvas') || $('ex-panes');
    const w = canvas && canvas.clientWidth;
    return w ? Math.max(320, w - 26) : 800;
  }

  // A result's footer line: rows, time, and what it was over.
  function appendResultCard(
    box,
    data,
    table,
    {
      trail: trailEl,
      drillable,
      shown = null,
      rerun = null,
      ownSources = false,
    },
  ) {
    const n = data.opportunities.length;
    const opps = data.workflow
      ? `${data.workflow.name} (${n} opportunit${n === 1 ? 'y' : 'ies'})`
      : data.opportunities.length > 3
        ? `${data.opportunities.length} opportunities`
        : data.opportunities.map((o) => o.name).join(', ');
    // A result over opportunities with nothing cached is not a result about them: a 0
    // here means "not loaded", and it must say so where the number is, not only in the
    // Sources card further down the rail.
    const unloaded = (data.opportunities || []).filter(
      (o) => 'cached_at' in o && !o.cached_at && !emptyAtConnect.has(o.id),
    );
    let notLoaded = '';
    if (unloaded.length) {
      const action = el('span');
      const loadsBefore = page.loadsDone;
      // What to do about it, as the load stands: loading now (a space loads its sources
      // when it opens), loaded since this ran (run it again), or not loaded (load them).
      const paint = () => {
        const loaded =
          page.loadsDone > loadsBefore &&
          !!page.described &&
          unloaded.every((o) =>
            page.described.opportunities.some(
              (d) => d.opportunity_id === o.id && d.cached_visits > 0,
            ),
          );
        // The page loads its own sources, not another query's.
        if (ownSources)
          action.replaceChildren(
            space
              ? 'Open this query on the Data page to load them.'
              : 'Open it in the editor to load them.',
          );
        else if (page.loading)
          action.replaceChildren('They are loading from Connect now…');
        else if (loaded && rerun)
          action.replaceChildren(
            'They have loaded now: ',
            el(
              'button',
              { type: 'button', class: 'ex-link', onclick: rerun },
              'run it again',
            ),
            '.',
          );
        else
          action.replaceChildren(
            el(
              'button',
              {
                type: 'button',
                class: 'ex-link',
                onclick: () => describe(true),
              },
              'Load them from Connect',
            ),
            ', then run it again.',
          );
      };
      paint();
      notLoaded = el(
        'div',
        { class: 'ex-warn', style: 'margin: 8px 12px' },
        unloaded.length === n
          ? `None of these ${n} opportunities is loaded yet, so this result counts nothing — it is not a real zero. `
          : `${unloaded.length} of ${n} opportunities aren't loaded yet, so this result leaves out their visits. `,
        action,
      );
      watchLoad(notLoaded, paint);
    }
    box.append(
      el(
        'div',
        { class: 'ex-card' },
        trailEl || '',
        notLoaded,
        ...chartAndTable(
          data,
          shown,
          el('div', { class: 'ex-table-wrap' }, table),
        ),
        el(
          'div',
          { class: 'ex-status' },
          el('b', {}, `${data.row_count.toLocaleString()} rows`),
          data.truncated ? ' (truncated — raise max rows or aggregate)' : '',
          ` · ${data.elapsed_ms} ms · over ${space && !ownSources ? space.name + ': ' : ''}${opps}`,
          (drillable || []).some(Boolean)
            ? ' · click a number to see the rows behind it'
            : '',
        ),
        page.resultOrigin(data),
      ),
    );
  }

  // The table of a result. `drillable` cells open the rows behind them (the editor
  // only); a visit_id opens the visit in a tab. `labels` is the result's display.
  function resultTable(
    data,
    { drillable = [], onDrill = null, labels = null, ownSources = false },
  ) {
    const label = (c) => {
      const spec = labels && labels.columns && labels.columns[c];
      return (spec && spec.label) || c;
    };
    const formats = data.columns.map(
      (c) =>
        (labels &&
          labels.columns &&
          labels.columns[c] &&
          labels.columns[c].format) ||
        null,
    );
    const currency = (labels && labels.currency) || 'USD';
    const table = el('table', { class: 'ex-table' });
    table.append(
      el(
        'thead',
        {},
        el(
          'tr',
          {},
          data.columns.map((c) => {
            const shown = label(c);
            return el('th', shown === c ? {} : { title: c }, shown);
          }),
        ),
      ),
    );
    const tbody = el('tbody');
    const visitCol = data.columns.indexOf('visit_id');
    data.rows.forEach((r) =>
      tbody.append(
        el(
          'tr',
          {},
          r.map((v, i) => {
            const drill = onDrill && drillable[i] && i !== visitCol;
            const shown =
              v === null
                ? el('span', { class: 'ex-muted' }, 'null')
                : i === visitCol
                  ? el(
                      'button',
                      {
                        class: 'ex-link',
                        title: 'Open this visit, form and all',
                        onclick: () =>
                          openVisit(
                            String(v),
                            (data.opportunities || []).map((o) => o.id),
                            ownSources,
                          ),
                      },
                      String(v),
                    )
                  : typeof v === 'object'
                    ? JSON.stringify(v)
                    : formatValue(v, formats[i], currency);
            // A button fills the cell, so the rows behind it open from the keyboard too.
            return drill
              ? el(
                  'td',
                  { class: 'ex-drill' },
                  el(
                    'button',
                    {
                      type: 'button',
                      title:
                        'See the rows behind this, and the SQL that selects them',
                      onclick: () => onDrill(r, i, data.columns[i]),
                    },
                    shown,
                  ),
                )
              : el(
                  'td',
                  {
                    title:
                      typeof v === 'object' && v !== null
                        ? JSON.stringify(v)
                        : String(v ?? ''),
                  },
                  shown,
                );
          }),
        ),
      ),
    );
    table.append(tbody);
    return table;
  }

  return {
    appendResultCard,
    resultTable,
  };
};
