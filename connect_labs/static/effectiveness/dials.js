/* The scenario's controls: which programmes, where, how many people, the bar, three dials per programme, and every
 * assumption behind them.
 *
 * Shared by Market size and the workspace, so the controls are the same and a change on one page is the same change on
 * the next. `controls(scn, data)` gives one function per control; each draws a fresh control from the scenario's state
 * and changes the scenario (`EffScenario`) and nothing else. The settings rail (rail.js) decides which CEA area each
 * sits in. Every input, select and checkbox carries `data-control`: the link key it sets, so a line that describes a
 * setting can find its control. */
(function () {
  'use strict';
  var U = window.EffUI;
  var h = U.h,
    put = U.put;

  function field(label, control, hint) {
    return h('label', { class: 'f' }, [
      h('span', { text: label }),
      control,
      hint ? h('small', { class: 'hint', text: hint }) : null,
    ]);
  }

  function number(value, on, attrs) {
    var el = h(
      'input',
      Object.assign(
        { type: 'number', step: 'any', value: String(value) },
        attrs,
      ),
    );
    el.addEventListener('input', function () {
      var v = parseFloat(el.value);
      if (!isNaN(v)) on(v, el);
    });
    return el;
  }

  // A number that may be left blank: blank calls `clear`.
  function optional(value, on, clear, attrs) {
    var el = number(value == null ? '' : value, on, attrs);
    el.addEventListener('input', function () {
      if (el.value.trim() === '') clear();
    });
    return el;
  }

  function controls(scn, data) {
    var s = scn.state;
    var EVERYWHERE = window.EffScenario.EVERYWHERE;

    // ---- programmes
    function models() {
      return h(
        'div',
        { class: 'models' },
        Object.keys(data.models).map(function (k) {
          var on = s.models.indexOf(k) >= 0;
          var box = h('input', {
            type: 'checkbox',
            checked: on ? true : null,
            'data-control': 'models',
            value: k,
          });
          box.addEventListener('change', function () {
            scn.toggleModel(k, box.checked);
            // The last programme cannot be switched off: put the box back.
            box.checked = s.models.indexOf(k) >= 0;
          });
          return h('label', { class: 'mchip' + (on ? ' on' : '') }, [
            box,
            h('span', {}, [data.models[k].label]),
          ]);
        }),
      );
    }

    // ---- places
    // Which countries, and which regions within a country: Labs' shared area picker (static/labs/area_picker.js) where
    // the page loads it and says what it may offer (`data.area_picker`), else the ISO codes typed in.
    function where() {
      var cfg = data.area_picker;
      if (cfg && window.AreaPicker) {
        var box = h('div', {
          'data-testid': 'scn-area-picker',
          'data-control': 'iso',
        });
        window.AreaPicker.create({
          mode: 'list',
          el: box,
          countries: cfg.countries,
          regions: true,
          urls: { regions: cfg.regions_url },
          allText: cfg.all_text,
          value: scn.places(),
          onChange: function (value) {
            scn.setPlaces(value);
          },
        });
        return h('div', { class: 'f' }, [
          h('span', { text: 'Countries and regions' }),
          box,
          h('small', {
            class: 'hint',
            text: 'None for all of Africa. Choose regions to size only those in a country.',
          }),
        ]);
      }
      var iso = h('input', {
        type: 'text',
        value: s.iso,
        placeholder: 'NGA, NER, TCD',
        'data-control': 'iso',
      });
      iso.addEventListener('input', function () {
        scn.set({ iso: iso.value });
      });
      return field('Countries (ISO codes, blank for all Africa)', iso);
    }

    // Choose places by burden: an indicator, and the level a place must reach on it.
    function burden() {
      var ind = h(
        'select',
        { 'data-control': 'indicator' },
        data.indicators.map(function (i) {
          return h('option', {
            value: i.key,
            text: i.label,
            selected: i.key === s.indicator ? true : null,
          });
        }),
      );
      ind.value = s.indicator;
      var thrInput = number(
        s.threshold == null ? '' : s.threshold,
        function (v) {
          scn.set({ threshold: v });
        },
        { 'data-control': 'threshold' },
      );
      var thr = field('At least', thrInput);
      thr.hidden = s.indicator === EVERYWHERE;
      ind.addEventListener('change', function () {
        scn.setIndicator(ind.value);
        thr.hidden = s.indicator === EVERYWHERE;
        thrInput.value = s.threshold == null ? '' : String(s.threshold);
      });
      return h('div', {}, [
        field(
          'Choose places by burden',
          ind,
          'Everywhere keeps every place; an indicator keeps the places at or above a level.',
        ),
        thr,
      ]);
    }

    // Countries are what the models hold figures for; territories (states and provinces) are where the best places show.
    var GRAIN_LABEL = { country: 'Countries', territory: 'Territories' };
    function grain() {
      var box = h('div', { class: 'seg' });
      function draw() {
        put(
          box,
          data.grains.map(function (g) {
            var b = h('button', {
              type: 'button',
              class: 'btn' + (g === s.grain ? ' on' : ''),
              text: GRAIN_LABEL[g],
              'data-control': 'grain',
              'aria-pressed': g === s.grain ? 'true' : 'false',
            });
            b.addEventListener('click', function () {
              if (s.grain !== g) {
                scn.setGrain(g);
                draw();
              }
            });
            return b;
          }),
        );
      }
      draw();
      return h('div', { class: 'f' }, [h('span', { text: 'Grain' }), box]);
    }

    // ---- the plan
    function target() {
      var noun = data.models[s.models[0]].noun;
      return field(
        'People to reach' +
          (s.models.length > 1 ? ' (each programme, in its own unit)' : ''),
        optional(
          s.target,
          function (v) {
            scn.setTarget(v);
          },
          function () {
            scn.setTarget(null);
          },
          {
            min: '0',
            placeholder: 'everyone it can reach',
            'data-control': 'target',
          },
        ),
        noun +
          '. Leave blank for everyone it can reach; give a number and the best places are filled first.',
      );
    }

    // A dollar target (effectiveness.budget): the same plan, filled until the spend reaches it.
    function budget() {
      return field(
        'Dollars a year to spend' +
          (s.models.length > 1 ? ' (each programme)' : ''),
        optional(
          s.budget,
          function (v) {
            scn.setLimit('budget', v);
          },
          function () {
            scn.setLimit('budget', null);
          },
          { min: '0', placeholder: 'no budget', 'data-control': 'budget' },
        ),
        'A budget, e.g. 100000000 for $100M. The best places are filled first, in the same order and limits as the people plan, until the spend reaches it; with a people target too, whichever comes first.',
      );
    }

    function limit(key, label, hint, attrs) {
      return field(
        label,
        optional(
          s[key],
          function (v) {
            scn.setLimit(key, key === 'max_countries' ? Math.floor(v) : v);
          },
          function () {
            scn.setLimit(key, null);
          },
          Object.assign({ min: '0', 'data-control': key }, attrs),
        ),
        hint,
      );
    }

    function minPlace() {
      return limit(
        'min_place',
        'Smallest place worth working in (people it can give)',
        'A place that can give fewer is left out of the plan.',
        { placeholder: 'no minimum' },
      );
    }

    function maxCountries() {
      return limit(
        'max_countries',
        'Most countries',
        'Keeps to the countries the best plan leans on most; the plan says how many it takes to reach the target at all.',
        { min: '1', step: '1', placeholder: 'no limit' },
      );
    }

    // One control per ceiling the page was given (`data.caps`, from scenario.CAPS).
    function caps() {
      var list = data.caps || [];
      if (!list.length) return null;
      return h(
        'div',
        {},
        list.map(function (c) {
          return limit(
            c.key,
            c.label + ' (' + c.unit + ')',
            c.hint + ' A multiple is never changed by it.',
            { placeholder: 'no ceiling' },
          );
        }),
      );
    }

    // ---- baseline
    // Only a programme whose baseline risk can be scaled to the place has this switch (Kangaroo Care).
    function risk() {
      var scaled = s.models.filter(function (m) {
        return data.place_risk[m];
      });
      if (!scaled.length) return null;
      var r = data.place_risk[scaled[0]];
      var box = h('input', {
        type: 'checkbox',
        checked: s.place_risk ? true : null,
        'data-control': 'place_risk',
      });
      box.addEventListener('change', function () {
        scn.setPlaceRisk(box.checked);
      });
      var input = data.models[scaled[0]].inputs.filter(function (i) {
        return i.key === r.input;
      })[0];
      return h('div', { class: 'choice' + (s.place_risk ? '' : ' changed') }, [
        h('label', { class: 'f chk' }, [
          box,
          ' Scale ' +
            data.models[scaled[0]].label +
            "'s baseline risk to each place's " +
            r.label,
        ]),
        h('small', {
          class: 'hint',
          text:
            'The model itself uses one figure for every place' +
            (input ? ' (' + String(Math.round(input.value * 100)) + '%)' : '') +
            '. Cost-effectiveness is proportional to it, so by default it is scaled to local ' +
            r.label +
            ": the published model's own figure where it sets the country (Nigeria, Liberia, Uganda), " +
            "otherwise 4 times newborn mortality. Switch off for the model's flat figures.",
        }),
      ]);
    }

    function trust() {
      return field(
        "Trust each place's own figures (%)",
        number(
          s.trust,
          function (v) {
            scn.setTrust(v);
          },
          { min: '0', max: '100', step: '5', 'data-control': 'trust' },
        ),
        "100 uses them fully. Lower pulls a territory toward its country's figure and a country toward the model's, " +
          'to see whether a plan survives noisy survey data. A plan also says how it holds up at 50.',
      );
    }

    // ---- cost
    function costBasis() {
      var box = h('input', {
        type: 'checkbox',
        checked: s.cost_basis === 'observed' ? true : null,
        'data-control': 'cost_basis',
      });
      box.addEventListener('change', function () {
        scn.setCostBasis(box.checked ? 'observed' : 'model');
      });
      return h('div', {}, [
        h('label', { class: 'f chk' }, [
          box,
          ' Price from delivered programmes where there are some',
        ]),
        h('small', {
          class: 'hint',
          text: "Moves a country's price per person toward what the opportunities delivered there cost, by how much delivery stands behind it (one opportunity counts a third, ten over 80%). Those are small early programmes, so read it as evidence, not a price. Off uses the model's own figure everywhere.",
        }),
      ]);
    }

    // ---- other
    function bar() {
      return field(
        "GiveWell's bar (x)",
        number(
          s.bar,
          function (v) {
            scn.set({ bar: v }, 'bar');
          },
          { 'data-control': 'bar' },
        ),
        'The multiple of GiveWell’s benchmark a place must reach to count as clearing it.',
      );
    }

    // ---- the dials: one knob, a row per programme in play
    function dial(knob) {
      var d = data.dials.filter(function (x) {
        return x.key === knob;
      })[0];
      if (!d) return null;
      return h(
        'div',
        { class: 'dials' },
        s.models.map(function (m) {
          var start = scn.dialDefault(m, d.key);
          var row = h('div', { class: 'ir' });
          var input = number(
            s.dials[m][d.key],
            function (v) {
              scn.setDial(m, d.key, v);
              row.classList.toggle('changed', v !== start);
            },
            { 'data-control': m + '_' + d.key, 'aria-label': d.label },
          );
          row.classList.toggle('changed', s.dials[m][d.key] !== start);
          put(row, [
            h('div', { title: d.hint }, [
              d.label +
                (s.models.length > 1 ? ' · ' + data.models[m].label : ''),
              h('small', {
                text:
                  d.unit +
                  (start !== d.default
                    ? ' · this programme starts at ' + start
                    : ''),
              }),
            ]),
            input,
          ]);
          return row;
        }),
      );
    }

    // ---- every assumption of one area, per programme: the model's value, and this scenario's
    function inputRow(model, i) {
      var over = s.inputs[model] || {};
      var row = h('div', {
        class: 'ir' + (over.hasOwnProperty(i.key) ? ' changed' : ''),
      });
      var cur = over.hasOwnProperty(i.key) ? over[i.key] : i.value;
      put(row, [
        h('div', {}, [i.label, h('small', { text: 'model: ' + i.value })]),
        number(
          cur,
          function (v) {
            scn.setInput(model, i.key, v, i.value);
            row.classList.toggle(
              'changed',
              (s.inputs[model] || {}).hasOwnProperty(i.key),
            );
          },
          { 'data-control': 'i.' + model + '.' + i.key, 'aria-label': i.label },
        ),
      ]);
      return row;
    }

    function inputs(group, title) {
      var kids = [];
      var changed = 0;
      s.models.forEach(function (k) {
        var m = data.models[k];
        var rows = m.inputs.filter(function (i) {
          return i.group === group;
        });
        if (!rows.length) return;
        if (s.models.length > 1)
          kids.push(h('div', { class: 'gt', text: m.label }));
        rows.forEach(function (i) {
          if ((s.inputs[k] || {}).hasOwnProperty(i.key)) changed++;
          kids.push(inputRow(k, i));
        });
      });
      if (!kids.length) return null;
      return h(
        'details',
        { class: 'mi', open: changed ? true : null, 'data-inputs': group },
        [
          h('summary', {
            text:
              'Every ' +
              String(title || group).toLowerCase() +
              ' input' +
              (changed ? ' (' + changed + ' changed)' : ''),
          }),
        ].concat(kids),
      );
    }

    return {
      models: models,
      where: where,
      burden: burden,
      grain: grain,
      target: target,
      budget: budget,
      min_place: minPlace,
      max_countries: maxCountries,
      caps: caps,
      risk: risk,
      trust: trust,
      cost_basis: costBasis,
      bar: bar,
      dial: dial,
      inputs: inputs,
    };
  }

  window.EffDials = { controls: controls, field: field };
})();
