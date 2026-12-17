/* Source and history: the panel that opens beside one model input.
 *
 * It says what the input is now, where the value comes from, how it has changed (one line a change, the full reason a
 * click away) and what the research says. It reads the input as `explore.inputs` describes it and changes nothing. */
(function () {
  'use strict';
  var U = window.EffUI;
  var h = U.h,
    fmt = U.fmt;

  // a switch or a number, in the input's own format; a stored value that is not a number prints as it is
  function show(i, v) {
    if (v == null) return 'none';
    var named = (i.options || []).filter(function (o) {
      return o.value === +v;
    })[0];
    if (named) return named.text;
    if (i.unit === 'switch') return v ? 'On' : 'Off';
    return typeof v === 'number' ? fmt(v, i.format) : String(v);
  }

  // What a CHC visit's price is made of, per child per visit, in the model's own working (its chain rows).
  var PRICE_PARTS = [
    ['cost', 'visit'],
    ['va_cost', 'vitamin A capsule'],
    ['dw_cost', 'deworming tablet'],
  ];
  /** " (visit $1.80 + deworming tablet $0.04)" when the price is more than the visit alone, else "". */
  function priceParts(chain) {
    var at = {};
    (chain || []).forEach(function (r) {
      at[r.key] = r.value;
    });
    var parts = PRICE_PARTS.filter(function (p) {
      return typeof at[p[0]] === 'number' && at[p[0]] > 0;
    });
    if (parts.length < 2 || parts[0][0] !== 'cost') return '';
    return (
      ' (' +
      parts
        .map(function (p) {
          return p[1] + ' $' + at[p[0]].toFixed(2);
        })
        .join(' + ') +
      ')'
    );
  }

  /** A switch with named choices (`explore.options`) as a list to pick from: Yes or No, Door to door or Free
   * pickup. `onpick(value)` runs when one is picked. Null for any other input. */
  function choiceBox(i, value, onpick, attrs) {
    if (!i.options || !i.options.length) return null;
    var box = h(
      'select',
      Object.assign({ 'aria-label': i.label }, attrs || {}),
      i.options.map(function (o) {
        return h('option', { value: String(o.value), text: o.text });
      }),
    );
    pick(box, value);
    if (onpick)
      box.addEventListener('change', function () {
        onpick(+box.value);
      });
    return box;
  }

  // Select a value in a choice list. A value that is none of the choices (an old link's delivery model 0) is shown
  // as itself, never as the first choice, so the list says what the answer was worked out with.
  function pick(box, value) {
    var v = +value;
    var found = Array.prototype.some.call(box.options, function (o) {
      return +o.value === v && !o.dataset.other;
    });
    Array.prototype.slice.call(box.options).forEach(function (o) {
      if (o.dataset.other) o.remove();
    });
    if (!found && isFinite(v)) {
      var other = h('option', {
        value: String(v),
        text: String(v) + ' (not one of the choices)',
      });
      other.dataset.other = '1';
      box.appendChild(other);
    }
    box.value = String(isFinite(v) ? v : box.options[0].value);
    Array.prototype.forEach.call(box.options, function (o) {
      if (+o.value === v) box.value = o.value;
    });
  }

  function section(title, kids) {
    return h('section', {}, [h('h3', { text: title })].concat(kids));
  }

  function labelled(label, text, cls) {
    return h('p', { class: cls || null }, [
      h('b', { text: label + ': ' }),
      text,
    ]);
  }

  function moved(i, c) {
    return c.from == null
      ? 'Added: ' + show(i, c.to)
      : show(i, c.from) + ' → ' + show(i, c.to);
  }

  // every source of a change on its own line, linked where the record gives a link
  function sourceList(sources) {
    if (!sources || !sources.length) return null;
    return h('div', { class: 'sources' }, [
      h('b', { text: sources.length > 1 ? 'Sources' : 'Source' }),
      h(
        'ul',
        {},
        sources.map(function (s) {
          return h('li', {}, [
            s.url
              ? h('a', {
                  href: U.safeUrl(s.url),
                  target: '_blank',
                  rel: 'noopener',
                  text: s.text,
                })
              : s.text,
          ]);
        }),
      ),
    ]);
  }

  function change(i, c) {
    var head = h('div', {}, [
      h('b', { text: (c.place ? c.place + ': ' : '') + moved(i, c) }),
      h('span', {
        class: 'when',
        text: ' Version ' + c.version,
      }),
      h('span', { class: 'why', text: c.reason || 'No reason recorded' }),
    ]);
    var more = [
      c.detail ? h('p', { text: c.detail }) : null,
      sourceList(c.sources),
      c.feedback ? labelled('Feedback log', c.feedback) : null,
    ].filter(Boolean);
    if (!more.length) return h('div', { class: 'change' }, [head]);
    return h(
      'details',
      { class: 'change' },
      [h('summary', {}, [head])].concat(more),
    );
  }

  function history(i) {
    var H = i.history;
    if (!H) return null;
    var kids = [];
    if (H.unexplained)
      kids.push(
        h('p', {
          class: 'unchecked',
          text:
            H.unexplained.was == null
              ? 'New input. No reason recorded yet.'
              : 'Changed from ' +
                show(i, H.unexplained.was) +
                '. No reason recorded yet.',
        }),
      );
    var own = H.changes.filter(function (c) {
      return !c.place;
    });
    if (!own.length && !H.unexplained)
      kids.push(
        h('p', {
          text:
            (i.block === 'location'
              ? "The model's typical value is unchanged"
              : 'Unchanged') +
            ' since version ' +
            H.since +
            '.',
        }),
      );
    if (H.changes.length) kids.push(change(i, H.changes[0]));
    var rest = H.changes.slice(1);
    if (rest.length)
      kids.push(
        h(
          'details',
          { class: 'earlier' },
          [
            h('summary', {
              text:
                rest.length + ' earlier change' + (rest.length > 1 ? 's' : ''),
            }),
          ].concat(
            rest.map(function (c) {
              return change(i, c);
            }),
          ),
        ),
      );
    return section('History', kids);
  }

  function evidence(c) {
    if (!c) return null;
    var rows = [
      c.research ? labelled('Research', c.research) : null,
      c.why ? labelled('Why the model needs it', c.why) : null,
      c.holds
        ? labelled(
            'Holds everywhere',
            c.holds + (c.holds_why ? '. ' + c.holds_why : ''),
          )
        : null,
      c.sources && c.sources.length
        ? labelled('Sources', c.sources.join('; '))
        : null,
    ];
    return h(
      'details',
      { class: 'research' },
      [
        h('summary', {
          text:
            'What the research says' +
            (c.shared ? ' (the same in every model)' : ''),
        }),
      ].concat(rows.filter(Boolean)),
    );
  }

  function now(i, value, at) {
    var base = at.base == null ? i.value : at.base;
    var changed = value !== base;
    var facts = [
      changed ? ['Published', show(i, base)] : null,
      base !== i.value ? ['Typical', show(i, i.value)] : null,
      at.src && at.src.year
        ? [
            'Data year',
            at.src.year + (oldSurvey(at.src) ? ' (an older survey)' : ''),
          ]
        : null,
      i.type ? ['Type', i.type] : null,
      i.range ? ['Range', i.range] : null,
    ].filter(Boolean);
    return h('div', { class: 'now' }, [
      h('div', { class: 'val', text: show(i, value) }),
      changed
        ? h('div', { class: 'yours', text: "Your number, not the model's" })
        : null,
      h(
        'dl',
        {},
        facts.reduce(function (out, f) {
          return out.concat([h('dt', { text: f[0] }), h('dd', { text: f[1] })]);
        }, []),
      ),
    ]);
  }

  var open = null; // {box, from}: the panel on screen and the control that opened it

  function close() {
    if (!open) return;
    document.removeEventListener('keydown', onKey);
    document.body.style.overflow = open.overflow;
    open.box.remove();
    var from = open.from;
    open = null;
    if (from && from.focus) from.focus();
  }

  function onKey(e) {
    if (e.key === 'Escape') {
      close();
      return;
    }
    if (e.key !== 'Tab') return;
    var k = Array.prototype.slice
      .call(open.box.querySelectorAll('aside button, aside summary, aside a'))
      .filter(function (el) {
        return el.offsetParent !== null;
      });
    var at = k.indexOf(document.activeElement);
    if (e.shiftKey && at <= 0) {
      e.preventDefault();
      k[k.length - 1].focus();
    } else if (!e.shiftKey && (at < 0 || at === k.length - 1)) {
      e.preventDefault();
      k[0].focus();
    }
  }

  /** Open the panel on input `i` (an `explore.inputs` row), whose value on the page is `value`. `at` is the place it
   * is read at: `base` (the published value there) and `src` (its source there, an `input_sources` entry). */
  function show_panel(i, value, modelName, at) {
    at = at || {};
    close();
    var shut = h('button', { type: 'button', class: 'btn', text: 'Close' });
    shut.addEventListener('click', close);
    var shade = h('div', { class: 'shade' });
    shade.addEventListener('click', close);
    var card = i.evidence;
    var box = h('div', { class: 'eff-panel' }, [
      shade,
      h(
        'aside',
        {
          role: 'dialog',
          'aria-modal': 'true',
          'aria-labelledby': 'eff-panel-title',
          'data-testid': 'input-panel',
        },
        [
          h('header', {}, [
            h('div', {}, [
              h('div', { class: 'when', text: modelName }),
              h('h2', { id: 'eff-panel-title', text: i.label }),
            ]),
            shut,
          ]),
          h('div', { class: 'body' }, [
            now(i, value, at),
            i.meaning ? h('p', { text: i.meaning }) : null,
            section('Source', [
              h('p', { text: sourceText(i, at.src) }),
              card && card.not_checked
                ? h('p', {
                    class: 'unchecked',
                    'data-testid': 'not-checked',
                    text: card.not_checked,
                  })
                : null,
            ]),
            history(i),
            evidence(card),
          ]),
        ],
      ),
    ]);
    open = {
      box: box,
      from: document.activeElement,
      overflow: document.body.style.overflow,
    };
    document.body.appendChild(box);
    document.body.style.overflow = 'hidden';
    document.addEventListener('keydown', onKey);
    shut.focus();
  }

  /** What kind of figure an input is, in the reader's words; `src` is its source at a country, when it has one. */
  function kind(i, src) {
    if (i.block === 'location' || src) return 'Country figure';
    if (i.block === 'program') return 'Program choice';
    return /our|judgement/i.test((i.type || '') + ' ' + i.block)
      ? 'Our assumption'
      : 'Published value';
  }

  /** A survey this many years old or more is marked. */
  var OLD_YEARS = 10;
  function oldSurvey(src) {
    return (
      !!src &&
      src.basis === 'survey' &&
      !!src.year &&
      new Date().getFullYear() - src.year >= OLD_YEARS
    );
  }

  /** Where a value comes from: the country's own source when there is one, else the model's. */
  function sourceText(i, src) {
    if (!src) return i.where || 'Not stated on the Sheet';
    var year =
      src.year && String(src.source).indexOf(String(src.year)) < 0
        ? ', ' + src.year
        : '';
    return src.source + year;
  }

  /** The link that opens the panel, and what needs attention about the input. `onopen` runs on a click. */
  function link(i, src, onopen) {
    var b = h('button', {
      type: 'button',
      class: 'eff-src',
      text: 'Source and history',
      data: { panel: i.key },
      'aria-label': 'Source and history: ' + i.label,
    });
    b.addEventListener('click', onopen);
    return b;
  }
  function tags(i, src, country) {
    var v = changedIn(i, country);
    return [
      v ? h('span', { class: 'eff-tag', text: 'Changed in ' + v }) : null,
      oldSurvey(src)
        ? h('span', { class: 'eff-tag warn', text: src.year + ' survey' })
        : null,
      i.evidence && !i.evidence.checked
        ? h('span', { class: 'eff-tag warn', text: 'Evidence not yet checked' })
        : null,
    ].filter(Boolean);
  }

  /** The version that last changed the input's value as shown ("1.1"), or null: a change to one country's figure
   * counts only when that `country` (its name) is the one on the page. */
  function changedIn(i, country) {
    var c = ((i.history && i.history.changes) || []).filter(function (e) {
      return !e.place || e.place === country;
    })[0];
    return c ? String(c.version).split(',')[0] : null;
  }

  window.EffInputPanel = {
    open: show_panel,
    close: close,
    changedIn: changedIn,
    show: show,
    choiceBox: choiceBox,
    pick: pick,
    priceParts: priceParts,
    kind: kind,
    oldSurvey: oldSurvey,
    sourceText: sourceText,
    link: link,
    tags: tags,
  };
})();
