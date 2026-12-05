/*
 * Where we work — proven delivery by admin area (server side: pulse/where.py).
 *
 * The server stores one payload: areas, and rows of
 *   [area, service, program, opp|null, n, n_attributed, last]
 * where a row with an opp is a held visit (attributable to an opportunity and its
 * LLO) and a row without one is the part of the grid no held visit covers
 * (service and program only). Everything below is a filter over those rows, so
 * every number on screen is recomputed for the current selection.
 *
 * The pure part (PulseWhere.*) is tested in where.test.js; init() does the DOM.
 */
(function (global) {
  'use strict';

  // Distinct on the dark basemap and from each other; assigned to services in
  // payload order, so a service keeps its colour while the filters change.
  var PALETTE = [
    '#f4a261',
    '#2a9d8f',
    '#e76f51',
    '#8ab17d',
    '#e9c46a',
    '#6d9dc5',
    '#c77dff',
    '#ff6b9a',
    '#4cc9f0',
    '#b5838d',
    '#90be6d',
    '#f9844a',
  ];

  function serviceColours(services) {
    var out = {};
    Object.keys(services)
      .sort()
      .forEach(function (s, i) {
        out[s] = PALETTE[i % PALETTE.length];
      });
    return out;
  }

  function asList(v) {
    if (v == null || v === '') return [];
    return Array.isArray(v) ? v.map(String) : [String(v)];
  }

  /* f: {status: ''|'active'|'inactive', country, l1, l2, l3,
   *     services: [], orgs: [], opps: []}   (an empty list means all)
   * The single-value keys service / org / opp are still accepted.
   *
   * LLO, opportunity and status filters can only match rows that carry an
   * opportunity: a row without one is history no held visit covers, so its
   * opportunity -- and whether that opportunity is active -- is unknown. Such
   * rows drop out rather than being shown under a status they may not have. */
  function filterRows(data, f) {
    var areas = data.areas;
    var opps = data.opps;
    var services = asList(f.services || f.service);
    var orgs = asList(f.orgs || f.org);
    var oppIds = asList(f.opps || f.opp);
    return data.rows.filter(function (r) {
      var a = areas[r[0]];
      if (f.country && a.c !== f.country) return false;
      if (f.l1 && a.n[0] !== f.l1) return false;
      if (f.l2 && a.n[1] !== f.l2) return false;
      if (f.l3 && a.n[2] !== f.l3) return false;
      if (services.length && services.indexOf(String(r[1])) < 0) return false;
      var opp = r[3] != null ? opps[String(r[3])] : null;
      if (orgs.length || oppIds.length || f.status) {
        if (!opp) return false;
        if (orgs.length && orgs.indexOf(String(opp.org)) < 0) return false;
        if (oppIds.length && oppIds.indexOf(String(r[3])) < 0) return false;
        if (f.status === 'active' && !opp.active) return false;
        if (f.status === 'inactive' && opp.active) return false;
      }
      return true;
    });
  }

  /* area index -> sorted list of services with any delivery in `rows`. */
  function areaServices(rows) {
    var out = {};
    rows.forEach(function (r) {
      if (!(r[4] > 0 || r[5] > 0)) return;
      var s = (out[r[0]] = out[r[0]] || {});
      s[r[1]] = true;
    });
    Object.keys(out).forEach(function (k) {
      out[k] = Object.keys(out[k]).sort();
    });
    return out;
  }

  /* One table row per area: its total services, latest opp end date, and one
   * child per (service, opportunity) -- or per (service, program) for history
   * no held visit covers -- ordered by service, then LLO, then opportunity. */
  function buildTable(data, rows) {
    var byArea = {};
    rows.forEach(function (r) {
      var t = (byArea[r[0]] = byArea[r[0]] || {
        area: data.areas[r[0]],
        total: 0,
        end: null,
        children: {},
      });
      t.total += r[4];
      var opp = r[3] != null ? data.opps[String(r[3])] : null;
      var key =
        r[1] + '|' + (opp ? 'o' + r[3] : 'p' + (r[2] == null ? '-' : r[2]));
      var c = (t.children[key] = t.children[key] || {
        service: r[1],
        serviceName: data.services[r[1]] || r[1],
        kind: opp ? 'opp' : 'history',
        opp: opp ? String(r[3]) : null,
        oppName: opp ? opp.name : null,
        org: opp ? opp.org : null,
        orgName: opp && opp.org ? data.orgs[opp.org] || opp.org : null,
        program: r[2] != null ? data.programs[String(r[2])] || null : null,
        end: opp ? opp.end : null,
        connectUrl: opp ? opp.connect_url || null : null,
        n: 0,
      });
      c.n += r[4];
      if (opp && opp.end && (!t.end || opp.end > t.end)) t.end = opp.end;
    });
    function txt(v) {
      return String(v == null ? '' : v);
    }
    return Object.keys(byArea)
      .map(function (k) {
        var t = byArea[k];
        t.children = Object.keys(t.children)
          .map(function (c) {
            return t.children[c];
          })
          .sort(function (a, b) {
            return (
              txt(a.serviceName).localeCompare(txt(b.serviceName)) ||
              (a.kind === b.kind ? 0 : a.kind === 'opp' ? -1 : 1) ||
              txt(a.orgName).localeCompare(txt(b.orgName)) ||
              txt(a.oppName).localeCompare(txt(b.oppName))
            );
          });
        return t;
      })
      .sort(function (a, b) {
        return (
          txt(a.area.c).localeCompare(txt(b.area.c)) ||
          txt(a.area.n[0]).localeCompare(txt(b.area.n[0])) ||
          txt(a.area.n[1]).localeCompare(txt(b.area.n[1])) ||
          txt(a.area.n[2]).localeCompare(txt(b.area.n[2]))
        );
      });
  }

  /* What a click on an area says: where it is, what was delivered, by whom. */
  function areaSummary(data, rows, idx) {
    var services = {};
    var llos = {};
    var total = 0;
    rows.forEach(function (r) {
      if (r[0] !== idx) return;
      total += r[4];
      services[r[1]] = (services[r[1]] || 0) + r[4];
      var opp = r[3] != null ? data.opps[String(r[3])] : null;
      if (opp && opp.org) llos[data.orgs[opp.org] || opp.org] = true;
    });
    var a = data.areas[idx];
    return {
      place: a.n.filter(Boolean).join(' › '),
      country: (data.countries[a.c] || {}).name || a.c,
      total: total,
      services: Object.keys(services)
        .sort(function (x, y) {
          return services[y] - services[x];
        })
        .map(function (s) {
          return [data.services[s] || s, services[s]];
        }),
      llos: Object.keys(llos).sort(),
    };
  }

  function csvCell(v) {
    var s = v == null ? '' : String(v);
    return /[",\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
  }

  /* The table as CSV: one line per service × LLO × opportunity in each area. */
  function tableCsv(data, table) {
    var lines = [
      [
        'Country',
        'Level 1',
        'Level 2',
        'Level 3',
        'Service',
        'LLO',
        'Opportunity',
        'Program',
        'Opp end date',
        'Services delivered',
        'Connect link',
      ],
    ];
    table.forEach(function (t) {
      var country = (data.countries[t.area.c] || {}).name || t.area.c;
      t.children.forEach(function (c) {
        lines.push([
          country,
          t.area.n[0],
          t.area.n[1],
          t.area.n[2],
          c.serviceName,
          c.kind === 'opp' ? c.orgName : '(not attributed)',
          c.kind === 'opp' ? c.oppName : '',
          c.program,
          c.end,
          c.n,
          c.connectUrl,
        ]);
      });
    });
    return lines
      .map(function (l) {
        return l.map(csvCell).join(',');
      })
      .join('\n');
  }

  /* Diagonal stripes, one band per colour; a single colour is a solid fill.
   * Returns RGBA pixels for map.addImage. */
  function stripePixels(colours, size) {
    size = size || 24;
    var data = new Uint8Array(size * size * 4);
    var rgb = colours.map(function (hex) {
      var v = parseInt(hex.slice(1), 16);
      return [(v >> 16) & 255, (v >> 8) & 255, v & 255];
    });
    var band = size / Math.max(rgb.length, 1) / 2;
    for (var y = 0; y < size; y++) {
      for (var x = 0; x < size; x++) {
        var c = rgb[Math.floor(((x + y) % size) / band) % rgb.length];
        var i = (y * size + x) * 4;
        data[i] = c[0];
        data[i + 1] = c[1];
        data[i + 2] = c[2];
        data[i + 3] = 200;
      }
    }
    return { width: size, height: size, data: data };
  }

  var PulseWhere = {
    serviceColours: serviceColours,
    filterRows: filterRows,
    areaServices: areaServices,
    buildTable: buildTable,
    areaSummary: areaSummary,
    tableCsv: tableCsv,
    stripePixels: stripePixels,
  };
  global.PulseWhere = PulseWhere;

  /* ---------------------------------------------------------------- DOM -- */

  function el(tag, attrs, text) {
    var e = global.document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) {
      if (k === 'class') e.className = attrs[k];
      else e.setAttribute(k, attrs[k]);
    });
    if (text != null) e.textContent = text;
    return e;
  }

  function fmt(n) {
    return n ? Number(n).toLocaleString() : '';
  }

  function uniq(list) {
    var seen = {};
    return list.filter(function (x) {
      if (x == null || x === '' || seen[x]) return false;
      seen[x] = true;
      return true;
    });
  }

  function fillSelect(select, entries, allLabel) {
    var current = select.value;
    select.innerHTML = '';
    select.appendChild(el('option', { value: '' }, allLabel));
    entries.forEach(function (e) {
      select.appendChild(el('option', { value: e[0] }, e[1]));
    });
    if (
      current &&
      entries.some(function (e) {
        return String(e[0]) === current;
      })
    )
      select.value = current;
  }

  /* A multi-select: a dropdown of checkboxes with a search box. Nothing ticked
   * means "all". Options can be replaced; ticks that remain on offer are kept. */
  function multiSelect(host, allLabel, onChange) {
    var details = el('details', { class: 'where-ms' });
    var summary = el('summary', {}, allLabel);
    var panel = el('div', { class: 'where-ms-panel' });
    var search = el('input', {
      type: 'search',
      placeholder: 'Search…',
      class: 'where-ms-search',
    });
    var clear = el(
      'button',
      { type: 'button', class: 'where-ms-clear' },
      'Clear',
    );
    var list = el('div', { class: 'where-ms-list' });
    panel.appendChild(search);
    panel.appendChild(clear);
    panel.appendChild(list);
    details.appendChild(summary);
    details.appendChild(panel);
    host.appendChild(details);
    var chosen = {};
    var options = [];

    function label() {
      var n = Object.keys(chosen).length;
      if (!n) summary.textContent = allLabel;
      else if (n === 1) {
        var only = Object.keys(chosen)[0];
        var hit = options.filter(function (o) {
          return String(o[0]) === only;
        })[0];
        summary.textContent = hit ? hit[1] : '1 selected';
      } else summary.textContent = n + ' selected';
    }
    function draw() {
      var q = search.value.toLowerCase();
      list.innerHTML = '';
      options.forEach(function (o) {
        if (q && String(o[1]).toLowerCase().indexOf(q) < 0) return;
        var row = el('label', { class: 'where-ms-item' });
        var box = el('input', { type: 'checkbox', value: String(o[0]) });
        box.checked = !!chosen[String(o[0])];
        box.addEventListener('change', function () {
          if (box.checked) chosen[box.value] = true;
          else delete chosen[box.value];
          label();
          onChange();
        });
        row.appendChild(box);
        row.appendChild(global.document.createTextNode(' ' + o[1]));
        list.appendChild(row);
      });
    }
    search.addEventListener('input', draw);
    clear.addEventListener('click', function () {
      chosen = {};
      label();
      draw();
      onChange();
    });
    return {
      values: function () {
        return Object.keys(chosen);
      },
      setOptions: function (opts) {
        options = opts;
        var offered = {};
        opts.forEach(function (o) {
          offered[String(o[0])] = true;
        });
        Object.keys(chosen).forEach(function (k) {
          if (!offered[k]) delete chosen[k];
        });
        label();
        draw();
      },
    };
  }

  function init(root) {
    var status = global.document.getElementById('where-status');
    Promise.all([
      fetch(root.getAttribute('data-endpoint'), {
        credentials: 'same-origin',
      }).then(function (r) {
        return r.json();
      }),
      fetch(root.getAttribute('data-geo-endpoint'), {
        credentials: 'same-origin',
      }).then(function (r) {
        return r.json();
      }),
    ])
      .then(function (res) {
        if (!res[0] || !res[0].rows) {
          status.textContent =
            (res[0] && res[0].error) ||
            'The where-we-work data has not been built yet.';
          return;
        }
        render(root, res[0], res[1], status);
      })
      .catch(function (err) {
        // Log the real error: this catch also wraps render(), and a bare
        // message would make a drawing bug look like a data outage.
        if (global.console) global.console.error('[where] ', err);
        status.textContent = 'Could not load the where-we-work data.';
      });
  }

  function render(root, data, geo, status) {
    var doc = global.document;
    var colours = serviceColours(data.services);
    var areaIndex = {};
    data.areas.forEach(function (a, i) {
      areaIndex[a.id] = i;
    });

    status.textContent =
      'Built ' +
      String(data.generated_at).slice(0, 16).replace('T', ' ') +
      ' UTC. ' +
      'Every service shown is a visit recorded in Connect, with its opportunity and LLO.' +
      (data.unbacked_history_services
        ? ' ' +
          Number(data.unbacked_history_services).toLocaleString() +
          ' older services that Labs counted before it kept visit records have no visit in ' +
          'Connect behind them, so they are not shown.'
        : '');

    var controls = {
      status: doc.getElementById('f-status'),
      country: doc.getElementById('f-country'),
      l1: doc.getElementById('f-l1'),
      l2: doc.getElementById('f-l2'),
      l3: doc.getElementById('f-l3'),
    };
    var multi = {
      services: multiSelect(
        doc.getElementById('f-service'),
        'All services',
        function () {
          update();
        },
      ),
      orgs: multiSelect(doc.getElementById('f-org'), 'All LLOs', function () {
        update();
      }),
      opps: multiSelect(
        doc.getElementById('f-opp'),
        'All opportunities',
        function () {
          update();
        },
      ),
    };

    multi.services.setOptions(
      Object.keys(data.services)
        .sort(function (a, b) {
          return data.services[a].localeCompare(data.services[b]);
        })
        .map(function (s) {
          return [s, data.services[s]];
        }),
    );
    multi.orgs.setOptions(
      Object.keys(data.orgs)
        .sort(function (a, b) {
          return data.orgs[a].localeCompare(data.orgs[b]);
        })
        .map(function (s) {
          return [s, data.orgs[s]];
        }),
    );
    fillSelect(
      controls.country,
      Object.keys(data.countries)
        .sort()
        .map(function (c) {
          return [c, data.countries[c].name];
        }),
      'All countries',
    );

    function current() {
      var f = {};
      Object.keys(controls).forEach(function (k) {
        f[k] = controls[k].value;
      });
      Object.keys(multi).forEach(function (k) {
        f[k] = multi[k].values();
      });
      return f;
    }

    // The admin and opportunity menus narrow to what the other filters leave.
    function refreshMenus(f) {
      var scoped = filterRows(data, {
        country: f.country,
        services: f.services,
        status: f.status,
        orgs: f.orgs,
      });
      var areasIn = uniq(
        scoped.map(function (r) {
          return r[0];
        }),
      ).map(function (i) {
        return data.areas[i];
      });
      var labels = f.country
        ? data.countries[f.country].level_names
        : ['Level 1', 'Level 2', 'Level 3'];
      function names(lvl, ok) {
        return uniq(
          areasIn.filter(ok).map(function (a) {
            return a.n[lvl];
          }),
        )
          .sort()
          .map(function (n) {
            return [n, n];
          });
      }
      fillSelect(
        controls.l1,
        names(0, function () {
          return true;
        }),
        'All ' + labels[0],
      );
      fillSelect(
        controls.l2,
        names(1, function (a) {
          return !controls.l1.value || a.n[0] === controls.l1.value;
        }),
        'All ' + labels[1],
      );
      fillSelect(
        controls.l3,
        names(2, function (a) {
          return (
            (!controls.l1.value || a.n[0] === controls.l1.value) &&
            (!controls.l2.value || a.n[1] === controls.l2.value)
          );
        }),
        'All ' + labels[2],
      );
      multi.opps.setOptions(
        uniq(
          scoped.map(function (r) {
            return r[3] == null ? null : String(r[3]);
          }),
        )
          .map(function (id) {
            var o = data.opps[id];
            return [
              id,
              o.name + (o.org ? ' — ' + (data.orgs[o.org] || o.org) : ''),
            ];
          })
          .sort(function (a, b) {
            return a[1].localeCompare(b[1]);
          }),
      );
    }

    var map = null;
    // Set by the map's 'load' event. Not isStyleLoaded(): on Mapbox v3 it can
    // still be false inside the load handler, which left the map empty.
    var mapReady = false;
    var patterns = {};
    var lastRows = [];
    function patternFor(svcs) {
      var name = 'where-' + svcs.join('+');
      if (!patterns[name] && map) {
        map.addImage(
          name,
          stripePixels(
            svcs.map(function (s) {
              return colours[s];
            }),
          ),
        );
        patterns[name] = true;
      }
      return name;
    }

    function popupContent(idx) {
      var s = areaSummary(data, lastRows, idx);
      var box = el('div', { class: 'where-pop' });
      box.appendChild(el('div', { class: 'where-pop-place' }, s.place));
      box.appendChild(
        el(
          'div',
          { class: 'where-pop-country' },
          s.country + ' · ' + fmt(s.total) + ' services',
        ),
      );
      box.appendChild(el('div', { class: 'where-pop-head' }, 'Services'));
      s.services.forEach(function (x) {
        box.appendChild(
          el('div', { class: 'where-pop-line' }, x[0] + ': ' + fmt(x[1])),
        );
      });
      box.appendChild(el('div', { class: 'where-pop-head' }, 'LLOs'));
      if (s.llos.length) {
        s.llos.forEach(function (n) {
          box.appendChild(el('div', { class: 'where-pop-line' }, n));
        });
      } else {
        box.appendChild(
          el(
            'div',
            { class: 'where-pop-line' },
            'Not attributed (older delivery)',
          ),
        );
      }
      return box;
    }

    function drawMap(rows) {
      if (!map || !mapReady) return;
      var svcByArea = areaServices(rows);
      var features = (geo.features || [])
        .map(function (f) {
          var idx = areaIndex[f.id];
          var svcs = svcByArea[idx];
          return {
            type: 'Feature',
            id: idx,
            properties: {
              id: f.id,
              idx: idx,
              pat: svcs ? patternFor(svcs) : '',
            },
            geometry: f.geometry,
          };
        })
        .filter(function (f) {
          return f.properties.pat;
        });
      var fc = { type: 'FeatureCollection', features: features };
      var src = map.getSource('where-areas');
      if (src) src.setData(fc);
      else {
        map.addSource('where-areas', { type: 'geojson', data: fc });
        map.addLayer({
          id: 'where-fill',
          type: 'fill',
          source: 'where-areas',
          paint: { 'fill-pattern': ['get', 'pat'], 'fill-opacity': 0.85 },
        });
        map.addLayer({
          id: 'where-line',
          type: 'line',
          source: 'where-areas',
          paint: {
            'line-color': '#ffffff',
            'line-opacity': 0.35,
            'line-width': 0.5,
          },
        });
        map.on('click', 'where-fill', function (e) {
          new global.mapboxgl.Popup({
            className: 'where-popup',
            maxWidth: '320px',
          })
            .setLngLat(e.lngLat)
            .setDOMContent(popupContent(e.features[0].properties.idx))
            .addTo(map);
        });
        map.on('mouseenter', 'where-fill', function () {
          map.getCanvas().style.cursor = 'pointer';
        });
        map.on('mouseleave', 'where-fill', function () {
          map.getCanvas().style.cursor = '';
        });
      }
      if (features.length && global.ConnectMap)
        global.ConnectMap.fit(map, fc, 30);
    }

    function drawLegend(rows) {
      var legend = doc.getElementById('where-legend');
      legend.innerHTML = '';
      uniq(
        rows.map(function (r) {
          return r[1];
        }),
      )
        .sort()
        .forEach(function (s) {
          var item = el('span', { class: 'where-key' });
          var sw = el('i', { class: 'where-swatch' });
          sw.style.background = colours[s];
          item.appendChild(sw);
          item.appendChild(doc.createTextNode(data.services[s]));
          legend.appendChild(item);
        });
      legend.appendChild(
        el(
          'span',
          { class: 'where-key' },
          'Striped: more than one service in the area',
        ),
      );
    }

    var lastTable = [];
    function drawTable(rows, f) {
      var table = buildTable(data, rows);
      lastTable = table;
      var labels = f.country
        ? data.countries[f.country].level_names
        : ['Level 1', 'Level 2', 'Level 3'];
      var wrap = doc.getElementById('where-table');
      wrap.innerHTML = '';
      var t = el('table', { class: 'where-table' });
      var head = el('tr');
      [
        '',
        'Country',
        labels[0],
        labels[1],
        labels[2],
        'Opp end date',
        'Services delivered',
      ].forEach(function (h, i) {
        head.appendChild(el('th', i === 6 ? { class: 'num' } : {}, h));
      });
      var thead = el('thead');
      thead.appendChild(head);
      t.appendChild(thead);
      var body = el('tbody');
      table.forEach(function (row) {
        var tr = el('tr', { class: 'where-area' });
        // A real button, so the expansion works from the keyboard too.
        var cell = el('td', { class: 'where-toggle' });
        var toggle = el(
          'button',
          {
            type: 'button',
            class: 'where-expand',
            'aria-expanded': 'false',
            'aria-label': 'Show services, LLOs and opportunities in this area',
          },
          '▸',
        );
        cell.appendChild(toggle);
        tr.appendChild(cell);
        tr.appendChild(el('td', {}, data.countries[row.area.c].name));
        [0, 1, 2].forEach(function (i) {
          tr.appendChild(
            el(
              'td',
              {},
              row.area.n[i] || (i + 1 > row.area.lv ? 'not loaded' : ''),
            ),
          );
        });
        tr.appendChild(el('td', {}, row.end || ''));
        tr.appendChild(el('td', { class: 'num' }, fmt(row.total)));
        body.appendChild(tr);
        var kids = row.children.map(function (c) {
          var k = el('tr', { class: 'where-child', hidden: 'hidden' });
          k.appendChild(el('td'));
          var td = el('td', { colspan: '4' });
          var who =
            c.kind === 'opp'
              ? [c.serviceName, c.orgName, c.oppName]
              : [
                  c.serviceName,
                  'not attributed',
                  c.program || 'program not recorded',
                ];
          td.appendChild(doc.createTextNode(who.filter(Boolean).join(' — ')));
          if (c.connectUrl) {
            td.appendChild(doc.createTextNode(' '));
            td.appendChild(
              el(
                'a',
                {
                  href: c.connectUrl,
                  target: '_blank',
                  rel: 'noopener',
                  class: 'where-connect',
                },
                'Open in Connect ↗',
              ),
            );
          }
          k.appendChild(td);
          k.appendChild(el('td', {}, c.end || ''));
          k.appendChild(el('td', { class: 'num' }, fmt(c.n)));
          body.appendChild(k);
          return k;
        });
        toggle.addEventListener('click', function () {
          var open = toggle.getAttribute('aria-expanded') === 'true';
          toggle.setAttribute('aria-expanded', open ? 'false' : 'true');
          toggle.textContent = open ? '▸' : '▾';
          kids.forEach(function (k) {
            if (open) k.setAttribute('hidden', 'hidden');
            else k.removeAttribute('hidden');
          });
        });
      });
      t.appendChild(body);
      wrap.appendChild(t);
      doc.getElementById('where-count').textContent =
        table.length.toLocaleString() + ' areas with proven delivery';
    }

    doc.getElementById('where-csv').addEventListener('click', function () {
      var blob = new global.Blob([tableCsv(data, lastTable)], {
        type: 'text/csv;charset=utf-8',
      });
      var a = el('a', {
        href: global.URL.createObjectURL(blob),
        download:
          'where-we-work-' + new Date().toISOString().slice(0, 10) + '.csv',
      });
      doc.body.appendChild(a);
      a.click();
      a.remove();
    });

    function update() {
      refreshMenus(current());
      var f = current();
      var rows = filterRows(data, f);
      lastRows = rows;
      drawLegend(rows);
      drawTable(rows, f);
      drawMap(rows);
    }

    Object.keys(controls).forEach(function (k) {
      controls[k].addEventListener('change', update);
    });

    // The table first: the map is the part that can fail (no token, no WebGL),
    // and it must never take the filters and the table down with it.
    update();
    var mapEl = doc.getElementById('where-map');
    if (global.ConnectMap && global.mapboxgl && global.MAPBOX_TOKEN) {
      try {
        map = global.ConnectMap.createMap(mapEl, {
          center: [15, 5],
          zoom: 2.6,
        });
        map.on('load', function () {
          mapReady = true;
          if (global.ConnectMap.calmBasemap) global.ConnectMap.calmBasemap(map);
          update();
        });
      } catch (err) {
        if (global.console) global.console.error('[where] map', err);
        map = null;
        mapEl.textContent =
          'The map could not start in this browser; the table below is complete.';
      }
    } else {
      mapEl.textContent =
        'The map is unavailable here (no map token); the table below is complete.';
    }
  }

  if (global.document) {
    var start = function () {
      var root = global.document.getElementById('where');
      if (root) init(root);
    };
    if (global.document.readyState === 'loading')
      global.document.addEventListener('DOMContentLoaded', start);
    else start();
  }
})(window);
