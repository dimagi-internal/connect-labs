/* What a scenario is and where its numbers come from, for a person reading the Workspace.
 *
 * `facts` is the card under the title: the programme(s) by name, the countries, the grain, then each area of the
 * cost-effectiveness analysis (Baseline, Counterfactual, Effectiveness, Cost, Other) as the server describes it
 * (`r.description`, describe.py), and the model version. `panel` is "Where these numbers come from": the programme's own assumptions (value and
 * source, with what this scenario changes), every baseline input behind each place (value, source, release, method),
 * the bracket of other published estimates, and where the counts of people come from. Every figure is the API's
 * (`market_of`) or the page's (`scenario-data`); this only says them. */
(function () {
  'use strict';
  var U = window.EffUI;

  //: The groups of a programme's inputs that decide its numbers (the rest are GiveWell's fixed adjustments).
  var KEY_GROUPS = ['cost', 'effectiveness', 'baseline'];

  function programmeName(D, m) {
    var meta = (D.models || {})[m] || {};
    return String(meta.label || m.toUpperCase()).replace(/^Connect /, '');
  }

  function programmes(r, D) {
    return (r.models || []).map(function (m) {
      return programmeName(D, m.model);
    });
  }

  function countryNames(r) {
    var seen = {};
    (r.models || []).forEach(function (m) {
      (m.rows || []).forEach(function (x) {
        seen[x.country] = true;
      });
    });
    return Object.keys(seen).sort();
  }

  // The mortality baseline in words: the first programme's judgement (they share one setting). Where every place's
  // baseline input is the model's own figure (risk by place off), that is what the numbers rest on, so say it.
  function baseline(r) {
    var inputs = [];
    (r.models || []).forEach(function (m) {
      (m.rows || []).forEach(function (x) {
        inputs = inputs.concat(x.baseline_inputs || []);
      });
    });
    if (
      inputs.length &&
      inputs.every(function (i) {
        return i.method === 'model';
      })
    )
      return inputs[0].how || 'the model’s own figure in every place';
    var j = (r.models || [])
      .map(function (m) {
        return m.judgement;
      })
      .filter(Boolean)[0];
    return j && j.baseline ? j.baseline : null;
  }

  function version(D) {
    var v = D.model_version || {};
    return (
      (v.label || 'Live models') +
      (v.commit
        ? ' (connect-cea-models @ ' + String(v.commit).slice(0, 7) + ')'
        : '')
    );
  }

  // One CEA area's line: the values that matter there that this scenario leaves alone, then what it changes.
  function areaLine(a) {
    return (a.reads || [])
      .map(function (x) {
        return (
          x.label +
          ': ' +
          x.value +
          (x.model_value ? ' (model: ' + x.model_value + ')' : '')
        );
      })
      .join('; ');
  }

  // [label, value] pairs: what the scenario is, read from the server's one description of it (`r.description`,
  // describe.py): the programme(s), the places, then each area of the cost-effectiveness analysis in order.
  function facts(r, D) {
    var d = r.description || {};
    var pl = d.places || {};
    var names = (pl.countries || []).length ? pl.countries : countryNames(r);
    var n = pl.count != null ? pl.count : names.length;
    var asked = (r.selection || {}).places_asked;
    var out = [
      [
        (d.programmes || []).length > 1 ? 'Programmes' : 'Programme',
        d.programmes_text || programmes(r, D).join(' + '),
      ],
      [
        'Countries',
        n +
          // regions chosen within a country are named as every page names a place set (place_set / AreaPicker)
          (asked && asked.regions && asked.regions.length
            ? ': ' + asked.text
            : names.length && names.length <= 15
              ? ': ' + names.join(', ')
              : ''),
      ],
      [
        'Places',
        (pl.places != null ? pl.places + ' ' : '') +
          (pl.grain_text || 'whole countries'),
      ],
    ];
    (d.areas || []).forEach(function (a) {
      var line = areaLine(a);
      if (line) out.push([a.title, line]);
    });
    var plan = (d.plan || {}).changes || [];
    if (plan.length)
      out.push([
        'Plan',
        plan
          .map(function (x) {
            return x.label + ': ' + x.value;
          })
          .join('; '),
      ]);
    out.push(['Models', version(D)]);
    return out;
  }

  function changedCount(r) {
    var n = 0;
    (r.models || []).forEach(function (m) {
      n += Object.keys(m.overrides || {}).length;
    });
    return n;
  }

  // The panel's one-line summary, shown while it is closed.
  function summaryLine(r, D) {
    var b = baseline(r);
    var n = changedCount(r);
    return [
      'Mortality: ' + (b || 'the models’ own figures'),
      'programme assumptions: the models’ own' +
        (n ? ', ' + n + ' changed in this scenario' : ''),
      'counts: ' + ((D.counts || {}).short || 'WorldPop'),
    ].join('; ');
  }

  function inputsOf(D, m) {
    var by = {};
    (((D.models || {})[m] || {}).inputs || []).forEach(function (i) {
      by[i.key] = i;
    });
    return by;
  }

  function show(v, i) {
    if (v == null || v === '') return '–';
    var n = Number(v);
    if (isNaN(n)) return String(v);
    return U.fmt(n, i && i.format);
  }

  // The programme's own assumptions that decide its numbers: [label, model value, this scenario, source].
  function assumptions(r, D, m) {
    var model = (r.models || []).filter(function (x) {
      return x.model === m;
    })[0];
    var over = (model && model.overrides) || {};
    return (((D.models || {})[m] || {}).inputs || [])
      .filter(function (i) {
        return KEY_GROUPS.indexOf(i.group) >= 0 || i.key in over;
      })
      .map(function (i) {
        return [
          i.label,
          show(i.value, i),
          i.key in over ? show(over[i.key], i) : '',
          i.where || '',
        ];
      });
  }

  // Every baseline input behind each place: [place, input, value, source, release, method, how].
  function placeInputs(r, D) {
    var out = [];
    (r.models || []).forEach(function (m) {
      var labels = inputsOf(D, m.model);
      (m.rows || []).forEach(function (x) {
        (x.baseline_inputs || []).forEach(function (bi) {
          var meta = labels[bi.key];
          out.push([
            (r.models.length > 1 ? programmeName(D, m.model) + ' · ' : '') +
              (x.name === x.country ? x.name : x.name + ', ' + x.country),
            meta ? meta.label : bi.key,
            show(bi.value, meta),
            bi.source || '',
            bi.release || '',
            bi.method || '',
            bi.how || '',
          ]);
        });
      });
    });
    return out;
  }

  // Each place's bracket of other published estimates, where Labs holds some: [place, text].
  function brackets(r) {
    var out = [];
    (r.models || []).forEach(function (m) {
      (m.rows || []).forEach(function (x) {
        var t = x.source_bracket && x.source_bracket.text;
        if (t) out.push([x.name, t]);
      });
    });
    return out;
  }

  // What the counts rest on, and the places whose counts are less sure.
  function countNotes(r, D) {
    var c = D.counts || {};
    var lines = [];
    var measures = {};
    (r.models || []).forEach(function (m) {
      var bm = (c.by_model || {})[m.model];
      if (bm) measures[bm.measure] = true;
    });
    if (c.people) lines.push(c.people);
    if ((measures.births || measures.births_lbw) && c.births)
      lines.push(c.births);
    if (measures.births_lbw && c.lbw) lines.push(c.lbw);
    (r.models || []).forEach(function (m) {
      var bm = (c.by_model || {})[m.model];
      if (bm)
        lines.push(
          programmeName(D, m.model) +
            ' counts ' +
            bm.noun +
            ' (' +
            bm.label +
            ').',
        );
    });
    var proxy = [],
      off = [];
    (r.models || []).forEach(function (m) {
      (m.rows || []).forEach(function (x) {
        if (x.regional_proxy && proxy.indexOf(x.country) < 0)
          proxy.push(x.country);
        if (x.births_off && off.indexOf(x.country) < 0)
          off.push(
            x.country +
              (x.births_vs_wpp != null
                ? ' (' + Math.round(x.births_vs_wpp * 100) + '% of the UN’s)'
                : ''),
          );
      });
    });
    var lbw = (r.models || []).some(function (m) {
      return (
        (((D.counts || {}).by_model || {})[m.model] || {}).measure ===
        'births_lbw'
      );
    });
    if (lbw)
      lines.push(
        proxy.length
          ? 'Using a regional low-birthweight rate (no national one): ' +
              proxy.join(', ') +
              '.'
          : 'Every country here has its own national low-birthweight rate.',
      );
    if (off.length)
      lines.push(
        'Births more than 15% from the UN’s, so their counts are less sure: ' +
          off.join(', ') +
          '.',
      );
    return lines;
  }

  function table(head, rows) {
    var h = U.h;
    return h('div', { class: 'scroll' }, [
      h('table', { class: 'prov-table' }, [
        h('thead', {}, [
          h(
            'tr',
            {},
            head.map(function (t) {
              return h('th', { text: t });
            }),
          ),
        ]),
        h(
          'tbody',
          {},
          rows.map(function (row) {
            return h(
              'tr',
              {},
              row.map(function (c) {
                return h('td', { text: c });
              }),
            );
          }),
        ),
      ]),
    ]);
  }

  function drawFacts(el, r, D) {
    if (!el) return;
    var h = U.h;
    U.put(el, [
      h(
        'dl',
        { class: 'facts', 'data-testid': 'scenario-facts' },
        facts(r, D).reduce(function (acc, f) {
          return acc.concat([h('dt', { text: f[0] }), h('dd', { text: f[1] })]);
        }, []),
      ),
    ]);
  }

  function drawPanel(el, r, D) {
    if (!el) return;
    var h = U.h;
    var open = el.open;
    var kids = [
      h('summary', {}, [
        h('b', { text: 'Where these numbers come from' }),
        h('span', {
          class: 'muted prov-line',
          text: ' · ' + summaryLine(r, D),
        }),
      ]),
      h('h3', { text: 'The programme’s own assumptions' }),
    ];
    (r.models || []).forEach(function (m) {
      kids.push(
        h('h4', { text: programmeName(D, m.model) }),
        table(
          ['Assumption', 'The model’s value', 'This scenario', 'Source'],
          assumptions(r, D, m.model),
        ),
        h('p', { class: 'muted' }, [
          'Dials in this scenario: reach ' +
            ((m.dials || {}).reach != null ? m.dials.reach + '%' : '–') +
            ' of the people it can reach, effect ' +
            ((m.dials || {}).effect != null ? m.dials.effect + '%' : '–') +
            ' of the model’s. ',
          h('a', {
            href: D.models_url + '?model=' + encodeURIComponent(m.model),
            text:
              'Every input of ' +
              programmeName(D, m.model) +
              ' on the models page →',
          }),
        ]),
      );
    });
    var pi = placeInputs(r, D);
    kids.push(
      h('h3', { text: 'Behind each place' }),
      pi.length
        ? table(
            ['Place', 'Input', 'Value', 'Source', 'Release', 'Method', 'How'],
            pi,
          )
        : h('p', {
            class: 'muted',
            text: 'No place-level inputs: every place uses the model’s own figures.',
          }),
    );
    var br = brackets(r);
    if (br.length)
      kids.push(
        h('h4', { text: 'Other published estimates' }),
        h(
          'ul',
          {},
          br.map(function (b) {
            return h('li', { text: b[0] + ': ' + b[1] });
          }),
        ),
      );
    kids.push(
      h('h3', { text: 'Where the counts come from' }),
      h(
        'ul',
        {},
        countNotes(r, D).map(function (t) {
          return h('li', { text: t });
        }),
      ),
    );
    U.put(el, kids);
    el.open = open;
  }

  window.EffProvenance = {
    facts: facts,
    areaLine: areaLine,
    summaryLine: summaryLine,
    assumptions: assumptions,
    placeInputs: placeInputs,
    brackets: brackets,
    countNotes: countNotes,
    programmes: programmes,
    drawFacts: drawFacts,
    drawPanel: drawPanel,
  };
})();
