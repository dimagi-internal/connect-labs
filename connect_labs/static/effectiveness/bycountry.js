/* One row per country: a scenario's programmes, or a group's scenarios, side by side with their footnotes.
 *
 * The table is the server's (`effectiveness.bycountry`): its columns, rows, totals and numbered notes. This only lays
 * it out: a column group per programme (or scenario) with the multiple (green when it clears the bar), the people, the
 * cost a year and the deaths averted; the best column; the country's own notes; the totals and the part that clears
 * the bar; then every note in full. A figure carries only its markers. Market size, the Workspace and a group's page
 * draw it the same way. */
(function () {
  'use strict';
  var U = window.EffUI;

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

  function cellsFor(cell, notes) {
    var h = U.h;
    if (cell == null)
      return [h('td', { class: 'n gap', colspan: 4, text: '—' })];
    if (cell.missing)
      return [
        h(
          'td',
          { class: 'n gap', colspan: 4 },
          ['—'].concat(marks(cell.notes, notes)),
        ),
      ];
    return [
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
      h('td', {
        class: 'n',
        text: U.num(cell.people) + (cell.floor ? '+' : ''),
      }),
      h('td', { class: 'n', text: U.usd(cell.cost) }),
      h('td', { class: 'n', text: U.num(cell.deaths) }),
    ];
  }

  function totalCells(t, part) {
    var h = U.h;
    if (!t) return [h('td', { class: 'n gap', colspan: 4, text: '—' })];
    var s = part ? t.clearing : t;
    return [
      h('td', {
        class: 'n',
        text: part
          ? s.countries + (s.countries === 1 ? ' country' : ' countries')
          : mult(t.multiple),
        title: part ? null : 'all its places together, weighted by spend',
      }),
      h('td', {
        class: 'n',
        text: U.num(s.people) + (!part && t.floor ? '+' : ''),
      }),
      h('td', { class: 'n', text: U.usd(s.cost) }),
      h('td', { class: 'n', text: U.num(s.deaths) }),
    ];
  }

  // Draw `table` into `el`. opts: `countryHref(row)`, `csvHref` (a link to the same table as a CSV), `sort`
  // ('multiple' | 'deaths'), `caption`.
  function draw(el, table, opts) {
    opts = opts || {};
    var h = U.h;
    var how = opts.sort || 'multiple';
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
      draw(el, table, Object.assign({}, opts, { sort: select.value }));
    });
    var head1 = [h('th', { rowspan: 2, text: 'Country' })];
    var head2 = [];
    cols.forEach(function (c) {
      head1.push(
        h(
          'th',
          {
            colspan: 4,
            class: 'grp',
            title: c.scenario_name
              ? c.programme + ' · ' + c.scenario_name
              : c.programme,
          },
          [c.label].concat(marks(c.notes, notes)),
        ),
      );
      head2.push(
        h('th', { class: 'n', text: 'Multiple' }),
        h('th', {
          class: 'n',
          text: c.noun ? 'People (' + c.noun + ')' : 'People',
        }),
        h('th', { class: 'n', text: 'Cost a year' }),
        h('th', { class: 'n', text: 'Deaths averted' }),
      );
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
        tds = tds.concat(cellsFor(r.cells[c.key], notes));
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
      var tds = [h('th', { text: t[0] })];
      cols.forEach(function (c) {
        tds = tds.concat(totalCells((table.totals || {})[c.key], t[1]));
      });
      if (many) tds.push(h('td', {}));
      tds.push(h('td', {}));
      return h('tr', { class: t[1] ? 'clearing' : 'total' }, tds);
    });
    var tableEl = h(
      'table',
      { class: 'bycountry', 'data-testid': 'by-country-table' },
      [
        h('thead', {}, [h('tr', {}, head1), h('tr', {}, head2)]),
        h('tbody', {}, body),
        h('tfoot', {}, foot),
      ],
    );
    U.put(el, [
      h('div', { class: 'bc-bar' }, [
        h('label', { class: 'sortl' }, ['Sort by ', select]),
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
      ]),
      h('div', { class: 'scroll' }, [tableEl]),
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
  }

  window.EffByCountry = { draw: draw, sorted: sorted, mult: mult };
})();
