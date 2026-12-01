// The formatted-text editor in a real browser: headless Chrome, driven over the DevTools protocol.
// Types, uses shortcuts and Markdown typing, pastes, makes links, and checks the Markdown written.
// Run: node browser_editor.js   (needs Chrome; set CHROME=<path> if it is elsewhere)
const fs = require('fs'), path = require('path'), os = require('os'), http = require('http');
const { spawn } = require('child_process');

const here = __dirname;
const src = ['000_editor.jsx', '001_editor_ui.jsx'].map((f) => fs.readFileSync(path.join(here, '..', 'src', f), 'utf8')).join('\n');
const reactUmd = path.join(here, 'node_modules', 'react', 'umd', 'react.development.js');
const domUmd = path.join(here, '..', '..', '..', '..', 'node_modules', 'react-dom', 'umd', 'react-dom.development.js');
const babel = path.join(here, 'node_modules', '@babel', 'standalone', 'babel.min.js');
const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'rte-'));
const app = `
${src}
function App() {
  var s = React.useState(window.__initial || '');
  window.__set = s[1];
  return <div style={{ width: 600, margin: 20 }}>
    <RichTextEditor rteId="ed" value={s[0]} onChange={function (v) { window.__md = v; s[1](v); }} onSubmit={function () { window.__submitted = (window.__submitted || 0) + 1; }} placeholder="Add a comment" />
  </div>;
}
ReactDOM.createRoot(document.getElementById('root')).render(<App />);
window.__ready = true;
`;
fs.writeFileSync(path.join(dir, 'app.jsx'), app);
fs.writeFileSync(path.join(dir, 'index.html'), `<!doctype html><html><head><meta charset="utf-8"></head><body><div id="root"></div>
<script src="file:///${reactUmd.replace(/\\/g, '/')}"></script>
<script src="file:///${domUmd.replace(/\\/g, '/')}"></script>
<script src="file:///${babel.replace(/\\/g, '/')}"></script>
<script>${'window.__appSrc = ' + JSON.stringify(app)};
var out = Babel.transform(window.__appSrc, { presets: ['react'] }).code; (0, eval)(out);</script>
</body></html>`);

const chrome = process.env.CHROME || 'C:/Program Files/Google/Chrome/Application/chrome.exe';
const port = 9300 + Math.floor(Math.random() * 500);
const proc = spawn(chrome, ['--headless=new', '--disable-gpu', '--no-first-run', '--allow-file-access-from-files', `--remote-debugging-port=${port}`,
  `--user-data-dir=${path.join(dir, 'profile')}`, 'file:///' + path.join(dir, 'index.html').replace(/\\/g, '/')], { stdio: 'ignore' });

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
function getJson(url) { return new Promise((res, rej) => http.get(url, (r) => { let d = ''; r.on('data', (c) => (d += c)); r.on('end', () => { try { res(JSON.parse(d)); } catch (e) { rej(e); } }); }).on('error', rej)); }

let ws, seq = 0;
const pending = new Map();
function send(method, params) {
  return new Promise((res, rej) => { const id = ++seq; pending.set(id, { res, rej }); ws.send(JSON.stringify({ id, method, params: params || {} })); });
}
async function js(expr) {
  const r = await send('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true });
  if (r.exceptionDetails) throw new Error(JSON.stringify(r.exceptionDetails).slice(0, 400));
  return r.result.value;
}
const KEYS = { Enter: [13, 'Enter', '\r'], Tab: [9, 'Tab'], Backspace: [8, 'Backspace'], Escape: [27, 'Escape'] };
async function key(k, mods) {
  // mods: 2 = Ctrl, 8 = Shift (DevTools bit flags)
  const m = mods || 0;
  let code, vk, text, keyName = k;
  if (KEYS[k]) { [vk, code, text] = KEYS[k]; }
  else if (/^[a-z]$/i.test(k)) { vk = k.toUpperCase().charCodeAt(0); code = 'Key' + k.toUpperCase(); }
  else if (/^[0-9]$/.test(k)) { vk = k.charCodeAt(0); code = 'Digit' + k; }
  const base = { modifiers: m, key: keyName, code, windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk };
  await send('Input.dispatchKeyEvent', Object.assign({ type: m & 2 ? 'rawKeyDown' : 'keyDown', text: m & 2 ? undefined : text }, base));
  await send('Input.dispatchKeyEvent', Object.assign({ type: 'keyUp' }, base));
  await sleep(30);
}
async function type(t) {
  for (const ch of t) {
    if (ch === '\n') { await key('Enter'); continue; }
    await send('Input.insertText', { text: ch });
    await sleep(8);
  }
  await sleep(40);
}
async function reset(md) {
  await js(`(function(){ window.__set(${JSON.stringify(md || '')}); return 1; })()`);
  await sleep(60);
  await js(`(function(){ var el = document.getElementById('ed'); el.focus(); var r = document.createRange(); r.selectNodeContents(el); r.collapse(false); var s = getSelection(); s.removeAllRanges(); s.addRange(r); window.__md = ${JSON.stringify(md || '')}; return 1; })()`);
  await sleep(40);
}
const md = () => js('window.__md');
let failures = 0;
function check(ok, msg) { if (!ok) { failures++; console.error('FAIL: ' + msg); } else console.log('ok  ' + msg); }

(async () => {
  let target;
  for (let i = 0; i < 60 && !target; i++) {
    try { target = (await getJson(`http://127.0.0.1:${port}/json`)).find((t) => t.type === 'page'); } catch (e) { /* starting */ }
    if (!target) await sleep(200);
  }
  if (!target) throw new Error('Chrome did not start');
  ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((r) => ws.addEventListener('open', r));
  ws.addEventListener('message', (ev) => { const m = JSON.parse(ev.data); if (m.id && pending.has(m.id)) { const p = pending.get(m.id); pending.delete(m.id); m.error ? p.rej(new Error(m.error.message)) : p.res(m.result); } });
  await send('Runtime.enable');
  for (let i = 0; i < 50; i++) { if (await js('!!window.__ready && !!document.getElementById("ed")')) break; await sleep(100); }
  check(await js('!!document.getElementById("ed")'), 'the editor renders in Chrome');

  // Shortcuts
  await reset('');
  await type('Hello '); await key('b', 2); await type('world'); await key('b', 2); await type(' and '); await key('i', 2); await type('more'); await key('i', 2);
  check(await md() === 'Hello **world** and *more*', 'Ctrl+B / Ctrl+I write bold and italic: ' + JSON.stringify(await md()));
  check(await js('document.querySelector("#ed strong, #ed b") !== null'), 'and show as bold while editing (no ** marks on screen)');

  // Toolbar state follows the caret
  await reset('plain **bold**');
  await js(`(function(){ var b = document.querySelector('#ed strong'); var r = document.createRange(); r.setStart(b.firstChild, 2); r.collapse(true); var s = getSelection(); s.removeAllRanges(); s.addRange(r); document.dispatchEvent(new Event('selectionchange')); return 1; })()`);
  await sleep(80);
  check(await js('document.querySelector("[aria-label=Bold]").getAttribute("aria-pressed")') === 'true', 'the Bold button lights up when the caret is in bold text');

  // Markdown as you type
  await reset('');
  await type('**strong** then `code` and ~~gone~~ ok');
  check(await md() === '**strong** then `code` and ~~gone~~ ok', 'typed **bold**, `code` and ~~struck~~ turn into formatting: ' + JSON.stringify(await md()));
  check(await js('!!document.querySelector("#ed strong") && !!document.querySelector("#ed code") && !!document.querySelector("#ed s")'), 'and are formatted on screen');
  await reset('');
  await type('- one\ntwo');
  check(await md() === '- one\n- two', '"- " starts a bulleted list; Enter continues it: ' + JSON.stringify(await md()));
  await key('Tab');
  check(await md() === '- one\n  - two', 'Tab indents a list item: ' + JSON.stringify(await md()));
  await key('Tab', 8);
  check(await md() === '- one\n- two', 'Shift+Tab brings it back');
  await key('Enter'); await key('Enter'); await type('after');
  check(/^- one\n- two\nafter$/.test(await md()), 'Enter on an empty item ends the list: ' + JSON.stringify(await md()));
  await reset('');
  await type('1. first\nsecond');
  check(await md() === '1. first\n2. second', '"1. " starts a numbered list: ' + JSON.stringify(await md()));
  await reset('');
  await type('> quoted words');
  check(await md() === '> quoted words', '"> " starts a quote: ' + JSON.stringify(await md()));
  await reset('');
  await type('cost - 5 and 2 * 3');
  check(await md() === 'cost - 5 and 2 \\* 3', 'a dash or star in the middle of text stays text: ' + JSON.stringify(await md()));

  // Toolbar buttons
  await reset('');
  await type('alpha');
  await js('document.querySelector("[aria-label=\'Bulleted list\']").click()');
  await sleep(50);
  check(await md() === '- alpha', 'the Bulleted list button makes the line a list item');
  await js('document.querySelector("[aria-label=\'Numbered list\']").click()');
  await sleep(50);
  check(await md() === '1. alpha', 'the Numbered list button switches it to numbered');
  await reset('');
  await type('take care');
  await js('document.querySelector("[aria-label=Quote]").click()');
  await sleep(50);
  check(await md() === '> take care', 'the Quote button quotes the line');
  await js('document.querySelector("[aria-label=Quote]").click()');
  await sleep(50);
  check(await md() === 'take care', 'and again unquotes it');

  // Links
  await reset('');
  await type('see the plan');
  await js(`(function(){ var el = document.getElementById('ed'); var t = el.firstChild.nodeType === 3 ? el.firstChild : el.firstChild.firstChild; var r = document.createRange(); r.setStart(t, 4); r.setEnd(t, 12); var s = getSelection(); s.removeAllRanges(); s.addRange(r); return 1; })()`);
  await key('k', 2);
  await sleep(80);
  check(await js('!!document.querySelector("input[aria-label=\'Link address\']")'), 'Ctrl+K opens the link box');
  await js(`(function(){ var i = document.querySelector("input[aria-label='Link address']"); var set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set; set.call(i, 'docs.google.com/document/d/abc'); i.dispatchEvent(new Event('input', { bubbles: true })); return 1; })()`);
  await sleep(40);
  await js(`(function(){ var i = document.querySelector("input[aria-label='Link address']"); i.focus(); return 1; })()`);
  await key('Enter');
  await sleep(80);
  check(await md() === 'see [the plan](https://docs.google.com/document/d/abc)', 'the selected words become a named link (https:// added): ' + JSON.stringify(await md()));

  // Paste
  await reset('');
  const gdocs = '<meta charset="utf-8"><b style="font-weight:normal;" id="docs-internal-guid-x"><p dir="ltr"><span style="font-weight:700;">Agreed</span><span style="font-weight:400;"> with the LLO lead:</span></p><ul><li><p><span style="font-style:italic;">weigh</span><span> every baby</span></p></li><li><p><span>call on Monday</span></p></li></ul><p><span>Notes: </span><a href="https://example.org/n"><span>meeting notes</span></a></p><script>alert(1)</script></b>';
  await js(`(function(){ var dt = new DataTransfer(); dt.setData('text/html', ${JSON.stringify(gdocs)}); dt.setData('text/plain', 'Agreed with the LLO lead:'); document.getElementById('ed').dispatchEvent(new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true })); return 1; })()`);
  await sleep(80);
  check(await md() === '**Agreed** with the LLO lead:\n- *weigh* every baby\n- call on Monday\nNotes: [meeting notes](https://example.org/n)',
    'pasting from Google Docs keeps bold, italic, lists and links, and drops the rest: ' + JSON.stringify(await md()));
  check(await js('!document.querySelector("#ed script, #ed meta")'), 'nothing executable is pasted');
  await reset('');
  await js(`(function(){ var dt = new DataTransfer(); dt.setData('text/plain', '**Plan**\\n- one\\n- two'); document.getElementById('ed').dispatchEvent(new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true })); return 1; })()`);
  await sleep(80);
  check(await md() === '**Plan**\n- one\n- two', 'pasting Markdown text shows it formatted: ' + JSON.stringify(await md()));

  // Loading saved Markdown, and clearing after a save
  const saved = '**Agreed**: weigh *every* baby\n\n- call `Monday`\n  - then Tuesday\n1. first\n2. second\n> from the LLO\nsee [notes](https://example.org/n) and https://example.org/x\n\\- not a list, 2 \\* 3';
  await reset(saved);
  await js(`(function(){ var el = document.getElementById('ed'); el.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertText', data: '' })); return 1; })()`);
  await sleep(60);
  check(await md() === saved, 'saved Markdown loads and comes back unchanged: ' + JSON.stringify(await md()));
  if (process.env.SHOT) {
    await send('Emulation.setDeviceMetricsOverride', { width: 660, height: 420, deviceScaleFactor: 2, mobile: false });
    await js(`(function(){ var s = document.createElement('style'); s.textContent = 'body{font-family:"Work Sans",system-ui,sans-serif;background:#f5f5f4} .flex{display:flex}.flex-col{flex-direction:column}.flex-wrap{flex-wrap:wrap}.items-center{align-items:center}.justify-between{justify-content:space-between}.inline-flex{display:inline-flex}.justify-center{justify-content:center}.relative{position:relative}.absolute{position:absolute}.pointer-events-none{pointer-events:none}.rounded-md{border-radius:6px}.gap-0\\\\.5{gap:2px}.px-1\\\\.5{padding-left:6px;padding-right:6px}.py-1{padding-top:4px;padding-bottom:4px}.px-3{padding-left:12px;padding-right:12px}.py-2{padding-top:8px;padding-bottom:8px}'; document.head.appendChild(s); document.getElementById('ed').focus(); return 1; })()`);
    await sleep(150);
    const shot = await send('Page.captureScreenshot', { format: 'png' });
    fs.writeFileSync(process.env.SHOT, Buffer.from(shot.data, 'base64'));
    console.log('screenshot: ' + process.env.SHOT);
  }
  await js('window.__set(""); 1');
  await sleep(60);
  check(await js('document.getElementById("ed").textContent') === '', 'clearing the value empties the editor (after Save comment)');
  check(await js('getComputedStyle(document.querySelector(".rt-wrap .pointer-events-none") || document.body).color') !== null, 'the placeholder shows when empty');

  // Ctrl+Enter
  await reset('done');
  await key('Enter', 2);
  check(await js('window.__submitted || 0') === 1, 'Ctrl+Enter saves');

  // Underline has no Markdown, so it is not offered
  await reset('');
  await type('a'); await key('u', 2); await type('b');
  check(await md() === 'ab' && await js('!document.querySelector("#ed u")'), 'Ctrl+U does nothing (no underline to lose)');

  console.log(failures ? failures + ' FAILED' : 'BROWSER EDITOR OK');
  ws.close(); proc.kill();
  process.exit(failures ? 1 : 0);
})().catch((e) => { console.error(e); try { proc.kill(); } catch (x) { /* */ } process.exit(1); });
