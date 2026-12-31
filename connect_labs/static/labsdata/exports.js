// A data space's dictionary and de-identified exports (templates/labsdata/exports.html).
// Every call goes to labsdata/export_views.py, which opens the space as the person first;
// the page only draws what comes back and never holds a value from a visit.
(function () {
  'use strict';
  const cfg = window.LABSDATA_DX;
  if (!cfg) return;
  const $ = (id) => document.getElementById(id);
  const state = { dict: null, filter: 'all', search: '', selected: new Set() };
  const SENSITIVE = new Set(['identifier', 'free_text', 'gps', 'media']);
  const PARAMS = {
    round: ['step', 25],
    coarsen: ['decimals', 2],
    shift: ['max_days', 30],
    pseudonymise: ['namespace', ''],
  };

  function esc(v) {
    return String(v == null ? '' : v).replace(
      /[&<>"']/g,
      (c) =>
        ({
          '&': '&amp;',
          '<': '&lt;',
          '>': '&gt;',
          '"': '&quot;',
          "'": '&#39;',
        })[c],
    );
  }

  async function call(url, body) {
    const opts =
      body === undefined
        ? { credentials: 'same-origin' }
        : {
            method: 'POST',
            credentials: 'same-origin',
            headers: {
              'Content-Type': 'application/json',
              'X-CSRFToken': cfg.csrf,
            },
            body: JSON.stringify(body),
          };
    const res = await fetch(url, opts);
    let data = {};
    try {
      data = await res.json();
    } catch (e) {
      /* not JSON */
    }
    if (!res.ok)
      throw new Error(data.message || `Request failed (${res.status})`);
    return data;
  }

  // A box keeps one message per cause (an action, a load, the last scan), so the reload
  // after a refused save does not wipe the reason off the screen.
  const errors = {};
  function showError(where, cause, err) {
    const causes = (errors[where] = { ...errors[where], [cause]: err });
    $(where).innerHTML = ['action', 'load', 'scan']
      .filter((c) => causes[c])
      .map(
        (c) =>
          `<div class="dx-error" role="alert">${esc(causes[c].message || causes[c])}${c === 'load' ? ' <button type="button" class="dx-btn ghost" data-again>Try again</button>' : ''}</div>`,
      )
      .join('');
  }

  // Something the person asked for: a refusal stays until they ask for something else.
  async function doing(where, work) {
    showError(where, 'action', null);
    try {
      await work();
      return true;
    } catch (e) {
      showError(where, 'action', e);
      return false;
    }
  }

  // --- lists that refresh themselves ------------------------------------------------

  // One look to come per list, however often the list is read or drawn.
  const nextLook = {};
  function lookAgain(list, load) {
    clearTimeout(nextLook[list]);
    nextLook[list] = load && setTimeout(() => load(true), 4000);
  }

  // Draw a list again without taking away what someone is typing in it: the draw waits
  // until they leave the field (or, when nobody asked for it, an open select), and text
  // not saved yet is carried over.
  const TYPING = 'textarea, input[type="text"]';
  const UNSAVED = '[data-act="meaning"], [data-note], [data-ack]';
  const held = new Map();
  function redraw(list, html, unasked) {
    const box = $(list);
    const now = box.contains(document.activeElement)
      ? document.activeElement
      : null;
    held.delete(list);
    if (now && now.matches(unasked ? `${TYPING}, select` : TYPING)) {
      held.set(list, html);
      return;
    }
    const kept = [...box.querySelectorAll(UNSAVED)].filter(
      (n) => n.value !== n.defaultValue || n.checked !== n.defaultChecked,
    );
    box.innerHTML = html();
    const same = (old) =>
      [...box.querySelectorAll(old.tagName)].find(
        (n) =>
          Object.keys(old.dataset).length &&
          JSON.stringify({ ...n.dataset }) ===
            JSON.stringify({ ...old.dataset }),
      );
    kept.forEach((old) => {
      const n = same(old);
      if (!n) return;
      n.value = old.value;
      n.checked = old.checked;
    });
    const back = now && same(now);
    if (back) back.focus();
  }
  for (const list of ['dx-rows', 'dx-export-rows'])
    $(list).addEventListener('focusout', () =>
      // Not at once: the click that took the focus must still find its button.
      setTimeout(
        () => held.has(list) && redraw(list, held.get(list), true),
        500,
      ),
    );

  // --- fields ---------------------------------------------------------------------

  function flaggedKeys() {
    return new Set(
      (state.dict.flags || []).map((f) => f.entry).filter(Boolean),
    );
  }

  function shown(entry, flagged) {
    if (
      state.search &&
      !`${entry.label} ${entry.meaning}`.toLowerCase().includes(state.search)
    )
      return false;
    if (state.filter === 'todo') return !entry.reviewed;
    if (state.filter === 'out') return entry.effective !== 'drop';
    if (state.filter === 'flagged') return flagged.has(entry.key);
    if (state.filter === 'case') return entry.key.startsWith('@case:');
    return true;
  }

  function settingCell(e) {
    if (!cfg.isManager) {
      const p = Object.keys(e.params || {}).length
        ? ` ${esc(JSON.stringify(e.params))}`
        : '';
      return `${esc(labelOf(e.setting))}${p}`;
    }
    const opts = state.dict.settings
      .map(
        (s) =>
          `<option value="${s.value}" ${s.value === e.setting ? 'selected' : ''}>${esc(s.label)}</option>`,
      )
      .join('');
    const param = PARAMS[e.setting];
    const pv = param ? ((e.params || {})[param[0]] ?? param[1]) : '';
    return (
      `<select aria-label="Setting for ${esc(e.label)}" data-act="setting" data-key="${esc(e.key)}">${opts}</select>` +
      (param
        ? ` <input class="param" type="text" data-act="param" data-key="${esc(e.key)}" title="${param[0]}" aria-label="${param[0].replace('_', ' ')} for ${esc(e.label)}" value="${esc(pv)}">`
        : '') +
      (e.reviewed
        ? ''
        : ` <button class="dx-btn ghost" style="padding:1px 6px;font-size:11px" data-act="review" data-key="${esc(e.key)}" title="Allow at this setting">Review</button>`) +
      (e.suggested_setting !== e.setting
        ? `<div class="dx-muted">Suggested: ${esc(labelOf(e.suggested_setting))}</div>`
        : '')
    );
  }

  function labelOf(setting) {
    const s = (state.dict.settings || []).find((x) => x.value === setting);
    return s ? s.label : setting;
  }

  function exportPill(e) {
    if (!e.reviewed)
      return '<span class="dx-pill todo">Dropped until reviewed</span>';
    if (e.effective === 'drop')
      return '<span class="dx-pill drop">Dropped</span>';
    return `<span class="dx-pill out">${esc(labelOf(e.effective))}</span>`;
  }

  function sourcesText(e) {
    if (e.column) return '<small>visits column</small>';
    if (e.key.startsWith('@case:'))
      return `<small>case field, from the registry · inherits ${esc(e.inherits === 'unset' || !e.inherits ? 'unset: dropped until its sources are reviewed' : labelOf(e.inherits))}</small>`;
    const n = e.sources.length;
    const builds = [...new Set(e.sources.flatMap((s) => s.builds || []))].sort(
      (a, b) => a - b,
    );
    const spellings = [...new Set(e.sources.map((s) => s.path))];
    const extra =
      spellings.length > 1
        ? `<small>also: ${spellings.slice(1).map(esc).join(', ')}</small>`
        : '';
    const range = builds.length
      ? `builds ${builds[0]}${builds.length > 1 ? '–' + builds[builds.length - 1] : ''}`
      : 'no build recorded';
    const visits = e.sources.reduce((t, s) => t + (s.visits || 0), 0);
    return `${extra}<small>${n} form${n === 1 ? '' : 's'} · ${range} · ${visits} visits</small>`;
  }

  const scanGoesOn = () =>
    !!state.dict && ['queued', 'running'].includes(state.dict.scan_status);

  function drawFields(unasked) {
    const d = state.dict;
    $('dx-counts').textContent =
      `${d.counts.entries} · ${d.counts.reviewed} reviewed · ${d.counts.exported} exported`;
    // A scan runs on the worker: while it is queued or running, say so and look again.
    const scanning = scanGoesOn();
    $('dx-scan').disabled = scanning;
    $('dx-scanned').textContent = scanning
      ? `Scanning (${d.scan_status})… this page updates when it is done`
      : d.scanned_at
        ? `Scanned ${new Date(d.scanned_at).toLocaleString()} (${d.scanned_visits} visits)`
        : 'Never scanned';

    showError(
      'dx-fields-error',
      'scan',
      d.scan_status === 'failed' &&
        `The last scan failed (${d.scan_error || 'error'}). Scan again.`,
    );
    redraw('dx-rows', fieldRows, unasked);
    drawFlags();
    drawChanges();
    syncSelection();
  }

  function fieldRows() {
    const flagged = flaggedKeys();
    const rows = state.dict.entries.filter((e) => shown(e, flagged));
    return rows.length
      ? rows
          .map(
            (e) => `
      <tr>
        <td>${cfg.isManager ? `<input type="checkbox" aria-label="Select ${esc(e.label)}" data-act="select" data-key="${esc(e.key)}" ${state.selected.has(e.key) ? 'checked' : ''}>` : ''}</td>
        <td class="path">${esc(e.label)}${flagged.has(e.key) ? ' <span class="dx-pill warn">flag</span>' : ''}${e.quasi ? ' <span class="dx-pill drop" title="Can single someone out together with other fields">combination</span>' : ''}${sourcesText(e)}</td>
        <td><span class="dx-kind ${SENSITIVE.has(e.kind) ? 'sens' : ''}">${esc(e.kind.replace('_', ' '))}</span></td>
        <td>${cfg.isManager ? `<textarea aria-label="Meaning of ${esc(e.label)}" data-act="meaning" data-key="${esc(e.key)}" placeholder="What the question asks, per app version">${esc(e.meaning)}</textarea>` : esc(e.meaning)}</td>
        <td>${cfg.isManager ? `<select aria-label="Level of ${esc(e.label)}" data-act="level" data-key="${esc(e.key)}"><option value="visit" ${e.level === 'visit' ? 'selected' : ''}>Visit</option><option value="case" ${e.level === 'case' ? 'selected' : ''}>Case</option></select>` : esc(e.level)}</td>
        <td>${settingCell(e)}</td>
        <td>${exportPill(e)}${e.reviewed_by ? `<div class="dx-muted">${esc(e.reviewed_by)}</div>` : ''}</td>
      </tr>`,
          )
          .join('')
      : '<tr><td colspan="7" class="dx-muted">No fields to show. Scan the space to find what its forms carry.</td></tr>';
  }

  function drawFlags() {
    const flags = state.dict.flags || [];
    if (!flags.length) {
      $('dx-flags').innerHTML = '';
      return;
    }
    $('dx-flags').innerHTML =
      `<div class="dx-note" style="margin:0 12px 8px"><b>${flags.length} thing(s) to look at</b>
      <ul class="dx-checks">${flags
        .slice(0, 50)
        .map(
          (
            f,
          ) => `<li><b>${esc(f.label)}</b>: ${esc((f.detail.paths || []).join(', '))}${f.detail.deliver_unit ? ` (${esc(f.detail.deliver_unit)})` : ''}${f.detail.newest_build ? ` · last in build ${esc(f.detail.last_build)}, newest ${esc(f.detail.newest_build)}` : ''}${f.detail.was ? ` · was ${esc(f.detail.was)}, now ${esc(f.detail.now)}` : ''}
        ${cfg.isManager ? ` <button class="dx-link" style="color:#16006d;text-decoration:underline" data-act="resolve" data-flag="${f.id}">Done</button>` : ''}</li>`,
        )
        .join('')}</ul></div>`;
  }

  function drawChanges() {
    $('dx-changes').innerHTML = (state.dict.changes || [])
      .map(
        (c) => `<tr>
      <td class="dx-muted">${esc(new Date(c.at).toLocaleString())}</td><td>${esc(c.user || '')}</td><td>${esc(c.action)}</td>
      <td class="path">${esc(c.entry)}</td><td class="dx-muted">${esc(summarise(c))}</td></tr>`,
      )
      .join('');
  }

  function summarise(c) {
    if (c.action === 'scan')
      return `${c.after.entries} new fields, ${c.after.sources} new spellings or forms, ${c.after.flags} flags over ${c.after.visits} visits`;
    const b = c.before || {},
      a = c.after || {};
    const parts = [];
    for (const k of [
      'setting',
      'level',
      'meaning',
      'quasi',
      'reviewed',
      'registry_id',
    ]) {
      if (JSON.stringify(b[k]) !== JSON.stringify(a[k]) && k in a)
        parts.push(
          `${k}: ${JSON.stringify(b[k] ?? '')} → ${JSON.stringify(a[k])}`,
        );
    }
    return parts.join('; ');
  }

  function syncSelection() {
    if (!cfg.isManager) return;
    $('dx-accept').disabled = state.selected.size === 0;
    $('dx-merge').disabled = state.selected.size !== 2;
  }

  let dictSeq = 0;
  async function loadDictionary(unasked) {
    const seq = ++dictSeq;
    lookAgain('fields', null);
    try {
      const dict = await call(cfg.dictionaryUrl);
      if (seq !== dictSeq) return; // a later read answers for this one
      const before = state.dict;
      state.dict = dict;
      if (
        cfg.isManager &&
        dict.registry_id &&
        dict.registry_id !== (before || {}).registry_id
      )
        $('dx-registry').value = dict.registry_id;
      if (!unasked || JSON.stringify(dict) !== JSON.stringify(before))
        drawFields(unasked);
      showError('dx-fields-error', 'load', null);
    } catch (e) {
      if (seq !== dictSeq) return;
      showError('dx-fields-error', 'load', e);
    }
    // After a look that failed too: the scan is still going on.
    if (scanGoesOn()) lookAgain('fields', loadDictionary);
  }

  function entryOf(key) {
    return state.dict.entries.find((e) => e.key === key);
  }

  async function saveEntry(key, change, saved) {
    await doing('dx-fields-error', async () => {
      const res = await call(cfg.entryUrl, { key, ...change });
      const i = state.dict.entries.findIndex((e) => e.key === key);
      state.dict.entries[i] = res.entry;
      if (saved) saved();
    });
    // Refused or not: the row goes back to what is saved (a refused meaning stays typed).
    await loadDictionary();
  }

  // A setting's own number; without one given, where that setting starts.
  function paramsFor(setting, raw) {
    const p = PARAMS[setting];
    if (!p) return {};
    const value = raw ?? p[1];
    return { [p[0]]: typeof p[1] === 'number' ? Number(value) : value };
  }

  $('dx-rows').addEventListener('change', (ev) => {
    const t = ev.target,
      key = t.dataset.key,
      act = t.dataset.act;
    if (act === 'select') {
      t.checked ? state.selected.add(key) : state.selected.delete(key);
      syncSelection();
      return;
    }
    if (act === 'setting') {
      saveEntry(key, { setting: t.value, params: paramsFor(t.value) });
      return;
    }
    if (act === 'param') {
      const e = entryOf(key);
      saveEntry(key, {
        setting: e.setting,
        params: paramsFor(e.setting, t.value),
      });
      return;
    }
    if (act === 'meaning') {
      const meaning = t.value;
      saveEntry(key, { meaning }, () => (t.defaultValue = meaning));
      return;
    }
    if (act === 'level') {
      saveEntry(key, { level: t.value });
    }
  });
  $('dx-rows').addEventListener('click', (ev) => {
    const t = ev.target;
    if (t.dataset.act === 'review') {
      const e = entryOf(t.dataset.key);
      saveEntry(e.key, { setting: e.setting, params: e.params || {} });
    }
  });
  $('dx-flags').addEventListener('click', async (ev) => {
    const id = ev.target.dataset.flag;
    if (!id) return;
    await doing('dx-fields-error', async () => {
      await call(
        cfg.flagResolveUrl.replace(/\/0\/resolve\/$/, `/${id}/resolve/`),
        {},
      );
      await loadDictionary();
    });
  });
  document.querySelectorAll('.dx-filter button').forEach((b) =>
    b.addEventListener('click', () => {
      state.filter = b.dataset.filter;
      document
        .querySelectorAll('.dx-filter button')
        .forEach((x) => x.setAttribute('aria-pressed', String(x === b)));
      drawFields();
    }),
  );
  $('dx-search').addEventListener('input', (ev) => {
    state.search = ev.target.value.trim().toLowerCase();
    drawFields();
  });
  $('dx-scan').addEventListener('click', async () => {
    $('dx-scan').disabled = true;
    const asked = await doing('dx-fields-error', () => call(cfg.scanUrl, {}));
    if (asked)
      await loadDictionary(); // shows "Scanning…" and looks again until it is done
    else $('dx-scan').disabled = false;
  });
  if (cfg.isManager) {
    $('dx-all').addEventListener('change', (ev) => {
      const flagged = flaggedKeys();
      state.dict.entries
        .filter((e) => shown(e, flagged))
        .forEach((e) =>
          ev.target.checked
            ? state.selected.add(e.key)
            : state.selected.delete(e.key),
        );
      drawFields();
    });
    $('dx-accept').addEventListener('click', async () => {
      if (
        !window.confirm(
          `Allow ${state.selected.size} field(s) at their suggested settings?`,
        )
      )
        return;
      await doing('dx-fields-error', async () => {
        await call(cfg.acceptUrl, { keys: [...state.selected] });
        state.selected.clear();
        await loadDictionary();
      });
    });
    $('dx-merge').addEventListener('click', async () => {
      const [a, b] = [...state.selected];
      const ea = entryOf(a),
        eb = entryOf(b);
      if (
        !window.confirm(
          `Treat "${eb.label}" as the same question as "${ea.label}"? The merged field takes the stricter setting and needs reviewing again.`,
        )
      )
        return;
      await doing('dx-fields-error', async () => {
        await call(cfg.mergeUrl, { into: a, other: b });
        state.selected.clear();
        await loadDictionary();
      });
    });
    $('dx-registry-save').addEventListener('click', async () => {
      await doing('dx-fields-error', async () => {
        await call(cfg.registryUrl, {
          registry_id: $('dx-registry').value.trim(),
        });
        await loadDictionary();
      });
    });
  }

  // --- lineage ---------------------------------------------------------------------

  $('dx-lineage-load').addEventListener('click', async () => {
    const body = $('dx-lineage-body');
    body.innerHTML =
      '<p class="dx-muted">Reading the workflow, its pipelines and registry…</p>';
    try {
      const res = await call(cfg.lineageUrl);
      if (!res.available) {
        body.innerHTML = `<p class="dx-muted">${esc(res.reason)}</p>`;
        return;
      }
      body.innerHTML = `<p class="dx-muted">${res.counts.properties} properties; ${res.counts.unset} read a field nobody has reviewed.</p>
        <div class="dx-wrap" style="max-height:420px"><table class="dx"><thead><tr><th>Property</th><th>Inherits</th><th>Reads</th><th>Unreviewed sources</th></tr></thead><tbody>
        ${res.properties
          .map(
            (
              p,
            ) => `<tr><td class="path">${esc(p.name)}<small>${esc(p.label || '')}</small></td>
          <td><span class="dx-pill ${p.inherits === 'unset' ? 'fail' : p.inherits === 'keep' ? 'out' : 'drop'}">${esc(p.inherits === 'unset' ? 'unset (sensitive)' : labelOf(p.inherits))}</span></td>
          <td class="dx-muted">${esc((p.reads || []).join(', '))}</td><td class="path">${esc((p.unset_paths || []).slice(0, 6).join(', '))}${(p.unset_paths || []).length > 6 ? '…' : ''}</td></tr>`,
          )
          .join('')}
        </tbody></table></div>`;
    } catch (e) {
      body.innerHTML = `<div class="dx-error">${esc(e.message)}</div>`;
    }
  });

  $('dx-cases-add').addEventListener('click', async () => {
    const body = $('dx-lineage-body');
    try {
      const res = await call(cfg.casesUrl, {});
      if (!res.available) {
        body.innerHTML = `<p class="dx-muted">${esc(res.reason)}</p>`;
        return;
      }
      body.innerHTML = `<p class="dx-muted">${res.case_fields.added} case field(s) added and ${res.case_fields.updated} updated. They are in the field list above, dropped until reviewed.</p>`;
      await loadDictionary();
    } catch (e) {
      body.innerHTML = `<div class="dx-error">${esc(e.message)}</div>`;
    }
  });

  // --- exports ---------------------------------------------------------------------

  // What to know before asking someone to sign it, until its own checks say so.
  function notesOf(x) {
    if (x.checks && x.checks.checks) return '';
    return (x.notes || [])
      .map((n) => `<div class="dx-muted">${esc(n)}</div>`)
      .join('');
  }

  function checksList(x) {
    const checks = (x.checks && x.checks.checks) || [];
    if (!checks.length)
      return x.error
        ? `<span class="dx-pill fail">error</span> <span class="dx-muted">${esc(x.error)}</span>`
        : '<span class="dx-muted">—</span>';
    return `<ul class="dx-checks">${checks.map((c) => `<li><span class="dx-pill ${c.status}">${esc(c.status)}</span> <b>${esc(c.name.replace('_', ' '))}</b>: ${esc(c.summary)}${detail(c)}</li>`).join('')}</ul>`;
  }

  function detail(c) {
    if (c.name === 'untagged' && c.detail.fields)
      return `<div class="dx-muted">${c.detail.fields
        .slice(0, 20)
        .map((f) => esc(f.path))
        .join(', ')}</div>`;
    if (c.name === 'pii_scan') {
      const cols = { ...(c.detail.fail || {}), ...(c.detail.warn || {}) };
      const lines = Object.entries(cols).map(
        ([col, hits]) =>
          `${col}: ${Object.entries(hits)
            .map(([k, n]) => `${n} ${k.replace('_', ' ')}`)
            .join(', ')}`,
      );
      return lines.length
        ? `<div class="dx-muted">${lines.map(esc).join('<br>')}</div>`
        : '';
    }
    return '';
  }

  function actions(x) {
    const out = [];
    if (x.can_download)
      out.push(
        `<a class="dx-btn" href="${cfg.exportBase}${x.id}/download/">Download</a>`,
      );
    if (x.can_sign_off) {
      const warned = ((x.checks && x.checks.checks) || []).some(
        (c) => c.status === 'warn',
      );
      out.push(`<div class="dx-row-actions"><input type="text" data-note="${x.id}" aria-label="Who the export is for, and why" placeholder="Who it is for, and why" size="28">
        ${warned ? `<label class="dx-muted"><input type="checkbox" data-ack="${x.id}"> I have read the warnings</label>` : ''}
        <button class="dx-btn" data-signoff="${x.id}">Sign off</button></div>`);
    }
    if (cfg.isManager && ['ready', 'blocked', 'approved'].includes(x.status))
      out.push(
        `<button class="dx-btn danger" data-reject="${x.id}">Reject</button>`,
      );
    if (x.status === 'ready' && !x.can_sign_off)
      out.push(
        '<span class="dx-muted">Waiting for another manager to sign off</span>',
      );
    if (x.signoff_note)
      out.push(
        `<div class="dx-muted">${esc(x.signed_off_by || '')}: ${esc(x.signoff_note)}</div>`,
      );
    if (x.expires_at && x.status === 'approved')
      out.push(
        `<div class="dx-muted">Deleted ${esc(new Date(x.expires_at).toLocaleDateString())}</div>`,
      );
    return out.join(' ');
  }

  let exports = null;
  let exportsSeq = 0;
  async function loadExports(unasked) {
    const seq = ++exportsSeq;
    lookAgain('exports', null);
    try {
      const res = await call(cfg.exportsUrl);
      if (seq !== exportsSeq) return;
      const before = exports;
      exports = res.exports;
      if (!unasked || JSON.stringify(exports) !== JSON.stringify(before))
        redraw('dx-export-rows', exportRows, unasked);
      showError('dx-exports-error', 'load', null);
    } catch (e) {
      if (seq !== exportsSeq) return;
      showError('dx-exports-error', 'load', e);
    }
    if ((exports || []).some((x) => ['queued', 'building'].includes(x.status)))
      lookAgain('exports', loadExports);
  }

  function exportRows() {
    return exports.length
      ? exports
          .map(
            (x) => `<tr>
        <td>${x.id}</td><td>${esc(x.requested_by || '')}<div class="dx-muted">${esc(new Date(x.created_at).toLocaleString())}</div></td>
        <td class="dx-muted">${esc(x.date_from || 'start')} → ${esc(x.date_to || 'latest')}</td>
        <td>${x.rows || ''}${x.source_rows ? `<div class="dx-muted">of ${x.source_rows} visits · ${x.fields} columns</div>` : ''}</td>
        <td>${esc(x.status_label)}</td><td>${notesOf(x)}${checksList(x)}</td><td>${actions(x)}</td></tr>`,
          )
          .join('')
      : '<tr><td colspan="7" class="dx-muted">No exports yet.</td></tr>';
  }

  // A list that could not be read is read again.
  const again = (where, load) =>
    $(where).addEventListener('click', (ev) => {
      if ('again' in ev.target.dataset) load();
    });
  again('dx-fields-error', () => loadDictionary());
  again('dx-exports-error', () => loadExports());

  $('dx-request').addEventListener('click', async () => {
    await doing('dx-exports-error', async () => {
      await call(cfg.exportsUrl, {
        date_from: $('dx-from').value || null,
        date_to: $('dx-to').value || null,
      });
      await loadExports();
    });
  });
  $('dx-export-rows').addEventListener('click', async (ev) => {
    const t = ev.target;
    if (t.dataset.signoff) {
      const id = t.dataset.signoff;
      const note = document.querySelector(`[data-note="${id}"]`).value;
      const ack = document.querySelector(`[data-ack="${id}"]`);
      await doing('dx-exports-error', async () => {
        await call(`${cfg.exportBase}${id}/sign-off/`, {
          note,
          acknowledge_warnings: ack ? ack.checked : false,
        });
        await loadExports();
      });
    } else if (t.dataset.reject) {
      const note = window.prompt('Why is this export rejected?');
      if (note === null) return;
      await doing('dx-exports-error', async () => {
        await call(`${cfg.exportBase}${t.dataset.reject}/reject/`, { note });
        await loadExports();
      });
    }
  });

  loadDictionary();
  loadExports();
})();
