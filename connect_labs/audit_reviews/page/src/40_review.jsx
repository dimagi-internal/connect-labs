
  // ── One review ─────────────────────────────────────────────────────────────────────
  function reviewUrl(rv) {
    try { var u = new URL(window.location.href); u.searchParams.set('tab', 'reviews'); u.searchParams.set('review', String(rv.id)); u.hash = ''; return u.toString(); } catch (e) { return ''; }
  }
  function copyLink(rv) {
    var url = reviewUrl(rv);
    function fallback() { setModal({ kind: 'copy', url: url, num: rv.id }); }
    if (!url) return;
    if (!navigator.clipboard) { fallback(); return; }
    navigator.clipboard.writeText(url).then(function () { toast('Link to #' + rv.id + ' copied'); }, fallback);
  }
  // ── Links in comments: a card per link; selecting it copies the link (Labs pages cannot open other sites) ──
  var URL_RE = /https?:\/\/[^\s<>"']+[^\s<>"'.,;:!?)\]]/g;
  function urlsIn(text) { return String(text || '').match(URL_RE) || []; }
  var LINK_KINDS = {
    gdoc: ['Google Doc', 'Doc', '#1a73e8'], gsheet: ['Google Sheet', 'Sheet', '#188038'], gslides: ['Google Slides', 'Slides', '#b06000'],
    gform: ['Google Form', 'Form', '#7248b9'], gdocs: ['Google Docs', 'Docs', '#1a73e8'], gdrive: ['Google Drive file', 'Drive', '#5f6368'],
    confluence: ['Confluence page', 'Wiki', '#1868db'], jira: ['Jira issue', 'Jira', '#0c66e4'], atlassian: ['Atlassian', 'Atl', '#1868db'],
    github: ['GitHub', 'Git', '#24292f'], pdf: ['PDF', 'PDF', '#c5221f'], web: ['Web page', 'Web', '#6b7280'],
  };
  function linkKind(url) {
    var u;
    try { u = new URL(url); } catch (e) { return null; }
    var h = u.hostname.toLowerCase(), p = u.pathname, k = 'web';
    if (h === 'docs.google.com') k = /^\/document\//.test(p) ? 'gdoc' : /^\/spreadsheets\//.test(p) ? 'gsheet' : /^\/presentation\//.test(p) ? 'gslides' : /^\/forms\//.test(p) ? 'gform' : 'gdocs';
    else if (h === 'drive.google.com') k = 'gdrive';
    else if (/\.atlassian\.net$/.test(h)) k = /\/wiki\//.test(p) ? 'confluence' : /\/browse\//.test(p) ? 'jira' : 'atlassian';
    else if (h === 'github.com') k = 'github';
    else if (/\.pdf$/i.test(p)) k = 'pdf';
    var d = LINK_KINDS[k];
    return { key: k, label: d[0], badge: d[1], color: d[2], site: h.replace(/^www\./, '') };
  }
  function copyOutsideLink(url) {
    function fallback() { setModal({ kind: 'copy', url: url }); }
    if (!navigator.clipboard) { fallback(); return; }
    navigator.clipboard.writeText(url).then(function () { toast('Link copied: paste it into a new tab'); }, fallback);
  }
  function linkCard(url, key) {
    var k = linkKind(url);
    if (!k) return <span key={key}>{url}</span>;
    var t = linkTitles[url] || {};
    var title = t.title;
    return (
      <button key={key} type="button" title={'Copy this link: ' + url} aria-label={'Copy link to ' + (title || k.label)}
        onClick={function (ev) { if (ev && ev.stopPropagation) ev.stopPropagation(); copyOutsideLink(url); }}
        className="flex items-center gap-2.5 rounded-lg px-3 py-2 text-left hover:bg-gray-50"
        style={{ border: '1px solid ' + C.line, background: '#fff', width: '100%', maxWidth: 440, margin: '6px 0' }}>
        <span className="flex items-center justify-center rounded text-[10px] font-bold text-white"
          style={{ width: 30, height: 30, flex: 'none', background: k.color }}>{k.badge}</span>
        <span className="min-w-0" style={{ flex: '1 1 auto' }}>
          <span className="block text-[13px] font-medium" style={{ color: C.fg, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            {title || (t.status === 'loading' ? k.label + '…' : k.label)}</span>
          <span className="block text-xs" style={{ color: C.muted, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            {(title ? k.label + ' · ' : '') + k.site}</span>
        </span>
        <span className="text-xs font-medium" style={{ color: C.indigo, flex: 'none' }}>Copy link</span>
      </button>
    );
  }
  // Text with every link turned into a card.
  function richText(text) {
    var s = String(text || ''), out = [], last = 0, m, i = 0;
    URL_RE.lastIndex = 0;
    while ((m = URL_RE.exec(s))) {
      if (m.index > last) out.push(<span key={'t' + i}>{s.slice(last, m.index)}</span>);
      out.push(linkCard(m[0], 'l' + i));
      last = m.index + m[0].length; i++;
    }
    if (last < s.length) out.push(<span key={'t' + i}>{s.slice(last)}</span>);
    return out;
  }
  // ── Formatted comments and notes: the Markdown the editor writes (000_editor.jsx), drawn as elements ──
  var MD_CODE = { background: '#f3f4f6', borderRadius: 4, padding: '1px 4px', fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace', fontSize: '.9em' };
  var MD_BULLETS = ['disc', 'circle', 'square'];
  function mdInline(nodes, key) {
    return nodes.map(function (n, i) {
      var k = key + '.' + i;
      if (n.t === 'text') return <React.Fragment key={k}>{n.v}</React.Fragment>;
      if (n.t === 'b') return <strong key={k} style={{ fontWeight: 600 }}>{mdInline(n.c, k)}</strong>;
      if (n.t === 'i') return <em key={k}>{mdInline(n.c, k)}</em>;
      if (n.t === 's') return <s key={k}>{mdInline(n.c, k)}</s>;
      if (n.t === 'code') return <code key={k} style={MD_CODE}>{n.v}</code>;
      if (n.t === 'link') {
        // Labs pages may not open other sites, so a named link copies its address (as link cards do).
        return <a key={k} href={n.href} title={n.href + ' · select to copy the link'} style={{ color: C.indigo, textDecoration: 'underline' }}
          onClick={function (ev) { ev.preventDefault(); ev.stopPropagation(); copyOutsideLink(n.href); }}>{mdInline(n.c, k)}</a>;
      }
      if (n.t === 'url') return linkCard(n.v, k);
      return null;
    });
  }
  function mdBlocks(blocks, key, depth) {
    return blocks.map(function (bl, i) {
      var k = key + '-' + i;
      if (bl.t === 'p') return <div key={k}>{mdInline(bl.c, k)}</div>;
      if (bl.t === 'blank') return <div key={k} aria-hidden="true" style={{ height: '0.55em' }} />;
      if (bl.t === 'quote') return <blockquote key={k} style={{ borderLeft: '3px solid #d1d5db', margin: '3px 0', padding: '1px 0 1px 10px', color: C.muted }}>{mdBlocks(bl.b, k, depth)}</blockquote>;
      var ordered = bl.t === 'ol';
      var Tag = ordered ? 'ol' : 'ul';
      return (
        <Tag key={k} start={ordered && bl.start > 1 ? bl.start : undefined}
          style={{ listStyleType: ordered ? 'decimal' : MD_BULLETS[depth % 3], paddingLeft: ordered ? '1.6em' : '1.5em', margin: '2px 0' }}>
          {bl.items.map(function (it, j) { return <li key={j} style={{ margin: '1px 0' }}>{mdInline(it.c, k + 'i' + j)}{mdBlocks(it.sub, k + 'i' + j, depth + 1)}</li>; })}
        </Tag>
      );
    });
  }
  function formatted(text) {
    return <div className="flex flex-col" style={{ lineHeight: 1.55, wordBreak: 'break-word', whiteSpace: 'pre-wrap' }}>{mdBlocks(rtBlocks(text), 'm', 0)}</div>;
  }
  function chg(arr) {
    return (arr || []).map(function (c) {
      return <span key={c.m} className="mr-1">{stateChip(c.state || 'na', mTitle(c.m) + ': ' + (CHANGE_LABEL[c.change] || c.change))}</span>;
    });
  }
  function evTag(text, auto) {
    return (
      <span className="mr-1.5 inline-block rounded-full px-2 text-[11px] font-medium"
        style={auto ? { color: C.muted, background: '#f3f4f6', lineHeight: '18px' } : { color: C.indigo, background: 'rgba(56,67,208,.1)', lineHeight: '18px' }}>{text}</span>
    );
  }
  var TL_ICON = 24; // every timeline icon: automatic, action and team member alike
  function isAuto(e) { return !e.team && e.type !== 'status_change'; }
  function eventText(e) {
    var p = e.payload || {};
    var cat = optionsCatalog(W.settings);
    switch (e.type) {
      case 'call_point': return callPointText(e);
      case 'opened':
        return <span>{evTag('Opened by run', true)}{e.ri != null ? runLabel(e.ri) + ' run flagged ' : ''}{chg(p.metrics)}
          {e.actor && e.actor !== 'system' ? <span className="text-xs" style={{ color: C.muted }}> · confirmed by {e.actor}</span> : null}</span>;
      case 'run_update':
        return <span>{evTag('Run update', true)}{e.ri != null ? runLabel(e.ri) : ''}
          {p.cls === 'improved' ? <span style={{ color: C.muted }}> · improved</span> : p.cls === 'stuck' ? <b style={{ color: '#9d174d', fontWeight: 600 }}> · still yellow or red</b>
            : p.cls === 'worsened' ? <b style={{ color: '#991b1b', fontWeight: 600 }}> · got worse</b> : p.cls === 'nochange' ? <span style={{ color: C.muted }}> · too few cases to judge</span> : null}
          {' · '}{chg(p.metrics)}</span>;
      case 'metric_added':
        return <span>{evTag('Metric added', true)}{chg([{ m: p.m, change: p.change, state: p.state }])}</span>;
      case 'close_suggested':
        return <span>{evTag('Close suggested', true)}Every metric under review green for {W.CFG.closeAfter} consecutive runs.</span>;
      case 'absent_from_run':
        return <span>{evTag('Not in run', true)}Missing from the {e.ri != null ? runLabel(e.ri).replace('Week', 'week') + ' ' : ''}run; nothing changed.</span>;
      case 'linked':
        return <span>{evTag('Link', true)}Flagged again after {link('review #' + p.prevId, function () { openReview(p.prevId); })} closed.</span>;
      case 'status_change':
        return <span>{evTag('Status')}<b style={{ fontWeight: 600 }}>{statusLabel(p.to)}</b>{p.reason ? ' — ' + p.reason : ''}</span>;
      case 'comment':
        return <span>{evTag('Comment')}{formatted(p.text)}</span>;
      case 'pin':
      case 'unpin': {
        var rvp = W.reviews.filter(function (r) { return r.id === openRv; })[0];
        var tg = rvp && rvp.events.filter(function (x) { return x.id === p.target; })[0];
        var what = !tg ? 'an item' : tg.type === 'action' ? 'the action “' + actLabel((tg.payload || {}).action) + '”'
          : 'the comment “' + String((tg.payload || {}).text || '').slice(0, 80) + (String((tg.payload || {}).text || '').length > 80 ? '…' : '') + '”';
        return <span>{evTag(e.type === 'pin' ? 'Pinned' : 'Unpinned')}{e.type === 'pin' ? 'Pinned ' : 'Unpinned '}{what}</span>;
      }
      case 'escalated_in': {
        var fi = p.fields || {};
        return (
          <span>{evTag('Escalation')}Escalated here from {LEVEL_LABEL[p.from_type] || ''} <b style={{ fontWeight: 600 }}>{p.from_name}</b>
            {p.from_review ? <span> ({link('review #' + p.from_review, function () { openReview(p.from_review); })})</span> : null}
            {fi.escalated_to ? ' · to ' + fi.escalated_to : ''}{fi.date ? ' · ' + fi.date : ''}
            {(p.metrics || []).length ? <div className="text-xs" style={{ color: C.muted }}>About: {p.metrics.map(mTitle).join(', ')}</div> : null}
            {fi.doc ? (urlsIn(fi.doc).length ? <div>{richText(fi.doc)}</div> : <span> · {fi.doc}</span>) : null}
            {p.note ? <div className="text-xs">{formatted(p.note)}</div> : null}
            {docList(p.attachments)}
          </span>
        );
      }
      case 'owner':
        return <span>{evTag('Owner')}{p.user_id ? <span><b style={{ fontWeight: 600 }}>{p.name}</b> is now the owner</span> : 'Owner removed: unassigned'}</span>;
      case 'action': {
        var o = p.option && (p.option === 'other' ? null : cat[p.option]);
        var f = p.fields || {};
        var extra = '';
        if (p.option === 'other') extra += ' · ' + (p.other || 'Other');
        else if (o) extra += ' · ' + o.label;
        else if (p.chatbot) extra += ' · ' + (p.chatbot.name || (p.chatbot.kind === 'survey' ? 'Chatbot survey' : 'Chatbot investigation'));
        if (p.option === 'call_llo') extra += ' · call ' + (f.call_done === false ? 'not held' : 'held') + (f.call_date ? ' ' + f.call_date : '');
        if (p.option === 'email_llo') extra += (f.recipient ? ' · to ' + f.recipient : '') + (f.sent ? ' · sent ' + f.sent : '');
        if (p.action === 'formal_warning') extra += ' · at risk of suspension from the program' + (f.recipient ? ' · sent to ' + f.recipient : '') + (f.sent ? ' · ' + f.sent : '');
        if (p.action === 'suspend') extra += ' · suspended from the program';
        var esc = p.action === 'escalate' && p.escalation ? p.escalation : null;
        if (esc && f.escalated_to) extra += ' · to ' + f.escalated_to;
        if (esc && f.date) extra += ' · ' + f.date;
        var rv = W.reviews.filter(function (r) { return r.id === openRv; })[0];
        var subset = (p.metrics || []).length && rv && p.metrics.length < rv.metrics.length;
        return (
          <span>{evTag('Action')}<b style={{ fontWeight: 600 }}>{actLabel(p.action)}</b>
            {esc ? <span> to {LEVEL_LABEL[esc.to_type] || ''} <b style={{ fontWeight: 600 }}>{esc.to_name}</b>{esc.review ? <span> ({link('review #' + esc.review, function () { openReview(esc.review); })})</span> : null}</span> : null}{extra}
            {p.call && p.call.id ? <span> · {link('call #' + p.call.number + (p.call.llo_name ? ' with ' + p.call.llo_name : ''), function () { openCallPage(p.call.id); })}</span> : null}
            {o && o.task ? <span className="text-xs" style={{ color: C.muted }}> (recorded; the linked task comes in a later version)</span> : null}
            {f.doc ? (urlsIn(f.doc).length ? <div>{richText(f.doc)}</div> : <span> · {f.doc}</span>) : null}
            {p.note ? <div className="text-xs">{formatted(p.note)}</div> : null}
            {docList(p.attachments)}
            {subset ? <div className="text-xs" style={{ color: C.muted }}>About: {p.metrics.map(mTitle).join(', ')}</div> : null}
            {p.chatbot ? chatLine(p.chatbot) : null}
            {(Array.isArray(p.audit) ? p.audit : []).filter(function (x) { return x && x.setup; }).map(function (x, i) {
              return (
                <div key={i} className="text-xs" style={{ color: C.muted }}>
                  Image audit from “{x.setup_name || 'setup #' + x.setup}”:{' '}
                  {x.dry_run ? 'test mode, nothing created'
                    : x.error || (x.status && x.status !== 'ok' && x.status !== 'completed') ? <span style={{ color: '#991b1b' }}>not created ({x.error || x.status})</span>
                    : (x.sessions || []).length ? (x.sessions || []).map(function (ss, j) {
                      return <span key={ss.id}>{j ? ' · ' : ''}<a href={'/audit/' + ss.id + '/bulk/'} target="_blank" rel="noopener" className="hover:underline" style={{ color: C.indigo }}>Open audit{x.sessions.length > 1 ? ' ' + (j + 1) : ''} ↗</a>{ss.visits != null ? ' (' + ss.visits + ' visits)' : ''}</span>;
                    }) : 'no matching visits, so no audit was created'}
                </div>
              );
            })}
          </span>
        );
      }
    }
    return <span>{e.type}</span>;
  }

  // Documents attached to an action: each a button that downloads it.
  function docList(atts) {
    var list = Array.isArray(atts) ? atts.filter(function (a) { return a && a.id; }) : [];
    if (!list.length) return null;
    return (
      <div className="mt-1 flex flex-wrap gap-1.5">
        {list.map(function (a) {
          return (
            <button key={a.id} type="button" title={'Download ' + a.name} onClick={function () { downloadDoc(a); }}
              className="inline-flex items-center gap-1.5 rounded-md px-2 py-0.5 text-xs hover:underline" style={{ border: '1px solid ' + C.line, color: C.indigo, background: '#fff' }}>
              <svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z" /><path d="M14 3v5h5" /></svg>
              {a.name}{a.size ? <span style={{ color: C.muted }}> · {docSize(a.size)}</span> : null}
            </button>
          );
        })}
      </div>
    );
  }

  // What a chatbot task did, under its action on the timeline.
  function chatLine(c) {
    var bs = Array.isArray(c.batches) ? c.batches : [];
    var sent = bs.reduce(function (n, b) { return n + (b.sent || 0); }, 0), failed = bs.reduce(function (n, b) { return n + (b.failed || 0); }, 0);
    var err = bs.map(function (b) { return b.error; }).filter(Boolean)[0];
    var tasks = Array.isArray(c.tasks) ? c.tasks.filter(function (t) { return t && t.task_id; }) : [];
    return (
      <div className="text-xs" style={{ color: C.muted }}>
        {c.botName ? 'Bot “' + c.botName + '”: ' : ''}
        {c.test ? 'test mode, one conversation sent to the person recording it' + (sent ? '' : ' (not started)')
          : c.kind === 'survey' ? 'survey sent to ' + sent + ' of ' + (c.recipients || sent) + ' FLW' + ((c.recipients || sent) === 1 ? '' : 's')
          : sent ? 'conversation started' : 'not started'}
        {failed ? <span style={{ color: '#991b1b' }}> · {failed} not started{err ? ' (' + err + ')' : ''}</span> : null}
        {c.cancelledFrom ? <span> · batch {c.cancelledFrom} onwards cancelled</span> : null}
        {tasks.map(function (t, j) {
          return <span key={t.task_id}>{' · '}<a href={'/tasks/' + t.task_id + '/edit/'} target="_blank" rel="noopener" className="hover:underline" style={{ color: C.indigo }}>Open task{tasks.length > 1 ? ' ' + (j + 1) : ''} ↗</a></span>;
        })}
        {(c.questions || []).length ? <div>Questions: {c.questions.map(function (q, i) { return (i + 1) + '. ' + q; }).join('  ')}</div> : null}
      </div>
    );
  }

  function reviewPage() {
    var rv = W.reviews.filter(function (r) { return r.id === openRv; })[0];
    if (!rv) return <div className="p-7 text-center" style={Object.assign({}, CARD, { color: C.hint })}>Review #{openRv} not found. {link('Back to reviews', function () { setOpenRv(null); })}</div>;
    var e = entOf(rv.ent);
    var prev = rv.prevId && W.reviews.filter(function (r) { return r.id === rv.prevId; })[0];
    var closed = rv.status !== 'open';
    var endRi = closed && rv.closedRi != null ? rv.closedRi : W.latestRi;
    var acts = actionsOf(rv);
    var lastA = acts[acts.length - 1];
    var s0 = worstAt(rv, rv.openedRi), s1 = worstAt(rv, endRi);
    var att = attention(rv);
    var openedEv = rv.events.filter(function (x) { return x.type === 'opened'; })[0];
    var why = (openedEv && openedEv.payload && openedEv.payload.metrics) || [];
    var canAct = !closed && levelOn(rv.type);
    var wo = weeksOpen(rv);

    // Week by week: the worst metric under review each week, and the actions taken.
    var weeks = [];
    for (var ri = rv.openedRi; ri <= endRi; ri++) weeks.push(ri);
    var strip = weeks.map(function (wri) {
      var st = worstAt(rv, wri);
      var wActs = acts.filter(function (x) { return riAt(x.t) === wri; });
      var label = wri === rv.openedRi ? 'Opened' : (closed && wri === endRi) ? 'Closed' : '';
      return (
        <li key={wri} className="flex flex-col items-center gap-1" style={{ minWidth: 52 }}>
          <span className="text-[11px]" style={{ color: C.muted }}>{runEnd(wri)}</span>
          <span className="block w-full rounded" style={{ height: 10, background: (FILL[st] || FILL.na).bg }} title={'Worst metric under review: ' + (STATE_LABEL[st] || st)} />
          <span className="flex gap-0.5" style={{ minHeight: 18 }}>
            {wActs.map(function (x, i) { return <span key={i}>{actDot(x.payload.action, fmtDate(x.t) + ' · ' + actLabel(x.payload.action))}</span>; })}
          </span>
          <span className="text-[10px] font-semibold uppercase" style={{ color: C.deep, minHeight: 13 }}>{label}</span>
        </li>
      );
    });

    // Metrics by run: main metrics strong, their details pale, as many weeks as fit.
    var details = Object.keys(W.CFG.metrics).filter(function (id) {
      var m = W.CFG.metrics[id];
      return m.role === 'detail' && rv.metrics.indexOf(m.parent) >= 0 && (m.levels || []).indexOf(rv.type) >= 0;
    });
    var rows = [];
    rv.metrics.forEach(function (m) {
      rows.push([m, false]);
      details.filter(function (d) { return W.CFG.metrics[d].parent === m; }).forEach(function (d) { rows.push([d, true]); });
    });
    var joinedRi = {};
    rv.events.forEach(function (x) {
      if (x.type === 'opened') ((x.payload && x.payload.metrics) || []).forEach(function (c) { if (joinedRi[c.m] == null) joinedRi[c.m] = x.ri; });
      if (x.type === 'metric_added' && joinedRi[x.payload.m] == null) joinedRi[x.payload.m] = x.ri;
    });
    var LABEL_W = 250, LAST_W = 170, COL_W = 58;
    var fit = gridWidth ? Math.max(3, Math.floor((gridWidth - LABEL_W - LAST_W) / COL_W)) : 8;
    var firstCol = Math.max(0, W.latestRi - fit + 1);
    var cols = [];
    for (var c = firstCol; c <= W.latestRi; c++) cols.push(c);
    function actsFor(m, cri) {
      return acts.filter(function (x) { var ms = (x.payload && x.payload.metrics) || []; return riAt(x.t) === cri && (!ms.length || ms.indexOf(m) >= 0); });
    }

    // Timeline
    var evs = rv.events.concat(callEventsFor(rv)).map(function (x, i) { return { x: x, i: i }; })
      .sort(function (p, q) { return ((q.x.t || 0) - (p.x.t || 0)) || (q.i - p.i); })
      .map(function (p) { return p.x; })
      .filter(function (x) { return tlFilter === 'all' || (tlFilter === 'auto') === isAuto(x); });
    function initials(n) { return String(n || '?').split(/\s+/).map(function (w) { return w[0]; }).join('').slice(0, 2).toUpperCase(); }
    var pinnedEvs = (rv.pinned || []).map(function (id) { return rv.events.filter(function (x) { return x.id === id; })[0]; }).filter(Boolean);
    function pinBtn(x) {
      if (!x.team || !x.id || (x.type !== 'comment' && x.type !== 'action')) return null;
      var on = (rv.pinned || []).indexOf(x.id) >= 0;
      return (
        <button type="button" aria-pressed={on} disabled={busy} title={on ? 'Unpin' : 'Pin to the top of the timeline'}
          aria-label={on ? 'Unpin' : 'Pin'} className="rounded-md p-1 hover:bg-gray-100" style={{ color: on ? C.indigo : C.hint, flex: 'none' }}
          onClick={function () { save([['events/', { review_key: rv.key, id: newId(), type: on ? 'unpin' : 'pin', payload: { target: x.id } }]], on ? 'Unpinned' : 'Pinned'); }}>
          <svg viewBox="0 0 24 24" width="16" height="16" fill={on ? 'currentColor' : 'none'} stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <path d="M12 17v5M9 4h6l-1 6 3 3v2H7v-2l3-3-1-6z" />
          </svg>
        </button>
      );
    }
    function setOwner(v) {
      var uid = v ? Number(v) : null;
      save([['events/', { review_key: rv.key, id: newId(), type: 'owner', payload: { user_id: uid } }]], uid ? 'Owner set' : 'Owner removed');
    }
    var ownerOpts = W.owners.slice();
    if (rv.owner && !ownerOpts.some(function (o) { return o.id === rv.owner.user_id; })) ownerOpts.push({ id: rv.owner.user_id, name: rv.owner.name });
    function sendComment() {
      if (!comment.trim() || busy) return;
      var text = comment.trim();
      setComment('');
      save([['events/', { review_key: rv.key, id: newId(), type: 'comment', payload: { text: text } }]], 'Comment saved');
    }

    return (
      <div className="flex flex-col gap-4">
        <div className="text-[13px]" style={{ color: C.muted }}>{link('Reviews', function () { setOpenRv(null); })} / {LEVEL_LABEL[rv.type]}</div>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2.5">
            {pill(LEVEL_LABEL[rv.type], 'level')}
            <h1 style={H1}>{rv.name}</h1>
            <button type="button" title="Copy a link to this review" onClick={function () { copyLink(rv); }}
              className="inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-sm hover:bg-indigo-50" style={{ color: C.indigo }}>
              #{rv.id}
              <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1" />
              </svg>
            </button>
            {statusPill(rv.status)}
            {W.ownersOn ? (
              // The owner, in the heading: chosen right here while the review is open.
              <span title={rv.owner ? 'Accountable for keeping this review updated and seeing it closed' : 'No one is accountable for this review yet'}
                className="inline-flex items-center gap-1.5 rounded-full pl-2.5 pr-1 text-xs font-medium whitespace-nowrap"
                style={rv.owner
                  ? { color: C.deep, background: 'rgba(56,67,208,.1)', boxShadow: 'inset 0 0 0 1px #c7cbf5', lineHeight: '24px' }
                  : { color: C.muted, background: '#f3f4f6', boxShadow: 'inset 0 0 0 1px ' + C.line, lineHeight: '24px' }}>
                <svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <circle cx="12" cy="8" r="4" /><path d="M4 21c0-4 4-6 8-6s8 2 8 6" />
                </svg>
                <span id={'owner-' + rv.id}>Owner:</span>
                {closed ? <b style={{ fontWeight: 600, paddingRight: 6 }}>{rv.owner ? rv.owner.name + (W.me && rv.owner.user_id === W.me.id ? ' (me)' : '') : 'Unassigned'}</b> : (
                  <select aria-labelledby={'owner-' + rv.id} value={rv.owner ? String(rv.owner.user_id) : ''} disabled={busy}
                    onChange={function (ev) { setOwner(ev.target.value); }}
                    style={{ border: 'none', background: 'transparent', color: 'inherit', font: 'inherit', fontWeight: 600, padding: '0 2px', cursor: 'pointer', maxWidth: 220 }}>
                    <option value="">Unassigned</option>
                    {W.me && ownerOpts.some(function (o) { return o.id === W.me.id; }) ? <option value={String(W.me.id)}>{W.me.name} (me)</option> : null}
                    {ownerOpts.filter(function (o) { return !W.me || o.id !== W.me.id; }).map(function (o) { return <option key={o.id} value={String(o.id)}>{o.name}</option>; })}
                  </select>
                )}
              </span>
            ) : null}
          </div>
          {closed ? null : (
            <div className="flex items-center gap-2">
              {btn(<span className="inline-flex items-center gap-1.5">{callIcon()} Add to call notes</span>, function () {
                startCallAdd(rv, { kind: 'review', run_id: W.runs[W.latestRi].run_id }, reviewSummary(rv));
              }, { title: 'Add this whole review to an LLO call: every metric under review, in one point', disabled: busy })}
              {canAct ? btn('Record action', function () { setModal({ kind: 'action', action: (W.CFG.levelActions[rv.type] || [])[0], metrics: rv.metrics.slice() }); }, { primary: true }) : null}
              {btn('Close review', function () { var imp = improvementCheck(rv); setModal({ kind: 'close', to: imp.ok ? 'closed_improved' : 'closed_other', reason: '' }); })}
            </div>
          )}
        </div>

        <div className="flex flex-col gap-3.5 px-6 py-4" style={Object.assign({}, CARD, { borderLeft: '4px solid ' + (closed ? '#d1d5db' : C.indigo) })}>
          <div className="grid gap-x-5 gap-y-3" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))' }}>
            <div className="flex flex-col gap-0.5"><span className="text-xs font-medium" style={{ color: C.muted }}>Actions taken</span>
              <span style={{ color: C.deep, fontSize: 18, fontWeight: 500 }}>{acts.length}</span>
              <span className="text-xs" style={{ color: C.muted }}>{lastA ? 'Last: ' + actLabel(lastA.payload.action) + ' · ' + fmtDate(lastA.t) : 'None yet'}</span></div>
            <div className="flex flex-col gap-0.5"><span className="text-xs font-medium" style={{ color: C.muted }}>{closed ? 'Opened → closed' : 'Opened → now'}</span>
              <span>{stateChip(s0)} → {stateChip(s1)}</span>
              <span className="text-xs" style={{ color: C.muted }}>{wo} week{wo === 1 ? '' : 's'} {closed ? 'open' : 'so far'}</span></div>
          </div>
          <div>
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs" style={{ color: C.muted }}>
              <span className="font-medium" style={{ color: C.fg }}>Week by week</span>
              <span>Bar: worst metric under review that week. Actions taken:</span>
              {ACTIONS.map(function (a) { return <span key={a.key} className="inline-flex items-center gap-1">{actDot(a.key)} {a.label}</span>; })}
            </div>
            <ol className="mt-2 flex gap-1 overflow-x-auto pb-1">{strip}</ol>
          </div>
          {att ? (
            <div className="rounded-lg px-3 py-2 text-[13px]" style={att.key === 'close' ? { background: '#dcfce7', color: '#166534' } : { background: '#fef9c3', color: '#713f12' }}>
              <b>{att.key === 'close' ? 'Ready to close' : 'Needs attention'}:</b> {att.text}
            </div>
          ) : null}
        </div>

        {panel(
          <dl className="grid gap-x-4 gap-y-2 text-[13.5px]" style={{ gridTemplateColumns: 'max-content 1fr' }}>
            <dt style={{ color: C.muted }}>Opened</dt>
            <dd style={{ margin: 0, color: C.fg }}>
              {fmtDT(rv.openedAt)} · from the {kcLink(rv.openedRi, runLabel(rv.openedRi).replace('Week', 'week') + ' run')}
              {rv.openedBy && rv.openedBy !== 'system' ? ' · confirmed by ' + rv.openedBy : ''}
            </dd>
            <dt style={{ color: C.muted }}>Why</dt>
            <dd style={{ margin: 0 }} className="flex flex-wrap gap-1.5">
              {why.length ? why.map(function (x) {
                return <span key={x.m}>{stateChip(x.state, (STATE_LABEL[x.state] || x.state) + ' on ' + mTitle(x.m) + (x.change ? ' (' + (CHANGE_LABEL[x.change] || x.change).toLowerCase() + ')' : ''))}</span>;
              }) : <span style={{ color: C.muted }}>Opened by a decision recorded before these rules.</span>}
            </dd>
            {rv.type === 'flw' && e.opps ? <dt style={{ color: C.muted }}>Opportunities</dt> : null}
            {rv.type === 'flw' && e.opps ? <dd style={{ margin: 0, color: C.fg }}>{e.opps.map(function (o) { return <div key={o}>{oppName(o)}</div>; })}
              {e.opps.length > 1 ? <span className="text-xs" style={{ color: C.muted }}>Figures are pooled across these opportunities.</span> : null}</dd> : null}
            <dt style={{ color: C.muted }}>Metrics under review</dt>
            <dd style={{ margin: 0 }} className="flex flex-wrap gap-1.5">
              {rv.metrics.map(function (m) { var s = lastState(rv.ent, m); return <span key={m} className="inline-flex items-center gap-1">{stateChip(s, null, STATE_LABEL[s] + ' in the latest run')} {M(m)}</span>; })}
            </dd>
            {closed ? <dt style={{ color: C.muted }}>Closed</dt> : null}
            {closed ? <dd style={{ margin: 0, color: C.fg }}>{fmtDT(rv.closedAt)} · {statusLabel(rv.status)}</dd> : null}
            {prev ? <dt style={{ color: C.muted }}>Earlier review</dt> : null}
            {prev ? <dd style={{ margin: 0 }}>{link('#' + prev.id, function () { openReview(prev.id); })} {statusPill(prev.status)}{' '}
              <span className="text-xs" style={{ color: C.muted }}>— the same {LEVEL_LABEL[rv.type]} was flagged before</span></dd> : null}
          </dl>
        )}

        {panel(
          <div>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 style={H2}>Metrics under review</h2>
              <span className="text-xs">{kcLink(W.latestRi, 'See the latest run (' + runLabel(W.latestRi).replace('Week', 'week') + ') in KC Pulse')}</span>
            </div>
            <div className="mt-1.5 flex flex-wrap gap-x-3 gap-y-1 text-xs" style={{ color: C.muted }}>
              {['green', 'yellow', 'red', 'data_gap', 'too_few'].map(function (s) {
                return <span key={s} className="inline-flex items-center gap-1"><i className="inline-block rounded-sm" style={{ width: 10, height: 10, background: FILL[s].bg }} />{STATE_LABEL[s]}</span>;
              })}
              <span className="inline-flex items-center gap-1"><i className="inline-block rounded-sm" style={{ width: 10, height: 10, boxShadow: 'inset 0 0 0 2px ' + C.deep }} />Metric joined the review</span>
              <span className="inline-flex items-center gap-1"><i className="inline-block rounded-full" style={{ width: 10, height: 10, background: C.indigo }} />Action taken that week</span>
              {firstCol < W.goLiveIdx ? <span>* history before go-live</span> : null}
              {firstCol > 0 ? <span>{firstCol} earlier week{firstCol === 1 ? '' : 's'} not shown</span> : null}
            </div>
            <div ref={setGridEl} className="mt-2.5 w-full">
              <table className="text-sm" style={{ borderCollapse: 'separate', borderSpacing: '3px 3px' }}>
                <thead>
                  <tr className="text-xs" style={{ color: C.muted }}>
                    <th className="text-left font-medium" style={{ width: LABEL_W }}>Metric</th>
                    {cols.map(function (cri) {
                      var r = W.runs[cri];
                      return (
                        <th key={cri} className="text-center font-medium" title={String(r.period_start || '').slice(0, 10) + ' – ' + String(r.period_end).slice(0, 10)}
                          style={{ width: COL_W - 6, color: cri === rv.openedRi ? C.deep : undefined }}>
                          {runEnd(cri)}{cri < W.goLiveIdx ? '*' : ''}
                          {cri === rv.openedRi ? <div className="text-[10px] font-semibold uppercase">Opened</div> : null}
                          {closed && cri === endRi ? <div className="text-[10px] font-semibold uppercase">Closed</div> : null}
                        </th>
                      );
                    })}
                    <th className="pl-2 text-left font-medium" style={{ width: LAST_W }}>Latest change</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map(function (row) {
                    var m = row[0], isDetail = row[1];
                    var hs = hist(rv.ent, m);
                    var last = hs[hs.length - 1];
                    var figure = !!(W.CFG.metrics[m] || {}).figureOnly;
                    return (
                      <tr key={m}>
                        <td className={isDetail ? 'pl-4 text-xs' : 'pt-2'} style={{ color: isDetail ? C.muted : C.fg }}>
                          {isDetail ? <span className="mr-1" style={{ color: C.hint }}>↳</span> : null}
                          {isDetail ? M(m) : <span>{M(m, { bold: true })} <span className="ml-1 rounded-full px-1.5 text-[10.5px] font-semibold" style={{ color: C.indigo, background: 'rgba(56,67,208,.1)' }}>Under review</span></span>}
                          {metricCallBtn(rv, m)}
                        </td>
                        {cols.map(function (cri) {
                          var h = hs.filter(function (x) { return x.ri === cri; })[0];
                          var st = h ? h.state : 'na';
                          var as = isDetail ? [] : actsFor(m, cri);
                          var joined = !isDetail && joinedRi[m] === cri;
                          var tip = h ? (STATE_LABEL[st] || st) + (h.value != null ? ' · ' + fmtVal(m, h.value) : '') + ' · n=' + h.n +
                            (h.pooled > 1 ? ' · pooled over ' + h.pooled + ' opportunities' : '') + ' · ' + (CHANGE_LABEL[h.change] || h.change) +
                            (joined ? ' · joined this review' : '') +
                            as.map(function (a) { return '\n• ' + actLabel(a.payload.action) + (a.payload.option && optionsCatalog(W.settings)[a.payload.option] ? ' — ' + optionsCatalog(W.settings)[a.payload.option].label : '') + ' (' + fmtDate(a.t) + ')'; }).join('') +
                            (STATE_HELP[st] ? '\n' + STATE_HELP[st] : '') : 'Not in this run';
                          var text = !h ? '·' : figure && h.value != null ? fmtVal(m, h.value) : st === 'too_few' ? 'n<' + ((W.D.metrics[m] || {}).min_den || 10) : st === 'na' ? '–' : fmtVal(m, h.value);
                          if (figure && h) {
                            var how = { counts: 'pooled over ', sum: 'added up over ' }[(W.CFG.metrics[m] || {}).pool] || 'cannot be combined over ';
                            tip = (h.value != null ? fmtVal(m, h.value) : 'No figure') + ' · n=' + h.n + (h.pooled > 1 ? ' · ' + how + h.pooled + ' opportunities' : '') + ' · no colour thresholds';
                          }
                          var col = (isDetail ? PALE : FILL)[st] || FILL.na;
                          return (
                            <td key={cri} className="p-0">
                              <div title={tip} className={'relative flex items-center justify-center rounded ' + (isDetail ? 'text-[10.5px]' : 'text-xs font-semibold')}
                                style={{ height: isDetail ? 20 : 30, background: col.bg, color: col.fg, opacity: cri < W.goLiveIdx ? 0.5 : 1,
                                  boxShadow: joined ? '0 0 0 2px #fff, 0 0 0 4px ' + C.deep : undefined }}>
                                {text}
                                {as.length ? (
                                  <i className="absolute flex items-center justify-center rounded-full not-italic text-white"
                                    style={{ top: -5, right: -5, minWidth: 12, height: 12, fontSize: 9, background: C.indigo, border: '1.5px solid #fff' }}>{as.length > 1 ? as.length : ''}</i>
                                ) : null}
                              </div>
                            </td>
                          );
                        })}
                        <td className="pl-2 text-xs">
                          {last ? (isDetail ? <span style={{ color: C.hint }}>{figure ? 'figure only' : CHANGE_LABEL[last.change] || last.change}</span>
                            : <span>{stateChip(last.state, CHANGE_LABEL[last.change] || last.change)}
                              {['stayed_yellow', 'stayed_red', 'stayed_data_gap'].indexOf(last.change) >= 0 ? <span style={{ color: '#9d174d', fontWeight: 500 }}> {badStreak(rv.ent, m)} runs</span> : null}</span>) : null}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            <p className="mt-2 text-xs" style={{ color: C.muted }}>
              {rv.type === 'flw' ? 'FLW figures are pooled across the worker’s opportunities from the underlying counts, then graded with the run’s thresholds. ' : ''}
              Bold rows with strong colours are the metrics under review. Indented rows with pale colours are supporting detail to help explain them.
              Select a metric name for its definition. Hover a cell for value, n, change type and the actions taken that week.
            </p>
            {stateKey()}
          </div>
        )}

        {panel(
          <div>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 style={H2}>Timeline</h2>
              {seg([['all', 'Everything'], ['team', 'Team'], ['auto', 'Automatic']], tlFilter, setTlFilter, 'Show')}
            </div>
            {pinnedEvs.length ? (
              <div className="mt-3 rounded-lg px-3 py-2" style={{ background: '#f7f7ff', border: '1px solid #e0e3fb' }}>
                <div className="text-[11px] font-semibold uppercase" style={{ color: C.deep, letterSpacing: '.04em' }}>Pinned · {pinnedEvs.length}</div>
                <ul>
                  {pinnedEvs.map(function (x) {
                    return (
                      <li key={x.id} className="flex items-start gap-2.5 py-2" style={{ borderTop: '1px solid #e8eaf8' }}>
                        <div className="min-w-0" style={{ flex: '1 1 auto' }}>
                          <div className="text-xs" style={{ color: C.hint }}>{fmtDT(x.t)} · {x.actor || 'Staff'}</div>
                          <div className="text-sm" style={{ color: C.text }}>{eventText(x)}</div>
                        </div>
                        {callBtn(rv, x)}
                        {pinBtn(x)}
                      </li>
                    );
                  })}
                </ul>
              </div>
            ) : null}
            <div className="mt-3 mb-1.5">
              <RichTextEditor rteId="rv-comment" value={comment} onChange={setComment} onSubmit={sendComment} disabled={busy}
                placeholder="Add a comment for the team…" ariaLabel="Comment" minHeight={56}
                footer={[
                  <span key="h" className="text-[11.5px]" style={{ color: C.hint }}>{RT_MOD}Enter to save · Markdown works too</span>,
                  <span key="s">{btn('Save comment', sendComment, { primary: true, disabled: !comment.trim() || busy })}</span>,
                ]} />
            </div>
            {urlsIn(comment).length ? <div className="mb-1.5">{urlsIn(comment).slice(0, 5).map(function (u, i) { return linkCard(u, 'c' + i); })}</div> : null}
            <ul>
              {evs.map(function (x, i) {
                var auto = isAuto(x);
                return (
                  <li key={i} className="grid gap-3.5 py-2.5" style={{ gridTemplateColumns: '34px minmax(0, 1fr) auto', borderBottom: '1px solid ' + C.lineSoft,
                    background: auto ? undefined : 'linear-gradient(90deg, rgba(56,67,208,.04), transparent 60%)' }}>
                    <div className="flex justify-center pt-0.5">
                      {/* One size for every kind of event, so the column lines up. */}
                      {auto
                        ? <span className="flex items-center justify-center rounded-full text-[13px]" style={{ width: TL_ICON, height: TL_ICON, background: '#f3f4f6', color: C.hint }} title="Automatic">⟳</span>
                        : x.type === 'action' ? actDot(x.payload.action, null, TL_ICON)
                          : <span className="flex items-center justify-center rounded-full text-[10px] font-semibold text-white" style={{ width: TL_ICON, height: TL_ICON, background: C.deep }} title={x.actor}>{initials(x.actor)}</span>}
                    </div>
                    <div className="min-w-0">
                      <div className="text-xs" style={{ color: C.hint }}>{fmtDT(x.t)} · {auto ? 'Automatic' : (x.actor || 'Staff')}</div>
                      <div className={auto ? 'text-[13px]' : 'text-sm'} style={{ color: auto ? C.muted : C.text }}>{eventText(x)}</div>
                      {callBadges(x)}
                    </div>
                    <div className="flex items-start">{callBtn(rv, x)}{pinBtn(x)}</div>
                  </li>
                );
              })}
              {!evs.length ? <li className="p-7 text-center" style={{ color: C.hint }}>Nothing to show for this filter.</li> : null}
            </ul>
          </div>
        )}
      </div>
    );
  }

  // ── Record action / Close review / copy fallback ────────────────────────────────────
  function modalView() {
    if (!modal) return null;
    var rv = W.reviews.filter(function (r) { return r.id === openRv; })[0];
    function upd(k, v) { var n = Object.assign({}, modal); n[k] = v; setModal(n); }
    function close() { setModal(null); }
    if (modal.kind === 'copy') {
      return dialog(modal.num ? 'Copy the link to #' + modal.num : 'Copy the link', (
        <div className="flex flex-col gap-2 text-sm">
          <span style={{ color: C.muted }}>Copying is not available here. Select the link and copy it:</span>
          <input readOnly value={modal.url} className={INPUT} style={{ height: 38 }} onFocus={function (ev) { ev.target.select(); }} />
        </div>
      ), close);
    }
    if (modal.kind === 'callAdd') return callAddDialog();
    if (modal.kind === 'callNew') return callNewDialog();
    if (modal.kind === 'callHeld') return callHeldDialog();
    if (modal.kind === 'callCarry') return callCarryDialog();
    if (modal.kind === 'addOption') return addOptionDialog();
    if (modal.kind === 'chatTask') return chatTaskDialog();
    if (modal.kind === 'dismiss') {
      var needWhy = modal.newOnes > 0;
      return dialog('Not this week' + (modal.n > 1 ? ' (' + modal.n + ')' : ''), (
        <div className="flex flex-col gap-3">
          <p className="m-0 text-sm" style={{ color: C.text }}>
            {modal.n === 1 ? 'This proposal is set aside for this week.' : 'These ' + modal.n + ' proposals are set aside for this week.'}{' '}
            If still flagged next week, they are proposed again. Anyone can undo this from “Set aside this week” at the bottom of Triage.
          </p>
          {field('Why' + (needWhy ? ' (required)' : ' (optional)'), (
            <textarea value={modal.note} rows={3} autoFocus placeholder={needWhy ? 'Why no review should be opened this week' : 'Why'}
              onChange={function (ev) { upd('note', ev.target.value); }} className={INPUT + ' py-2'} />
          ))}
          {needWhy ? <span className="text-xs" style={{ color: C.muted }}>Required because {modal.newOnes === 1 ? 'a proposed new review is' : modal.newOnes + ' proposed new reviews are'} among them. The same reason is saved on each.</span> : null}
        </div>
      ), close, [
        <span key="c">{btn('Cancel', close)}</span>,
        <span key="s">{btn('Set aside', function () {
          var why = String(modal.note || '').trim();
          if (needWhy && !why) { toast('Say why these are not being opened this week', true); return; }
          setModal(null);
          confirmTriage('dismiss', why);
        }, { primary: true, disabled: busy })}</span>,
      ]);
    }
    if (modal.kind === 'undoDismiss') {
      return dialog('Undo “Not this week”', (
        <div className="flex flex-col gap-3">
          <p className="m-0 text-sm" style={{ color: C.text }}>
            <b style={{ fontWeight: 600 }}>{modal.name}</b> goes back into Triage, ticked, so the review can be opened (or the close confirmed) after all.
          </p>
          {modal.reason ? <p className="m-0 text-xs" style={{ color: C.muted }}>Set aside because: “{modal.reason}”</p> : null}
          {field('Why it is being put back (optional)', (
            <textarea value={modal.note} rows={2} onChange={function (ev) { upd('note', ev.target.value); }} className={INPUT + ' py-2'} />
          ))}
        </div>
      ), close, [
        <span key="c">{btn('Cancel', close)}</span>,
        <span key="s">{btn('Put back in Triage', function () {
          var ent = modal.entity, why = String(modal.note || '').trim();
          setModal(null);
          save([['decisions/', { run_id: Number(W.runs[W.latestRi].run_id), decisions: [{ kind: 'undo_dismiss', entity: ent, note: why }] }]], 'Put back in Triage')
            .then(function (j) { if (j) { var n = Object.assign({}, unpicked); delete n[ent]; setUnpicked(n); } });
        }, { primary: true, disabled: busy })}</span>,
      ]);
    }
    if (!rv) return null;
    if (modal.kind === 'close') {
      var imp = improvementCheck(rv);
      return dialog('Close review #' + rv.id, (
        <div className="flex flex-col gap-3.5">
          {field('Closing status', (
            <select value={modal.to} onChange={function (ev) { upd('to', ev.target.value); }} className={INPUT} style={{ height: 38 }}>
              {STATUSES.filter(function (s) { return s.closed; }).map(function (s) {
                var off = s.key === 'closed_improved' && !imp.ok;
                return <option key={s.key} value={s.key} disabled={off}>{s.label}{off ? ' — not available yet' : ''}</option>;
              })}
            </select>
          ))}
          {note(imp.ok
            ? <span>The data shows an improvement: every metric under review has been green for {W.CFG.closeAfter} consecutive runs.</span>
            : <span><b>Closed – improved</b> needs every metric under review to be green for {W.CFG.closeAfter} consecutive runs. Not yet: {imp.missing.join('; ')}.</span>, imp.ok ? null : 'warn')}
          {modal.to === 'closed_suspended' ? note(<span>Closes the review as suspended. To record the suspension itself, use Record action → Suspend.</span>) : null}
          {field('Reason' + (modal.to === 'closed_other' ? ' (required)' : ''), (
            <textarea value={modal.reason} rows={3} onChange={function (ev) { upd('reason', ev.target.value); }} className={INPUT + ' py-2'} />
          ))}
        </div>
      ), close, [
        <span key="c">{btn('Cancel', close)}</span>,
        <span key="s">{btn('Save', function () {
          if (modal.to === 'closed_other' && !String(modal.reason || '').trim()) { toast('Closed – other needs a reason', true); return; }
          var to = modal.to, reason = modal.reason;
          setModal(null);
          save([['decisions/', { run_id: Number(W.runs[W.latestRi].run_id), decisions: [{ kind: 'close', entity: rv.ent, status: to, note: reason || '' }] }]], 'Review #' + rv.id + ' closed')
            .then(function (j) { if (j) setOpenRv(null); });
        }, { primary: true, disabled: busy })}</span>,
      ]);
    }
    // Record an action
    var allowed = ACTIONS.filter(function (a) { return (W.CFG.levelActions[rv.type] || []).indexOf(a.key) >= 0 && (a.key !== 'escalate' || parentOf(rv)); });
    var a = allowed.filter(function (x) { return x.key === modal.action; })[0] || allowed[0];
    if (!a) return null;
    var wide = !!ENTITY_WIDE[a.key];
    var chosen = rv.metrics.length > 1 ? (modal.metrics || []) : rv.metrics;
    var cat = optionsCatalog(W.settings);
    var steps = stepsOf(a.key, W.settings).filter(function (k) { return cat[k] && cat[k].levels.indexOf(rv.type) >= 0; }).map(function (k) {
      var ok = (chosen.length ? chosen : rv.metrics).some(function (m) { return metricOptions(m, W.settings).indexOf(k) >= 0; }) &&
        (k !== 'image_audit' || auditActionOn());
      return { k: k, s: cat[k], ok: ok };
    });
    if (a.key === 'investigate') chatTasks().filter(function (t) { return (t.levels || []).indexOf(rv.type) >= 0; }).forEach(function (t) {
      steps.push({ k: 'chat:' + t.id, s: { label: t.name, task: true, chat: t }, ok: chatActionOn(), why: 'the chatbot action is not switched on for this workflow' });
    });
    if (a.steps.length || steps.length) steps.push({ k: 'other', s: OTHER, ok: true });
    var step = modal.step && steps.filter(function (x) { return x.k === modal.step && x.ok; })[0];
    var s = step ? step.s : null;
    function submit() {
      var metrics = wide ? [] : chosen.slice();
      if (!wide && !metrics.length) { toast('Tick at least one metric', true); return; }
      if (steps.length && !step) { toast('Choose a step', true); return; }
      var payload = { action: a.key, option: step ? step.k : null, metrics: metrics, note: modal.note || '' };
      var fields = {};
      if (step && step.k === 'call_llo') { fields.call_done = modal.call_done !== 'no'; fields.call_date = modal.call_date || ''; }
      if (step && step.k === 'email_llo') { fields.recipient = modal.recipient || ''; fields.sent = modal.sent || ''; }
      if (a.key === 'formal_warning') { fields.recipient = modal.recipient || ''; fields.sent = modal.sent || ''; fields.doc = modal.doc || ''; }
      if (a.key === 'escalate') { fields.date = modal.esc_date || ''; fields.escalated_to = modal.esc_to || ''; fields.doc = modal.doc || ''; }
      if (Object.keys(fields).length) payload.fields = fields;
      if (step && step.k === 'other') payload.other = modal.other || 'Other';
      var calls = [['events/', { review_key: rv.key, id: newId(), type: 'action', payload: payload }]];
      if (step && step.k === 'image_audit') {
        // One audit per saved setup among the ticked metrics, each through Labs' own confirm dialog. Cancelling
        // any records nothing. In test mode the dialog shows what would be made and nothing is created.
        var bySetup = {};
        metrics.forEach(function (m) { var sid = metricSetupId(m, W.settings); if (sid) (bySetup[sid] = bySetup[sid] || []).push(m); });
        var ent = entOf(rv.ent);
        var opps = (ent.opps || []).map(Number).filter(Boolean);
        var uname = ent.username || String(rv.ent).replace(/^flw:/, '');
        var wkey = (opps[0] || WORKER_OPP) + '::' + uname;
        var test = W.source.mode === 'test';
        setModal(null);
        Object.keys(bySetup).reduce(function (p, sid) {
          return p.then(function (done) {
            if (done === null) return null;
            var names = bySetup[sid].map(mTitle).join(', ');
            return Promise.resolve(actions.runAction(AUDIT_ACTION_KEY, {
              workers: [{ key: wkey, opportunities: opps.length ? opps : undefined, title: 'KC review #' + rv.id + ' · ' + rv.name + ' · ' + names }],
              setup: Number(sid), dry_run: test,
            })).then(function (ex) {
              if (!ex) return null;
              var r = (ex.results || {})[wkey] || {};
              return done.concat([{ setup: Number(sid), setup_name: (setupById(Number(sid)) || {}).name || r.setup_name || '', metrics: bySetup[sid],
                execution: ex.id, status: r.status || ex.status, dry_run: !!r.dry_run, sessions: r.sessions || [], error: r.error || ex.error || '' }]);
            });
          });
        }, Promise.resolve([])).then(function (audits) {
          if (!audits) { toast('Cancelled: nothing was recorded'); return; }
          payload.audit = audits;
          save(calls, test ? 'Recorded (test mode: no audit created)' : 'AI image audit recorded');
        }).catch(function (e) { toast('The audit could not be started: ' + String((e && e.message) || e), true); });
        return;
      }
      if (s && s.chat) { sendChat(s.chat, payload, calls, metrics); return; }
      var docs = a.key === 'escalate' ? (modal.files || []) : [];
      if (docs.length) {
        // Upload the documents first; the action is saved only once every one is stored.
        setModal(null);
        setBusy(true);
        docs.reduce(function (prom, file) {
          return prom.then(function (done) { return uploadDoc(file).then(function (att) { return done.concat([att.id]); }); });
        }, Promise.resolve([])).then(function (ids) {
          setBusy(false);
          payload.attachments = ids;
          save(calls, a.label + ' recorded with ' + ids.length + ' document' + (ids.length === 1 ? '' : 's'));
        }).catch(function (e) {
          setBusy(false);
          toast('The document could not be uploaded, so nothing was recorded: ' + String((e && e.message) || e), true);
          setModal(modal);
        });
        return;
      }
      if (a.key === 'suspend') calls.push(['decisions/', { run_id: Number(W.runs[W.latestRi].run_id), decisions: [{ kind: 'close', entity: rv.ent, status: 'closed_suspended', note: modal.note || '' }] }]);
      setModal(null);
      save(calls, a.label + ' recorded').then(function (j) { if (j && a.key === 'suspend') setOpenRv(null); });
    }
    // A chatbot task: one conversation per FLW through the workflow's start_ocs_outreach action, each batch of
    // up to 200 through Labs' confirm dialog. In test mode the dialog offers only "Send to me": one conversation,
    // on behalf of the first FLW. Cancelling the first batch records nothing; what was sent is always recorded.
    function sendChat(t, payload, calls, metrics) {
      var test = W.source.mode === 'test';
      var survey = t.kind === 'survey';
      var qs = survey && t.askQuestions !== false ? questionList(modal.questions) : [];
      if (survey && t.askQuestions !== false && !qs.length) { toast('Type the survey questions', true); return; }
      var ents = survey ? surveyRecipients(rv) : [rv.ent];
      if (!ents.length) { toast('No FLWs in the latest run to send this to', true); return; }
      if (test) ents = ents.slice(0, 1);
      var title = 'KC review #' + rv.id + ' · ' + rv.name + ' · ' + t.name;
      var items = ents.map(function (k) {
        var it = { key: flwKey(k), title: title };
        if (survey) it.prompt = surveyBriefing(rv, k, metrics, qs.join('\n'), modal.note || '');
        else { it.prompt = investigationBriefing(rv, metrics, modal.note || ''); it.indicators = metrics.slice(0, 50); }
        return it;
      });
      var batches = [];
      for (var i = 0; i < items.length; i += CHAT_BATCH) batches.push(items.slice(i, i + CHAT_BATCH));
      setModal(null);
      batches.reduce(function (prom, workers, bi) {
        return prom.then(function (done) {
          if (done.stopped) return done;
          return Promise.resolve(actions.runAction(CHAT_ACTION_KEY, { workers: workers, bot: t.bot, title: title, priority: 'medium' },
            test ? { qaOnly: true } : undefined)).then(function (ex) {
            if (!ex) return Object.assign({}, done, { stopped: bi + 1 });
            var res = ex.results || {};
            var ok = workers.filter(function (w) { return (res[w.key] || {}).status === 'ok'; });
            var row = { execution: ex.id, status: ex.status, sent: ok.length, failed: workers.length - ok.length };
            var firstErr = workers.map(function (w) { return (res[w.key] || {}).error; }).filter(Boolean)[0] || ex.error;
            if (firstErr) row.error = String(firstErr).slice(0, 300);
            var tasks = survey ? [] : ok.map(function (w) { return { task_id: res[w.key].task_id, session_id: res[w.key].session_id || null }; });
            return Object.assign({}, done, { batches: done.batches.concat([row]), tasks: done.tasks.concat(tasks) });
          });
        });
      }, Promise.resolve({ batches: [], tasks: [], stopped: 0 })).then(function (done) {
        if (!done.batches.length) { toast('Cancelled: nothing was sent or recorded'); return; }
        payload.chatbot = { task: t.id, name: t.name, kind: t.kind, bot: t.bot, botName: t.botName || '', test: test,
          recipients: items.length, batches: done.batches, tasks: done.tasks };
        if (qs.length) payload.chatbot.questions = qs;
        if (done.stopped) payload.chatbot.cancelledFrom = done.stopped;
        var sent = done.batches.reduce(function (n, b) { return n + b.sent; }, 0);
        save(calls, test ? 'Recorded (test mode: sent to you only)' : survey ? 'Survey sent to ' + sent + ' FLW' + (sent === 1 ? '' : 's') : 'Chatbot investigation started');
      }).catch(function (e) { toast('The chatbot could not be started: ' + String((e && e.message) || e), true); });
    }
    var chatT = s && s.chat;
    var chatRecips = chatT && chatT.kind === 'survey' ? surveyRecipients(rv) : null;
    return dialog('Record an action · #' + rv.id + ' ' + rv.name, (
      <div className="flex flex-col gap-3.5">
        {field('Action', (
          <select value={a.key} onChange={function (ev) { setModal(Object.assign({}, modal, { action: ev.target.value, step: null })); }} className={INPUT} style={{ height: 38 }}>
            {allowed.map(function (x) { return <option key={x.key} value={x.key}>{x.label}</option>; })}
          </select>
        ))}
        {rv.metrics.length > 1 && !wide ? (
          <fieldset className="flex flex-col gap-1.5 rounded-lg px-3 pt-2 pb-2.5" style={{ border: '1px solid ' + C.line }}>
            <legend className="px-1 text-xs font-medium" style={{ color: C.muted }}>About which metrics?</legend>
            {rv.metrics.map(function (m) {
              var on = chosen.indexOf(m) >= 0;
              return (
                <label key={m} className="flex items-center gap-2 text-[13.5px]">
                  <input type="checkbox" checked={on} onChange={function () {
                    var ms = chosen.filter(function (x) { return x !== m; }); if (!on) ms.push(m); upd('metrics', ms);
                  }} /> {mTitle(m)}
                </label>
              );
            })}
          </fieldset>
        ) : null}
        {steps.length ? (
          <fieldset className="flex flex-col gap-1.5 rounded-lg px-3 pt-2 pb-2.5" style={{ border: '1px solid ' + C.line }}>
            <legend className="px-1 text-xs font-medium" style={{ color: C.muted }}>Which step are you recording?</legend>
            {steps.map(function (x) {
              return (
                <label key={x.k} className="flex items-start gap-2 text-[13.5px]" style={{ opacity: x.ok ? 1 : 0.5 }}>
                  <input type="radio" name="step" disabled={!x.ok} checked={!!step && step.k === x.k} onChange={function () { upd('step', x.k); }} />
                  <span>{x.s.label}
                    {x.s.task ? <span className="ml-1.5 rounded-full px-2 text-[11px] font-semibold" style={{ color: '#0f766e', background: '#ccfbf1' }}>creates a task</span> : null}
                    {x.ok ? null : <span className="text-xs" style={{ color: C.muted }}> — {x.why || 'not set up for ' + (chosen.length > 1 ? 'these metrics' : 'this metric')}</span>}
                  </span>
                </label>
              );
            })}
          </fieldset>
        ) : null}
        {s && s.key === 'image_audit' ? note(
          <span><b>Creates an AI image audit for this FLW</b> from each metric’s saved setup. Saving opens Labs’ confirm dialog{W.source.mode === 'test' ? '; while this page is in test mode it shows the audit and creates nothing' : ''}.
            <ul className="mt-1.5 list-disc pl-4">{chosen.filter(function (m) { return metricSetupId(m, W.settings); }).map(function (m) {
              var su = setupById(metricSetupId(m, W.settings)) || {};
              return <li key={m}><b>{mTitle(m)}</b>: {su.name || 'setup #' + metricSetupId(m, W.settings)}{su.summary ? <span className="text-xs"> · {su.summary}</span> : null}</li>;
            })}</ul></span>)
          : chatT ? note(
            <span>{chatT.kind === 'survey'
              ? <span><b>Sends a chatbot survey to {chatRecips.length} FLW{chatRecips.length === 1 ? '' : 's'}</b> {rv.type === 'program' ? 'in the program' : 'of ' + rv.name} in the latest KC Pulse run (week to {runEnd(W.latestRi)}){chatRecips.length > CHAT_BATCH ? ', in ' + Math.ceil(chatRecips.length / CHAT_BATCH) + ' batches of up to ' + CHAT_BATCH + ', each with its own confirm dialog' : ''}.</span>
              : <span><b>Starts a chatbot investigation with this FLW</b> about {chosen.length > 1 ? 'the metrics you ticked' : mTitle(chosen[0] || rv.metrics[0])}.</span>}
              {' '}Uses {chatT.botName ? '“' + chatT.botName + '”' : 'its bot'} in Open Chat Studio, and creates a Labs task per FLW. The bot gets {chatT.kind === 'survey' ? 'who the survey is for' + (chatT.askQuestions !== false ? ' and your questions' : '') : 'this FLW’s figures for those metrics'} and your note; how it words the conversation is set in the bot.
              {W.source.mode === 'test' ? <span> <b>Test mode:</b> Labs’ dialog offers only “Send to me”: one conversation to your own phone{chatT.kind === 'survey' && chatRecips.length ? ', on behalf of ' + entOf(chatRecips[0]).name : ''}.</span> : null}
            </span>, chatT.kind === 'survey' && !chatRecips.length ? 'warn' : null)
          : s && s.hint ? note(s.hint) : null}
        {chatT && chatT.kind === 'survey' && chatT.askQuestions !== false ? field('Questions (one per line)', (
          <textarea value={modal.questions || ''} rows={4} placeholder={'e.g. What makes it hard to weigh babies at every visit?\nHow do you get to homes that are far away?'}
            onChange={function (ev) { upd('questions', ev.target.value); }} className={INPUT + ' py-2'} />
        )) : null}
        {s && s.call ? (
          <div className="flex flex-wrap gap-3">
            {field('Call held?', <select value={modal.call_done || 'yes'} onChange={function (ev) { upd('call_done', ev.target.value); }} className={INPUT} style={{ height: 38 }}><option value="yes">Yes</option><option value="no">No</option></select>)}
            {field('Date of call', <input type="date" value={modal.call_date || ''} onChange={function (ev) { upd('call_date', ev.target.value); }} className={INPUT} style={{ height: 38 }} />)}
          </div>
        ) : null}
        {s && s.email ? (
          <div className="flex flex-wrap gap-3">
            {field('Sent to', <input type="text" value={modal.recipient || ''} placeholder="e.g. LLO programme lead" onChange={function (ev) { upd('recipient', ev.target.value); }} className={INPUT} style={{ height: 38 }} />)}
            {field('Date sent', <input type="date" value={modal.sent || ''} onChange={function (ev) { upd('sent', ev.target.value); }} className={INPUT} style={{ height: 38 }} />)}
          </div>
        ) : null}
        {s && s.other ? field('Describe the step', <input type="text" value={modal.other || ''} placeholder="Short description" onChange={function (ev) { upd('other', ev.target.value); }} className={INPUT} style={{ height: 38 }} />) : null}
        {a.key === 'formal_warning' ? (
          <div className="flex flex-col gap-3">
            {note('A formal warning tells this ' + LEVEL_LABEL[rv.type] + ' that they are at risk of being suspended from the program. It applies to the ' + LEVEL_LABEL[rv.type] + ' as a whole, not to a particular metric.')}
            {field('Date sent', <input type="date" value={modal.sent || ''} onChange={function (ev) { upd('sent', ev.target.value); }} className={INPUT} style={{ height: 38 }} />)}
            {field('Sent to', <input type="text" value={modal.recipient || ''} placeholder="e.g. FLW and LLO supervisor" onChange={function (ev) { upd('recipient', ev.target.value); }} className={INPUT} style={{ height: 38 }} />)}
            {field('Document link', <input type="text" value={modal.doc || ''} placeholder="Link to the warning letter" onChange={function (ev) { upd('doc', ev.target.value); }} className={INPUT} style={{ height: 38 }} />)}
          </div>
        ) : null}
        {a.key === 'escalate' ? (function () {
          var par = parentOf(rv);
          var files = modal.files || [];
          return (
            <div className="flex flex-col gap-3">
              {note(<span>Records that this {LEVEL_LABEL[rv.type]} was escalated to {LEVEL_LABEL[par.type] === 'Program' ? 'the' : 'their'} {LEVEL_LABEL[par.type]}, <b>{par.name}</b>.{' '}
                {W.reviews.some(function (r) { return r.ent === par.key && r.status === 'open'; }) ? 'It also shows on ' + par.name + '’s open review.' : par.name + ' has no open review, so it shows on this review only.'}</span>)}
              <div className="flex flex-wrap gap-3">
                {field('Date escalated', <input type="date" value={modal.esc_date || ''} onChange={function (ev) { upd('esc_date', ev.target.value); }} className={INPUT} style={{ height: 38 }} />)}
                {field('Escalated to (person)', <input type="text" value={modal.esc_to || ''} placeholder={'e.g. ' + (par.type === 'program' ? 'program manager' : 'LLO programme lead')} onChange={function (ev) { upd('esc_to', ev.target.value); }} className={INPUT} style={{ height: 38 }} />)}
              </div>
              {field('Record of the escalation', (
                <div className="flex flex-col gap-1.5">
                  <input type="file" multiple accept={DOC_ACCEPT} className="text-[13px]" onChange={function (ev) {
                    var picked = Array.prototype.slice.call(ev.target.files || []);
                    ev.target.value = '';
                    var big = picked.filter(function (f) { return f.size > MAX_DOC_BYTES; });
                    if (big.length) toast(big.map(function (f) { return f.name; }).join(', ') + ': over 4 MB. Add a link to it instead.', true);
                    var all = files.concat(picked.filter(function (f) { return f.size <= MAX_DOC_BYTES && f.size > 0; })).slice(0, 5);
                    upd('files', all);
                  }} />
                  {files.length ? (
                    <ul className="m-0 flex list-none flex-col gap-1 p-0">
                      {files.map(function (f, i) {
                        return (
                          <li key={i} className="flex items-center gap-2 text-[13px]">
                            <span>{f.name} <span style={{ color: C.muted }}>· {docSize(f.size)}</span></span>
                            {link('Remove', function () { upd('files', files.filter(function (_, j) { return j !== i; })); })}
                          </li>
                        );
                      })}
                    </ul>
                  ) : null}
                  <span className="text-xs" style={{ color: C.muted }}>The letter, email or call notes: PDF, Word, Excel, text, image or email file, up to 4 MB each (5 at most). Uploaded when you save.</span>
                </div>
              ))}
              {field('Or a link to it', <input type="text" value={modal.doc || ''} placeholder="Link to the document, e.g. a Google Doc" onChange={function (ev) { upd('doc', ev.target.value); }} className={INPUT} style={{ height: 38 }} />)}
            </div>
          );
        })() : null}
        {a.key === 'suspend' ? note('Suspends this ' + LEVEL_LABEL[rv.type] + ' from the program. It applies to the ' + LEVEL_LABEL[rv.type] + ' as a whole, not to a particular metric, and closes this review as “Closed – suspended”.') : null}
        {field('Note', (
          <div className="flex flex-col gap-1.5">
            <RichTextEditor rteId="rv-action-note" value={modal.note || ''} onChange={function (v) { upd('note', v); }} onSubmit={function () { submit(); }}
              placeholder="What you are starting or did, and anything agreed" ariaLabel="Note" minHeight={72} />
          </div>
        ))}
      </div>
    ), close, [
      <span key="c">{btn('Cancel', close)}</span>,
      <span key="s">{btn('Save', submit, { primary: true, disabled: busy })}</span>,
    ]);
  }
