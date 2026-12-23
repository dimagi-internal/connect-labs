/*
 * The area picker's other ways to name a place (window.AreaFinder), for people who
 * know its name and not where it is on a map:
 *
 *   - one SEARCH box for every level: a country, a region, a district or a ward,
 *     each result showing the places it is in, and other names people use
 *     ("MMC", "West Nile") finding the place or places they mean;
 *   - a CHECKLIST of one country's regions, each opening to its districts;
 *   - PASTE A LIST: labs reads the names, and the person ticks what is right
 *     before anything is added. Text that names no place is shown back.
 *
 * It holds no picks of its own. The picker (area_picker.js) gives it `picks` to read
 * and change, and calls refresh() whenever they change, so the map, the search, the
 * checklist and the list underneath always agree.
 *
 *   AreaFinder.create({
 *     searchEl, treeEl, pasteEl,     // where each part is drawn (leave one out to skip it)
 *     urls: { places, tree, match }, // microplans' boundary endpoints (or a link's)
 *     csrf,
 *     countries: [{alpha3, name}],   // the countries the checklist offers
 *     country: 'NGA' | '',           // the one it starts on
 *     minLevel: 0, limits: [area],   // what a limited call allows
 *     inView: () => 'NGA' | null,    // the country the map is on, for the search
 *     picks: { has(key), change(add, removeKeys) },
 *     onCountry: (alpha3) => {},     // a country was chosen in the checklist
 *     onShow: (places, hit) => {},   // places were added by name (hit: the search result)
 *     addText: 'Add',                // what a search result offers to do
 *     countryFirst: false,           // the country is chosen elsewhere (area_countries.js) and given
 *                                    // by setCountry: the search and the list are of that one alone
 *     addCountries: ([alpha3]) => {}, // countryFirst: pasted countries with no places in them
 *     only: [alpha3],                // countryFirst: the countries it is about, when they are fixed. The
 *                                    // list and the paste box are then shown together, not swapped.
 *     added: () => [alpha3],         // countryFirst: every country added, to read a pasted list in
 *   })  ->  { refresh(), setCountry(alpha3), country() }
 *
 * The rules for ticking are pure functions, tested on their own: AreaFinder.state,
 * AreaFinder.toggle, AreaFinder.withinLimits.
 */
(function (global) {
  'use strict';

  const SEARCH_WAIT_MS = 250;

  // ---- ticking regions and districts (pure) ---------------------------------
  // A tree is what the server sends: { country, regions: [{...area, children: [area]}], loose: [area] }.
  const top = (tree) => (tree.regions || []).concat(tree.loose || []);
  const kids = (node) => node.children || [];
  const parentOf = (tree, node) =>
    top(tree).find((r) => kids(r).indexOf(node) !== -1) || null;
  function areaOf(node) {
    const area = { ...node };
    delete area.children;
    return area;
  }

  // 'all' | 'some' | 'none' for a region, a district or the country itself.
  function state(tree, node, has) {
    const whole = tree.country;
    if (has(whole.key)) return 'all';
    if (node === whole) {
      const some = top(tree).some((n) => state(tree, n, has) !== 'none');
      return some ? 'some' : 'none';
    }
    if (has(node.key)) return 'all';
    const above = parentOf(tree, node);
    if (above) return has(above.key) ? 'all' : 'none';
    const on = kids(node).filter((c) => has(c.key)).length;
    if (!on) return 'none';
    return on === kids(node).length ? 'all' : 'some';
  }

  // What ticking or unticking one line changes: { add: [area], remove: [key] }. Unticking
  // one district of a whole region (or country) leaves the others in it ticked, by name.
  function toggle(tree, node, has) {
    const whole = tree.country;
    const add = [];
    const remove = [];
    const drop = (n) => {
      if (has(n.key)) remove.push(n.key);
    };
    const keepOthers = (nodes) =>
      nodes.forEach((n) => {
        if (n !== node) add.push(areaOf(n));
      });
    const on = state(tree, node, has) === 'all';

    if (node === whole) {
      if (on) return { add, remove: [whole.key] };
      top(tree).forEach((r) => {
        drop(r);
        kids(r).forEach(drop);
      });
      return { add: [areaOf(whole)], remove };
    }
    if (!on) {
      kids(node).forEach(drop);
      return { add: [areaOf(node)], remove };
    }
    const above = parentOf(tree, node);
    if (has(whole.key)) {
      remove.push(whole.key);
      keepOthers(top(tree).filter((r) => r !== above));
      if (above) keepOthers(kids(above));
    } else if (above && has(above.key)) {
      remove.push(above.key);
      keepOthers(kids(above));
    } else {
      drop(node);
      kids(node).forEach(drop);
    }
    return { add, remove };
  }

  // The lines of a tree that a limited call allows. A limit the tree does not hold (a ward)
  // cannot be placed in it, so the whole tree is kept and the server stays the judge.
  function withinLimits(tree, limits) {
    const mine = (limits || []).filter(
      (l) => l.country === tree.country.country,
    );
    if (!mine.length || mine.some((l) => Number(l.level) === 0)) return tree;
    const isLimit = (n) =>
      mine.some(
        (l) =>
          Number(l.level) === Number(n.level) &&
          (l.key === n.key ||
            (l.ref || {}).boundary_id === n.key ||
            l.name === n.name),
      );
    const country = { ...tree.country, closed: true };
    const regions = [];
    let found = 0;
    (tree.regions || []).forEach((r) => {
      if (isLimit(r)) {
        found += 1;
        regions.push(r);
        return;
      }
      const some = kids(r).filter(isLimit);
      found += some.length;
      if (some.length) regions.push({ ...r, children: some, closed: true });
    });
    const loose = (tree.loose || []).filter(isLimit);
    found += loose.length;
    return found >= mine.length
      ? { country, regions, loose }
      : { ...tree, country };
  }

  // Names compared as a person types them: no case, no accents.
  const fold = (s) =>
    String(s || '')
      .normalize('NFKD')
      .replace(/[̀-ͯ]/g, '')
      .toLowerCase();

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
  function message(into, text, bad) {
    into.innerHTML = '';
    const colour = bad ? 'text-red-600' : 'text-gray-500';
    const p = el('p', 'px-3 py-2 text-sm ' + colour, text);
    p.setAttribute('role', 'status');
    into.appendChild(p);
  }
  async function getJson(url, init) {
    const r = await fetch(url, { credentials: 'same-origin', ...init });
    let d = {};
    try {
      d = await r.json();
    } catch (e) {
      d = {};
    }
    if (!r.ok || d.status !== 'ok')
      throw new Error(d.detail || 'That did not work. Try again.');
    return d;
  }
  const LINK = 'text-xs text-brand-cornflower-blue hover:underline';

  function create(opts) {
    const { urls, picks } = opts;
    const minLevel = Number(opts.minLevel) || 0;
    const limits = opts.limits || [];
    const fixed = opts.only || [];
    const limited = fixed.length ? fixed : limits.map((l) => l.country);
    const countries = (opts.countries || []).filter(
      (c) => !limited.length || limited.indexOf(c.alpha3) !== -1,
    );
    const onCountry = opts.onCountry || function () {};
    const onShow = opts.onShow || function () {};
    const nameOf = (iso) =>
      (countries.find((c) => c.alpha3 === iso) || {}).name || iso;
    const first = !!opts.countryFirst;
    const covered = (p) => !limited.length || limited.indexOf(p.country) !== -1;
    const allowed = (p) => Number(p.level) >= minLevel && covered(p);
    // "Uganda" alone in a list says which country, not that it is all of it.
    const bare = (p) => first && !limited.length && Number(p.level) === 0;
    let country = '';
    let pasting = false; // countryFirst: the paste box is showing in place of the list

    // ---- search ---------------------------------------------------------------
    let searchInput = null;
    let results = null;
    let shown = [];
    let searched = '';
    let timer = null;
    let turn = 0;

    // With the country chosen first, all of it is a line in the list, not a search result.
    const placesOf = (hit) =>
      (hit.group ? hit.places : [hit]).filter(
        (p) => allowed(p) && !(first && Number(p.level) === 0),
      );
    const isPicked = (hit) => placesOf(hit).every((p) => picks.has(p.key));
    const upToDate = () => searched && searched === searchInput.value.trim();

    function buildSearch() {
      if (!opts.searchEl) return;
      const box = el('div', 'relative');
      searchInput = el('input', 'base-input w-full');
      searchInput.type = 'search';
      searchInput.placeholder = 'Search for any place';
      searchInput.setAttribute('aria-label', 'Search for any place');
      searchInput.setAttribute('autocomplete', 'off');
      searchInput.setAttribute('data-testid', 'sap-search');
      results = el(
        'div',
        'absolute z-20 left-0 right-0 mt-1 max-h-72 overflow-y-auto bg-white border border-gray-200 rounded-lg shadow-lg',
      );
      results.setAttribute('data-testid', 'sap-search-results');
      results.hidden = true;
      searchInput.addEventListener('input', () => {
        clearTimeout(timer);
        timer = setTimeout(search, SEARCH_WAIT_MS);
      });
      searchInput.addEventListener('focus', () => {
        if (upToDate()) results.hidden = false;
      });
      box.addEventListener('keydown', onSearchKey);
      document.addEventListener('click', (e) => {
        if (!box.contains(e.target)) results.hidden = true;
      });
      box.appendChild(searchInput);
      box.appendChild(results);
      opts.searchEl.appendChild(box);
    }
    function onSearchKey(e) {
      const rows = Array.from(results.querySelectorAll('button'));
      const at = rows.indexOf(document.activeElement);
      if (e.key === 'Escape') {
        results.hidden = true;
        searchInput.focus();
      } else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        if (results.hidden || !rows.length) return;
        e.preventDefault();
        const next = at + (e.key === 'ArrowDown' ? 1 : -1);
        if (next < 0) searchInput.focus();
        else rows[Math.min(next, rows.length - 1)].focus();
      } else if (e.key === 'Enter' && at === -1) {
        e.preventDefault(); // never submit the page's form from the search box
        if (!results.hidden && shown.length && upToDate()) choose(shown[0]);
      }
    }
    async function search() {
      const q = searchInput.value.trim();
      const mine = ++turn;
      if (q.length < 2) {
        results.hidden = true;
        searched = '';
        return;
      }
      const iso =
        country || limited[0] || (opts.inView ? opts.inView() : null) || '';
      message(results, 'Searching…');
      results.hidden = false;
      try {
        const query = new URLSearchParams({ q, iso });
        const d = await getJson(urls.places + '?' + query);
        if (mine !== turn) return; // a later search has gone out
        shown = (d.places || []).filter((p) => placesOf(p).length);
        searched = q;
        drawResults();
      } catch (e) {
        if (mine === turn) message(results, e.message, true);
      }
    }
    function underName(hit) {
      const bits = [];
      if (hit.path) bits.push(hit.path);
      else if (Number(hit.level) === 0) bits.push('Country');
      if (hit.group) bits.push(hit.places.length + ' places');
      if (hit.also && fold(hit.also) !== fold(hit.name))
        bits.push('also called ' + hit.also);
      return bits.join(' · ');
    }
    function drawResults() {
      results.innerHTML = '';
      if (!shown.length) {
        const hint = country
          ? 'Check the spelling.'
          : 'Check the spelling, or choose the country in the list first: some countries can only be searched once chosen.';
        message(results, 'No place found for “' + searched + '”. ' + hint);
        return;
      }
      shown.forEach((hit) => {
        const on = isPicked(hit);
        const b = button(
          '',
          'flex w-full items-center justify-between gap-3 px-3 py-2 text-left hover:bg-purple-50 focus:bg-purple-50 border-b border-gray-100 last:border-0',
          () => choose(hit),
        );
        b.setAttribute('data-testid', 'sap-search-result');
        const words = el('span', 'min-w-0');
        words.appendChild(
          el('span', 'text-sm font-medium text-gray-900', hit.name),
        );
        words.appendChild(
          el('span', 'block text-xs text-gray-500', underName(hit)),
        );
        b.appendChild(words);
        b.appendChild(
          el(
            'span',
            'shrink-0 text-xs ' + (on ? 'text-purple-700' : 'text-gray-500'),
            on ? 'Added' : opts.addText || (hit.group ? 'Add all' : 'Add'),
          ),
        );
        results.appendChild(b);
      });
    }
    function choose(hit) {
      if (!isPicked(hit)) {
        const places = placesOf(hit);
        picks.change(places, []);
        onShow(places, hit);
      }
      searchInput.value = '';
      searched = '';
      results.hidden = true;
      searchInput.focus();
      const iso = hit.country;
      if (!first && iso !== country && countries.some((c) => c.alpha3 === iso))
        setCountry(iso, true);
    }

    // ---- the checklist ----------------------------------------------------------
    const trees = {};
    const loads = {}; // the request out for a country, shared by whoever wants it
    const open = new Set(); // regions showing their districts
    let select = null;
    let filter = null;
    let list = null;

    function buildTree() {
      if (!opts.treeEl) return;
      if (!first) buildSelect();
      filter = el('input', 'base-input w-full mt-2 text-sm');
      filter.type = 'search';
      filter.placeholder = 'Filter this list';
      filter.setAttribute('aria-label', 'Filter the list of places');
      filter.hidden = true;
      filter.addEventListener('input', drawTree);
      filter.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') e.preventDefault();
      });
      opts.treeEl.appendChild(filter);
      list = el('div', 'mt-2 flex-1 min-h-0 overflow-y-auto');
      list.setAttribute('data-testid', 'sap-tree');
      opts.treeEl.appendChild(list);
    }
    function buildSelect() {
      const head = el('label', 'block text-sm font-medium text-gray-700');
      head.appendChild(el('span', '', 'Or tick places in'));
      select = el('select', 'base-dropdown mt-1 w-full');
      select.setAttribute('data-testid', 'sap-tree-country');
      const option = (value, text) => {
        const o = el('option', '', text);
        o.value = value;
        select.appendChild(o);
      };
      option('', 'Choose a country');
      countries.forEach((c) => option(c.alpha3, c.name));
      select.addEventListener('change', () => setCountry(select.value));
      head.appendChild(select);
      opts.treeEl.appendChild(head);
    }
    function loadTree(iso) {
      if (trees[iso]) return Promise.resolve();
      if (!loads[iso]) {
        const query = new URLSearchParams({ iso });
        loads[iso] = getJson(urls.tree + '?' + query)
          .then((d) => {
            trees[iso] = withinLimits(d, limits);
          })
          .finally(() => delete loads[iso]);
      }
      return loads[iso];
    }
    // The other countries added, one at a time once the one open is in, so opening each
    // does not wait. One that fails is asked for again when it is opened.
    let ahead = [];
    let fetchingAhead = false;
    const triedAhead = new Set();
    async function loadAhead(isos) {
      ahead = list ? isos : [];
      if (fetchingAhead || (navigator.connection || {}).saveData) return;
      fetchingAhead = true;
      for (;;) {
        const here = country;
        if (loads[here]) await loads[here].catch(() => {});
        const next = ahead.find((iso) => !trees[iso] && !triedAhead.has(iso));
        if (!next) break;
        if (loads[country]) continue; // another country was opened meanwhile
        triedAhead.add(next);
        await loadTree(next).catch(() => {});
        if (next === country) drawTree(); // it had failed when it was opened
      }
      fetchingAhead = false;
    }
    // `quiet`: follow a place already shown, so leave the map where it is.
    async function setCountry(iso, quiet) {
      country = iso || '';
      open.clear();
      if (first && searchInput) {
        clearTimeout(timer);
        turn += 1; // an answer still on its way was for the country before
        searchInput.value = '';
        searched = '';
        results.hidden = true;
        opts.searchEl.hidden = pasting || !country;
        const what = 'Search in ' + nameOf(country);
        searchInput.placeholder = what;
        searchInput.setAttribute('aria-label', what);
      }
      if (!list) return;
      if (select && select.value !== country) select.value = country;
      filter.value = '';
      filter.hidden = true;
      list.innerHTML = '';
      if (!country) {
        if (first)
          message(
            list,
            'Add a country above to see the places in it. You can also click a country on the map, or paste a list.',
          );
        return;
      }
      if (!quiet) onCountry(country);
      const asked = country;
      if (!trees[asked]) {
        message(list, 'Loading the places in ' + nameOf(asked) + '…');
        try {
          await loadTree(asked);
        } catch (e) {
          if (asked !== country) return;
          message(list, e.message, true);
          list.appendChild(
            button('Try again', LINK + ' px-3', () => setCountry(asked, true)),
          );
          return;
        }
      }
      if (asked === country) drawTree();
    }
    function line(tree, node, name, indent) {
      const row = el(
        'div',
        'flex items-center gap-2 py-1 text-sm' + (indent ? ' pl-6' : ''),
      );
      const label = el('label', 'flex items-center gap-2 min-w-0 flex-1');
      if (allowed(node) && !node.closed) {
        const s = state(tree, node, picks.has);
        const box = el('input', 'shrink-0');
        box.type = 'checkbox';
        box.checked = s === 'all';
        box.indeterminate = s === 'some';
        box.dataset.key = node.key;
        box.addEventListener('change', () => {
          const c = toggle(tree, node, picks.has);
          picks.change(c.add, c.remove);
        });
        label.appendChild(box);
      }
      const look = indent ? 'text-gray-700' : 'font-medium text-gray-900';
      label.appendChild(el('span', look, name));
      row.appendChild(label);
      return row;
    }
    function opener(region, showing) {
      const b = button(
        (showing ? 'Hide' : 'Show') + ' districts',
        LINK + ' shrink-0',
        () => {
          if (open.has(region.key)) open.delete(region.key);
          else open.add(region.key);
          drawTree();
        },
      );
      b.setAttribute('aria-expanded', showing ? 'true' : 'false');
      b.setAttribute('aria-label', b.textContent + ' in ' + region.name);
      b.dataset.key = 'open:' + region.key;
      return b;
    }
    function drawTree() {
      const tree = trees[country];
      if (!list || !tree) return;
      const scroll = list.scrollTop;
      const active = document.activeElement;
      const focused = list.contains(active) ? active.dataset.key : '';
      const want = fold(filter.value.trim());
      const named = (n) => fold(n.name).indexOf(want) !== -1;
      const rows = top(tree);
      list.innerHTML = '';
      // With the country chosen first, the search just above already narrows to it.
      filter.hidden = first || rows.length < 8;
      if (!rows.length)
        list.appendChild(
          el(
            'p',
            'text-sm text-gray-500',
            'There is no list of places inside ' + nameOf(country) + ' yet.',
          ),
        );
      if (!want && allowed(tree.country) && !tree.country.closed)
        list.appendChild(
          line(
            tree,
            tree.country,
            (first && !limited.length ? 'We work across all of ' : 'All of ') +
              nameOf(country),
          ),
        );
      let any = false;
      rows.forEach((r) => {
        // A filter that names a district opens its region to that district alone.
        const inside = want && !named(r) ? kids(r).filter(named) : null;
        if (inside && !inside.length) return;
        any = true;
        const row = line(tree, r, r.name);
        const showing = !!inside || open.has(r.key);
        if (kids(r).length && !inside) row.appendChild(opener(r, showing));
        list.appendChild(row);
        if (showing)
          (inside || kids(r)).forEach((c) =>
            list.appendChild(line(tree, c, c.name, true)),
          );
      });
      if (want && !any)
        list.appendChild(
          el('p', 'text-sm text-gray-500', 'Nothing here has that name.'),
        );
      list.scrollTop = scroll;
      if (focused) {
        const again = Array.from(list.querySelectorAll('[data-key]')).find(
          (n) => n.dataset.key === focused,
        );
        if (again) again.focus();
      }
    }

    // ---- paste a list ------------------------------------------------------------
    let area = null;
    let found = null;
    let go = null;
    let readIn = null; // the countries the list being shown, or on its way, was read in

    // Beside the map there is room for the list or the box, so one button swaps them.
    let showPasting = null;
    function swapper(box) {
      const show = () => {
        box.hidden = !pasting;
        if (opts.treeEl) opts.treeEl.hidden = pasting;
        if (opts.searchEl) opts.searchEl.hidden = pasting || !country;
        swap.textContent = pasting
          ? 'Back to the list'
          : 'Paste a list instead';
      };
      const swap = button('', LINK + ' mt-3 text-sm', () => {
        pasting = !pasting;
        show();
        if (pasting) area.focus();
      });
      swap.setAttribute('data-testid', 'sap-paste-toggle');
      showPasting = show;
      show();
      return swap;
    }
    function buildPaste() {
      if (!opts.pasteEl) return;
      const box = first
        ? el('div')
        : el('details', 'rounded-lg border border-gray-200 px-4 py-3');
      box.setAttribute('data-testid', 'sap-paste');
      if (!first)
        box.appendChild(
          el(
            'summary',
            'cursor-pointer text-sm font-medium text-gray-700',
            'Or paste a list',
          ),
        );
      area = el(
        'textarea',
        'base-textarea w-full text-sm' + (first ? '' : ' mt-3'),
      );
      area.rows = 4;
      area.maxLength = 6000;
      area.placeholder = fixed.length
        ? 'Paste names, one per line or with commas between them'
        : 'Nigeria - Borno - MMC, Jere, Konduga\nUganda - Gulu, Lira';
      area.setAttribute('aria-label', 'A list of places');
      box.appendChild(area);
      go = button(
        'Find these places',
        'mt-2 button button-sm outline-style',
        readList,
      );
      box.appendChild(go);
      found = el('div', 'mt-3');
      found.setAttribute('aria-live', 'polite');
      found.setAttribute('data-testid', 'sap-paste-found');
      box.appendChild(found);
      opts.pasteEl.appendChild(box);
      if (first && !fixed.length) opts.pasteEl.appendChild(swapper(box));
    }
    const added = () => (opts.added ? opts.added() : []);
    // A country it was read in has been removed: adding what it found would bring that back.
    const outdated = () =>
      !!readIn && readIn.some((iso) => added().indexOf(iso) === -1);
    function dropFound() {
      readIn = null;
      message(
        found,
        'You removed a country. Click “Find these places” to read your list again.',
      );
    }
    async function readList() {
      if (!area.value.trim()) {
        message(found, 'Paste a list of places first.', true);
        return;
      }
      go.disabled = true;
      message(found, 'Reading your list…');
      readIn = added();
      try {
        const d = await getJson(urls.match, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': opts.csrf || '',
          },
          body: JSON.stringify({
            text: area.value,
            iso: country || limited[0] || '',
            also: Array.from(new Set(limited.concat(readIn))),
          }),
        });
        if (readIn) drawFound(d); // else a country was removed meanwhile, and it says so
      } catch (e) {
        if (readIn) message(found, e.message, true);
      } finally {
        go.disabled = false;
      }
    }
    function tickbox(places, ticked, title, detail) {
      const label = el('label', 'flex items-start gap-2 py-1 text-sm');
      const box = el('input', 'mt-0.5 shrink-0');
      box.type = 'checkbox';
      box.checked = ticked;
      box.places = places;
      const words = el('span', 'min-w-0');
      words.appendChild(el('span', 'font-medium text-gray-900', title));
      if (detail)
        words.appendChild(el('span', 'text-gray-500', ' · ' + detail));
      label.appendChild(box);
      label.appendChild(words);
      return label;
    }
    function matchedRow(it, places) {
      const title = it.group || places[0].name;
      const note = bare(places[0])
        ? 'Adds the country. Say where in it, or that it is all of it, in the list.'
        : it.note;
      const detail = it.group
        ? [places.map((p) => p.name).join(', '), it.note]
        : [
            places[0].path,
            fold(it.text) !== fold(title) && 'you wrote “' + it.text + '”',
            note,
          ];
      return tickbox(
        places,
        it.ticked,
        title,
        detail.filter(Boolean).join(' · '),
      );
    }
    // A name several places share, or a near spelling: the person says which, if any.
    function askRow(it, places) {
      const ask = el(
        'fieldset',
        'my-1 rounded border border-amber-200 bg-amber-50 px-3 py-2',
      );
      ask.setAttribute('data-testid', 'sap-paste-ask');
      ask.appendChild(el('legend', 'sr-only', 'Places for “' + it.text + '”'));
      ask.appendChild(
        el('p', 'text-sm text-amber-900', '“' + it.text + '”: ' + it.note),
      );
      places.forEach((p) =>
        ask.appendChild(tickbox([p], false, p.name, p.path)),
      );
      return ask;
    }
    function drawFound(d) {
      found.innerHTML = '';
      const unmatched = [];
      const rows = el('div');
      (d.items || []).forEach((it) => {
        // The heading of places that were read ("Nigeria - Kano - Gwale") is not an answer of its own.
        if (it.heading) return;
        const places = (it.places || []).filter(allowed);
        if (places.length)
          rows.appendChild(
            it.status === 'match' ? matchedRow(it, places) : askRow(it, places),
          );
        // A place too wide for this call ("Nigeria") is a heading, not a miss.
        else if (
          it.status === 'none' ||
          !(it.places || []).some(covered) // in a country this call does not cover
        )
          unmatched.push(it.text);
      });
      const some = rows.childNodes.length > 0;
      if (some) {
        found.appendChild(
          el(
            'p',
            'text-sm font-medium text-gray-700',
            'Check these before adding',
          ),
        );
        found.appendChild(rows);
      }
      drawUnmatched(unmatched);
      if (d.needs_country)
        found.appendChild(
          el(
            'p',
            'mt-1 text-sm text-gray-600',
            'Which country is this? Write it in your list, or choose it above, then try again.',
          ),
        );
      if (!some) return;
      found.appendChild(
        button(
          'Add ticked places',
          'mt-2 button button-sm primary-dark',
          () => {
            const add = [];
            rows.querySelectorAll('input').forEach((b) => {
              if (b.checked) add.push(...b.places);
            });
            if (!add.length) return;
            readIn = null; // used: what follows is a report
            const places = add.filter((p) => !bare(p));
            if (places.length) {
              picks.change(places, []);
              onShow(places);
            }
            if (places.length < add.length)
              opts.addCountries(add.filter(bare).map((p) => p.country));
            message(
              found,
              'Added ' +
                add.length +
                (add.length === 1 ? ' place.' : ' places.'),
            );
            drawUnmatched(unmatched);
            if (!unmatched.length) area.value = '';
          },
        ),
      );
    }
    function drawUnmatched(texts) {
      if (!texts.length) return;
      const box = el('ul', 'mt-2 space-y-1 text-sm text-amber-900');
      box.setAttribute('data-testid', 'sap-paste-unmatched');
      texts.forEach((t) =>
        box.appendChild(
          el(
            'li',
            '',
            '“' + t + '” didn’t match a place. Search for it, or leave it out.',
          ),
        ),
      );
      found.appendChild(box);
    }

    buildSearch();
    buildTree();
    buildPaste();
    const start =
      opts.country || (countries.length === 1 ? countries[0].alpha3 : '');
    if (first) setCountry('', true);
    else if (countries.some((c) => c.alpha3 === start)) setCountry(start, true);

    return {
      refresh() {
        drawTree();
        if (outdated()) dropFound();
        if (results && !results.hidden && searched) drawResults();
      },
      setCountry,
      loadAhead,
      country: () => country,
      // countryFirst: the list, when the paste box was in its place.
      showList() {
        if (!pasting) return;
        pasting = false;
        showPasting();
      },
    };
  }

  global.AreaFinder = { create, state, toggle, withinLimits };
})(typeof window !== 'undefined' ? window : globalThis);
