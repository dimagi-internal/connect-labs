/*
 * How easy each place is to reach: easy, moderate or hard, beside the area picker
 * when it asks an organisation where it works (area_picker.js, `country_first`).
 *
 * The picker chooses WHICH places; this list asks, for every one, how easy it is
 * for the organisation to reach. A place it picked is rated as itself. A whole
 * country (all of it, or named with no places in it) is rated one level down,
 * region by region, from the same list of regions the picker's checklist shows
 * (`urls.tree`); a country with no regions there is rated as itself. If the regions
 * cannot be loaded, the country waits (with a "Try again") rather than being rated
 * as itself, since the server would still ask for its regions. The server asks for
 * exactly the same places (solicitations/reach.py `to_rate`).
 *
 * It listens to the picker's hidden input (re-sent on every change), keeps each
 * rating across changes, and writes [{key, reach}] to its own hidden input, which
 * the form posts. With `required` the form does not submit while a place is
 * unrated (a "Save draft" button still does): the missing rows are marked and
 * named. Hover a choice for what it means; the three meanings are also on the
 * page, because a phone has no hover.
 *
 * Config: the picker's own (json_script `sap-config-<id>`), whose `reach` is
 * {name, ratings: [{key, label, hint}], initial: {key: rating}, required}.
 */
(function (global) {
  'use strict';

  // The same identity as service_areas.area_key, so a rating follows its place to the server and back.
  function areaKey(desc) {
    const ref =
      desc && typeof desc.ref === 'object' && desc.ref ? desc.ref : {};
    if (ref.boundary_id) return String(ref.boundary_id);
    return `${desc.source || ''}:${desc.region || ref.region || ''}:${desc.name || ''}`;
  }

  /*
   * The places to rate, grouped by country in the order the countries were picked:
   * [{country, name, whole, loading, failed, rows: [{key, desc}]}]. `trees` holds
   * each country's regions once loaded ({iso: [desc] | 'loading' | 'failed'}); an
   * empty list (the country has no regions) rates the country itself.
   */
  function groups(picked, trees, countryNames) {
    const out = [];
    const byIso = {};
    const seen = new Set();
    (picked || []).forEach((desc) => {
      const iso = desc.country || '';
      if (!byIso[iso]) {
        byIso[iso] = {
          country: iso,
          name: (countryNames || {})[iso] || iso,
          whole: false,
          loading: false,
          failed: false,
          rows: [],
        };
        out.push(byIso[iso]);
      }
      const group = byIso[iso];
      let rows = [{ key: areaKey(desc), desc }];
      if (Number(desc.level) === 0) {
        if (desc.name) group.name = desc.name;
        const tree = (trees || {})[iso];
        if (tree === 'loading' || tree === undefined) {
          group.loading = true;
          rows = [];
        } else if (tree === 'failed') {
          group.failed = true;
          rows = [];
        } else if (Array.isArray(tree) && tree.length) {
          group.whole = true;
          rows = tree.map((r) => ({ key: areaKey(r), desc: r }));
        }
      }
      rows.forEach((r) => {
        if (seen.has(r.key)) return;
        seen.add(r.key);
        group.rows.push(r);
      });
    });
    return out;
  }

  function allRows(list) {
    return list.reduce((acc, g) => acc.concat(g.rows), []);
  }

  // What the form posts: [{key, reach}] for every rated place asked about.
  function payload(list, state) {
    return allRows(list)
      .filter((r) => state[r.key])
      .map((r) => ({ key: r.key, reach: state[r.key] }));
  }

  function missing(list, state) {
    return allRows(list).filter((r) => !state[r.key]);
  }

  const TONE = {
    easy: {
      on: 'bg-green-100 text-green-900 border-green-600',
      card: 'bg-green-50 border-green-200',
      title: 'text-green-900',
      text: 'text-green-800',
    },
    moderate: {
      on: 'bg-amber-100 text-amber-900 border-amber-600',
      card: 'bg-amber-50 border-amber-200',
      title: 'text-amber-900',
      text: 'text-amber-800',
    },
    hard: {
      on: 'bg-red-100 text-red-900 border-red-600',
      card: 'bg-red-50 border-red-200',
      title: 'text-red-900',
      text: 'text-red-800',
    },
  };

  function el(tag, attrs, text) {
    const node = document.createElement(tag);
    Object.entries(attrs || {}).forEach(([k, v]) => {
      if (k === 'class') node.className = v;
      else if (k.startsWith('data-') || k.startsWith('aria-'))
        node.setAttribute(k, v);
      else node[k] = v;
    });
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function create(opts) {
    const pickerInput = opts.pickerInput;
    const output = opts.output;
    const mount = opts.mount;
    const cfg = opts.reach || {};
    const ratings = cfg.ratings || [];
    const state = { ...(cfg.initial || {}) };
    const trees = {};
    const getJson =
      opts.getJson ||
      ((url) =>
        fetch(url, { credentials: 'same-origin' }).then((r) => {
          if (!r.ok) throw new Error(String(r.status));
          return r.json();
        }));
    let picked = [];
    let showMissing = false;

    function loadRegions(iso) {
      if (trees[iso] !== undefined) return;
      if (!opts.treeUrl) {
        trees[iso] = []; // nowhere to ask: rate the country itself
        return;
      }
      trees[iso] = 'loading';
      getJson(`${opts.treeUrl}?${new URLSearchParams({ iso })}`)
        .then((d) => {
          trees[iso] = ((d && d.regions) || []).map((r) => {
            const { children, ...desc } = r; // eslint-disable-line no-unused-vars
            return desc;
          });
        })
        .catch(() => {
          trees[iso] = 'failed';
        })
        .finally(render);
    }

    function rate(key, value) {
      state[key] = value;
      render();
    }

    function ratingButtons(row) {
      const seg = el('div', {
        class:
          'inline-flex shrink-0 rounded-lg border border-gray-300 overflow-hidden',
        role: 'group',
        'aria-label': `How easy is it to reach ${row.desc.name || 'this place'}?`,
      });
      ratings.forEach((r, i) => {
        const on = state[row.key] === r.key;
        const b = el(
          'button',
          {
            type: 'button',
            class: `px-3 py-1.5 text-sm ${i ? 'border-l border-gray-300' : ''} ${
              on
                ? `${(TONE[r.key] || {}).on || 'bg-gray-100'} font-medium`
                : 'bg-white text-gray-600 hover:bg-gray-50'
            }`,
            title: r.hint,
            'aria-pressed': on ? 'true' : 'false',
            'data-testid': 'reach-choice',
            'data-reach': r.key,
          },
          r.label,
        );
        b.addEventListener('click', () => rate(row.key, r.key));
        seg.appendChild(b);
      });
      return seg;
    }

    function render() {
      const list = groups(picked, trees, opts.countryNames);
      list.forEach((g) => {
        picked
          .filter((d) => d.country === g.country && Number(d.level) === 0)
          .forEach(() => loadRegions(g.country));
      });
      const rows = allRows(list);
      const left = missing(list, state);
      output.value = JSON.stringify(payload(list, state));
      // Rebuilding drops the focused button: note which it was, to focus its new copy after.
      const active = document.activeElement;
      let refocus = null;
      if (active && mount.contains(active) && active.dataset) {
        const li = active.closest('[data-key]');
        const box = active.closest('[data-country]');
        refocus = {
          testid: active.dataset.testid,
          reach: active.dataset.reach,
          key: li ? li.dataset.key : null,
          country: box ? box.dataset.country : null,
        };
      }
      // Each country's list keeps where it was scrolled to: rating Mudug must not jump back to Awdal.
      const scrolled = {};
      mount.querySelectorAll('[data-reach-list]').forEach((u) => {
        scrolled[u.getAttribute('data-reach-list')] = u.scrollTop;
      });
      mount.innerHTML = '';
      if (!picked.length) return;

      mount.appendChild(
        el(
          'h3',
          { class: 'text-base font-semibold text-gray-900 mt-6' },
          'How easy is it for you to reach each place?',
        ),
      );
      mount.appendChild(
        el(
          'p',
          { class: 'text-sm text-gray-600 mt-1 mb-3' },
          'Rate every place. Where you work across a whole country, rate each of its regions: ' +
            'few organisations find every region easy.' +
            (cfg.required ? ' Required.' : ''),
        ),
      );
      const cards = el('div', {
        class: 'grid grid-cols-1 sm:grid-cols-3 gap-2 mb-3',
        'data-testid': 'reach-meanings',
      });
      ratings.forEach((r) => {
        const tone = TONE[r.key] || {};
        const card = el('div', {
          class: `rounded-lg border px-3 py-2 ${tone.card || 'bg-gray-50 border-gray-200'}`,
        });
        card.appendChild(
          el(
            'p',
            { class: `text-sm font-semibold ${tone.title || ''}` },
            r.label,
          ),
        );
        card.appendChild(
          el('p', { class: `text-xs mt-0.5 ${tone.text || ''}` }, r.hint),
        );
        cards.appendChild(card);
      });
      mount.appendChild(cards);

      const loading = list.some((g) => g.loading);
      const failed = list.filter((g) => g.failed);
      mount.appendChild(
        el(
          'p',
          {
            class: 'text-sm text-gray-600 mb-2',
            'data-testid': 'reach-count',
            'aria-live': 'polite',
          },
          loading
            ? 'Loading regions…'
            : `${rows.length - left.length} of ${rows.length} rated` +
                (failed.length
                  ? ` · regions of ${failed.map((g) => g.name).join(', ')} not loaded`
                  : ''),
        ),
      );

      list.forEach((g) => {
        const box = el('div', {
          class: 'border border-gray-200 rounded-lg mb-3',
          'data-testid': 'reach-group',
          'data-country': g.country,
        });
        const head = el('div', {
          class:
            'flex flex-wrap items-center gap-2 px-3 py-2 bg-gray-50 border-b border-gray-200 rounded-t-lg',
        });
        const title = el('div', { class: 'mr-auto text-sm' });
        title.appendChild(
          el('span', { class: 'font-semibold text-gray-900' }, g.name),
        );
        const rated = g.rows.filter((r) => state[r.key]).length;
        title.appendChild(
          el(
            'span',
            { class: g.failed ? 'text-red-700' : 'text-gray-500' },
            g.loading
              ? ' · loading its regions…'
              : g.failed
                ? ' · its regions could not be loaded'
                : `${g.whole ? ' · all of it: rate each region' : ''} · ${rated} of ${g.rows.length} rated`,
          ),
        );
        head.appendChild(title);
        if (g.failed) {
          const retry = el(
            'button',
            {
              type: 'button',
              class:
                'px-2 py-0.5 text-xs rounded border border-gray-300 bg-white hover:bg-gray-100',
              'data-testid': 'reach-retry',
            },
            'Try again',
          );
          retry.addEventListener('click', () => {
            delete trees[g.country];
            render();
          });
          head.appendChild(retry);
        }
        if (g.rows.length > 1) {
          const all = el('span', { class: 'text-xs text-gray-600' });
          all.appendChild(document.createTextNode(`Set all in ${g.name} to `));
          ratings.forEach((r) => {
            const b = el(
              'button',
              {
                type: 'button',
                class:
                  'ml-1 px-2 py-0.5 rounded border border-gray-300 bg-white hover:bg-gray-100',
                title: r.hint,
                'data-testid': 'reach-all',
                'data-reach': r.key,
              },
              r.label,
            );
            b.addEventListener('click', () => {
              g.rows.forEach((row) => (state[row.key] = r.key));
              render();
            });
            all.appendChild(b);
          });
          head.appendChild(all);
        }
        box.appendChild(head);
        const ul = el('ul', {
          class: `divide-y divide-gray-100 ${g.rows.length > 8 ? 'max-h-80 overflow-y-auto' : ''}`,
        });
        g.rows.forEach((row) => {
          const unrated = showMissing && !state[row.key];
          const li = el('li', {
            class: `flex flex-wrap items-center justify-between gap-2 px-3 py-2 ${unrated ? 'bg-red-50' : ''}`,
            'data-testid': 'reach-row',
            'data-key': row.key,
          });
          const name = el(
            'span',
            { class: 'text-sm font-medium text-gray-900' },
            row.desc.name || 'A place',
          );
          const where = g.whole ? '' : row.desc.parent_name || '';
          if (where)
            name.appendChild(
              el('span', { class: 'font-normal text-gray-500' }, ` · ${where}`),
            );
          li.appendChild(name);
          li.appendChild(ratingButtons(row));
          ul.appendChild(li);
        });
        ul.setAttribute('data-reach-list', g.country);
        box.appendChild(ul);
        mount.appendChild(box);
        if (scrolled[g.country]) ul.scrollTop = scrolled[g.country];
      });

      if (refocus) {
        let sel = `[data-testid="${refocus.testid}"]`;
        if (refocus.reach) sel += `[data-reach="${refocus.reach}"]`;
        let scope = mount;
        if (refocus.key) {
          scope = [...mount.querySelectorAll('[data-key]')].find(
            (n) => n.dataset.key === refocus.key,
          );
        } else if (refocus.country !== null) {
          scope = [...mount.querySelectorAll('[data-country]')].find(
            (n) => n.dataset.country === refocus.country,
          );
        }
        const again = scope && scope.querySelector(sel);
        if (again) again.focus({ preventScroll: true });
      }

      if (showMissing && left.length) {
        const names = left.slice(0, 5).map((r) => r.desc.name || 'a place');
        mount.appendChild(
          el(
            'p',
            {
              class: 'text-sm text-red-700',
              role: 'alert',
              'data-testid': 'reach-error',
            },
            `Say how easy it is to reach every place before saving: ${names.join(', ')}${left.length > 5 ? ` and ${left.length - 5} more` : ''}.`,
          ),
        );
      } else if (showMissing) showMissing = false;
    }

    function fromPicker() {
      try {
        picked = pickerInput.value ? JSON.parse(pickerInput.value) : [];
      } catch (e) {
        picked = [];
      }
      render();
    }

    // Required: hold the form until every place is rated. A draft may be saved unrated.
    const form = mount.closest ? mount.closest('form') : null;
    if (form && cfg.required) {
      form.addEventListener('submit', (event) => {
        const by = event.submitter;
        if (by && by.name === 'save_draft') return;
        const list = groups(picked, trees, opts.countryNames);
        const waiting = list.some((g) => g.loading || g.failed);
        if (!picked.length || (!waiting && !missing(list, state).length))
          return;
        event.preventDefault();
        showMissing = true;
        render();
        const first =
          mount.querySelector('[data-testid="reach-error"]') || mount;
        if (first.scrollIntoView)
          first.scrollIntoView({ behavior: 'smooth', block: 'center' });
      });
    }

    pickerInput.addEventListener('change', fromPicker);
    fromPicker();
    return {
      render,
      state,
      groups: () => groups(picked, trees, opts.countryNames),
    };
  }

  function boot() {
    document.querySelectorAll('script[id^="sap-config-"]').forEach((node) => {
      let cfg;
      try {
        cfg = JSON.parse(node.textContent);
      } catch (e) {
        return;
      }
      if (!cfg || !cfg.reach || !cfg.input_id) return;
      const pickerInput = document.getElementById(cfg.input_id);
      const mount = document.getElementById(`sap-${cfg.id}-reach`);
      const output = document.getElementById(`sap-${cfg.id}-reach-input`);
      if (!pickerInput || !mount || !output) return;
      const countryNames = {};
      (cfg.countries || []).forEach((c) => {
        if (c.alpha3) countryNames[c.alpha3] = c.name;
      });
      create({
        pickerInput,
        mount,
        output,
        reach: cfg.reach,
        treeUrl: (cfg.urls || {}).tree,
        countryNames,
      });
    });
  }

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading')
      document.addEventListener('DOMContentLoaded', boot);
    else boot();
  }

  global.AreaReach = { areaKey, groups, payload, missing, create, boot };
})(typeof window !== 'undefined' ? window : globalThis);
