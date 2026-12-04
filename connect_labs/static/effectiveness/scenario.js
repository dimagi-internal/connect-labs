/* The scenario in the browser: the same choices as effectiveness/scenario.py, kept in the link.
 *
 * The server reads the link, fills in everything the link leaves out, and embeds the whole thing in the page
 * (`data.state`). This module starts from that, changes it as the controls do, writes only what differs from the default
 * back to the address bar, and asks the API again. It owns the link's spelling (`<model>_<dial>`, `i.<model>.<input>`,
 * `target`, `budget`, `min_place`, `max_countries`, `trust`, `place_risk=0`, `grain=territory`, `iso` for whole countries and
 * `regions` for regions chosen within a country, `ISO3:<boundary id>`), so a page never builds a query string of its own. A dial's default is the
 * model's own (`data.dial_defaults`): Kangaroo Care starts at reaching half of a place's cases, the others at all. */
(function () {
  'use strict';

  var EVERYWHERE = 'all';
  var DRAW_FAILED =
    'Part of this page failed to draw; the figures above may be incomplete.';
  var COUNTRY = 'country';

  function clone(o) {
    return JSON.parse(JSON.stringify(o));
  }

  function str(v) {
    return String(v);
  }

  // Regions as the state keeps them, [{id: 'ISO3:<boundary id>', iso3, name}], from objects, ids or a comma list.
  // A region's name is the server's to give (`data.state.regions`); one named only by id keeps an empty name.
  function regionList(v) {
    var out = [],
      seen = {};
    var items = Array.isArray(v) ? v : String(v == null ? '' : v).split(',');
    items.forEach(function (r) {
      if (r == null || r === '') return;
      var o = typeof r === 'object' ? r : { id: String(r).trim() };
      var id = String(o.id || '').trim();
      if (id.indexOf(':') === 3)
        id = id.slice(0, 3).toUpperCase() + id.slice(3);
      else if (o.iso3 && id) id = String(o.iso3).toUpperCase() + ':' + id;
      else return;
      if (seen[id]) return;
      seen[id] = true;
      out.push({ id: id, iso3: id.slice(0, 3), name: o.name || '' });
    });
    return out;
  }

  function create(data) {
    var start = clone(data.state);
    // The ceilings a plan can be held to (`data.caps`, from scenario.CAPS): one link key each, held on the state flat.
    function capKeys() {
      return (data.caps || []).map(function (c) {
        return c.key;
      });
    }
    var s = {
      models: start.models,
      indicator: start.indicator,
      threshold: start.threshold,
      iso: start.iso || '',
      regions: regionList(start.regions || []),
      bar: start.bar,
      target: start.target == null ? null : start.target,
      budget: start.budget == null ? null : start.budget,
      min_place: start.min_place == null ? null : start.min_place,
      max_countries: start.max_countries == null ? null : start.max_countries,
      trust: start.trust == null ? 100 : start.trust,
      place_risk: start.place_risk !== false,
      grain: start.grain || COUNTRY,
      cost_basis: start.cost_basis || 'model',
      dials: start.dials,
      overrides: start.overrides || {},
      // the judgement calls' link keys (stances, baseline method, range: data.judgement_keys), apart from the place
      // choices the baseline reads (`extras`)
      judgement: start.judgement || {},
      extras: start.extras || {},
    };
    capKeys().forEach(function (k) {
      s[k] = start[k] == null ? null : start[k];
    });
    // Things a page keeps in the link that are not the scenario (a map lens): written back, never sent to the model.
    var ui = {};
    var listeners = [];
    // Who is waiting for the next answer to be on the page (an agent that has just changed something).
    var waiting = [];
    var settledListeners = [];
    function settle(result) {
      waiting.splice(0).forEach(function (fn) {
        fn(result);
      });
      settledListeners.forEach(function (fn) {
        fn(result);
      });
    }

    function dialDefault(model, key) {
      return data.dial_defaults[model][key];
    }
    function indicatorMeta(key) {
      return (
        data.indicators.filter(function (i) {
          return i.key === key;
        })[0] || data.indicators[0]
      );
    }
    if (s.threshold == null && s.indicator !== EVERYWHERE)
      s.threshold = indicatorMeta(s.indicator).threshold;

    function dialKeys() {
      return data.dials.map(function (d) {
        return d.key;
      });
    }
    function changed(model) {
      return {
        dials: dialKeys().filter(function (k) {
          return s.dials[model][k] !== dialDefault(model, k);
        }),
        assumptions: Object.keys(s.overrides[model] || {}),
      };
    }
    // Whether a programme in play has a baseline risk that scales to the place, and the switch is off.
    function riskOff() {
      return (
        !s.place_risk &&
        s.models.some(function (m) {
          return data.place_risk[m];
        })
      );
    }

    // How far the scenario is from the models as published; only programmes in play count.
    function changes() {
      var out = {
        dials: 0,
        assumptions:
          (riskOff() ? 1 : 0) +
          (s.trust !== 100 ? 1 : 0) +
          (s.cost_basis !== 'model' ? 1 : 0),
      };
      s.models.forEach(function (m) {
        var c = changed(m);
        out.dials += c.dials.length;
        out.assumptions += c.assumptions.length;
      });
      return out;
    }

    // Only what differs from the default, so the default scenario is the bare page.
    function params() {
      var p = new URLSearchParams();
      p.set('models', s.models.join(','));
      if (s.indicator !== EVERYWHERE) {
        p.set('indicator', s.indicator);
        if (s.threshold !== '' && s.threshold != null)
          p.set('threshold', str(s.threshold));
      }
      if (s.iso.trim()) p.set('iso', s.iso.replace(/\s+/g, ''));
      if (s.regions && s.regions.length)
        p.set(
          'regions',
          s.regions
            .map(function (r) {
              return r.id;
            })
            .join(','),
        );
      if (s.bar !== data.bar) p.set('bar', str(s.bar));
      if (s.target != null && s.target > 0) p.set('target', str(s.target));
      if (s.budget != null && s.budget > 0) p.set('budget', str(s.budget));
      if (s.min_place != null && s.min_place > 0)
        p.set('min_place', str(s.min_place));
      if (s.max_countries != null && s.max_countries > 0)
        p.set('max_countries', str(s.max_countries));
      capKeys().forEach(function (k) {
        if (s[k] != null && s[k] > 0) p.set(k, str(s[k]));
      });
      if (s.trust !== 100) p.set('trust', str(s.trust));
      if (!s.place_risk) p.set('place_risk', '0');
      if (s.grain !== COUNTRY) p.set('grain', s.grain);
      if (s.cost_basis !== 'model') p.set('cost_basis', s.cost_basis);
      Object.keys(s.judgement).forEach(function (k) {
        p.set(k, s.judgement[k]);
      });
      Object.keys(s.extras).forEach(function (k) {
        p.set(k, s.extras[k]);
      });
      Object.keys(s.dials).forEach(function (m) {
        dialKeys().forEach(function (k) {
          if (s.dials[m][k] !== dialDefault(m, k))
            p.set(m + '_' + k, str(s.dials[m][k]));
        });
      });
      Object.keys(s.overrides).forEach(function (m) {
        Object.keys(s.overrides[m]).forEach(function (k) {
          p.set('i.' + m + '.' + k, str(s.overrides[m][k]));
        });
      });
      // A draft model version is part of what the page is showing, so every call and link carries it (live: absent).
      if (data.model_version && !data.model_version.live)
        p.set('model_version', data.model_version.name);
      return p;
    }

    function link() {
      var p = params();
      Object.keys(ui).forEach(function (k) {
        if (ui[k] != null) p.set(k, ui[k]);
      });
      return p;
    }

    // `kind` says what changed (places, models, dial, input, bar, target, risk, reset, ui) so a control redraws only when
    // it must: redrawing a field someone is typing in loses their place.
    function emit(kind) {
      listeners.forEach(function (fn) {
        fn(api, kind);
      });
    }

    var api = {
      state: s,
      ui: ui,
      dialDefault: dialDefault,
      indicatorMeta: indicatorMeta,
      changed: changed,
      changes: changes,
      params: params,
      link: link,
      onChange: function (fn) {
        listeners.push(fn);
      },
      // Called each time an answer has been drawn (or has failed): `{ok}` or `{ok: false, error}`.
      onSettled: function (fn) {
        settledListeners.push(fn);
      },
      // Resolves with the next such result, or `{ok: false, error}` after `ms` (default 25 s) if none comes.
      settled: function (ms) {
        return new Promise(function (resolve) {
          var timer = setTimeout(function () {
            waiting = waiting.filter(function (f) {
              return f !== done;
            });
            resolve({
              ok: false,
              error: 'The figures are still being worked out.',
            });
          }, ms || 25000);
          function done(result) {
            clearTimeout(timer);
            resolve(result);
          }
          waiting.push(done);
        });
      },
      set: function (patch, kind) {
        Object.keys(patch).forEach(function (k) {
          s[k] = patch[k];
        });
        emit(kind || 'places');
      },
      setIndicator: function (key) {
        s.indicator = key;
        s.threshold = key === EVERYWHERE ? null : indicatorMeta(key).threshold;
        emit('places');
      },
      // The places: whole countries and regions within countries, as the area picker gives them
      // ({countries: [ISO3], regions: [{id, iso3, name}]}). One change, one redraw.
      setPlaces: function (value) {
        value = value || {};
        s.iso = (value.countries || []).join(',');
        s.regions = regionList(value.regions || []);
        emit('places');
      },
      // The places as the area picker reads them.
      places: function () {
        return {
          countries: s.iso
            .split(/[\s,]+/)
            .filter(Boolean)
            .map(function (c) {
              return c.toUpperCase();
            }),
          regions: s.regions.slice(),
        };
      },
      setGrain: function (grain) {
        s.grain = grain;
        emit('grain');
      },
      toggleModel: function (model, on) {
        var at = s.models.indexOf(model);
        if (on && at < 0) s.models.push(model);
        if (!on && at >= 0 && s.models.length > 1) s.models.splice(at, 1);
        emit('models');
      },
      // How many people to reach; nothing (or zero) means everyone the programme can reach.
      setTarget: function (value) {
        s.target = value > 0 ? value : null;
        emit('target');
      },
      // The plan's limits: the smallest place worth working in (people) and the most countries; nothing means no limit.
      setLimit: function (key, value) {
        s[key] = value > 0 ? value : null;
        emit('target');
      },
      // How far to believe each place's own figures, in %: 100 fully; lower pulls them toward what is known a level up.
      setTrust: function (value) {
        s.trust = Math.min(100, Math.max(0, value));
        emit('trust');
      },
      // Price a person at the model's own figure ('model') or move it toward what delivered opportunities cost.
      setCostBasis: function (basis) {
        s.cost_basis = basis === 'observed' ? 'observed' : 'model';
        emit('cost');
      },
      setPlaceRisk: function (on) {
        s.place_risk = !!on;
        emit('risk');
      },
      setDial: function (model, key, value) {
        s.dials[model][key] = value;
        emit('dial');
      },
      // An input back at the model's own value is no change, so it leaves the link.
      setInput: function (model, key, value, modelValue) {
        var o = (s.overrides[model] = s.overrides[model] || {});
        if (value === modelValue) delete o[key];
        else o[key] = value;
        emit('input');
      },
      // Change the scenario by naming what to change in the link's own spelling (the keys `params()` writes): the way a
      // saved scenario, a pasted link and the agent all say it. A value of null, '' or 'default' puts that key back at the
      // model's own. Anything the link does not spell is kept as an extra for the server to read or refuse, as at load.
      // One redraw, as for Reset.
      apply: function (patch) {
        var blank = function (v) {
          return v == null || v === '' || v === 'default';
        };
        var num = function (v) {
          var n = Number(v);
          if (isNaN(n)) throw new Error('"' + v + '" is not a number.');
          return n;
        };
        var positive = function (v) {
          return blank(v) || num(v) <= 0 ? null : num(v);
        };
        var keys = Object.keys(patch);
        // The indicator brings its own threshold, which an explicit one then replaces.
        keys.sort(function (a) {
          return a === 'indicator' ? -1 : 0;
        });
        keys.forEach(function (k) {
          var v = patch[k];
          var at = k.indexOf('_');
          var model = k.slice(0, at);
          var input = /^i\.([^.]+)\.(.+)$/.exec(k);
          if (k === 'models') {
            var want = (Array.isArray(v) ? v : String(v).split(',')).filter(
              function (m) {
                return s.dials[m];
              },
            );
            if (!want.length) throw new Error('Name at least one programme.');
            s.models = want;
          } else if (k === 'indicator') {
            s.indicator = blank(v) ? EVERYWHERE : v;
            s.threshold =
              s.indicator === EVERYWHERE
                ? null
                : indicatorMeta(s.indicator).threshold;
          } else if (k === 'threshold') s.threshold = blank(v) ? null : num(v);
          else if (k === 'iso') s.iso = blank(v) ? '' : [].concat(v).join(',');
          else if (k === 'regions') s.regions = blank(v) ? [] : regionList(v);
          else if (k === 'bar') s.bar = blank(v) ? data.bar : num(v);
          else if (k === 'trust')
            s.trust = blank(v) ? 100 : Math.min(100, Math.max(0, num(v)));
          else if (k === 'place_risk')
            s.place_risk = blank(v) || !(v === false || v === '0' || v === 0);
          else if (k === 'grain') s.grain = blank(v) ? COUNTRY : v;
          else if (k === 'cost_basis')
            s.cost_basis = v === 'observed' ? 'observed' : 'model';
          else if (
            k === 'target' ||
            k === 'budget' ||
            k === 'min_place' ||
            k === 'max_countries' ||
            capKeys().indexOf(k) >= 0
          )
            s[k] = positive(v);
          else if (
            at > 0 &&
            s.dials[model] &&
            dialKeys().indexOf(k.slice(at + 1)) >= 0
          )
            s.dials[model][k.slice(at + 1)] = blank(v)
              ? dialDefault(model, k.slice(at + 1))
              : num(v);
          else if (input) {
            var o = (s.overrides[input[1]] = s.overrides[input[1]] || {});
            var meta = (
              ((data.models || {})[input[1]] || {}).inputs || []
            ).filter(function (i) {
              return i.key === input[2];
            })[0];
            if (blank(v) || (meta && num(v) === meta.value)) delete o[input[2]];
            else o[input[2]] = num(v);
          } else {
            // a judgement call's key, or any other key the page does not spell (kept in the link as it is)
            var bag =
              (data.judgement_keys || []).indexOf(k) >= 0
                ? s.judgement
                : s.extras;
            if (blank(v)) delete bag[k];
            else bag[k] = String(v);
          }
        });
        emit('reset');
      },
      setUi: function (key, value) {
        ui[key] = value;
        emit('ui');
      },
      // The models as published: every dial at the model's own start, every assumption unchanged, risk scaled to the place.
      // The places and the target stay.
      reset: function () {
        Object.keys(s.dials).forEach(function (m) {
          dialKeys().forEach(function (k) {
            s.dials[m][k] = dialDefault(m, k);
          });
        });
        s.overrides = {};
        s.place_risk = true;
        s.trust = 100;
        s.cost_basis = 'model';
        s.bar = data.bar;
        emit('reset');
      },
      // Keep the address bar and the answer in step with the scenario. `onData` gets each answer; a superseded
      // request never paints over a newer one. `opts.sendUi`: the page's own view keys (Implementations' ranking,
      // price basis and filters) are worked out by the server too, so they are sent and a change to one asks again.
      follow: function (apiUrl, onData, onError, opts) {
        var sendUi = !!(opts && opts.sendUi);
        var timer = null,
          seq = 0;
        function writeLink() {
          try {
            var l = link();
            // a view choice the page keeps in the address (the by-country table's `bc`), not part of the scenario
            var bc = new URLSearchParams(location.search).get('bc');
            if (bc) l.set('bc', bc);
            history.replaceState(
              null,
              '',
              location.pathname + '?' + l.toString(),
            );
          } catch (e) {
            /* a sandboxed frame */
          }
        }
        function ask() {
          clearTimeout(timer);
          timer = setTimeout(function () {
            var mine = ++seq;
            fetch(apiUrl + '?' + (sendUi ? link() : params()).toString(), {
              credentials: 'same-origin',
            })
              .then(function (r) {
                return r.json().then(function (j) {
                  return { ok: r.ok, j: j };
                });
              })
              .then(function (res) {
                if (mine !== seq) return;
                if (!res.ok) {
                  onError(res.j.error || 'That did not run.');
                  settle({
                    ok: false,
                    error: res.j.error || 'That did not run.',
                  });
                } else {
                  // A page that fails to draw is not a server that failed to answer: say which.
                  try {
                    onData(res.j);
                  } catch (e) {
                    console.error(e);
                    onError(DRAW_FAILED);
                    settle({ ok: false, error: DRAW_FAILED });
                    return;
                  }
                  settle({ ok: true });
                }
              })
              .catch(function (e) {
                console.error(e);
                if (mine === seq) {
                  onError('The server did not respond. Try again.');
                  settle({ ok: false, error: 'The server did not respond.' });
                }
              });
          }, 250);
        }
        listeners.push(function (_, kind) {
          writeLink();
          // A page's own view settings (the map lens) are in the link but change no number.
          if (kind !== 'ui' || sendUi) ask();
        });
        writeLink();
        ask();
      },
    };
    return api;
  }

  window.EffScenario = {
    create: create,
    EVERYWHERE: EVERYWHERE,
    COUNTRY: COUNTRY,
    regionList: regionList,
  };
})();
