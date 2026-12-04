/* What a scenario is and where its numbers come from, for a person reading a scenario page (the Workspace, Market size).
 *
 * The summary card under the title says the scenario once, read-only, in the areas of the cost-effectiveness analysis:
 * the programme(s), the places (as Labs' area picker names a place set), then Baseline, Counterfactual, Effectiveness
 * and Cost, and Other and the Plan when they change anything, each with the values in force and what the scenario
 * changes from the model, as the server describes it (`r.description`, describe.py). Each line leads to its section of
 * the settings rail (rail.js), where it is changed; under each line a "sources" disclosure says where that area's
 * figures come from: the programme's own assumptions of the area (value, source, this scenario's change), every
 * baseline input behind each place and the bracket of other published estimates (Baseline), and where the counts of
 * people come from (Places). Every figure is the API's (`market_of`) or the page's (`scenario-data`); this only says
 * them. */
(function () {
  'use strict';
  var U = window.EffUI;

  //: The summary's lines, top to bottom; Other and the Plan only when the scenario changes something there.
  var LINES = [
    'programmes',
    'places',
    'baseline',
    'counterfactual',
    'effectiveness',
    'cost',
    'other',
    'plan',
  ];
  var ONLY_WHEN_CHANGED = { other: true, plan: true };

  function programmeName(D, m) {
    var meta = (D.models || {})[m] || {};
    return String(meta.label || m.toUpperCase()).replace(/^Connect /, '');
  }

  function programmes(r, D) {
    return (r.models || []).map(function (m) {
      return programmeName(D, m.model);
    });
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

  // The programme's own assumptions of one area (`group`), and any other this scenario changes: [label, model value,
  // this scenario, source]. Without a group, every assumption the page holds for it.
  function assumptions(r, D, m, group) {
    var model = (r.models || []).filter(function (x) {
      return x.model === m;
    })[0];
    var over = (model && model.overrides) || {};
    return (((D.models || {})[m] || {}).inputs || [])
      .filter(function (i) {
        return !group || i.group === group;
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

  function area(desc, key) {
    return (desc.areas || []).filter(function (a) {
      return a.key === key;
    })[0];
  }

  // The summary's lines: [{key, title, hint, reads, text}], `reads` as describe gives them (label, value, model_value,
  // changed, control). Programmes and Places are said in words of their own; each area by its reads.
  function summary(r, D) {
    var d = r.description || {};
    var pl = d.places || {};
    var out = [];
    LINES.forEach(function (key) {
      var line = { key: key, reads: [] };
      if (key === 'programmes') {
        line.title =
          (d.programmes || []).length > 1 ? 'Programmes' : 'Programme';
        line.text = d.programmes_text || programmes(r, D).join(' + ');
      } else if (key === 'places') {
        line.title = 'Places';
        var how =
          pl.how &&
          pl.how !== 'the countries named' &&
          pl.how !== 'every country with data'
            ? ', chosen ' + pl.how
            : '';
        line.text = (pl.text || '') + how;
      } else if (key === 'plan') {
        var plan = d.plan || {};
        line.title = plan.title || 'Plan';
        line.hint = plan.hint;
        line.reads = plan.changes || [];
      } else {
        var a = area(d, key);
        if (!a) return;
        line.title = a.title;
        line.hint = a.hint;
        line.reads = a.reads || [];
        line.changed = a.changed;
        if (!line.reads.length) line.text = 'the models’ own';
      }
      var changed = line.reads.some(function (x) {
        return x.changed;
      });
      if (ONLY_WHEN_CHANGED[key] && !changed) return;
      out.push(line);
    });
    return out;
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

  // Where one area's figures come from, or null when the area rests on nothing the page can show.
  function sources(key, r, D) {
    var h = U.h;
    var kids = [];
    if (key === 'places') {
      var notes = countNotes(r, D);
      if (notes.length)
        kids.push(
          h('h4', { text: 'Where the counts of people come from' }),
          h(
            'ul',
            {},
            notes.map(function (t) {
              return h('li', { text: t });
            }),
          ),
        );
    }
    if (
      ['baseline', 'counterfactual', 'effectiveness', 'cost'].indexOf(key) >= 0
    )
      (r.models || []).forEach(function (m) {
        var rows = assumptions(r, D, m.model, key);
        if (!rows.length) return;
        kids.push(
          h('h4', { text: programmeName(D, m.model) + ': the model’s own' }),
          table(
            ['Assumption', 'The model’s value', 'This scenario', 'Source'],
            rows,
          ),
          h('p', { class: 'muted' }, [
            h('a', {
              href: D.models_url + '?models=' + encodeURIComponent(m.model),
              text:
                'Every input of ' +
                programmeName(D, m.model) +
                ' on the Models page →',
            }),
          ]),
        );
      });
    if (key === 'baseline') {
      var pi = placeInputs(r, D);
      kids.push(
        h('h4', { text: 'Behind each place' }),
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
    }
    return kids.length ? kids : null;
  }

  // One read in the summary: a value the scenario leaves alone, or a change, highlighted, with the model's beside it,
  // that leads to its control.
  function readNode(x) {
    var h = U.h;
    if (!x.changed)
      return h('span', { class: 'read', text: x.label + ': ' + x.value });
    // an inline span acting as a button, so a long change wraps with the text around it (a button is a block)
    return h(
      'span',
      {
        role: 'button',
        tabindex: '0',
        class: 'read chg',
        'data-control': x.control || null,
        title: 'Change it in the settings',
      },
      [
        x.label + ': ',
        h('b', { text: x.value }),
        x.model_value
          ? h('span', {
              class: 'was',
              text: ' (model: ' + x.model_value + ')',
            })
          : null,
      ],
    );
  }

  // The summary card. opts: places (the place set as the area picker reads it, for its chips), onPick(area, control)
  // (a line was clicked: open that area's settings, at that control).
  function drawSummary(el, r, D, opts) {
    if (!el) return;
    opts = opts || {};
    var h = U.h;
    var open = {};
    Array.prototype.forEach.call(
      el.querySelectorAll('details.src'),
      function (d) {
        open[d.getAttribute('data-area')] = d.open;
      },
    );
    var d = r.description || {};
    var rows = [];
    summary(r, D).forEach(function (line) {
      var body = h('span', { class: 'line', 'data-area': line.key });
      if (line.key === 'places' && window.AreaPicker && opts.places) {
        var chips = h('span', { class: 'chips' });
        window.AreaPicker.renderChips(chips, opts.places, {
          countries: (D.area_picker || {}).countries,
          allText: (D.area_picker || {}).all_text,
        });
        body.appendChild(chips);
        body.appendChild(h('span', { class: 'muted', text: ' ' + line.text }));
      } else if (line.text) body.appendChild(h('span', { text: line.text }));
      line.reads.forEach(function (x, i) {
        if (i) body.appendChild(document.createTextNode('; '));
        body.appendChild(readNode(x));
      });
      var src = sources(line.key, r, D);
      var dd = h('dd', {}, [
        body,
        src
          ? h(
              'details',
              {
                class: 'src',
                'data-area': line.key,
                'data-testid': 'sources-' + line.key,
                open: open[line.key] ? true : null,
              },
              [h('summary', { text: 'sources' })].concat(src),
            )
          : null,
      ]);
      rows.push(
        h('dt', {}, [
          h('button', {
            type: 'button',
            class: 'area-link',
            'data-area': line.key,
            title:
              (line.hint ? line.hint + '. ' : '') +
              'Change it in the settings.',
            text: line.title,
          }),
        ]),
        dd,
      );
    });
    var n =
      ((d.summary || {}).changed || 0) + ((d.plan || {}).changes || []).length;
    var dl = h(
      'dl',
      { class: 'areas-sum', 'data-testid': 'scenario-areas' },
      rows,
    );
    dl.addEventListener('keydown', function (e) {
      if (
        (e.key === 'Enter' || e.key === ' ') &&
        e.target.classList &&
        e.target.classList.contains('chg')
      ) {
        e.preventDefault();
        e.target.click();
      }
    });
    dl.addEventListener('click', function (e) {
      if (!opts.onPick || e.target.closest('details.src')) return;
      var link = e.target.closest('.area-link');
      var line =
        e.target.closest('dd') && e.target.closest('dd').querySelector('.line');
      var key = link
        ? link.getAttribute('data-area')
        : line
          ? line.getAttribute('data-area')
          : null;
      if (!key) return;
      var c = e.target.closest('[data-control]');
      opts.onPick(key, c ? c.getAttribute('data-control') : null);
    });
    U.put(el, [
      dl,
      h('p', {
        class: 'muted small sum-foot',
        text:
          (n
            ? n +
              (n === 1 ? ' setting differs' : ' settings differ') +
              ' from the models as published'
            : 'The models as published') +
          ' · ' +
          version(D),
      }),
    ]);
  }

  window.EffProvenance = {
    summary: summary,
    sources: sources,
    areaLine: areaLine,
    assumptions: assumptions,
    placeInputs: placeInputs,
    brackets: brackets,
    countNotes: countNotes,
    programmes: programmes,
    drawSummary: drawSummary,
  };
})();
