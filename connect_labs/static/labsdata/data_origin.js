// Where the Data page's numbers come from: what was loaded from Connect, what the workflow's
// pipelines stored and when, which of the two the indicators were read from, and the one change to
// a pipeline that would make more of them fast. Joined to the page by data.js.
window.LabsDataParts = window.LabsDataParts || {};
window.LabsDataParts.origin = function (page) {
  'use strict';
  const { clock, plural } = window.LabsDataFormat;
  const { $, cfg, describe, el, post, selectionBody } = page;

  // Where the data comes from: what was loaded from Connect, each pipeline the workflow
  // stores and when it was built, and which of the two the indicators are read from.
  // `note` says how a change the person just made here went.
  function renderOrigin(data, note = '') {
    const card = $('ex-origin-card');
    const pipes = Object.entries(data.relations || {}).filter(
      ([, rel]) => rel.pipeline && rel.rows_by_opportunity,
    );
    card.hidden = !pipes.length;
    if (!pipes.length) return;
    const opps = data.opportunities || [];
    const loaded = opps.filter((o) => o.cached_at);
    const line = (name, state, code) =>
      el(
        'li',
        {},
        el('b', {}, name),
        code ? [' ', el('code', {}, code)] : '',
        el('div', { class: 'meta' }, state),
      );
    const oldest = loaded.map((o) => o.cached_at).sort()[0];
    const visits = opps.reduce((n, o) => n + (o.cached_visits || 0), 0);
    let unbuilt = 0;
    const lines = pipes.map(([name, rel]) => {
      const all = Object.keys(rel.rows_by_opportunity).length;
      const without = (rel.stale_opportunities || []).filter(
        (id) => !opps.some((o) => o.opportunity_id === id && !o.cached_visits),
      ).length;
      unbuilt += without;
      const built = rel.built_at ? `Built ${clock(rel.built_at)}` : '';
      return line(
        rel.pipeline.name || name,
        !without
          ? built || 'Nothing to build yet'
          : without === all
            ? 'Not built'
            : `${built}. Not built for ${without} of ${all} opportunities`,
        name,
      );
    });
    const rows = (data.semantic || {}).stored_rows;
    const titles = Object.fromEntries(
      ((data.semantic || {}).indicators || []).map((m) => [
        m.indicator,
        m.title || m.indicator,
      ]),
    );
    const named = (ids) => ids.map((id) => titles[id] || id).join(', ');
    $('ex-origin').replaceChildren(
      el(
        'ul',
        { class: 'ex-origin-list' },
        line(
          'Connect visits',
          oldest
            ? `${plural(visits, 'visit')}, loaded ${clock(oldest)}`
            : 'Not loaded',
          'visits',
        ),
        lines,
      ),
      unbuilt
        ? el(
            'button',
            {
              type: 'button',
              class: 'ex-btn ghost mt-2',
              onclick: async (e) => {
                const button = e.currentTarget;
                button.disabled = true;
                button.textContent = 'Building…';
                await describe(true);
                // Still here: it failed, and the sources card says why.
                button.disabled = false;
                button.textContent = 'Build now';
              },
            },
            'Build now',
          )
        : '',
      rows ? indicatorSource(rows, named) : '',
      note ? el('div', { class: 'ex-notice', role: 'status' }, note) : '',
      rows && rows.suggestion ? suggestion(rows.suggestion, named) : '',
    );
  }

  // Which indicators are read from the pipelines' stored rows, in one sentence.
  function indicatorSource(rows, named) {
    const n = (rows.stored || []).length;
    const rest = (rows.live || []).length;
    const text = {
      not_built:
        'Indicators are worked out from the visits until the pipelines are built.',
      checking:
        'Checking the pipelines against the visits. Until then, indicators are worked out from the visits.',
      failed: 'Indicators are worked out from the visits.',
      ready: !n
        ? 'Indicators are worked out from the visits.'
        : !rest
          ? `All ${n} indicators are read from these pipelines.`
          : `${n} of ${n + rest} indicators are read from these pipelines. The other ${rest} are worked out from the visits.`,
    }[rows.state];
    return el(
      'div',
      { class: 'mt-2' },
      text || '',
      n && rest
        ? el(
            'details',
            {},
            el('summary', { class: 'ex-link' }, 'See which'),
            el('div', { class: 'mt-1' }, el('b', {}, 'From the pipelines: ')),
            named(rows.stored),
            el('div', { class: 'mt-1' }, el('b', {}, 'From the visits: ')),
            named(rows.live),
          )
        : '',
      differs(rows),
    );
  }

  // Values the pipelines record otherwise than the indicators define them: for whoever owns the
  // pipeline to judge, so it is a closed line and never a warning.
  function differs(rows) {
    const list = rows.differs || [];
    if (!list.length) return '';
    return el(
      'details',
      {},
      el(
        'summary',
        { class: 'ex-link' },
        'Where the pipelines and the indicators differ',
      ),
      el(
        'p',
        { class: 'mt-1' },
        'The pipelines record these values differently from the indicators’ definitions, so indicators that need them are not read from the pipelines:',
      ),
      el(
        'ul',
        { class: 'mt-1' },
        ...list.map((d) =>
          el(
            'li',
            {},
            el('code', {}, d.name),
            ` for ${Number(d.entities).toLocaleString()} of ${Number(d.of).toLocaleString()}`,
          ),
        ),
      ),
    );
  }

  // One change to the workflow's pipeline that would make more indicators fast. Closed until
  // the person opens it, and gone for good, on this browser, once they hide it.
  const HIDDEN = 'labsdata:hidden-suggestions';
  function hiddenSuggestions() {
    try {
      return JSON.parse(window.localStorage.getItem(HIDDEN)) || [];
    } catch (e) {
      return [];
    }
  }
  function suggestion(more, named) {
    const key = `${more.pipeline.id}:${more.add_fields.join(',')}`;
    if (hiddenSuggestions().includes(key)) return '';
    const n = more.indicators.length;
    const fields = plural(more.add_fields.length, 'field');
    const error = el('div', {
      class: 'ex-error mt-2',
      role: 'alert',
      hidden: '',
    });
    const box = el(
      'details',
      { class: 'ex-suggestion' },
      el(
        'summary',
        { class: 'ex-link' },
        `Make ${plural(n, 'more indicator', 'more indicators')} fast`,
      ),
      el(
        'p',
        { class: 'mt-1' },
        `Add ${fields} to `,
        el('b', {}, more.pipeline.name),
        ': ',
        more.add_fields.flatMap((f, i) => [i ? ', ' : '', el('code', {}, f)]),
        more.copy_from ? `, copied from ${more.copy_from.name}` : '',
        '.',
      ),
      el('p', { class: 'meta mt-1' }, `Speeds up: ${named(more.indicators)}.`),
      el(
        'div',
        { class: 'mt-2 flex flex-wrap items-center gap-2' },
        el(
          'button',
          {
            type: 'button',
            class: 'ex-btn ghost',
            onclick: (e) => addFields(more, box, e.currentTarget, error),
          },
          `Add ${fields}`,
        ),
        el(
          'button',
          {
            type: 'button',
            class: 'ex-link',
            onclick: () => {
              try {
                window.localStorage.setItem(
                  HIDDEN,
                  JSON.stringify([...hiddenSuggestions(), key].slice(-50)),
                );
              } catch (e) {
                // Private browsing: hidden until the page is opened again.
              }
              box.remove();
              const card = $('ex-origin-card');
              card.tabIndex = -1;
              card.focus();
            },
          },
          'Hide',
        ),
      ),
      error,
    );
    return box;
  }

  async function addFields(more, box, button, error) {
    const names = more.add_fields.join(', ');
    if (
      !window.confirm(
        `Add ${names} to ${more.pipeline.name}?\n\nEveryone who uses this pipeline gets the new ` +
          `${more.add_fields.length === 1 ? 'field' : 'fields'}, and it is built again for every opportunity.`,
      )
    )
      return;
    button.disabled = true;
    error.hidden = true;
    try {
      await post(cfg.pipelineFieldsUrl, {
        ...selectionBody(),
        pipeline_id: more.pipeline.id,
        fields: more.add_fields,
      });
    } catch (e) {
      error.textContent = e.message || 'The pipeline was not changed.';
      error.hidden = false;
      button.disabled = false;
      return;
    }
    const added = `Added ${names} to ${more.pipeline.name}.`;
    // The build can take minutes: say so where they clicked, at once.
    box.replaceWith(
      el(
        'div',
        { class: 'ex-notice', role: 'status' },
        `${added} Building it now…`,
      ),
    );
    await describe(
      true,
      `${added} The indicators are fast once it is built and checked.`,
    );
  }

  // A result's source, in one line; why, and what would make it faster, are one click away.
  function resultOrigin(data) {
    const from = data.origin;
    if (!from || !(from.read || []).length) return '';
    const when = (r) =>
      r.as_of
        ? `, ${r.kind === 'visits' ? 'loaded' : 'built'} ${clock(r.as_of)}`
        : '';
    const facts = from.indicators;
    const more = facts && facts.suggestion;
    return el(
      'div',
      { class: 'ex-status ex-origin-line' },
      'From ',
      from.read.flatMap((r, i) => [
        i ? '; ' : '',
        el('b', {}, r.name),
        when(r),
      ]),
      facts
        ? el(
            'details',
            {},
            el('summary', { class: 'ex-link' }, 'Details'),
            el('p', { class: 'mt-1' }, facts.why),
            more
              ? el(
                  'p',
                  { class: 'mt-1' },
                  'Adding ',
                  more.add_fields.flatMap((f, i) => [
                    i ? ', ' : '',
                    el('code', {}, f),
                  ]),
                  ` to ${more.pipeline.name} would make this query fast.`,
                )
              : '',
          )
        : '',
    );
  }

  return {
    renderOrigin,
    resultOrigin,
  };
};
