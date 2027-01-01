// What a data space keeps besides its artifacts, on the Data page: its tables, its conversations
// and its saved queries. Joined to the page by data.js.
window.LabsDataParts = window.LabsDataParts || {};
window.LabsDataParts.spaceItems = function (page) {
  'use strict';
  const {
    $,
    changeList,
    el,
    emptyLine,
    getJson,
    loadSpaceItems,
    openQueryTab,
    post,
    space,
    spaceApi,
  } = page;

  // ---- saved dataspace tables: a query's rows the space keeps, read as t_<name> ------------
  // Built on the worker as the person who saved (or rebuilt) it; readable only by a query
  // that holds every opportunity it was built from. The page lists what each one is and
  // whether its sources moved on since; it never shows a table's rows except by running a
  // query over it, as the person.
  let keptTables = [];
  let keptPoll = null;

  function keptLine(t) {
    if (t.status === 'failed')
      return `Build failed: ${t.error || 'see the space'}`;
    if ((t.status === 'queued' || t.status === 'building') && t.expired)
      return 'Expired with its source data · rebuilding…';
    if (t.status === 'queued' || t.status === 'building')
      return t.built_at
        ? `Rebuilding… (${t.row_count} rows kept)`
        : 'Building…';
    if (t.expired)
      return 'Expired with its source data · rebuilt when the space is opened';
    const when = (t.built_at || '').slice(0, 16).replace('T', ' ');
    const until = (t.expires_at || '').slice(11, 16);
    return `${(t.row_count || 0).toLocaleString()} rows · built ${when}${until ? ` · expires ${until}` : ''}`;
  }

  function keptRow(t) {
    const buttons = [
      el(
        'button',
        {
          type: 'button',
          class: 'ex-btn ghost',
          title: 'Build it again from its sources now',
          onclick: () => rebuildKeptTable(t),
        },
        'Rebuild',
      ),
    ];
    if (t.can_change)
      buttons.push(
        el(
          'button',
          {
            class: 'del',
            title: 'Delete this table and its rows',
            onclick: () => deleteKeptTable(t),
          },
          '✕',
        ),
      );
    return el(
      'div',
      { class: 'ex-saved-row', 'data-table-id': t.id },
      el(
        'button',
        {
          class: 'open',
          title: t.sql || '',
          onclick: () =>
            openQueryTab({
              kind: 'query',
              title: t.name,
              sql: `SELECT * FROM ${t.name} LIMIT 500`,
            }),
        },
        t.name,
        el('small', {}, ` · ${keptLine(t)}`),
        t.stale
          ? el(
              'small',
              {
                class: 'ex-warn',
                title: (t.stale_reasons || []).join('\n'),
              },
              ' · stale',
            )
          : '',
      ),
      ...buttons,
    );
  }

  async function loadKeptTables() {
    const box = $('ex-kept-tables');
    if (!space || !box) return;
    clearTimeout(keptPoll);
    try {
      const data = await getJson(spaceApi(space.id, 'tables/'));
      keptTables = data.tables || [];
      box.replaceChildren();
      if (!keptTables.length)
        box.append(
          emptyLine(
            'None yet. Save a query as a dataspace table (Save, then “Save as a dataspace table”) and later queries read it by name.',
          ),
        );
      keptTables.forEach((t) => box.append(keptRow(t)));
      // A build runs on the worker: look again until none is pending.
      if (
        keptTables.some((t) => t.status === 'queued' || t.status === 'building')
      )
        keptPoll = setTimeout(loadKeptTables, 5000);
    } catch (e) {
      box.replaceChildren(emptyLine(e.message || 'Could not load the tables.'));
    }
  }

  async function rebuildKeptTable(t) {
    await changeList(
      'ex-kept-tables',
      loadKeptTables,
      spaceApi(space.id, `tables/${t.id}/rebuild/`),
    );
  }

  async function deleteKeptTable(t) {
    if (
      !window.confirm(
        `Delete the table “${t.name}” and its rows? Queries that read it will stop working.`,
      )
    )
      return;
    await changeList(
      'ex-kept-tables',
      loadKeptTables,
      spaceApi(space.id, `tables/${t.id}/delete/`),
    );
  }

  // ---- saved conversations: pointers to canopy chat sessions -------------------
  // A pointer is canopy's session id, a label the person typed, who saved it and when --
  // never the conversation's words (a private one is sealed to its people; labs is not one
  // of them). The panel reports the conversation it has open as {id, resource, private}
  // (canopy's embedding guide §5e); only one started on THIS space's page may be saved
  // here. Opening one asks canopy to open it in the panel, as the person: canopy's session
  // ACL decides, and someone not in a private one is offered to ask to join.

  let spaceConversations = [];
  // The last `canopy:session` report (SDK >= 0.22.1); older panels are read on demand.
  let panelSession = null;

  function panelHost() {
    return window.canopyHost || null;
  }

  function openPanelSession() {
    const host = panelHost();
    if (!host) return panelSession;
    if (typeof host.session === 'function') return host.session();
    const w = host.widget;
    return w && typeof w.currentSession === 'function'
      ? w.currentSession()
      : panelSession;
  }

  function spaceResource() {
    return space ? `labs-data-space://${space.id}` : '';
  }

  function defaultConversationLabel() {
    const d = new Date();
    return `Conversation, ${d.getDate()} ${d.toLocaleString('en-GB', { month: 'short' })} ${d.getFullYear()}`;
  }

  function renderConversationSave() {
    const btn = $('ex-conversation-save');
    const hint = $('ex-conversation-hint');
    if (!btn || !hint) return;
    const s = openPanelSession();
    let ok = false;
    let text;
    if (!s) text = 'Start or open a conversation in the panel to save it here.';
    else if (s.resource !== spaceResource())
      text =
        'The conversation open in the panel was started on another page. Only one started on this space can be saved here.';
    else if (spaceConversations.some((c) => c.session_id === s.id))
      text = 'The conversation open in the panel is saved here.';
    else {
      ok = true;
      text =
        'Saves a link to the conversation open in the panel, never its words. Whoever opens it sees it only if canopy lets them.';
    }
    btn.disabled = !ok;
    hint.textContent = text;
    const label = $('ex-conversation-label');
    if (label && !label.placeholder)
      label.placeholder = defaultConversationLabel();
  }

  function conversationRow(c) {
    return el(
      'div',
      { class: 'ex-saved-row', 'data-conversation-id': c.id },
      el(
        'button',
        {
          class: 'open',
          title: 'Open in the panel',
          onclick: () => openConversation(c),
        },
        c.label,
        el(
          'small',
          {},
          ` · ${c.saved_by || ''} · ${(c.created_at || '').slice(0, 10)}`,
        ),
      ),
      c.can_delete
        ? el(
            'button',
            {
              class: 'del',
              title:
                'Remove from this space (the conversation itself stays in canopy)',
              onclick: () => deleteConversation(c),
            },
            '✕',
          )
        : '',
    );
  }

  async function loadConversations() {
    const box = $('ex-conversations');
    if (!space || !box) return;
    try {
      const data = await getJson(spaceApi(space.id, 'conversations/'));
      spaceConversations = data.conversations || [];
      box.replaceChildren();
      if (!spaceConversations.length)
        box.append(
          el(
            'p',
            { class: 'text-sm ex-muted' },
            'No conversations saved here yet. Ask the agent in the panel, then save the conversation for your team.',
          ),
        );
      spaceConversations.forEach((c) => box.append(conversationRow(c)));
    } catch (e) {
      box.replaceChildren(
        el(
          'p',
          { class: 'text-sm ex-muted' },
          e.message || 'Could not load conversations.',
        ),
      );
    }
    renderConversationSave();
  }

  function conversationError(message) {
    const box = $('ex-conversation-error');
    if (!box) return;
    box.textContent = message || '';
    box.hidden = !message;
  }

  async function saveConversation() {
    const s = openPanelSession();
    if (!s) return renderConversationSave();
    conversationError('');
    const label = $('ex-conversation-label');
    try {
      // The pointer and the label the person typed; nothing of the conversation.
      await post(spaceApi(space.id, 'conversations/'), {
        session_id: s.id,
        resource: s.resource,
        label: (label && label.value.trim()) || defaultConversationLabel(),
      });
      if (label) label.value = '';
    } catch (e) {
      conversationError(e.message || 'Could not save the conversation.');
    }
    await loadConversations();
  }

  async function deleteConversation(c) {
    if (
      !window.confirm(
        `Remove “${c.label}” from this space? The conversation itself stays in canopy.`,
      )
    )
      return;
    conversationError('');
    try {
      await post(spaceApi(space.id, `conversations/${c.id}/delete/`), {});
    } catch (e) {
      conversationError(e.message || 'Could not remove it.');
    }
    await loadConversations();
  }

  function openConversation(c) {
    conversationError('');
    const host = panelHost();
    const opened =
      host &&
      (typeof host.openSession === 'function'
        ? host.openSession(c.session_id)
        : host.widget && typeof host.widget.openSession === 'function'
          ? (host.widget.openSession(c.session_id), true)
          : false);
    if (!opened)
      conversationError(
        'The agent panel cannot open saved conversations here yet. Reload the page and try again.',
      );
  }

  // A saved query of this space (any version), as {name, version, sql, display, max_rows}.
  function findSpaceItem(id) {
    for (const q of page.spaceItems) {
      const v = (q.versions || []).find((x) => x.id === id);
      if (v) return { ...v, name: q.name };
      if (q.id === id) return q;
    }
    return null;
  }

  // In a tab, run over the space.
  function openSpaceItem(id) {
    const q = findSpaceItem(Number(id));
    if (!q) return Promise.resolve({ ok: false, error: 'not_found' });
    return openQueryTab({
      kind: 'saved',
      title: q.version > 1 ? `${q.name} (v${q.version})` : q.name,
      sql: q.sql,
      display: q.display || null,
      max_rows: q.max_rows,
    });
  }

  async function deleteSpaceItem(q) {
    if (
      !window.confirm(
        `Delete “${q.name}” from this space, every version? Everyone who can open the space loses it.`,
      )
    )
      return;
    await changeList(
      'ex-space-items',
      loadSpaceItems,
      spaceApi(space.id, `items/${q.id}/delete/`),
    );
  }

  return {
    deleteSpaceItem,
    findSpaceItem,
    loadConversations,
    loadKeptTables,
    openSpaceItem,
    get panelSession() {
      return panelSession;
    },
    set panelSession(value) {
      panelSession = value;
    },
    renderConversationSave,
    saveConversation,
  };
};
