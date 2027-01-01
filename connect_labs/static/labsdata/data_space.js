// The data space itself on the Data page: switching, making and archiving one, its sources, who can
// open it and who manages it. Joined to the page by data.js.
window.LabsDataParts = window.LabsDataParts || {};
window.LabsDataParts.space = function (page) {
  'use strict';
  const {
    $,
    cfg,
    describe,
    el,
    getJson,
    hasSelection,
    idUrl,
    isManager,
    options,
    post,
    programById,
    renderChips,
    seedFromSpace,
    selectionBody,
    show,
    space,
    spaceApi,
    state,
  } = page;

  // ---- spaces: the switcher, a new space, Update sources, archive -------------

  async function loadSpaces() {
    const select = $('ex-space-switch');
    if (!select || !cfg.spacesUrl) return;
    try {
      const data = await getJson(cfg.spacesUrl);
      page.openable = (data.groups || []).flatMap((g) =>
        g.spaces.map((s) => ({ ...s, group: g.label })),
      );
      select.replaceChildren(
        el(
          'option',
          { value: '' },
          space
            ? 'Leave this space (an unsaved one from my selection)'
            : 'Not saved — save this selection as a space',
        ),
        ...(data.groups || []).map((g) =>
          el(
            'optgroup',
            { label: g.label },
            ...g.spaces.map((s) =>
              el('option', { value: String(s.id) }, s.name),
            ),
          ),
        ),
      );
      select.value = space ? String(space.id) : '';
      page.renderSaveTargets();
    } catch (e) {
      page.openable = [];
    }
  }

  function goToSpace(id) {
    window.location.assign(id ? idUrl(cfg.spacePageUrl, id) : cfg.indexUrl);
  }

  async function newSpace() {
    if (!hasSelection()) {
      window.alert('Choose programs, opportunities or a workflow first.');
      return;
    }
    const name = window.prompt(
      'Name the space. Everyone who holds every one of these sources will see it and what is saved in it:',
      '',
    );
    if (!name || !name.trim()) return;
    try {
      const out = await post(cfg.spacesUrl, {
        name: name.trim(),
        ...selectionBody(),
      });
      goToSpace(out.space.id);
    } catch (e) {
      window.alert(e.message || 'Could not make the space.');
    }
  }

  function startEditingSources() {
    closeMore();
    state.editingSources = true;
    seedFromSpace();
    page.described = null;
    renderChips();
    describe(false);
    // Chosen from the menu at the top of the rail: the editing happens in Sources.
    const card = $('ex-sources-card');
    if (card && typeof card.scrollIntoView === 'function')
      card.scrollIntoView({ block: 'nearest' });
  }

  function cancelEditingSources() {
    state.editingSources = false;
    seedFromSpace();
    page.described = null;
    renderChips();
    describe(false);
  }

  // The one dangerous write: the person's own click, after this warning, in their
  // own session. No page action reaches it.
  async function saveSources() {
    if (!hasSelection()) {
      window.alert('A space needs at least one source.');
      return;
    }
    const ok = window.confirm(
      'Change this space’s sources?\n\n' +
        'Anyone who does not hold every new source loses the whole space and everything saved in it. ' +
        'Labs cannot tell you who that is. Its saved queries will run over the new sources.',
    );
    if (!ok) return;
    try {
      await post(spaceApi(space.id, 'sources/'), {
        confirm: true,
        ...selectionBody(),
      });
      window.location.reload();
    } catch (e) {
      window.alert(e.message || 'Could not change the sources.');
    }
  }

  // The manager's "More" menu closes once a choice is made from it.
  function closeMore() {
    const more = $('ex-space-more');
    if (more) more.open = false;
  }

  async function archiveSpace() {
    closeMore();
    if (
      !window.confirm(
        `Archive “${space.name}”? It disappears for everyone who can open it.`,
      )
    )
      return;
    try {
      await post(spaceApi(space.id, 'archive/'), {});
      goToSpace(null);
    } catch (e) {
      window.alert(e.message || 'Could not archive the space.');
    }
  }

  // ---- who can open the space, and its managers ------------------------------
  // Managers' own clicks, in their own session (CSRF), audited server-side. No page action
  // reaches any of these (tests/test_spaces_gate.py): an agent can never change who can
  // open a space or who manages it.
  const AUDIENCE_TEXT = {
    holders: 'Anyone with access to the sources',
    private: 'Only managers',
  };

  function accessError(e) {
    const box = $('ex-access-error');
    if (!box) return;
    box.hidden = !e;
    box.textContent = e ? e.message || 'That did not work.' : '';
  }

  function renderAccess() {
    if (!space || !$('ex-access-card')) return;
    const manager = isManager();
    show('ex-space-archive', manager);
    show('ex-audience', manager);
    show('ex-audience-text', !manager);
    $('ex-audience').value = space.audience;
    $('ex-audience-text').textContent =
      AUDIENCE_TEXT[space.audience] || space.audience;
    if ($('ex-timeout')) {
      show('ex-timeout', manager);
      show('ex-timeout-text', !manager);
      const chosen = space.statement_timeout_custom
        ? String(space.statement_timeout_s)
        : '';
      // The API takes any whole second from 20 to the cap; show a stored value the
      // list does not offer (e.g. 45) instead of falling back to the first option.
      if (
        chosen &&
        ![...$('ex-timeout').options].some((o) => o.value === chosen)
      ) {
        const extra = document.createElement('option');
        extra.value = chosen;
        extra.textContent = `${chosen} seconds`;
        $('ex-timeout').append(extra);
      }
      $('ex-timeout').value = chosen;
      $('ex-timeout-text').textContent =
        `${space.statement_timeout_s || 20} seconds` +
        (space.statement_timeout_custom ? '' : ' (default)');
    }
    const box = $('ex-managers');
    box.replaceChildren(
      ...(space.managers || []).map((m) =>
        el(
          'div',
          { class: 'flex items-center justify-between gap-2' },
          el('span', {}, m.username),
          // The last manager cannot be removed (spaces.LastManager): don't offer it.
          manager && (space.managers || []).length > 1
            ? el(
                'button',
                {
                  class: 'ex-btn ghost',
                  type: 'button',
                  title: 'Stop being a manager of this space',
                  onclick: () => manageRemoveManager(m),
                },
                'Remove',
              )
            : '',
        ),
      ),
    );
    if (!(space.managers || []).length)
      box.append(
        el(
          'span',
          { class: 'ex-muted' },
          'No managers. A labs admin can add one.',
        ),
      );
    show('ex-manager-add', manager);
    show('ex-manager-admin', !manager && !!options.can_admin_assign);
  }

  function manageDone(out) {
    if (out && out.space) Object.assign(space, out.space);
    accessError(null);
    renderAccess();
    renderChips();
  }

  async function manageSetAudience(audience) {
    if (
      audience === 'private' &&
      !window.confirm(
        'Only this space’s managers will be able to open it. Everyone else loses it and everything saved in it.',
      )
    ) {
      renderAccess();
      return;
    }
    try {
      manageDone(await post(spaceApi(space.id, 'audience/'), { audience }));
    } catch (e) {
      accessError(e);
      renderAccess();
    }
  }

  // One change at a time: a second pick while the first is saving would let the
  // replies land out of order and show a limit that is not the stored one.
  let timeoutSaving = false;
  async function manageSetTimeout(value) {
    if (timeoutSaving) return;
    timeoutSaving = true;
    $('ex-timeout').disabled = true;
    try {
      manageDone(
        await post(spaceApi(space.id, 'timeout/'), {
          seconds: value ? Number(value) : null,
        }),
      );
    } catch (e) {
      accessError(e);
      renderAccess();
    } finally {
      timeoutSaving = false;
      $('ex-timeout').disabled = false;
    }
  }

  async function manageAddManager() {
    const person = $('ex-manager-person').value.trim();
    if (!person) return;
    try {
      manageDone(await post(spaceApi(space.id, 'managers/'), { person }));
      $('ex-manager-person').value = '';
    } catch (e) {
      accessError(e);
    }
  }

  async function manageRemoveManager(m) {
    if (!window.confirm(`Stop ${m.username} managing this space?`)) return;
    try {
      manageDone(
        await post(spaceApi(space.id, `managers/${m.id}/remove/`), {}),
      );
    } catch (e) {
      accessError(e);
    }
  }

  async function manageAdminAddManager() {
    const person = $('ex-manager-admin-person').value.trim();
    if (!person) return;
    try {
      await post(spaceApi(space.id, 'admin/managers/'), { person });
      window.location.reload();
    } catch (e) {
      accessError(e);
    }
  }

  // What the space says about itself: a program that has gained opportunities, or a
  // workflow that moved under it.
  function renderSpaceNotice() {
    const box = $('ex-space-notice');
    if (!box || !space) return;
    box.replaceChildren();
    (space.new_in_programs || []).forEach((p) => {
      const prog = programById.get(p.program_id);
      const n = p.opportunity_ids.length;
      box.append(
        el(
          'div',
          { class: 'ex-notice' },
          `${prog ? prog.name : 'Program ' + p.program_id} has ${n} opportunit${n === 1 ? 'y' : 'ies'} you hold that this space does not include. Update sources to add ${n === 1 ? 'it' : 'them'}.`,
        ),
      );
    });
    if (space.changed)
      box.append(el('div', { class: 'ex-warn' }, space.changed.message));
  }

  return {
    archiveSpace,
    cancelEditingSources,
    closeMore,
    goToSpace,
    loadSpaces,
    manageAddManager,
    manageAdminAddManager,
    manageSetAudience,
    manageSetTimeout,
    newSpace,
    renderAccess,
    renderSpaceNotice,
    saveSources,
    startEditingSources,
  };
};
