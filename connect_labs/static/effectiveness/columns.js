/* Which of a table's columns are shown: a "Columns ▾" list of checkboxes, remembered in the address (`?cols=a,b`)
 * and in the browser (localStorage), with "Reset columns" back to the table's own defaults.
 *
 * The server draws every column and marks each cell with `data-col="<key>"`, hiding the ones not shown (`hidden`), so
 * the page is right before this runs; this only follows a change. The address wins over the browser's memory, so a
 * link someone sends shows what they saw. The page's own links (`href="?..."`, `data-href="?..."`) are kept in step,
 * so choosing a reference or comparing keeps the columns. */
(function () {
  'use strict';
  var PARAM = 'cols';

  function read(raw, all) {
    return String(raw || '')
      .split(',')
      .filter(function (k) {
        return all.indexOf(k) >= 0;
      });
  }

  function store() {
    try {
      return window.localStorage ? window.localStorage : null;
    } catch (e) {
      return null; // storage refused (private mode, a sandboxed frame): the address alone remembers
    }
  }

  function sameSet(a, b) {
    return (
      a.length === b.length &&
      a.every(function (k) {
        return b.indexOf(k) >= 0;
      })
    );
  }

  // A query string ("?a=1&cols=x") with `cols` set to `shown`, or dropped when `shown` is null.
  function withCols(query, shown) {
    var p = new URLSearchParams(String(query || '').replace(/^\?/, ''));
    if (shown) p.set(PARAM, shown.join(','));
    else p.delete(PARAM);
    var s = p.toString().replace(/%2C/g, ',');
    return '?' + s;
  }

  // opts: `table` (the element whose `[data-col]` cells are shown or hidden), `picker` (holds the `input[value]`
  // checkboxes), `reset` (the reset link), `storageKey`, `defaults` (keys shown by default), `all` (every key).
  function mount(opts) {
    var table = opts.table;
    var boxes = Array.prototype.slice.call(
      opts.picker.querySelectorAll('input[type=checkbox]'),
    );
    var all =
      opts.all ||
      boxes.map(function (b) {
        return b.value;
      });
    var defaults = opts.defaults || [];
    var mem = store();

    function apply(shown) {
      table.querySelectorAll('[data-col]').forEach(function (el) {
        el.hidden = shown.indexOf(el.getAttribute('data-col')) < 0;
      });
      boxes.forEach(function (b) {
        b.checked = shown.indexOf(b.value) >= 0;
      });
    }

    // The address and the page's own links say `shown` (null: the defaults, no `cols` at all).
    function follow(shown) {
      var u = new URL(window.location.href);
      if (shown) u.searchParams.set(PARAM, shown.join(','));
      else u.searchParams.delete(PARAM);
      window.history.replaceState(
        window.history.state,
        '',
        u.toString().replace(/%2C/g, ','),
      );
      document.querySelectorAll('a[href^="?"]').forEach(function (a) {
        a.setAttribute('href', withCols(a.getAttribute('href'), shown));
      });
      document.querySelectorAll('[data-href^="?"]').forEach(function (a) {
        a.setAttribute(
          'data-href',
          withCols(a.getAttribute('data-href'), shown),
        );
      });
    }

    function choose(shown) {
      var isDefault = sameSet(shown, defaults);
      apply(shown);
      follow(isDefault ? null : shown);
      if (mem) {
        if (isDefault) mem.removeItem(opts.storageKey);
        else mem.setItem(opts.storageKey, shown.join(','));
      }
    }

    function current() {
      return boxes
        .filter(function (b) {
          return b.checked;
        })
        .map(function (b) {
          return b.value;
        });
    }

    boxes.forEach(function (b) {
      b.addEventListener('change', function () {
        choose(current());
      });
    });
    if (opts.reset)
      opts.reset.addEventListener('click', function (e) {
        e.preventDefault();
        choose(defaults.slice());
      });

    // Start: the address's choice, else the browser's memory, else what the server drew (the defaults).
    var fromUrl = read(
      new URL(window.location.href).searchParams.get(PARAM),
      all,
    );
    if (fromUrl.length) apply(fromUrl);
    else {
      var saved = read(mem && mem.getItem(opts.storageKey), all);
      if (saved.length) {
        apply(saved);
        follow(saved);
      }
    }
    return {
      shown: current,
      choose: choose,
      reset: function () {
        choose(defaults.slice());
      },
    };
  }

  window.EffColumns = { mount: mount, withCols: withCols, read: read };
})();
