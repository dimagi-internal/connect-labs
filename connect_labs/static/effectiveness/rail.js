/* The settings rail: every control of a scenario page, one collapsible section per CEA area.
 *
 * The sections, their order and which settings each holds are the server's (`data.rail`, effectiveness/describe.py's
 * `rail()`, generated from `AREA_OF`, the same table the page's summary and every description of a scenario use), so a
 * control cannot sit in one area here and be described in another. This only knows which control draws each setting
 * (`CONTROL_OF`) and the order controls take inside a section. The controls themselves are dials.js's (drawn from the
 * scenario's state) and stances.js's (drawn from each answer's `stances`). Each section's badge counts what the
 * scenario changes there, from the answer's own description. */
(function () {
  'use strict';
  var U = window.EffUI;
  var h = U.h,
    put = U.put;

  // Which control draws each setting the rail can hold. null: carried in the link but never set on the page (the
  // place extras), or drawn by the control of another key (a stance's own scenario field).
  var CONTROL_OF = {
    models: 'models',
    iso: 'where',
    regions: 'where',
    indicator: 'burden',
    threshold: 'burden',
    grain: 'grain',
    place_extras: null,
    baseline_method: 'baseline',
    sources: 'baseline',
    baseline_year: 'baseline',
    place_risk: 'risk',
    'st.kc_place_risk': 'risk',
    trust: 'trust',
    'dial.extra': 'dial',
    'dial.effect': 'dial',
    'dial.reach': 'dial',
    'dial.counted': 'dial',
    'st.confidence': 'stance',
    'st.mbw_effect': 'stance',
    'st.later': 'stance',
    'st.repeat_enrol': 'repeat',
    'st.gap': 'stance',
    'st.funging': 'stance',
    cost_basis: 'cost_basis',
    bar: 'bar',
    range: 'range',
    target: 'target',
    budget: 'budget',
    min_place: 'min_place',
    max_countries: 'max_countries',
    caps: 'caps',
  };

  // The order controls take inside a section (a section's settings keep the server's order within one rank). A stance
  // and the repeat-enrolment share a rank, so the share sits under the later-children rule it belongs to.
  var RANK = [
    'models',
    'where',
    'burden',
    'grain',
    'baseline',
    'risk',
    'trust',
    'dial',
    'stance',
    'cost_basis',
    'bar',
    'range',
    'target',
    'budget',
    'min_place',
    'max_countries',
    'caps',
    'inputs',
  ];
  function rank(control) {
    return RANK.indexOf(control === 'repeat' ? 'stance' : control);
  }

  // Drawn from the answer's `stances` (stances.js), not from the scenario's state.
  var FROM_ANSWER = { stance: true, repeat: true, baseline: true, range: true };

  // A section's controls in order: [{control, arg}], one per control (a control that sets several keys appears once).
  function slots(section) {
    var out = [],
      seen = {};
    (section.settings || []).forEach(function (key) {
      if (!(key in CONTROL_OF))
        throw new Error('The rail has no control for "' + key + '".');
      var control = CONTROL_OF[key];
      if (!control) return;
      var arg = null;
      if (control === 'dial') arg = key.slice('dial.'.length);
      if (control === 'stance') arg = key.slice('st.'.length);
      var id = control + ':' + (arg || '');
      if (seen[id]) return;
      seen[id] = true;
      out.push({ control: control, arg: arg });
    });
    if (section.inputs) out.push({ control: 'inputs', arg: section.key });
    return out
      .map(function (s, i) {
        return { s: s, i: i };
      })
      .sort(function (a, b) {
        return rank(a.s.control) - rank(b.s.control) || a.i - b.i;
      })
      .map(function (x) {
        return x.s;
      });
  }

  // How many settings a section changes from the models as published, from the answer's description.
  function changedIn(desc, key) {
    if (!desc) return 0;
    if (key === 'plan') return ((desc.plan || {}).changes || []).length;
    var a = (desc.areas || []).filter(function (x) {
      return x.key === key;
    })[0];
    return a ? a.changed : 0;
  }

  function badgeText(n) {
    return n ? n + ' changed from the model' : '';
  }

  function mount(root, scn, data) {
    var C = window.EffDials.controls(scn, data);
    var S = window.EffStances.controls(scn);
    var phone =
      typeof window.matchMedia === 'function' &&
      window.matchMedia('(max-width: 900px)').matches;
    var info = null;
    var sections = {};
    var all = [];
    var status = h('p', { class: 'rail-status', 'data-testid': 'rail-status' });

    (data.rail || []).forEach(function (sec) {
      var badge = h('span', { class: 'badge', 'data-testid': 'rail-badge' });
      var body = h('div', { class: 'rail-body' });
      var list = slots(sec).map(function (slot) {
        var el = h('div', {
          class: 'slot',
          'data-slot': slot.control + (slot.arg ? ':' + slot.arg : ''),
        });
        body.appendChild(el);
        return { slot: slot, el: el };
      });
      if (sec.key === 'other')
        body.appendChild(
          h('p', { class: 'muted small rail-more' }, [
            'Every other input of each programme (GiveWell’s fixed adjustments) is on ',
            h('a', { href: data.models_url, text: 'the Models page' }),
            '.',
          ]),
        );
      var n = changedIn(data.description, sec.key);
      var el = h(
        'details',
        {
          class: 'area' + (n ? ' has-changes' : ''),
          'data-area': sec.key,
          'data-testid': 'rail-' + sec.key,
          open: !phone && (n || sec.key === 'programmes') ? true : null,
        },
        [
          h('summary', {}, [
            h('span', { class: 'area-title', text: sec.title }),
            badge,
            h('small', { class: 'area-hint', text: sec.hint }),
          ]),
          body,
        ],
      );
      sections[sec.key] = { def: sec, el: el, badge: badge, slots: list };
      all.push(el);
    });

    function drawSlot(x) {
      var c = x.slot.control,
        node = null;
      if (FROM_ANSWER[c]) {
        if (!info) return;
        if (c === 'stance') {
          var st = (info.stances || []).filter(function (y) {
            return y.key === x.slot.arg;
          })[0];
          node = st && st.in_play ? S.stance(st) : null;
        } else if (c === 'repeat') node = S.repeat(info);
        else if (c === 'baseline') node = S.baseline(info.baseline);
        else if (c === 'range') node = S.range(info);
      } else if (c === 'dial') node = C.dial(x.slot.arg);
      else if (c === 'inputs')
        node = C.inputs(x.slot.arg, sections[x.slot.arg].def.title);
      else node = C[c]();
      put(x.el, [node]);
      x.el.hidden = !node;
    }

    function each(fn) {
      Object.keys(sections).forEach(function (k) {
        sections[k].slots.forEach(fn);
      });
    }

    function drawState() {
      each(function (x) {
        if (!FROM_ANSWER[x.slot.control]) drawSlot(x);
      });
    }

    function drawStatus(desc) {
      var n = ((desc || {}).summary || {}).changed || 0;
      n += (((desc || {}).plan || {}).changes || []).length;
      var kids = [
        n
          ? n +
            (n === 1 ? ' setting differs' : ' settings differ') +
            ' from the models as published'
          : 'The models as published',
      ];
      if (n) {
        var undo = h('button', {
          type: 'button',
          class: 'btn small',
          text: 'Reset',
          title:
            'Every dial, assumption and judgement call back at the models as published (the places and the plan stay).',
        });
        undo.addEventListener('click', function () {
          if (info) scn.apply(S.resetPatch(info));
          scn.reset();
        });
        kids.push(' ', undo);
      }
      put(status, kids);
    }

    function drawBadges(desc) {
      Object.keys(sections).forEach(function (k) {
        var n = changedIn(desc, k);
        sections[k].badge.textContent = badgeText(n);
        sections[k].badge.hidden = !n;
        sections[k].el.classList.toggle('has-changes', !!n);
      });
      drawStatus(desc);
    }

    // Bring a section into view. On wide screens the rail scrolls on its own beside the results (market.css), so only
    // the rail moves and the summary the person clicked stays where it is; elsewhere the page scrolls.
    function scrollTo(el) {
      var box = root.closest ? root.closest('.controls') : null;
      var style =
        box && window.getComputedStyle ? window.getComputedStyle(box) : null;
      if (
        box &&
        style &&
        /(auto|scroll)/.test(style.overflowY) &&
        box.scrollHeight > box.clientHeight
      ) {
        var top =
          el.getBoundingClientRect().top - box.getBoundingClientRect().top;
        box.scrollTo({ top: box.scrollTop + top - 8, behavior: 'smooth' });
      } else if (el.scrollIntoView)
        el.scrollIntoView({ block: 'start', behavior: 'smooth' });
    }

    // Open a section and put the person on one of its controls (`control`: a link key, as `describe` names each
    // setting's control), or on its first control.
    function focus(area, control) {
      var sec = sections[area];
      if (!sec) return null;
      sec.el.setAttribute('open', '');
      var target = null;
      if (control)
        target = sec.el.querySelector('[data-control="' + control + '"]');
      if (target) {
        var holder = target.closest('details.mi');
        if (holder) holder.setAttribute('open', '');
      } else
        target = sec.el.querySelector(
          '.rail-body input, .rail-body select, .rail-body button',
        );
      scrollTo(sec.el);
      if (target && target.focus) target.focus({ preventScroll: true });
      sec.el.classList.remove('flash');
      // restart the highlight
      void sec.el.offsetWidth;
      sec.el.classList.add('flash');
      return target;
    }

    put(
      root,
      [
        h('h2', { text: 'Settings' }),
        h('p', {
          class: 'muted small',
          text: 'By the areas of the cost-effectiveness analysis. Click a line in the summary above to come to its control.',
        }),
        status,
      ].concat(all),
    );
    root.classList.add('rail', 'stances');
    drawState();
    drawBadges(data.description);
    scn.onChange(function (_, kind) {
      if (kind === 'models' || kind === 'reset') drawState();
    });

    return {
      // Each answer: the judgement calls' controls (from its `stances`) and every badge (from its `description`).
      draw: function (r) {
        info = r.stances || info;
        each(function (x) {
          if (FROM_ANSWER[x.slot.control]) drawSlot(x);
        });
        drawBadges(r.description);
      },
      focus: focus,
      sections: sections,
    };
  }

  window.EffRail = {
    mount: mount,
    slots: slots,
    changedIn: changedIn,
    CONTROL_OF: CONTROL_OF,
  };
})();
