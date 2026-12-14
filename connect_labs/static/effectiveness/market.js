/* Market size: one scenario, drawn as a map with the numbers beside it. (It was the Workspace page; /cea/workspace/
 * now opens this page.)
 *
 * The state, the controls, the figures and the map are the shared parts; this decides what the map shows (a lens),
 * which place is being looked at, and the card that opens when one is picked. It does no arithmetic. */
(function () {
  'use strict';
  var U = window.EffUI,
    h = U.h,
    put = U.put,
    usd = U.usd,
    num = U.num;
  var MV = window.EffMarketView,
    M = window.EffMap;
  var D = JSON.parse(document.getElementById('scenario-data').textContent);
  var $ = function (id) {
    return document.getElementById(id);
  };

  var scn = window.EffScenario.create(D);
  window.EffScenarios.mount($('scenarios'), scn, D);
  var rail = window.EffRail.mount($('controls'), scn, D);

  // The grain is in the address bar always: a link with none means the page's own start (countries here), so a territory
  // grain has to say so.
  function syncGrain() {
    scn.ui.grain = scn.state.grain;
  }
  syncGrain();
  scn.onChange(syncGrain);

  // ---- what the map shows
  // market: dollars a year to reach everyone it can. worth: the best multiple of the benchmark, outlined where it clears
  // the bar. plan: only the places the plan reaches, painted by their multiple.
  var LENSES = {
    market: {
      label: 'Cost to reach everyone',
      hint: 'Each place coloured by what it would cost a year to reach everyone it can: the size of the market.',
      value: function (c) {
        return c.market_usd;
      },
      fmt: usd,
    },
    worth: {
      label: 'Cost-effectiveness',
      hint: "Each place coloured by its multiple of GiveWell's benchmark, and outlined where it clears the bar.",
      value: function (c) {
        return c.best && c.best.multiple;
      },
      fmt: function (v) {
        return v == null ? '–' : MV.mult(v);
      },
    },
    plan: {
      label: 'The plan',
      hint: 'Only the places the plan reaches, coloured by their multiple; the rest are left grey.',
      value: function (c) {
        return c.planned > 0 && c.best ? c.best.multiple : null;
      },
      fmt: function (v) {
        return v == null ? '–' : MV.mult(v);
      },
    },
  };
  var lens = new URLSearchParams(location.search).get('lens');
  if (!LENSES[lens]) lens = D.state.target ? 'plan' : 'market';
  scn.ui.lens = lens;

  var last = null,
    places = {},
    selected = null;

  function hasPlan() {
    return (
      !!last &&
      last.models.some(function (m) {
        return m.plan;
      })
    );
  }

  function setLens(k) {
    if (!LENSES[k] || (k === 'plan' && !hasPlan()))
      throw new Error(
        'Colour the map by one of: ' +
          Object.keys(LENSES)
            .filter(function (x) {
              return x !== 'plan' || hasPlan();
            })
            .join(', ') +
          '.',
      );
    lens = k;
    scn.setUi('lens', k);
    drawLensButtons();
    paint();
  }

  function drawLensButtons() {
    var keys = Object.keys(LENSES).filter(function (k) {
      return k !== 'plan' || hasPlan();
    });
    if (keys.indexOf(lens) < 0) lens = keys[0];
    put(
      $('lens'),
      keys.map(function (k) {
        var b = h('button', {
          type: 'button',
          class: 'btn' + (k === lens ? ' on' : ''),
          text: LENSES[k].label,
        });
        b.addEventListener('click', function () {
          setLens(k);
        });
        return b;
      }),
    );
    put($('lens-hint'), [LENSES[lens].hint]);
  }

  // ---- the map
  var map = M.create($('map'), {
    tooltip: function (key, name, country) {
      var c = places[key];
      var label =
        name && country && name !== country ? name + ', ' + country : name;
      return h('div', { class: 'tip' }, [
        h('b', { text: label }),
        c
          ? usd(c.market_usd) +
            ' a year · ' +
            (c.best
              ? MV.mult(c.best.multiple) + ' of the benchmark'
              : 'no model figure') +
            (c.planned ? ' · in the plan: ' + num(c.planned) : '')
          : 'no figure here',
      ]);
    },
    onSelect: choose,
  });

  // The outlines follow the grain: countries, or states and provinces.
  var shapesFor = {},
    shapesShown = null;
  function showShapes(grain) {
    if (shapesShown === grain) return;
    shapesShown = grain;
    (shapesFor[grain] =
      shapesFor[grain] ||
      fetch(D.shapes_url + '?grain=' + grain, {
        credentials: 'same-origin',
      }).then(function (r) {
        return r.json();
      })).then(function (g) {
      if (shapesShown === grain) {
        map.load(g);
        paint();
      }
    });
  }
  showShapes(scn.state.grain);

  function paint() {
    if (!last) return;
    var L = LENSES[lens];
    var keys = Object.keys(places);
    var r = M.ramp(
      keys.map(function (k) {
        return L.value(places[k]);
      }),
    );
    var out = {};
    keys.forEach(function (k) {
      var fill = r.color(L.value(places[k]));
      if (fill)
        out[k] = {
          fill: fill,
          edge:
            (lens === 'worth' && places[k].clears) ||
            (lens === 'plan' && places[k].planned > 0),
        };
    });
    map.paint(out);
    M.legend(
      $('legend'),
      r,
      L.fmt,
      lens === 'worth'
        ? [
            h('span', { class: 'lg' }, [
              h('i', { class: 'out' }),
              'clears ' + last.bar + 'x',
            ]),
          ]
        : lens === 'plan'
          ? [
              h('span', { class: 'lg' }, [
                h('i', { class: 'out' }),
                'in the plan; the rest are not reached',
              ]),
            ]
          : [],
    );
  }

  // ---- the place being looked at
  // The Models page at a place's inputs, under this scenario's chosen inputs (its link's listed-input, baseline and
  // range keys), in the scenario pages' spelling (explore.link reads it).
  function modelLink(model, overrides) {
    var q = new URLSearchParams({ models: model });
    Object.keys(overrides || {}).forEach(function (k) {
      q.set('i.' + model + '.' + k, overrides[k]);
    });
    scn.params().forEach(function (v, k) {
      if ((D.value_keys || []).indexOf(k) >= 0) q.set(k, v);
    });
    return D.models_url + '?' + q.toString();
  }

  function drawDetail() {
    var el = $('detail');
    var c = selected && places[selected];
    el.hidden = !c;
    if (!c) return;
    var close = h('button', { type: 'button', class: 'btn', text: 'Close' });
    close.addEventListener('click', function () {
      choose(selected);
    });
    var overrides = {};
    last.models.forEach(function (m) {
      overrides[m.model] = m.overrides;
    });
    put(
      el,
      [h('h2', {}, [h('span', { text: MV.placeLabel(c) }), close])].concat(
        c.rows.map(function (o) {
          var x = o.row;
          return h(
            'div',
            { class: 'mline' },
            [
              h('b', { text: D.models[o.model].label }),
              h('span', {
                text:
                  num(x.units) +
                  (x.partial ? '+' : '') +
                  ' ' +
                  o.noun +
                  ' it can reach (of ' +
                  num(x.units_all) +
                  ')',
              }),
              h('span', {
                text:
                  '$' +
                  x.cost_per_person.toFixed(2) +
                  ' each, ' +
                  usd(x.market_usd) +
                  ' a year',
              }),
              h('span', {
                text:
                  num(x.deaths_averted) +
                  ' deaths averted' +
                  (x.cost_per_death
                    ? ', ' + usd(x.cost_per_death) + ' each'
                    : ''),
              }),
              x.risk != null
                ? h('span', {
                    title: MV.riskTitle(x),
                    text:
                      'baseline risk ' +
                      MV.pct(x.risk) +
                      (x.risk_basis === 'place'
                        ? ', scaled to this place'
                        : ", the model's own") +
                      (x.far_from_country
                        ? " ⚠ far from its country's figure: check the source"
                        : ''),
                  })
                : null,
              x.measure != null
                ? h('span', {
                    class: 'muted',
                    text:
                      'newborn mortality ' +
                      x.measure.toFixed(1) +
                      (x.measure_country
                        ? ' (its country: ' + x.measure_country.toFixed(1) + ')'
                        : '') +
                      (x.measure_how ? ' · ' + x.measure_how : ''),
                  })
                : null,
              x.local_inputs && x.local_inputs.length
                ? h('span', {
                    class: 'muted',
                    text: 'its own figures for: ' + x.local_inputs.join(', '),
                  })
                : null,
              h('span', {
                class: x.clears_bar ? 'ok' : 'lo',
                text: x.modelled
                  ? MV.mult(x.multiple) +
                    ' of the benchmark' +
                    (x.clears_bar ? ': clears ' + last.bar + 'x' : '')
                  : 'no model figure for this place',
              }),
              x.range && x.range.multiple
                ? h('span', {
                    class: 'muted',
                    title: last.range ? last.range.rule : null,
                    text:
                      'stated ' +
                      window.EffChoices.rangeText(x.range.multiple) +
                      ', ' +
                      window.EffChoices.rangeText(x.range.deaths_averted, num) +
                      ' deaths averted',
                  })
                : null,
              window.EffChoices.bracketText(x)
                ? h('span', { text: window.EffChoices.bracketText(x) })
                : null,
            ]
              .concat(
                window.EffChoices.spreadLines(x).map(function (t, i) {
                  return h('span', {
                    class: 'muted',
                    text: (i === 0 ? 'by source: ' : '') + t,
                  });
                }),
              )
              .concat([
                (x.input_notes || [])
                  .filter(function (n) {
                    return n.kind === 'later' || n.fallback;
                  })
                  .map(function (n) {
                    return h('span', {
                      class: 'muted',
                      text:
                        n.kind === 'later'
                          ? 'later children ' +
                            n.value.toFixed(2) +
                            (n.fallback
                              ? ': ' + n.how
                              : ' (Richmond’s rule, ' +
                                n.births_per_woman.toFixed(1) +
                                ' births per woman' +
                                (n.how ? ', ' + n.how : '') +
                                ')')
                          : n.how ||
                            'no ' +
                              n.source +
                              ' figure here: the UN estimate is used',
                    });
                  })[0] || null,
                x.planned
                  ? h('span', {
                      class: 'ok',
                      text: 'in the plan: ' + num(x.planned) + ' reached',
                    })
                  : null,
                h('a', {
                  class: 'link',
                  href: modelLink(o.model, overrides[o.model]),
                  text: 'Open in CEA models',
                }),
              ]),
          );
        }),
      ),
    );
  }

  function choose(key) {
    selected = key === selected ? null : key;
    map.select(selected);
    view.select(selected);
    drawDetail();
  }

  var view = MV.create(
    {
      tiles: $('tiles'),
      note: $('sel-note'),
      plan: $('plan'),
      byModel: $('by-model'),
      rows: $('rows'),
      more: $('more'),
      sort: $('sort'),
      layout: $('layout'),
      byCountry: $('by-country'),
      title: $('rows-title'),
    },
    D,
    {
      onSelect: choose,
      csvHref: function () {
        return D.plan_csv_url + '?' + scn.params().toString();
      },
      byCountryCsvHref: function () {
        return D.by_country_csv_url + '?' + scn.params().toString();
      },
      countryHref: function (iso3) {
        return (
          D.country_url.replace('ISO3', encodeURIComponent(iso3)) +
          '?' +
          scn.params().toString()
        );
      },
    },
  );

  function say(text) {
    $('error').hidden = !text;
    $('error').textContent = text || '';
  }
  if (D.error) {
    $('notice').hidden = false;
    $('notice').textContent = D.error + ' Showing the models as published.';
  }
  scn.onChange(function (_, kind) {
    if (kind === 'grain') {
      selected = null;
      showShapes(scn.state.grain);
    }
  });
  drawLensButtons();
  // What the canopy agent works with (static/effectiveness/agent.js): the scenario, and the map's lens and selection.
  window.EffPage = {
    scn: scn,
    data: D,
    // Open one area of the settings (programmes, places, baseline, counterfactual, effectiveness, cost, other, plan).
    openSettings: rail.focus,
    setLens: setLens,
    lens: function () {
      return lens;
    },
    // Select a place on the map by its name (or key); none, or the one already selected, clears it.
    selectPlace: function (name) {
      var key = null;
      if (name)
        Object.keys(places).forEach(function (k) {
          var c = places[k];
          if (
            k === name ||
            String(c.name || '').toLowerCase() === String(name).toLowerCase()
          )
            key = k;
        });
      if (name && !key)
        throw new Error('No place called "' + name + '" is on the map.');
      if ((key || null) !== selected) choose(key || selected);
      return key;
    },
    selected: function () {
      return selected && places[selected] ? places[selected].name : null;
    },
  };
  scn.follow(
    D.api_url,
    function (r) {
      say('');
      last = r;
      places = MV.byPlace(r);
      if (selected && !places[selected]) selected = null;
      view.draw(r);
      rail.draw(r);
      window.EffProvenance.drawSummary($('scn-summary'), r, D, {
        places: scn.places(),
        onPick: rail.focus,
      });
      window.EffChoices.drawSpread($('spread'), r);
      drawLensButtons();
      paint();
      drawDetail();
    },
    say,
  );
})();
