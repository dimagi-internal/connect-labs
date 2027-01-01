// The Data page's Save dialog, for a query, a table or an artifact. Joined to the page by data.js.
window.LabsDataParts = window.LabsDataParts || {};
window.LabsDataParts.save = function (page) {
  'use strict';
  const {
    $,
    cfg,
    displayFor,
    el,
    hasSelection,
    inSpace,
    loadSaved,
    loadSpaceItems,
    post,
    selected,
    selectionBody,
    space,
    spaceApi,
    state,
  } = page;

  // ---- the Save dialog -------------------------------------------------------
  // Fills from the editor, a tab's query, or the agent (page_proposeSave). Nothing is
  // saved until the person clicks Save: the page's own POST, as them, behind CSRF.
  let pendingSave = null;

  // The space whose sources are the current selection, if one exists (a card's Save
  // lands on the Data page with the card's selection).
  function matchingSpace() {
    if (space) return space;
    const opps = new Set(selected());
    if (!opps.size) return null;
    const same = (a, b) =>
      a.length === b.size && a.every((x) => b.has(Number(x)));
    return (
      page.openable.find((s) =>
        state.workflow
          ? s.workflow &&
            ['id', 'opportunity_id', 'program_id'].every(
              (k) =>
                Number(s.workflow[k] || 0) === Number(state.workflow[k] || 0),
            )
          : !s.workflow &&
            same(s.opportunity_ids, opps) &&
            same(s.program_ids, new Set(state.programs)),
      ) || null
    );
  }

  function renderSaveTargets() {
    const select = $('ex-save-target');
    if (!select) return;
    const current = select.value;
    // A query with sources of its own is not offered the spaces: saved in one, it would
    // read that space's sources instead.
    const own = !!(pendingSave && pendingSave.selection);
    select.replaceChildren(
      el('option', { value: '' }, 'My queries (only you)'),
      ...(own ? [] : page.openable).map((s) =>
        el('option', { value: String(s.id) }, `Space: ${s.name}`),
      ),
      // Off a space's page: a space made from this selection, then the query saved in it.
      ...(space
        ? []
        : [
            el(
              'option',
              { value: 'new' },
              own
                ? 'A new space from its sources…'
                : 'A new space from this selection…',
            ),
          ]),
    );
    if (space && !own && !page.openable.some((s) => s.id === space.id))
      select.append(
        el('option', { value: String(space.id) }, `Space: ${space.name}`),
      );
    if (current) select.value = current;
  }

  // Set when the page came from a results card's Save (`?save=1`): the dialog offers a new
  // space when none holds the selection.
  let offerSpace = false;

  function showNewSpaceName() {
    const box = $('ex-save-space');
    if (box) box.hidden = $('ex-save-target').value !== 'new';
  }

  // `selection`: the query's own sources, when they are not the page's; it is saved with them.
  function openSaveDialog({
    name = '',
    sql,
    display: shown = null,
    max_rows,
    selection = null,
  }) {
    pendingSave = {
      sql,
      display: shown,
      max_rows: Number(max_rows) || Number($('ex-max').value) || 500,
      ...(selection ? { selection } : {}),
    };
    renderSaveTargets();
    saveDialogFor('query');
    const target = selection ? null : matchingSpace();
    // A card's "Save to a space" with no space holding its selection: offer to make one.
    $('ex-save-target').value = target
      ? String(target.id)
      : offerSpace && hasSelection()
        ? 'new'
        : '';
    showNewSpaceName();
    $('ex-save-name').value = name;
    if ($('ex-save-space-name')) $('ex-save-space-name').value = '';
    $('ex-save-sql').textContent = sql;
    $('ex-save-error').hidden = true;
    showSaveDialog();
    return target;
  }

  // Focus stays in the dialog while it is open, and goes back where it was after.
  let beforeSave = null;
  function showSaveDialog() {
    if ($('ex-save-dialog').hidden) beforeSave = document.activeElement;
    $('ex-save-dialog').hidden = false;
    $('ex-save-name').focus();
  }

  function closeSaveDialog() {
    $('ex-save-dialog').hidden = true;
    pendingSave = null;
    saveDialogFor('query');
    if (beforeSave && beforeSave.isConnected) beforeSave.focus();
    beforeSave = null;
  }

  function saveDialogKeys(e) {
    if (e.key === 'Escape') cancelSave();
    if (e.key !== 'Tab') return;
    const stops = [
      ...$('ex-save-dialog').querySelectorAll('input, select, button'),
    ].filter((n) => !n.disabled && !n.closest('[hidden]'));
    const [first, last] = [stops[0], stops[stops.length - 1]];
    if (!first || document.activeElement !== (e.shiftKey ? first : last))
      return;
    e.preventDefault();
    (e.shiftKey ? last : first).focus();
  }

  // The dialog's words: a query's (most of the time) or an artifact's.
  const SAVE_QUERY_HINT = $('ex-save-hint')
    ? $('ex-save-hint').textContent
    : '';
  function saveDialogFor(kind) {
    const artifact = kind === 'artifact';
    const table = kind === 'table';
    if ($('ex-save-title'))
      $('ex-save-title').textContent = artifact
        ? 'Save artifact'
        : table
          ? 'Save as a dataspace table'
          : 'Save query';
    if ($('ex-save-hint'))
      $('ex-save-hint').textContent = artifact
        ? 'The artifact is saved, never its rows: opening it runs its queries again, as whoever opens it, and draws it in the sandbox.'
        : table
          ? 'Its rows are saved in this space as a table: later queries here read it by name (SELECT … FROM t_name). Labs builds it as you, rebuilds it when its sources move on, and only people who hold every source can read it. The rows last only as long as the source data they were built from (about an hour, kept going while someone works in the space); opening the space rebuilds an expired one. Names: t_ then lower case, digits and _.'
          : SAVE_QUERY_HINT;
    $('ex-save-target').disabled = artifact || table;
    // "Keep as a table" is offered for a query on a space's page, over the space's sources.
    const opt = $('ex-save-table-opt');
    const own = !!(pendingSave && pendingSave.selection);
    if (opt) opt.hidden = artifact || !space || own;
    if ($('ex-save-as-table')) $('ex-save-as-table').checked = table;
  }

  // The dialog for a saved dataspace table: the space is the only place it can go.
  function openTableSaveDialog({ name = '', sql }) {
    if (!space) return null;
    pendingSave = { kind: 'table', sql };
    renderSaveTargets();
    $('ex-save-target').value = String(space.id);
    saveDialogFor('table');
    $('ex-save-name').value = name;
    $('ex-save-sql').textContent = sql;
    $('ex-save-error').hidden = true;
    showSaveDialog();
    return space;
  }

  // The person ticks "Keep as a table" on a query's dialog, or unticks it.
  function toggleSaveAsTable() {
    if (!pendingSave || pendingSave.kind === 'artifact' || !space) return;
    if ($('ex-save-as-table').checked) {
      pendingSave.kind = 'table';
      $('ex-save-target').value = String(space.id);
      showNewSpaceName();
    } else delete pendingSave.kind;
    saveDialogFor(pendingSave.kind || 'query');
  }

  // The same dialog for an artifact: its code and named queries, kept in THIS space (an
  // artifact belongs to a space). Nothing is saved until the person clicks Save.
  function openArtifactSaveDialog({ name = '', code, queries }) {
    if (!space) return null;
    pendingSave = { kind: 'artifact', code, queries };
    renderSaveTargets();
    $('ex-save-target').value = String(space.id);
    saveDialogFor('artifact');
    $('ex-save-name').value = name;
    // Everything that will be kept: the queries, then the code the frame will run.
    $('ex-save-sql').textContent =
      queries.map((q) => `-- ${q.name}\n${q.sql}`).join('\n\n') +
      `\n\n// code\n${code}`;
    $('ex-save-error').hidden = true;
    showSaveDialog();
    return space;
  }

  // A personal query keeps the selection it ran over: the space's sources when saved
  // from a space's page.
  function personalSelection() {
    if (!inSpace()) return selectionBody();
    if (space.workflow) return { workflow: space.workflow };
    return {
      opportunity_ids: space.opportunity_ids,
      program_ids: [],
    };
  }

  // One save at a time: a second Enter would save twice, and a save that finished after its
  // dialog was closed would close whatever dialog came next.
  let saving = false;
  function setSaving(on) {
    saving = on;
    $('ex-save-confirm').disabled = on;
    $('ex-save-cancel').disabled = on;
  }

  function cancelSave() {
    if (!saving) closeSaveDialog();
  }

  async function confirmSave() {
    if (!pendingSave || saving) return;
    const name = $('ex-save-name').value.trim();
    if (!name) {
      $('ex-save-error').textContent =
        pendingSave.kind === 'artifact'
          ? 'Give the artifact a name.'
          : pendingSave.kind === 'table'
            ? 'Give the table a name: t_ then lower case, digits and _.'
            : 'Give the query a name.';
      $('ex-save-error').hidden = false;
      return;
    }
    setSaving(true);
    try {
      await sendSave(name);
    } finally {
      setSaving(false);
      // The button pressed was off while it saved, which drops the focus on it.
      const dialog = $('ex-save-dialog');
      if (!dialog.hidden && !dialog.contains(document.activeElement))
        $('ex-save-confirm').focus();
    }
  }

  async function sendSave(name) {
    const target = $('ex-save-target').value;
    if (pendingSave.kind === 'table') {
      try {
        await post(spaceApi(space.id, 'tables/'), {
          name,
          sql: pendingSave.sql,
        });
        closeSaveDialog();
        page.loadKeptTables();
      } catch (e) {
        $('ex-save-error').textContent =
          e.message || 'Could not save the table.';
        $('ex-save-error').hidden = false;
      }
      return;
    }
    if (pendingSave.kind === 'artifact') {
      try {
        const { code, queries } = pendingSave;
        await post(spaceApi(space.id, 'artifacts/'), { name, code, queries });
        closeSaveDialog();
        page.loadSpaceArtifacts();
      } catch (e) {
        $('ex-save-error').textContent =
          e.message || 'Could not save the artifact.';
        $('ex-save-error').hidden = false;
      }
      return;
    }
    try {
      const { selection: own, ...query } = pendingSave;
      const body = { name, ...query };
      if (target === 'new') {
        // The person's own two writes: the space from this selection, then the query in it.
        const spaceName = (
          ($('ex-save-space-name') && $('ex-save-space-name').value) ||
          ''
        ).trim();
        if (!spaceName) throw { message: 'Name the new space.' };
        const made = await post(cfg.spacesUrl, {
          name: spaceName,
          ...(own || selectionBody()),
        });
        // The space exists now: a retry saves into it, never makes a second one.
        page.openable.push({ id: made.space.id, name: spaceName });
        renderSaveTargets();
        $('ex-save-target').value = String(made.space.id);
        showNewSpaceName();
        await post(spaceApi(made.space.id, 'items/'), body);
        closeSaveDialog();
        page.goToSpace(made.space.id);
        return;
      }
      const out = target
        ? await post(spaceApi(target, 'items/'), body)
        : await post(cfg.savedUrl, {
            ...body,
            ...(own || personalSelection()),
          });
      closeSaveDialog();
      $('ex-save').classList.remove('ready');
      $('ex-save').textContent =
        out.saved.version > 1 ? `Saved (v${out.saved.version})` : 'Saved';
      setTimeout(() => ($('ex-save').textContent = 'Save query'), 2500);
      if (target && space && Number(target) === space.id) loadSpaceItems();
      else loadSaved();
    } catch (e) {
      $('ex-save-error').textContent = e.message || 'Could not save the query.';
      $('ex-save-error').hidden = false;
    }
  }

  function save() {
    if (!hasSelection()) {
      $('ex-result').replaceChildren(
        el(
          'div',
          { class: 'ex-error' },
          'Choose a program, an opportunity or a workflow to save the query over.',
        ),
      );
      return;
    }
    openSaveDialog({
      sql: $('ex-sql').value,
      display: displayFor($('ex-sql').value),
      max_rows: Number($('ex-max').value) || 500,
    });
  }

  return {
    cancelSave,
    confirmSave,
    get offerSpace() {
      return offerSpace;
    },
    set offerSpace(value) {
      offerSpace = value;
    },
    openArtifactSaveDialog,
    openSaveDialog,
    openTableSaveDialog,
    renderSaveTargets,
    save,
    saveDialogKeys,
    get saving() {
      return saving;
    },
    showNewSpaceName,
    toggleSaveAsTable,
  };
};
