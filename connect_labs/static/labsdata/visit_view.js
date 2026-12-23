// One visit, laid out for reading: the facts about it, then the submitted form as its own
// sections (the form's question groups), each a list of question and answer.
//
// No DOM: a visit in, plain data out, so the Data page (data.js) draws it and a test can
// read it. With the form's labels (labsdata/question_labels.py: {path: {label, options, ...}})
// a section, question or answer reads as the form words it; one without a label has its id
// turned into words ("last_dose" -> "Last dose"). The stored values themselves stay one
// click away, in the raw record.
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
  function answered(v, q) {
    var options = q.options || {};
    function one(value) {
      return Object.prototype.hasOwnProperty.call(options, value)
        ? options[value]
        : answer(value);
    }
    if (typeof v !== 'string') return answer(v);
    if (!q.multiple) return one(v);
    var picked = v.split(/\s+/).filter(Boolean).map(one);
    return picked.length > 1 ? picked : picked.join('');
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

  // [{title, hint, rows: [{label, value, hint}], folded?}]. A group the form gives a title
  // is a section of its own; any other is part of the one around it. What nobody was asked
  // (hidden and calculated values, text the form only shows) comes last, folded.
  function sections(visit, labels) {
    var form = (visit.form_json || {}).form;
    if (!isGroup(form)) return [];
    labels = labels || {};
    var order = {};
    Object.keys(labels).forEach(function (path, i) {
      order[path] = i;
    });
    var loose = { title: 'Other answers', rows: [] };
    var unasked = { title: 'Other recorded values', rows: [], folded: true };
    var out = [];

    function open(name, path) {
      var section = { title: name, hint: path, rows: [] };
      out.push(section);
      return section;
    }
    // The form's own order: a stored visit does not keep it.
    function keysOf(group, path) {
      function place(key) {
        var at = order[path + '.' + key];
        return at === undefined ? Infinity : at;
      }
      return Object.keys(group).sort(function (a, b) {
        var x = place(a);
        var y = place(b);
        return x === y ? 0 : x - y;
      });
    }
    function walk(group, path, into) {
      keysOf(group, path).forEach(function (key) {
        var v = group[key];
        var at = path + '.' + key;
        var q = labels[at] || {};
        if (PLUMBING.test(key) || isEmpty(v)) return;
        if (path === 'form' && key === 'meta') return;
        if (isGroup(v)) {
          walk(
            v,
            at,
            q.label
              ? open(q.label, at)
              : path === 'form'
                ? open(title(key), at)
                : into,
          );
        } else if (Array.isArray(v) && v.some(isGroup)) {
          v.forEach(function (item, i) {
            if (!isGroup(item)) return;
            walk(item, at, q.label ? open(q.label + ' ' + (i + 1), at) : into);
          });
        } else {
          (q.unasked ? unasked : into).rows.push({
            label: (!q.unasked && q.label) || words(key),
            value: answered(v, q),
            hint: q.full ? q.full + '\n' + at : at,
          });
        }
      });
    }
    walk(form, 'form', loose);
    return out.concat([loose, unasked]).filter(function (s) {
      return s.rows.length;
    });
  }

  return { facts: facts, sections: sections, words: words, answer: answer };
})();
if (typeof window !== 'undefined') window.LabsVisitView = LabsVisitView;
