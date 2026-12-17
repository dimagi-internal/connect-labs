/*
 * The area picker's first question (window.AreaCountries): WHICH COUNTRIES, before where
 * in each. One box takes one country or several typed together ("Nigeria, Uganda"), and
 * each one added is a button saying how far it has got: "Nigeria · 2 places", "Uganda ·
 * needs detail". The open one is what the list and the map beside it show.
 *
 * A country added and left at that is not the same answer as "all of it": it is kept as a
 * country whose places were not given (missing(); service_areas.py `no_detail`), and the
 * page asks once, on sending, whether that was meant. It never refuses.
 *
 * It holds which countries were added and which is open. The places are the picker's
 * (area_picker.js), read through `picks` and drawn again on refresh().
 *
 *   AreaCountries.create({
 *     el, headEl, nextEl, remindEl,     // the question, "Where in X?", the next country, the reminder
 *     countries: [{alpha3, name, also: ['drc']}],
 *     start: ['NGA'],                   // countries there from the beginning
 *     fixed: false,                     // a call's own countries: no box, none added or dropped, no reminder
 *     placesUrl,                        // looks up what is typed when it is a place, not a country
 *     input,                            // the form's field: its form is where the reminder is given
 *     picks: { all() },                 // [area] picked now
 *     onOpen: (alpha3 | '', quiet) => {},   // quiet: the map stays where it is
 *     onFill: () => {},                 // about to add places in the open one: show the list
 *     onPlace: (hit) => {},             // a place was chosen in the box
 *     onRemove: (alpha3) => {},         // drop every place in it
 *     onChange: () => {},               // the countries added changed
 *   })  ->  { refresh(), add([alpha3], quiet), open(alpha3, quiet), current(), list(), missing(), nameOf(alpha3) }
 *
 * AreaCountries.read(text, countries, here) is the reading of what was typed, tested on its own.
 */
(function (global) {
  'use strict';

  const SEARCH_WAIT_MS = 250;
  const MOST = 6; // countries offered for one name half typed

  // ---- reading names (pure) ---------------------------------------------------
  const norm = (s) =>
    String(s || '')
      .normalize('NFKD')
      .replace(/[̀-ͯ'’‘`]/g, '')
      .toLowerCase()
      .replace(/&/g, ' and ')
      .replace(/[^a-z0-9]+/g, ' ')
      .trim();
  // Every name a country goes by, read once: the box is read again on each key.
  const catalogs = new WeakMap();
  function catalogOf(countries) {
    if (!catalogs.has(countries)) {
      const rows = countries.map((c) => ({
        c,
        name: norm(c.name),
        all: [c.name].concat(c.also || []).map(norm),
      }));
      const byName = new Map();
      rows.forEach((r) => {
        if (!byName.has(r.name)) byName.set(r.name, r.c);
      });
      rows.forEach((r) =>
        r.all.forEach((n) => {
          if (!byName.has(n)) byName.set(n, r.c);
        }),
      );
      const words = Array.from(byName.keys(), (n) => n.split(' ').length);
      catalogs.set(countries, { rows, byName, longest: Math.max(1, ...words) });
    }
    return catalogs.get(countries);
  }
  const exact = (text, countries) =>
    catalogOf(countries).byName.get(norm(text)) || null;
  function starting(text, countries) {
    const want = norm(text);
    if (want.length < 2) return [];
    return catalogOf(countries)
      .rows.filter((r) => r.all.some((n) => n.startsWith(want)))
      .map((r) => r.c);
  }
  // How many letters were added, dropped, changed or swapped with the next between two words.
  function edits(a, b) {
    const d = [Array.from({ length: b.length + 1 }, (_, i) => i)];
    for (let i = 1; i <= a.length; i++) {
      d[i] = [i];
      for (let j = 1; j <= b.length; j++) {
        d[i][j] = Math.min(
          d[i - 1][j] + 1,
          d[i][j - 1] + 1,
          d[i - 1][j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1),
        );
        if (i > 1 && j > 1 && a[i - 1] === b[j - 2] && a[i - 2] === b[j - 1])
          d[i][j] = Math.min(d[i][j], d[i - 2][j - 2] + 1);
      }
    }
    return d[a.length][b.length];
  }
  function misspelt(text, countries) {
    const want = norm(text);
    if (want.length < 5) return [];
    const away = catalogOf(countries)
      .rows.filter((r) => Math.abs(r.name.length - want.length) <= 2)
      .map((r) => [edits(want, r.name), r.c]);
    const least = Math.min(2, ...away.map(([n]) => n));
    return away
      .filter(([n]) => n === least)
      .slice(0, 3)
      .map(([, c]) => c);
  }
  // One stretch of text between commas, as the country names in it and what is left over:
  // "Nigeria and Uganda", "Trinidad and Tobago", "Nigeria Ug".
  function pieces(part, countries) {
    if (exact(part, countries) || starting(part, countries).length)
      return [part];
    const words = part.split(/\s+/).filter(Boolean);
    const { longest } = catalogOf(countries);
    const out = [];
    let left = [];
    const keep = () => {
      if (left.length) out.push(left.join(' '));
      left = [];
    };
    for (let i = 0; i < words.length;) {
      let to = Math.min(words.length, i + longest);
      while (to > i && !exact(words.slice(i, to).join(' '), countries)) to -= 1;
      if (to > i) {
        keep();
        out.push(words.slice(i, to).join(' '));
        i = to;
      } else {
        if (/^(and|et|&)$/i.test(words[i])) keep();
        else left.push(words[i]);
        i += 1;
      }
    }
    keep();
    return out;
  }
  // "western", "North East": which part of a country, not the start of a country's name.
  const SIDE =
    /^((north|south|east|west)(ern)?|central)( ?(north|south|east|west|central)(ern)?)*$/;
  // Where the country a piece is about was written, when it names none: straight after it
  // ("western Uganda"), else straight before it ("Uganda Kano"), else the nearest. -1: nowhere.
  function about(named, at) {
    const order = [at + 1, at - 1];
    for (let i = at + 2; i < named.length; i++) order.push(i);
    for (let i = at - 2; i >= 0; i--) order.push(i);
    const to = order.find((i) => named[i]);
    return to === undefined ? -1 : to;
  }
  // [{ text, country, near: [country], guess: bool, within: country, full }]: `country` is the
  // one it names; `near` those it may be the start of, or (guess) a misspelling of; `within`
  // the one written with it, to look for a place in, and `full` the two together as they were
  // written. `here` is the country already open, which is what a side typed alone
  // ("western") is a side of.
  function read(text, countries, here) {
    const whole = exact(text, countries) ? [text] : text.split(/[,;/\n]+/);
    const parts = whole.map((t) => t.trim()).filter(Boolean);
    return parts.reduce((all, part) => {
      const texts = pieces(part, countries);
      const named = texts.map((t) => exact(t, countries));
      return all.concat(
        texts.map((t, i) => {
          const country = named[i];
          const side = !country && SIDE.test(norm(t));
          const at = country ? -1 : about(named, i);
          let within = at === -1 ? null : named[at];
          const full =
            at === -1 ? t : at < i ? texts[at] + ' ' + t : t + ' ' + texts[at];
          if (side && !within && parts.length === 1) within = here || null;
          // With its country written beside it, only the last word can be a name half typed.
          const half = !within || (!side && i === texts.length - 1);
          let near = half
            ? starting(t, countries).filter((c) => c !== country)
            : [];
          const guess = !country && !near.length;
          if (guess && !side) near = misspelt(t, countries);
          near = near.slice(0, MOST);
          return { text: t, country, near, guess, within, full };
        }),
      );
    }, []);
  }

  // ---- drawing --------------------------------------------------------------
  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  }
  function button(text, className, on) {
    const b = el('button', className, text);
    b.type = 'button';
    b.addEventListener('click', on);
    return b;
  }
  const inWords = (names) =>
    names.length < 2
      ? names.join('')
      : names.slice(0, -1).join(', ') + ' and ' + names[names.length - 1];

  function create(opts) {
    const { picks } = opts;
    const countries = opts.countries || [];
    const fixed = !!opts.fixed;
    const onChange = opts.onChange || function () {};
    const added = (opts.start || []).slice();
    let current = '';
    const nameOf = (iso) =>
      (countries.find((c) => c.alpha3 === iso) || {}).name || iso;
    const inside = (iso) => picks.all().filter((p) => p.country === iso);
    const missing = () =>
      fixed ? [] : added.filter((iso) => !inside(iso).length);

    let input = null;
    let results = null;
    let chips = null;
    let timer = null;
    let turn = 0;

    // ---- the box ----------------------------------------------------------------
    function build() {
      if (!fixed) buildBox();
      chips = el('div', 'mt-3 flex flex-wrap gap-2');
      chips.setAttribute('role', 'group');
      chips.setAttribute(
        'aria-label',
        fixed ? 'Countries this call covers' : 'Countries added',
      );
      chips.setAttribute('data-testid', 'sap-countries');
      opts.el.appendChild(chips);
      opts.el.hidden = fixed && added.length < 2;
    }
    function buildBox() {
      const label = el(
        'label',
        'block text-base font-semibold text-gray-900',
        'Which countries do you work in?',
      );
      const box = el('div', 'relative mt-2');
      input = el('input', 'base-input w-full');
      input.type = 'search';
      input.maxLength = 500;
      input.id = (opts.el.id || 'sap-countries') + '-box';
      label.htmlFor = input.id;
      input.placeholder = 'Type one or more countries';
      input.setAttribute('autocomplete', 'off');
      input.setAttribute('data-testid', 'sap-country-box');
      results = el(
        'div',
        'absolute z-30 left-0 right-0 mt-1 max-h-72 overflow-y-auto bg-white border border-gray-200 rounded-lg shadow-lg',
      );
      results.setAttribute('data-testid', 'sap-country-results');
      results.hidden = true;
      input.addEventListener('input', look);
      box.addEventListener('keydown', onKey);
      document.addEventListener('click', (e) => {
        if (!box.contains(e.target)) dismiss();
      });
      box.appendChild(input);
      box.appendChild(results);
      opts.el.appendChild(label);
      opts.el.appendChild(box);
    }
    // Closed by the person: an answer still on its way must not open it again.
    function dismiss() {
      clearTimeout(timer);
      turn += 1;
      results.hidden = true;
    }
    function onKey(e) {
      const rows = Array.from(results.querySelectorAll('button'));
      const at = rows.indexOf(document.activeElement);
      if (e.key === 'Escape') {
        dismiss();
        input.focus();
      } else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        if (results.hidden || !rows.length) return;
        e.preventDefault();
        const next = at + (e.key === 'ArrowDown' ? 1 : -1);
        if (next < 0) input.focus();
        else rows[Math.min(next, rows.length - 1)].focus();
      } else if (e.key === 'Enter' && at === -1) {
        e.preventDefault(); // never submit the page's form from here
        if (!results.hidden && rows.length) rows[0].click();
      }
    }
    function resultRow(title, under, action, on) {
      const b = button(
        '',
        'flex w-full items-center justify-between gap-3 px-3 py-2 text-left hover:bg-purple-50 focus:bg-purple-50 border-b border-gray-100 last:border-0',
        (e) => {
          // The row goes when it is used: a click on something gone reads as one outside.
          e.stopPropagation();
          on();
        },
      );
      b.setAttribute('data-testid', 'sap-country-result');
      const words = el('span', 'min-w-0');
      words.appendChild(el('span', 'text-sm font-medium text-gray-900', title));
      if (under)
        words.appendChild(el('span', 'block text-xs text-gray-500', under));
      b.appendChild(words);
      b.appendChild(el('span', 'shrink-0 text-xs text-gray-500', action));
      results.appendChild(b);
    }
    // What is left in the box once some of what was typed has been dealt with.
    function finish(rest) {
      dismiss();
      // Each with its country, or "western, central" would be read as the start of two others.
      // One alone is looked for in the country now open.
      const alone = (r) =>
        rest.length === 1 && r.within && r.within.alpha3 === current;
      const said = rest.map((r) => r.within);
      input.value = rest
        .filter((r) => !r.country || said.indexOf(r.country) === -1)
        .map((r) => (alone(r) ? r.text : r.full))
        .join(', ');
      input.focus();
      if (rest.length) look();
    }
    function look() {
      clearTimeout(timer);
      const typed = input.value.trim();
      const mine = ++turn;
      results.innerHTML = '';
      if (typed.length < 2) {
        results.hidden = true;
        return;
      }
      const parts = read(
        typed,
        countries,
        countries.find((c) => c.alpha3 === current),
      );
      const without = (used) => parts.filter((p) => used.indexOf(p) === -1);
      const together = parts.filter(
        (p) => p.country || (!p.guess && p.near.length === 1),
      );
      const isos = Array.from(
        new Set(together.map((p) => (p.country || p.near[0]).alpha3)),
      );
      if (isos.length > 1)
        resultRow(
          inWords(isos.map(nameOf)),
          '',
          isos.length === 2 ? 'Add both' : 'Add all ' + isos.length,
          () => {
            add(isos);
            finish(without(together));
          },
        );
      const offered = new Set();
      parts.forEach((p) =>
        (p.country ? [p.country] : []).concat(p.near).forEach((c) => {
          if (offered.has(c.alpha3)) return;
          offered.add(c.alpha3);
          resultRow(
            c.name,
            p.guess ? 'Did you mean this? You typed “' + p.text + '”' : '',
            added.indexOf(c.alpha3) === -1 ? 'Add' : 'Added',
            () => {
              add([c.alpha3]);
              finish(without([p]));
            },
          );
        }),
      );
      results.hidden = !results.childNodes.length;
      // Not every word was a country: it may be a place in one ("Kano", "western Uganda").
      const other = parts.filter((p) => p.guess);
      if (!other.length || !opts.placesUrl) return;
      const last = other[other.length - 1];
      // A country is done with once a place in it is added.
      const left = (hit) =>
        without([last]).filter(
          (p) => !p.country || p.country.alpha3 !== hit.country,
        );
      const iso = last.within ? last.within.alpha3 : '';
      const asks = [{ q: last.text, iso, rest: left }];
      // With its country first ("western Uganda"), where that is the only answer; then by
      // itself, as it may be somewhere else ("Uganda Kano"). Or all of it as one name.
      if (last.within)
        asks.unshift({
          q: last.text + ' ' + last.within.name,
          iso,
          rest: left,
        });
      else if (parts.length > 1 && !/[,;/\n]/.test(typed))
        asks.unshift({ q: typed, iso, rest: () => [] });
      timer = setTimeout(() => lookForPlace(asks, mine), SEARCH_WAIT_MS);
    }
    async function lookForPlace(asks, mine) {
      const [{ q, iso, rest }, ...others] = asks;
      let hits = [];
      let failed = false;
      try {
        const query = new URLSearchParams({ q, iso });
        const r = await fetch(opts.placesUrl + '?' + query, {
          credentials: 'same-origin',
        });
        const d = await r.json();
        failed = !r.ok || d.status !== 'ok';
        hits = (failed ? [] : d.places || []).filter(
          (h) => h.group || Number(h.level) > 0,
        );
      } catch (e) {
        failed = true;
      }
      if (mine !== turn) return; // more has been typed since, or it was closed
      if (!hits.length && !failed && others.length) {
        lookForPlace(others, mine);
        return;
      }
      hits.slice(0, 8).forEach((h) =>
        resultRow(
          h.name,
          h.path || nameOf(h.country),
          h.group ? 'Add all' : 'Add',
          () => {
            opts.onPlace(h);
            open(h.country, true);
            finish(rest(h));
          },
        ),
      );
      if (!results.childNodes.length) {
        const p = el(
          'p',
          'px-3 py-2 text-sm text-gray-500',
          failed
            ? 'That search did not work. Try again.'
            : 'No country or place found for “' +
                q +
                '”. Check the spelling, or add its country first.',
        );
        p.setAttribute('role', 'status');
        results.appendChild(p);
      }
      results.hidden = false;
    }

    // ---- the countries added -----------------------------------------------------
    function add(isos, quiet) {
      const fresh = isos.filter((iso) => added.indexOf(iso) === -1);
      added.push(...fresh);
      open(fresh[0] || isos[0], quiet);
      if (fresh.length) onChange();
    }
    function open(iso, quiet) {
      const moved = iso !== current;
      current = iso || '';
      if (moved || !quiet) opts.onOpen(current, !!quiet);
      draw();
    }
    function remove(iso) {
      const n = inside(iso).length;
      const what = n === 1 ? 'the place' : 'the ' + n + ' places';
      const ask =
        'Remove ' + nameOf(iso) + ' and ' + what + ' you added in it?';
      if (n && !global.confirm(ask)) return;
      added.splice(added.indexOf(iso), 1);
      opts.onRemove(iso);
      if (current === iso) open(added[0] || '');
      onChange();
      input.focus();
    }
    function progress(iso) {
      const here = inside(iso);
      if (here.some((p) => Number(p.level) === 0)) return 'whole country';
      if (here.length)
        return here.length + (here.length === 1 ? ' place' : ' places');
      return fixed ? 'no places yet' : 'needs detail';
    }
    function draw() {
      const lacking = missing();
      drawChips(lacking);
      if (opts.headEl)
        opts.headEl.textContent = current
          ? 'Where in ' + nameOf(current) + '?'
          : 'Where in each country?';
      drawNext(lacking);
      if (!opts.remindEl) return;
      if (!lacking.length) opts.remindEl.innerHTML = '';
      else if (opts.remindEl.firstChild)
        opts.remindEl.querySelector('p').textContent = reminder(lacking);
    }
    function drawChips(lacking) {
      const active = document.activeElement;
      const focused = chips.contains(active) ? active.dataset.iso : '';
      chips.innerHTML = '';
      added.forEach((iso) => {
        const on = iso === current;
        const chip = el(
          'span',
          'inline-flex items-center rounded-lg border bg-white ' +
            (on
              ? 'border-purple-700 ring-1 ring-purple-700'
              : 'border-gray-300'),
        );
        const b = button(
          '',
          'px-3 py-1.5 text-sm text-gray-900' + (on ? ' font-semibold' : ''),
          () => open(iso),
        );
        b.dataset.iso = iso;
        b.setAttribute('aria-pressed', on ? 'true' : 'false');
        b.appendChild(el('span', '', nameOf(iso) + ' · '));
        b.appendChild(
          el(
            'span',
            lacking.indexOf(iso) !== -1 ? 'text-amber-800' : 'text-gray-600',
            progress(iso),
          ),
        );
        chip.appendChild(b);
        if (!fixed) {
          const x = button(
            '×',
            'pr-3 pl-1 py-1.5 text-gray-500 hover:text-red-600 leading-none',
            () => remove(iso),
          );
          x.setAttribute('aria-label', 'Remove ' + nameOf(iso));
          chip.appendChild(x);
        }
        chips.appendChild(chip);
        if (focused === iso) b.focus();
      });
    }
    function drawNext(lacking) {
      if (!opts.nextEl) return;
      opts.nextEl.innerHTML = '';
      const at = Math.max(added.indexOf(current), 0);
      const next = added
        .slice(at + 1)
        .concat(added.slice(0, at))
        .find((iso) => lacking.indexOf(iso) !== -1);
      if (!next) return;
      const b = button(
        'Next: ' + nameOf(next),
        'button button-sm outline-style',
        () => {
          fillIn(next);
        },
      );
      b.setAttribute('data-testid', 'sap-next-country');
      opts.nextEl.appendChild(b);
    }
    // Open a country to add places in it, whatever was showing.
    function fillIn(iso) {
      open(iso);
      if (opts.onFill) opts.onFill();
      if (opts.el.scrollIntoView)
        opts.el.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }

    // ---- asking once before it is sent ---------------------------------------------
    const reminder = (lacking) =>
      'You haven’t said where you work in ' +
      inWords(lacking.map(nameOf)) +
      '. Add places, or continue if you can’t be more specific.';
    let reminded = false;
    const form = opts.input && opts.input.form;
    function remind(e) {
      const lacking = missing();
      const draft = e.submitter && e.submitter.formNoValidate;
      if (reminded || draft || !lacking.length || !opts.remindEl) return;
      e.preventDefault();
      e.stopImmediatePropagation();
      opts.remindEl.innerHTML = '';
      const note = el(
        'div',
        'mt-3 rounded-lg border border-amber-200 bg-amber-50 px-4 py-3',
      );
      note.setAttribute('role', 'alert');
      note.setAttribute('data-testid', 'sap-remind');
      note.appendChild(el('p', 'text-sm text-amber-900', reminder(lacking)));
      const row = el('div', 'mt-2 flex flex-wrap gap-2');
      const fill = button('Add places', 'button button-sm primary-dark', () => {
        const [next] = missing(); // it may have changed since this was shown
        opts.remindEl.innerHTML = '';
        if (next) fillIn(next);
      });
      const carryOn = button(
        'Continue without places',
        'button button-sm outline-style',
        () => {
          reminded = true;
          form.requestSubmit(e.submitter || undefined);
        },
      );
      row.appendChild(fill);
      row.appendChild(carryOn);
      note.appendChild(row);
      opts.remindEl.appendChild(note);
      if (note.scrollIntoView)
        note.scrollIntoView({ behavior: 'smooth', block: 'center' });
      fill.focus({ preventScroll: true });
    }
    if (form && !fixed) form.addEventListener('submit', remind, true);

    build();
    return {
      // The places changed: a country they are in is one the person works in.
      refresh() {
        // A call's own countries stay the only ones.
        (fixed ? [] : picks.all()).forEach((p) => {
          if (p.country && added.indexOf(p.country) === -1)
            added.push(p.country);
        });
        if (!current && added.length) open(added[0], true);
        else draw();
      },
      add,
      open,
      current: () => current,
      list: () => added.slice(),
      missing,
      nameOf,
    };
  }

  global.AreaCountries = { create, read };
})(typeof window !== 'undefined' ? window : globalThis);
