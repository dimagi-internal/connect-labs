function rtLines(el) {
  // The Markdown lines of a block's content: inline runs become lines (a typed line that merely
  // starts like "- " or "1. " is escaped, so only real lists are lists); blocks add their own lines.
  var lines = [], buf = '', any = false;
  function plainLine(l) { return l.replace(/^(\s*)([-*•>]|\d+[.)])(\s)/, function (_, a, mk, b) { return a + '\\' + mk + b; }); }
  function flush(force) {
    if (buf === '' && !force) return;
    buf = buf.replace(/\n$/, '');
    buf.split('\n').forEach(function (l) { lines.push(plainLine(l)); });
    buf = ''; any = true;
  }
  for (var k = 0; k < el.childNodes.length; k++) {
    var n = el.childNodes[k], tag = n.nodeType === 1 ? n.nodeName.toLowerCase() : '';
    if (RT_SKIP[tag]) continue;
    if (tag === 'ul' || tag === 'ol') {
      flush();
      var num = parseInt((n.getAttribute && n.getAttribute('start')) || '1', 10) || 1;
      for (var j = 0; j < n.childNodes.length; j++) {
        var li = n.childNodes[j];
        if (li.nodeType !== 1) continue;
        var liTag = li.nodeName.toLowerCase();
        if (liTag === 'ul' || liTag === 'ol') { rtLines({ childNodes: [li] }).forEach(function (l) { lines.push('  ' + l); }); continue; }
        var itemLines = rtLines(li), mark = tag === 'ol' ? (num++) + '. ' : '- ';
        itemLines.forEach(function (l, x) {
          if (x === 0) lines.push(mark + l);
          else lines.push('  ' + (RT_LIST.test(l) ? l : l.replace(/^\s+/, '')));
        });
      }
      any = true;
    } else if (tag === 'blockquote') {
      flush();
      rtLines(n).forEach(function (l) { lines.push('> ' + l); });
      any = true;
    } else if (RT_BLOCK[tag] && tag !== 'li') {
      flush();
      var inner = rtLines(n);
      if (/^h[1-6]$/.test(tag)) inner = inner.map(function (l) { return l.trim() ? rtWrap('**', l) : l; });
      inner.forEach(function (l) { lines.push(l); });
      any = true;
    } else if (tag === 'br') {
      buf += '\n';
      if (buf === '\n') flush(true);
    } else if (tag && n.querySelector && n.querySelector('div,p,ul,ol,li,blockquote,h1,h2,h3,h4,h5,h6,pre,table')) {
      // An inline wrapper around blocks (Google Docs wraps a whole paste in <b style="font-weight:normal">):
      // its blocks are kept as blocks; the wrapper itself adds nothing.
      flush();
      rtLines(n).forEach(function (l) { lines.push(l); });
      any = true;
    } else {
      buf += rtInlineMd(n);
    }
  }
  flush();
  if (!any) lines.push('');
  return lines;
}
function rtHtmlToMd(el) {
  if (!el) return '';
  var lines = rtLines(el);
  while (lines.length && !lines[lines.length - 1].trim()) lines.pop();
  while (lines.length && !lines[0].trim()) lines.shift();
  return lines.join('\n').replace(/[ \t]+$/gm, '');
}

// ── The editor ──────────────────────────────────────────────────────────────────
var RT_CSS = '.rt-ed{outline:none;white-space:pre-wrap;word-break:break-word;line-height:1.55}' +
  '.rt-ed ul{list-style:disc;padding-left:1.5em;margin:2px 0}.rt-ed ol{list-style:decimal;padding-left:1.6em;margin:2px 0}' +
  '.rt-ed ul ul{list-style:circle}.rt-ed ul ul ul{list-style:square}.rt-ed li{margin:1px 0}' +
  '.rt-ed blockquote{border-left:3px solid #d1d5db;margin:4px 0;padding:1px 0 1px 10px;color:#4b5563}' +
  '.rt-ed code{background:#f3f4f6;border-radius:4px;padding:1px 4px;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:.9em}' +
  '.rt-ed a{color:#3843d0;text-decoration:underline}.rt-ed strong,.rt-ed b{font-weight:600}';
var RT_MAC = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform || '');
var RT_MOD = RT_MAC ? '⌘' : 'Ctrl+';
function rtIcon(d, extra) {
  return <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{d}{extra || null}</svg>;
}
var RT_TOOLS = [
  { k: 'b', label: 'Bold', keys: RT_MOD + 'B', icon: rtIcon(<path d="M7 5h6a3.5 3.5 0 0 1 0 7H7zM7 12h7a3.5 3.5 0 0 1 0 7H7z" />) },
  { k: 'i', label: 'Italic', keys: RT_MOD + 'I', icon: rtIcon(<path d="M14 5h-4M14 19h-4M14.5 5l-5 14" />) },
  { k: 's', label: 'Strikethrough', keys: RT_MOD + 'Shift+X', icon: rtIcon(<path d="M5 12h14M16 7.5C15.4 6 13.9 5 12 5c-2.2 0-4 1.3-4 3 0 1.2.8 2.1 2 2.6M8 16.5c.6 1.5 2.1 2.5 4 2.5 2.2 0 4-1.3 4-3 0-.6-.2-1.1-.5-1.5" />) },
  { k: 'code', label: 'Code', keys: RT_MOD + 'E', icon: rtIcon(<path d="M9 8l-4 4 4 4M15 8l4 4-4 4" />) },
  { k: 'link', label: 'Link', keys: RT_MOD + 'K', icon: rtIcon(<path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1" />) },
  { sep: true },
  { k: 'ul', label: 'Bulleted list', keys: RT_MOD + 'Shift+8', icon: rtIcon(<path d="M10 6h10M10 12h10M10 18h10" />, <g fill="currentColor" stroke="none"><circle cx="5" cy="6" r="1.4" /><circle cx="5" cy="12" r="1.4" /><circle cx="5" cy="18" r="1.4" /></g>) },
  { k: 'ol', label: 'Numbered list', keys: RT_MOD + 'Shift+7', icon: rtIcon(<path d="M10 6h10M10 12h10M10 18h10M4 5l1.5-1v5M3.5 9h3M3.5 13.5c.3-.9 2.8-1.3 2.8.4 0 1.2-2.8 1.6-2.8 3.1h3" />) },
  { k: 'quote', label: 'Quote', keys: RT_MOD + 'Shift+9', icon: rtIcon(<path d="M6 7h4v4c0 3-1.5 5-4 6M14 7h4v4c0 3-1.5 5-4 6" />) },
];

function RichTextEditor(props) {
  var ref = React.useRef(null);
  var shown = React.useRef(null); // the Markdown the editor last showed or reported
  var saved = React.useRef(null); // the selection kept while the link box has focus
  var sAct = React.useState({});
  var act = sAct[0], setAct = sAct[1];
  var sLink = React.useState(null); // { url, editing } while the link box is open
  var linkBox = sLink[0], setLinkBox = sLink[1];
  var sFocus = React.useState(false);
  var focused = sFocus[0], setFocused = sFocus[1];
  var hasDoc = typeof document !== 'undefined' && !!document.execCommand;

  React.useEffect(function () {
    var el = ref.current;
    var v = props.value || '';
    if (!el || v === shown.current) return;
    el.innerHTML = rtMdToHtml(v);
    shown.current = v;
  }, [props.value]);

  React.useEffect(function () {
    if (!hasDoc) return undefined;
    function onSel() { if (ref.current && document.activeElement === ref.current) refresh(); }
    document.addEventListener('selectionchange', onSel);
    return function () { document.removeEventListener('selectionchange', onSel); };
  }, []);

  function sel() { return typeof window !== 'undefined' && window.getSelection ? window.getSelection() : null; }
  function inside(node) { return !!node && !!ref.current && (node === ref.current || ref.current.contains(node)); }
  function ancestor(tag, node) {
    var s = sel();
    var n = node || (s && s.rangeCount ? s.anchorNode : null);
    while (n && n !== ref.current) { if (n.nodeName && n.nodeName.toLowerCase() === tag) return n; n = n.parentNode; }
    return null;
  }
  function q(cmd) { try { return document.queryCommandState(cmd); } catch (e) { return false; } }
  function refresh() {
    var s = sel();
    if (!s || !s.rangeCount || !inside(s.anchorNode)) { setAct({}); return; }
    // The nearest list decides which list button is lit.
    var n = s.anchorNode, list = null;
    while (n && n !== ref.current && !list) { var nm = n.nodeName && n.nodeName.toLowerCase(); if (nm === 'ul' || nm === 'ol') list = nm; n = n.parentNode; }
    setAct({ b: q('bold'), i: q('italic'), s: q('strikeThrough'), code: !!ancestor('code'), link: !!ancestor('a'),
      ul: list === 'ul', ol: list === 'ol', quote: !!ancestor('blockquote') });
  }
  function emit() {
    var md = rtHtmlToMd(ref.current);
    shown.current = md;
    if (props.onChange) props.onChange(md);
    refresh();
  }
  function exec(cmd, val) {
    if (!hasDoc) return;
    ref.current.focus();
    document.execCommand(cmd, false, val);
    emit();
  }
  function unwrap(node) {
    var p = node.parentNode;
    while (node.firstChild) p.insertBefore(node.firstChild, node);
    p.removeChild(node);
  }
  function selectContents(node) {
    var s = sel(), r = document.createRange();
    r.selectNodeContents(node); s.removeAllRanges(); s.addRange(r);
  }
  function toggleCode() {
    var c = ancestor('code');
    if (c) { unwrap(c); emit(); return; }
    var s = sel();
    if (!s || !s.rangeCount) return;
    var text = s.getRangeAt(0).toString();
    exec('insertHTML', '<code data-rt-new="1">' + rtEsc(text || 'code') + '</code>\u200b');
    var made = ref.current.querySelector('code[data-rt-new]');
    if (made) { made.removeAttribute('data-rt-new'); if (!text) selectContents(made); }
    emit();
  }
  function toggleQuote() {
    var bq = ancestor('blockquote');
    if (bq) { unwrap(bq); emit(); return; }
    exec('formatBlock', 'blockquote');
  }
  function openLink() {
    var s = sel();
    if (!s || !s.rangeCount || !inside(s.anchorNode)) { ref.current && ref.current.focus(); s = sel(); }
    saved.current = s && s.rangeCount ? s.getRangeAt(0).cloneRange() : null;
    var a = ancestor('a');
    setLinkBox({ url: a ? a.getAttribute('href') || '' : '', editing: !!a });
  }
  function restore() {
    ref.current.focus();
    var s = sel();
    if (saved.current && s) { s.removeAllRanges(); s.addRange(saved.current); }
  }
  function applyLink() {
    var url = String((linkBox && linkBox.url) || '').trim();
    if (url && !/^(https?:\/\/|mailto:)/i.test(url)) url = (/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(url) ? 'mailto:' : 'https://') + url;
    restore();
    if (!url) { setLinkBox(null); return; }
    var a = ancestor('a');
    if (a) a.setAttribute('href', url);
    else if (saved.current && !saved.current.collapsed) document.execCommand('createLink', false, url);
    else document.execCommand('insertHTML', false, '<a href="' + rtEsc(url) + '">' + rtEsc(url) + '</a>\u200b');
    setLinkBox(null);
    emit();
  }
  function removeLink() {
    restore();
    var a = ancestor('a');
    if (a) { selectContents(a); document.execCommand('unlink', false, null); }
    setLinkBox(null);
    emit();
  }
  function run(k) {
    if (k === 'b') exec('bold');
    else if (k === 'i') exec('italic');
    else if (k === 's') exec('strikeThrough');
    else if (k === 'code') toggleCode();
    else if (k === 'link') openLink();
    else if (k === 'ul') exec('insertUnorderedList');
    else if (k === 'ol') exec('insertOrderedList');
    else if (k === 'quote') toggleQuote();
  }

  // Markdown as you type: "- ", "1. " and "> " at the start of a line; **bold**, *italic*, ~~struck~~ and `code` as they close.
  function autoformat(data) {
    var s = sel();
    if (!s || !s.rangeCount || !s.isCollapsed) return false;
    var node = s.anchorNode, off = s.anchorOffset;
    if (!node || node.nodeType !== 3 || ancestor('code')) return false;
    var before = node.nodeValue.slice(0, off);
    if (data === ' ') {
      var block = node.parentNode;
      while (block && block !== ref.current && !RT_BLOCK[block.nodeName.toLowerCase()]) block = block.parentNode;
      var r0 = document.createRange();
      r0.setStart(block || ref.current, 0); r0.setEnd(node, off);
      var lead = r0.toString();
      var cmd = /^[-*•] $/.test(lead) ? (ancestor('ul') ? null : 'insertUnorderedList')
        : /^1[.)] $/.test(lead) ? (ancestor('ol') ? null : 'insertOrderedList')
        : /^> $/.test(lead) ? (ancestor('blockquote') ? null : 'quote') : null;
      if (!cmd) return false;
      s.removeAllRanges(); s.addRange(r0);
      document.execCommand('delete', false, null);
      if (cmd === 'quote') document.execCommand('formatBlock', false, 'blockquote');
      else document.execCommand(cmd, false, null);
      return true;
    }
    var pats = [
      [/\*\*([^*\s](?:[^*]*[^*\s])?)\*\*$/, 'strong'],
      [/~~([^~\s](?:[^~]*[^~\s])?)~~$/, 's'],
      [/(?:^|[^*\\])\*([^*\s](?:[^*]*[^*\s])?)\*$/, 'em'],
      [/`([^`]+)`$/, 'code'],
    ];
    for (var p = 0; p < pats.length; p++) {
      var m = pats[p][0].exec(before);
      if (!m) continue;
      var inner = m[1], tagName = pats[p][1];
      // The marks around the text: two each side for bold and struck, one for italic and code.
      var startAt = off - inner.length - (tagName === 'strong' || tagName === 's' ? 4 : 2);
      var r = document.createRange();
      r.setStart(node, startAt); r.setEnd(node, off);
      s.removeAllRanges(); s.addRange(r);
      document.execCommand('insertHTML', false, '<' + tagName + '>' + rtEsc(inner) + '</' + tagName + '>\u200b');
      return true;
    }
    return false;
  }

  function onInput(ev) {
    var ne = ev && ev.nativeEvent;
    if (ne && ne.inputType === 'insertText' && ne.data && /[ *~`]$/.test(ne.data)) autoformat(ne.data.slice(-1));
    emit();
  }
  function onKeyDown(ev) {
    var mod = ev.ctrlKey || ev.metaKey, key = String(ev.key || '').toLowerCase();
    if (mod && key === 'enter') { ev.preventDefault(); if (props.onSubmit) props.onSubmit(); return; }
    if (mod && !ev.shiftKey && !ev.altKey && (key === 'b' || key === 'i')) { ev.preventDefault(); run(key); return; }
    if (mod && !ev.shiftKey && key === 'u') { ev.preventDefault(); return; } // underline has no Markdown
    if (mod && !ev.shiftKey && key === 'k') { ev.preventDefault(); openLink(); return; }
    if (mod && !ev.shiftKey && key === 'e') { ev.preventDefault(); toggleCode(); return; }
    if (mod && ev.shiftKey && key === 'x') { ev.preventDefault(); run('s'); return; }
    if (mod && ev.shiftKey && (ev.code === 'Digit8' || key === '*')) { ev.preventDefault(); run('ul'); return; }
    if (mod && ev.shiftKey && (ev.code === 'Digit7' || key === '&')) { ev.preventDefault(); run('ol'); return; }
    if (mod && ev.shiftKey && (ev.code === 'Digit9' || key === '(')) { ev.preventDefault(); run('quote'); return; }
    if (key === 'tab' && (ancestor('li'))) { ev.preventDefault(); exec(ev.shiftKey ? 'outdent' : 'indent'); return; }
    if (key === 'escape' && linkBox) { ev.preventDefault(); setLinkBox(null); }
  }
  function onPaste(ev) {
    var cd = ev.clipboardData;
    if (!cd || !hasDoc) return;
    var html = cd.getData('text/html'), text = cd.getData('text/plain');
    if (!html && !text) return;
    ev.preventDefault();
    var md = text;
    if (html && typeof DOMParser !== 'undefined') {
      try { md = rtHtmlToMd(new DOMParser().parseFromString(html, 'text/html').body); } catch (e) { md = text; }
    }
    if (!md) return;
    if (ancestor('code') || (!/\n/.test(md) && rtInline(md).every(function (n) { return n.t === 'text'; }) && !/^\s*([-*•>]|\d+[.)])\s/.test(md))) {
      document.execCommand('insertText', false, html ? md.replace(/\\([\\*`~\[\].)>•-])/g, '$1') : text);
    } else {
      document.execCommand('insertHTML', false, rtMdToHtml(md));
    }
    emit();
  }
  function onDrop(ev) { if (ev.dataTransfer && ev.dataTransfer.files && ev.dataTransfer.files.length) ev.preventDefault(); }

  var C = { line: '#e5e7eb', indigo: '#3843d0', hint: '#9ca3af', muted: '#4b5563' };
  var empty = !(props.value || '').trim();
  var minH = props.minHeight || 72;
  return (
    <div className="rt-wrap flex flex-col" data-rte={props.rteId || ''}
      style={{ border: '1px solid ' + (focused ? '#a5acef' : C.line), borderRadius: 8, background: '#fff', boxShadow: focused ? '0 0 0 3px rgba(56,67,208,.12)' : 'none', transition: 'box-shadow .12s, border-color .12s' }}>
      <style>{RT_CSS}</style>
      <div role="toolbar" aria-label="Formatting" className="flex flex-wrap items-center gap-0.5 px-1.5 py-1" style={{ borderBottom: '1px solid #f1f2f4' }}>
        {RT_TOOLS.map(function (t, i) {
          if (t.sep) return <span key={'sep' + i} aria-hidden="true" style={{ width: 1, height: 18, background: C.line, margin: '0 4px' }} />;
          var on = !!act[t.k] || (t.k === 'link' && !!linkBox);
          return (
            <button key={t.k} type="button" title={t.label + ' (' + t.keys + ')'} aria-label={t.label} aria-pressed={on} disabled={props.disabled}
              className="inline-flex items-center justify-center rounded-md"
              style={{ width: 28, height: 28, color: on ? C.indigo : '#4b5563', background: on ? 'rgba(56,67,208,.1)' : 'transparent', border: 'none', cursor: 'pointer' }}
              onMouseDown={function (ev) { ev.preventDefault(); }}
              onClick={function () { run(t.k); }}>{t.icon}</button>
          );
        })}
      </div>
      {linkBox ? (
        <div className="flex flex-wrap items-center gap-1.5 px-2 py-1.5" style={{ borderBottom: '1px solid #f1f2f4', background: '#fafafa' }}>
          <input type="url" autoFocus value={linkBox.url} placeholder="Paste or type a link" aria-label="Link address"
            onChange={function (ev) { setLinkBox({ url: ev.target.value, editing: linkBox.editing }); }}
            onKeyDown={function (ev) { if (ev.key === 'Enter') { ev.preventDefault(); applyLink(); } else if (ev.key === 'Escape') { ev.preventDefault(); setLinkBox(null); restore(); } }}
            className="min-w-0 flex-1 rounded-md px-2 text-[13px]" style={{ height: 30, border: '1px solid ' + C.line }} />
          <button type="button" className="rounded-md px-2.5 text-[13px] font-medium text-white" style={{ height: 30, background: C.indigo, border: 'none' }} onClick={applyLink}>{linkBox.editing ? 'Update' : 'Add link'}</button>
          {linkBox.editing ? <button type="button" className="rounded-md px-2.5 text-[13px]" style={{ height: 30, border: '1px solid ' + C.line, background: '#fff' }} onClick={removeLink}>Remove</button> : null}
          <button type="button" className="rounded-md px-2 text-[13px]" style={{ height: 30, border: 'none', background: 'transparent', color: C.muted }} onClick={function () { setLinkBox(null); restore(); }}>Cancel</button>
        </div>
      ) : null}
      <div className="relative">
        {empty ? <div aria-hidden="true" className="pointer-events-none absolute px-3 py-2 text-[13.5px]" style={{ color: C.hint, left: 0, top: 0 }}>{props.placeholder || ''}</div> : null}
        <div ref={ref} id={props.rteId} className="rt-ed px-3 py-2 text-[13.5px]" contentEditable={!props.disabled} suppressContentEditableWarning
          role="textbox" aria-multiline="true" aria-label={props.ariaLabel || props.placeholder || 'Text'}
          style={{ minHeight: minH, maxHeight: props.maxHeight || 320, overflowY: 'auto', color: '#111827' }}
          onInput={onInput} onKeyDown={onKeyDown} onPaste={onPaste} onDrop={onDrop}
          onFocus={function () { setFocused(true); refresh(); }} onBlur={function () { setFocused(false); }}
          onKeyUp={refresh} onMouseUp={refresh} />
      </div>
      {props.footer ? <div className="flex flex-wrap items-center justify-between gap-2 px-2.5 pb-2 pt-1">{props.footer}</div> : null}
    </div>
  );
}
