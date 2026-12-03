/* Implementations: the scenario's controls beside what delivered opportunities achieved under it. The state, the
 * controls and the figures are the shared parts (`scenario.js`, the settings rail `rail.js`, saved scenarios
 * `scenarios.js`) and this page's view (`implview.js`); this only puts them on the page, as market.js does for
 * Market size, and keeps the page's own view keys (price, ranking, filters) in the link beside the scenario. */
(function () {
  'use strict';
  var D = JSON.parse(document.getElementById('cea-data').textContent);
  // ---------- the scenario ----------
  // The same scenario and controls as Market size and the Workspace (scenario.js, the settings rail rail.js with
  // dials.js and stances.js): every dial, model input, stance, baseline method and the bar is set the same way and
  // spelled the same way in the link. The server's rail leaves out what a delivery does not use (places, the plan;
  // implementation.RAIL_LEAVES_OUT). Programmes chosen in the rail are the programmes shown.
  function $(id) {
    return document.getElementById(id);
  }
  var scn = window.EffScenario.create(D);
  if (window.EffScenarios && $('scenarios'))
    window.EffScenarios.mount($('scenarios'), scn, D);
  var rail = window.EffRail.mount($('settings'), scn, D);
  window.EffPage = { scn: scn, data: D, openSettings: rail.focus };

  // The page's own view keys, kept in the link beside the scenario: how a delivery is priced, what ranks it, and the
  // filters. The server works them out too (implementation.view), so a change asks again.
  var VIEW_KEYS = [
    'price',
    'rank',
    'country',
    'active',
    'modelled',
    'min_spend',
    'q',
  ];
  var here = new URLSearchParams(location.search);
  VIEW_KEYS.forEach(function (k) {
    var v = here.get(k);
    if (v) scn.ui[k] = v;
  });
  function view(k, d) {
    return scn.ui[k] == null ? d : scn.ui[k];
  }
  function setView(k, v) {
    scn.setUi(
      k,
      v === '' || v === false || v == null || v === 0 ? null : String(v),
    );
  }
  // An opportunity's page, under this page's settings.
  function oppHref(r) {
    return (
      D.opp_url.replace('/0/', '/' + encodeURIComponent(r.id) + '/') +
      '?' +
      scn.link().toString()
    );
  }

  // ---------- view and filters ----------
  $('price').value = view('price', 'actual');
  $('price').addEventListener('change', function (e) {
    setView('price', e.target.value === 'actual' ? null : e.target.value);
  });
  $('rank-by').value = view('rank', 'x');
  $('rank-by').addEventListener('change', function (e) {
    setView('rank', e.target.value === 'x' ? null : e.target.value);
  });
  var csel = $('country');
  D.countries.forEach(function (c) {
    var o = document.createElement('option');
    o.value = c;
    o.textContent = c;
    csel.appendChild(o);
  });
  csel.value = view('country', '');
  csel.addEventListener('change', function (e) {
    setView('country', e.target.value);
  });
  $('modelled-only').checked = view('modelled', '') === '1';
  $('modelled-only').addEventListener('change', function (e) {
    setView('modelled', e.target.checked ? '1' : null);
  });
  $('active-only').checked = view('active', '') === '1';
  $('active-only').addEventListener('change', function (e) {
    setView('active', e.target.checked ? '1' : null);
  });
  $('min-spend').value = view('min_spend', '');
  $('min-spend').addEventListener('input', function (e) {
    setView('min_spend', +e.target.value || null);
  });
  $('q').value = view('q', '');
  $('q').addEventListener('input', function (e) {
    setView('q', e.target.value.toLowerCase());
  });

  var figures = window.EffImplView.create(D, { view: view, oppHref: oppHref });

  // the downloads, under the same link
  function downloads() {
    var q = scn.link();
    q.set('format', 'csv');
    $('csv-link').href = '?' + q.toString();
    q.set('format', 'json');
    $('json-link').href = '?' + q.toString();
  }
  function say(text) {
    $('error').hidden = !text;
    $('error').textContent = text || '';
  }
  if (D.error) {
    $('notice').hidden = false;
    $('notice').textContent = D.error + ' Showing the models as published.';
  }
  downloads();
  scn.follow(
    D.api_url,
    function (v) {
      say('');
      figures.draw(v);
      rail.draw(v);
      downloads();
    },
    say,
    { sendUi: true },
  );
})();
