/* Stances, the baseline method and the stated range, on a page (effectiveness/stances.py, sources.py, ranges.py).
 *
 * The panel lists each judgement call that applies across models: what it does, the choice now, the alternatives with
 * their effect on each model's own headline, and who raised and decided it. A change is written to the scenario by
 * its link key (`st.<key>`, `baseline_method` / `sources` / `baseline_year`, `range`, `place_risk`) through
 * `scn.apply`, as the agent and a pasted link do, so the page's link and a saved scenario keep it. The pure helpers
 * (`rangeText`, `spreadLines`, `bracketText`, `used`, `baselinePatch`) are what the results view and the workspace's
 * place detail call. */
(function () {
  'use strict';
  var UI = window.EffUI;
  var h = UI.h,
    put = UI.put;

  function mult(v) {
    return v == null ? '–' : v.toFixed(1) + 'x';
  }

  // "range 5.3x to 18x": one result's stated range, in the format of its point.
  function rangeText(b, fmt) {
    if (!b || b.low == null) return '';
    fmt = fmt || mult;
    return 'range ' + fmt(b.low) + ' to ' + fmt(b.high);
  }

  // A row's result under each published source Labs holds for it, the UN estimate first.
  function spreadLines(row) {
    return (row.source_spread || []).map(function (s) {
      var vals = s.values
        ? Object.keys(s.values)
            .map(function (k) {
              return (
                (Object.keys(s.values).length > 1 ? k + ' ' : '') +
                s.values[k].toFixed(1)
              );
            })
            .join(', ')
        : s.value.toFixed(1);
      return (
        s.short +
        (s.release && s.release !== s.short ? ' (' + s.release + ')' : '') +
        ': ' +
        vals +
        ' → ' +
        mult(s.multiple) +
        (s.multiple_low != null
          ? ' (' + mult(s.multiple_low) + ' to ' + mult(s.multiple_high) + ')'
          : '') +
        (s.superseded ? ' · superseded, not in the range' : '') +
        (s.shown_only ? ' · same lineage as the UN estimate' : '') +
        (s.exact === false ? ' (at its country’s figures)' : '')
      );
    });
  }

  // "9.9x using the UN estimate (IGME 2024). Other published estimates give 4.8x to 9.3x." (judgement._bracket)
  function bracketText(row) {
    return (row && row.source_bracket && row.source_bracket.text) || '';
  }

  // The link patch for one of the Baseline control's choices: every key set or cleared, so choices never mix.
  function baselinePatch(choice) {
    var p = choice.params || {};
    return {
      baseline_method: p.baseline_method || null,
      sources: p.sources || null,
      baseline_year: p.baseline_year || null,
      source: null,
    };
  }

  // The stances a payload's scenario uses, as one line, or the models as published.
  function used(payload) {
    var u = ((payload || {}).stances || {}).used || [];
    return u.length
      ? 'Stances: ' + u.join('; ')
      : 'Stances: the models as published';
  }

  // One option as the menu says it: its label, "(default)" on the model's own, and otherwise its effect, or, for a
  // fixed alternative the vendored model has since adopted (same_as_model), that choosing it changes nothing.
  function optionText(stance, o) {
    if (o.key === stance.default) return o.label + ' (default)';
    if (o.same_as_model) return o.label + ' · the model now uses this';
    var eff = effectText(stance, o.key);
    return o.label + (eff ? ' · ' + eff : '');
  }

  function effectText(stance, optionKey) {
    var parts = [];
    Object.keys(stance.effects || {}).forEach(function (m) {
      var e = stance.effects[m].filter(function (r) {
        return r.option === optionKey;
      })[0];
      if (!e) return;
      if (e.per_place) parts.push(m.toUpperCase() + ' per place');
      else if (e.change_pct != null && Math.abs(e.change_pct) > 0.05)
        parts.push(
          m.toUpperCase() +
            ' ' +
            (e.change_pct > 0 ? '+' : '') +
            e.change_pct.toFixed(0) +
            '%',
        );
    });
    return parts.join(', ');
  }

  // One control per judgement call, for the Stances panel and for the settings rail (rail.js), which puts each in its
  // CEA area. `scn` is the page's scenario, or null for read-only controls (the Models page). Each control carries
  // `data-control` set to its link key, so a line that describes it can find it.
  function controls(scn) {
    function set(key, value, isDefault) {
      var patch = {};
      patch[key] = isDefault ? null : value;
      scn.apply(patch);
    }

    function select(stance) {
      var s = h(
        'select',
        {
          disabled: !scn,
          'aria-label': stance.label,
          'data-control': stance.link_key,
        },
        stance.options.map(function (o) {
          return h('option', {
            value: o.key,
            selected: o.key === stance.current,
            text: optionText(stance, o),
          });
        }),
      );
      s.addEventListener('change', function () {
        var v = s.value;
        if (stance.link_key === 'place_risk')
          set('place_risk', '0', v === stance.default);
        else set(stance.link_key, v, v === stance.default);
      });
      return s;
    }

    // One stance: its choice, what it does, the chosen option's note, and who raised and decided it.
    function stance(st) {
      var opt = st.options.filter(function (o) {
        return o.key === st.current;
      })[0];
      return h('div', { class: 'stance' + (st.changed ? ' changed' : '') }, [
        h('label', {}, [h('b', { text: st.label }), ' ', select(st)]),
        h('div', { class: 'muted', text: st.what }),
        // the chosen option's note, and who raised and decided it: there for whoever asks, not in the way
        h('details', { class: 'why' }, [
          h('summary', { text: 'Who decided' }),
          opt && opt.note ? h('div', { class: 'muted', text: opt.note }) : null,
          h('div', {
            class: 'muted small',
            text: 'Raised: ' + st.raised + '. Decided: ' + st.decided,
          }),
        ]),
      ]);
    }

    // MBW's later children by Richmond's rule: how many mothers Connect would enrol again (only while that rule is on).
    function repeat(info) {
      var later = (info.stances || []).filter(function (st) {
        return st.key === 'later';
      })[0];
      if (!scn || !later || later.current !== 'richmond') return null;
      var rep = h('input', {
        type: 'number',
        min: '0',
        max: '1',
        step: '0.05',
        value: String(info.repeat_enrol.value),
        'data-control': info.repeat_enrol.link_key,
      });
      rep.addEventListener('change', function () {
        set(
          info.repeat_enrol.link_key,
          rep.value,
          Number(rep.value) === info.repeat_enrol.default,
        );
      });
      return h('label', { class: 'stance sub' }, [
        'Share of mothers Connect would enrol again ',
        rep,
      ]);
    }

    // The Baseline control: which published figures a place's mortality inputs rest on (sources.py, the methods
    // review of 2 Dec 2026). A link can name any method and sources; the control offers the review's six.
    function baseline(b) {
      if (!b) return null;
      var known = b.choices.some(function (c) {
        return c.key === b.current;
      });
      var opts = b.choices.map(function (c) {
        return h('option', {
          value: c.key,
          selected: c.key === b.current,
          text:
            c.label +
            (c.params && !Object.keys(c.params).length ? ' (default)' : ''),
        });
      });
      if (!known)
        opts.unshift(
          h('option', { value: b.current, selected: true, text: b.label }),
        );
      var sel = h(
        'select',
        {
          disabled: !scn,
          'aria-label': 'Mortality estimates',
          'data-control': 'baseline_method',
        },
        opts,
      );
      sel.addEventListener('change', function () {
        var c = b.choices.filter(function (x) {
          return x.key === sel.value;
        })[0];
        if (c) scn.apply(baselinePatch(c));
      });
      var year = null;
      if (b.method === 'projected' && scn) {
        year = h('input', {
          type: 'number',
          min: '2000',
          max: '2050',
          step: '1',
          value: String(b.baseline_year || ''),
          'aria-label': 'Carry to year',
          'data-control': 'baseline_year',
        });
        year.addEventListener('change', function () {
          scn.apply({ baseline_year: year.value || null });
        });
      }
      return h('div', { class: 'stance' + (b.default ? '' : ' changed') }, [
        h('label', {}, [h('b', { text: 'Mortality estimates' }), ' ', sel]),
        year
          ? h('label', { class: 'stance sub' }, ['Carry to year ', year])
          : null,
        h('div', {
          class: 'muted',
          text:
            'Which published figures a place’s mortality inputs rest on (' +
            Object.keys(b.inputs)
              .map(function (m) {
                return m.toUpperCase() + ': ' + b.inputs[m];
              })
              .join('; ') +
            '). Now: ' +
            b.label +
            '. Where a source has no figure for a place, the UN estimate stands and the place says so.',
        }),
        h('div', { class: 'muted small', text: b.not_moved }),
        h('div', { class: 'muted small', text: b.legacy_note }),
      ]);
    }

    // The stated range: ±X% on cost, baseline and effect at once.
    function range(info) {
      var pct = h('input', {
        type: 'number',
        min: '0',
        max: '90',
        step: '5',
        value: String(info.range.pct),
        disabled: !scn,
        'data-control': 'range',
      });
      pct.addEventListener('change', function () {
        set('range', pct.value, Number(pct.value) === info.range.default);
      });
      return h(
        'div',
        {
          class:
            'stance' +
            (Number(info.range.pct) !== Number(info.range.default)
              ? ' changed'
              : ''),
        },
        [
          h('label', {}, [h('b', { text: 'Stated range ±' }), pct, '%']),
          h('div', {
            class: 'muted',
            text: 'Cost, baseline and effect each ±X% at once (agreed 11 Nov 2026); MBW’s range is downside only. Shown beside every result.',
          }),
        ],
      );
    }

    // Every stance, the baseline method and the range back at the models' own (a link patch).
    function resetPatch(info) {
      var patch = {};
      (info.stances || []).forEach(function (st) {
        patch[st.link_key] = null;
      });
      patch[info.repeat_enrol.link_key] = null;
      patch.source = null;
      patch.baseline_method = null;
      patch.sources = null;
      patch.baseline_year = null;
      patch.range = null;
      return patch;
    }

    return {
      stance: stance,
      repeat: repeat,
      baseline: baseline,
      range: range,
      resetPatch: resetPatch,
    };
  }

  // The panel: `scn` is the page's scenario (scenario.js), or null for a read-only panel (the Models page).
  function mount(el, scn) {
    var C = controls(scn);
    function draw(info) {
      if (!info) return;
      var kids = [
        h('h2', { text: 'Stances' }),
        h('p', {
          class: 'muted',
          text: 'Judgement calls that apply across models. Every default is the models as published.',
        }),
        scn
          ? null
          : h('p', {
              class: 'muted',
              text: 'Shown here at each model’s own inputs, read-only: a scenario sets them on Market size and the Workspace.',
            }),
      ];
      info.stances.forEach(function (st) {
        if (!st.in_play) return;
        kids.push(C.stance(st));
        if (st.key === 'later') kids.push(C.repeat(info));
      });
      kids.push(C.baseline(info.baseline));
      kids.push(C.range(info));
      if (scn && info.used && info.used.length) {
        var reset = h('button', {
          type: 'button',
          class: 'btn',
          text: 'Back to the models’ own stances',
        });
        reset.addEventListener('click', function () {
          scn.apply(C.resetPatch(info));
        });
        kids.push(h('p', {}, [reset]));
      }
      put(el, kids);
    }
    return { draw: draw };
  }

  // A card listing each place's result under every source Labs holds (Market size).
  function drawSpread(el, payload) {
    var lines = [];
    (payload.models || []).forEach(function (m) {
      m.rows.forEach(function (r) {
        if (r.source_spread && r.source_spread.length)
          lines.push(
            h(
              'div',
              { class: 'mline' },
              [
                h('b', { text: r.name + ' · ' + m.model.toUpperCase() }),
                h('span', {
                  text: bracketText(r) || 'now ' + mult(r.multiple),
                }),
              ].concat(
                spreadLines(r).map(function (t) {
                  return h('span', { class: 'muted', text: t });
                }),
              ),
            ),
          );
      });
    });
    el.hidden = !lines.length;
    if (!lines.length) return;
    put(
      el,
      [
        h('h2', { text: 'Source spread' }),
        h('p', {
          class: 'muted',
          text: 'Each place’s multiple under every published source Labs holds for its mortality inputs (that source’s matched set, all else as this scenario has it). A superseded release is shown but kept out of the range; WHO GHE is CA CODE’s older vintage, shown beside, never a separate vote.',
        }),
      ].concat(lines.slice(0, 60)),
    );
  }

  // The Models page: each country at its own figures, its result under each published source (judgement.country_rows).
  function drawCountries(el, rows, model) {
    if (!el) return;
    var shown = (rows || []).filter(function (r) {
      return r.source_spread && r.source_spread.length;
    });
    el.hidden = !shown.length;
    if (!shown.length) return;
    put(
      el,
      [
        h('h2', { text: 'Source spread by country' }),
        h('p', {
          class: 'muted',
          text:
            (model || '').toUpperCase() +
            ' at each country’s own figures, under each published source Labs holds.',
        }),
      ].concat(
        shown.map(function (r) {
          return h(
            'div',
            { class: 'mline' },
            [
              h('b', { text: r.name }),
              h('span', { text: bracketText(r) }),
            ].concat(
              spreadLines(r).map(function (t) {
                return h('span', { class: 'muted', text: t });
              }),
            ),
          );
        }),
      ),
    );
  }

  window.EffStances = {
    mount: mount,
    controls: controls,
    drawSpread: drawSpread,
    drawCountries: drawCountries,
    bracketText: bracketText,
    baselinePatch: baselinePatch,
    rangeText: rangeText,
    spreadLines: spreadLines,
    used: used,
    effectText: effectText,
    optionText: optionText,
  };
})();
