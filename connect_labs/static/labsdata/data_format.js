// How the Data page writes a value: dates, counts, a result's cells and its CSV. Nothing here
// touches the page. `labsdata/display.py` says which formats a result can ask for.
window.LabsDataFormat = (function () {
  'use strict';

  // "09:42", or with the day when it was not today.
  function clock(iso) {
    const at = new Date(iso);
    if (!iso || Number.isNaN(at.getTime())) return '';
    const time = at.toLocaleTimeString('en-GB', {
      hour: '2-digit',
      minute: '2-digit',
    });
    return at.toDateString() === new Date().toDateString()
      ? time
      : `${at.toLocaleDateString('en-GB', { day: 'numeric', month: 'short' })}, ${time}`;
  }
  const plural = (n, one, many = `${one}s`) =>
    `${n.toLocaleString()} ${n === 1 ? one : many}`;

  // A cell as the result's display says (labsdata/display.py FORMATS): number_N,
  // percent_N (a fraction), currency_N, compact_N, date, month. No format: as before.
  function formatValue(v, format, currency) {
    if (!format) return typeof v === 'number' ? v.toLocaleString() : v;
    if (format === 'date' || format === 'month') {
      const d = new Date(String(v).length === 10 ? `${v}T00:00:00Z` : v);
      if (Number.isNaN(d.getTime())) return v;
      const opts =
        format === 'month'
          ? { month: 'short', year: 'numeric', timeZone: 'UTC' }
          : {
              day: 'numeric',
              month: 'short',
              year: 'numeric',
              timeZone: 'UTC',
            };
      return d.toLocaleDateString('en-GB', opts);
    }
    const n = typeof v === 'number' ? v : Number(v);
    if (v === '' || Number.isNaN(n)) return v;
    const [kind, places] = format.split('_');
    const digits = Math.max(0, Math.min(4, Number(places) || 0));
    const opts = {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    };
    try {
      if (kind === 'percent')
        return n.toLocaleString(undefined, { ...opts, style: 'percent' });
      if (kind === 'currency')
        return n.toLocaleString(undefined, {
          ...opts,
          style: 'currency',
          currency,
        });
      if (kind === 'compact')
        return n.toLocaleString(undefined, { ...opts, notation: 'compact' });
      return n.toLocaleString(undefined, opts);
    } catch (e) {
      return n.toLocaleString();
    }
  }

  function formatCell(v) {
    if (v === null || v === undefined) return 'null';
    return typeof v === 'number' ? v.toLocaleString() : String(v);
  }

  // A cell as Excel and Sheets will read it (OWASP CSV injection, as Scout's
  // frontend/src/lib/csv.ts): form answers are typed by field workers, and a text cell
  // starting with = + - @, a tab or a CR -- or their fullwidth forms, which some CJK
  // spreadsheets also treat as formulas -- would run as a formula, so it gets a leading
  // '. A number, or text that is only a number, cannot be a formula and is left alone.
  const FORMULA_PREFIX = /^[=+\-@\t\r]/;
  const PLAIN_NUMBER = /^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$/;
  function csvCell(v) {
    if (v === null || v === undefined) return '';
    let s = typeof v === 'object' ? JSON.stringify(v) : String(v);
    const numeric = typeof v === 'number' || PLAIN_NUMBER.test(s);
    if (!numeric && FORMULA_PREFIX.test(s.normalize('NFKC'))) s = `'${s}`;
    return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  }
  function toCsv(columns, rows) {
    return (
      [columns, ...rows].map((r) => r.map(csvCell).join(',')).join('\r\n') +
      '\r\n'
    );
  }

  return { clock, csvCell, formatCell, formatValue, plural, toCsv };
})();
