/* Shared by the effectiveness pages (CEA models, Market size): the DOM builder and the number formats.
 *
 * Everything is built as DOM nodes with text set through textContent, so nothing from the model data is ever parsed
 * as HTML and there is nothing to escape. */
(function () {
  'use strict';

  function h(tag, props, kids) {
    var e = document.createElement(tag);
    Object.keys(props || {}).forEach(function (k) {
      var v = props[k];
      if (v == null || v === false) return;
      if (k === 'class') e.className = v;
      else if (k === 'text') e.textContent = v;
      else if (k === 'css')
        Object.keys(v).forEach(function (c) {
          e.style[c] = v[c];
        });
      else if (k === 'data')
        Object.keys(v).forEach(function (d) {
          e.dataset[d] = v[d];
        });
      else if (v === true) e.setAttribute(k, '');
      else e.setAttribute(k, v);
    });
    [].concat(kids == null ? [] : kids).forEach(function (c) {
      if (c != null)
        e.appendChild(typeof c === 'string' ? document.createTextNode(c) : c);
    });
    return e;
  }

  // Like h(), a null or undefined child is skipped, so `cond ? node : null` works in both.
  function put(el, nodes) {
    while (el.firstChild) el.removeChild(el.firstChild);
    (nodes || []).forEach(function (n) {
      if (n == null) return;
      el.appendChild(typeof n === 'string' ? document.createTextNode(n) : n);
    });
  }

  function safeUrl(u) {
    return /^https:\/\//.test(u || '') ? u : '#';
  }

  function dec(f) {
    return (String(f || '').split('.')[1] || '').replace(/[^0#]/g, '').length;
  }

  function fmt(v, f) {
    if (v == null || isNaN(v)) return '–';
    f = f || '';
    var d = dec(f);
    if (f.indexOf('%') >= 0) return (v * 100).toFixed(d) + '%';
    if (f.indexOf('$') >= 0)
      return (
        '$' +
        Number(v).toLocaleString(undefined, {
          minimumFractionDigits: d,
          maximumFractionDigits: d,
        })
      );
    if (!f || f === 'General')
      return Number(v).toLocaleString(undefined, {
        maximumSignificantDigits: 4,
      });
    return Number(v).toLocaleString(undefined, {
      minimumFractionDigits: d,
      maximumFractionDigits: d,
    });
  }

  function mult(v) {
    return v == null ? '–' : v >= 10 ? v.toFixed(0) : v.toFixed(1);
  }

  function usd(v) {
    if (v == null) return '–';
    var a = Math.abs(v);
    if (a >= 1e9) return '$' + (v / 1e9).toFixed(2) + 'B';
    if (a >= 1e6) return '$' + (v / 1e6).toFixed(a >= 1e8 ? 0 : 1) + 'M';
    if (a >= 1e3) return '$' + (v / 1e3).toFixed(0) + 'K';
    return '$' + v.toFixed(2);
  }

  function num(v) {
    // 999,999.6 is a million, not "1000K": round to the unit first, then choose it
    if (v != null && v >= 999500 && v < 1e6) v = 1e6;
    return v == null
      ? '–'
      : v >= 1e6
        ? (v / 1e6).toFixed(1) + 'M'
        : v >= 1e3
          ? (v / 1e3).toFixed(0) + 'K'
          : String(Math.round(v));
  }

  // A place's result under every published source Labs holds (`by_source`, from the server's `results.by_source`), so
  // no one reads one source's figure alone. The sources disagree enough to check when the lowest is more than this
  // share below the highest, or when one clears the bar and another does not.
  var DISAGREE = 0.2;
  function x1(v) {
    return v.toFixed(1) + 'x';
  }
  function sourceFacts(p, bar) {
    var each = (p && p.by_source) || [];
    if (!each.length) return null;
    var xs = each.map(function (s) {
      return s.x;
    });
    var lo = Math.min.apply(null, xs),
      hi = Math.max.apply(null, xs);
    var text = each
      .map(function (s) {
        return s.short + (s.year ? ' ' + s.year : '') + ' ' + x1(s.x);
      })
      .join(' · ');
    text +=
      each.length > 1
        ? ' · Lowest ' + x1(lo)
        : ' (no other published estimate)';
    var below = hi > 0 ? 1 - lo / hi : 0;
    var warn =
      bar != null && lo < bar && hi >= bar
        ? 'The sources disagree on whether it clears the ' +
          x1(bar) +
          ' bar. Check before quoting.'
        : below > DISAGREE
          ? 'The lowest is ' +
            Math.round(below * 100) +
            '% below the highest. Check before quoting.'
          : '';
    return {
      text: text,
      warn: warn,
      lowest: lo,
      ihme: each.some(function (s) {
        return s.short === 'IHME';
      }),
    };
  }
  function sourceLine(p, bar) {
    var f = sourceFacts(p, bar);
    if (!f) return null;
    return h('div', { class: 'eff-sources', data: { testid: 'by-source' } }, [
      h('span', { text: 'On each data source: ' + f.text + '.' }),
      f.warn ? h('span', { class: 'eff-tag warn', text: f.warn }) : null,
      f.ihme
        ? h('span', {
            class: 'eff-inside',
            text: 'IHME figures are for use inside Dimagi only.',
          })
        : null,
    ]);
  }

  window.EffUI = {
    h: h,
    put: put,
    safeUrl: safeUrl,
    dec: dec,
    fmt: fmt,
    mult: mult,
    usd: usd,
    num: num,
    sourceFacts: sourceFacts,
    sourceLine: sourceLine,
  };
})();
