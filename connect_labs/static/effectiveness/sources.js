/* Inputs and sources (views/about.py): one programme's inputs by group, at a country or the model's typical values,
 * with filters, a search and the Source and history panel. Everything is built with textContent. */
(function () {
  'use strict';
  var U = window.EffUI;
  var P = window.EffInputPanel;
  var h = U.h,
    put = U.put;
  var D = JSON.parse(document.getElementById('sources-data').textContent);
  var M = D.models[D.model];
  var $ = function (id) {
    return document.getElementById(id);
  };
  var byIso = {};
  D.places.forEach(function (p) {
    byIso[p.iso3] = p;
  });
  var place = byIso[D.place] ? D.place : '';
  var filter = 'all';

  function source(i) {
    return (place && (byIso[place].input_sources || {})[i.key]) || null;
  }
  function country() {
    return place ? byIso[place].name : null;
  }
  function value(i) {
    var own = place ? byIso[place].inputs || {} : {};
    return i.key in own ? own[i.key] : i.value;
  }
  var FILTERS = [
    [
      'all',
      'All',
      function () {
        return true;
      },
    ],
    [
      'changed',
      'Changed',
      function (i) {
        return !!P.changedIn(i, country());
      },
    ],
    [
      'country',
      'Country figures',
      function (i) {
        return P.kind(i, source(i)) === 'Country figure';
      },
    ],
    [
      'ours',
      'Our assumptions',
      function (i) {
        return P.kind(i, source(i)) === 'Our assumption';
      },
    ],
    [
      'old',
      'Old surveys',
      function (i) {
        return P.oldSurvey(source(i));
      },
    ],
    [
      'open',
      'Evidence not yet checked',
      function (i) {
        return !!i.evidence && !i.evidence.checked;
      },
    ],
  ];

  function link(model) {
    var q = new URLSearchParams({ model: model });
    if (place) q.set('place', place);
    if (D.model_version) q.set('model_version', D.model_version);
    return '?' + q.toString();
  }

  function row(i) {
    var src = source(i),
      v = value(i);
    return h('tr', {}, [
      h(
        'td',
        {},
        [h('div', { class: 'lbl', text: i.label })].concat(
          P.tags(i, src, country()),
        ),
      ),
      h('td', { class: 'v' }, [
        P.show(i, v),
        v !== i.value
          ? h('span', { text: 'typical: ' + P.show(i, i.value) })
          : null,
      ]),
      h('td', {}, [
        h('span', { class: 'kind', text: P.kind(i, src) + '. ' }),
        P.sourceText(i, src),
      ]),
      h('td', {}, [
        P.link(i, src, function () {
          P.open(
            i,
            v,
            M.label + ', ' + (place ? byIso[place].name : 'typical country'),
            { base: v, src: src },
          );
        }),
      ]),
    ]);
  }

  function draw() {
    put(
      $('filters'),
      FILTERS.map(function (f) {
        var b = h('button', {
          type: 'button',
          'aria-pressed': String(filter === f[0]),
          text: f[1] + ' (' + D.inputs.filter(f[2]).length + ')',
          data: { filter: f[0] },
        });
        b.addEventListener('click', function () {
          filter = f[0];
          draw();
          document.querySelector('[data-filter="' + filter + '"]').focus();
        });
        return b;
      }),
    );
    var keep = FILTERS.filter(function (f) {
      return f[0] === filter;
    })[0][2];
    var find = $('find').value.trim().toLowerCase();
    var list = D.inputs.filter(function (i) {
      return (
        keep(i) &&
        (!find ||
          (i.label + ' ' + P.sourceText(i, source(i)))
            .toLowerCase()
            .indexOf(find) >= 0)
      );
    });
    var rows = [];
    D.blocks.forEach(function (b) {
      var these = list.filter(function (i) {
        return i.group === b.key;
      });
      if (!these.length) return;
      rows.push(
        h('tr', { class: 'grp' }, [
          h('td', { colspan: '4' }, [
            b.title + ' ',
            h('span', { text: b.hint + ' (' + these.length + ')' }),
          ]),
        ]),
      );
      rows = rows.concat(these.map(row));
    });
    if (!rows.length)
      rows.push(
        h('tr', {}, [
          h('td', {
            colspan: '4',
            text: 'Nothing matches. Choose All or clear the search.',
          }),
        ]),
      );
    put($('inputs'), [
      h('thead', {}, [
        h('tr', {}, [
          h('th', { text: 'Input' }),
          h('th', { text: place ? byIso[place].name : 'Typical value' }),
          h('th', { text: 'Where it comes from' }),
          h('th', { text: '' }),
        ]),
      ]),
      h('tbody', {}, rows),
    ]);
  }

  put(
    $('prog'),
    Object.keys(D.models).map(function (k) {
      return h('option', { value: k, text: D.models[k].label });
    }),
  );
  $('prog').value = D.model;
  $('prog').addEventListener('change', function (e) {
    location.search = link(e.target.value);
  });
  put(
    $('place'),
    [h('option', { value: '', text: 'Typical country' })].concat(
      D.places
        .slice()
        .sort(function (a, b) {
          return a.name.localeCompare(b.name);
        })
        .map(function (p) {
          return h('option', { value: p.iso3, text: p.name });
        }),
    ),
  );
  $('place').value = place;
  $('place').addEventListener('change', function (e) {
    place = e.target.value;
    try {
      history.replaceState(null, '', location.pathname + link(D.model));
    } catch (err) {
      /* a sandboxed frame: the link just does not update */
    }
    draw();
  });
  $('find').addEventListener('input', draw);
  put($('about'), [
    'Version ' + String(D.version || '').replace(/^v/i, '') + ' · ',
    h('a', {
      href: U.safeUrl(M.sheet),
      target: '_blank',
      rel: 'noopener',
      text: 'Public Sheet',
    }),
  ]);
  draw();
})();
