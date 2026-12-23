/*
 * Targeting grades: one grade per picked area, beside the area picker (area_picker.js).
 *
 * The picker still chooses WHICH areas; this list says how each one stands
 * ("Currently working here", "Confident", "Unsafe to work", ...). It listens to the
 * picker's hidden input (a JSON list of descriptors, re-sent on every change),
 * keeps a grade and an optional note per area across changes, and writes the
 * graded list ([{...descriptor, grade, note}]) to its own hidden input, which the
 * form posts. An area the organisation graded before shows what it said then
 * ("was: Not confident"), so a follow-up reads as a comparison.
 *
 * Config (json_script, `tg-config`): {grades: [{key, label, colour}], previous:
 * {key: {grade, grade_label, note}}, picker_input, output, mount, submitted_at}.
 * `places_only`: a country added with no places in it is not an area to grade.
 * A <select> per area, so it works with a thumb on a phone.
 */
(function (global) {
  'use strict';

  // The same identity as service_areas.area_key, so a grade follows its area to the server and back.
  function areaKey(desc) {
    const ref =
      desc && typeof desc.ref === 'object' && desc.ref ? desc.ref : {};
    if (ref.boundary_id) return String(ref.boundary_id);
    return `${desc.source || ''}:${desc.region || ref.region || ''}:${
      desc.name || ''
    }`;
  }

  // The picker's hidden input, read. With `placesOnly`, a country added with no places in it is left
  // out: a page that opens on a country has not been told anything about it yet.
  function pickedAreas(text, placesOnly) {
    let areas = [];
    try {
      areas = text ? JSON.parse(text) : [];
    } catch (e) {
      areas = [];
    }
    return placesOnly ? areas.filter((desc) => !desc.no_detail) : areas;
  }

  // Rows for the picked areas, in the picker's order, each with the grade it has (or had).
  function rows(picked, state, previous) {
    return (picked || []).map((desc) => {
      const key = areaKey(desc);
      const was = (previous || {})[key] || null;
      const now = state[key] || {};
      return {
        key,
        desc,
        grade: now.grade !== undefined ? now.grade : was ? was.grade : '',
        note: now.note !== undefined ? now.note : was ? was.note || '' : '',
        was,
      };
    });
  }

  // What the form posts: every picked area with its grade; null while one is ungraded.
  function payload(list) {
    if (!list.length || list.some((r) => !r.grade)) return null;
    return list.map((r) => ({
      ...r.desc,
      grade: r.grade,
      ...(r.note ? { note: r.note } : {}),
    }));
  }

  // A place's row on the need map: its own, else that of the area it lies in
  // (hdx-SOM.012.010 in hdx-SOM.012), as targeting.need_for on the server.
  function needOf(cfg, key) {
    const need = (cfg && cfg.need) || {};
    let k = String(key || '');
    while (k) {
      if (need[k]) return { ...need[k], key: k };
      k = k.slice(0, Math.max(0, k.lastIndexOf('.')));
    }
    return null;
  }

  // How a place ranks on the call's map of need ("Need 82%, #3 of 74"), or '' when it is not ranked.
  function needText(cfg, key) {
    const n = needOf(cfg, key);
    if (!n) return '';
    const whole = n.key === key ? '' : ` (${n.name} as a whole)`;
    return `Need ${n.value}, #${n.rank} of ${cfg.need_of}${whole}`;
  }

  function el(tag, attrs, text) {
    const node = document.createElement(tag);
    Object.entries(attrs || {}).forEach(([k, v]) => {
      if (k === 'class') node.className = v;
      else if (k.startsWith('data-')) node.setAttribute(k, v);
      else node[k] = v;
    });
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function create(cfg) {
    const pickerInput = document.getElementById(cfg.picker_input);
    const output = document.getElementById(cfg.output);
    const mount = document.getElementById(cfg.mount);
    if (!pickerInput || !output || !mount) return null;
    const grades = cfg.grades || [];
    const byKey = Object.fromEntries(grades.map((g) => [g.key, g]));
    const state = {};
    let picked = cfg.initial || [];

    function write(list) {
      const out = payload(list);
      output.value = out ? JSON.stringify(out) : '';
      const missing = list.filter((r) => !r.grade).length;
      const submit = cfg.submit ? document.getElementById(cfg.submit) : null;
      if (submit) submit.disabled = !list.length || missing > 0;
      const hint = mount.querySelector('[data-tg-hint]');
      if (hint)
        hint.textContent = !list.length
          ? 'Pick areas on the map or in the list, then grade each one here.'
          : missing
            ? `${missing} area${missing === 1 ? '' : 's'} still need${
                missing === 1 ? 's' : ''
              } a grade.`
            : 'Every area has a grade.';
    }

    function render() {
      const list = rows(picked, state, cfg.previous);
      mount.innerHTML = '';
      const head = el('div', {
        class: 'flex flex-wrap items-center gap-2 mb-2',
      });
      head.appendChild(
        el(
          'h3',
          { class: 'text-base font-semibold text-gray-900 mr-auto' },
          'Grade each area',
        ),
      );
      if (list.length > 1) {
        const all = el('select', {
          class: 'border border-gray-300 rounded-lg px-2 py-2 text-sm',
          'data-testid': 'tg-all',
          ariaLabel: 'Give every area the same grade',
        });
        all.appendChild(el('option', { value: '' }, 'Set all to…'));
        grades.forEach((g) =>
          all.appendChild(el('option', { value: g.key }, g.label)),
        );
        all.addEventListener('change', () => {
          if (!all.value) return;
          list.forEach(
            (r) =>
              (state[r.key] = { ...(state[r.key] || {}), grade: all.value }),
          );
          render();
        });
        head.appendChild(all);
      }
      mount.appendChild(head);
      mount.appendChild(
        el('p', { class: 'text-sm text-gray-600 mb-3', 'data-tg-hint': '1' }),
      );

      const ul = el('ul', {
        class: 'divide-y divide-gray-100 border border-gray-200 rounded-lg',
      });
      list.forEach((r) => {
        const li = el('li', {
          class: 'p-3 flex flex-col gap-2',
          'data-testid': 'tg-row',
          'data-key': r.key,
        });
        const top = el('div', { class: 'flex flex-wrap items-center gap-2' });
        const swatch = el('span', {
          class: 'inline-block w-3 h-3 rounded-full shrink-0',
        });
        swatch.style.background = (byKey[r.grade] || {}).colour || '#e5e7eb';
        top.appendChild(swatch);
        const name = el(
          'span',
          { class: 'font-medium text-gray-900 mr-auto' },
          r.desc.name || 'An area',
        );
        if (r.desc.parent_name)
          name.appendChild(
            el(
              'span',
              { class: 'text-gray-500 font-normal' },
              ` · ${r.desc.parent_name}`,
            ),
          );
        top.appendChild(name);
        const need = needText(cfg, r.key);
        if (need) {
          const chip = el('span', {
            class:
              'inline-flex items-center gap-1.5 rounded border border-gray-200 px-2 py-1 text-xs text-gray-700',
            'data-testid': 'tg-need',
            title: cfg.need_label || '',
          });
          const dot = el('span', { class: 'inline-block w-3 h-3 rounded-sm' });
          dot.style.background = needOf(cfg, r.key).colour;
          chip.appendChild(dot);
          chip.appendChild(el('span', {}, need));
          top.appendChild(chip);
        }
        const select = el('select', {
          class:
            'border border-gray-300 rounded-lg px-2 py-2 text-sm min-w-[12rem]',
          'data-testid': 'tg-grade',
          ariaLabel: `Grade for ${r.desc.name || 'this area'}`,
        });
        select.appendChild(el('option', { value: '' }, 'Choose a grade…'));
        grades.forEach((g) => {
          const opt = el('option', { value: g.key }, g.label);
          if (g.key === r.grade) opt.selected = true;
          select.appendChild(opt);
        });
        // After every option is in: a select's value set before its options exist is lost.
        select.value = r.grade || '';
        select.addEventListener('change', () => {
          state[r.key] = { ...(state[r.key] || {}), grade: select.value };
          render();
        });
        top.appendChild(select);
        li.appendChild(top);
        if (r.was) {
          const changed = r.was.grade !== r.grade;
          li.appendChild(
            el(
              'p',
              {
                class: `text-xs ${
                  changed ? 'text-amber-700' : 'text-gray-500'
                }`,
                'data-testid': 'tg-was',
              },
              changed
                ? `Changed: was “${r.was.grade_label || r.was.grade}”${
                    cfg.submitted_at ? ` on ${cfg.submitted_at}` : ''
                  }`
                : `Same as last time${
                    cfg.submitted_at ? ` (${cfg.submitted_at})` : ''
                  }`,
            ),
          );
        } else if (
          (cfg.previous && Object.keys(cfg.previous).length) ||
          cfg.submitted_at
        ) {
          li.appendChild(
            el(
              'p',
              { class: 'text-xs text-sky-700', 'data-testid': 'tg-was' },
              'New since last time',
            ),
          );
        }
        const note = el('input', {
          type: 'text',
          class: 'border border-gray-200 rounded-lg px-2 py-1.5 text-sm w-full',
          placeholder:
            'Why? (optional: access, security, who you work with there)',
          value: r.note || '',
          maxLength: 500,
          'data-testid': 'tg-note',
        });
        note.addEventListener('input', () => {
          state[r.key] = {
            ...(state[r.key] || {}),
            note: note.value,
            grade: (state[r.key] || {}).grade ?? r.grade,
          };
          write(rows(picked, state, cfg.previous));
        });
        li.appendChild(note);
        ul.appendChild(li);
      });
      if (list.length) mount.appendChild(ul);
      const dropped = Object.keys(cfg.previous || {}).filter(
        (k) => !list.some((r) => r.key === k),
      );
      if (dropped.length) {
        mount.appendChild(
          el(
            'p',
            {
              class: 'mt-2 text-xs text-gray-500',
              'data-testid': 'tg-dropped',
            },
            `Not in this answer, graded last time: ${dropped
              .map((k) => cfg.previous[k].name || k)
              .join(', ')}.`,
          ),
        );
      }
      write(list);
      paint(list);
    }

    // Paint each picked area on the page's map its grade's colour (AreaPicker.maps[cfg.picker_id]).
    function paint(list) {
      const picker =
        cfg.picker_id &&
        typeof window !== 'undefined' &&
        window.AreaPicker &&
        window.AreaPicker.maps &&
        window.AreaPicker.maps[cfg.picker_id];
      if (!picker || typeof picker.colour !== 'function') return;
      const byArea = {};
      list.forEach((r) => {
        if (r.grade && byKey[r.grade]) byArea[r.key] = byKey[r.grade].colour;
      });
      picker.colour((desc) => byArea[areaKey(desc)] || null);
    }

    function fromPicker() {
      picked = pickedAreas(pickerInput.value, cfg.places_only);
      render();
    }

    pickerInput.addEventListener('change', fromPicker);
    if (pickerInput.value) fromPicker();
    else render();
    return { render, state, rows: () => rows(picked, state, cfg.previous) };
  }

  function boot() {
    const node = document.getElementById('tg-config');
    if (!node) return;
    create(JSON.parse(node.textContent));
  }

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading')
      document.addEventListener('DOMContentLoaded', boot);
    else boot();
  }

  global.TargetingGrades = {
    areaKey,
    pickedAreas,
    rows,
    payload,
    needText,
    create,
    boot,
  };
})(typeof window !== 'undefined' ? window : globalThis);
