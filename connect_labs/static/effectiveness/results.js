/* Results by country (views/results.py): one programme in one place, the answer first, then what it rests on.
 *
 * A place is the model's typical inputs (''), one of its own cases ('s<n>') or a country (its ISO3). The page
 * runs the model through the same endpoint as CEA models, at the place's inputs with the person's own changes on
 * top, and always says what the published figure for that place is. Everything is built with textContent. */
(function () {
  'use strict';
  var U = window.EffUI;
  var h = U.h,
    put = U.put,
    fmt = U.fmt;
  var P = window.EffInputPanel;
  // one decimal at every size here (14.3x, not 14x): this page is read for a single country's figure
  function mult(v) {
    return v == null ? 'n/a' : v.toFixed(1);
  }
  var D = JSON.parse(document.getElementById('results-data').textContent);
  var M = D.models[D.model];
  var $ = function (id) {
    return document.getElementById(id);
  };
  var byKey = {};
  D.inputs.forEach(function (i) {
    byKey[i.key] = i;
  });
  var byIso = {};
  D.places.forEach(function (p) {
    byIso[p.iso3] = p;
  });

  // ---- state: the place, and the person's own changes (read from the link, so a link can be shared)
  var params = new URLSearchParams(location.search);
  var place = params.get('place') || D.place || '';
  if (place && !byIso[place] && !/^s\d+$/.test(place)) place = '';
  if (/^s\d+$/.test(place) && !D.scenarios[+place.slice(1)]) place = '';
  var mine = {};
  params.forEach(function (v, k) {
    if (k.indexOf('i_') === 0 && byKey[k.slice(2)] && v !== '' && !isNaN(+v))
      mine[k.slice(2)] = +v;
  });
  var published = null; // the published run at the place: {headline, chain}
  var current = null; // the run with the person's changes

  function placeInputs() {
    if (!place) return {};
    if (place.charAt(0) === 's') return D.scenarios[+place.slice(1)].sets || {};
    return (byIso[place] || {}).inputs || {};
  }
  function placeName() {
    if (!place) return 'Typical country';
    if (place.charAt(0) === 's') return D.scenarios[+place.slice(1)].name;
    return byIso[place].name;
  }
  function baseValue(k) {
    var p = placeInputs();
    return k in p ? p[k] : byKey[k].value;
  }
  function valueOf(k) {
    return k in mine ? mine[k] : baseValue(k);
  }
  function changed() {
    return Object.keys(mine).length > 0;
  }

  // ---- pickers
  // the data source the link picks (`results.source_choice`) rides along on every link the page writes
  function withSource(q, params) {
    var p = params || D.source.params;
    Object.keys(p).forEach(function (k) {
      q.set(k, p[k]);
    });
    return q;
  }
  function pageLink(model, params) {
    var q = withSource(
      withVersion(new URLSearchParams({ model: model })),
      params,
    );
    if (place && place.charAt(0) !== 's') q.set('place', place);
    return '?' + q.toString();
  }
  put(
    $('progs'),
    Object.keys(D.models).map(function (k) {
      return h('a', { class: k === D.model ? 'on' : null, href: pageLink(k) }, [
        D.models[k].label,
      ]);
    }),
  );
  put(
    $('source'),
    D.source.options.map(function (o) {
      return h('option', {
        value: o.key,
        text: o.label,
        selected: o.key === D.source.key ? true : null,
      });
    }),
  );
  $('source').addEventListener('change', function (e) {
    var o = D.source.options.filter(function (c) {
      return c.key === e.target.value;
    })[0];
    if (o) location.href = location.pathname + pageLink(D.model, o.params);
  });
  var opts = [
    h('option', {
      value: '',
      text: "Typical country (the model's own inputs)",
    }),
  ];
  var countries = D.places.slice().sort(function (a, b) {
    return a.name.localeCompare(b.name);
  });
  if (countries.length)
    opts.push(
      h(
        'optgroup',
        { label: 'Countries (' + countries.length + ')' },
        countries.map(function (p) {
          return h('option', { value: p.iso3, text: p.name });
        }),
      ),
    );
  if (D.scenarios.length)
    opts.push(
      h(
        'optgroup',
        { label: "The model's own cases" },
        D.scenarios.map(function (s, n) {
          return h('option', { value: 's' + n, text: s.name });
        }),
      ),
    );
  put($('place'), opts);
  $('place').value = place;
  $('place').addEventListener('change', function (e) {
    place = e.target.value;
    mine = {};
    load();
  });

  // ---- numbers in the boxes: a share is typed as a percentage
  function isPct(i) {
    return String(i.format || '').indexOf('%') >= 0;
  }
  function boxText(i, v) {
    if (v == null || isNaN(v)) return '';
    if (isPct(i))
      return String(+(v * 100).toFixed(Math.max(U.dec(i.format), 1)));
    return String(+Number(v).toPrecision(6));
  }
  function unitText(i) {
    if (isPct(i)) return '%';
    return ['share', 'switch', 'count'].indexOf(i.unit) < 0 ? i.unit || '' : '';
  }

  // ---- running the model
  // a draft model version, when the page was opened on one, rides along on every link and run
  function withVersion(q) {
    if (D.model_version) q.set('model_version', D.model_version);
    return q;
  }
  function query(over) {
    var q = withVersion(new URLSearchParams({ model: D.model }));
    Object.keys(over).forEach(function (k) {
      q.set('i_' + k, over[k]);
    });
    return q;
  }
  function runAt(over) {
    return fetch(D.run_url + '?' + query(over).toString(), {
      credentials: 'same-origin',
    }).then(function (r) {
      return r.json().then(function (j) {
        if (!r.ok) throw new Error(j.error || 'That did not run.');
        j.run.sensitivity = j.sensitivity;
        return j.run;
      });
    });
  }
  function writeUrl() {
    var q = withSource(withVersion(new URLSearchParams({ model: D.model })));
    if (place) q.set('place', place);
    Object.keys(mine).forEach(function (k) {
      q.set('i_' + k, mine[k]);
    });
    try {
      history.replaceState(null, '', location.pathname + '?' + q.toString());
    } catch (e) {
      /* a sandboxed frame: the link just does not update */
    }
  }
  var seq = 0;
  var timer = null;
  function showError(err) {
    put($('where'), [
      h('span', { css: { color: '#b91c1c' }, text: err.message }),
    ]);
  }
  function load() {
    clearTimeout(timer);
    var mineSeq = ++seq;
    var base = placeInputs();
    var pub = place
      ? runAt(base)
      : Promise.resolve(
          Object.assign({ sensitivity: D.sensitivity }, D.published),
        );
    pub
      .then(function (p) {
        if (mineSeq !== seq) return;
        published = p;
        return changed() ? runAt(Object.assign({}, base, mine)) : p;
      })
      .then(function (c) {
        if (mineSeq !== seq || !c) return;
        current = c;
        draw();
      })
      .catch(function (err) {
        if (mineSeq === seq) showError(err);
      });
    writeUrl();
  }
  function rerun() {
    clearTimeout(timer);
    timer = setTimeout(function () {
      var mineSeq = ++seq;
      (changed()
        ? runAt(Object.assign({}, placeInputs(), mine))
        : Promise.resolve(published)
      )
        .then(function (c) {
          if (mineSeq !== seq) return;
          current = c;
          draw();
        })
        .catch(function (err) {
          if (mineSeq === seq) showError(err);
        });
      writeUrl();
    }, 250);
  }

  // ---- drawing
  function money(v) {
    return v == null ? 'n/a' : '$' + Number(v).toFixed(2);
  }
  function median(xs) {
    var s = xs.slice().sort(function (a, b) {
      return a - b;
    });
    var n = s.length;
    return n ? (n % 2 ? s[(n - 1) / 2] : (s[n / 2 - 1] + s[n / 2]) / 2) : null;
  }
  function drawAnswer() {
    var H = current.headline,
      was0 = published.headline;
    $('title').textContent = M.label + ', ' + placeName();
    $('deaths-label').textContent = D.deaths_label;
    $('x').textContent = mult(H.multiple) + 'x';
    var ok = H.multiple >= D.bar;
    $('clears').textContent = ok ? 'Clears the bar' : 'Below the bar';
    $('clears').className = 'pill ' + (ok ? 'ok' : 'lo');
    $('unit').textContent = M.unit;
    $('price').textContent =
      money(H.price_per_person) + P.priceParts(current.chain);
    $('deaths').textContent =
      H.deaths_per_100k == null
        ? 'n/a'
        : H.deaths_per_100k.toLocaleString(undefined, {
            maximumFractionDigits: H.deaths_per_100k >= 100 ? 0 : 1,
          });
    $('barx').textContent = String(+Number(D.bar).toFixed(1));
    var where;
    if (!place)
      where = [
        h('b', { text: 'Typical country. ' }),
        "This is the model's own set of inputs, mostly the middle value of each input across countries. It is not a real place: pick a country above for its own figure.",
      ];
    else if (place.charAt(0) === 's')
      where = [h('b', { text: "The model's own case: " }), placeName() + '.'];
    else
      where = [
        h('b', { text: placeName() + '. ' }),
        "The published model at this country's own figures" + onSource() + '.',
      ];
    if (changed())
      where.push(h('span', { class: 'muted', text: ' With your changes.' }));
    put($('where'), where);
    drawSources();
    var was = $('was');
    was.hidden = !changed();
    if (changed())
      was.textContent =
        'Published figure for ' +
        placeName().replace(/^Typical country$/, 'the typical country') +
        ': ' +
        mult(was0.multiple) +
        'x, ' +
        money(was0.price_per_person) +
        ' per ' +
        M.unit +
        '.';
    drawScale(H.multiple, was0.multiple);
    drawHeadroom(H);
    drawSpread();
  }
  function drawScale(x, pub) {
    var max = Math.max(x, pub, D.bar) * 1.15;
    var at = function (v) {
      return { left: ((v / max) * 100).toFixed(2) + '%' };
    };
    var text = function (v) {
      return String(+Number(v).toFixed(1)) + 'x';
    };
    put($('scale'), [
      h('span', { css: at(0), text: '0x' }),
      h('span', { class: 'b', css: at(D.bar), text: text(D.bar) }),
      h('i', { class: 'base' }),
      h('i', { class: 'cut', css: at(D.bar) }),
      changed() ? h('i', { class: 'dot pub', css: at(pub) }) : null,
      h('i', { class: 'dot', css: at(x) }),
    ]);
  }
  // The answer scales exactly with the price while the leveraging adjustment is 1 (result.scale_multiple), which a
  // government share of the cost changes: no figure is given then.
  function drawHeadroom(H) {
    if (valueOf('gov_share') > 0) {
      put($('headroom'), [
        'Not worked out when the government pays part of the cost.',
      ]);
      return;
    }
    // rounded down to the cent, so the price shown does clear the bar
    var most =
      Math.floor(((H.multiple * H.price_per_person) / D.bar) * 100 + 1e-6) /
      100;
    var bar = String(+Number(D.bar).toFixed(1)) + 'x';
    var up = most >= H.price_per_person;
    put($('headroom'), [
      up ? 'The price can rise to ' : 'The price would have to fall to ',
      h('b', { text: money(most) }),
      ' per ' + M.unit,
      (up ? ' and still clear the bar (' : ' to clear the bar (') + bar + ').',
    ]);
  }
  // A country's published result on every data source, under the one shown, and a word when the source picked gives
  // the same figure as the UN estimate there (GiveWell's own figure, for one, exists for Nigeria only).
  function drawSources() {
    var p = place && byIso[place];
    if (!p || !p.by_source) {
      put($('sources'), []);
      return;
    }
    var un = p.by_source.filter(function (s) {
      return s.short === 'UN';
    })[0];
    var picked = D.source.options.filter(function (o) {
      return o.key === D.source.key;
    })[0];
    var same =
      Object.keys(D.source.params).length &&
      D.source.key !== 'latest|igme|' &&
      un &&
      Math.abs(un.x - p.x) < 0.05;
    // CHC under a projection: Labs holds no UN trend for its diarrhoea death rate, so nothing is carried
    var flat = D.model === 'chc' && D.source.key.indexOf('projected|') === 0;
    put($('sources'), [
      U.sourceLine(p, D.bar),
      flat
        ? h('p', {
            class: 'muted',
            css: { fontSize: '13px', margin: '6px 0 0' },
            text: "Labs holds no trend for the UN's diarrhoea death rate, so Connect Child Health Campaign stays at its 2024 figure. Only Mother Baby Wellness and Kangaroo Care are carried to a later year.",
          })
        : same
          ? h('p', {
              class: 'muted',
              css: { fontSize: '13px', margin: '6px 0 0' },
              text:
                'For ' +
                p.name +
                ', "' +
                (picked ? picked.label : D.source.label) +
                '" gives the same figure as the UN estimate.',
            })
          : null,
    ]);
  }
  // the data source, said wherever a country's figure is, when it is not the page's default
  function onSource() {
    return Object.keys(D.source.params).length
      ? ', with the death rates from: ' + D.source.label
      : '';
  }
  function drawSpread() {
    var box = $('spread');
    if (!D.places.length) {
      put(box, []);
      return;
    }
    var xs = D.places.map(function (p) {
      return p.x;
    });
    var lo = D.places[D.places.length - 1],
      hi = D.places[0];
    var clear = xs.filter(function (x) {
      return x >= D.bar;
    }).length;
    var kids = [
      h('b', { text: D.places.length + ' countries' }),
      ', published model at each country’s own figures' +
        onSource() +
        ': from ' +
        mult(lo.x) +
        'x (' +
        lo.name +
        ') to ' +
        mult(hi.x) +
        'x (' +
        hi.name +
        '), middle value ' +
        mult(median(xs)) +
        'x. ',
      clear +
        ' of ' +
        D.places.length +
        ' clear the bar (' +
        String(+Number(D.bar).toFixed(1)) +
        'x).',
    ];
    if (byIso[place]) {
      var rank = D.places.indexOf(byIso[place]) + 1;
      kids.push(
        ' ' +
          placeName() +
          ' is number ' +
          rank +
          ' of ' +
          D.places.length +
          '.',
      );
    }
    put(box, kids);
  }
  function placeSource(i) {
    return (byIso[place] && (byIso[place].input_sources || {})[i.key]) || null;
  }
  function sourceOf(i) {
    if (place && place.charAt(0) === 's' && i.key in placeInputs())
      return 'Set by this case';
    return P.sourceText(i, placeSource(i));
  }
  function setMine(i, v) {
    var base = baseValue(i.key);
    if (v == null || Math.abs(v - base) <= Math.abs(base) * 1e-9 + 1e-12)
      delete mine[i.key];
    else mine[i.key] = v;
    rerun();
  }
  function valueBox(i) {
    var pick = P.choiceBox(i, valueOf(i.key), function (v) {
      setMine(i, v);
    });
    if (pick) return [pick];
    if (i.unit === 'switch') {
      var tick = h('input', {
        type: 'checkbox',
        checked: valueOf(i.key) ? true : null,
        'aria-label': i.label,
      });
      tick.addEventListener('change', function () {
        setMine(i, tick.checked ? 1 : 0);
      });
      return [tick];
    }
    var box = h('input', {
      class: 'v' + (i.key in mine ? ' changed' : ''),
      type: 'text',
      inputmode: 'decimal',
      value: boxText(i, valueOf(i.key)),
      'aria-label': i.label,
      data: { key: i.key },
    });
    box.addEventListener('change', function (e) {
      var raw = String(e.target.value).replace(/[%,$\s]/g, '');
      var n = parseFloat(raw);
      setMine(i, raw === '' || isNaN(n) ? null : isPct(i) ? n / 100 : n);
    });
    return [box, h('span', { class: 'unit', text: unitText(i) })];
  }
  function inputRow(i) {
    var base = baseValue(i.key);
    var cell = i.editable
      ? valueBox(i)
      : [h('b', { text: P.show(i, valueOf(i.key)) })];
    var notes = [];
    if (i.key in mine) notes.push('published: ' + P.show(i, base));
    if (Math.abs(base - i.value) > Math.abs(i.value) * 1e-9 + 1e-12)
      notes.push('typical: ' + P.show(i, i.value));
    if (notes.length)
      cell.push(h('span', { class: 'pub', text: notes.join(' · ') }));
    var src = placeSource(i);
    return h('tr', {}, [
      h(
        'td',
        {},
        [h('div', { class: 'what', text: i.label })].concat(
          P.tags(i, src, placeName()),
        ),
      ),
      h('td', { class: 'n' }, cell),
      h('td', { class: 'src' }, [
        h('span', { class: 'kind', text: P.kind(i, src) + '. ' }),
        sourceOf(i),
      ]),
      h('td', {}, [
        P.link(i, src, function () {
          P.open(i, valueOf(i.key), M.label + ', ' + placeName(), {
            base: base,
            src: src,
          });
        }),
      ]),
    ]);
  }
  // The choices a programme makes, beside the answer: every switch it has (what the visit includes, how it is
  // delivered), then the three other choices that move it most.
  var SET_OTHERS = 3;
  function drawSet() {
    var order = D.top.concat(Object.keys(byKey));
    var choices = D.inputs
      .filter(function (i) {
        return i.block === 'program' || i.block === 'judgement call';
      })
      .sort(function (a, b) {
        return order.indexOf(a.key) - order.indexOf(b.key);
      });
    var switches = choices.filter(function (i) {
      return i.unit === 'switch';
    });
    var list = switches.concat(
      choices
        .filter(function (i) {
          return i.unit !== 'switch';
        })
        .slice(0, SET_OTHERS),
    );
    put(
      $('set'),
      list.map(function (i) {
        return h('div', { class: 'one' }, [
          h('span', { text: i.label }),
          h('span', { css: { whiteSpace: 'nowrap' } }, valueBox(i)),
        ]);
      }),
    );
  }
  function head() {
    return h('thead', {}, [
      h('tr', {}, [
        h('th', { text: 'Input' }),
        h('th', { class: 'n', text: 'Value' }),
        h('th', { text: 'Where it comes from' }),
        h('th', { text: '' }),
      ]),
    ]);
  }
  function drawInputs() {
    put($('top'), [
      head(),
      h(
        'tbody',
        {},
        D.top
          .filter(function (k) {
            return byKey[k];
          })
          .map(function (k) {
            return inputRow(byKey[k]);
          }),
      ),
    ]);
    var rows = [];
    D.blocks.forEach(function (b) {
      var these = D.inputs.filter(function (i) {
        return i.group === b.key;
      });
      if (!these.length) return;
      rows.push(
        h('tr', { class: 'step' }, [
          h('td', {
            colspan: '4',
            text: b.title + (b.hint ? ': ' + b.hint.toLowerCase() : ''),
          }),
        ]),
      );
      these.forEach(function (i) {
        rows.push(inputRow(i));
      });
    });
    var placed = {};
    D.blocks.forEach(function (b) {
      placed[b.key] = true;
    });
    var rest = D.inputs.filter(function (i) {
      return !placed[i.group];
    });
    if (rest.length) {
      rows.push(
        h('tr', { class: 'step' }, [
          h('td', { colspan: '4', text: 'Other inputs' }),
        ]),
      );
      rest.forEach(function (i) {
        rows.push(inputRow(i));
      });
    }
    put($('all'), [head(), h('tbody', {}, rows)]);
  }
  function drawChain() {
    var pub = {};
    (published.chain || []).forEach(function (r) {
      pub[r.key] = r.text || fmt(r.value, r.format);
    });
    var rows = [],
      step = null;
    current.chain.forEach(function (r) {
      if (r.step !== step) {
        step = r.step;
        rows.push(
          h('tr', { class: 'step' }, [
            h('td', { colspan: changed() ? '3' : '2', text: step }),
          ]),
        );
      }
      var cells = [
        h('td', { text: r.label }),
        h('td', { class: 'n', text: r.text || fmt(r.value, r.format) }),
      ];
      if (changed())
        cells.push(h('td', { class: 'n muted', text: pub[r.key] }));
      rows.push(h('tr', {}, cells));
    });
    var th = [
      h('th', { text: 'Step' }),
      h('th', { class: 'n', text: changed() ? 'Yours' : 'Value' }),
    ];
    if (changed()) th.push(h('th', { class: 'n', text: 'Published' }));
    put($('chain'), [h('thead', {}, [h('tr', {}, th)]), h('tbody', {}, rows)]);
  }
  function drawBar() {
    var bar = $('mine-bar');
    bar.hidden = !changed();
    if (!changed()) return;
    var n = Object.keys(mine).length;
    var back = h('button', {
      type: 'button',
      class: 'btn',
      text: 'Back to published',
    });
    back.addEventListener('click', function () {
      mine = {};
      rerun();
    });
    put(bar, [
      h('b', {
        text:
          'Your numbers: ' +
          n +
          (n === 1 ? ' input changed.' : ' inputs changed.'),
      }),
      D.scenario_note,
      back,
    ]);
  }
  function drawFoot() {
    var q = withSource(withVersion(new URLSearchParams({ models: D.model })));
    Object.keys(Object.assign({}, placeInputs(), mine)).forEach(function (k) {
      q.set('i.' + D.model + '.' + k, valueOf(k));
    });
    put($('foot'), [
      M.label +
        ' model, version ' +
        (D.version || 'as published') +
        '. Same calculations as ',
      h('a', { href: D.explorer_url + '?' + q.toString(), text: 'CEA models' }),
      ' (the full explorer, with these numbers loaded).',
    ]);
  }
  function draw() {
    drawBar();
    drawAnswer();
    drawSet();
    drawInputs();
    drawChain();
    drawFoot();
  }
  load();
})();
