/* CHC RoofTop WA Picker (templates/microplans/rooftop.html).
 *
 * Setup (program, LLO, opportunities in round order) -> start a pull and follow its progress ->
 * draw every square on the map with filters -> pick per ward (most visits first, or by hand) ->
 * export. The rules live in microplans/rooftop/select.py; `eligible` below is the same rule, kept in
 * step with `why_not_eligible` there (the export checks it again on the server). Picks are kept in
 * this browser, per set of opportunities.
 */
window.RooftopPicker = (function () {
  'use strict';

  var CF = 'child_found',
    NCF = 'ncf',
    IA = 'inaccessible',
    NV = 'not_visited';
  var STATUS = [CF, NCF, IA, NV];
  var LABEL = {};
  LABEL[CF] = 'Child Found';
  LABEL[NCF] = 'NCF';
  LABEL[IA] = 'Inaccessible';
  LABEL[NV] = 'Not visited';
  var COLOR = {};
  COLOR[CF] = '#16a34a';
  COLOR[NCF] = '#f59e0b';
  COLOR[IA] = '#dc2626';
  COLOR[NV] = '#9ca3af';
  var STYLES = {
    streets: 'mapbox://styles/mapbox/light-v11',
    satellite: 'mapbox://styles/mapbox/satellite-streets-v12',
  };
  // With no Mapbox token (a local checkout) the page loads MapLibre and these open raster tiles instead.
  function raster(tiles, attribution) {
    return {
      version: 8,
      sources: {
        base: {
          type: 'raster',
          tiles: [tiles],
          tileSize: 256,
          attribution: attribution,
          maxzoom: 19,
        },
      },
      layers: [{ id: 'base', type: 'raster', source: 'base' }],
    };
  }
  var OPEN_STYLES = {
    streets: raster(
      'https://tile.openstreetmap.org/{z}/{x}/{y}.png',
      '&copy; OpenStreetMap contributors',
    ),
    satellite: raster(
      'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
      'Imagery &copy; Esri',
    ),
  };
  var gl = null; // mapboxgl or maplibregl
  function style(name) {
    return opts.mapboxToken ? STYLES[name] : OPEN_STYLES[name];
  }

  var opts, data, map, popup;
  var orderIds = []; // opportunity ids in round order (ticked and not)
  var ticked = {}; // id -> bool
  var result = null,
    taskId = null,
    picksKey = null;
  var picks = {}; // square index -> true
  var filters = {
    ward: '',
    show: 'all',
    status: {
      child_found: true,
      ncf: true,
      inaccessible: true,
      not_visited: true,
    },
    visits: 0,
    bld: 0,
    round: '',
  };
  var exportWards = {}; // ward_key -> bool
  var params = {};

  function $(id) {
    return document.getElementById(id);
  }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return {
        '&': '&amp;',
        '<': '&lt;',
        '>': '&gt;',
        '"': '&quot;',
        "'": '&#39;',
      }[c];
    });
  }
  function n(v) {
    return (v || 0).toLocaleString();
  }

  // ---------------------------------------------------------------- setup
  function oppsOf(programId) {
    return data.opportunities.filter(function (o) {
      return String(o.program) === String(programId);
    });
  }

  function fillPrograms() {
    var withOpps = data.programs.filter(function (p) {
      return oppsOf(p.id).length;
    });
    var sel = $('rt-program');
    sel.innerHTML = withOpps
      .map(function (p) {
        return (
          '<option value="' +
          esc(p.id) +
          '">' +
          esc(p.name) +
          ' (' +
          esc(p.id) +
          ')</option>'
        );
      })
      .join('');
    if (
      data.program_id &&
      withOpps.some(function (p) {
        return String(p.id) === String(data.program_id);
      })
    )
      sel.value = data.program_id;
    sel.onchange = fillLlos;
    fillLlos();
  }

  function fillLlos() {
    var orgs = {};
    oppsOf($('rt-program').value).forEach(function (o) {
      orgs[o.organization] = o.organization_name || o.organization;
    });
    var sel = $('rt-llo');
    sel.innerHTML = Object.keys(orgs)
      .sort(function (a, b) {
        return String(orgs[a]).localeCompare(orgs[b]);
      })
      .map(function (k) {
        return '<option value="' + esc(k) + '">' + esc(orgs[k]) + '</option>';
      })
      .join('');
    sel.onchange = fillOpps;
    fillOpps();
  }

  function fillOpps() {
    var llo = $('rt-llo').value;
    var opps = oppsOf($('rt-program').value).filter(function (o) {
      return o.organization === llo;
    });
    // Rounds are created in order, so the opportunity id is the starting round order.
    opps.sort(function (a, b) {
      return a.id - b.id;
    });
    orderIds = opps.map(function (o) {
      return o.id;
    });
    ticked = {};
    orderIds.forEach(function (id) {
      ticked[id] = true;
    });
    drawOpps();
  }

  function oppName(id) {
    var o = data.opportunities.find(function (x) {
      return x.id === id;
    });
    return o ? o.name : String(id);
  }

  function drawOpps() {
    var r = 0;
    $('rt-opps').innerHTML =
      orderIds
        .map(function (id, i) {
          var label = ticked[id] ? 'R' + r++ : '';
          return (
            '<div class="rt-opp' +
            (ticked[id] ? '' : ' off') +
            '">' +
            '<input type="checkbox" data-tick="' +
            esc(id) +
            '"' +
            (ticked[id] ? ' checked' : '') +
            '>' +
            '<span class="rt-round">' +
            label +
            '</span>' +
            '<span class="flex-1 text-sm">' +
            esc(oppName(id)) +
            ' <span class="text-gray-400">#' +
            esc(id) +
            '</span></span>' +
            '<button class="rt-btn sm" data-up="' +
            i +
            '"' +
            (i === 0 ? ' disabled' : '') +
            '>▲</button>' +
            '<button class="rt-btn sm" data-down="' +
            i +
            '"' +
            (i === orderIds.length - 1 ? ' disabled' : '') +
            '>▼</button></div>'
          );
        })
        .join('') ||
      '<div class="text-sm text-gray-500">No opportunities for this LLO.</div>';
  }

  function onOppsClick(e) {
    var t = e.target;
    if (t.dataset.tick) {
      ticked[t.dataset.tick] = t.checked;
      drawOpps();
      return;
    }
    var i =
      t.dataset.up != null
        ? +t.dataset.up
        : t.dataset.down != null
          ? +t.dataset.down
          : null;
    if (i == null) return;
    var j = t.dataset.up != null ? i - 1 : i + 1;
    var tmp = orderIds[i];
    orderIds[i] = orderIds[j];
    orderIds[j] = tmp;
    drawOpps();
  }

  function chosenRounds() {
    var r = 0;
    return orderIds
      .filter(function (id) {
        return ticked[id];
      })
      .map(function (id) {
        return { opportunity_id: id, label: 'R' + r++ };
      });
  }

  // ---------------------------------------------------------------- pull
  function post(url, body) {
    return fetch(url, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-CSRFToken': opts.csrfToken,
      },
      body: JSON.stringify(body),
      credentials: 'same-origin',
    });
  }

  // ------------------------------------------------------------ uploaded work-area files
  var uploads = []; // [{upload_id, name, work_areas, skipped, wards}]

  function drawUploads() {
    $('rt-uploads').innerHTML = uploads
      .map(function (u, i) {
        return (
          '<div class="rt-opp"><span class="rt-round">CSV ' +
          (i + 1) +
          '</span><span class="flex-1 text-sm">' +
          esc(u.name) +
          ' <span class="text-gray-500">' +
          n(u.work_areas) +
          ' work areas in ' +
          n(u.wards.length) +
          ' ward(s): ' +
          esc(u.wards.slice(0, 6).join(', ')) +
          (u.wards.length > 6 ? ' …' : '') +
          (u.skipped
            ? '; ' + n(u.skipped) + ' row(s) skipped (no slug or boundary)'
            : '') +
          '</span></span><button class="rt-btn sm" data-drop-upload="' +
          i +
          '">Remove</button></div>'
        );
      })
      .join('');
  }

  function addUploads(files) {
    var msg = $('rt-upload-msg');
    msg.textContent = '';
    Array.prototype.reduce
      .call(
        files,
        function (chain, file) {
          return chain.then(function () {
            msg.textContent = 'Reading ' + file.name + '…';
            var form = new FormData();
            form.append('file', file);
            return fetch(opts.uploadUrl, {
              method: 'POST',
              headers: { 'X-CSRFToken': opts.csrfToken },
              body: form,
              credentials: 'same-origin',
            })
              .then(function (r) {
                return r.json().then(function (j) {
                  if (!r.ok) throw new Error(j.error || r.statusText);
                  return j;
                });
              })
              .then(function (j) {
                uploads.push(j);
                drawUploads();
                msg.textContent = '';
              });
          });
        },
        Promise.resolve(),
      )
      .catch(function (e) {
        msg.textContent = e.message;
      });
  }

  function startPull() {
    var rounds = chosenRounds();
    $('rt-setup-msg').textContent = '';
    if (!rounds.length && !uploads.length) {
      $('rt-setup-msg').textContent =
        'Tick at least one opportunity, or add a work-area file.';
      return;
    }
    $('rt-pull').disabled = true;
    showProgress('Starting…', 0, 1);
    post(opts.startUrl, {
      program_id: +$('rt-program').value,
      rounds: rounds,
      uploads: uploads.map(function (u) {
        return u.upload_id;
      }),
      refresh: $('rt-refresh').checked,
    })
      .then(function (r) {
        return r.json().then(function (j) {
          if (!r.ok) throw new Error(j.error || r.statusText);
          return j;
        });
      })
      .then(function (j) {
        taskId = j.task_id;
        poll();
      })
      .catch(function (e) {
        $('rt-pull').disabled = false;
        $('rt-progress').classList.add('hidden');
        $('rt-setup-msg').textContent = e.message;
      });
  }

  function showProgress(msg, cur, total) {
    $('rt-progress').classList.remove('hidden');
    $('rt-progress-msg').textContent = msg;
    $('rt-progress-step').textContent =
      total > 1 ? 'Step ' + cur + ' of ' + total : '';
    $('rt-progress-bar').style.width =
      Math.max(2, Math.round((100 * cur) / Math.max(1, total))) + '%';
  }

  function poll() {
    fetch(opts.taskUrl + taskId + '/status/', { credentials: 'same-origin' })
      .then(function (r) {
        return r.json();
      })
      .then(function (p) {
        if (p.status === 'completed') {
          showProgress('Reading the result…', 1, 1);
          return loadResult();
        }
        if (p.status === 'failed')
          throw new Error(p.error || 'The pull failed.');
        if (p.status === 'running')
          showProgress(p.message, p.current_stage || 0, p.total_stages || 1);
        else showProgress(p.message || 'Waiting for a worker…', 0, 1);
        setTimeout(poll, 1500);
      })
      .catch(function (e) {
        $('rt-pull').disabled = false;
        $('rt-setup-msg').textContent = e.message;
        $('rt-progress').classList.add('hidden');
      });
  }

  function fetchResult(tries) {
    tries = tries || 0;
    return fetch(opts.taskUrl + taskId + '/result/', {
      credentials: 'same-origin',
    }).then(function (r) {
      // The result can trail the "completed" status by a moment: wait and ask again.
      if (r.status === 409 && tries < 5) {
        return new Promise(function (resolve) {
          setTimeout(resolve, 2000);
        }).then(function () {
          return fetchResult(tries + 1);
        });
      }
      return r.json().then(function (j) {
        if (!r.ok) throw new Error(j.error || r.statusText);
        return j;
      });
    });
  }

  function loadResult() {
    return fetchResult().then(function (j) {
      result = j;
      $('rt-pull').disabled = false;
      $('rt-progress').classList.add('hidden');
      picksKey =
        'rooftop-picks:' +
        result.rounds
          .map(function (r) {
            return r.uploaded ? 'csv:' + r.name : r.opportunity_id;
          })
          .join('-');
      loadPicks();
      showResults();
    });
  }

  // ---------------------------------------------------------------- rules
  function eligible(s) {
    if (s.status === CF)
      return s.hsd >= params.minVisits && !s.nbr[NCF] && !s.nbr[IA];
    if (s.status === NCF) return !s.nbr[CF] && !s.nbr[IA];
    return false;
  }

  function whyNot(s) {
    var out = [];
    if (s.status === CF) {
      if (s.hsd < params.minVisits)
        out.push(
          s.hsd + ' service-delivery visits, fewer than ' + params.minVisits,
        );
      if (s.nbr[NCF]) out.push(s.nbr[NCF] + ' NCF neighbour(s)');
      if (s.nbr[IA]) out.push(s.nbr[IA] + ' inaccessible neighbour(s)');
    } else if (s.status === NCF) {
      if (s.nbr[CF]) out.push(s.nbr[CF] + ' Child Found neighbour(s)');
      if (s.nbr[IA]) out.push(s.nbr[IA] + ' inaccessible neighbour(s)');
    } else out.push('neither Child Found nor NCF');
    return out.join('; ');
  }

  function loadPicks() {
    picks = {};
    var keys = [];
    try {
      keys = JSON.parse(localStorage.getItem(picksKey) || '[]');
    } catch (e) {
      keys = [];
    }
    var byKey = {};
    result.squares.forEach(function (s, i) {
      byKey[s.key] = i;
    });
    keys.forEach(function (k) {
      if (byKey[k] != null) picks[byKey[k]] = true;
    });
  }

  function savePicks() {
    var keys = Object.keys(picks).map(function (i) {
      return result.squares[i].key;
    });
    try {
      localStorage.setItem(picksKey, JSON.stringify(keys));
    } catch (e) {
      /* full or blocked: picks last this visit */
    }
  }

  // ---------------------------------------------------------------- results
  function wards() {
    var by = {};
    result.squares.forEach(function (s, i) {
      var w =
        by[s.ward_key] ||
        (by[s.ward_key] = {
          key: s.ward_key,
          name: s.ward || '(no ward)',
          idx: [],
        });
      w.idx.push(i);
    });
    return Object.keys(by)
      .map(function (k) {
        return by[k];
      })
      .sort(function (a, b) {
        return a.name.localeCompare(b.name);
      });
  }

  function showResults() {
    $('rt-results').classList.remove('hidden');
    $('rt-rounds').innerHTML = result.rounds
      .map(function (r) {
        return (
          '<span class="mr-3"><b>' +
          esc(r.label) +
          '</b> ' +
          esc(r.name) +
          (r.uploaded
            ? ': ' + n(r.work_areas) + ' WAs from the file, no visits</span>'
            : ' #' +
              esc(r.opportunity_id) +
              ': ' +
              n(r.work_areas) +
              ' WAs, ' +
              n(r.hsd) +
              ' service-delivery + ' +
              n(r.ncf) +
              ' NCF visits</span>')
        );
      })
      .join('');
    $('rt-rule-note').textContent =
      'Neighbours = the 8 touching squares (centres within ' +
      result.neighbour_m +
      ' m; squares are ' +
      result.square_m +
      ' m).' +
      (result.unplaced
        ? ' ' + result.unplaced + ' work area(s) without a location left out.'
        : '');
    $('rt-f-ward').innerHTML =
      '<option value="">All wards</option>' +
      wards()
        .map(function (w) {
          return (
            '<option value="' + esc(w.key) + '">' + esc(w.name) + '</option>'
          );
        })
        .join('');
    $('rt-f-round').innerHTML =
      '<option value="">Any</option>' +
      result.rounds
        .map(function (r, i) {
          return '<option value="' + i + '">' + esc(r.label) + '</option>';
        })
        .join('') +
      result.rounds
        .map(function (r, i) {
          return (
            '<option value="only' + i + '">Only ' + esc(r.label) + '</option>'
          );
        })
        .join('');
    $('rt-f-status').innerHTML = STATUS.map(function (st) {
      return (
        '<label class="mr-2"><input type="checkbox" data-st="' +
        st +
        '"' +
        (filters.status[st] ? ' checked' : '') +
        '> <span class="rt-dot" style="background:' +
        COLOR[st] +
        '"></span>' +
        LABEL[st] +
        '</label>'
      );
    }).join('');
    exportWards = {};
    refreshAll(true);
  }

  function refreshAll(fit) {
    drawTiles();
    drawWards();
    drawMap(fit);
  }

  function drawTiles() {
    var c = { all: result.squares.length },
      e = { cf: 0, ncf: 0 },
      p = 0;
    STATUS.forEach(function (st) {
      c[st] = 0;
    });
    result.squares.forEach(function (s, i) {
      c[s.status]++;
      if (eligible(s)) {
        if (s.status === CF) e.cf++;
        else e.ncf++;
      }
      if (picks[i]) p++;
    });
    var tiles = [
      ['Unique work areas', c.all, '#111827'],
      ['Child Found', c[CF], COLOR[CF]],
      ['NCF', c[NCF], COLOR[NCF]],
      ['Inaccessible', c[IA], COLOR[IA]],
      ['Not visited', c[NV], COLOR[NV]],
      ['Eligible Child Found', e.cf, COLOR[CF]],
      ['Eligible NCF', e.ncf, COLOR[NCF]],
      ['Picked', p, '#1d4ed8'],
    ];
    $('rt-tiles').innerHTML = tiles
      .map(function (t) {
        return (
          '<div class="rt-tile"><div class="n" style="color:' +
          t[2] +
          '">' +
          n(t[1]) +
          '</div><div class="l">' +
          t[0] +
          '</div></div>'
        );
      })
      .join('');
    var stale = Object.keys(picks).filter(function (i) {
      return !eligible(result.squares[i]);
    });
    var box = $('rt-stale');
    if (stale.length) {
      box.classList.remove('hidden');
      box.innerHTML =
        stale.length +
        ' picked work area(s) do not meet the rules under the current settings. They stay picked and are exported; the detail file says why. <button class="rt-btn sm" id="rt-drop-stale">Unpick them</button>';
      $('rt-drop-stale').onclick = function () {
        stale.forEach(function (i) {
          delete picks[i];
        });
        savePicks();
        refreshAll(false);
      };
    } else box.classList.add('hidden');
  }

  function wardStats(w) {
    var s = { all: w.idx.length, eCf: 0, eNcf: 0, pCf: 0, pNcf: 0, pOther: 0 };
    STATUS.forEach(function (st) {
      s[st] = 0;
    });
    w.idx.forEach(function (i) {
      var q = result.squares[i];
      s[q.status]++;
      if (eligible(q)) {
        if (q.status === CF) s.eCf++;
        else s.eNcf++;
      }
      if (picks[i]) {
        if (q.status === CF) s.pCf++;
        else if (q.status === NCF) s.pNcf++;
        else s.pOther++;
      }
    });
    return s;
  }

  function drawWards() {
    var head =
      '<tr><th>Export</th><th>Ward</th><th class="num">WAs</th><th class="num">Child Found</th><th class="num">NCF</th><th class="num">Inacc.</th><th class="num">Not visited</th>' +
      '<th class="num">Eligible CF</th><th class="num">Eligible NCF</th><th class="num">Picked CF</th><th class="num">Picked NCF</th><th class="num" title="Picked Inaccessible or Not visited work areas">Picked other</th><th></th></tr>';
    var rows = wards()
      .map(function (w) {
        var s = wardStats(w);
        var full = s.pCf >= params.cfTarget && s.pNcf >= params.ncfTarget;
        if (exportWards[w.key] == null) exportWards[w.key] = false;
        function picked(have, target) {
          return (
            '<span class="' +
            (have >= target ? 'rt-full' : have ? 'rt-short' : '') +
            '">' +
            have +
            ' / ' +
            target +
            '</span>'
          );
        }
        var can = s.eCf >= params.cfTarget && s.eNcf >= params.ncfTarget;
        return (
          '<tr><td><input type="checkbox" data-export="' +
          esc(w.key) +
          '"' +
          (exportWards[w.key] ? ' checked' : '') +
          '></td>' +
          '<td><a href="#" data-zoom="' +
          esc(w.key) +
          '" class="text-indigo-600 hover:underline">' +
          esc(w.name) +
          '</a>' +
          (full ? ' <i class="fa-solid fa-check text-green-600"></i>' : '') +
          '</td>' +
          '<td class="num">' +
          n(s.all) +
          '</td><td class="num">' +
          n(s[CF]) +
          '</td><td class="num">' +
          n(s[NCF]) +
          '</td><td class="num">' +
          n(s[IA]) +
          '</td><td class="num">' +
          n(s[NV]) +
          '</td>' +
          '<td class="num ' +
          (s.eCf < params.cfTarget ? 'rt-short' : '') +
          '">' +
          n(s.eCf) +
          '</td><td class="num ' +
          (s.eNcf < params.ncfTarget ? 'rt-short' : '') +
          '">' +
          n(s.eNcf) +
          '</td>' +
          '<td class="num">' +
          picked(s.pCf, params.cfTarget) +
          '</td><td class="num">' +
          picked(s.pNcf, params.ncfTarget) +
          '</td><td class="num">' +
          n(s.pOther) +
          '</td>' +
          '<td class="whitespace-nowrap"><button class="rt-btn sm" data-auto="' +
          esc(w.key) +
          '" title="' +
          (can
            ? ''
            : 'Fewer eligible areas than the targets: takes what there is') +
          '">Most visits first</button> ' +
          '<button class="rt-btn sm" data-clear="' +
          esc(w.key) +
          '">Clear</button></td></tr>'
        );
      })
      .join('');
    $('rt-wards').innerHTML = head + rows;
  }

  function autoFill(wardKey) {
    wards()
      .filter(function (w) {
        return !wardKey || w.key === wardKey;
      })
      .forEach(function (w) {
        w.idx.forEach(function (i) {
          delete picks[i];
        });
        var cf = [],
          nc = [];
        w.idx.forEach(function (i) {
          var s = result.squares[i];
          if (eligible(s)) (s.status === CF ? cf : nc).push(i);
        });
        function by(field) {
          return function (a, b) {
            var x = result.squares[a],
              y = result.squares[b];
            return (
              y[field] - x[field] ||
              y.buildings - x.buildings ||
              (x.slug < y.slug ? -1 : x.slug > y.slug ? 1 : 0)
            );
          };
        }
        cf.sort(by('hsd'))
          .slice(0, params.cfTarget)
          .forEach(function (i) {
            picks[i] = true;
          });
        nc.sort(by('ncf'))
          .slice(0, params.ncfTarget)
          .forEach(function (i) {
            picks[i] = true;
          });
      });
    savePicks();
    refreshAll(false);
  }

  function clearPicks(wardKey) {
    Object.keys(picks).forEach(function (i) {
      if (!wardKey || result.squares[i].ward_key === wardKey) delete picks[i];
    });
    savePicks();
    refreshAll(false);
  }

  function onWardsClick(e) {
    var t = e.target.closest(
      '[data-export],[data-zoom],[data-auto],[data-clear]',
    );
    if (!t) return;
    if (t.dataset.export != null) {
      exportWards[t.dataset.export] = t.checked;
      return;
    }
    e.preventDefault();
    if (t.dataset.zoom != null) {
      filters.ward = t.dataset.zoom;
      $('rt-f-ward').value = filters.ward;
      drawMap(true);
      $('rt-map').scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
    if (t.dataset.auto != null) autoFill(t.dataset.auto);
    if (t.dataset.clear != null) clearPicks(t.dataset.clear);
  }

  // ---------------------------------------------------------------- map
  function visible(s, i) {
    if (filters.ward && s.ward_key !== filters.ward) return false;
    if (!filters.status[s.status]) return false;
    if (filters.show === 'eligible' && !eligible(s)) return false;
    if (filters.show === 'ineligible' && eligible(s)) return false;
    if (filters.show === 'picked' && !picks[i]) return false;
    if (s.hsd + s.ncf < filters.visits) return false;
    if (s.buildings < filters.bld) return false;
    if (filters.round !== '') {
      var only = filters.round.indexOf('only') === 0,
        r = +filters.round.replace('only', '');
      var has = s.rounds.some(function (p) {
        return p.r === r;
      });
      if (!has || (only && s.rounds.length > 1)) return false;
    }
    return true;
  }

  function geojson() {
    var feats = [];
    result.squares.forEach(function (s, i) {
      if (!visible(s, i) || !s.ring) return;
      feats.push({
        type: 'Feature',
        id: i,
        geometry: { type: 'Polygon', coordinates: [s.ring] },
        properties: {
          i: i,
          status: s.status,
          eligible: eligible(s) ? 1 : 0,
          picked: picks[i] ? 1 : 0,
        },
      });
    });
    return { type: 'FeatureCollection', features: feats };
  }

  function addLayers() {
    if (map.getSource('sq')) return;
    map.addSource('sq', { type: 'geojson', data: geojson() });
    var color = [
      'match',
      ['get', 'status'],
      CF,
      COLOR[CF],
      NCF,
      COLOR[NCF],
      IA,
      COLOR[IA],
      COLOR[NV],
    ];
    map.addLayer({
      id: 'sq-fill',
      type: 'fill',
      source: 'sq',
      paint: {
        'fill-color': color,
        'fill-opacity': ['case', ['==', ['get', 'eligible'], 1], 0.8, 0.28],
      },
    });
    map.addLayer({
      id: 'sq-line',
      type: 'line',
      source: 'sq',
      paint: {
        'line-color': ['case', ['==', ['get', 'picked'], 1], '#1d4ed8', color],
        'line-width': ['case', ['==', ['get', 'picked'], 1], 3, 0.6],
      },
    });
    if (map._rtHandlers) return; // layer listeners outlive a style change: register them once
    map._rtHandlers = true;
    map.on('click', 'sq-fill', function (e) {
      openPopup(e.features[0].properties.i, e.lngLat);
    });
    map.on('mouseenter', 'sq-fill', function () {
      map.getCanvas().style.cursor = 'pointer';
    });
    map.on('mouseleave', 'sq-fill', function () {
      map.getCanvas().style.cursor = '';
    });
  }

  function drawMap(fit) {
    gl = opts.mapboxToken ? window.mapboxgl : window.maplibregl;
    if (!gl) {
      $('rt-map').innerHTML =
        '<div class="p-4 text-sm text-gray-500">The map library did not load.</div>';
      return;
    }
    var data_ = geojson();
    if (!map) {
      if (opts.mapboxToken) gl.accessToken = opts.mapboxToken;
      map = new gl.Map({
        container: 'rt-map',
        style: style('streets'),
        center: [
          result.squares[0] ? result.squares[0].lon : 8,
          result.squares[0] ? result.squares[0].lat : 10,
        ],
        zoom: 11,
      });
      map.addControl(new gl.NavigationControl(), 'top-right');
      map.on('style.load', function () {
        addLayers();
        map.getSource('sq').setData(geojson());
      });
      map.once('load', function () {
        fitTo(data_);
      });
      return;
    }
    if (map.getSource('sq')) map.getSource('sq').setData(data_);
    if (fit) fitTo(data_);
  }

  function fitTo(fc) {
    if (!fc.features.length) return;
    var b = new gl.LngLatBounds();
    fc.features.forEach(function (f) {
      f.geometry.coordinates[0].forEach(function (p) {
        b.extend(p);
      });
    });
    map.fitBounds(b, { padding: 30, maxZoom: 17, duration: 0 });
  }

  function openPopup(i, lngLat) {
    var s = result.squares[i];
    var ok = eligible(s);
    var rows = result.rounds
      .map(function (r, ri) {
        var p = s.rounds.find(function (x) {
          return x.r === ri;
        });
        return (
          '<tr><td>' +
          esc(r.label) +
          '</td><td>' +
          (p ? esc(p.slug) : '—') +
          '</td><td>' +
          (p ? esc(p.status || 'from file') : 'not in round') +
          '</td><td class="num">' +
          (p ? p.hsd : '') +
          '</td><td class="num">' +
          (p ? p.ncf : '') +
          '</td></tr>'
        );
      })
      .join('');
    var nb =
      STATUS.filter(function (st) {
        return s.nbr[st];
      })
        .map(function (st) {
          return s.nbr[st] + ' ' + LABEL[st];
        })
        .join(', ') || 'none';
    var html =
      '<div><b>' +
      esc(s.slug) +
      '</b> · ' +
      esc(s.ward) +
      '</div>' +
      '<div><span class="rt-pill" style="background:' +
      COLOR[s.status] +
      '22;color:' +
      COLOR[s.status] +
      '">' +
      LABEL[s.status] +
      '</span> ' +
      s.hsd +
      ' service-delivery, ' +
      s.ncf +
      ' NCF visits · ' +
      s.buildings +
      ' buildings</div>' +
      '<table class="rt-table mt-1"><tr><th>Round</th><th>Slug</th><th>Connect</th><th class="num">HSD</th><th class="num">NCF</th></tr>' +
      rows +
      '</table>' +
      '<div class="mt-1">Neighbours: ' +
      nb +
      '</div>' +
      (ok
        ? ''
        : '<div class="mt-1 text-amber-700">Does not meet the rules: ' +
          esc(whyNot(s)) +
          '</div>') +
      '<button class="rt-btn sm mt-2" id="rt-toggle">' +
      (picks[i] ? 'Unpick' : 'Pick') +
      '</button>';
    if (popup) popup.remove();
    popup = new gl.Popup({ maxWidth: '320px' })
      .setLngLat(lngLat)
      .setHTML(html)
      .addTo(map);
    var btn = document.getElementById('rt-toggle');
    if (btn)
      btn.onclick = function () {
        if (picks[i]) delete picks[i];
        else picks[i] = true;
        savePicks();
        popup.remove();
        refreshAll(false);
      };
  }

  // ---------------------------------------------------------------- export
  function doExport(which) {
    var chosen = Object.keys(exportWards).filter(function (k) {
      return exportWards[k];
    });
    var msg = $('rt-export-msg');
    if (!chosen.length) {
      msg.textContent = 'Tick at least one ward in the table.';
      return;
    }
    var keys = Object.keys(picks)
      .filter(function (i) {
        return exportWards[result.squares[i].ward_key];
      })
      .map(function (i) {
        return result.squares[i].key;
      });
    msg.textContent =
      'Preparing ' +
      keys.length +
      ' work areas from ' +
      chosen.length +
      ' ward(s)…';
    post(opts.taskUrl + taskId + '/export/', {
      keys: keys,
      min_visits: params.minVisits,
      which: which,
    })
      .then(function (r) {
        if (!r.ok)
          return r.json().then(function (j) {
            throw new Error(j.error || r.statusText);
          });
        return r.blob().then(function (b) {
          var a = document.createElement('a');
          a.href = URL.createObjectURL(b);
          a.download =
            which === 'detail'
              ? 'rooftop_wa_pick_detail.csv'
              : 'rooftop_wa_pick_connect_upload.csv';
          document.body.appendChild(a);
          a.click();
          a.remove();
          msg.textContent =
            'Downloaded ' +
            keys.length +
            ' work areas from ' +
            chosen.length +
            ' ward(s).';
        });
      })
      .catch(function (e) {
        msg.textContent = e.message;
      });
  }

  // ---------------------------------------------------------------- wiring
  function readParams() {
    params.minVisits = Math.max(0, parseInt($('rt-min-visits').value, 10) || 0);
    params.cfTarget = Math.max(0, parseInt($('rt-cf-target').value, 10) || 0);
    params.ncfTarget = Math.max(0, parseInt($('rt-ncf-target').value, 10) || 0);
  }

  function seg(id, onPick) {
    $(id).addEventListener('click', function (e) {
      var b = e.target.closest('button');
      if (!b) return;
      Array.prototype.forEach.call(
        $(id).querySelectorAll('button'),
        function (x) {
          x.classList.toggle('on', x === b);
        },
      );
      onPick(b.dataset.v);
    });
  }

  function init(o) {
    opts = o;
    data = o.data;
    $('rt-min-visits').value = data.defaults.min_visits;
    $('rt-cf-target').value = data.defaults.child_found_per_ward;
    $('rt-ncf-target').value = data.defaults.ncf_per_ward;
    $('rt-evc').textContent = data.defaults.expected_visits;
    readParams();
    fillPrograms();
    $('rt-opps').addEventListener('click', onOppsClick);
    $('rt-pull').onclick = startPull;
    $('rt-upload').onchange = function () {
      addUploads(this.files);
      this.value = '';
    };
    $('rt-uploads').onclick = function (e) {
      var i = e.target.dataset.dropUpload;
      if (i == null) return;
      uploads.splice(+i, 1);
      drawUploads();
    };
    ['rt-min-visits', 'rt-cf-target', 'rt-ncf-target'].forEach(function (id) {
      $(id).addEventListener('change', function () {
        readParams();
        if (result) refreshAll(false);
      });
    });
    $('rt-f-ward').onchange = function () {
      filters.ward = this.value;
      drawMap(true);
    };
    $('rt-f-status').addEventListener('change', function (e) {
      if (e.target.dataset.st) {
        filters.status[e.target.dataset.st] = e.target.checked;
        drawMap(false);
      }
    });
    $('rt-f-visits').onchange = function () {
      filters.visits = parseInt(this.value, 10) || 0;
      drawMap(false);
    };
    $('rt-f-bld').onchange = function () {
      filters.bld = parseInt(this.value, 10) || 0;
      drawMap(false);
    };
    $('rt-f-round').onchange = function () {
      filters.round = this.value;
      drawMap(false);
    };
    seg('rt-f-show', function (v) {
      filters.show = v;
      drawMap(false);
    });
    seg('rt-style', function (v) {
      if (map) map.setStyle(style(v));
    });
    $('rt-wards').addEventListener('click', onWardsClick);
    $('rt-wards').addEventListener('change', onWardsClick);
    $('rt-auto-all').onclick = function () {
      autoFill('');
    };
    $('rt-clear-all').onclick = function () {
      if (confirm('Clear every pick in every ward?')) clearPicks('');
    };
    $('rt-export-connect').onclick = function () {
      doExport('connect');
    };
    $('rt-export-detail').onclick = function () {
      doExport('detail');
    };
  }

  return {
    init: init,
    _eligible: function (s, minVisits) {
      params.minVisits = minVisits;
      return eligible(s);
    },
  };
})();
