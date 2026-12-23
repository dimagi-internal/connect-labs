/* The plan page's "Can this be walked?" and "Partner review" panels.
   review.js announces every plan it draws with a `microplans:plan` event ({revision});
   when a panel changes the plan itself it answers with `microplans:revision`, so the
   editor's next save is not refused as out of date. */
(function () {
  'use strict';

  const cfg = window.MP_REVIEW || {};
  const $ = (id) => document.getElementById(id);
  if (!cfg.feasibility_url || !$('walk-body')) return;

  let revision = null;

  function el(tag, props, ...children) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (k === 'on')
        Object.entries(v).forEach(([e, f]) => node.addEventListener(e, f));
      else if (k in node) node[k] = v;
      else node.setAttribute(k, v);
    }
    children.flat().forEach((c) => {
      if (c !== null && c !== undefined && c !== false) node.append(c);
    });
    return node;
  }

  async function call(url, body) {
    const r = await fetch(
      url,
      body && {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRFToken': cfg.csrf_token,
        },
        body: JSON.stringify(body),
      },
    );
    const type = r.headers.get('content-type') || '';
    if (!type.includes('json')) throw new Error('That did not work. Reload.');
    const data = await r.json();
    if (data.status !== 'ok') throw new Error(data.detail || 'That failed.');
    if (body && data.revision !== undefined) {
      revision = data.revision;
      window.dispatchEvent(
        new CustomEvent('microplans:revision', { detail: { revision } }),
      );
    }
    return data;
  }

  // ---- Can this be walked? -----------------------------------------------------

  function source(limit) {
    return el(
      'details',
      { className: 'mt-0.5 text-gray-500' },
      el(
        'summary',
        { className: 'cursor-pointer' },
        limit.set_here
          ? `Limit set for this plan (usually ${limit.default} ${limit.unit})`
          : limit.evidence_label,
      ),
      el('p', { className: 'mt-1 leading-snug' }, limit.basis),
      limit.source &&
        el(
          'p',
          { className: 'mt-0.5 leading-snug' },
          limit.url
            ? el(
                'a',
                {
                  href: limit.url,
                  target: '_blank',
                  rel: 'noopener',
                  className: 'text-brand-cornflower-blue underline',
                },
                limit.source,
              )
            : limit.source,
        ),
    );
  }

  function renderWalk(f) {
    const body = $('walk-body');
    $('walk-section').classList.toggle('hidden', !f.available);
    if (!f.available) return;
    $('walk-days').value = f.limits.campaign_days.value;
    const over = f.checks.filter((c) => !c.ok);
    $('walk-verdict').textContent = over.length
      ? `${over.length} of ${f.checks.length} to look at`
      : 'Nothing over its limit';
    $('walk-verdict').className =
      'text-xs font-semibold px-2 py-0.5 rounded-full ' +
      (over.length
        ? 'bg-amber-100 text-amber-900'
        : 'bg-green-100 text-green-900');
    body.replaceChildren(
      ...f.checks.map((c) =>
        el(
          'div',
          { className: 'border border-gray-200 rounded-lg p-2.5' },
          el(
            'div',
            { className: 'flex items-center justify-between gap-2' },
            el('b', { className: 'text-[13px] text-gray-900' }, c.title),
            el(
              'span',
              {
                className:
                  'text-[11px] font-semibold px-1.5 py-0.5 rounded whitespace-nowrap ' +
                  (c.ok
                    ? 'bg-green-50 text-green-800'
                    : 'bg-amber-100 text-amber-900'),
              },
              c.ok ? 'OK' : c.over_text || 'Over limit',
            ),
          ),
          el('p', { className: 'mt-1 text-gray-700 leading-snug' }, c.sentence),
          c.over.length > 0 &&
            el(
              'p',
              { className: 'mt-1 flex flex-wrap gap-1' },
              c.over
                .slice(0, 12)
                .map((name) =>
                  el(
                    'span',
                    { className: 'bg-gray-100 rounded px-1.5 py-0.5' },
                    name,
                  ),
                ),
              c.over.length > 12 && ` and ${c.over.length - 12} more`,
            ),
          source(f.limits[c.limit]),
        ),
      ),
    );
    const p = f.plan;
    $('walk-density').textContent =
      `${p.visits_per_km2} visits and ${p.buildings_per_km2} buildings per km² of work area; ` +
      `${p.walk_m_per_visit} m walked per visit. We found no published density below which house-to-house ` +
      `work stops making sense. By our own arithmetic from the two daily limits, walking alone fills a day only ` +
      `below about ${p.break_even_visits_per_km2} evenly spread homes per km².`;
  }

  async function loadWalk() {
    try {
      renderWalk((await call(cfg.feasibility_url)).feasibility);
    } catch (e) {
      $('walk-status').textContent = e.message;
    }
  }

  $('walk-days').addEventListener('change', async () => {
    const days = Number($('walk-days').value);
    const status = $('walk-status');
    status.textContent = 'Saving…';
    try {
      const data = await call(cfg.feasibility_url, {
        settings: { campaign_days: days },
        revision,
      });
      renderWalk(data.feasibility);
      status.textContent = 'Saved.';
    } catch (e) {
      status.textContent = e.message;
    }
  });

  // ---- Partner review ------------------------------------------------------------

  const day = (iso) =>
    new Date(iso).toLocaleDateString('en-GB', {
      day: 'numeric',
      month: 'short',
      year: 'numeric',
    });
  const button = (label, click, extra) =>
    el(
      'button',
      {
        type: 'button',
        className: 'text-brand-cornflower-blue underline ' + (extra || ''),
        on: { click },
      },
      label,
    );

  const PLACE = {
    area: (c) => `Work area ${c.target}`,
    worker: (c) => `All of ${c.target}’s area`,
    place: (c) =>
      `Outside the plan, at ${c.lat.toFixed(5)}, ${c.lon.toFixed(5)}`,
  };

  function renderReview(r) {
    $('partner-state').textContent = r.plan_status_label;
    const last = r.decisions[0];
    const answer = $('partner-answer');
    answer.replaceChildren();
    if (last) {
      const approved = last.decision === 'approve';
      answer.append(
        el(
          'div',
          {
            className:
              'rounded-lg p-2.5 ' +
              (approved
                ? 'bg-green-50 text-green-900'
                : 'bg-amber-50 text-amber-900'),
          },
          el('b', {}, `${last.label} by ${last.name}, ${day(last.at)}`),
          last.note && el('p', { className: 'mt-0.5' }, `“${last.note}”`),
          r.awaiting_planner &&
            el(
              'button',
              {
                type: 'button',
                className: 'button button-sm primary-dark mt-2',
                on: {
                  click: async (e) => {
                    e.target.disabled = true;
                    try {
                      await call(cfg.transition_url, {
                        to: r.awaiting_planner,
                        revision,
                      });
                      window.location.reload();
                    } catch (err) {
                      $('partner-status').textContent = err.message;
                      e.target.disabled = false;
                    }
                  },
                },
              },
              approved
                ? 'Mark the plan approved'
                : 'Move the plan back to draft',
            ),
        ),
      );
    }
    $('partner-count').textContent = `Comments (${r.comments.length})`;
    $('partner-comments').replaceChildren(
      ...(r.comments.length
        ? r.comments
            .slice()
            .reverse()
            .map((c) =>
              el(
                'li',
                { className: 'py-1.5 border-t border-gray-100' },
                el('b', {}, c.reason_label),
                ` · ${PLACE[c.kind](c)}`,
                !c.still_in_plan &&
                  el(
                    'span',
                    { className: 'text-gray-500' },
                    ' (no longer in the plan)',
                  ),
                c.note && el('p', { className: 'text-gray-700' }, c.note),
                el(
                  'p',
                  { className: 'text-gray-500' },
                  `${c.name}, ${day(c.at)}${c.answered ? '' : ' · not sent with an answer yet'}`,
                ),
              ),
            )
        : [el('li', { className: 'text-gray-500' }, 'None yet.')]),
    );
    $('partner-links').replaceChildren(
      ...r.links.map((l) =>
        el(
          'li',
          { className: 'flex flex-wrap items-baseline gap-x-2 py-1' },
          el('b', {}, l.label || `Link ${l.token_hint}…`),
          el(
            'span',
            { className: 'text-gray-500' },
            l.state === 'active'
              ? `works until ${day(l.expires_at)}${l.last_used_at ? `, last used ${day(l.last_used_at)}` : ''}`
              : l.state,
          ),
          l.state === 'active' &&
            button('Stop this link', async (e) => {
              e.target.disabled = true;
              try {
                const data = await call(cfg.partner_review_url, {
                  action: 'revoke',
                  link_id: l.id,
                });
                $('partner-new').classList.add('hidden');
                renderReview(data.review);
              } catch (err) {
                $('partner-status').textContent = err.message;
              }
            }),
        ),
      ),
    );
  }

  $('partner-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const status = $('partner-status');
    status.textContent = '';
    $('partner-issue').disabled = true;
    try {
      const data = await call(cfg.partner_review_url, {
        action: 'issue',
        label: $('partner-label').value,
      });
      $('partner-url').value = data.url;
      $('partner-new').classList.remove('hidden');
      $('partner-url').select();
      $('partner-label').value = '';
      renderReview(data.review);
    } catch (err) {
      status.textContent = err.message;
    } finally {
      $('partner-issue').disabled = false;
    }
  });
  $('partner-copy').addEventListener('click', async () => {
    $('partner-url').select();
    try {
      await navigator.clipboard.writeText($('partner-url').value);
      $('partner-copy').textContent = 'Copied';
    } catch (e) {
      /* the address is selected, ready to copy by hand */
    }
  });

  async function loadReview() {
    try {
      renderReview((await call(cfg.partner_review_url)).review);
    } catch (e) {
      $('partner-status').textContent = e.message;
    }
  }

  let reviewed = false;
  window.addEventListener('microplans:plan', (e) => {
    revision = e.detail.revision;
    const coverage = e.detail.mode === 'coverage';
    $('partner-section').classList.toggle('hidden', !coverage);
    $('walk-section').classList.toggle('hidden', !coverage);
    if (!coverage) return;
    loadWalk();
    if (!reviewed) loadReview();
    reviewed = true;
  });
})();
