// One visit, laid out for reading: the facts about it, then the submitted form as its own
// sections (the form's question groups), each a list of question and answer.
//
// No DOM: a visit in, plain data out, so the Data page (data.js) draws it and a test can
// read it. Question ids become words ("dw_delivered" -> "Dw delivered") and so do answer
// ids; the stored values themselves stay one click away, in the raw record.
var LabsVisitView = (function () {
  'use strict';

  // Written by the form for the app or for HQ, not answered by anyone.
  var PLUMBING = /^(@|#|case$|cc_)/;

  function isGroup(v) {
    return v !== null && typeof v === 'object' && !Array.isArray(v);
  }
  var ACRONYM = /^(dw|gps|id|muac|opv|ors|rutf)$/i;
  function words(id) {
    var parts = String(id).split(/_+/).filter(Boolean);
    return parts
      .map(function (part, i) {
        if (ACRONYM.test(part)) return part.toUpperCase();
        return i ? part : part.charAt(0).toUpperCase() + part.slice(1);
      })
      .join(' ');
  }
  // "ors_group" is the form's name for a section; a reader needs only "ORS".
  function title(id) {
    return words(String(id).replace(/_(group|label)$/, ''));
  }
  function answer(v) {
    if (Array.isArray(v)) return v.map(answer).join(', ');
    if (typeof v !== 'string') return String(v);
    // Only an id ("more_than_6_months") reads as words; a sentence, date or code stays as sent.
    return /^[A-Za-z0-9]+(_[A-Za-z0-9]+)+$/.test(v) ? v.replace(/_/g, ' ') : v;
  }
  function isEmpty(v) {
    return (
      v === null ||
      v === undefined ||
      v === '' ||
      (Array.isArray(v) && !v.length)
    );
  }
  function collect(group, rows) {
    Object.keys(group).forEach(function (key) {
      var v = group[key];
      if (PLUMBING.test(key) || isEmpty(v)) return;
      if (isGroup(v)) collect(v, rows);
      else if (Array.isArray(v) && v.some(isGroup))
        v.forEach(function (item) {
          if (isGroup(item)) collect(item, rows);
        });
      else rows.push([words(key), answer(v)]);
    });
    return rows;
  }

  function facts(visit) {
    var gps = String(visit.location || '').split(' ');
    return [
      ['Date', visit.visit_date],
      ['Worker', visit.flw_name || visit.username],
      ['For', visit.entity_name],
      ['Opportunity', visit.opportunity_name],
      ['Status', visit.status && words(visit.status)],
      ['Reason', visit.reason],
      ['Flagged', visit.flagged ? 'Yes' : visit.flagged === false ? 'No' : ''],
      ['Location', gps.length > 1 ? gps[0] + ', ' + gps[1] : ''],
      ['Photos', (visit.images || []).length || ''],
    ].filter(function (f) {
      return !isEmpty(f[1]);
    });
  }

  function sections(visit) {
    var form = (visit.form_json || {}).form;
    if (!isGroup(form)) return [];
    var loose = [];
    var out = [];
    Object.keys(form).forEach(function (key) {
      var v = form[key];
      if (PLUMBING.test(key) || key === 'meta' || isEmpty(v)) return;
      if (!isGroup(v)) {
        var one = {};
        one[key] = v;
        collect(one, loose);
        return;
      }
      var rows = collect(v, []);
      if (rows.length) out.push({ title: title(key), rows: rows });
    });
    if (loose.length) out.push({ title: 'Other answers', rows: loose });
    return out;
  }

  return { facts: facts, sections: sections, words: words, answer: answer };
})();
if (typeof window !== 'undefined') window.LabsVisitView = LabsVisitView;
