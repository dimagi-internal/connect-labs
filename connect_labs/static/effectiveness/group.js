/* A scenario group's page: tick scenarios and compare them (the address keeps `sel` and `ref`), choose the reference,
 * and the owner's controls: save the question and notes, re-baseline, reorder, remove or delete a scenario (each row's
 * menu), and delete the group. Every one is a call to `EffApi` (shared with the scenario panel), and every one is on
 * `window.EffGroup` so the canopy agent does exactly what the buttons do. The page's facts come in as typed JSON
 * (`#group-data`); nothing is built from model text as HTML. */
(function () {
  'use strict';
  var A = window.EffApi;
  var node = document.getElementById('group-data');
  var data = node ? JSON.parse(node.textContent) : {};

  function reload() {
    A.later(function () {
      window.location.reload();
    });
  }

  // The page's address for comparing `ids` (in the group's order) measured from `ref`: the reference must be one of
  // those compared, else the first of them. Everything else in the address (`live`, the by-country `bc`) is kept.
  function compareUrl(href, ids, ref) {
    var order = data.order || [];
    var picked = order.filter(function (i) {
      return ids.indexOf(i) >= 0;
    });
    var u = new URL(href);
    if (picked.length) {
      u.searchParams.set('sel', picked.join(','));
      u.searchParams.set('ref', picked.indexOf(ref) >= 0 ? ref : picked[0]);
    } else {
      u.searchParams.delete('sel');
      if (ref) u.searchParams.set('ref', ref);
    }
    return u.toString().replace(/%2C/g, ',');
  }

  function ticked() {
    return Array.prototype.map.call(
      document.querySelectorAll('.g-tick:checked'),
      function (b) {
        return Number(b.value);
      },
    );
  }

  var ops = {
    compareUrl: compareUrl,
    // The scenarios ticked now, and the reference the page is measured from.
    selected: function () {
      return { scenario_ids: ticked(), reference: data.reference };
    },
    // Show only `ids` side by side, measured from `ref` (default: the current reference if it is among them).
    compare: function (ids, ref) {
      window.location.assign(
        compareUrl(window.location.href, ids, ref || data.reference),
      );
    },
    group: function () {
      return { id: data.group_id, name: data.group_name, order: data.order };
    },
    // Move a scenario to a 1-based place, or 'earlier' / 'later'.
    move: function (id, to) {
      return A.arrange(data.group_id, A.reordered(data.order, id, to)).then(
        reload,
      );
    },
    takeOut: function (id) {
      return A.moveToGroup(id, null).then(reload);
    },
    remove: function (id, name) {
      return A.removeScenario(id, name).then(function (gone) {
        if (gone) reload();
        return gone;
      });
    },
    saveText: function (fields) {
      return A.updateGroup(data.group_id, fields).then(reload);
    },
    rebaseline: function () {
      return A.rebaseline(data.group_id).then(reload);
    },
    removeGroup: function () {
      return A.removeGroup(data.group_id, data.group_name).then(
        function (gone) {
          if (gone)
            A.later(function () {
              window.location.assign('../'); // the groups list, beside this page
            });
          return gone;
        },
      );
    },
  };
  window.EffGroup = ops;

  // Which columns the scenarios table shows (columns.js): the address and the browser remember the choice.
  var table = document.querySelector('[data-testid="group-table"]');
  var picker = document.getElementById('g-cols');
  if (window.EffColumns && table && picker) {
    var cols = window.EffColumns.mount({
      table: table,
      picker: picker,
      reset: document.getElementById('g-cols-reset'),
      storageKey: 'cea.group.cols',
      defaults: (data.columns || {}).defaults || [],
      all: (data.columns || {}).all,
    });
    // The columns shown now, or show these (keys from the column list).
    ops.columns = function (keys) {
      if (keys) cols.choose(keys);
      return cols.shown();
    };
  }

  // A button says what it is doing in the line beside it, and the server's refusal there.
  function says(id, text, run) {
    var el = document.getElementById(id);
    el.textContent = text;
    return run().then(null, function (err) {
      el.textContent = err.message;
    });
  }

  var save = document.getElementById('g-save');
  if (save)
    save.addEventListener('click', function () {
      says('g-state', 'Saving…', function () {
        return ops.saveText({
          question: document.getElementById('g-question').value,
          summary: document.getElementById('g-summary').value,
        });
      });
    });

  var baseline = document.getElementById('g-baseline');
  if (baseline)
    baseline.addEventListener('click', function () {
      says(
        'b-state',
        'Computing today’s numbers: about 30 seconds…',
        ops.rebaseline,
      );
    });

  // Ticking a scenario counts it on the button; the button needs two.
  var cmp = document.getElementById('g-compare');
  function count() {
    var n = ticked().length;
    if (cmp) {
      cmp.textContent = 'Compare selected (' + n + ')';
      cmp.disabled = n < 2;
      cmp.title =
        n < 2
          ? 'Tick two or more scenarios to compare them'
          : 'Show only these ' + n + ' side by side';
    }
    Array.prototype.forEach.call(
      document.querySelectorAll('.g-tick'),
      function (b) {
        var row = b.closest('tr');
        if (row) row.classList.toggle('sel', b.checked);
      },
    );
    return n;
  }
  ops.count = count;
  Array.prototype.forEach.call(
    document.querySelectorAll('.g-tick'),
    function (b) {
      b.addEventListener('change', count);
    },
  );
  if (cmp) {
    count();
    cmp.addEventListener('click', function () {
      if (ticked().length >= 2) ops.compare(ticked());
    });
  }

  // The Reference column: choosing a row reloads the page measured from it (kept with what is ticked).
  Array.prototype.forEach.call(
    document.querySelectorAll('.g-ref'),
    function (r) {
      r.addEventListener('change', function () {
        var id = Number(r.value);
        var ids = ticked();
        if (ids.length && ids.indexOf(id) < 0) ids.push(id);
        window.location.assign(compareUrl(window.location.href, ids, id));
      });
    },
  );

  // A row's menu opens beside its button, over the table (which scrolls on its own), and one is open at a time.
  var menus = document.querySelectorAll('details.rowmenu');
  function place(d) {
    var m = d.querySelector('.menu');
    var b = d.querySelector('summary').getBoundingClientRect();
    if (!m) return;
    var w = m.offsetWidth || 200;
    var h = m.offsetHeight || 200;
    var left = Math.max(8, Math.min(b.right - w, window.innerWidth - w - 8));
    var top = b.bottom + 4;
    if (top + h > window.innerHeight - 8) top = Math.max(8, b.top - h - 4);
    m.style.left = left + 'px';
    m.style.top = top + 'px';
  }
  function closeAll(except) {
    Array.prototype.forEach.call(menus, function (d) {
      if (d !== except) d.open = false;
    });
  }
  Array.prototype.forEach.call(menus, function (d) {
    d.addEventListener('toggle', function () {
      if (d.open) {
        closeAll(d);
        place(d);
      }
    });
  });
  document.addEventListener('click', function (e) {
    if (!e.target.closest || !e.target.closest('details.rowmenu')) closeAll();
  });
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') closeAll();
  });
  window.addEventListener(
    'scroll',
    function () {
      closeAll();
    },
    true,
  );
  window.addEventListener('resize', function () {
    closeAll();
  });

  Array.prototype.forEach.call(
    document.querySelectorAll('details.rowmenu button[data-act]'),
    function (btn) {
      btn.addEventListener('click', function () {
        closeAll();
        var id = Number(btn.dataset.id);
        var act = btn.dataset.act;
        var run =
          act === 'earlier' || act === 'later'
            ? ops.move(id, act)
            : act === 'out'
              ? ops.takeOut(id)
              : ops.remove(id, btn.dataset.name);
        run.then(null, function (err) {
          window.alert(err.message);
        });
      });
    },
  );

  var del = document.getElementById('g-delete');
  if (del)
    del.addEventListener('click', function () {
      ops.removeGroup().then(null, function (err) {
        window.alert(err.message);
      });
    });

  // "Notes" shows its first lines; "Show all" opens the rest (and hides itself when nothing is cut).
  var body = document.getElementById('g-summary-body');
  var more = document.getElementById('g-summary-more');
  if (body && more) {
    if (body.scrollHeight <= body.clientHeight + 2) {
      body.classList.add('open');
      more.hidden = true;
    }
    more.addEventListener('click', function () {
      var open = body.classList.toggle('open');
      more.textContent = open ? 'Show less' : 'Show all';
    });
  }

  // "By country across these scenarios": the server's table (`scenario_groups.by_country`), drawn as Market size draws
  // a scenario's. Fetched after the page opens, since it sizes any scenario not worked out lately.
  var bcCard = document.getElementById('g-by-country-card');
  var bcEl = document.getElementById('g-by-country');
  function loadByCountry() {
    if (!bcCard || !bcEl || !window.EffByCountry) return null;
    return fetch(bcCard.dataset.url, {
      credentials: 'same-origin',
      headers: { Accept: 'application/json' },
    })
      .then(function (r) {
        return r.json().then(function (body) {
          if (!r.ok)
            throw new Error(body.error || 'The server said ' + r.status);
          return body;
        });
      })
      .then(function (table) {
        ops.byCountry = table;
        window.EffByCountry.draw(bcEl, table, { csvHref: bcCard.dataset.csv });
        return table;
      })
      .then(null, function (err) {
        bcEl.textContent = 'Could not calculate the table: ' + err.message;
      });
  }
  ops.loadByCountry = loadByCountry;
  loadByCountry();
})();
