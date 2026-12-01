/* Stances, the data-source policy and the stated range, on a page (effectiveness/stances.py, sources.py, ranges.py).
 *
 * The panel lists each judgement call that applies across models: what it does, the choice now, the alternatives with
 * their effect on each model's own headline, and who raised and decided it. A change is written to the scenario by
 * its link key (`st.<key>`, `source`, `range`, `place_risk`) through `scn.apply`, as the agent and a pasted link do,
 * so the page's link and a saved scenario keep it. The pure helpers (`rangeText`, `spreadLines`, `used`) are what the
 * results view and the workspace's place detail call. */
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

  // A row's result under each source Labs holds for it, the model's own first.
  function spreadLines(row) {
    return (row.source_spread || []).map(function (s) {
      return (
        s.short +
        (s.release && s.source !== 'default' ? ' (' + s.release + ')' : '') +
        ': ' +
        s.value.toFixed(1) +
        ' → ' +
        mult(s.multiple) +
        (s.exact ? '' : ' (at its country’s figures)')
      );
    });
  }

  // The stances a payload's scenario uses, as one line, or the models as published.
  function used(payload) {
    var u = ((payload || {}).stances || {}).used || [];
    return u.length
      ? 'Stances: ' + u.join('; ')
      : 'Stances: the models as published';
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

  // The panel: `scn` is the page's scenario (scenario.js), or null for a read-only panel (the Models page).
  function mount(el, scn) {
    function set(key, value, isDefault) {
      var patch = {};
      patch[key] = isDefault ? null : value;
      scn.apply(patch);
    }

    function select(stance) {
      var s = h(
        'select',
        { disabled: !scn, 'aria-label': stance.label },
        stance.options.map(function (o) {
          var eff = effectText(stance, o.key);
          return h('option', {
            value: o.key,
            selected: o.key === stance.current,
            text:
              o.label +
              (o.key === stance.default ? ' (default)' : '') +
              (eff && o.key !== stance.default ? ' · ' + eff : ''),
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
        var opt = st.options.filter(function (o) {
          return o.key === st.current;
        })[0];
        kids.push(
          h('div', { class: 'stance' + (st.changed ? ' changed' : '') }, [
            h('label', {}, [h('b', { text: st.label }), ' ', select(st)]),
            h('div', { class: 'muted', text: st.what }),
            opt && opt.note
              ? h('div', { class: 'muted', text: opt.note })
              : null,
            h('div', {
              class: 'muted small',
              text: 'Raised: ' + st.raised + '. Decided: ' + st.decided,
            }),
          ]),
        );
        if (st.key === 'later' && st.current === 'richmond' && scn) {
          var rep = h('input', {
            type: 'number',
            min: '0',
            max: '1',
            step: '0.05',
            value: String(info.repeat_enrol.value),
          });
          rep.addEventListener('change', function () {
            set(
              info.repeat_enrol.link_key,
              rep.value,
              Number(rep.value) === info.repeat_enrol.default,
            );
          });
          kids.push(
            h('label', { class: 'stance sub' }, [
              'Share of mothers Connect would enrol again ',
              rep,
            ]),
          );
        }
      });
      var src = h(
        'select',
        { disabled: !scn, 'aria-label': 'Data source' },
        info.source.choices.map(function (c) {
          return h('option', {
            value: c.key,
            selected: c.key === info.source.current,
            text: c.label + (c.key === 'default' ? ' (default)' : ''),
          });
        }),
      );
      src.addEventListener('change', function () {
        set('source', src.value, src.value === 'default');
      });
      kids.push(
        h(
          'div',
          {
            class:
              'stance' + (info.source.current !== 'default' ? ' changed' : ''),
          },
          [
            h('label', {}, [h('b', { text: 'Data source' }), ' ', src]),
            h('div', {
              class: 'muted',
              text:
                'Which published figure a place’s input rests on (today: ' +
                Object.keys(info.source.inputs)
                  .map(function (m) {
                    return (
                      m.toUpperCase() + ' ' + info.source.inputs[m].join(', ')
                    );
                  })
                  .join('; ') +
                '). Where a source has no figure for a place, the model’s stands.',
            }),
          ],
        ),
      );
      var pct = h('input', {
        type: 'number',
        min: '0',
        max: '90',
        step: '5',
        value: String(info.range.pct),
        disabled: !scn,
      });
      pct.addEventListener('change', function () {
        set('range', pct.value, Number(pct.value) === info.range.default);
      });
      kids.push(
        h('div', { class: 'stance' }, [
          h('label', {}, [h('b', { text: 'Stated range ±' }), pct, '%']),
          h('div', {
            class: 'muted',
            text: 'Cost, baseline and effect each ±X% at once (agreed 11 Nov 2026); MBW’s range is downside only. Shown beside every result.',
          }),
        ]),
      );
      if (scn && info.used && info.used.length) {
        var reset = h('button', {
          type: 'button',
          class: 'btn',
          text: 'Back to the models’ own stances',
        });
        reset.addEventListener('click', function () {
          var patch = {};
          info.stances.forEach(function (st) {
            patch[st.link_key] = null;
          });
          patch[info.repeat_enrol.link_key] = null;
          patch.source = null;
          patch.range = null;
          scn.apply(patch);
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
                h('span', { text: 'now ' + mult(r.multiple) }),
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
          text: 'Each place’s multiple under every published figure Labs holds for its inputs (one figure changed, all else as this scenario has it).',
        }),
      ].concat(lines.slice(0, 60)),
    );
  }

  window.EffStances = {
    mount: mount,
    drawSpread: drawSpread,
    rangeText: rangeText,
    spreadLines: spreadLines,
    used: used,
    effectText: effectText,
  };
})();
