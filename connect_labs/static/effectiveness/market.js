/* Market size: the scenario's controls beside the market they give. The state, the controls and the figures are the
 * shared parts (`scenario.js`, `dials.js`, `marketview.js`); this only puts them on the page. */
(function () {
  'use strict';
  var D = JSON.parse(document.getElementById('scenario-data').textContent);
  var $ = function (id) {
    return document.getElementById(id);
  };

  var scn = window.EffScenario.create(D);
  window.EffScenarios.mount($('scenarios'), scn, D);
  window.EffDials.mount($('controls'), scn, D);
  var stances = window.EffStances.mount($('stances'), scn);
  var view = window.EffMarketView.create(
    {
      tiles: $('tiles'),
      note: $('sel-note'),
      plan: $('plan'),
      byModel: $('by-model'),
      rows: $('rows'),
      more: $('more'),
      sort: $('sort'),
      layout: $('layout'),
      byCountry: $('by-country'),
      title: $('rows-title'),
    },
    D,
    {
      csvHref: function () {
        return D.plan_csv_url + '?' + scn.params().toString();
      },
      byCountryCsvHref: function () {
        return D.by_country_csv_url + '?' + scn.params().toString();
      },
      countryHref: function (iso3) {
        return (
          D.country_url.replace('ISO3', encodeURIComponent(iso3)) +
          '?' +
          scn.params().toString()
        );
      },
    },
  );

  function say(text) {
    $('error').hidden = !text;
    $('error').textContent = text || '';
  }
  if (D.error) {
    $('notice').hidden = false;
    $('notice').textContent = D.error + ' Showing the models as published.';
  }
  window.EffPage = { scn: scn, data: D };
  scn.follow(
    D.api_url,
    function (r) {
      say('');
      view.draw(r);
      if (window.EffProvenance) {
        window.EffProvenance.drawFacts($('scn-facts'), r, D);
        window.EffProvenance.drawPanel($('provenance'), r, D);
      }
      stances.draw(r.stances);
      window.EffStances.drawSpread($('spread'), r);
    },
    say,
  );
})();
