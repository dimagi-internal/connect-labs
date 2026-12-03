/* One row per country: a scenario's programmes, or a group's scenarios, side by side with their footnotes.
 *
 * The table is the server's (`effectiveness.bycountry`): its columns, rows, totals and numbered notes. This only lays
 * it out: a column group per programme (or scenario) with the multiple (green when it clears the bar), the people, the
 * cost a year and the deaths averted; the best column; the country's own notes; the totals and the part that clears
 * the bar; then every note in full. A figure carries only its markers. Market size, the Workspace and a group's page
 * draw it the same way.
 *
 * A wide table (more than `COMPACT_ABOVE` column groups) opens compact: per column group only the multiple and the
 * deaths averted (the people and the cost are still in the CSV); "Full" shows all four. The choice is kept in the
 * address (`?bc=compact|full`). The table scrolls in its own box, the header row and the country column pinned, with
 * a shadow and a hint on the side that has more. What every column group shares (the baseline method) is said once
 * above the table (`table.caption`), not as a note on each. */
(function () {
  'use strict';
  var U = window.EffUI;

  //: Above this many column groups the table opens compact.
  var COMPACT_ABOVE = 3;
  //: The address parameter that keeps the reader's choice.
  var PARAM = 'bc';

  // Compact or full: the reader's choice from the address, else compact for a wide table.
  function compactOf(table, search) {
    var got = new URLSearchParams(
      search == null ? window.location.search : search,
    ).get(PARAM);
    if (got === 'compact') return true;
    if (got === 'full') return false;
    return (table.columns || []).length > COMPACT_ABOVE;
  }

  // Keep the choice in the address, every other parameter as it is.
  function remember(compact) {
    try {
      var p = new URLSearchParams(window.location.search);
      p.set(PARAM, compact ? 'compact' : 'full');
      history.replaceState(
        history.state,
        '',
        window.location.pathname + '?' + p.toString() + window.location.hash,
      );
    } catch (e) {
      /* a sandboxed frame */
    }
  }

  // Which edges of the scroll box have more beyond them: a class each, for the shadow and the hint.
  function edges(wrap, box, hint) {
    var more = box.scrollWidth - box.clientWidth > 1;
    var left = more && box.scrollLeft > 1;
    var right = more && box.scrollLeft + box.clientWidth < box.scrollWidth - 1;
    wrap.classList.toggle('more-left', left);
    wrap.classList.toggle('more-right', right);
    if (hint) hint.hidden = !more;
    return { more: more, left: left, right: right };
  }

  function mult(v) {
    return v == null ? '–' : v.toFixed(1) + 'x';
  }

  // The rows in the order asked: by the best multiple (the server's order), or by deaths averted.
  function sorted(rows, how) {
    var out = rows.slice();
    if (how === 'deaths')
      out.sort(function (a, b) {
        return (
          (b.deaths == null ? -1 : b.deaths) -
            (a.deaths == null ? -1 : a.deaths) ||
          (a.country < b.country ? -1 : 1)
        );
      });
    return out;
  }

  // The footnote markers on a figure: one superscript, the numbers comma-separated ("6,7,8"), each with its note as a
  // tooltip.
  function marks(nums, notes) {
    var h = U.h;
    var by = {};
    (notes || []).forEach(function (n) {
      by[n.n] = n;
    });
    if (!nums || !nums.length) return [];
    var kids = [];
    nums.forEach(function (n, i) {
      var note = by[n] || {};
      if (i) kids.push(',');
      kids.push(
        h('span', {
          title: note.text ? note.short + ': ' + note.text : null,
          text: String(n),
          data: { note: String(n) },
        }),
      );
    });
    return [h('sup', { class: 'fn' }, kids)];
  }

  function cellsFor(cell, notes, compact) {
    var h = U.h;
    var span = compact ? 2 : 4;
    if (cell == null)
      return [h('td', { class: 'n gap', colspan: span, text: '—' })];
    if (cell.missing)
      return [
        h(
          'td',
          { class: 'n gap', colspan: span },
          ['—'].concat(marks(cell.notes, notes)),
        ),
      ];
    var out = [
      h(
        'td',
        {
          class:
            'n mult ' +
            (cell.multiple == null ? '' : cell.clears ? 'ok' : 'lo'),
          title:
            cell.multiple == null
              ? 'not valued'
              : cell.clears
                ? 'clears the bar'
                : 'below the bar',
        },
        [cell.multiple == null ? 'not valued' : mult(cell.multiple)].concat(
          marks(cell.notes, notes),
        ),
      ),
    ];
    if (!compact)
      out.push(
        h('td', {
          class: 'n',
          text: U.num(cell.people) + (cell.floor ? '+' : ''),
        }),
        h('td', { class: 'n', text: U.usd(cell.cost) }),
      );
    out.push(h('td', { class: 'n', text: U.num(cell.deaths) }));
    return out;
  }

  function totalCells(t, part, compact) {
    var h = U.h;
    if (!t)
      return [h('td', { class: 'n gap', colspan: compact ? 2 : 4, text: '—' })];
    var s = part ? t.clearing : t;
    var out = [
      h('td', {
        class: 'n',
        text: part
          ? s.countries + (s.countries === 1 ? ' country' : ' countries')
          : mult(t.multiple),
        title: part ? null : 'all its places together, weighted by spend',
      }),
    ];
    if (!compact)
      out.push(
        h('td', {
          class: 'n',
          text: U.num(s.people) + (!part && t.floor ? '+' : ''),
        }),
        h('td', { class: 'n', text: U.usd(s.cost) }),
      );
    out.push(h('td', { class: 'n', text: U.num(s.deaths) }));
    return out;
  }

  // Draw `table` into `el`. opts: `countryHref(row)`, `csvHref` (a link to the same table as a CSV), `sort`
  // ('multiple' | 'deaths'), `compact` (true | false; else the address's choice, else compact when wide), `caption`.
  function draw(el, table, opts) {
    opts = opts || {};
    var h = U.h;
    var how = opts.sort || 'multiple';
    var compact =
      typeof opts.compact === 'boolean' ? opts.compact : compactOf(table);
    var cols = table.columns || [];
    var many = cols.length > 1;
    var notes = table.notes || [];
    var select = h(
      'select',
      { 'data-testid': 'by-country-sort' },
      (table.sorts || []).map(function (s) {
        return h('option', {
          value: s.key,
          text: s.label,
          selected: s.key === how ? true : null,
        });
      }),
    );
    select.addEventListener('change', function () {
      draw(
        el,
        table,
        Object.assign({}, opts, { sort: select.value, compact: compact }),
      );
    });
    var view = h(
      'span',
      { class: 'bc-view', role: 'group', 'aria-label': 'Columns shown' },
      [
        [
          true,
          'Compact',
          'Each column group: the multiple and the deaths averted (people and cost are in the CSV)',
        ],
        [
          false,
          'Full',
          'Each column group: the multiple, the people, the cost a year and the deaths averted',
        ],
      ].map(function (o) {
        var b = h('button', {
          type: 'button',
          class: 'btn small' + (o[0] === compact ? ' on' : ''),
          'aria-pressed': o[0] === compact ? 'true' : 'false',
          'data-testid': 'by-country-' + (o[0] ? 'compact' : 'full'),
          title: o[2],
          text: o[1],
        });
        b.addEventListener('click', function () {
          if (o[0] === compact) return;
          remember(o[0]);
          draw(
            el,
            table,
            Object.assign({}, opts, { sort: how, compact: o[0] }),
          );
        });
        return b;
      }),
    );
    var head1 = [h('th', { rowspan: 2, class: 'ctry', text: 'Country' })];
    var head2 = [];
    cols.forEach(function (c) {
      head1.push(
        h(
          'th',
          {
            colspan: compact ? 2 : 4,
            class: 'grp',
            title: c.scenario_name
              ? c.programme + ' · ' + c.scenario_name
              : c.programme,
          },
          [c.label].concat(marks(c.notes, notes)),
        ),
      );
      head2.push(h('th', { class: 'n', text: 'Multiple' }));
      if (!compact)
        head2.push(
          h('th', {
            class: 'n',
            text: c.noun ? 'People (' + c.noun + ')' : 'People',
          }),
          h('th', { class: 'n', text: 'Cost a year' }),
        );
      head2.push(h('th', { class: 'n', text: 'Deaths averted' }));
    });
    if (many) head1.push(h('th', { rowspan: 2, text: 'Best' }));
    head1.push(h('th', { rowspan: 2, text: 'Notes' }));
    var body = sorted(table.rows || [], how).map(function (r) {
      var href = opts.countryHref ? opts.countryHref(r) : r.path;
      var tds = [
        h('td', { class: 'ctry' }, [
          href
            ? h('a', {
                href: href,
                text: r.country,
                title: 'Every input behind ' + r.country,
              })
            : r.country,
        ]),
      ];
      cols.forEach(function (c) {
        tds = tds.concat(cellsFor(r.cells[c.key], notes, compact));
      });
      if (many)
        tds.push(
          h('td', {
            class: 'best ' + (r.best ? (r.best.clears ? 'ok' : 'lo') : ''),
            text: r.best
              ? r.best.label + ' (' + mult(r.best.multiple) + ')'
              : '–',
          }),
        );
      tds.push(h('td', { class: 'notes' }, marks(r.notes, notes)));
      return h(
        'tr',
        { class: r.missing ? 'missing' : null, data: { iso3: r.iso3 } },
        tds,
      );
    });
    var foot = [
      ['Total', false],
      ['Clears the bar' + (table.bar ? ' (' + table.bar + 'x)' : ''), true],
    ].map(function (t) {
      var tds = [h('th', { class: 'ctry', text: t[0] })];
      cols.forEach(function (c) {
        tds = tds.concat(
          totalCells((table.totals || {})[c.key], t[1], compact),
        );
      });
      if (many) tds.push(h('td', {}));
      tds.push(h('td', {}));
      return h('tr', { class: t[1] ? 'clearing' : 'total' }, tds);
    });
    var tableEl = h(
      'table',
      {
        class: 'bycountry' + (compact ? ' compact' : ''),
        'data-testid': 'by-country-table',
      },
      [
        h('thead', {}, [h('tr', {}, head1), h('tr', {}, head2)]),
        h('tbody', {}, body),
        h('tfoot', {}, foot),
      ],
    );
    var hint = h('span', {
      class: 'bc-hint muted',
      'data-testid': 'by-country-scroll-hint',
      text: 'Scroll sideways for more columns →',
      hidden: true,
    });
    var box = h(
      'div',
      {
        class: 'scroll bc-scroll',
        tabindex: '0',
        'data-testid': 'by-country-scroll',
      },
      [tableEl],
    );
    var wrap = h('div', { class: 'bc-wrap' }, [box]);
    U.put(el, [
      h('div', { class: 'bc-bar' }, [
        h('label', { class: 'sortl' }, ['Sort by ', select]),
        view,
        opts.csvHref
          ? h('a', {
              class: 'btn small',
              href: opts.csvHref,
              'data-testid': 'by-country-csv',
              text: 'Download as CSV',
            })
          : null,
        table.table_notes && table.table_notes.length
          ? h(
              'span',
              { class: 'muted' },
              ['About this table'].concat(marks(table.table_notes, notes)),
            )
          : null,
        hint,
      ]),
      table.caption
        ? h('p', {
            class: 'muted bc-cap',
            'data-testid': 'by-country-caption',
            text: table.caption,
          })
        : null,
      wrap,
      opts.caption ? h('p', { class: 'muted cap', text: opts.caption }) : null,
      notes.length
        ? h(
            'ol',
            { class: 'fnotes', 'data-testid': 'by-country-notes' },
            notes.map(function (n) {
              return h('li', { value: String(n.n), title: n.short }, [
                h('b', { class: 'fn-n', text: n.n + '.' }),
                ' ',
                n.text,
              ]);
            }),
          )
        : null,
    ]);
    var update = function () {
      // the second header row pins just under the first, however tall the column-group headings wrap
      var first = tableEl.querySelector('thead tr');
      if (first && first.offsetHeight)
        tableEl.style.setProperty('--bc-head1', first.offsetHeight + 'px');
      edges(wrap, box, hint);
    };
    box.addEventListener('scroll', update, { passive: true });
    if (window.ResizeObserver) new window.ResizeObserver(update).observe(box);
    update();
    return { compact: compact, box: box, wrap: wrap };
  }

  window.EffByCountry = {
    draw: draw,
    sorted: sorted,
    mult: mult,
    compactOf: compactOf,
    edges: edges,
    COMPACT_ABOVE: COMPACT_ABOVE,
  };
})();
