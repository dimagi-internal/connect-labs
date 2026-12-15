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
    if (i.unit === 'switch') return v ? 'On' : 'Off';
    return typeof v === 'number' ? fmt(v, i.format) : String(v);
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

  function now(i, value) {
    var changed = value !== i.value;
    var facts = [
      changed ? ['Model', show(i, i.value)] : null,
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

  /** Open the panel on input `i` (an `explore.inputs` row), whose value on the page is `value`. */
  function show_panel(i, value, modelName) {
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
            now(i, value),
            i.meaning ? h('p', { text: i.meaning }) : null,
            section('Source', [
              h('p', { text: i.where || 'Not stated on the Sheet' }),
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

  /** The version that last changed the input ("1.1"), or null: for the mark beside its name. */
  function changedIn(i) {
    var c = i.history && i.history.changes[0];
    return c ? String(c.version).split(',')[0] : null;
  }

  window.EffInputPanel = {
    open: show_panel,
    close: close,
    changedIn: changedIn,
  };
})();
