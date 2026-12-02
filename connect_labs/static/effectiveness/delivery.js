/* Delivery outputs in words: the FLWs, LLOs, people over 1, 5 and 10 years and dollars a market or plan needs, and a
 * budget plan's spend.
 *
 * Every figure is the API's (`effectiveness.delivery`, from the Workforce estimates tab of Shayoni's Input sheet, and
 * `effectiveness.budget`); this only says them. Market size and the workspace both draw them through marketview.js. */
(function () {
  'use strict';
  var U = window.EffUI;

  // A count of people who work (FLWs, LLOs, FLW-months) is a whole number, written in full: 14,594, not 15K.
  function count(v) {
    return v == null ? '–' : Math.round(v).toLocaleString('en-US');
  }

  // The FLW tile's caption, for the scenario's own programmes: only a campaign works in rounds, so only a scenario with
  // the Child Health Campaign in it speaks of them.
  function flwCaption(d, models) {
    var rounds = !models || models.indexOf('chc') >= 0;
    if (rounds && d.flws_all != null && d.flws_all !== d.flws)
      return (
        'FLWs working at once (Child Health Campaign: in a round' +
        (models && models.length > 1 ? '; the other programmes all year' : '') +
        ') · ' +
        count(d.flws_all) +
        ' across all rounds · ' +
        count(d.flw_months) +
        ' FLW-months a year'
      );
    return 'FLWs needed · ' + count(d.flw_months) + ' FLW-months a year';
  }

  // The four tiles' words, without the DOM: [big figure, caption] each. `models` are the scenario's programmes.
  function tileTexts(d, models) {
    if (!d || !d.places) return [];
    return [
      [count(d.flws), flwCaption(d, models)],
      [count(d.llos), 'LLOs needed, rounded up place by place'],
      [
        U.num(d.people_10y),
        'different people over 10 years · ' +
          U.num(d.people_5y) +
          ' over 5 · ' +
          U.num(d.reached) +
          ' this year',
      ],
      [
        U.usd(d.usd_10y),
        'over 10 years · ' +
          U.usd(d.usd_5y) +
          ' over 5 · ' +
          U.usd(d.usd_year) +
          ' a year',
      ],
    ];
  }

  function tiles(r) {
    var h = U.h;
    var models = (r.models || []).map(function (m) {
      return m.model;
    });
    return tileTexts((r.overall || {}).delivery, models).map(function (t) {
      return h('div', { class: 'tile dl' }, [
        h('div', { class: 'big', text: t[0] }),
        h('div', { class: 'cap', text: t[1] }),
      ]);
    });
  }

  // One line for a plan or a country: who it needs and what it reaches.
  function line(d) {
    if (!d) return '';
    return (
      count(d.flws) +
      ' FLWs · ' +
      count(d.llos) +
      ' LLOs · ' +
      count(d.flw_months) +
      ' FLW-months a year · ' +
      U.num(d.people_10y) +
      ' different people over 10 years · ' +
      U.usd(d.usd_10y) +
      ' over 10 years'
    );
  }

  // What the LLO Directory has in a country, beside what the plan needs there.
  function llos(c) {
    var d = c.llo_directory;
    if (!c.delivery) return '';
    return (
      count(c.delivery.llos) +
      ' LLOs needed' +
      (d
        ? ' · ' +
          d.listed +
          ' listed in the LLO Directory, ' +
          d.used +
          ' have used Connect'
        : ' · none listed in the LLO Directory')
    );
  }

  // A budget plan: what it was asked to spend, what it spent, and what stopped it.
  function budgetText(p, noun) {
    var b = p.budget;
    if (!b) return '';
    var head =
      'Spend ' +
      U.usd(b.usd) +
      ' a year: it reaches ' +
      U.num(p.totals.people) +
      ' ' +
      noun +
      ', spending ' +
      U.usd(b.spent) +
      '.';
    if (b.binds === 'target')
      return (
        head +
        ' The people target is met first, so ' +
        U.usd(b.unspent) +
        ' is left.'
      );
    if (b.binds === 'capacity')
      return (
        head +
        ' These places cannot take it all: ' +
        U.usd(b.unspent) +
        ' is left unspent.'
      );
    return head;
  }

  function note(r) {
    var o = (r.overall || {}).delivery,
      m = (r.models || []).filter(function (x) {
        return x.delivery && x.delivery.source;
      })[0];
    if (!o || !o.places) return '';
    var src = m && m.delivery.source;
    return (
      o.note +
      (src
        ? ' Source: ' +
          String(src.sheet_title).trim() +
          ', tab ' +
          src.tab +
          ' (snapshot ' +
          String(src.snapshot_taken || '').slice(0, 10) +
          ').'
        : '')
    );
  }

  window.EffDelivery = {
    count: count,
    tileTexts: tileTexts,
    tiles: tiles,
    line: line,
    llos: llos,
    budgetText: budgetText,
    note: note,
  };
})();
