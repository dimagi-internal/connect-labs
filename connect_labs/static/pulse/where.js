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

  /* Which programs have at least one active opportunity. A history row has no
   * opportunity, only a program, so "active" for it means "its program is
   * still running something". */
  function programActivity(opps) {
    var out = {};
    Object.keys(opps).forEach(function (id) {
      var o = opps[id];
      if (o.program == null) return;
      out[o.program] = out[o.program] || o.active;
    });
    return out;
  }

  /* f: {status: ''|'active'|'inactive', service, country, l1, l2, l3, org, opp}
   * Returns the rows that survive. LLO and opportunity filters can only match
   * rows that carry an opportunity, i.e. the recent window; that is stated on
   * the page, not hidden. */
  function filterRows(data, f) {
    var areas = data.areas;
    var opps = data.opps;
    var progActive = programActivity(opps);
    return data.rows.filter(function (r) {
      var a = areas[r[0]];
      if (f.country && a.c !== f.country) return false;
      if (f.l1 && a.n[0] !== f.l1) return false;
      if (f.l2 && a.n[1] !== f.l2) return false;
      if (f.l3 && a.n[2] !== f.l3) return false;
      if (f.service && r[1] !== f.service) return false;
      var opp = r[3] != null ? opps[String(r[3])] : null;
      if (f.org || f.opp) {
        if (!opp) return false;
        if (f.org && opp.org !== f.org) return false;
        if (f.opp && String(r[3]) !== String(f.opp)) return false;
      }
      if (f.status) {
        var active = opp
          ? opp.active
          : r[2] != null
            ? progActive[r[2]]
            : undefined;
        if (active === undefined) return false;
        if (f.status === 'active' && !active) return false;
        if (f.status === 'inactive' && active) return false;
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

  /* One table row per area, with children per opportunity (recent window)
   * and one per program for the unattributed history. */
  function buildTable(data, rows) {
    var byArea = {};
    rows.forEach(function (r) {
      var t = (byArea[r[0]] = byArea[r[0]] || {
        area: data.areas[r[0]],
        services: {},
        orgs: {},
        end: null,
        children: {},
      });
      t.services[r[1]] = (t.services[r[1]] || 0) + r[4];
      var opp = r[3] != null ? data.opps[String(r[3])] : null;
      var key = opp
        ? 'o' + r[3]
        : 'p' + (r[2] == null ? '-' : r[2]) + ':' + r[1];
      var child = (t.children[key] = t.children[key] || {
        kind: opp ? 'opp' : 'history',
        opp: opp ? String(r[3]) : null,
        name: opp
          ? opp.name
          : (r[2] != null && data.programs[String(r[2])]) ||
            'Program not recorded',
        org: opp ? opp.org : null,
        end: opp ? opp.end : null,
        services: {},
        recent: 0,
      });
      child.services[r[1]] = (child.services[r[1]] || 0) + r[4];
      child.recent += r[5];
      if (opp) {
        if (opp.org) t.orgs[opp.org] = (t.orgs[opp.org] || 0) + r[5];
        if (opp.end && (!t.end || opp.end > t.end)) t.end = opp.end;
      }
    });
    return Object.keys(byArea)
      .map(function (k) {
        var t = byArea[k];
        t.children = Object.keys(t.children)
          .map(function (c) {
            return t.children[c];
          })
          .sort(function (a, b) {
            return (
              (a.kind === b.kind ? 0 : a.kind === 'opp' ? -1 : 1) ||
              String(a.name).localeCompare(String(b.name))
            );
          });
        return t;
      })
      .sort(function (a, b) {
        return (
          String(a.area.c).localeCompare(String(b.area.c)) ||
          String(a.area.n[0] || '').localeCompare(String(b.area.n[0] || '')) ||
          String(a.area.n[1] || '').localeCompare(String(b.area.n[1] || '')) ||
          String(a.area.n[2] || '').localeCompare(String(b.area.n[2] || ''))
        );
      });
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
    programActivity: programActivity,
    filterRows: filterRows,
    areaServices: areaServices,
    buildTable: buildTable,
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

  function option(select, value, label) {
    select.appendChild(el('option', { value: value }, label));
  }

  function fillSelect(select, entries, allLabel, keep) {
    var current = keep ? select.value : '';
    select.innerHTML = '';
    option(select, '', allLabel);
    entries.forEach(function (e) {
      option(select, e[0], e[1]);
    });
    if (
      current &&
      entries.some(function (e) {
        return String(e[0]) === current;
      })
    ) {
      select.value = current;
    }
  }

  function uniq(list) {
    var seen = {};
    return list.filter(function (x) {
      if (x == null || x === '' || seen[x]) return false;
      seen[x] = true;
      return true;
    });
  }

  function init(root) {
    var endpoint = root.getAttribute('data-endpoint');
    var geoEndpoint = root.getAttribute('data-geo-endpoint');
    var status = global.document.getElementById('where-status');
    Promise.all([
      fetch(endpoint, { credentials: 'same-origin' }).then(function (r) {
        return r.json();
      }),
      fetch(geoEndpoint, { credentials: 'same-origin' }).then(function (r) {
        return r.json();
      }),
    ])
      .then(function (res) {
        var data = res[0];
        var geo = res[1];
        if (!data || !data.rows) {
          status.textContent =
            (data && data.error) ||
            'The where-we-work data has not been built yet.';
          return;
        }
        render(root, data, geo, status);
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
      (data.attributed_share == null
        ? ''
        : Math.round(data.attributed_share * 1000) / 10 +
          '% of services are tied to an opportunity and LLO; the rest, ' +
          'folded into the map before Labs kept every visit, is counted ' +
          'by service only and drops out when you filter by LLO or opportunity.');

    var controls = {
      status: doc.getElementById('f-status'),
      service: doc.getElementById('f-service'),
      country: doc.getElementById('f-country'),
      l1: doc.getElementById('f-l1'),
      l2: doc.getElementById('f-l2'),
      l3: doc.getElementById('f-l3'),
      org: doc.getElementById('f-org'),
      opp: doc.getElementById('f-opp'),
    };

    fillSelect(
      controls.service,
      Object.keys(data.services)
        .sort(function (a, b) {
          return data.services[a].localeCompare(data.services[b]);
        })
        .map(function (s) {
          return [s, data.services[s]];
        }),
      'All services',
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
    fillSelect(
      controls.org,
      Object.keys(data.orgs)
        .sort(function (a, b) {
          return data.orgs[a].localeCompare(data.orgs[b]);
        })
        .map(function (s) {
          return [s, data.orgs[s]];
        }),
      'All LLOs',
    );

    function current() {
      var f = {};
      Object.keys(controls).forEach(function (k) {
        f[k] = controls[k].value;
      });
      return f;
    }

    // The admin and opportunity menus narrow to what the other filters leave.
    function refreshMenus(f) {
      var scoped = filterRows(data, {
        country: f.country,
        service: f.service,
        status: f.status,
      });
      var areasIn = uniq(
        scoped.map(function (r) {
          return r[0];
        }),
      ).map(function (i) {
        return data.areas[i];
      });
      var names = function (lvl, parentOk) {
        return uniq(
          areasIn.filter(parentOk).map(function (a) {
            return a.n[lvl];
          }),
        )
          .sort()
          .map(function (n) {
            return [n, n];
          });
      };
      var labels = f.country
        ? data.countries[f.country].level_names
        : ['Level 1', 'Level 2', 'Level 3'];
      fillSelect(
        controls.l1,
        names(0, function () {
          return true;
        }),
        'All ' + labels[0],
        true,
      );
      fillSelect(
        controls.l2,
        names(1, function (a) {
          return !controls.l1.value || a.n[0] === controls.l1.value;
        }),
        'All ' + labels[1],
        true,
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
        true,
      );
      var oppIds = uniq(
        scoped.map(function (r) {
          return r[3] == null ? null : String(r[3]);
        }),
      ).filter(function (id) {
        return !controls.org.value || data.opps[id].org === controls.org.value;
      });
      fillSelect(
        controls.opp,
        oppIds
          .map(function (id) {
            return [id, data.opps[id].name];
          })
          .sort(function (a, b) {
            return a[1].localeCompare(b[1]);
          }),
        'All opportunities',
        true,
      );
    }

    var map = null;
    // Set by the map's 'load' event. Not isStyleLoaded(): on Mapbox v3 it can
    // still be false inside the load handler, which left the map empty.
    var mapReady = false;
    var patterns = {};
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

    function drawMap(rows) {
      if (!map || !mapReady) return;
      var svcByArea = areaServices(rows);
      var features = (geo.features || [])
        .map(function (f) {
          var idx = areaIndex[f.id];
          var svcs = svcByArea[idx];
          var props = { id: f.id, idx: idx, pat: svcs ? patternFor(svcs) : '' };
          return {
            type: 'Feature',
            id: idx,
            properties: props,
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
          var a = data.areas[e.features[0].properties.idx];
          new global.mapboxgl.Popup()
            .setLngLat(e.lngLat)
            .setText(
              a.n.filter(Boolean).join(' › ') +
                ' — ' +
                data.countries[a.c].name,
            )
            .addTo(map);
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
      var multi = el(
        'span',
        { class: 'where-key' },
        'Striped: more than one service in the area',
      );
      legend.appendChild(multi);
    }

    function drawTable(rows, f) {
      var table = buildTable(data, rows);
      var svcs = uniq(
        rows.map(function (r) {
          return r[1];
        }),
      ).sort();
      var orgs = uniq(
        rows.map(function (r) {
          var o = r[3] != null ? data.opps[String(r[3])] : null;
          return o ? o.org : null;
        }),
      ).sort(function (a, b) {
        return data.orgs[a].localeCompare(data.orgs[b]);
      });
      var labels = f.country
        ? data.countries[f.country].level_names
        : ['Level 1', 'Level 2', 'Level 3'];
      var wrap = doc.getElementById('where-table');
      wrap.innerHTML = '';
      var t = el('table', { class: 'where-table' });
      var head = el('tr');
      ['', 'Country', labels[0], labels[1], labels[2], 'Opp end date'].forEach(
        function (h) {
          head.appendChild(el('th', {}, h));
        },
      );
      svcs.forEach(function (s) {
        head.appendChild(el('th', { class: 'num' }, data.services[s]));
      });
      orgs.forEach(function (o) {
        head.appendChild(
          el(
            'th',
            {
              class: 'num',
              title: 'Services delivered by this LLO in the area',
            },
            data.orgs[o],
          ),
        );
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
            'aria-label': 'Show opportunities in this area',
          },
          '▸',
        );
        cell.appendChild(toggle);
        tr.appendChild(cell);
        tr.appendChild(el('td', {}, data.countries[row.area.c].name));
        [0, 1, 2].forEach(function (i) {
          var name = row.area.n[i];
          tr.appendChild(
            el('td', {}, name || (i + 1 > row.area.lv ? 'not loaded' : '')),
          );
        });
        tr.appendChild(el('td', {}, row.end || ''));
        svcs.forEach(function (s) {
          tr.appendChild(el('td', { class: 'num' }, fmt(row.services[s])));
        });
        orgs.forEach(function (o) {
          tr.appendChild(el('td', { class: 'num' }, fmt(row.orgs[o])));
        });
        body.appendChild(tr);
        var kids = row.children.map(function (c) {
          var k = el('tr', { class: 'where-child', hidden: 'hidden' });
          k.appendChild(el('td'));
          var label =
            c.kind === 'opp'
              ? c.name + (c.org ? ' — ' + data.orgs[c.org] : '')
              : c.name + ' (not attributed to an opportunity)';
          var td = el('td', { colspan: '4' }, label);
          k.appendChild(td);
          k.appendChild(el('td', {}, c.end || ''));
          svcs.forEach(function (s) {
            k.appendChild(el('td', { class: 'num' }, fmt(c.services[s])));
          });
          orgs.forEach(function (o) {
            k.appendChild(
              el('td', { class: 'num' }, c.org === o ? fmt(c.recent) : ''),
            );
          });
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

    function update() {
      var f = current();
      refreshMenus(f);
      f = current();
      var rows = filterRows(data, f);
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
