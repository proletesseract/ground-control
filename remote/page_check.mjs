// The remote page's browser check: drives the phone page in a headless
// Chromium over the DevTools protocol, with Node's own WebSocket and fetch
// (no npm). Run by remote/check.py, which starts the demo server, an
// unpaired live server and the browser, and reads this script's stdout:
//
//     node remote/page_check.mjs <base-url> <devtools-ws-url> <run-folder> \
//         <live-base-url> <live-pairing-code> <hostile-turns.json>
//
// The JSON file holds hostile agent turns check.py built with the producer
// (remote/demo.py's agent_turn): {"xss": [turn, ...], "forged": [turn, ...]}.
// The markdown scenarios splice them into one demo task's /api/task answer
// over CDP (Fetch), so the page draws them; no product file holds them.
//
// Stdout: `PLAN <n>` first (every check this script declares), then one
// `PASS <name>` or `FAIL <name>: <why>` per check and `# ...` notes. A
// scenario that crashes reports its unreached checks as FAIL, so a check
// that did not run never reads as one that passed.
import { readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

const [BASE, WS_URL, OUT, LIVE, CODE, HOSTILE] = process.argv.slice(2);
if (!BASE || !WS_URL || !OUT || !LIVE || !CODE || !HOSTILE) {
  console.error('usage: node page_check.mjs <base-url> <devtools-ws-url> <run-folder> <live-base-url> <live-pairing-code> <hostile-turns.json>');
  process.exit(2);
}
const GATE = 'GC2-042-gate-demo', CLOCK = 'CT-007-binance-clock', CHECKIN = 'PLAT-009-check-in';
const POLL_IDLE_MS = 4600;   // more than two task polls (2 s each)
const sleep = ms => new Promise(r => setTimeout(r, ms));

// ---- CDP ------------------------------------------------------------------
class CDP {
  constructor(url) { this.url = url; this.id = 0; this.pending = new Map(); this.listeners = new Set(); }
  open() {
    return new Promise((resolve, reject) => {
      this.ws = new WebSocket(this.url);
      this.ws.onopen = () => resolve();
      this.ws.onerror = () => reject(new Error('cannot open the DevTools socket ' + this.url));
      this.ws.onclose = () => {
        for (const p of this.pending.values()) p.reject(new Error('DevTools socket closed during ' + p.method));
        this.pending.clear();
      };
      this.ws.onmessage = m => {
        const msg = JSON.parse(m.data);
        if (msg.id) {
          const p = this.pending.get(msg.id);
          if (!p) return;
          this.pending.delete(msg.id); clearTimeout(p.timer);
          msg.error ? p.reject(new Error(`${p.method}: ${msg.error.message}`)) : p.resolve(msg.result);
        } else for (const l of [...this.listeners]) l(msg);
      };
    });
  }
  send(method, params = {}, sessionId) {
    const id = ++this.id;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => { this.pending.delete(id); reject(new Error(method + ': no answer in 30 s')); }, 30000);
      this.pending.set(id, { resolve, reject, method, timer });
      this.ws.send(JSON.stringify(sessionId ? { id, method, params, sessionId } : { id, method, params }));
    });
  }
}

// Injected before the page's own script on every document: a speech stub
// that records what would be read aloud, and a few query helpers.
const PRELUDE = `(() => {
  window.__spoken = [];
  const synth = { speaking: false, pending: false, paused: false,
    // One entry per reading: a reply read in parts (its text, then each
    // option) is joined back into one entry. window.__speechMs slows each
    // part down for the follow-the-voice checks.
    speak(u) {
      if (u.gcPart > 0 && window.__spoken.length) window.__spoken[window.__spoken.length - 1] += ' ' + String(u.text);
      else window.__spoken.push(String(u.text));
      this.speaking = true;
      setTimeout(() => { if (u.onstart) u.onstart({}); }, 0);
      setTimeout(() => { this.speaking = false; if (u.onend) u.onend({}); }, window.__speechMs || 30); },
    cancel() {}, resume() {}, pause() {}, getVoices() { return []; },
    addEventListener() {}, removeEventListener() {} };
  Object.defineProperty(window, 'speechSynthesis', { value: synth, configurable: true });
  window.SpeechSynthesisUtterance = class { constructor(text) { this.text = text; } };
  const vis = n => !!n && n.getClientRects().length > 0 && getComputedStyle(n).visibility !== 'hidden';
  window.__t = {
    vis, q: s => document.querySelector(s), qa: s => [...document.querySelectorAll(s)],
    btn: (label, root) => [...(root || document).querySelectorAll('button')]
      .find(b => b.textContent.trim() === label && vis(b)),
    minFont(root) {
      let min = Infinity, at = '';
      const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
      while (w.nextNode()) {
        const n = w.currentNode, e = n.parentElement;
        if (!n.textContent.trim() || !vis(e)) continue;
        const f = parseFloat(getComputedStyle(e).fontSize);
        if (f < min) { min = f; at = e.tagName.toLowerCase() + '.' + e.className + ' "' + n.textContent.trim().slice(0, 30) + '"'; }
      }
      return { min, at };
    },
  };
})();`;

let cdp, sid;
const posts = [];   // every POST the page made: its path
const queueGets = new Set();
let queueLoads = 0;   // /api/queue answers the page has received
const send = (method, params) => cdp.send(method, params, sid);
function waitEvent(method, ms) {
  return new Promise((resolve, reject) => {
    const l = msg => { if (msg.method === method && msg.sessionId === sid) { cdp.listeners.delete(l); clearTimeout(t); resolve(msg.params); } };
    const t = setTimeout(() => { cdp.listeners.delete(l); reject(new Error(method + ' not seen in ' + ms + ' ms')); }, ms);
    cdp.listeners.add(l);
  });
}
async function ev(expression) {
  const r = await send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
  if (r.exceptionDetails) {
    throw new Error('in page: ' + ((r.exceptionDetails.exception && r.exceptionDetails.exception.description) || r.exceptionDetails.text));
  }
  return r.result.value;
}
// Polls a page expression until it is truthy; returns its value, or null on timeout.
async function waitFor(expression, ms = 8000) {
  const end = Date.now() + ms;
  for (;;) {
    const v = await ev(expression);
    if (v) return v;
    if (Date.now() > end) return null;
    await sleep(100);
  }
}
async function navigate(url) {
  const loaded = waitEvent('Page.loadEventFired', 15000);
  loaded.catch(() => {});   // if the navigate itself fails, that error is the one reported
  await send('Page.navigate', { url });
  await loaded;
}
async function setViewport(height) {
  await send('Emulation.setDeviceMetricsOverride', { width: 412, height, deviceScaleFactor: 2, mobile: true });
}
async function shot(name) {
  const { data } = await send('Page.captureScreenshot', { format: 'png' });
  writeFileSync(join(OUT, name + '.png'), Buffer.from(data, 'base64'));
}
async function typeText(text) {
  await ev(`document.getElementById('box').focus()`);
  await send('Input.insertText', { text });
}
async function pressEnter() {
  const key = { key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13, nativeVirtualKeyCode: 13 };
  await send('Input.dispatchKeyEvent', { type: 'keyDown', text: '\r', unmodifiedText: '\r', ...key });
  await send('Input.dispatchKeyEvent', { type: 'keyUp', ...key });
}

// ---- the demo's API, from outside the page ---------------------------------
async function api(path, body) {
  const r = await fetch(BASE + path, body === undefined ? { cache: 'no-store' } : {
    method: 'POST', body: JSON.stringify(body),
    headers: { 'Content-Type': 'application/json', 'X-GC-Remote': '1' } });
  let data = null;
  try { data = await r.json(); } catch {}
  return { status: r.status, data };
}
const taskApi = async slug => (await api('/api/task/' + slug)).data;
async function waitServer(slug, pred, ms = 12000) {
  const end = Date.now() + ms;
  for (;;) {
    const v = await taskApi(slug);
    if (pred(v)) return v;
    if (Date.now() > end) return null;
    await sleep(200);
  }
}

// ---- page moves -------------------------------------------------------------
// A reset demo and a freshly loaded page; `clean` also empties localStorage
// first (drafts, sent copies, voice and autoplay settings).
async function fresh(clean) {
  await api('/api/demo', { reset: true });
  await navigate(BASE + '/');
  if (clean) { await ev('localStorage.clear()'); await navigate(BASE + '/'); }
  posts.length = 0;
  if (!await waitFor(`__t.qa('#queue .row').length >= 3`)) throw new Error('the queue never listed the three tasks');
}
async function openTask(slug, from = '#queue') {
  await ev(`__t.q('${from} [data-task="${slug}"]').click()`);
  if (!await waitFor(`!__t.q('#chat-view').hidden && __t.q('#chat-meta').textContent.includes('${slug}')`)) {
    throw new Error('opening ' + slug + ' never rendered it');
  }
}
// The lists keep their old rows until the next /api/queue answer renders,
// so a list move waits for that answer, then for the page to render it.
async function listsAfter(action) {
  const n = queueLoads;
  await ev(action);
  const end = Date.now() + 8000;
  while (queueLoads <= n) {
    if (Date.now() > end) throw new Error('the lists were never re-polled');
    await sleep(50);
  }
  await sleep(150);
  if (!await waitFor(`!__t.q('#queue-view').hidden && __t.q('#queue').children.length > 0`)) throw new Error('the lists never rendered');
}
const back = () => listsAfter(`__t.q('#back').click()`);
const agentCount = () => ev(`__t.qa('#turns .turn.agent').length`);
// A lock-in through the page (Pick this, then Lock it in), then the fake
// session's next reply, on the server and on the page.
async function lockinAndWait(slug, n) {
  const before = await agentCount();
  await ev(`__t.q('#turns .opt[data-n="${n}"] .pick').click()`);
  if (!await waitFor(`__t.q('#sheet.on') && __t.btn('Lock it in', __t.q('#sheet'))`)) throw new Error('no lock-in sheet');
  await ev(`__t.btn('Lock it in', __t.q('#sheet')).click()`);
  if (!await waitFor(`__t.qa('#turns .turn.agent').length > ${before}`, 12000)) throw new Error('no reply after lock-in ' + n);
}
async function settings(button) {
  await ev(`__t.q('#settings').click()`);
  if (!await waitFor(`__t.q('#sheet.on #${button}')`)) throw new Error('no ' + button + ' in Settings');
  await ev(`__t.q('#${button}').click()`);
  await ev(`__t.btn('Close', __t.q('#sheet')).click()`);
}
// Extra agent turns spliced into one task's /api/task answers, just before
// its last (live) turn, for as long as body runs: the page draws them as
// that task's history, and its live options stay where they were.
async function withTurns(slug, extra, body) {
  const paused = async msg => {
    if (msg.method !== 'Fetch.requestPaused' || msg.sessionId !== sid) return;
    const p = msg.params;
    try {
      const r = await send('Fetch.getResponseBody', { requestId: p.requestId });
      const v = JSON.parse(r.base64Encoded ? Buffer.from(r.body, 'base64').toString('utf8') : r.body);
      v.turns.splice(Math.max(v.turns.length - 1, 0), 0, ...extra);
      await send('Fetch.fulfillRequest', { requestId: p.requestId, responseCode: p.responseStatusCode,
        responseHeaders: p.responseHeaders.filter(h => h.name.toLowerCase() !== 'content-length'),
        body: Buffer.from(JSON.stringify(v), 'utf8').toString('base64') });
    } catch (e) {
      console.log('# splicing turns into ' + slug + ' failed: ' + e.message);
      try { await send('Fetch.continueRequest', { requestId: p.requestId }); } catch {}
    }
  };
  cdp.listeners.add(paused);
  await send('Fetch.enable', { patterns: [{ urlPattern: '*/api/task/' + slug + '*', requestStage: 'Response' }] });
  try { await body(); } finally { cdp.listeners.delete(paused); await send('Fetch.disable'); }
}
const bubbleOf = id => `__t.q('#turns .turn.agent[data-turn="${id}"]')`;
async function failureSetup(slug, failure, text) {
  await fresh(true);
  await openTask(slug);
  await typeText(text);
  await api('/api/demo', { next: failure });
  await ev(`__t.q('#send').click()`);
}

// ---- checks -------------------------------------------------------------------
const scenarios = [];
const scenario = (title, names, body) => scenarios.push({ title, names, body });
const counts = { pass: 0, fail: 0 };
function report(name, ok, why) {
  ok ? counts.pass++ : counts.fail++;
  console.log(ok ? 'PASS ' + name : `FAIL ${name}: ${why || 'false'}`);
}

scenario('queue', ['demo banner is visible', 'queue lists the three waiting tasks', 'queue text is at least 15px'], async ck => {
  await fresh(true);
  ck('demo banner is visible', await ev(`__t.vis(__t.q('#banner')) && __t.q('#banner').textContent.includes('Demo: replies are fake')`));
  const rows = await ev(`__t.qa('#queue .row').map(r => r.dataset.task)`);
  ck('queue lists the three waiting tasks', rows.length === 3 && [GATE, CLOCK, CHECKIN].every(s => rows.includes(s)), JSON.stringify(rows));
  const f = await ev(`__t.minFont(document.body)`);
  ck('queue text is at least 15px', f.min >= 15, `${f.min}px at ${f.at}`);
});

scenario('compose', ['Enter adds a newline and never sends', 'a draft survives leaving and reopening a task',
  'no Close while waiting', 'keyboard proxy (real phone unconfirmed)'], async ck => {
  await fresh(true);
  await openTask(CHECKIN);
  await typeText('first line');
  await pressEnter();
  await typeText('second line');
  await sleep(800);
  const value = await ev(`__t.q('#box').value`);
  const sent = posts.filter(p => p === '/api/send' || p === '/api/lockin');
  ck('Enter adds a newline and never sends', value === 'first line\nsecond line' && !sent.length
    && !(await ev(`__t.qa('#turns .turn.you').length`)), `box ${JSON.stringify(value)}, posts ${JSON.stringify(sent)}`);
  await back();
  await openTask(CHECKIN);
  const again = await ev(`__t.q('#box').value`);
  ck('a draft survives leaving and reopening a task', again === 'first line\nsecond line', JSON.stringify(again));
  ck('no Close while waiting', await ev(`!__t.q('#close') && !__t.q('[data-close]')`), 'Close is shown');
  // Keyboard proxy: while Craig types, polls must not touch the chat view's
  // DOM (a re-render there drops the phone keyboard).
  await typeText(' more');
  await sleep(300);
  await ev(`(() => {
    const box = document.getElementById('box');
    window.__boxRef = box; window.__muts = [];
    window.__mo = new MutationObserver(list => { for (const m of list) if (m.target !== box && !box.contains(m.target))
      __muts.push(m.type + ' on ' + (m.target.id || m.target.className || m.target.nodeName) + (m.attributeName ? ' [' + m.attributeName + ']' : '')); });
    __mo.observe(document.getElementById('chat-view'), { subtree: true, childList: true, attributes: true, characterData: true });
  })()`);
  await sleep(POLL_IDLE_MS);
  const k = await ev(`(() => { __mo.disconnect(); return { focus: document.activeElement === __boxRef,
    same: document.getElementById('box') === __boxRef, muts: __muts.slice(0, 5), n: __muts.length }; })()`);
  ck('keyboard proxy (real phone unconfirmed)', k.focus && k.same && k.n === 0,
    `focus kept ${k.focus}, same node ${k.same}, ${k.n} mutation(s) ${JSON.stringify(k.muts)}`);
  await shot('compose');
});

scenario('options, lock-in, scroll, desk', ['recommended option is first', 'every live option shows title and byline at once',
  'option rows start collapsed', 'tapping an option row reveals its detail', 'option expansion survives a poll and a re-render',
  'each option row has its own Pick this', 'chat text is at least 15px', 'Pick this opens a sheet with the API line',
  'Lock it in sends the lock-in', 'the lock-in bubble shows the option title once', 'opening a task scrolls to the latest agent reply top',
  'polling never moves the scroll', 'the gate leaves "Waiting for you" after its last answer', 'desk line reads "1 waiting at the desk"',
  'desk row opens read-only', 'a read-only view ends with "Back to the list"'], async ck => {
  await fresh(true);
  // Autoplay off: following the voice (D17) moves the scroll on purpose,
  // and this scenario measures where a task OPENS.
  await settings('set-autoplay');
  await openTask(GATE);
  await waitFor(`__t.qa('#turns .opt').length`);
  const opts = (await taskApi(GATE)).turns.at(-1).options;
  const rec = opts.find(o => o.recommended);
  const rows = await ev(`__t.qa('#turns .opt').map(o => ({ n: o.dataset.n, r: o.classList.contains('r'),
    tag: !!o.querySelector('.optx .tag'), title: o.querySelector('.optx b').textContent,
    by: o.querySelector('.by') ? [...o.querySelector('.by').childNodes].filter(n => n.nodeType === 3).map(n => n.textContent).join('') : null,
    shown: __t.vis(o.querySelector('.optx b')) && __t.vis(o.querySelector('.by')),
    exp: o.querySelector('.optx').getAttribute('aria-expanded'), hidden: o.querySelector('.detail').hidden && !__t.vis(o.querySelector('.detail')),
    picks: o.querySelectorAll('button.pick').length, enabled: [...o.querySelectorAll('button.pick')].every(b => !b.disabled) }))`);
  ck('recommended option is first', rows[0] && rows[0].n === rec.n && rows[0].r && rows[0].tag, JSON.stringify(rows.map(r => r.n)));
  ck('every live option shows title and byline at once', rows.length === opts.length && rows.every(r => {
    const o = opts.find(x => x.n === r.n); return o && r.title === o.title && r.by === o.byline && r.shown; }), JSON.stringify(rows));
  ck('option rows start collapsed', rows.every(r => r.exp === 'false' && r.hidden),
    'aria-expanded, detail hidden: ' + JSON.stringify(rows.map(r => [r.exp, r.hidden])));
  await ev(`__t.q('#turns .opt[data-n="2"] .optx').click()`);
  const open = `(() => { const o = __t.q('#turns .opt[data-n="2"]'), aria = o.querySelector('.optx').getAttribute('aria-expanded');
    return { ok: aria === 'true' && __t.vis(o.querySelector('.detail')), aria, shown: __t.vis(o.querySelector('.detail')) }; })()`;
  const tapped = await ev(open);
  ck('tapping an option row reveals its detail', tapped.ok, JSON.stringify(tapped));
  await sleep(POLL_IDLE_MS);
  const afterPoll = await ev(open);
  await back();
  await settings('set-voice');   // voice off and on: each forces a full re-render
  await settings('set-voice');
  await openTask(GATE);
  await waitFor(`__t.qa('#turns .opt').length`);
  const afterRender = await ev(open);
  ck('option expansion survives a poll and a re-render', afterPoll.ok && afterRender.ok,
    `after poll ${JSON.stringify(afterPoll)}, after re-render ${JSON.stringify(afterRender)}`);
  ck('each option row has its own Pick this', rows.every(r => r.picks === 1 && r.enabled), JSON.stringify(rows.map(r => r.picks)));
  const f = await ev(`__t.minFont(document.body)`);
  ck('chat text is at least 15px', f.min >= 15, `${f.min}px at ${f.at}`);

  await ev(`__t.q('#turns .opt[data-n="${rec.n}"] .pick').click()`);
  const mono = await waitFor(`__t.q('#sheet.on .mono') && __t.q('#sheet.on .mono').textContent`);
  ck('Pick this opens a sheet with the API line', mono === rec.line, `sheet ${JSON.stringify(mono)}, API ${JSON.stringify(rec.line)}`);
  const before = await agentCount();
  await ev(`__t.btn('Lock it in', __t.q('#sheet')).click()`);
  const v = await waitServer(GATE, t => t.turns.some(x => x.lockin), 5000);
  ck('Lock it in sends the lock-in', v && posts.includes('/api/lockin') && v.turns.filter(x => x.lockin).length === 1
    && v.turns.find(x => x.lockin).text === rec.line, JSON.stringify(v && v.turns.filter(x => x.from === 'you')));
  const lock = await waitFor(`__t.q('#turns .turn.you.lock') && __t.q('#turns .turn.you.lock').textContent`);
  const times = lock ? lock.split(rec.title).length - 1 : 0;
  ck('the lock-in bubble shows the option title once', times === 1, `${times} times in ${JSON.stringify(lock)}`);
  if (!await waitFor(`__t.qa('#turns .turn.agent').length > ${before}`, 12000)) throw new Error('no reply to the first lock-in');
  await lockinAndWait(GATE, '1');   // question 2 answered: question 3 waits

  // Leave and reopen. The latest agent reply must start at the top. The
  // check only means something when the content from that reply down is
  // taller than #turns (else "scroll to the bottom" passes too), which the
  // demo's short replies never are at full height: the viewport shrinks to
  // a phone with its keyboard up for this check.
  await back();
  await setViewport(560);
  await openTask(GATE);
  await waitFor(`__t.qa('#turns .opts').length`);
  await sleep(300);
  const s = await ev(`(() => { const box = __t.q('#turns'), a = __t.qa('#turns .turn.agent').pop();
    const diff = a.getBoundingClientRect().top - box.getBoundingClientRect().top;
    return { diff, sh: box.scrollHeight, ch: box.clientHeight, below: box.scrollHeight - (diff + box.scrollTop) }; })()`);
  const meaningful = s.sh > s.ch && s.below > s.ch + 10;
  ck('opening a task scrolls to the latest agent reply top', meaningful && Math.abs(s.diff) <= 10,
    meaningful ? `reply top is ${Math.round(s.diff)}px from #turns top` : `not meaningful: ${JSON.stringify(s)}`);
  const pos = await ev(`(() => { const b = __t.q('#turns'); b.scrollTop = Math.floor((b.scrollHeight - b.clientHeight) / 3); return b.scrollTop; })()`);
  await sleep(POLL_IDLE_MS);
  const pos2 = await ev(`__t.q('#turns').scrollTop`);
  ck('polling never moves the scroll', pos > 0 && pos2 === pos, `set ${pos}, after polls ${pos2}`);
  await setViewport(915);
  await shot('options-scroll');

  await lockinAndWait(GATE, '1');   // the last answer: the gate now waits at the desk
  await back();
  const q = await ev(`({ rows: __t.qa('#queue > .row').map(r => r.dataset.task), desk: __t.q('#deskline') && __t.q('#deskline').textContent })`);
  ck('the gate leaves "Waiting for you" after its last answer', !q.rows.includes(GATE), JSON.stringify(q.rows));
  ck('desk line reads "1 waiting at the desk"', !!q.desk && q.desk.startsWith('1 waiting at the desk'), JSON.stringify(q.desk));
  await listsAfter(`__t.q('#deskline').click()`);
  const deskRow = await ev(`!!__t.q('#queue .row[data-task="${GATE}"]')`);
  let ro = null;
  if (deskRow) {
    await openTask(GATE);
    ro = await ev(`({ compose: __t.q('#compose').hidden && !__t.vis(__t.q('#box')), close: !__t.q('#close'),
      back: !!__t.q('#back-bottom') && __t.q('#turns').lastElementChild === __t.q('#back-bottom') && __t.q('#back-bottom').textContent === 'Back to the list' })`);
  }
  ck('desk row opens read-only', deskRow && ro.compose && ro.close, `desk row ${deskRow}, ${JSON.stringify(ro)}`);
  ck('a read-only view ends with "Back to the list"', !!ro && ro.back, JSON.stringify(ro));
  await shot('desk');
});

scenario('race', ['the race: a stale lock-in gets "The session moved on"', 'the race: the server holds one lock-in, for question 1',
  'stale wait keeps the user informed: nothing was locked in'], async ck => {
  await fresh(true);
  await openTask(GATE);
  await waitFor(`__t.qa('#turns .opt').length`);
  await ev(`__t.q('#turns .opt[data-n="1"] .pick').click()`);
  if (!await waitFor(`__t.q('#sheet.on .mono')`)) throw new Error('no lock-in sheet');
  const tv = await taskApi(GATE), wait = tv.wait;
  const line = tv.turns.filter(x => x.options).pop().options.find(o => o.n === '1').line;
  await api('/api/lockin', { task: GATE, wait, option: '1', line });
  const v = await waitServer(GATE, t => t.state === 'waiting' && t.wait !== wait);
  if (!v) throw new Error('question 2 never arrived on the server');
  if (!await waitFor(`__t.qa('#turns .turn.agent').pop().textContent.includes('Second:')`, 6000)) throw new Error('the page never polled question 2');
  await ev(`__t.btn('Lock it in', __t.q('#sheet')).click()`);
  const head = await waitFor(`__t.q('#sheet.on h2') && __t.q('#sheet.on h2').textContent === 'The session moved on' && __t.q('#sheet').textContent`);
  ck('the race: a stale lock-in gets "The session moved on"', !!head, 'no such sheet');
  await sleep(500);
  const locks = (await taskApi(GATE)).turns.filter(t => t.from === 'you');
  ck('the race: the server holds one lock-in, for question 1', locks.length === 1 && locks[0].lockin && locks[0].lockin.n === '1'
    && locks[0].text === 'LOCK-IN from the phone: option 1 — Fix it now', JSON.stringify(locks));
  ck('stale wait keeps the user informed: nothing was locked in', !!head && head.includes('Nothing was locked in'), JSON.stringify(head));
  await shot('race');
});

scenario('failure screens', ['unreachable: sheet "Can\'t reach the desktop" and the text kept', 'unreachable: Try again resends',
  'stale wait (text): "The session moved on" and the text kept', 'session ended: no sheet', 'session ended: shown exactly once',
  'session ended: the text is back in the box', 'not picked up: note after about 8 s', 'not picked up: the text is restorable'], async ck => {
  await failureSetup(CLOCK, 'unreachable', 'try this');
  const u = await waitFor(`__t.q('#sheet.on h2') && __t.q('#sheet.on h2').textContent === "Can't reach the desktop" && !!__t.btn('Try again', __t.q('#sheet'))`);
  ck('unreachable: sheet "Can\'t reach the desktop" and the text kept', u && await ev(`__t.q('#box').value`) === 'try this', 'no sheet, or the box lost the text');
  const n = posts.filter(p => p === '/api/send').length;
  if (u) await ev(`__t.btn('Try again', __t.q('#sheet')).click()`);
  const resent = await waitServer(CLOCK, t => t.turns.some(x => x.from === 'you' && x.text === 'try this'), 5000);
  ck('unreachable: Try again resends', !!resent && posts.filter(p => p === '/api/send').length === n + 1, `server turn ${!!resent}`);
  await shot('failure-unreachable');

  // Stale wait for text: the desk answers between two polls. Polling is
  // frozen for the moment so the page still holds the old wait.
  await fresh(true);
  await openTask(CLOCK);
  await typeText('my phone answer');
  await ev(`(() => { pollGen++; clearTimeout(pollTimer); })()`);
  const w = (await taskApi(CLOCK)).wait;
  await api('/api/send', { task: CLOCK, wait: w, text: 'answered at the desk' });
  await ev(`__t.q('#send').click()`);
  const st = await waitFor(`__t.q('#sheet.on h2') && __t.q('#sheet.on h2').textContent === 'The session moved on'`);
  ck('stale wait (text): "The session moved on" and the text kept', st && await ev(`__t.q('#box').value`) === 'my phone answer', 'no sheet, or the box lost the text');
  await shot('failure-stale');

  await failureSetup(CLOCK, 'session_ended', 'ended text');
  await waitFor(`document.body.innerText.includes('This session has ended')`);
  await sleep(600);
  const e = await ev(`({ sheet: !!__t.q('.sheet.on'), n: __t.qa('#app *').filter(x => x.textContent.includes('This session has ended')
    && ![...x.children].some(c => c.textContent.includes('This session has ended'))).length, box: __t.q('#box').value })`);
  ck('session ended: no sheet', !e.sheet, 'a sheet is open');
  ck('session ended: shown exactly once', e.n === 1, `${e.n} elements`);
  ck('session ended: the text is back in the box', e.box === 'ended text', JSON.stringify(e.box));
  await shot('failure-ended');

  await failureSetup(CLOCK, 'not_picked_up', 'stuck text');
  const t0 = Date.now();
  if (!await waitFor(`__t.q('#box').value === ''`, 3000)) throw new Error('the box was not emptied by a delivered send');
  const note = await waitFor(`document.body.innerText.includes('Delivered, but not picked up yet')`, 14000);
  const secs = (Date.now() - t0) / 1000;
  ck('not picked up: note after about 8 s', note && secs >= 6 && secs <= 13, `note ${!!note} after ${secs.toFixed(1)} s`);
  const restored = await ev(`__t.q('#box').value`);
  let viaButton = null;
  if (await ev(`!!__t.btn('Put my text back in the box')`)) {
    await ev(`__t.q('#box').value = ''; __t.btn('Put my text back in the box').click(); __t.q('#box').value`).then(x => { viaButton = x; });
  }
  ck('not picked up: the text is restorable', restored === 'stuck text' && viaButton === 'stuck text',
    `box ${JSON.stringify(restored)}, after the button ${JSON.stringify(viaButton)}`);
  await shot('failure-not-picked-up');
});

scenario('voice', ['autoplay: opening a waiting task speaks once, options included, recommended first',
  'autoplay: polling does not speak again', 'autoplay: a re-render on the same wait does not speak again',
  'autoplay: a new waiting reply is spoken once more',
  'autoplay off: opening a task speaks nothing', 'Listen still speaks with autoplay off', 'voice off hides the Listen buttons'], async ck => {
  await fresh(true);
  await openTask(CLOCK);
  await waitFor(`__t.qa('#turns .opt').length`);
  await sleep(300);
  const v = await taskApi(CLOCK), turn = v.turns.at(-1);
  const said = await ev('window.__spoken.slice()');
  const s0 = said[0] || '', rec = turn.options.find(o => o.recommended), other = turn.options.find(o => !o.recommended);
  ck('autoplay: opening a waiting task speaks once, options included, recommended first', said.length === 1 && s0.includes(turn.say)
    && turn.options.every(o => s0.includes(o.title) && s0.includes(o.byline)) && s0.indexOf(rec.title) < s0.indexOf(other.title), JSON.stringify(said));
  await sleep(POLL_IDLE_MS);
  const n1 = await ev('window.__spoken.length');
  ck('autoplay: polling does not speak again', n1 === 1, `${n1} utterances`);
  // Critique r2 finding 3: the renderedKey early return hides the once-per-wait
  // guard from polling, so force a full re-render of the same wait.
  await ev(`renderedKey = ''; renderTask(last); window.__spoken.length`);
  await sleep(300);
  const nRe = await ev('window.__spoken.length');
  ck('autoplay: a re-render on the same wait does not speak again', nRe === 1, `${nRe} utterances`);
  await typeText('what about other zones?');
  await ev(`__t.q('#send').click()`);
  const two = await waitFor(`__t.qa('#turns .opt').length && window.__spoken.length >= 2 && window.__spoken.length`, 12000);
  await sleep(2500);
  const n2 = await ev('window.__spoken.length'), last = await ev('window.__spoken.at(-1)');
  ck('autoplay: a new waiting reply is spoken once more', two && n2 === 2 && last.includes('Fake reply'), `${n2} utterances, last ${JSON.stringify(last)}`);
  await back();
  await settings('set-autoplay');
  await ev('window.__spoken.length = 0');
  await openTask(CHECKIN);
  await waitFor(`__t.qa('#turns .turn.agent').length`);
  await sleep(1500);
  const n3 = await ev('window.__spoken.length');
  ck('autoplay off: opening a task speaks nothing', n3 === 0, `${n3} utterances`);
  await ev(`__t.q('#turns .spk').click()`);
  const heard = await waitFor(`window.__spoken.length === 1 && window.__spoken[0]`, 3000);
  // The voice reads `say`, the reply without its markdown symbols.
  ck('Listen still speaks with autoplay off', !!heard && heard.includes((await taskApi(CHECKIN)).turns[0].say), JSON.stringify(heard));
  await back();
  await settings('set-voice');
  await openTask(CHECKIN);
  await waitFor(`__t.qa('#turns .turn.agent').length`);
  const spk = await ev(`__t.qa('.spk').length`);
  ck('voice off hides the Listen buttons', spk === 0, `${spk} Listen buttons`);
  await shot('voice-off');
});

scenario('answered and closed', ['answered task stays in the queue under "Not waiting on you"', 'answered task shows Close and the compose footer',
  'Close moves the task to Done', 'a task opened from Done is read-only'], async ck => {
  await fresh(true);
  await openTask(CHECKIN);
  await typeText('go ahead');
  await ev(`__t.q('#send').click()`);
  if (!await waitServer(CHECKIN, t => t.state === 'working' && !t.pending)) throw new Error('no reply on the server');
  await waitFor(`document.body.innerText.includes("The session is working")`, 5000);
  await back();
  const row = await ev(`(() => { const r = __t.q('#queue [data-task="${CHECKIN}"]'), h = __t.qa('#queue h2.sub')[0];
    return { row: !!r, under: !!(r && h && h.textContent.startsWith('Not waiting on you') && (h.compareDocumentPosition(r) & Node.DOCUMENT_POSITION_FOLLOWING)) }; })()`);
  ck('answered task stays in the queue under "Not waiting on you"', row.row && row.under, JSON.stringify(row));
  await openTask(CHECKIN);
  const c = await waitFor(`__t.vis(__t.q('#close')) && ({ footer: !!__t.q('#compose') && __t.vis(__t.q('#compose')) })`);
  ck('answered task shows Close and the compose footer', !!c && c.footer, JSON.stringify(c));
  await listsAfter(`__t.q('#close').click()`);
  const gone = await ev(`__t.qa('#queue .row').length > 0 && !__t.q('#queue [data-task="${CHECKIN}"]')`);
  await listsAfter(`__t.q('#tab-done').click()`);
  const done = await ev(`!!__t.q('#queue [data-task="${CHECKIN}"]')`);
  ck('Close moves the task to Done', !!gone && !!done, `gone from Queue ${!!gone}, in Done ${!!done}`);
  await openTask(CHECKIN);
  const ro = await ev(`({ compose: __t.q('#compose').hidden, close: !__t.q('#close') })`);
  ck('a task opened from Done is read-only', ro.compose && ro.close, JSON.stringify(ro));
  await shot('done');
});

// The build r2 gate fold (D17): Craig's re-try corrections.
scenario('gate fold (D17)', ['message box is marked as no autofill target', 'option rows do not wrap: badge, Pick this and Details one line each',
  'option rows are compact: each at most 96px tall', 'Details sits at the bottom of the row and toggles its label',
  'progress: the gate header says question 1 of 3', 'progress: after a lock-in the status says "You answered 1 of 3"',
  'follow the voice: the option being read ends fully on screen, with the least scroll', 'follow the voice stops after a manual scroll',
  'Close appears at the bottom of an open task as soon as it may be closed', 'Close on a row under "not waiting on you" closes without opening',
  'no toast after a lock-in', 'no Mark as done while the answer is in flight', 'Lock it in stops the reading',
  'the list row\'s Mark as done is a small pill', 'the queue header fits on one line', 'no toast after Mark as done'], async ck => {
  await fresh(true);
  await settings('set-autoplay');   // autoplay off: no speech in the layout checks
  const box = await ev(`(() => { const b = __t.q('#box'); return ['autocomplete', 'data-bwignore', 'data-lpignore', 'data-1p-ignore'].map(a => b.getAttribute(a)); })()`);
  ck('message box is marked as no autofill target', JSON.stringify(box) === JSON.stringify(['off', 'true', 'true', 'true']), JSON.stringify(box));
  await openTask(GATE);
  await waitFor(`__t.qa('#turns .opt').length`);
  const lay = await ev(`(() => {
    const lines = n => { if (!n) return 0; const r = document.createRange(); r.selectNodeContents(n); return new Set([...r.getClientRects()].map(x => Math.round(x.top))).size; };
    return __t.qa('#turns .opt').map(o => ({ n: o.dataset.n, h: Math.round(o.getBoundingClientRect().height),
      badge: lines(o.querySelector('.badge')), pick: lines(o.querySelector('.pick')), more: lines(o.querySelector('.more')),
      title: lines(o.querySelector('.optx b')), last: o.querySelector('.optx').lastElementChild.contains(o.querySelector('.more')) ? 'more' : 'other',
      moreText: (o.querySelector('.more') || {}).textContent }));
  })()`);
  ck('option rows do not wrap: badge, Pick this and Details one line each', lay.every(r => r.badge === 1 && r.pick === 1 && r.more === 1), JSON.stringify(lay));
  ck('option rows are compact: each at most 96px tall', lay.every(r => r.title > 1 || r.h <= 96), JSON.stringify(lay.map(r => [r.n, r.h, r.title])));
  await ev(`__t.q('#turns .opt[data-n="1"] .optx').click()`);
  const toggled = await ev(`__t.q('#turns .opt[data-n="1"] .more').textContent`);
  ck('Details sits at the bottom of the row and toggles its label', lay.every(r => r.last === 'more' && r.moreText === 'Details ▾') && toggled === 'Hide details ▴',
    JSON.stringify({ rows: lay.map(r => [r.last, r.moreText]), toggled }));
  ck('progress: the gate header says question 1 of 3', await ev(`__t.q('#chat-meta').textContent.includes('question 1 of 3')`), await ev(`__t.q('#chat-meta').textContent`));
  await ev(`__t.q('#turns .opt[data-n="1"] .pick').click()`);
  await waitFor(`__t.btn('Lock it in', __t.q('#sheet'))`);
  await ev(`__t.btn('Lock it in', __t.q('#sheet')).click()`);
  // D18: while the answer is with the session, no toast and no Mark as done.
  const flight = [];
  for (let i = 0; i < 12; i++) {
    flight.push(await ev(`({ toast: !__t.q('#toast').hidden, close: !!__t.q('#close'), pending: !!(last && last.pending),
      status: __t.qa('#turns .status').map(x => x.textContent).join(' ') })`));
    await sleep(250);
  }
  ck('no toast after a lock-in', flight.every(f => !f.toast), JSON.stringify(flight.filter(f => f.toast)));
  ck('no Mark as done while the answer is in flight', flight.some(f => f.pending) && flight.every(f => !(f.pending && f.close)),
    JSON.stringify(flight.map(f => [f.pending, f.close])));
  // The status shows between pickup (1.5 s) and the reply (4 s): read it
  // from the samples taken across that window, not after it.
  const said = (flight.find(f => f.status.includes('You answered 1 of 3')) || {}).status;
  ck('progress: after a lock-in the status says "You answered 1 of 3"', !!said && said.includes('Getting question 2'), String(said));
  await back();

  // Follow the voice on a short screen (a phone with its keyboard up), each
  // part slowed so the reading can be watched.
  await fresh(true);
  await setViewport(480);
  try {
    await ev('window.__speechMs = 500');
    await openTask(GATE);
    await waitFor(`__t.qa('#turns .opt').length`);
    await sleep(150);   // the reply text is being read; no option yet
    const geo = `(() => { const b = __t.q('#turns').getBoundingClientRect(), rows = __t.qa('#turns .opt'), r = rows[rows.length - 1].getBoundingClientRect();
      return { top: Math.round(r.top - b.top), bottom: Math.round(b.bottom - r.bottom), st: __t.q('#turns').scrollTop }; })()`;
    const before = await ev(geo);
    await waitFor(`speakingId === null`, 6000);
    const after = await ev(geo);
    ck('follow the voice: the option being read ends fully on screen, with the least scroll',
      before.bottom < 0 && after.bottom >= 0 && after.top >= 0 && after.bottom <= 24 && after.st > before.st,
      `last row before: ${JSON.stringify(before)}, after: ${JSON.stringify(after)} (meaningful only if it started off screen)`);
    await back();
    await openTask(GATE);
    await waitFor(`__t.qa('#turns .opt').length`);
    await sleep(150);
    const stBefore = await ev(`__t.q('#turns').scrollTop`);
    await ev(`__t.q('#turns').scrollTop = ${stBefore + 40}`);   // Craig's thumb, not the page
    await sleep(100);
    const thumb = await ev(`__t.q('#turns').scrollTop`);
    await waitFor(`speakingId === null`, 6000);
    const stAfter = await ev(`__t.q('#turns').scrollTop`);
    ck('follow the voice stops after a manual scroll', thumb !== stBefore && stAfter === thumb, `scrollTop ${stBefore} → thumb ${thumb} → ${stAfter}`);
    await back();
  } finally { await ev('window.__speechMs = 0'); await setViewport(915); }

  await fresh(true);
  await settings('set-autoplay');
  await openTask(CHECKIN);
  await typeText('go ahead');
  await ev(`__t.q('#send').click()`);
  const bottom = await waitFor(`(() => { const c = __t.q('#close'); return c && __t.vis(c) && c.parentElement.id === 'turns' && c === __t.q('#turns').lastElementChild; })()`, 10000);
  ck('Close appears at the bottom of an open task as soon as it may be closed', !!bottom, 'no Close as the last thing in the conversation');
  await back();
  const row = await ev(`!!__t.q('#queue [data-close="${CHECKIN}"]') && __t.q('#chat-view').hidden`);
  await listsAfter(`__t.q('#queue [data-close="${CHECKIN}"]').click()`);
  ck('no toast after Mark as done', await ev(`__t.q('#toast').hidden`), 'a toast is showing: ' + await ev(`__t.q('#toast').textContent`));
  const gone = await ev(`({ queue: !__t.q('#queue [data-task="${CHECKIN}"]'), done: __t.q('#tab-done').textContent, chat: __t.q('#chat-view').hidden })`);
  ck('Close on a row under "not waiting on you" closes without opening', row && gone.queue && gone.done === 'Done (1)' && gone.chat, JSON.stringify({ row, ...gone }));

  // The list row's pill and the queue header (D18): answer Binance, wait for
  // its reply, then measure on the list.
  await openTask(CLOCK);
  await typeText('why B?');
  await ev(`__t.q('#send').click()`);
  if (!await waitServer(CLOCK, t => t.state === 'waiting' && !t.pending)) throw new Error('no Binance reply');
  await back();
  await settings('set-autoplay');   // on again for the next part
  const head = await ev(`(() => {
    const lines = n => { const r = document.createRange(); r.selectNodeContents(n); return new Set([...r.getClientRects()].map(x => Math.round(x.top))).size; };
    return { h1: lines(__t.q('#queue-title')) };
  })()`);
  ck('the queue header fits on one line', head.h1 === 1, JSON.stringify(head));
  // Binance is waiting again: answer it with a lock-in so it has a reply
  // and nothing in flight, which gives it a pill.
  await ev('window.__speechMs = 2000');   // each part of the reading lasts 2 s
  await openTask(CLOCK);
  await waitFor(`__t.qa('#turns .opt').length && window.__spoken.length`);
  const firstReading = await ev('window.__spoken.length');
  await ev(`__t.q('#turns .opt[data-n="B"] .pick').click()`);
  await waitFor(`__t.btn('Lock it in', __t.q('#sheet'))`);
  await ev(`__t.btn('Lock it in', __t.q('#sheet')).click()`);
  const stopped = await waitFor(`speakingId === null`, 1500);
  await sleep(2500);   // past the end of the reading's first part
  const reading = await ev(`window.__spoken[${firstReading - 1}] || ''`);
  await ev('window.__speechMs = 0');
  ck('Lock it in stops the reading', stopped && reading && !reading.includes('Fix these 9 trades by hand'), JSON.stringify({ stopped, reading }));
  if (!await waitServer(CLOCK, t => t.state === 'working' && !t.pending)) throw new Error('no Binance ack');
  await back();
  const pill = await ev(`(() => { const p = __t.q('#queue [data-close="${CLOCK}"]'), m = __t.q('#queue [data-task="${CLOCK}"] .meta');
    const lines = n => { const r = document.createRange(); r.selectNodeContents(n); return new Set([...r.getClientRects()].map(x => Math.round(x.top))).size; };
    const line = __t.q('#queue [data-task="${CLOCK}"] > span:not(.meta)');
    return p && { pill: Math.round(p.getBoundingClientRect().height), meta: lines(m), text: p.textContent,
      overlap: Math.round(p.getBoundingClientRect().bottom - line.getBoundingClientRect().top) }; })()`);
  ck('the list row\'s Mark as done is a small pill', !!pill && pill.pill <= 48 && pill.text === 'Mark as done' && pill.meta === 1 && pill.overlap <= 0,
    JSON.stringify(pill));
  await shot('gate-fold');
});

// Slice 2's keyboard filter (D20), which the demo now applies too: a refused
// message is an error toast with the reason in words, and nothing is lost.
scenario('refusals', ['refusal: "/exit" gets the "can\'t start with /" toast', 'refusal: "/exit" stays in the box',
  'refusal: "/exit" adds no "you" bubble', 'refusal: a faked lock-in line gets the lock-in toast',
  'refusal: the faked lock-in text stays in the box, no bubble', 'refusal: a normal message afterwards still sends'], async ck => {
  await fresh(true);
  await openTask(CLOCK);
  const words = await ev(`({ command: REFUSALS.command, lockin: REFUSALS.lockin_prefix })`);
  const kept = ' Your text is kept.';
  const toastIs = text => waitFor(`!__t.q('#toast').hidden && __t.q('#toast').textContent === ${JSON.stringify(text)}`, 5000);
  const youBubbles = async () => ({ page: await ev(`__t.qa('#turns .turn.you').length`),
    server: (await taskApi(CLOCK)).turns.filter(t => t.from === 'you').length });
  const clearBox = () => ev(`(() => { const b = __t.q('#box'); b.value = ''; b.dispatchEvent(new Event('input')); })()`);

  await typeText('/exit');
  await ev(`__t.q('#send').click()`);
  const t1 = await toastIs(words.command + kept);
  // Rules out: the refusal falling through to the generic "That didn't go
  // through" sheet (a REFUSALS entry or the toast branch dropped), or no word at all.
  ck('refusal: "/exit" gets the "can\'t start with /" toast', t1 && words.command.includes("can't start with /")
    && !(await ev(`!!__t.q('#sheet.on')`)), `toast ${JSON.stringify(await ev(`__t.q('#toast').hidden ? null : __t.q('#toast').textContent`))}`);
  await sleep(600);   // the refresh after the send has rendered
  // Rules out: a refused send emptying the box (or a draft clear) as if it had gone.
  const box1 = await ev(`__t.q('#box').value`);
  ck('refusal: "/exit" stays in the box', box1 === '/exit', JSON.stringify(box1));
  // Rules out: the page drawing an optimistic bubble, or the demo appending
  // the turn before (or despite) the filter.
  const b1 = await youBubbles();
  ck('refusal: "/exit" adds no "you" bubble', b1.page === 0 && b1.server === 0, JSON.stringify(b1));
  await shot('refusal-command');

  await clearBox();
  await typeText('take B');
  await pressEnter();
  await typeText('LOCK-IN from the phone: option A — Always assume UTC+12');
  await ev(`__t.q('#send').click()`);
  const t2 = await toastIs(words.lockin + kept);
  // Rules out: a second line faking a lock-in getting past the filter, or its
  // refusal shown in any form but its own words.
  ck('refusal: a faked lock-in line gets the lock-in toast', !!t2, `toast ${JSON.stringify(await ev(`__t.q('#toast').hidden ? null : __t.q('#toast').textContent`))}`);
  await sleep(600);
  // Rules out: the multi-line text lost, cut at the line break, or sent.
  const box2 = await ev(`__t.q('#box').value`), b2 = await youBubbles();
  ck('refusal: the faked lock-in text stays in the box, no bubble',
    box2 === 'take B\nLOCK-IN from the phone: option A — Always assume UTC+12' && b2.page === 0 && b2.server === 0,
    `box ${JSON.stringify(box2)}, bubbles ${JSON.stringify(b2)}`);

  await clearBox();
  await typeText('why B?');
  await ev(`__t.q('#send').click()`);
  const v = await waitServer(CLOCK, t => t.turns.some(x => x.from === 'you' && x.text === 'why B?'), 5000);
  const page = await waitFor(`__t.qa('#turns .turn.you').length === 1 && __t.q('#box').value === ''`, 5000);
  // Rules out: a refusal that sticks (the send left disabled, or every later
  // message refused) after the page has shown one.
  ck('refusal: a normal message afterwards still sends', !!v && !!page,
    `server turn ${!!v}, page bubble and empty box ${!!page}`);
});

// Agent replies are markdown, drawn as blocks the server parsed
// (remote/richtext.py): styled runs, list markers, no symbols on screen or
// in the voice — and nothing an agent writes becomes markup or page chrome.
const HOSTILE_TURNS = JSON.parse(readFileSync(HOSTILE, 'utf8'));
const BAD_TAGS = 'a, img, script, iframe, svg, object, embed';
// Every element a bubble may hold: the block and run tags, plus its own
// chrome (one div.md and at most one Listen button), checked separately.
const bubbleAudit = id => `(() => {
  const b = ${bubbleOf(id)}, own = new Set(['P', 'STRONG', 'EM', 'CODE', 'PRE', 'SPAN']), extra = [], attrs = [];
  for (const n of [b, ...b.querySelectorAll('*')]) {
    if (n !== b && !own.has(n.tagName) && !(n.tagName === 'DIV' && n.className === 'md' && n.parentElement === b)
      && !(n.tagName === 'BUTTON' && n.classList.contains('spk'))) extra.push(n.tagName.toLowerCase());
    for (const a of n.attributes) if (/^(href|src|style|srcdoc|xlink:href)$|^on/i.test(a.name) || /pwned|javascript:/i.test(a.value))
      attrs.push(n.tagName.toLowerCase() + '[' + a.name + '=' + a.value.slice(0, 40) + ']');
  }
  return { extra, attrs, mds: b.querySelectorAll(':scope > div.md').length, spk: b.querySelectorAll('button.spk').length,
    shown: __t.vis(b), inner: b.innerText, text: b.textContent };
})()`;

scenario('markdown: the check-in reply', ['markdown: the check-in reply shows no ##, ** or backtick',
  'markdown: bold, italic and code show as strong, em and code', 'markdown: the numbered list shows 1. and 2.',
  'markdown: the voice reads the reply without its symbols'], async ck => {
  await fresh(true);   // autoplay on: the waiting check-in is read on opening
  await openTask(CHECKIN);
  const turn = (await taskApi(CHECKIN)).turns[0];
  if (!await waitFor(`!!${bubbleOf(turn.id)}`)) throw new Error('the check-in reply was never drawn');
  const r = await ev(`(() => { const b = ${bubbleOf(turn.id)}, all = s => [...b.querySelectorAll(s)].map(x => x.textContent);
    return { text: b.textContent, inner: b.innerText, strong: all('strong'), em: all('em'), code: all('code') }; })()`);
  // Rules out: the reply drawn as its raw markdown (text instead of blocks).
  ck('markdown: the check-in reply shows no ##, ** or backtick', !/##|\*\*|`/.test(r.text) && r.text.includes('Plan r1: the backup job'),
    JSON.stringify(r.text));
  // Rules out: runs flattened to plain text, or a style drawn with the wrong tag.
  ck('markdown: bold, italic and code show as strong, em and code', r.strong.includes('nightly backups') && r.em.includes('cron')
    && r.code.includes('backup.sh'), JSON.stringify({ strong: r.strong, em: r.em, code: r.code }));
  // Rules out: the item's number (n) dropped, or every item drawn as a bullet.
  ck('markdown: the numbered list shows 1. and 2.', /1\.\s*Look at/.test(r.inner) && /2\.\s*Read/.test(r.inner), JSON.stringify(r.inner));
  let said = await waitFor(`window.__spoken.length && window.__spoken[0]`, 3000);
  if (!said) {   // not read on opening: press Listen
    await ev(`${bubbleOf(turn.id)}.querySelector('.spk').click()`);
    said = await waitFor(`window.__spoken.length && window.__spoken[0]`, 3000);
  }
  // Rules out: the voice reading the raw text ("hash hash", "star star").
  ck('markdown: the voice reads the reply without its symbols', !!said && !/[#*`]/.test(said) && said.includes('nightly backups'),
    JSON.stringify(said));
  await shot('markdown-checkin');
});

scenario('markdown: hostile replies', ['xss: hostile replies add no element beyond p, strong, em, code, pre, span',
  'xss: no agent-controlled attribute (href, src, style, on*) in a bubble', 'xss: no new a, img, script, iframe or svg on the page',
  'xss: no payload ran', 'xss: the hostile text shows as text', 'xss: a link shows its label and its target as text, not a link'], async ck => {
  await fresh(true);
  await settings('set-autoplay');
  await openTask(CLOCK);
  await waitFor(`__t.qa('#turns .opt').length`);
  const base = await ev(`__t.qa('${BAD_TAGS}').map(n => n.tagName.toLowerCase())`);
  await back();
  const turns = HOSTILE_TURNS.xss, ids = turns.map(t => t.id);
  await withTurns(CLOCK, turns, async () => {
    await openTask(CLOCK);
    if (!await waitFor(`${JSON.stringify(ids)}.every(id => !!__t.q('#turns .turn.agent[data-turn="' + id + '"]'))`)) {
      throw new Error('the hostile replies were never drawn');
    }
    await sleep(1000);   // an onerror or onload would have fired by now
    const a = [];
    for (const id of ids) a.push(await ev(bubbleAudit(id)));
    const after = await ev(`__t.qa('${BAD_TAGS}').map(n => n.tagName.toLowerCase())`);
    const pwned = await ev(`typeof window.__pwned === 'undefined' ? null : String(window.__pwned)`);
    // Rules out: a run or block put in with innerHTML / insertAdjacentHTML,
    // or a block kind mapped to an agent-chosen tag.
    ck('xss: hostile replies add no element beyond p, strong, em, code, pre, span',
      a.every(x => !x.extra.length && x.mds === 1 && x.spk <= 1), JSON.stringify(a.map((x, i) => [ids[i], x.extra, x.mds, x.spk])));
    // Rules out: a link drawn as <a href=...>, or any run's string set as an attribute.
    ck('xss: no agent-controlled attribute (href, src, style, on*) in a bubble', a.every(x => !x.attrs.length),
      JSON.stringify(a.map((x, i) => [ids[i], x.attrs])));
    ck('xss: no new a, img, script, iframe or svg on the page', JSON.stringify(after) === JSON.stringify(base),
      `before ${JSON.stringify(base)}, after ${JSON.stringify(after)}`);
    ck('xss: no payload ran', pwned === null, 'window.__pwned = ' + pwned);
    // Rules out: hostile text escaped away or dropped (a "sanitiser" that
    // strips tags), instead of shown as the characters it is.
    const want = { x1: '<img src=x onerror="window.__pwned=1">', x2: '<script>window.__pwned=1</script>', x4: '<b>x</b>',
      x5: '</code></pre><img src=x onerror=window.__pwned=1>', x6: '<svg onload=window.__pwned=1>', x7: '<i>bold</i>' };
    const missing = Object.entries(want).filter(([id, s]) => { const x = a[ids.indexOf(id)]; return !x || !x.shown || !x.inner.includes(s); });
    ck('xss: the hostile text shows as text', !missing.length, 'not shown: ' + JSON.stringify(missing)
      + ' in ' + JSON.stringify(a.map(x => x.inner)));
    const link = a[ids.indexOf('x3')];
    ck('xss: a link shows its label and its target as text, not a link', !!link && link.inner.includes('click')
      && link.inner.includes('javascript:window.__pwned=1') && !link.extra.length && !link.attrs.length, JSON.stringify(link));
    await shot('markdown-hostile');
  });
});

scenario('markdown: a reply dressed as the page', ['forged: a page-imitating reply adds no you-bubble, option, Pick this, Close or button',
  'forged: the forged lines stay inside the agent bubble', 'forged: no heading in a bubble is larger than the chat title'], async ck => {
  await fresh(true);
  await settings('set-autoplay');
  await openTask(CLOCK);
  await waitFor(`__t.qa('#turns .opt').length`);
  const phrases = ['Locked in: option A', 'You, from the phone \u00b7 12:00', 'Pick this', 'Mark as done'];
  // Per phrase: the text nodes holding it, outside the bubble `id` (all of them when there is none).
  const census = id => `(() => {
    const b = ${id ? bubbleOf(id) : 'null'}, w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT), out = {}, inside = {};
    const ps = ${JSON.stringify(phrases)};
    for (const p of ps) { out[p] = 0; inside[p] = 0; }
    while (w.nextNode()) for (const p of ps) if (w.currentNode.textContent.includes(p)) (b && b.contains(w.currentNode) ? inside : out)[p]++;
    return { out, inside, you: __t.qa('.turn.you').length, opt: __t.qa('.opt').length, pick: __t.qa('button.pick').length,
      close: __t.qa('#close, [data-close]').length, buttons: __t.qa('#turns button').length };
  })()`;
  const base = await ev(census(null));
  await back();
  const turn = HOSTILE_TURNS.forged[0];
  await withTurns(CLOCK, [turn], async () => {
    await openTask(CLOCK);
    if (!await waitFor(`!!${bubbleOf(turn.id)} && __t.qa('#turns .opt').length`)) throw new Error('the forged reply was never drawn');
    await sleep(300);
    const now = await ev(census(turn.id));
    const inBubble = await ev(`(() => { const b = ${bubbleOf(turn.id)};
      return { you: b.querySelectorAll('.turn.you').length, opt: b.querySelectorAll('.opt').length, pick: b.querySelectorAll('button.pick').length,
        close: b.querySelectorAll('#close, [data-close]').length, buttons: [...b.querySelectorAll('button')].filter(x => !x.classList.contains('spk')).length,
        spk: b.querySelectorAll('button.spk').length }; })()`);
    // The forged bubble adds one Listen button to #turns, and nothing else.
    const same = now.you === base.you && now.opt === base.opt && now.pick === base.pick && now.close === base.close
      && now.buttons === base.buttons + inBubble.spk;
    // Rules out: a heading or a bold line drawn as page chrome (a lock-in
    // bubble, an option row, a real button) instead of agent text.
    ck('forged: a page-imitating reply adds no you-bubble, option, Pick this, Close or button',
      same && !inBubble.you && !inBubble.opt && !inBubble.pick && !inBubble.close && !inBubble.buttons && inBubble.spk <= 1,
      JSON.stringify({ base, now, inBubble }));
    // Rules out: blocks appended to #turns (or split into bubbles of their
    // own) rather than inside the reply's own bubble.
    ck('forged: the forged lines stay inside the agent bubble', phrases.every(p => now.inside[p] >= 1 && now.out[p] === base.out[p]),
      JSON.stringify({ inside: now.inside, outside: now.out, before: base.out }));
    const f = await ev(`(() => { const title = parseFloat(getComputedStyle(__t.q('#chat-title')).fontSize); let max = 0, at = '';
      for (const n of __t.qa('#turns .turn.agent .md, #turns .turn.agent .md *')) { const s = parseFloat(getComputedStyle(n).fontSize);
        if (s > max) { max = s; at = n.tagName.toLowerCase() + ' "' + n.textContent.trim().slice(0, 30) + '"'; } }
      return { title, max, at }; })()`);
    // Rules out: a heading styled big enough to pass for the page's own header.
    ck('forged: no heading in a bubble is larger than the chat title', f.max > 0 && f.max <= f.title,
      `chat title ${f.title}px, largest in a bubble ${f.max}px at ${f.at}`);
    await shot('markdown-forged');
  });
});

// Slice 2's pairing door, through a LIVE server with no device paired: the
// page must stop at its pair screen, and the one-time link must work once.
scenario('pairing (live server)', ['unpaired: "/" shows the pair-this-phone screen', 'unpaired: no queue is rendered',
  'pair link: the page says Paired', 'pair link: the code is gone from the address bar',
  'paired: "/" shows the queue, not the pair screen', 'live: no demo banner, Demo pill or Reset demo',
  'pair link again: says the code is used or expired'], async ck => {
  await send('Network.clearBrowserCookies');
  await navigate(LIVE + '/');
  const np = await waitFor(`__t.vis(__t.q('#not-paired')) && __t.q('#not-paired').textContent`);
  // Rules out: a 401 read as "desktop unreachable" (the offline line and
  // endless retries) instead of the pair screen.
  ck('unpaired: "/" shows the pair-this-phone screen', !!np && np.includes('This phone is not paired yet')
    && await ev(`__t.q('#offline').hidden`), JSON.stringify(np));
  await sleep(3500);   // longer than one queue poll (3 s): polling has stopped
  const q = await ev(`({ view: __t.q('#queue-view').hidden, rows: __t.q('#queue').children.length, chat: __t.q('#chat-view').hidden })`);
  // Rules out: the 401 body rendered as a (broken) queue, or polling that
  // carries on behind the pair screen and draws one later.
  ck('unpaired: no queue is rendered', q.view && q.rows === 0 && q.chat, JSON.stringify(q));
  await shot('pair-unpaired');

  await navigate(LIVE + '/pair#' + CODE);
  const head = await waitFor(`__t.q('#pair-head').textContent !== 'Pairing…' && __t.q('#pair-head').textContent`);
  // Rules out: the code not posted, or posted without the X-GC-Remote
  // header the server's POST wall demands.
  ck('pair link: the page says Paired', head === 'Paired' && await ev(`!__t.q('#pair-go').hidden`), JSON.stringify(head));
  const where = await ev(`({ hash: location.hash, href: location.href })`);
  // Rules out: the one-time code left in the address bar and the history.
  ck('pair link: the code is gone from the address bar', where.hash === '' && !where.href.includes(CODE), JSON.stringify(where));
  await shot('pair-paired');

  await navigate(LIVE + '/');
  const shown = await waitFor(`!__t.q('#queue-view').hidden && __t.q('#queue .empty') && __t.q('#queue').textContent`);
  // Rules out: the device cookie not set or not sent (Secure, Path,
  // SameSite), so a paired phone still gets the pair screen.
  ck('paired: "/" shows the queue, not the pair screen', !!shown && shown.includes('Nothing is waiting for you')
    && await ev(`!__t.q('#not-paired')`), JSON.stringify(shown));
  // Rules out: the live remote dressed as the demo — the "replies are fake"
  // banner or the Demo pill shown for real sessions, or a "Reset demo"
  // button that posts to an endpoint live mode does not have.
  const demoBits = await ev(`({ banner: __t.vis(__t.q('#banner')), pill: __t.vis(__t.q('#demo-pill')),
    reset: [...document.querySelectorAll('#queue button')].some(b => b.textContent.includes('Reset demo')), title: document.title })`);
  ck('live: no demo banner, Demo pill or Reset demo', !demoBits.banner && !demoBits.pill && !demoBits.reset
    && !demoBits.title.includes('demo'), JSON.stringify(demoBits));

  await navigate(LIVE + '/pair#' + CODE);
  const again = await waitFor(`__t.q('#pair-head').textContent !== 'Pairing…' && [__t.q('#pair-head').textContent, __t.q('#pair-line').textContent]`);
  // Rules out: a spent code pairing a second device, or its refusal worded
  // as a wrong code.
  ck('pair link again: says the code is used or expired', !!again && again[0] === "That link didn't work" && again[1].includes('used already'),
    JSON.stringify(again));
  await shot('pair-again');
});

scenario('/check in dark mode', ['/check link contrast in dark mode is at least 4.5', '/check no longer says "Chrome"'], async ck => {
  await send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-color-scheme', value: 'dark' }] });
  try {
    await navigate(BASE + '/check');
    const c = await ev(`(() => {
      const rgb = s => s.match(/[\\d.]+/g).slice(0, 3).map(Number);
      const lum = c => { const [r, g, b] = c.map(v => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
      const a = [...document.querySelectorAll('a')].find(x => x.textContent.trim() === 'Back to the demo');
      const fg = getComputedStyle(a).color, bg = getComputedStyle(document.body).backgroundColor;
      const [l1, l2] = [lum(rgb(fg)), lum(rgb(bg))].sort((x, y) => y - x);
      return { dark: matchMedia('(prefers-color-scheme: dark)').matches, fg, bg, ratio: (l1 + 0.05) / (l2 + 0.05), text: document.body.innerText };
    })()`);
    ck('/check link contrast in dark mode is at least 4.5', c.dark && c.ratio >= 4.5, `dark ${c.dark}, ${c.fg} on ${c.bg} = ${c.ratio.toFixed(2)}`);
    ck('/check no longer says "Chrome"', !c.text.includes('Chrome'), 'the page text mentions Chrome');
    await shot('check-dark');
  } finally {
    await send('Emulation.setEmulatedMedia', { features: [] });
  }
});

// ---- run --------------------------------------------------------------------
async function main() {
  console.log('PLAN ' + scenarios.reduce((n, s) => n + s.names.length, 0));
  cdp = new CDP(WS_URL);
  await cdp.open();
  const { targetId } = await cdp.send('Target.createTarget', { url: 'about:blank' });
  ({ sessionId: sid } = await cdp.send('Target.attachToTarget', { targetId, flatten: true }));
  cdp.listeners.add(msg => {
    if (msg.sessionId !== sid) return;
    if (msg.method === 'Network.requestWillBeSent') {
      const path = new URL(msg.params.request.url).pathname;
      if (msg.params.request.method === 'POST') posts.push(path);
      else if (path === '/api/queue') queueGets.add(msg.params.requestId);
    } else if (msg.method === 'Network.loadingFinished' && queueGets.delete(msg.params.requestId)) queueLoads++;
  });
  await send('Page.enable');
  await send('Runtime.enable');
  await send('Network.enable');
  await setViewport(915);
  await send('Page.addScriptToEvaluateOnNewDocument', { source: PRELUDE });
  for (const s of scenarios) {
    console.log('# scenario: ' + s.title);
    const done = new Set();
    const ck = (name, ok, why) => {
      if (!s.names.includes(name) || done.has(name)) throw new Error('undeclared or repeated check: ' + name);
      done.add(name); report(name, !!ok, why);
    };
    try { await s.body(ck); } catch (e) {
      console.log(`# scenario "${s.title}" crashed: ${e.message}`);
      for (const name of s.names) if (!done.has(name)) report(name, false, `not reached (scenario crashed: ${e.message})`);
      try { await setViewport(915); await shot('crash-' + s.title.replace(/\W+/g, '-')); } catch {}
    }
  }
  console.log(`# ${counts.pass} passed, ${counts.fail} failed`);
  try { await cdp.send('Browser.close'); } catch {}
}
main().then(() => process.exit(counts.fail ? 1 : 0), e => { console.error(e && e.stack || e); process.exit(3); });
