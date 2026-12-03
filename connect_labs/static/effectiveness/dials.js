/* The scenario's controls: where, which programmes, how many people, the bar, three dials per programme, and every
 * assumption behind them.
 *
 * One panel, mounted by Market size and by the workspace, so the controls are the same and a change on one page is the
 * same change on the next. It changes the scenario (`EffScenario`) and draws nothing else. */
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

  function mount(root, scn, data) {
    var s = scn.state;
    var summary = h('p', { class: 'muted', css: { margin: '8px 0 0' } });
    var places = h('div');
    var grainBox = h('div', { class: 'seg' });
    var chips = h('div', { class: 'models' });
    var targetBox = h('div');
    var riskBox = h('div');
    var trustBox = h('div');
    var costBox = h('div');
    var dialsBox = h('div');
    var inputsBox = h('div');
    var EVERYWHERE = window.EffScenario.EVERYWHERE;

    // ---- where
    function drawPlaces() {
      var ind = h(
        'select',
        {},
        data.indicators.map(function (i) {
          return h('option', {
            value: i.key,
            text: i.label,
            selected: i.key === s.indicator ? true : null,
          });
        }),
      );
      ind.value = s.indicator;
      ind.addEventListener('change', function () {
        scn.setIndicator(ind.value);
        thr.hidden = s.indicator === EVERYWHERE;
        thrInput.value = s.threshold == null ? '' : String(s.threshold);
      });
      var thrInput = number(
        s.threshold == null ? '' : s.threshold,
        function (v) {
          scn.set({ threshold: v });
        },
      );
      var thr = field('Above', thrInput);
      thr.hidden = s.indicator === EVERYWHERE;
      put(places, [field('Where', ind), thr, wherePicker()]);
    }

    // Which countries, and which regions within a country: the shared area picker (static/labs/area_picker.js) where
    // the page loads it and says what it may offer (`data.area_picker`), else the ISO codes typed in.
    function wherePicker() {
      var cfg = data.area_picker;
      if (cfg && window.AreaPicker) {
        var box = h('div', { 'data-testid': 'scn-area-picker' });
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
      });
      iso.addEventListener('input', function () {
        scn.set({ iso: iso.value });
      });
      return field('Countries (ISO codes, blank for all Africa)', iso);
    }

    // Countries are what the models hold figures for; territories (states and provinces) are where the best places show.
    var GRAIN_LABEL = { country: 'Countries', territory: 'Territories' };
    function drawGrain() {
      put(
        grainBox,
        data.grains.map(function (g) {
          var b = h('button', {
            type: 'button',
            class: 'btn' + (g === s.grain ? ' on' : ''),
            text: GRAIN_LABEL[g],
          });
          b.addEventListener('click', function () {
            if (s.grain !== g) {
              scn.setGrain(g);
              drawGrain();
            }
          });
          return b;
        }),
      );
    }

    // ---- programmes, how many people, and each one's dials
    function drawChips() {
      put(
        chips,
        Object.keys(data.models).map(function (k) {
          var on = s.models.indexOf(k) >= 0;
          var box = h('input', {
            type: 'checkbox',
            checked: on ? true : null,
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

    function drawTarget() {
      var noun = data.models[s.models[0]].noun;
      var input = number(
        s.target == null ? '' : s.target,
        function (v) {
          scn.setTarget(v);
        },
        { min: '0', placeholder: 'everyone it can reach' },
      );
      input.addEventListener('input', function () {
        if (input.value.trim() === '') scn.setTarget(null);
      });
      // A dollar target (effectiveness.budget): the same plan, filled until the spend reaches it.
      var spend = number(
        s.budget == null ? '' : s.budget,
        function (v) {
          scn.setLimit('budget', v);
        },
        { min: '0', placeholder: 'no budget' },
      );
      spend.addEventListener('input', function () {
        if (spend.value.trim() === '') scn.setLimit('budget', null);
      });
      var small = number(
        s.min_place == null ? '' : s.min_place,
        function (v) {
          scn.setLimit('min_place', v);
        },
        { min: '0', placeholder: 'no minimum' },
      );
      small.addEventListener('input', function () {
        if (small.value.trim() === '') scn.setLimit('min_place', null);
      });
      var most = number(
        s.max_countries == null ? '' : s.max_countries,
        function (v) {
          scn.setLimit('max_countries', Math.floor(v));
        },
        { min: '1', step: '1', placeholder: 'no limit' },
      );
      most.addEventListener('input', function () {
        if (most.value.trim() === '') scn.setLimit('max_countries', null);
      });
      // One control per ceiling the page was given (`data.caps`, from scenario.CAPS).
      var caps = (data.caps || []).map(function (c) {
        var box = number(
          s[c.key] == null ? '' : s[c.key],
          function (v) {
            scn.setLimit(c.key, v);
          },
          { min: '0', placeholder: 'no ceiling' },
        );
        box.addEventListener('input', function () {
          if (box.value.trim() === '') scn.setLimit(c.key, null);
        });
        return field(
          c.label + ' (' + c.unit + ')',
          box,
          c.hint + ' A multiple is never changed by it.',
        );
      });
      put(targetBox, [
        field(
          'People to reach' +
            (s.models.length > 1 ? ' (each programme, in its own unit)' : ''),
          input,
          noun +
            '. Leave blank for everyone it can reach; give a number and the best places are filled first.',
        ),
        field(
          'Dollars a year to spend' +
            (s.models.length > 1 ? ' (each programme)' : ''),
          spend,
          'A budget, e.g. 100000000 for $100M. The best places are filled first, in the same order and limits as the people plan, until the spend reaches it; with a people target too, whichever comes first.',
        ),
        h(
          'details',
          {
            class: 'mi',
            open:
              s.min_place != null ||
              s.max_countries != null ||
              (data.caps || []).some(function (c) {
                return s[c.key] != null;
              })
                ? true
                : null,
          },
          [
            h('summary', { text: 'Plan limits' }),
            field(
              'Smallest place worth working in (people it can give)',
              small,
              'A place that can give fewer is left out of the plan.',
            ),
          ]
            .concat(caps)
            .concat([
              field(
                'Most countries',
                most,
                'Keeps to the countries the best plan leans on most; the plan says how many it takes to reach the target at all.',
              ),
            ]),
        ),
      ]);
    }

    // Only a programme whose baseline risk can be scaled to the place has this switch (Kangaroo Care).
    function drawRisk() {
      var scaled = s.models.filter(function (m) {
        return data.place_risk[m];
      });
      if (!scaled.length) return put(riskBox, []);
      var r = data.place_risk[scaled[0]];
      var box = h('input', {
        type: 'checkbox',
        checked: s.place_risk ? true : null,
      });
      box.addEventListener('change', function () {
        scn.setPlaceRisk(box.checked);
      });
      put(riskBox, [
        h('label', { class: 'f chk' }, [
          box,
          " Scale baseline risk to each place's " + r.label,
        ]),
        h('small', {
          class: 'hint',
          text:
            'The model itself uses one figure for every place (' +
            String(
              Math.round(
                data.models[scaled[0]].inputs.filter(function (i) {
                  return i.key === r.input;
                })[0].value * 100,
              ),
            ) +
            '%). Cost-effectiveness is proportional to it, so by default it is scaled to local ' +
            r.label +
            ", from the model's own country scenarios. Switch off for the model's flat figures.",
        }),
      ]);
    }

    function drawCost() {
      var box = h('input', {
        type: 'checkbox',
        checked: s.cost_basis === 'observed' ? true : null,
      });
      box.addEventListener('change', function () {
        scn.setCostBasis(box.checked ? 'observed' : 'model');
      });
      put(costBox, [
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

    function drawTrust() {
      var input = number(
        s.trust,
        function (v) {
          scn.setTrust(v);
        },
        { min: '0', max: '100', step: '5' },
      );
      put(trustBox, [
        field(
          "Trust each place's own figures (%)",
          input,
          "100 uses them fully. Lower pulls a territory toward its country's figure and a country toward the model's, " +
            'to see whether a plan survives noisy survey data. A plan also says how it holds up at 50.',
        ),
      ]);
    }

    function drawDials() {
      put(
        dialsBox,
        s.models.map(function (m) {
          return h(
            'div',
            { class: 'dials' },
            [h('div', { class: 'gt', text: data.models[m].label })].concat(
              data.dials.map(function (d) {
                var start = scn.dialDefault(m, d.key);
                var row = h('div', { class: 'ir' });
                var input = number(s.dials[m][d.key], function (v) {
                  scn.setDial(m, d.key, v);
                  row.classList.toggle('changed', v !== start);
                });
                row.classList.toggle('changed', s.dials[m][d.key] !== start);
                put(row, [
                  h('div', { title: d.hint }, [
                    d.label,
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
            ),
          );
        }),
      );
    }

    // ---- every assumption behind the dials, by the four questions that decide an answer
    function inputRow(model, i) {
      var over = s.overrides[model] || {};
      var row = h('div', {
        class: 'ir' + (over.hasOwnProperty(i.key) ? ' changed' : ''),
      });
      var cur = over.hasOwnProperty(i.key) ? over[i.key] : i.value;
      put(row, [
        h('div', {}, [i.label, h('small', { text: 'model: ' + i.value })]),
        number(cur, function (v) {
          scn.setInput(model, i.key, v, i.value);
          row.classList.toggle(
            'changed',
            (s.overrides[model] || {}).hasOwnProperty(i.key),
          );
        }),
      ]);
      return row;
    }

    function drawInputs() {
      put(
        inputsBox,
        s.models.map(function (k) {
          var m = data.models[k],
            kids = [h('summary', { text: m.label + ': all assumptions' })];
          data.blocks.forEach(function (b) {
            var rows = m.inputs.filter(function (i) {
              return i.group === b.key;
            });
            if (!rows.length) return;
            kids.push(h('div', { class: 'gt', text: b.title }));
            rows.forEach(function (i) {
              kids.push(inputRow(k, i));
            });
          });
          return h('details', { class: 'mi' }, kids);
        }),
      );
    }

    function drawSummary() {
      var c = scn.changes(),
        n = c.dials + c.assumptions;
      var kids = [
        n
          ? n +
            (n === 1 ? ' change' : ' changes') +
            ' from the models as published'
          : 'The models as published',
      ];
      if (n) {
        var undo = h('button', {
          type: 'button',
          class: 'btn',
          text: 'Reset',
          css: { marginLeft: '8px' },
        });
        undo.addEventListener('click', function () {
          scn.reset();
        });
        kids.push(undo);
      }
      put(summary, kids);
    }

    var barInput = number(s.bar, function (v) {
      scn.set({ bar: v }, 'bar');
    });
    function drawAll() {
      drawPlaces();
      drawGrain();
      drawChips();
      drawTarget();
      drawRisk();
      drawTrust();
      drawCost();
      drawDials();
      drawInputs();
      drawSummary();
      barInput.value = String(s.bar);
    }

    put(root, [
      h('h2', { text: 'Places' }),
      places,
      grainBox,
      h('h2', { text: 'Programmes', css: { marginTop: '16px' } }),
      chips,
      targetBox,
      riskBox,
      trustBox,
      costBox,
      h('h2', { text: 'Dials', css: { marginTop: '16px' } }),
      dialsBox,
      field("GiveWell's bar (x)", barInput),
      summary,
      inputsBox,
    ]);
    drawAll();
    scn.onChange(function (_, kind) {
      drawSummary();
      if (kind === 'models' || kind === 'reset') drawAll();
    });
  }

  window.EffDials = { mount: mount };
})();
