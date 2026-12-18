/* Rank countries, What matters most, Compare programs and Deploy funding (views/planning.py). The page named in the
 * data is drawn; every figure is the server's. Everything is built with textContent. */
(function () {
  'use strict';
  var U = window.EffUI;
  var P = window.EffInputPanel;
  var h = U.h,
    put = U.put;
  var D = JSON.parse(document.getElementById('planner-data').textContent);
  var controls = document.getElementById('controls');
  var out = document.getElementById('out');
  var params = new URLSearchParams(location.search);
  var place = /^[A-Z]{3}$/.test(D.place) ? D.place : '';

  // ---- words and numbers
  function x(v) {
    return v == null ? 'n/a' : v.toFixed(1) + 'x';
  }
  function bar(v) {
    return String(+Number(v).toFixed(1)) + 'x';
  }
  function usd(v) {
    return v == null ? 'n/a' : '$' + v.toFixed(2);
  }
  // the most a person may cost and still reach `cut`: rounded down, so the price shown does clear it
  function most(r, cut) {
    return Math.floor(((r.x * r.price) / cut) * 100 + 1e-6) / 100;
  }
  function whole(v) {
    return v == null ? 'n/a' : Math.round(v).toLocaleString();
  }
  function big(v) {
    if (v == null) return 'n/a';
    if (v >= 1e9) return '$' + (v / 1e9).toFixed(2) + 'B';
    return v >= 1e6 ? '$' + (v / 1e6).toFixed(1) + 'M' : '$' + whole(v);
  }
  function byName(a, b) {
    return a.name.localeCompare(b.name);
  }
  function find(list, iso) {
    return list.filter(function (p) {
      return p.iso3 === iso;
    })[0];
  }

  // ---- links and answers
  function query(q) {
    var p = new URLSearchParams();
    Object.keys(q).forEach(function (k) {
      if (q[k] != null && q[k] !== '') p.set(k, q[k]);
    });
    if (D.model_version) p.set('model_version', D.model_version);
    // Rank countries' data source (`results.source_choice`) rides along unless the link sets its own
    var src = (D.source && D.source.params) || {};
    Object.keys(src).forEach(function (k) {
      if (!(k in q)) p.set(k, src[k]);
    });
    // and so does Rank countries' by-region view, with its countries
    if (D.page === 'rank' && D.grain === 'territory') {
      if (!('grain' in q)) p.set('grain', 'territory');
      if (!('iso' in q) && D.iso.length) p.set('iso', D.iso.join(','));
    }
    return '?' + p.toString();
  }
  function remember(q) {
    try {
      history.replaceState(null, '', location.pathname + query(q));
    } catch (e) {
      /* a sandboxed frame: the link just does not update */
    }
  }
  function ask(url, q) {
    return fetch(url + query(q), { credentials: 'same-origin' }).then(
      function (r) {
        return r.json().then(function (j) {
          if (!r.ok) throw new Error(j.error || 'That did not run.');
          return j;
        });
      },
    );
  }

  // ---- pieces of a page
  function card(title, note, kids) {
    return h(
      'div',
      { class: 'card' },
      [
        h('h2', { text: title }),
        note ? h('p', { class: 'note', text: note }) : null,
      ].concat(kids),
    );
  }
  function table(head, rows) {
    return h('div', { class: 'scrollx' }, [
      h('table', {}, [
        h('thead', {}, [h('tr', {}, head)]),
        h('tbody', {}, rows),
      ]),
    ]);
  }
  function th(t, cls) {
    return h('th', { class: cls || null }, [t]);
  }
  function td(t, cls) {
    return h('td', { class: cls || null }, t);
  }
  function small(t) {
    return h('small', { text: t });
  }
  function pct(v, max) {
    return Math.max(0, Math.min(100, (v / max) * 100)).toFixed(2) + '%';
  }
  function cut(v, max) {
    return h('i', { class: 'cut', css: { left: pct(v, max) } });
  }
  function say(t) {
    put(out, [h('div', { class: 'card' }, [h('p', { text: t })])]);
  }
  function button(text, label, onclick) {
    var b = h('button', {
      type: 'button',
      class: 'txt',
      text: text,
      'aria-label': label,
    });
    b.addEventListener('click', onclick);
    return b;
  }
  function result(model, iso, text) {
    return h('a', {
      href: D.results_url + query({ model: model, place: iso }),
      text: text,
    });
  }

  // ---- controls
  function select(label, options, value, onchange) {
    var s = h(
      'select',
      {},
      options.map(function (o) {
        return h('option', { value: o[0], text: o[1] });
      }),
    );
    s.value = value;
    s.addEventListener('change', function () {
      onchange(s.value);
    });
    return h('label', {}, [label, s]);
  }
  // Which published estimates the countries are valued at. Picking one reloads the page under it.
  function sourcePicker() {
    var options = D.source.options.map(function (o) {
      return [o.key, o.label];
    });
    return select('Data source', options, D.source.key, function (key) {
      var o = D.source.options.filter(function (c) {
        return c.key === key;
      })[0];
      // the page's other settings stay (Deploy funding's budget and limits); the picked option's keys replace the
      // current ones, and the default has none, so every source key is cleared first
      var q = {};
      new URLSearchParams(location.search).forEach(function (v, k) {
        q[k] = v;
      });
      D.source.keys.forEach(function (k) {
        q[k] = '';
      });
      if (D.model) q.model = D.model;
      if (place) q.place = place;
      Object.assign(q, o.params);
      location.href = location.pathname + query(q);
    });
  }
  function modelPicker() {
    var options = Object.keys(D.models).map(function (k) {
      return [k, D.models[k].label];
    });
    return select('Programme', options, D.model, function (k) {
      location.href = location.pathname + query({ model: k, place: place });
    });
  }
  function placePicker(list, onchange) {
    var options = list
      .slice()
      .sort(byName)
      .map(function (p) {
        return [p.iso3, p.name];
      });
    return select(
      'Country',
      [['', 'Typical country']].concat(options),
      place,
      function (v) {
        place = v;
        onchange();
      },
    );
  }

  // Countries or regions: Rank countries by region lists every region of the countries picked.
  function grainPicker() {
    return select(
      'Show',
      [
        ['country', 'Countries'],
        ['territory', 'Regions'],
      ],
      D.grain,
      function (g) {
        location.href =
          location.pathname +
          query({ model: D.model, grain: g === 'territory' ? g : '', iso: '' });
      },
    );
  }
  // The countries whose regions are listed: one picked at a time, added to those already there.
  function regionCountries() {
    var names = {};
    D.places.forEach(function (p) {
      names[p.iso3] = p.name;
    });
    var go = function (iso) {
      location.href =
        location.pathname +
        query({ model: D.model, grain: 'territory', iso: iso.join(',') });
    };
    // A checklist of every country, found by typing, ticked in any number and shown in one go (one reload, not one per
    // country). It opens by itself while no country is picked.
    var boxes = D.places
      .slice()
      .sort(byName)
      .map(function (p) {
        var cb = h('input', { type: 'checkbox', value: p.iso3 });
        cb.checked = D.iso.indexOf(p.iso3) >= 0;
        return {
          p: p,
          cb: cb,
          row: h('label', { class: 'item' }, [cb, ' ' + p.name]),
        };
      });
    var count = h('span', { class: 'note', 'aria-live': 'polite' });
    function ticked() {
      return boxes.filter(function (b) {
        return b.cb.checked;
      });
    }
    function recount() {
      count.textContent = ticked().length + ' ticked';
    }
    boxes.forEach(function (b) {
      b.cb.addEventListener('change', recount);
    });
    recount();
    var search = h('input', {
      type: 'search',
      placeholder: 'Find a country',
      'aria-label': 'Find a country',
    });
    function shown() {
      return boxes.filter(function (b) {
        return b.row.style.display !== 'none';
      });
    }
    search.addEventListener('input', function () {
      var q = search.value.trim().toLowerCase();
      boxes.forEach(function (b) {
        b.row.style.display =
          !q || b.p.name.toLowerCase().indexOf(q) >= 0 ? '' : 'none';
      });
    });
    function tickAll(on, list) {
      list.forEach(function (b) {
        b.cb.checked = on;
      });
      recount();
    }
    var show = h('button', {
      type: 'button',
      class: 'btn primary',
      text: 'Show regions',
    });
    show.addEventListener('click', function () {
      go(
        ticked().map(function (b) {
          return b.p.iso3;
        }),
      );
    });
    var picker = h('details', { class: 'eff-picker' }, [
      h('summary', {
        text: D.iso.length
          ? 'Countries: ' + D.iso.length + ' picked (change)'
          : 'Pick countries',
      }),
      h('div', { class: 'panel' }, [
        search,
        h('div', { class: 'tools' }, [
          button('Select all shown', 'Tick every country shown', function () {
            tickAll(true, shown());
          }),
          button('Clear all', 'Untick every country', function () {
            tickAll(false, boxes);
          }),
          count,
        ]),
        h(
          'div',
          { class: 'list' },
          boxes.map(function (b) {
            return b.row;
          }),
        ),
        h('div', { class: 'tools' }, [show]),
      ]),
    ]);
    picker.open = !D.iso.length;
    var chips = D.iso.map(function (iso) {
      return button(
        (names[iso] || iso) + ' ×',
        'Remove ' + (names[iso] || iso),
        function () {
          go(
            D.iso.filter(function (i) {
              return i !== iso;
            }),
          );
        },
      );
    });
    if (chips.length > 1)
      chips.push(
        button('Clear all', 'Remove every country picked', function () {
          go([]);
        }),
      );
    return [picker].concat(chips);
  }

  // ---- Rank countries
  function rank() {
    var byRegion = D.grain === 'territory';
    var ranked = (byRegion ? D.regions : D.places).map(function (p, i) {
      return Object.assign({ rank: i + 1 }, p);
    });
    var sort = { key: 'x', dir: -1 };
    var max = Math.max(ranked.length ? ranked[0].x : 0, D.cutoffs[1]) * 1.05;
    put(
      controls,
      [modelPicker(), sourcePicker(), grainPicker()]
        .concat(byRegion ? regionCountries() : [])
        .concat(D.scenarios_url ? scenarios() : []),
    );
    if (byRegion && !D.iso.length) {
      put(out, [
        card(
          'Pick a country to rank its regions',
          'Every region of the countries picked, best first, with its result on each published source beside it.',
          [],
        ),
      ]);
      return;
    }
    // a region opens Market size at its country's regions; a country, its Results by country page
    function named(p) {
      if (!byRegion) return result(D.model, p.iso3, p.name);
      return h('a', {
        href:
          D.market_url +
          '?' +
          new URLSearchParams(
            Object.assign(
              { models: D.model, grain: 'territory', iso: p.iso3 },
              (D.source && D.source.params) || {},
            ),
          ).toString(),
        text: p.name,
      });
    }
    function care(p) {
      var from = p.input_sources || {};
      var old = Object.keys(from).filter(function (k) {
        return P.oldSurvey(from[k]);
      });
      var none = Object.keys(from).filter(function (k) {
        return from[k].basis === 'median';
      }).length;
      var tag = function (t) {
        return h('span', { class: 'eff-tag warn', text: t });
      };
      return [
        old.length
          ? tag(
              old.length === 1
                ? from[old[0]].year + ' survey'
                : old.length + ' old surveys',
            )
          : null,
        none
          ? tag(
              none + ' typical ' + (none === 1 ? 'value' : 'values') + ' used',
            )
          : null,
      ];
    }
    function sorter(key, text, dir, cls) {
      var b = h('button', { type: 'button', text: text });
      b.addEventListener('click', function () {
        sort = { key: key, dir: sort.key === key ? -sort.dir : dir };
        draw();
      });
      var now =
        sort.key === key ? (sort.dir > 0 ? 'ascending' : 'descending') : null;
      return h('th', { class: cls || null, 'aria-sort': now }, [b]);
    }
    // Each published source in a column of its own (UN, IHME), then the lowest of them, so a place that clears the
    // bar whatever the source is plain to see. The column heads carry each source's data year.
    function figure(p, name) {
      var s = (p.by_source || []).filter(function (f) {
        return f.short === name;
      })[0];
      return s ? s.x : null;
    }
    function year(name) {
      for (var i = 0; i < ranked.length; i++) {
        var s = (ranked[i].by_source || []).filter(function (f) {
          return f.short === name;
        })[0];
        if (s && s.year) return name + ' ' + s.year;
      }
      return name;
    }
    ranked.forEach(function (p) {
      p.un = figure(p, 'UN');
      p.ihme = figure(p, 'IHME');
    });
    var heads = { un: year('UN'), ihme: year('IHME') };
    // The people column: everyone the programme is for in the place (children under 5, births or low-birthweight
    // births), 100% of them, as Market size counts them before any share reached is assumed.
    var counts = D.counts || { noun: 'people', short: '', how: '' };
    var Noun = counts.noun.charAt(0).toUpperCase() + counts.noun.slice(1);
    function people(p) {
      if (p.people == null) return small('n/a');
      if (!p.people_partial) return U.num(p.people);
      return h('span', {
        title:
          'Some of its regions have no count, so this is at least the figure shown',
        text: 'at least ' + U.num(p.people),
      });
    }
    function total(list) {
      return list.reduce(function (s, p) {
        return s + (p.people || 0);
      }, 0);
    }
    function lowest(p) {
      if (p.lowest == null) return small('no published figure');
      return [
        h('b', { text: x(p.lowest) }),
        p.lowest >= D.cutoffs[0]
          ? null
          : h('span', { class: 'eff-tag warn', text: 'below' }),
      ];
    }
    // How each column is made, and which figures come straight from a source: every "x" here is calculated.
    var WORDS = {
      chc: {
        rate: 'under-five diarrhoea death rate',
        mort: 'under-five mortality',
        cover: 'ORS, vitamin A and deworming coverage',
      },
      mbw: {
        rate: 'newborn and infant death rates',
        mort: 'newborn mortality',
        cover: 'exclusive breastfeeding',
      },
      kc: {
        rate: 'newborn death rate',
        mort: 'newborn mortality',
        cover: null,
      },
    };
    function method() {
      var w = WORDS[D.model] || WORDS.chc;
      var item = function (head, text) {
        return h('li', null, [h('b', { text: head + ': ' }), text]);
      };
      var where = byRegion ? 'region' : 'country';
      return h('details', { class: 'eff-how' }, [
        h('summary', { text: 'How these figures are calculated' }),
        h('ul', null, [
          item(
            'Straight from published sources',
            'the ' +
              w.rate +
              ' (UN IGME / CA CODE, or IHME GBD)' +
              (w.cover ? ', ' + w.cover + ' (DHS and MICS surveys)' : '') +
              ' and the number of people (WorldPop). Every figure in the table is calculated from these.',
          ),
          item(
            Noun,
            'all of them in the ' +
              where +
              ' (100%: no share reached is assumed), the base Market size counts. ' +
              counts.how,
          ),
          item(
            'Result',
            'calculated: the ' +
              D.models[D.model].label +
              ' model run on each ' +
              where +
              '’s own inputs, as a multiple of GiveWell’s benchmark (the bar is ' +
              bar(D.cutoffs[0]) +
              '). It uses the data source picked above.',
          ),
          item(
            heads.un,
            byRegion
              ? 'calculated: the same model on the UN’s ' +
                  w.rate +
                  '. The UN publishes it for the whole country only, so Labs moves it to each region by how the region’s ' +
                  w.mort +
                  ' compares with the country’s (UN regional estimates, or a DHS survey brought up to the UN’s current national figure), keeping the regions together equal to the country.'
              : 'calculated: the same model on the UN’s ' +
                  w.rate +
                  ' for the country, as published.',
          ),
          item(
            heads.ihme,
            byRegion
              ? 'calculated: the same model on IHME’s ' +
                  w.rate +
                  '. Nigeria’s states use IHME’s own state figure; elsewhere IHME’s national figure is moved to each region the same way as the UN’s. For use inside Dimagi only.'
              : 'calculated: the same model on IHME’s ' +
                  w.rate +
                  ' for the country, as published. For use inside Dimagi only.',
          ),
          item(
            'Lowest',
            byRegion
              ? 'the lower of the UN and IHME results.'
              : 'the lowest result across every source Labs holds for the country.',
          ),
          item(
            'Cost for ' + bar(D.cutoffs[0]) + ' and ' + bar(D.cutoffs[1]),
            'the most reaching one person for a year could cost and still reach that level: today’s cost a year × the result ÷ the level.',
          ),
          item(
            'Amber tags',
            'an old survey, or a typical value used where the ' +
              where +
              ' has no figure of its own.',
          ),
          item(
            'Map',
            'each ' +
              where +
              ' coloured by the column picked beside the map, in fixed bands around the bar; grey means no figure, or not in this list.',
          ),
        ]),
      ]);
    }
    // ---- The map above the list: each country, or region of the countries picked, coloured by one column in fixed
    // bands around GiveWell's bar, so a colour means the same thing whichever places are shown.
    var close = (D.cutoffs[0] * 4) / 3; // 8x when the bar is 6x: clears it, but not by much
    var BANDS = [
      {
        below: D.cutoffs[0],
        color: '#f19999',
        label: 'below ' + bar(D.cutoffs[0]),
      },
      {
        below: close,
        color: '#ffe599',
        label: bar(D.cutoffs[0]) + ' to ' + bar(close),
      },
      {
        below: D.cutoffs[1],
        color: '#a8d8cf',
        label: bar(close) + ' to ' + bar(D.cutoffs[1]),
      },
      {
        below: Infinity,
        color: '#2a8f82',
        label: bar(D.cutoffs[1]) + ' and above',
      },
    ];
    function band(v) {
      if (v == null || !isFinite(v)) return null;
      for (var i = 0; i < BANDS.length; i++)
        if (v < BANDS[i].below) return BANDS[i].color;
      return null;
    }
    var LENSES = {
      x: {
        label: 'Result',
        value: function (p) {
          return p.x;
        },
      },
      un: {
        label: heads.un,
        value: function (p) {
          return p.un;
        },
      },
      ihme: {
        label: heads.ihme,
        value: function (p) {
          return p.ihme;
        },
      },
      lowest: {
        label: 'Lowest',
        value: function (p) {
          return p.lowest;
        },
      },
    };
    var lens = 'x';
    // a place's key on the outlines: a region's boundary id, a country's ISO code
    var byKey = {};
    ranked.forEach(function (p) {
      byKey[byRegion ? String(p.key) : p.iso3] = p;
    });
    var mapEl = h('div', { class: 'map' });
    var legendEl = h('div', { class: 'legend' });
    var map = null;
    var mapCard = window.EffMap
      ? h('div', { class: 'card' }, [
          h('div', { class: 'head' }, [
            h('h2', { text: 'Map' }),
            h('label', { class: 'note' }, ['Colour by ', lensPicker()]),
          ]),
          mapEl,
          legendEl,
        ])
      : null;
    function lensPicker() {
      var s = h(
        'select',
        { 'aria-label': 'Colour the map by' },
        Object.keys(LENSES).map(function (k) {
          return h('option', { value: k, text: LENSES[k].label });
        }),
      );
      s.addEventListener('change', function () {
        lens = s.value;
        paintMap();
      });
      return s;
    }
    // The outlines on the map, by key, each with its country's ISO code (a region's row may be the country's own).
    var isoOf = {};
    // The row an outline shows: its own, or, by region where Labs holds only the country's figures (Somalia, South
    // Sudan), the country's row, keyed ``country:ISO``; then every region of it carries the country's figure.
    function rowFor(key) {
      var own = byKey[String(key)];
      if (own || !byRegion) return { p: own, national: false };
      var p = byKey['country:' + isoOf[String(key)]];
      return { p: p, national: !!p };
    }
    function tip(key, name) {
      var got = rowFor(key);
      var p = got.p;
      if (!p) return name + ': not in this list';
      var line = function (label, v) {
        return h('div', { text: label + ': ' + (v == null ? 'n/a' : x(v)) });
      };
      return h('div', null, [
        h('b', { text: got.national ? name : p.name }),
        got.national
          ? h('div', {
              class: 'muted',
              text: 'Country figure: Labs has no figures by region here.',
            })
          : null,
        h('div', {
          text:
            Noun +
            (got.national ? ' (whole country)' : '') +
            ': ' +
            (p.people == null
              ? 'n/a'
              : (p.people_partial ? 'at least ' : '') + U.num(p.people)),
        }),
        line('Result', p.x),
        line(heads.un, p.un),
        line(heads.ihme, p.ihme),
        line('Lowest', p.lowest),
      ]);
    }
    function paintMap() {
      if (!map) return;
      var L = LENSES[lens];
      var fills = {};
      Object.keys(isoOf).forEach(function (k) {
        var p = rowFor(k).p;
        var c = p && band(L.value(p));
        if (c) fills[k] = { fill: c };
      });
      map.paint(fills);
      put(
        legendEl,
        BANDS.map(function (b) {
          return h('span', { class: 'lg' }, [
            h('i', { css: { background: b.color } }),
            b.label,
          ]);
        }).concat([
          h('span', { class: 'lg' }, [
            h('i', { css: { background: window.EffMap.NONE } }),
            'no figure, or not in this list',
          ]),
        ]),
      );
    }
    // The map is made once, when its box is first on the page; a redraw (a column sorted) puts the same box back.
    function showMap() {
      if (!mapCard) return;
      if (map) return map.resize();
      map = window.EffMap.create(mapEl, { tooltip: tip });
      if (map.available) loadOutlines();
    }
    function loadOutlines() {
      put(legendEl, [h('span', { class: 'muted', text: 'Loading the map…' })]);
      fetch(D.shapes_url + (byRegion ? '?grain=territory' : ''), {
        credentials: 'same-origin',
      })
        .then(function (r) {
          if (!r.ok) throw new Error('HTTP ' + r.status);
          return r.json();
        })
        .then(function (g) {
          // by region, only the regions of the countries picked, and the map zoomed to them
          var features = (g.features || []).filter(function (f) {
            return !byRegion || D.iso.indexOf(f.properties.iso) >= 0;
          });
          isoOf = {};
          features.forEach(function (f) {
            isoOf[String(f.properties.key)] = f.properties.iso;
          });
          map.load({ type: 'FeatureCollection', features: features });
          paintMap();
          if (byRegion) map.fit(Object.keys(isoOf));
        })
        .catch(function () {
          // the list below still works; the map can be asked for again
          put(legendEl, [
            h('span', {
              class: 'muted',
              text: 'The map’s outlines did not load. The list below has every figure. ',
            }),
            button('Try again', 'Load the map again', loadOutlines),
          ]);
        });
    }
    // The list as a spreadsheet, with the data source and the IHME rule above it, so a copy never travels without them.
    function download() {
      var cell = function (v) {
        var t = v == null ? '' : String(v);
        return /[",\n]/.test(t) ? '"' + t.replace(/"/g, '""') + '"' : t;
      };
      var fixed = function (v) {
        return v == null ? '' : v.toFixed(1);
      };
      var lines = [
        [
          D.models[D.model].label +
            ', ' +
            (byRegion ? 'by region' : 'by country') +
            '. Connect Labs, ' +
            new Date().toISOString().slice(0, 10) +
            '.',
        ],
        ['Result uses: ' + D.source.label + '.'],
        [
          'Multiples of GiveWell’s benchmark; the bar is ' +
            bar(D.cutoffs[0]) +
            '. IHME figures are for use inside Dimagi only: never quote them outside.',
        ],
        [
          'Every result is calculated: the model run on each ' +
            (byRegion
              ? 'region. The UN and IHME death rates are national (except Nigeria’s states on IHME) and moved to each region by its child mortality.'
              : 'country, on each source’s published national figures.'),
        ],
        [
          Noun +
            ': all of them (100%), no share reached assumed. ' +
            counts.how,
        ],
        [],
        [
          'Rank',
          byRegion ? 'Region' : 'Country',
          Noun + ' (all, 100%)',
          'Result',
          heads.un,
          heads.ihme,
          'Lowest',
          'Clears ' + bar(D.cutoffs[0]) + ' on every source',
          'Cost for ' + bar(D.cutoffs[0]),
          'Cost for ' + bar(D.cutoffs[1]),
        ],
      ].concat(
        ranked.map(function (p) {
          return [
            p.rank,
            p.name,
            p.people == null
              ? ''
              : (p.people_partial ? 'at least ' : '') + Math.round(p.people),
            fixed(p.x),
            fixed(p.un),
            fixed(p.ihme),
            fixed(p.lowest),
            p.lowest != null && p.lowest >= D.cutoffs[0] ? 'Yes' : 'No',
            most(p, D.cutoffs[0]).toFixed(2),
            most(p, D.cutoffs[1]).toFixed(2),
          ];
        }),
      );
      var csv = lines
        .map(function (l) {
          return l.map(cell).join(',');
        })
        .join('\n');
      var a = h('a', {
        href: URL.createObjectURL(
          new Blob(['﻿' + csv], { type: 'text/csv;charset=utf-8' }),
        ),
        download:
          'rank-' + D.model + (byRegion ? '-regions' : '-countries') + '.csv',
      });
      document.body.appendChild(a);
      a.click();
      a.remove();
    }
    function row(p) {
      var track = h('div', { class: 'track', 'aria-hidden': 'true' }, [
        h('i', {
          class: p.x >= D.cutoffs[0] ? null : 'below',
          css: { left: '0', width: pct(p.x, max) },
        }),
        cut(D.cutoffs[0], max),
        cut(D.cutoffs[1], max),
      ]);
      return h('tr', { class: !byRegion && p.iso3 === place ? 'sel' : null }, [
        td(String(p.rank), 'n'),
        td([named(p), ' '].concat(care(p))),
        td(people(p), 'n'),
        td(track, 'bar'),
        td(h('b', { text: x(p.x) }), 'n'),
        td(p.un == null ? small('n/a') : x(p.un), 'n'),
        td(p.ihme == null ? small('n/a') : x(p.ihme), 'n'),
        td(lowest(p), 'n'),
        td(usd(most(p, D.cutoffs[0])), 'n wide'),
        td(usd(most(p, D.cutoffs[1])), 'n wide'),
      ]);
    }
    // a country with no figure for the sorted column goes last whichever way it is sorted
    function num(v) {
      return v == null ? 1e9 * sort.dir : v;
    }
    function draw() {
      var rows = ranked.slice().sort(function (a, b) {
        return (
          sort.dir *
          (sort.key === 'name'
            ? byName(a, b)
            : num(a[sort.key]) - num(b[sort.key]))
        );
      });
      var clear = D.cutoffs.map(function (c) {
        return ranked.filter(function (p) {
          return p.x >= c;
        }).length;
      });
      var always = ranked.filter(function (p) {
        return p.lowest != null && p.lowest >= D.cutoffs[0];
      }).length;
      var title =
        clear[0] +
        ' of ' +
        ranked.length +
        (byRegion ? ' regions clear ' : ' countries clear ') +
        bar(D.cutoffs[0]) +
        ', and ' +
        clear[1] +
        ' clear ' +
        bar(D.cutoffs[1]) +
        '. ' +
        always +
        ' clear ' +
        bar(D.cutoffs[0]) +
        ' under every source';
      var note =
        'At ' +
        usd(D.typical.price_per_person) +
        ' per ' +
        D.models[D.model].unit +
        '. "Cost for" is the most ' +
        (byRegion
          ? 'each region could cost per person and still reach that level. The UN and IHME columns are the region on each published estimate, with its data year; "Lowest" is the lower. A region opens Market size at its country’s regions.'
          : 'each country could cost per person and still reach that level. The UN and IHME columns are the country on each published estimate, with its data year; "Lowest" is the lowest Labs holds, and n/a means Labs holds no figure from that source. Amber marks older data, or a typical value where the country has no figure of its own.');
      // the whole market (TAM): 100% of the people, in every place listed and in those that clear the bar
      var where = byRegion ? 'regions' : 'countries';
      var clearing = ranked.filter(function (p) {
        return p.x >= D.cutoffs[0];
      });
      var safe = ranked.filter(function (p) {
        return p.lowest != null && p.lowest >= D.cutoffs[0];
      });
      var floors = ranked.some(function (p) {
        return p.people_partial || p.people == null;
      });
      var sizes = h('p', { class: 'eff-sources' }, [
        h('b', {
          text:
            'Total market (TAM, all ' +
            counts.noun +
            ', 100%): ' +
            U.num(total(ranked)) +
            ' in these ' +
            ranked.length +
            ' ' +
            where +
            '. ',
        }),
        U.num(total(clearing)) +
          ' in the ' +
          clearing.length +
          ' that clear ' +
          bar(D.cutoffs[0]) +
          '; ' +
          U.num(total(safe)) +
          ' in the ' +
          safe.length +
          ' that clear it on every source. ' +
          (floors
            ? 'Some counts are missing or partial, so these are at least. '
            : '') +
          (counts.short ? 'Counts: ' + counts.short + '.' : ''),
      ]);
      var head = [
        th('Rank', 'n'),
        sorter('name', byRegion ? 'Region' : 'Country', 1),
        sorter('people', Noun, -1, 'n'),
        th('', 'bar'),
        sorter('x', 'Result', -1, 'n'),
        sorter('un', heads.un, -1, 'n'),
        sorter('ihme', heads.ihme, -1, 'n'),
        sorter('lowest', 'Lowest', -1, 'n'),
        th('Cost for ' + bar(D.cutoffs[0]), 'n wide'),
        th('Cost for ' + bar(D.cutoffs[1]), 'n wide'),
      ];
      put(out, [
        mapCard,
        card(title, note, [
          sizes,
          h('p', { class: 'eff-sources' }, [
            h('b', { text: 'Result uses: ' + D.source.label + '. ' }),
            h('span', {
              class: 'eff-inside',
              text: 'IHME figures are for use inside Dimagi only.',
            }),
          ]),
          method(),
          h('div', { class: 'pick' }, [
            button(
              'Download (CSV)',
              'Download this list as a spreadsheet',
              download,
            ),
          ]),
          table(head, rows.map(row)),
        ]),
      ]);
      showMap();
    }
    draw();
  }

  // ---- Saved scenarios on Rank countries: the same ones Market size keeps. Rank draws a scenario's programme, data
  // source, Countries or Regions and countries; every other setting the scenario holds (delivery confidence, funging,
  // the dials, typed inputs, trust, its other programmes) rides along in the link when it is opened here and is saved
  // back with it, so opening and saving a scenario on Rank never drops what Market size set.
  // Link keys Rank itself sets, or that only say how this page was opened: not carried as scenario settings.
  var OWN_KEYS = ['model', 'models', 'grain', 'iso', 'place', 'model_version'];
  function scenarios() {
    var said = h('span', { class: 'note', 'aria-live': 'polite' });
    function send(method, body) {
      return fetch(D.scenarios_url, {
        method: method,
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': D.csrf },
        body: body ? JSON.stringify(body) : undefined,
      }).then(function (r) {
        return r.json().then(function (j) {
          if (!r.ok) throw new Error(j.error || 'That did not save.');
          return j;
        });
      });
    }
    // The scenario's own settings this page was opened with (``open`` below), read once as the page is drawn (the
    // page rewrites its own link as it is used), kept as they were.
    var opened = new URLSearchParams(location.search),
      kept = {};
    opened.forEach(function (v, k) {
      if (OWN_KEYS.indexOf(k) < 0 && D.source.keys.indexOf(k) < 0) kept[k] = v;
    });
    function carried() {
      return Object.assign({}, kept);
    }
    function params() {
      var was = opened.get('models') || '';
      // a scenario of several programmes keeps them all when Rank shows its first
      var q = Object.assign(carried(), {
        models: was.split(',')[0] === D.model ? was : D.model,
      });
      if (D.grain === 'territory') q.grain = 'territory';
      if (D.iso.length) q.iso = D.iso.join(',');
      return Object.assign(q, (D.source && D.source.params) || {});
    }
    function save() {
      var name = window.prompt('Save this ranking as a scenario. Name:');
      if (!name) return;
      send('POST', { name: name, params: params() })
        .then(function () {
          said.textContent =
            'Saved as "' +
            name +
            '".' +
            (Object.keys(carried()).length
              ? ' Its other settings were kept; this page shows the programme, data source and countries.'
              : '');
        })
        .catch(function (e) {
          said.textContent = e.message;
        });
    }
    // A saved scenario opens here at its first programme, its data source, its grain and its countries, with every
    // other setting it holds carried in the link (``carried``), so saving it again keeps them.
    function open(s) {
      var p = s.params || {};
      var q = {};
      Object.keys(p).forEach(function (k) {
        if (OWN_KEYS.indexOf(k) < 0) q[k] = p[k] == null ? '' : String(p[k]);
      });
      Object.assign(q, {
        model: String(p.models || D.model).split(',')[0],
        models: p.models ? String(p.models) : '',
        grain: p.grain === 'territory' ? 'territory' : '',
        iso: p.iso || '',
      });
      D.source.keys.forEach(function (k) {
        q[k] = p[k] || '';
      });
      var u = new URLSearchParams();
      Object.keys(q).forEach(function (k) {
        if (q[k]) u.set(k, q[k]);
      });
      if (D.model_version) u.set('model_version', D.model_version);
      location.href = location.pathname + '?' + u.toString();
    }
    var picker = h('select', {}, [
      h('option', { value: '', text: 'Open a saved scenario' }),
    ]);
    var list = [];
    send('GET')
      .then(function (j) {
        list = (j.mine || []).concat(j.shared || []);
        list.forEach(function (s, i) {
          picker.appendChild(h('option', { value: String(i), text: s.name }));
        });
      })
      .catch(function () {
        picker.disabled = true;
      });
    picker.addEventListener('change', function () {
      if (picker.value !== '') open(list[Number(picker.value)]);
    });
    return [
      button('Save as scenario', 'Save this ranking as a scenario', save),
      h('label', {}, ['Saved', picker]),
      said,
    ];
  }

  // ---- What matters most
  function matters() {
    var byKey = {};
    D.inputs.forEach(function (i) {
      byKey[i.key] = i;
    });
    var seq = 0;
    put(controls, [modelPicker(), sourcePicker(), placePicker(D.places, load)]);
    function load() {
      var at = find(D.places, place),
        mine = ++seq;
      if (!at) place = '';
      remember({ model: D.model, place: place });
      var q = { model: D.model };
      Object.keys((at || {}).inputs || {}).forEach(function (k) {
        q['i_' + k] = at.inputs[k];
      });
      ask(D.run_url, q)
        .then(function (j) {
          if (mine === seq) draw(j.sensitivity, at);
        })
        .catch(function (e) {
          if (mine === seq) say(e.message);
        });
    }
    function draw(s, at) {
      // a country's own figures are not moved: their low and high cases are other countries' figures
      var own = (at && at.inputs) || {};
      var rows = s.rows
        .filter(function (r) {
          return r.swing > 0.005 && byKey[r.key] && !(r.key in own);
        })
        .sort(function (a, b) {
          return b.swing - a.swing;
        });
      var clears = s.base >= D.bar;
      var max = Math.max(D.bar, s.base);
      rows.forEach(function (r) {
        max = Math.max(max, r.multiple_at_low, r.multiple_at_high);
      });
      max *= 1.05;
      var crossing = rows.filter(function (r) {
        return (
          r.multiple_at_low >= D.bar !== clears ||
          r.multiple_at_high >= D.bar !== clears
        );
      }).length;
      var name = at ? at.name : 'Typical country';
      function seg(v, cls) {
        return h('i', {
          class: cls,
          css: {
            left: pct(Math.min(v, s.base), max),
            width: pct(Math.abs(v - s.base), max),
          },
        });
      }
      function row(r) {
        var i = byKey[r.key],
          src = at && (at.input_sources || {})[r.key];
        var now =
          at && at.inputs && r.key in at.inputs ? at.inputs[r.key] : i.value;
        var lo = Math.min(r.multiple_at_low, r.multiple_at_high),
          hi = Math.max(r.multiple_at_low, r.multiple_at_high);
        var track = h('div', { class: 'track', 'aria-hidden': 'true' }, [
          seg(r.multiple_at_low, 'low'),
          seg(r.multiple_at_high, null),
          cut(D.bar, max),
        ]);
        return h('tr', {}, [
          td(i.label),
          td(P.show(i, r.low), 'n wide'),
          td(track, 'bar'),
          td(P.show(i, r.high), 'n wide'),
          td(x(lo) + ' to ' + x(hi), 'n'),
          td(
            P.link(i, src, function () {
              P.open(i, now, D.models[D.model].label + ', ' + name, {
                base: now,
                src: src,
              });
            }),
            'wide',
          ),
        ]);
      }
      var note = crossing
        ? crossing +
          (crossing === 1 ? ' input' : ' inputs') +
          ' could move this answer across the ' +
          bar(D.bar) +
          ' bar alone.'
        : 'No single input moves this answer across the ' +
          bar(D.bar) +
          ' bar.';
      if (at)
        note +=
          ' ' +
          name +
          "'s own figures are not moved here, because their low and high cases describe other countries.";
      function key(color, text) {
        return h('span', {}, [h('i', { css: { background: color } }), text]);
      }
      put(out, [
        card(D.models[D.model].label + ', ' + name + ': ' + x(s.base), note, [
          at ? U.sourceLine(at, D.bar) : null,
          h('div', { class: 'key' }, [
            key('#8a7bd1', 'Low case'),
            key('#2a78d6', 'High case'),
            key('#1f2433', 'Black line: the ' + bar(D.bar) + ' bar'),
          ]),
          table(
            [
              th('Input'),
              th('Low', 'n wide'),
              th('', 'bar'),
              th('High', 'n wide'),
              th('Result', 'n'),
              th('', 'wide'),
            ],
            rows.map(row),
          ),
        ]),
      ]);
    }
    load();
  }

  // ---- Compare programs
  function compare() {
    var ids = Object.keys(D.models),
      all = {},
      seq = 0;
    ids.forEach(function (m) {
      D.by_model[m].forEach(function (p) {
        all[p.iso3] = p;
      });
    });
    if (!all[place]) place = '';
    put(controls, [
      sourcePicker(),
      placePicker(
        Object.keys(all).map(function (k) {
          return all[k];
        }),
        load,
      ),
    ]);
    function figures(m) {
      if (place) return find(D.by_model[m], place);
      var t = D.typical[m];
      return {
        x: t.multiple,
        price: t.price_per_person,
        deaths_per_100k: t.deaths_per_100k,
      };
    }
    function load() {
      var mine = ++seq;
      remember({ place: place });
      draw(null, 'Loading');
      if (!place) return;
      ask(D.market_api, { models: ids.join(','), indicator: 'all', iso: place })
        .then(function (j) {
          if (mine !== seq) return;
          var got = {};
          j.models.forEach(function (m) {
            got[m.model] = Object.assign({ noun: m.noun }, find(m.rows, place));
          });
          draw(got, 'n/a');
        })
        .catch(function () {
          if (mine === seq) draw(null, 'Not available');
        });
    }
    function draw(people, waiting) {
      function row(label, f) {
        return h(
          'tr',
          {},
          [td(label)].concat(
            ids.map(function (m) {
              var v = figures(m);
              return td(v ? f(v, m) : 'n/a', 'n');
            }),
          ),
        );
      }
      function count(label, f) {
        return row(label, function (v, m) {
          var r = people && people[m];
          return r && r.units != null ? f(r) : waiting;
        });
      }
      var rows = [
        row("Result, as a multiple of GiveWell's benchmark", function (v) {
          return [
            h('b', { text: x(v.x) }),
            small(v.x >= D.bar ? 'Clears the bar' : 'Below the bar'),
          ];
        }),
        row('On each data source', function (v) {
          var f = U.sourceFacts(v, D.bar);
          return f
            ? [
                h('b', { text: 'Lowest ' + x(f.lowest) }),
                small(f.text),
                f.warn
                  ? h('span', {
                      class: 'eff-tag warn',
                      title: f.warn,
                      text: 'check',
                    })
                  : null,
              ]
            : small(place ? 'no published figure' : 'pick a country');
        }),
        row('Price per person', function (v, m) {
          return [usd(v.price), small('per ' + D.models[m].unit)];
        }),
        row('Most we could pay and still clear ' + bar(D.bar), function (v) {
          return usd(most(v, D.bar));
        }),
        row('Cost per death averted', function (v) {
          return v.deaths_per_100k
            ? '$' + whole((v.price * 1e5) / v.deaths_per_100k)
            : 'n/a';
        }),
      ];
      if (place)
        rows = rows.concat([
          count('People who could be reached, as on Market size', function (r) {
            return [whole(r.units), small(r.noun)];
          }),
          count('Cost a year to reach them all', function (r) {
            return big(r.market_usd);
          }),
          count('Deaths averted a year', function (r) {
            return whole(r.deaths_averted);
          }),
        ]);
      var head = [th('')].concat(
        ids.map(function (m) {
          return h('th', { class: 'n', css: { whiteSpace: 'normal' } }, [
            result(m, place, D.models[m].label),
          ]);
        }),
      );
      var note = place
        ? 'Some deaths averted may be counted under more than one programme, so do not add them up. IHME figures are for use inside Dimagi only.'
        : 'Pick a country to add people, yearly cost and deaths averted.';
      put(out, [
        card(place ? all[place].name : 'Typical country', note, [
          table(head, rows),
        ]),
      ]);
    }
    load();
  }

  // ---- Deploy funding
  function funding() {
    var ids = Object.keys(D.models),
      seq = 0,
      names = {};
    function list(k) {
      return (params.get(k) || '').split(',').filter(Boolean);
    }
    function num(k, zero) {
      var v = parseFloat(params.get(k));
      return isNaN(v) || v < 0 || (v === 0 && !zero) ? D.defaults[k] : v;
    }
    var S = {
      budget: num('budget'),
      share: num('share'),
      floor: num('floor', true),
      min_country: num('min_country', true),
      max_countries: num('max_countries'),
      models: list('models').filter(function (m) {
        return D.models[m];
      }),
      exclude: list('exclude'),
    };
    if (!S.models.length) S.models = ids.slice();
    function box(label, key, scale) {
      var zero = key === 'floor' || key === 'min_country';
      function shown() {
        return S[key] == null ? '' : String(S[key] / scale);
      }
      var i = h('input', {
        class: 'num',
        type: 'text',
        inputmode: 'decimal',
        placeholder: key === 'max_countries' ? 'Any' : null,
        data: { key: key },
      });
      i.value = shown();
      i.addEventListener('change', function () {
        var v = parseFloat(i.value.replace(/[$,%x\s]/g, '')) * scale;
        if (isNaN(v) || v < 0 || (v === 0 && !zero)) v = D.defaults[key];
        if (key === 'max_countries' && v) v = Math.max(1, Math.round(v));
        if (key === 'share') v = Math.min(v, 100);
        S[key] = v;
        i.value = shown();
        load();
      });
      return h('label', {}, [label, i]);
    }
    function tick(m) {
      var c = h('input', {
        type: 'checkbox',
        checked: S.models.indexOf(m) >= 0,
      });
      c.addEventListener('change', function () {
        var next = ids.filter(function (k) {
          return k === m ? c.checked : S.models.indexOf(k) >= 0;
        });
        if (!next.length) {
          c.checked = true;
          return;
        }
        S.models = next;
        load();
      });
      return h('label', {}, [c, D.models[m].label]);
    }
    put(controls, [
      sourcePicker(),
      box('Budget a year, $ million', 'budget', 1e6),
      h('fieldset', { 'aria-label': 'Programmes' }, ids.map(tick)),
      box('Most people reached in a country, %', 'share', 1),
      box('Lowest result, x', 'floor', 1),
      box('Smallest amount for a country, $ million', 'min_country', 1e6),
      box('Most countries', 'max_countries', 1),
    ]);
    function load() {
      var mine = ++seq;
      var q = Object.assign({}, S, {
        models: S.models.join(','),
        exclude: S.exclude.join(','),
      });
      remember(q);
      say('Loading the plan.');
      ask(D.api, q)
        .then(function (j) {
          if (mine === seq) draw(j);
        })
        .catch(function () {
          if (mine === seq) say('The plan could not be loaded. Try again.');
        });
    }
    function leaveOut(iso, out_) {
      S.exclude = S.exclude.filter(function (k) {
        return k !== iso;
      });
      if (out_) S.exclude.push(iso);
      load();
    }
    function line(l, nouns, spread) {
      var f = U.sourceFacts((spread[l.model] || {})[l.iso3], D.bar);
      return h('tr', {}, [
        td(result(l.model, l.iso3, l.country)),
        td([D.models[l.model].label, l.full ? null : small('Partly funded')]),
        td(
          [
            x(l.multiple),
            f ? small(f.text) : null,
            f && f.warn
              ? h('span', {
                  class: 'eff-tag warn',
                  title: f.warn,
                  text: 'check',
                })
              : null,
          ],
          'n',
        ),
        td(big(l.cost), 'n'),
        td([whole(l.reached), small(nouns[l.model])], 'n wide'),
        td(whole(l.deaths_averted), 'n'),
        td(
          button('Leave out', 'Leave out ' + l.country, function () {
            leaveOut(l.iso3, true);
          }),
          'wide',
        ),
      ]);
    }
    function step(s) {
      var note = s.most
        ? 'The most within these limits'
        : s.mine
          ? 'This plan'
          : '';
      return h('tr', { class: s.mine ? 'sel' : null }, [
        td([big(s.budget), note ? small(note) : null]),
        td(whole(s.totals.deaths_averted), 'n'),
        td(
          s.totals.cost_per_death == null
            ? 'n/a'
            : '$' + whole(s.totals.cost_per_death),
          'n',
        ),
        td(String(s.totals.countries), 'n'),
      ]);
    }
    function tile(value, label) {
      return h('div', {}, [h('b', { text: value }), label]);
    }
    function draw(p) {
      var t = p.totals;
      p.lines.forEach(function (l) {
        names[l.iso3] = l.country;
      });
      var back = S.exclude.length
        ? h(
            'p',
            { class: 'note' },
            ['Left out by you. '].concat(
              S.exclude.map(function (iso) {
                var b = button(
                  'Put back ' + (names[iso] || iso),
                  null,
                  function () {
                    leaveOut(iso, false);
                  },
                );
                b.style.marginRight = '12px';
                return b;
              }),
            ),
          )
        : null;
      if (!p.lines.length) {
        put(out, [
          card(
            'Nothing is funded within these limits',
            'Lower the lowest result or the smallest amount for a country.',
            [back],
          ),
        ]);
        return;
      }
      put(out, [
        h('div', { class: 'tiles' }, [
          tile(whole(t.deaths_averted), 'Deaths averted a year'),
          tile('$' + whole(t.cost_per_death), 'Cost per death averted'),
          tile(x(t.multiple), 'Average result'),
          tile(String(t.countries), 'Countries'),
          tile(
            big(t.cost),
            p.unspent > 1
              ? 'Spent a year. ' + big(p.unspent) + ' does not fit these limits'
              : 'Spent a year',
          ),
        ]),
        card(
          'Where the funding goes',
          'Best result first. Each line is funded up to ' +
            +S.share.toFixed(1) +
            '% of its people, then the next starts.',
          [
            back,
            table(
              [
                th('Country'),
                th('Programme'),
                th('Result', 'n'),
                th('Funding a year', 'n'),
                th('People', 'n wide'),
                th('Deaths averted', 'n'),
                th('', 'wide'),
              ],
              p.lines.map(function (l) {
                return line(l, p.nouns, p.by_source || {});
              }),
            ),
          ],
        ),
        card('At other budgets', 'With the same limits.', [
          table(
            [
              th('Funding a year'),
              th('Deaths averted', 'n'),
              th('Cost per death averted', 'n'),
              th('Countries', 'n'),
            ],
            p.steps.map(step),
          ),
        ]),
        card('About these estimates', '', [
          h('p', {
            class: 'note',
            text:
              'Results use: ' +
              D.source.label +
              '. Each line shows its result on every data source; IHME figures are for use inside Dimagi only.',
          }),
          h('p', {
            class: 'note',
            text: 'Where a country has more than one programme, some deaths averted may be counted under both.',
          }),
          h('p', {
            class: 'note',
            text: 'The cost per person stays the same however many people are reached. In practice it usually rises, so larger budgets probably look better than they are.',
          }),
        ]),
      ]);
    }
    load();
  }

  ({ rank: rank, matters: matters, compare: compare, funding: funding })[
    D.page
  ]();
})();
