// ══ Rich text: comments and notes are edited as formatted text and stored as plain Markdown ══
// Defined outside WorkflowUI, so the editor keeps its identity (and the caret) across renders.
// One parser (rtBlocks / rtInline) serves the editor and the timeline, so what is typed is what shows.
//
// The Markdown kept: **bold**, *italic*, ~~struck~~, `code`, [text](https://link), bare links,
// "- " / "1. " lists (nested by two spaces), "> " quotes, one block per line. \ escapes a mark.

var RT_URL = /^(https?:\/\/[^\s<>"']+[^\s<>"'.,;:!?)\]])/;
var RT_URL_G = /https?:\/\/[^\s<>"']+[^\s<>"'.,;:!?)\]]/g;
var RT_LIST = /^(\s*)([-*•]|\d+[.)])\s+(.*)$/;
var RT_QUOTE = /^\s*>\s?/;

function rtSafeHref(h) { return /^(https?:\/\/|mailto:)/i.test(String(h || '')) ? String(h) : null; }

function rtInline(s) {
  s = String(s || '');
  var out = [], buf = '', i = 0;
  function flush() { if (buf) { out.push({ t: 'text', v: buf }); buf = ''; } }
  function closeAt(mark, from) {
    for (var j = from + 1; j <= s.length - mark.length; j++) {
      if (s[j] === '\\') { j++; continue; }
      if (s.substr(j, mark.length) === mark && s[j - 1] !== ' ') {
        if (mark === '*' && (s[j + 1] === '*' || s[j - 1] === '*')) continue;
        return j;
      }
    }
    return -1;
  }
  while (i < s.length) {
    var c = s[i], e;
    if (c === '\\' && i + 1 < s.length && /[\\*`~\[\].)>•-]/.test(s[i + 1])) { buf += s[i + 1]; i += 2; continue; }
    if (c === '`') {
      e = s.indexOf('`', i + 1);
      if (e > i + 1) { flush(); out.push({ t: 'code', v: s.slice(i + 1, e) }); i = e + 1; continue; }
    }
    if ((s.substr(i, 2) === '**' || s.substr(i, 2) === '~~') && s[i + 2] && s[i + 2] !== ' ') {
      var mk = s.substr(i, 2);
      e = closeAt(mk, i + 2);
      if (e > 0) { flush(); out.push({ t: mk === '**' ? 'b' : 's', c: rtInline(s.slice(i + 2, e)) }); i = e + 2; continue; }
    }
    if (c === '*' && s[i + 1] && s[i + 1] !== ' ' && s[i + 1] !== '*') {
      e = closeAt('*', i + 1);
      if (e > 0) { flush(); out.push({ t: 'i', c: rtInline(s.slice(i + 1, e)) }); i = e + 1; continue; }
    }
    if (c === '[') {
      var lm = /^\[([^\]\n]+)\]\(((?:https?:\/\/|mailto:)[^\s)]+)\)/.exec(s.slice(i));
      if (lm) { flush(); out.push({ t: 'link', href: lm[2], c: rtInline(lm[1]) }); i += lm[0].length; continue; }
    }
    if (c === 'h' && (i === 0 || /[\s(\[]/.test(s[i - 1]))) {
      var um = RT_URL.exec(s.slice(i));
      if (um) { flush(); out.push({ t: 'url', v: um[1] }); i += um[1].length; continue; }
    }
    buf += c; i++;
  }
  flush();
  return out;
}

function rtBlocks(md) {
  var lines = String(md || '').replace(/\r\n?/g, '\n').split('\n'), i = 0;
  function width(sp) { return sp.replace(/\t/g, '  ').length; }
  function list(indent) {
    var m0 = RT_LIST.exec(lines[i]), ordered = /\d/.test(m0[2]);
    var node = { t: ordered ? 'ol' : 'ul', start: ordered ? parseInt(m0[2], 10) || 1 : 1, items: [] };
    while (i < lines.length) {
      var m = RT_LIST.exec(lines[i]);
      if (!m) break;
      var w = width(m[1]);
      if (w < indent) break;
      if (w > indent) {
        if (!node.items.length) break;
        node.items[node.items.length - 1].sub.push(list(w));
        continue;
      }
      if (/\d/.test(m[2]) !== ordered) break;
      node.items.push({ c: rtInline(m[3]), sub: [] });
      i++;
    }
    return node;
  }
  var out = [];
  while (i < lines.length) {
    var line = lines[i];
    if (RT_QUOTE.test(line)) {
      var q = [];
      while (i < lines.length && RT_QUOTE.test(lines[i])) { q.push(lines[i].replace(RT_QUOTE, '')); i++; }
      out.push({ t: 'quote', b: rtBlocks(q.join('\n')) });
      continue;
    }
    var lm = RT_LIST.exec(line);
    if (lm) { out.push(list(width(lm[1]))); continue; }
    out.push(line.trim() ? { t: 'p', c: rtInline(line) } : { t: 'blank' });
    i++;
  }
  // Blank lines at the end carry nothing.
  while (out.length && out[out.length - 1].t === 'blank') out.pop();
  return out;
}

// ── Markdown → the editor's HTML ──
function rtEsc(s) { return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'); }
function rtInlineHtml(nodes) {
  return nodes.map(function (n) {
    if (n.t === 'text') return rtEsc(n.v);
    if (n.t === 'b') return '<strong>' + rtInlineHtml(n.c) + '</strong>';
    if (n.t === 'i') return '<em>' + rtInlineHtml(n.c) + '</em>';
    if (n.t === 's') return '<s>' + rtInlineHtml(n.c) + '</s>';
    if (n.t === 'code') return '<code>' + rtEsc(n.v) + '</code>';
    if (n.t === 'link') return '<a href="' + rtEsc(n.href) + '">' + rtInlineHtml(n.c) + '</a>';
    if (n.t === 'url') return '<a href="' + rtEsc(n.v) + '">' + rtEsc(n.v) + '</a>';
    return '';
  }).join('');
}
function rtBlocksHtml(blocks) {
  return blocks.map(function (b) {
    if (b.t === 'p') return '<div>' + (rtInlineHtml(b.c) || '<br>') + '</div>';
    if (b.t === 'blank') return '<div><br></div>';
    if (b.t === 'quote') return '<blockquote>' + rtBlocksHtml(b.b) + '</blockquote>';
    var tag = b.t;
    return '<' + tag + (tag === 'ol' && b.start > 1 ? ' start="' + b.start + '"' : '') + '>' + b.items.map(function (it) {
      return '<li>' + (rtInlineHtml(it.c) || '<br>') + rtBlocksHtml(it.sub) + '</li>';
    }).join('') + '</' + tag + '>';
  }).join('');
}
function rtMdToHtml(md) { return rtBlocksHtml(rtBlocks(md)); }

// ── The editor's HTML (or pasted HTML) → Markdown ──
var RT_BLOCK = { div: 1, p: 1, ul: 1, ol: 1, li: 1, blockquote: 1, h1: 1, h2: 1, h3: 1, h4: 1, h5: 1, h6: 1, pre: 1, table: 1, tr: 1, section: 1, article: 1, header: 1, footer: 1 };
var RT_SKIP = { script: 1, style: 1, meta: 1, title: 1, head: 1, template: 1, noscript: 1 };
function rtEscText(s) {
  // Escape the marks this dialect reads, but never inside a link.
  var out = '', last = 0, m;
  RT_URL_G.lastIndex = 0;
  function esc(t) { return t.replace(/\\/g, '\\\\').replace(/\*/g, '\\*').replace(/`/g, '\\`').replace(/~~/g, '\\~\\~').replace(/\[/g, '\\['); }
  while ((m = RT_URL_G.exec(s))) { out += esc(s.slice(last, m.index)) + m[0]; last = m.index + m[0].length; }
  return out + esc(s.slice(last));
}
function rtWrap(mark, inner) {
  return inner.split('\n').map(function (part) {
    var m = /^(\s*)([\s\S]*?)(\s*)$/.exec(part);
    return m[2] ? m[1] + mark + m[2] + mark + m[3] : part;
  }).join('\n');
}
function rtStyle(el, prop) { return ((el.getAttribute && el.getAttribute('style')) || '').toLowerCase().replace(/\s+/g, '').indexOf(prop) >= 0; }
function rtInlineMd(n) {
  if (n.nodeType === 3) return rtEscText(n.nodeValue.replace(/\u200b/g, '').replace(/\u00a0/g, ' ').replace(/[\r\n]+/g, ' '));
  if (n.nodeType !== 1) return '';
  var tag = n.nodeName.toLowerCase();
  if (RT_SKIP[tag]) return '';
  if (tag === 'br') return '\n';
  if (tag === 'code' || tag === 'kbd' || tag === 'samp') { var t = (n.textContent || '').replace(/\u200b/g, '').replace(/`/g, ''); return t ? '`' + t + '`' : ''; }
  var inner = '';
  for (var k = 0; k < n.childNodes.length; k++) inner += rtInlineMd(n.childNodes[k]);
  if (RT_BLOCK[tag]) return inner + '\n';
  if (tag === 'a') {
    var href = rtSafeHref(n.getAttribute('href'));
    if (!href) return inner;
    var plain = (n.textContent || '').trim();
    return plain === href || !plain ? href : '[' + inner.replace(/\n/g, ' ').replace(/\]/g, ')') + '](' + href + ')';
  }
  var notBold = rtStyle(n, 'font-weight:normal') || rtStyle(n, 'font-weight:400');
  var bold = ((tag === 'b' || tag === 'strong') && !notBold) || rtStyle(n, 'font-weight:bold') || rtStyle(n, 'font-weight:600') || rtStyle(n, 'font-weight:700') || rtStyle(n, 'font-weight:800');
  var italic = tag === 'i' || tag === 'em' || rtStyle(n, 'font-style:italic');
  var struck = tag === 's' || tag === 'strike' || tag === 'del' || rtStyle(n, 'line-through');
  if (struck) inner = rtWrap('~~', inner);
  if (italic) inner = rtWrap('*', inner);
  if (bold) inner = rtWrap('**', inner);
  return inner;
}
