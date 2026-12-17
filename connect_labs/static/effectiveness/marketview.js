/* What a scenario's market looks like in words and numbers: the tiles, the plan, a line per programme, a table of places.
 *
 * Market size draws these and the workspace draws them beside its map, so neither has a figure of its own: every
 * number is the API's (`effectiveness.sizing`). `byPlace` is the one reshaping the map and the detail card share. */
(function () {
  'use strict';
  var U = window.EffUI;
  var h = U.h,
    put = U.put,
    usd = U.usd,
    num = U.num;

  // One decimal always: 10.3x and 15.5x are different answers, and "10x" for both hides it.
  function mult(v) {
    return v == null ? '–' : v.toFixed(1) + 'x';
  }
  function pct(v, d) {
    return v == null ? '–' : (v * 100).toFixed(d == null ? 1 : d) + '%';
  }
  // What a reader needs to judge a place's baseline risk: whose figure it is, where it came from, and whether it is far off.
  function riskTitle(x) {
    if (x.risk_basis !== 'place')
      return "the model's own figure, not scaled to this place";
    return (
      "scaled to this place's newborn mortality of " +
      x.measure.toFixed(1) +
      (x.measure_country
        ? ' (its country: ' + x.measure_country.toFixed(1) + ')'
        : '') +
      (x.measure_how ? ', ' + x.measure_how : '') +
      (x.far_from_country
        ? ". More than twice (or under half) its country's: check the source."
        : '') +
      (x.births_vs_wpp != null
        ? '. Our births for its country are ' +
          (x.births_vs_wpp * 100).toFixed(0) +
          "% of the UN's" +
          (x.births_off
            ? ': more than 15% apart, so its counts are less sure.'
            : '.')
        : '')
    );
  }
  // How many of the countries asked for have data. Countries beyond Africa can be named, so "of 55 African
  // countries" is said only when no country was named and the scope is Africa's.
  function coverageCaption(r) {
    // the countries named whole, and those named by their regions (`ISO3:<id>`)
    var asked = String((r.link || {}).iso || '')
      .split(',')
      .concat(
        String((r.link || {}).regions || '')
          .split(',')
          .map(function (id) {
            return id.slice(0, 3);
          }),
      )
      .filter(function (c, i, all) {
        return c && all.indexOf(c) === i;
      });
    if (asked.length)
      return (
        'of the ' +
        asked.length +
        (asked.length === 1 ? ' country' : ' countries') +
        ' asked for ' +
        (r.selection.countries === 1 ? 'has' : 'have') +
        ' data'
      );
    return 'of ' + r.selection.africa_total + ' African countries have data';
  }
  // The regions a threshold left out of a named country (`sizing._below_threshold`), as the table's rows.
  function belowThreshold(r) {
    var out = [];
    r.models.forEach(function (m) {
      (m.below_threshold || []).forEach(function (x) {
        out.push({ m: m.model, x: x });
      });
    });
    return out;
  }

  function belowLabel(x, r) {
    return (
      ' (below the cutoff, not in the totals' +
      (x.chosen_on == null
        ? ''
        : ': ' + x.chosen_on.toFixed(1) + ' against ' + r.selection.threshold) +
      ')'
    );
  }

  function unsurveyedLabel(x) {
    return x.sized_at === 'unsurveyed_region'
      ? " (no survey figure: country's figures)"
      : '';
  }

  // The countries whose survey has no figure for some regions (`people.without_survey`), as the notes under the
  // totals. Two different things to say: their people are counted at the country's figures, or they are missing.
  function surveyGaps(selection) {
    var gaps = selection.without_survey || [],
      out = [];
    function said(e, n) {
      return e.country + ' (' + n + ' of ' + e.of + ')';
    }
    var counted = gaps.filter(function (e) {
        return e.counted;
      }),
      short = gaps.filter(function (e) {
        return e.uncounted.length;
      });
    if (counted.length)
      out.push(
        "Regions with no survey figure are counted at their country's figures: " +
          counted
            .map(function (e) {
              return said(e, e.regions - e.uncounted.length);
            })
            .join(', ') +
          '.',
      );
    if (short.length)
      out.push(
        'Incomplete: these countries have regions left out of the totals, so their totals are too low: ' +
          short
            .map(function (e) {
              return said(e, e.uncounted.length);
            })
            .join(', ') +
          '.',
      );
    return out;
  }

  // A place's result on the UN and the IHME death rates (its `source_spread`, a superseded or shown-beside figure left
  // out), and the lower: the Rank places columns that put the two sources side by side.
  function sources(x) {
    var out = { un: null, ihme: null, lowest: null, years: {} };
    (x.source_spread || []).forEach(function (s) {
      if (s.superseded || s.shown_only || s.multiple == null) return;
      var k = s.source === 'igme' ? 'un' : s.source === 'gbd' ? 'ihme' : null;
      if (!k) return;
      out[k] = s.multiple;
      if (s.year) out.years[k] = s.year;
    });
    var both = [out.un, out.ihme].filter(function (v) {
      return v != null;
    });
    out.lowest = both.length ? Math.min.apply(null, both) : null;
    return out;
  }

  // "UN 2024", or "UN 2021 to 2024" when the rows' data years differ: the heading of a source's column.
  function sourceHeading(label, key, rows) {
    var ys = [];
    rows.forEach(function (x) {
      var y = sources(x).years[key];
      if (y && ys.indexOf(y) < 0) ys.push(y);
    });
    ys.sort();
    if (!ys.length) return label;
    return (
      label +
      ' ' +
      (ys.length === 1 ? ys[0] : ys[0] + ' to ' + ys[ys.length - 1])
    );
  }

  function placeLabel(x) {
    return x.name === x.country ? x.name : x.name + ', ' + x.country;
  }

  // One entry per place across the chosen programmes: the market added together, the best multiple and which programme
  // gives it, what the plan puts there, and whether any programme clears the bar.
  function byPlace(r) {
    var out = {};
    r.models.forEach(function (m) {
      m.rows.forEach(function (x) {
        var c =
          out[x.key] ||
          (out[x.key] = {
            key: x.key,
            name: x.name,
            country: x.country,
            market_usd: null,
            planned: 0,
            best: null,
            clears: false,
            partial: false,
            rows: [],
          });
        c.rows.push({ model: m.model, noun: m.noun, row: x });
        if (x.market_usd != null)
          c.market_usd = (c.market_usd || 0) + x.market_usd;
        c.planned += x.planned || 0;
        if (x.clears_bar) c.clears = true;
        if (x.partial) c.partial = true;
        if (
          x.multiple != null &&
          (c.best == null || x.multiple > c.best.multiple)
        )
          c.best = { model: m.model, multiple: x.multiple };
      });
    });
    return out;
  }

  // What each headline tile rests on, named by the areas the settings and the summary use (describe.py, rail.js).
  var TILE_AREAS = {
    cost: 'Rests on Places (who is counted) and Cost (the price per person and how much of each place is reached).',
    deaths:
      'Rests on Baseline (how big the problem is), Counterfactual (what happens without the programme) and Effectiveness (how much the programme changes it), over the people Places and Cost reach.',
    multiple:
      'Rests on all four areas: Baseline, Counterfactual, Effectiveness and Cost; the bar is under Other assumptions.',
    places:
      'The places the scenario sizes (Places), and how many clear the bar.',
  };

  // "4 settings differ from the model: see the summary above", which scrolls to the summary; nothing when none do.
  function differsLink(r) {
    var d = r.description || {};
    var n =
      ((d.summary || {}).changed || 0) + ((d.plan || {}).changes || []).length;
    if (!n) return null;
    var a = h('a', {
      href: '#scn-summary',
      class: 'cap differs',
      'data-testid': 'settings-differ',
      text:
        n +
        (n === 1 ? ' setting differs' : ' settings differ') +
        ' from the model: see the summary above',
    });
    a.addEventListener('click', function (e) {
      var to = document.getElementById('scn-summary');
      if (!to) return;
      e.preventDefault();
      to.scrollIntoView({ behavior: 'smooth', block: 'start' });
    });
    return a;
  }

  function create(els, data, opts) {
    opts = opts || {};
    var showAll = false,
      layout = null,
      planAll = false,
      last = null,
      selected = null,
      sortChosen = null;

    function noun(r) {
      return r.models.length === 1 ? r.models[0].noun : 'people';
    }

    // The stated range under a headline (ranges.py), labelled with its rule; nothing when the answer has none.
    function bandLine(r, what) {
      var o = r.overall,
        S = window.EffChoices;
      if (!o.range || !S) return null;
      var parts = what
        .map(function (w) {
          var t = S.rangeText(o.range[w[0]], w[1]);
          return t ? t + w[2] : '';
        })
        .filter(Boolean);
      if (!parts.length) return null;
      return h('div', {
        class: 'cap range',
        title: r.range ? r.range.rule : null,
        text: (r.range ? r.range.label + ': ' : '') + parts.join(' · '),
      });
    }

    function tiles(r) {
      var o = r.overall,
        floor = o.is_floor;
      put(
        els.tiles,
        [
          h('div', { class: 'tile', title: TILE_AREAS.cost }, [
            h('div', {
              class: 'big',
              text: usd(o.cost) + (floor && !o.planned ? '+' : ''),
            }),
            h('div', {
              class: 'cap',
              text: o.planned
                ? 'a year, to reach ' + num(o.people) + ' ' + noun(r)
                : 'a year, to reach what it can in these places (' +
                  num(o.people) +
                  ' ' +
                  noun(r) +
                  ')',
            }),
          ]),
          h('div', { class: 'tile', title: TILE_AREAS.deaths }, [
            h('div', { class: 'big', text: num(o.deaths_averted) }),
            h('div', {
              class: 'cap',
              text:
                'deaths averted a year' +
                (o.cost_per_death
                  ? ' · ' + usd(o.cost_per_death) + ' per death averted'
                  : ''),
            }),
            bandLine(r, [
              ['deaths_averted', num, ''],
              ['cost_per_death', usd, ' per death'],
            ]),
          ]),
          h('div', { class: 'tile', title: TILE_AREAS.multiple }, [
            h('div', {
              class:
                'big ' +
                (o.multiple != null && o.multiple >= r.bar ? 'ok' : 'lo'),
              text: mult(o.multiple),
            }),
            h('div', {
              class: 'cap',
              text:
                "of GiveWell's benchmark" +
                (r.models.length > 1 ? ', all together' : '') +
                ' · the bar is ' +
                r.bar +
                'x',
            }),
            bandLine(r, [['multiple', mult, '']]),
          ]),
          h('div', { class: 'tile', title: TILE_AREAS.places }, [
            h('div', { class: 'big', text: String(r.selection.places) }),
            h('div', {
              class: 'cap',
              text:
                (r.selection.grain === 'territory'
                  ? 'territories in ' +
                    r.selection.countries +
                    (r.selection.countries === 1 ? ' country' : ' countries')
                  : r.selection.everywhere
                    ? coverageCaption(r)
                    : 'countries with ' +
                      r.selection.regions +
                      ' regions above ' +
                      r.selection.threshold +
                      ' on ' +
                      r.selection.indicator_label) +
                (o.planned ? ', ' + o.clearing_places + ' clear the bar' : ''),
            }),
          ]),
          // The settings these figures rest on are the summary's, above the map: here only how many differ, as a link
          // to it (the page agent reads the summary itself, `scenario_summary`).
          differsLink(r),
        ]
          .concat(window.EffDelivery ? window.EffDelivery.tiles(r) : [])
          .filter(Boolean),
      );
    }

    // What a reader must know to trust the figures: what is only a floor, what has no model figure, and the one thing
    // that makes the places differ (or does not).
    function notes(r) {
      var lines = [];
      var floor = false,
        unm = 0;
      r.models.forEach(function (m) {
        floor = floor || m.totals.is_floor;
        unm += m.totals.unmodelled_countries;
      });
      if (floor)
        lines.push(
          'A plus means some places have no count, so this is a floor.',
        );
      if (unm)
        lines.push(
          unm +
            (unm === 1 ? ' place has' : ' places have') +
            ' no model figures: counted in the market, never in the clearing part, never in a plan.',
        );
      r.models.forEach(function (m) {
        var label = data.models[m.model].label,
          pr = m.place_risk;
        if (m.flat) {
          lines.push(
            pr.applies && !pr.on
              ? label +
                  ': every place has the same multiple because scaling to local ' +
                  data.place_risk[m.model].label +
                  ' is off. Switch it on to see where it is worth more.'
              : pr.applies && pr.scaled === 0
                ? label +
                  ': no place has a ' +
                  data.place_risk[m.model].label +
                  " figure, so every place gets the model's own risk and the same multiple."
                : label +
                  ': this model has no place detail, so every place has the same multiple: where you work cannot change it.',
          );
        } else if (pr.applies && pr.on) {
          var without = m.rows.length - pr.scaled;
          lines.push(
            label +
              ": baseline risk is scaled to each place's " +
              data.place_risk[m.model].label +
              " (the published model's own figure where it sets the country, otherwise 4 times newborn mortality)." +
              (without
                ? ' ' +
                  without +
                  " places have no figure and use the model's own risk."
                : ''),
          );
        }
      });
      r.models.forEach(function (m) {
        var label = data.models[m.model].label,
          pr = m.place_risk;
        if (pr.on && pr.local_inputs)
          lines.push(
            label +
              ': ' +
              pr.local_inputs +
              " territories use their own coverage and mortality figures where Labs has them, and the model's country figure where it does not.",
          );
        if (pr.far_from_country)
          lines.push(
            pr.far_from_country +
              (pr.far_from_country === 1
                ? ' place has a figure'
                : ' places have a figure') +
              ' more than twice (or under half) its country\'s: as often a survey artefact as a real difference, so the table marks them. Lower "trust" to see what changes without them.',
          );
      });
      if (window.EffDelivery && window.EffDelivery.note(r))
        lines.push(window.EffDelivery.note(r));
      // every requested country left out, with why (a country below the threshold is not a lack of data)
      var left = (r.selection.not_sized || []).filter(function (e) {
          return e.why !== 'below_threshold';
        }),
        missing = left.length || r.selection.unsupported.length,
        national = r.selection.sized_nationally || [];
      if (national.length)
        lines.push(
          national.length +
            (national.length === 1 ? ' country' : ' countries') +
            ' no survey can place (' +
            national.join(', ') +
            ') sized whole, from the population and births of its regions.',
        );
      lines = lines.concat(surveyGaps(r.selection));
      put(
        els.note,
        lines
          .map(function (t) {
            return h('p', { class: 'muted note', text: t });
          })
          .concat(
            missing > 0
              ? [
                  h('details', { class: 'muted note' }, [
                    h('summary', {
                      css: { cursor: 'pointer' },
                      text:
                        missing +
                        (missing === 1 ? ' country is' : ' countries are') +
                        ' not sized',
                    }),
                    left.length
                      ? left
                          .map(function (e) {
                            return e.name + ': ' + e.reason;
                          })
                          .join('; ') + '.'
                      : r.selection.unsupported.join(', ') + '.',
                  ]),
                ]
              : [],
          ),
      );
    }

    // The plan: the best places first, each up to the most that can be reached there.
    function plan(r) {
      var withPlan = r.models.filter(function (m) {
        return m.plan;
      });
      els.plan.hidden = !withPlan.length;
      if (!withPlan.length) return;
      put(
        els.plan,
        withPlan.map(function (m) {
          var p = m.plan,
            t = p.totals,
            kids = [
              h('h2', {
                text:
                  (p.budget
                    ? 'Deploy funding: spend ' +
                      usd(p.budget.usd) +
                      ' a year, reaching '
                    : 'Deploy funding: reach ') +
                  num(p.target) +
                  ' ' +
                  m.noun +
                  ' (' +
                  data.models[m.model].label +
                  ')',
              }),
            ];
          if (window.EffDelivery && p.budget)
            kids.push(
              h('p', { text: window.EffDelivery.budgetText(p, m.noun) }),
            );
          if (window.EffDelivery && p.delivery)
            kids.push(
              h('p', {
                class: 'muted',
                text: 'Delivery: ' + window.EffDelivery.line(p.delivery) + '.',
              }),
            );
          if (!p.feasible && !p.budget)
            kids.push(
              h('p', {
                class: 'err',
                text:
                  'These places can give at most ' +
                  num(p.capacity) +
                  ' ' +
                  m.noun +
                  ' at ' +
                  m.dials.reach +
                  '% of their cases: ' +
                  num(p.shortfall) +
                  ' short. Widen the places, or raise the most you can reach.',
              }),
            );
          var lim = p.limits || {},
            limitWords = [];
          if (lim.min_place)
            limitWords.push(
              'places that can give under ' +
                num(lim.min_place) +
                ' are left out (' +
                lim.left_out_small +
                ' of them)',
            );
          (data.caps || []).forEach(function (c) {
            var set = (lim.caps || {})[c.key];
            if (set)
              limitWords.push(
                'places above ' +
                  set.value +
                  ' ' +
                  c.label.toLowerCase().replace(/^most /, '') +
                  ' (' +
                  c.unit +
                  ') are left out (' +
                  set.left_out +
                  ' of them; a place with no figure stays in)',
              );
          });
          if (lim.max_countries)
            limitWords.push(
              'at most ' +
                lim.max_countries +
                (lim.max_countries === 1 ? ' country' : ' countries'),
            );
          if (limitWords.length)
            kids.push(
              h('p', {
                class: 'muted',
                text: 'Limits: ' + limitWords.join('; ') + '.',
              }),
            );
          if (
            !p.feasible &&
            p.countries_needed &&
            p.limits &&
            p.limits.max_countries &&
            p.limits.max_countries < p.countries_needed
          )
            kids.push(
              h('p', {
                class: 'muted',
                text:
                  'It takes at least ' +
                  p.countries_needed +
                  ' countries to reach ' +
                  num(p.target) +
                  ' at all.',
              }),
            );
          kids.push(
            h('p', { class: 'planline' }, [
              h('b', {
                text:
                  num(t.people) +
                  ' reached in ' +
                  t.places +
                  (t.places === 1 ? ' place' : ' places'),
              }),
              ' for ' +
                usd(t.cost) +
                ' a year: ' +
                num(t.deaths_averted) +
                ' deaths averted, ' +
                usd(t.cost_per_death) +
                ' per death averted, ',
              h('b', {
                class: t.multiple >= r.bar ? 'ok' : 'lo',
                text: mult(t.multiple),
              }),
              " of GiveWell's benchmark.",
              t.range && window.EffChoices
                ? ' (' +
                  window.EffChoices.rangeText(t.range.multiple) +
                  '; ' +
                  window.EffChoices.rangeText(t.range.deaths_averted, num) +
                  ' deaths averted)'
                : '',
            ]),
          );
          if (p.even && p.gain) {
            var g = p.gain.deaths_averted_pct;
            kids.push(
              h('p', {
                class: 'muted',
                text:
                  g < 0.5
                    ? p.shortfall > 0
                      ? 'The target is more than these places can give, so every place is used and choosing between them changes nothing.'
                      : 'Every place is alike here, so choosing places changes nothing: spreading the same people evenly averts the same deaths.'
                    : 'Choosing the places is worth ' +
                      g.toFixed(0) +
                      '% more deaths averted for the same people: spreading ' +
                      num(p.target) +
                      ' evenly over all ' +
                      p.even.places +
                      ' places instead would avert ' +
                      num(p.even.deaths_averted) +
                      ' for ' +
                      usd(p.even.cost) +
                      ', at ' +
                      usd(p.even.cost_per_death) +
                      ' per death.',
              }),
            );
          }
          // What a reader needs to know before believing the plan, kept together rather than as a column of grey lines.
          var trust = [];
          if (p.check) {
            var k = p.check;
            trust.push(
              h('p', {
                class:
                  k.kept_share != null && k.kept_share < 0.9 ? 'lo' : 'muted',
                text:
                  'If the place figures are only half to be believed, these places would still avert ' +
                  num(k.kept_deaths) +
                  ' deaths: ' +
                  pct(k.kept_share, 0) +
                  ' of the ' +
                  num(k.best_deaths) +
                  ' the best plan for those figures would. ' +
                  k.places_in_common +
                  ' of the ' +
                  k.places +
                  ' places are in both.' +
                  (k.kept_share != null && k.kept_share < 0.9
                    ? ' This plan leans on the figures being right.'
                    : ''),
              }),
            );
          }
          if (p.regional_proxy && p.regional_proxy.people > 0)
            trust.push(
              h('p', {
                class: 'muted',
                text:
                  num(p.regional_proxy.people) +
                  ' of the people planned (' +
                  p.regional_proxy.places +
                  (p.regional_proxy.places === 1 ? ' place' : ' places') +
                  ' in ' +
                  p.regional_proxy.countries.join(', ') +
                  ') are counted from a regional low-birthweight rate: UNICEF-WHO publish no national figure for these countries, so the count describes the region.',
              }),
            );
          if (p.births_off && p.births_off.people > 0)
            trust.push(
              h('p', {
                class: 'lo',
                text:
                  num(p.births_off.people) +
                  ' of the people planned (' +
                  p.births_off.places +
                  (p.births_off.places === 1 ? ' place' : ' places') +
                  ' in ' +
                  p.births_off.countries.join(', ') +
                  ") are in countries where our births total is more than 15% away from the UN's: the population layer may be wrong there, so their counts are less sure.",
              }),
            );
          if (p.reliability) {
            var rel = p.reliability,
              dd = rel.deaths;
            var shaky = p.places.filter(function (q) {
              var pr = rel.p_in_plan[q.key];
              return pr != null && pr < 0.8;
            }).length;
            trust.push(
              h('p', {
                class: 'muted reliability',
                title:
                  "Each place's newborn mortality is redrawn within its published interval " +
                  rel.draws +
                  ' times and the plan rebuilt each time.',
                text:
                  'How far to trust it: with newborn mortality allowed to vary within its published intervals, the plan averts ' +
                  num(dd.p05) +
                  ' to ' +
                  num(dd.p95) +
                  ' deaths (90% range), ' +
                  (rel.overlap * 100).toFixed(0) +
                  '% of its people are in the best plan on a typical redraw, and ' +
                  shaky +
                  (shaky === 1 ? ' place is' : ' places are') +
                  ' chosen in fewer than 80% of redraws.',
              }),
            );
          }
          if (trust.length)
            kids.push(
              h(
                'details',
                { class: 'trust', open: true },
                [h('summary', { text: 'How far to trust this plan' })].concat(
                  trust,
                ),
              ),
            );
          if (p.countries && p.countries.length > 1)
            kids.push(
              h(
                'details',
                { class: 'muted', open: p.countries.length <= 6 ? true : null },
                [
                  h('summary', {
                    text: 'By country (' + p.countries.length + ')',
                  }),
                  h(
                    'div',
                    { class: 'cl' },
                    p.countries
                      .slice(0, 12)
                      .map(function (c) {
                        return h('span', { class: 'cc' }, [
                          h('b', { text: c.country }),
                          ' ' +
                            num(c.reached) +
                            ' · ' +
                            c.places +
                            (c.places === 1 ? ' place' : ' places') +
                            ' · ' +
                            usd(c.cost) +
                            ' · ' +
                            mult(c.multiple) +
                            (window.EffDelivery && c.delivery
                              ? ' · ' +
                                window.EffDelivery.count(c.delivery.flws) +
                                ' FLWs · ' +
                                window.EffDelivery.llos(c)
                              : ''),
                        ]);
                      })
                      .concat(
                        p.countries.length > 12
                          ? [
                              h('span', {
                                class: 'cc',
                                text:
                                  '+ ' + (p.countries.length - 12) + ' more',
                              }),
                            ]
                          : [],
                      ),
                  ),
                ],
              ),
            );
          if (opts.csvHref)
            kids.push(
              h('p', { css: { margin: '4px 0' } }, [
                h('a', {
                  class: 'link',
                  href: opts.csvHref(),
                  text: 'Download this plan (CSV)',
                }),
              ]),
            );
          var shown = planAll ? p.places : p.places.slice(0, 12);
          kids.push(
            h('div', { class: 'scroll' }, [
              h('table', {}, [
                h('thead', {}, [
                  h('tr', {}, [
                    h('th', { text: '#' }),
                    h('th', { text: 'Place' }),
                    h('th', { class: 'n', text: 'Reached' }),
                    h('th', { class: 'n', text: 'Of its cases' }),
                    h('th', { class: 'n', text: 'Cost' }),
                    h('th', { class: 'n', text: 'Deaths averted' }),
                    h('th', { class: 'n', text: 'Multiple' }),
                  ]),
                ]),
                h(
                  'tbody',
                  {},
                  shown.map(function (x, i) {
                    var tr = h(
                      'tr',
                      {
                        class:
                          x.key === selected
                            ? 'sel'
                            : opts.onSelect
                              ? 'pick'
                              : '',
                        data: { key: x.key },
                      },
                      [
                        h('td', { text: String(i + 1) }),
                        h('td', { text: placeLabel(x) }),
                        h('td', { class: 'n', text: num(x.reached) }),
                        h('td', { class: 'n', text: pct(x.share_of_cases, 0) }),
                        h('td', { class: 'n', text: usd(x.cost) }),
                        h('td', { class: 'n', text: num(x.deaths_averted) }),
                        h('td', {
                          class: 'n ' + (x.multiple >= r.bar ? 'ok' : 'lo'),
                          text: mult(x.multiple),
                        }),
                      ],
                    );
                    if (opts.onSelect)
                      tr.addEventListener('click', function () {
                        opts.onSelect(x.key);
                      });
                    return tr;
                  }),
                ),
              ]),
            ]),
          );
          if (p.places.length > 12) {
            var more = h('button', {
              type: 'button',
              class: 'btn',
              text: planAll
                ? 'Show fewer'
                : 'Show all ' + p.places.length + ' places',
            });
            more.addEventListener('click', function () {
              planAll = !planAll;
              if (last) plan(last);
            });
            kids.push(h('p', { css: { margin: '8px 0 0' } }, [more]));
          }
          return h('div', {}, kids);
        }),
      );
    }

    function programmes(r) {
      put(
        els.byModel,
        r.models.map(function (m) {
          var t = m.totals;
          return h('div', { class: 'mline' }, [
            h('b', { text: data.models[m.model].label }),
            h('span', {
              text:
                num(t.units) +
                ' ' +
                m.noun +
                ' (' +
                m.dials.reach +
                '% of their cases at most)',
            }),
            h('span', { text: usd(t.market_usd) + ' a year' }),
            h('span', { text: num(t.deaths_averted) + ' deaths averted' }),
            h('span', { text: mult(t.multiple) + ' blended' }),
            h('span', {
              class: t.clearing_countries ? 'ok' : 'lo',
              text:
                t.clearing_countries +
                ' of ' +
                t.places +
                ' places clear the bar (' +
                usd(t.clearing_usd) +
                ')',
            }),
          ]);
        }),
      );
    }

    function sorter(hasPlan, flat) {
      var options = [
        ['multiple', 'Highest multiple'],
        ['market', 'Biggest market'],
      ];
      if (hasPlan) options.unshift(['plan', 'In the plan first']);
      var keys = options.map(function (o) {
        return o[0];
      });
      var current =
        keys.indexOf(sortChosen) >= 0
          ? sortChosen
          : hasPlan
            ? 'plan'
            : flat
              ? 'market'
              : 'multiple';
      if (els.sort) {
        put(
          els.sort,
          options.map(function (o) {
            return h('option', {
              value: o[0],
              text: o[1],
              selected: o[0] === current ? true : null,
            });
          }),
        );
        els.sort.value = current;
      }
      return current;
    }

    // Several programmes read best one row per country (`effectiveness.bycountry`); the row per place and programme
    // stays a click away. One programme has only the one layout.
    function layoutOf(r) {
      if (!(r.models.length > 1 && r.by_country && els.byCountry))
        return 'place';
      return layout || 'country';
    }

    function layoutToggle(r, current) {
      if (!els.layout) return;
      if (layoutOf(r) === 'place' && !(r.models.length > 1 && r.by_country)) {
        put(els.layout, []);
        return;
      }
      put(
        els.layout,
        [
          ['country', 'By country'],
          ['place', 'By place and programme'],
        ].map(function (o) {
          var b = h('button', {
            type: 'button',
            class: 'btn small' + (o[0] === current ? ' on' : ''),
            'aria-pressed': o[0] === current ? 'true' : 'false',
            'data-testid': 'layout-' + o[0],
            text: o[1],
          });
          b.addEventListener('click', function () {
            layout = o[0];
            if (last) table(last);
          });
          return b;
        }),
      );
    }

    function table(r) {
      var lay = layoutOf(r);
      layoutToggle(r, lay);
      if (els.byCountry) els.byCountry.hidden = lay !== 'country';
      els.rows.hidden = lay === 'country';
      if (els.sort && els.sort.parentNode)
        els.sort.parentNode.hidden = lay === 'country';
      if (els.title)
        els.title.textContent =
          lay === 'country' ? 'Rank countries' : 'Rank places';
      if (lay === 'country') {
        els.more.hidden = true;
        window.EffByCountry.draw(els.byCountry, r.by_country, {
          // the places asked for, as chips (effectiveness/place_set.py names them)
          places: (r.selection || {}).places_asked || null,
          csvHref: opts.byCountryCsvHref ? opts.byCountryCsvHref() : null,
          countryHref: opts.countryHref
            ? function (row) {
                return opts.countryHref(row.iso3);
              }
            : null,
        });
        return;
      }
      var rows = [],
        hasPlan = r.models.some(function (m) {
          return m.plan;
        }),
        anyRisk = r.models.some(function (m) {
          return m.rows.some(function (x) {
            return x.risk != null;
          });
        }),
        // UN and IHME side by side, and the lower, when any row has both
        bySrc = r.models.some(function (m) {
          return m.rows.some(function (x) {
            return sources(x).ihme != null;
          });
        }),
        // a column for each ceiling's figure that any row has
        capCols = (data.caps || []).filter(function (c) {
          return r.models.some(function (m) {
            return m.rows.some(function (x) {
              return x[c.field] != null;
            });
          });
        });
      r.models.forEach(function (m) {
        m.rows.forEach(function (x) {
          rows.push({ m: m.model, x: x });
        });
      });
      var how = sorter(
        hasPlan,
        r.models.every(function (m) {
          return m.flat;
        }),
      );
      var by = {
        plan: function (a) {
          return [a.x.planned || 0, a.x.multiple || 0];
        },
        multiple: function (a) {
          return [
            a.x.multiple == null ? -1 : a.x.multiple,
            a.x.market_usd || 0,
          ];
        },
        market: function (a) {
          return [a.x.market_usd || 0, a.x.multiple || 0];
        },
      }[how];
      rows.sort(function (a, b) {
        var u = by(a),
          v = by(b);
        return v[0] - u[0] || v[1] - u[1];
      });
      var shown = showAll ? rows : rows.slice(0, 12);
      // Regions of a named country that the threshold left out: always listed, last and marked, never in a total.
      var below = belowThreshold(r);
      below.sort(function (a, b) {
        return (b.x.multiple || 0) - (a.x.multiple || 0);
      });
      shown = shown.concat(below);
      // A baseline risk with a "*" is the model's one figure, not this place's: the table says so under it.
      var starred =
        anyRisk &&
        shown.some(function (o) {
          return o.x.risk != null && o.x.risk_basis !== 'place';
        });
      els.more.hidden = rows.length <= 12;
      els.more.textContent = showAll
        ? 'Show fewer'
        : 'Show all ' + rows.length + ' rows';
      var allRows = shown.map(function (o) {
        return o.x;
      });
      // The programme is only worth a column when there is more than one.
      var many = r.models.length > 1;
      var head = (many ? ['Place', 'Programme'] : ['Place']).concat(
        hasPlan ? ['Planned'] : [],
        ['People', 'A year, each', 'Market', 'Deaths averted a year'],
        anyRisk ? ['Baseline risk'] : [],
        capCols.map(function (c) {
          return c.column;
        }),
        ['Multiple'],
        bySrc
          ? [
              sourceHeading('UN', 'un', allRows),
              sourceHeading('IHME', 'ihme', allRows),
              'Lowest',
            ]
          : [],
      );
      put(els.rows, [
        h('thead', {}, [
          h(
            'tr',
            {},
            head.map(function (t, i) {
              return h('th', { class: i < (many ? 2 : 1) ? '' : 'n', text: t });
            }),
          ),
        ]),
        h(
          'tbody',
          {},
          shown.map(function (o) {
            var x = o.x;
            var cells = [
              h('td', {
                text:
                  placeLabel(x) +
                  unsurveyedLabel(x) +
                  (x.below_threshold ? belowLabel(x, r) : ''),
              }),
            ];
            if (many)
              cells.push(
                h('td', { text: data.models[o.m].label.split(' ')[0] }),
              );
            if (hasPlan)
              cells.push(
                h('td', { class: 'n', text: x.planned ? num(x.planned) : '–' }),
              );
            cells.push(
              h('td', {
                class: 'n',
                text: num(x.units) + (x.partial ? '+' : ''),
              }),
              h('td', {
                class: 'n',
                title:
                  x.price_observed != null
                    ? "The model's price is $" +
                      x.price_model.toFixed(2) +
                      '; ' +
                      x.price_observed_n +
                      (x.price_observed_n === 1
                        ? ' opportunity'
                        : ' opportunities') +
                      ' delivered here for $' +
                      x.price_observed.toFixed(2) +
                      ' a person (' +
                      num(x.price_observed_people) +
                      ' people). This row is priced at $' +
                      x.cost_per_person.toFixed(2) +
                      '.'
                    : null,
                text: '$' + x.cost_per_person.toFixed(2),
              }),
              h('td', { class: 'n', text: usd(x.market_usd) }),
              h('td', { class: 'n', text: num(x.deaths_averted) }),
            );
            if (anyRisk)
              cells.push(
                h('td', {
                  class: 'n' + (x.far_from_country ? ' far' : ''),
                  title: riskTitle(x),
                  text:
                    x.risk == null
                      ? '–'
                      : pct(x.risk) +
                        (x.risk_basis === 'place' ? '' : '*') +
                        (x.far_from_country ? ' ⚠' : ''),
                }),
              );
            capCols.forEach(function (c) {
              cells.push(
                h('td', {
                  class: 'n',
                  title: c.column_hint,
                  text: x[c.field] == null ? '–' : x[c.field].toFixed(1),
                }),
              );
            });
            cells.push(
              h('td', {
                class: 'n ' + (x.clears_bar ? 'ok' : 'lo'),
                title:
                  (x.range && x.range.multiple && window.EffChoices
                    ? 'Stated ' +
                      window.EffChoices.rangeText(x.range.multiple) +
                      (x.source_spread
                        ? '. ' +
                          window.EffChoices.bracketText(x) +
                          ' By source: ' +
                          window.EffChoices.spreadLines(x).join('; ')
                        : '') +
                      '. '
                    : '') +
                  (x.multiple_low != null
                    ? '90% range from its newborn mortality interval: ' +
                      mult(x.multiple_low) +
                      ' to ' +
                      mult(x.multiple_high) +
                      (x.risk_raw != null
                        ? ' (the published regional figure, ' +
                          x.risk_raw.toFixed(1) +
                          " per 1,000, was adjusted to match the country's latest one)"
                        : '')
                    : ''),
                text: x.modelled ? mult(x.multiple) : 'no model figure',
              }),
            );
            if (bySrc) {
              var got = sources(x);
              [got.un, got.ihme].forEach(function (v) {
                cells.push(
                  h('td', { class: 'n', text: v == null ? '–' : mult(v) }),
                );
              });
              // the lower of the two, in the Multiple column's colours: a place under the bar on either source says so
              cells.push(
                h('td', {
                  class:
                    'n' +
                    (got.lowest == null
                      ? ''
                      : got.lowest >= r.bar
                        ? ' ok'
                        : ' lo'),
                  text:
                    got.lowest == null
                      ? '–'
                      : mult(got.lowest) + (got.lowest < r.bar ? ' below' : ''),
                }),
              );
            }
            var tr = h(
              'tr',
              {
                class:
                  (x.key === selected
                    ? 'sel '
                    : opts.onSelect && !x.below_threshold
                      ? 'pick '
                      : '') +
                  (x.planned ? 'inplan' : '') +
                  (x.below_threshold ? ' muted' : ''),
                data: { key: x.key },
              },
              cells,
            );
            // a place left out is in no map or plan, so there is nothing to open
            if (opts.onSelect && !x.below_threshold)
              tr.addEventListener('click', function () {
                opts.onSelect(x.key);
              });
            return tr;
          }),
        ),
        starred
          ? h('caption', {
              class: 'foot',
              'data-testid': 'risk-star-note',
              text: "* Baseline risk: the model's own figure, the same in every place (risk by place is off, or the place has no figure of its own). Deaths averted a year are the deaths the programme prevents, not all deaths.",
            })
          : null,
      ]);
    }

    function draw(r) {
      last = r;
      tiles(r);
      notes(r);
      plan(r);
      programmes(r);
      table(r);
    }

    els.more.addEventListener('click', function () {
      showAll = !showAll;
      if (last) table(last);
    });
    if (els.sort)
      els.sort.addEventListener('change', function () {
        sortChosen = els.sort.value;
        if (last) table(last);
      });

    return {
      draw: draw,
      tiles: tiles,
      // The place a page is looking at: its table rows are marked.
      select: function (key) {
        selected = key;
        if (last) {
          plan(last);
          table(last);
        }
      },
    };
  }

  window.EffMarketView = {
    create: create,
    sources: sources,
    sourceHeading: sourceHeading,
    byPlace: byPlace,
    mult: mult,
    pct: pct,
    placeLabel: placeLabel,
    belowThreshold: belowThreshold,
    belowLabel: belowLabel,
    unsurveyedLabel: unsurveyedLabel,
    surveyGaps: surveyGaps,
    riskTitle: riskTitle,
    coverageCaption: coverageCaption,
    differsLink: differsLink,
  };
})();
