/* Ground Control remote: the phone page.
   Two views over the JSON API in remote/server.py: the lists (the queue —
   tasks waiting on Craig, then answered ones until he closes them — and
   the Done tab), and one task's conversation. Slice 1 runs against the
   demo backend; the wire format read here is the one slice 2 keeps.
   Server text only ever reaches the page as text nodes (el() below), never
   as HTML. Policy (what may be closed, what is late) is the server's: the
   page shows the flags it is sent and never re-derives them. */
'use strict';
const $ = id => document.getElementById(id);
const QUEUE_POLL_MS = 3000, TASK_POLL_MS = 2000;
const DEMO_CHOICES = [['none', 'Normal'], ['unreachable', 'Desktop unreachable'],
  ['session_ended', 'Session ended'], ['not_picked_up', 'Delivered but not picked up']];
// Short: on a list row this line shares its width with "Mark as done".
const STATE_WORDS = { sent: 'sent', working: 'answered', ended: 'ended', desk: 'at the desk' };

// ---- helpers ------------------------------------------------------------
function el(tag, props, ...kids) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (k === 'on') node.addEventListener('click', v);
    else if (k === 'class') node.className = v;
    // ARIA states are tokens: false must read "false", not vanish (true, not "").
    else if (k.startsWith('aria-') && typeof v === 'boolean') node.setAttribute(k, String(v));
    else if (v !== false && v != null) node.setAttribute(k, v === true ? '' : v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) node.append(kid);
  return node;
}
// Writes only on a change. A poll that rewrites identical text or flips a
// flag to the value it already has still touches the layout, and the chat
// view must stay still while Craig types (the keyboard must not drop).
function setText(node, text) { if (node.textContent !== text) node.textContent = text; }
function setFlag(node, name, on) { if (node[name] !== on) node[name] = on; }
// localStorage may be missing or throw (private mode); the page works without it.
const store = {
  get(key) { try { return localStorage.getItem('gc-remote:' + key); } catch { return null; } },
  set(key, value) {
    try { value == null ? localStorage.removeItem('gc-remote:' + key) : localStorage.setItem('gc-remote:' + key, value); } catch {}
  },
};
class Unreachable extends Error {}
class NotPaired extends Error {}
// GET when body is undefined, else a POST the server will accept. A network
// error, a non-JSON body, or a 502-504 without a refusal reason all mean the
// desktop is out of reach (a 503 WITH a reason is the server saying it
// cannot type into the session: a refusal like any other). A 401 means this
// phone is not paired: the page says so and stops.
async function api(path, body) {
  let res, data;
  try {
    res = await fetch(path, body === undefined ? { cache: 'no-store' } : {
      method: 'POST', body: JSON.stringify(body),
      headers: { 'Content-Type': 'application/json', 'X-GC-Remote': '1' } });
  } catch { throw new Unreachable(); }
  if (res.status === 401) { showNotPaired(); throw new NotPaired(); }
  try { data = await res.json(); } catch { throw new Unreachable(); }
  if (res.status >= 502 && res.status <= 504 && !(data && data.reason)) throw new Unreachable();
  return { status: res.status, data };
}
// Static files load unpaired; the API does not. One screen, no polling.
function showNotPaired() {
  if ($('not-paired')) return;
  pollGen++; clearTimeout(pollTimer);
  for (const v of document.querySelectorAll('.view')) v.hidden = true;
  $('banner').hidden = true; $('offline').hidden = true;
  $('app').prepend(el('section', { class: 'view', id: 'not-paired' },
    el('header', {}, el('h1', {}, 'Pair this phone')),
    el('div', { class: 'scroll' }, el('div', { class: 'note', role: 'status' }, el('b', {}, 'This phone is not paired yet.'),
      el('p', {}, 'Start `gc remote` on the desktop and open the pairing link it prints, on this phone. The link works once, for 10 minutes.')))));
}
const minutesSince = iso => Math.max(0, Math.floor((Date.now() - Date.parse(iso)) / 60000));
function waited(iso) {
  const m = minutesSince(iso);
  return m < 1 ? 'under a minute' : m < 60 ? m + ' min' : m < 1440 ? Math.floor(m / 60) + ' h ' + (m % 60) + ' min'
    : Math.floor(m / 1440) + ' d';
}
const ago = iso => minutesSince(iso) < 1 ? 'just now' : waited(iso) + ' ago';
const clock = iso => new Date(iso).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });

// Errors only (D19): a toast covers what is under it, so success is shown by
// the page itself (the bubble, the row moving, the Demo pill's label).
let toastTimer = 0;
function toast(text) {
  $('toast').textContent = text; $('toast').hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => { $('toast').hidden = true; }, 4000);
}

// ---- state + polling ----------------------------------------------------
let view = 'queue', tab = 'queue', deskOpen = false, task = null, last = null, renderedKey = '';
let pollGen = 0, pollTimer = 0, sending = false;
let voiceOn = store.get('voice') !== 'off';
let autoplay = store.get('autoplay') !== 'off';   // D11: on unless turned off
const expanded = new Set();   // option rows opened, as "<turn id>:<n>"; survives re-renders
let spokenWait = null;        // the wait whose reply autoplay has read in this visit

// The demo says so on every screen (criterion 1); the live remote never
// does. Shown only when the server's own payload says `demo: true`, so the
// page cannot dress real sessions up as fake ones, or the reverse.
function markDemo(data) {
  const demo = !!(data && data.demo === true);
  $('banner').hidden = !demo;
  $('demo-pill').hidden = !demo;
  document.title = demo ? 'Ground Control remote (demo)' : 'Ground Control remote';
}

async function poll() {
  const gen = pollGen;
  if (document.hidden) { pollTimer = setTimeout(poll, 1000); return; }
  try {
    if (view === 'queue') {
      const r = await api('/api/queue');
      if (gen !== pollGen) return;
      markDemo(r.data);
      renderLists(r.data);
    } else {
      const r = await api('/api/task/' + encodeURIComponent(task));
      if (gen !== pollGen) return;
      if (r.status === 404) { toast('That task is gone.'); return showQueue(); }
      markDemo(r.data);
      renderTask(r.data);
    }
    $('offline').hidden = true;
  } catch (e) {
    if (gen !== pollGen || e instanceof NotPaired) return;
    if (e instanceof Unreachable) $('offline').hidden = false; else console.error(e);
  }
  pollTimer = setTimeout(poll, view === 'queue' ? QUEUE_POLL_MS : TASK_POLL_MS);
}
function refresh() { pollGen++; clearTimeout(pollTimer); poll(); }
document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });

// ---- the lists: Queue and Done ------------------------------------------
function row(t, meta, quiet) {
  const open = el('button', { class: 'row' + (quiet ? ' quiet' : ''), 'data-task': t.task, on: () => openTask(t.task) },
    el('b', {}, t.unseen ? el('span', { class: 'dot', role: 'img', 'aria-label': 'New' }) : null, t.title,
      // The section heading says "not waiting on you"; only an ended
      // session needs a word of its own.
      t.state === 'ended' && !t.closed_at ? el('span', { class: 'tag quiet' }, 'Ended') : null),
    el('span', {}, t.line),
    el('span', { class: 'meta' }, `${t.stage} r${t.round} · ${meta}`));
  // D17: a task the server says may be closed can be closed from the list,
  // without opening it.
  return t.can_close ? el('div', { class: 'rowx' }, open,
    el('button', { class: 'pill done-pill', 'data-close': t.task, 'aria-label': 'Mark ' + t.title + ' as done', on: () => closeTask(t.task) }, 'Mark as done')) : open;
}
function renderLists(q) {
  showArmed(q.next_failure);
  const key = JSON.stringify([tab, deskOpen, q.tasks, q.desk, q.done,
    [...q.tasks, ...q.desk, ...q.done].map(t => minutesSince(t.since))]);
  if (key === renderedKey) return;
  renderedKey = key;
  setText($('queue-title'), tab === 'queue' ? 'Waiting for you' : 'Done');
  $('tab-queue').setAttribute('aria-pressed', tab === 'queue');
  $('tab-done').setAttribute('aria-pressed', tab === 'done');
  $('tab-done').textContent = q.done.length ? `Done (${q.done.length})` : 'Done';
  if (tab === 'done') {
    $('queue').replaceChildren(...(q.done.length
      ? q.done.map(t => row(t, `closed ${waited(t.closed_at)} ago`, true))
      : [el('div', { class: 'empty' }, el('p', {}, 'Nothing closed in the last 7 days.'))]));
    return;
  }
  const waiting = q.tasks.filter(t => t.state === 'waiting'), answered = q.tasks.filter(t => t.state !== 'waiting');
  const kids = waiting.map(t => row(t, `waiting ${waited(t.since)}`));
  if (!waiting.length) kids.push(el('div', { class: 'empty' }, el('p', {}, 'Nothing is waiting for you.'),
    ...(q.demo === true ? [el('button', { class: 'b', on: resetDemo }, 'Reset demo')] : [])));
  if (answered.length) {
    kids.push(el('h2', { class: 'sub' }, 'Not waiting on you: read, then mark done'));
    kids.push(...answered.map(t => row(t, `${STATE_WORDS[t.state] || t.state} · ${ago(t.since)}`)));
  }
  // D12: a task waiting only for a desk keystroke is not "waiting for you".
  // It is counted on one quiet line, which opens to read-only rows.
  if (q.desk.length) {
    kids.push(el('button', { class: 'deskline', id: 'deskline', 'aria-expanded': deskOpen,
      on: () => { deskOpen = !deskOpen; renderedKey = ''; refresh(); } },
      `${q.desk.length} waiting at the desk ${deskOpen ? '▴' : '▾'}`));
    if (deskOpen) kids.push(...q.desk.map(t => row(t, `waiting at the desk ${waited(t.since)}`, true)));
  }
  $('queue').replaceChildren(...kids);
}
function setTab(name) { tab = name; renderedKey = ''; $('queue').scrollTop = 0; refresh(); }
$('tab-queue').addEventListener('click', () => setTab('queue'));
$('tab-done').addEventListener('click', () => setTab('done'));

function showQueue() {
  hush(); closeSheet();
  view = 'queue'; task = null; last = null; renderedKey = '';
  $('chat-view').hidden = true; $('queue-view').hidden = false;
  refresh();
}
function openTask(slug) {
  view = 'chat'; task = slug; last = null; renderedKey = ''; spokenWait = null;
  $('chat-title').textContent = slug; $('chat-meta').textContent = '';
  $('turns').replaceChildren();
  $('compose').hidden = true;
  $('box').value = store.get('draft:' + slug) || '';
  $('queue-view').hidden = true; $('chat-view').hidden = false;
  updateSend(); refresh();
}

// ---- conversation view ----------------------------------------------------
// The client-side copy of the last text sent, restorable while it sits unread.
function sentCopy() {
  try { return JSON.parse(store.get('sent:' + task)); } catch { return null; }
}
// The server judges lateness on its own clock; the phone's never decides it.
const pickupLate = v => !!(v.pending && v.pending.late);
function restoreSent() {
  const copy = sentCopy();
  if (copy && last && last.pending && copy.message === last.pending.id) { $('box').value = copy.text; saveDraft(); }
}
// Read-only: a closed task (the Done tab) or one waiting at the desk. No
// send box: nothing typed here could go anywhere.
const readOnly = v => !!v.closed_at || v.state === 'desk';

function renderTask(v) {
  last = v;
  setText($('chat-title'), v.title);
  // One line: the progress before the task id, so the id is what an
  // ellipsis cuts on a narrow screen.
  const of = v.progress && v.state === 'waiting' && v.progress.answered < v.progress.total
    ? ` · question ${v.progress.answered + 1} of ${v.progress.total}` : '';
  setText($('chat-meta'), `${v.stage} r${v.round}${of} · ${v.task}`);
  setFlag($('compose'), 'hidden', readOnly(v));
  const late = pickupLate(v);
  if (late && !$('box').value) restoreSent();
  updateSend();
  const key = JSON.stringify([v.turns, v.state, v.wait, v.pending, v.closed_at, v.can_close, v.progress, late, voiceOn]);
  if (key === renderedKey) return;
  const first = !renderedKey, before = $('turns').querySelectorAll('.turn').length;
  renderedKey = key;
  const liveIndex = v.state === 'waiting' ? v.turns.length - 1 : -1;
  $('turns').replaceChildren(...v.turns.map((t, i) => turnEl(t, i === liveIndex)).flat(), ...statusEls(v, late));
  markSpeakers();
  // On opening a task, and whenever a turn is added: an agent reply is shown
  // from its START, so Craig reads the question and then the options; his
  // own new turn scrolls to the bottom, where its delivery status is.
  if (first || v.turns.length !== before) {
    const newest = v.turns[v.turns.length - 1], box = $('turns');
    const agents = box.querySelectorAll('.turn.agent');
    if (newest && newest.from === 'agent' && agents.length) {
      const node = agents[agents.length - 1];
      scrollTurns(box.scrollTop + node.getBoundingClientRect().top - box.getBoundingClientRect().top - 6);
    } else scrollTurns(box.scrollHeight);
  }
  // D11: a reply that waits on Craig is read aloud, options included, when
  // the task opens or when it arrives while open — once per wait.
  if (liveIndex >= 0 && voiceOn && autoplay && v.wait !== spokenWait) {
    spokenWait = v.wait;
    speak(v.turns[liveIndex], true, true);
  }
}

// An agent reply's blocks (remote/richtext.py): a fixed table of kinds,
// each drawn with a fixed tag, every string a text node. The page never
// parses agent text, so nothing in a reply becomes a tag, an attribute or
// a link; a link's target shows as text beside its label. The reply stays
// inside its own bubble: a heading saying "Locked in" is still the agent's.
const RUN_TAGS = { b: 'strong', i: 'em', code: 'code' };
function runEl(r) {
  if (r.s === 'a') return el('span', {}, String(r.t), el('span', { class: 'url' }, ` (${r.u})`));
  if (r.s === 'bi') return el('strong', {}, el('em', {}, String(r.t)));
  return RUN_TAGS[r.s] ? el(RUN_TAGS[r.s], {}, String(r.t)) : String(r.t);
}
function blocksEl(t) {
  if (!Array.isArray(t.blocks)) return [el('p', {}, t.text)];
  return t.blocks.map(b => {
    if (b.k === 'pre') return el('pre', {}, el('code', {}, String(b.text)));
    const runs = (b.runs || []).map(runEl);
    if (b.k === 'h') return el('p', { class: 'h' }, runs);
    if (b.k === 'li') return el('p', { class: 'li d' + Math.min(3, b.d | 0) }, el('span', { class: 'mk' }, b.n ? String(b.n) : '•'), el('span', {}, runs));
    return el('p', {}, runs);
  });
}

const sortedOptions = options => [...options.filter(o => o.recommended), ...options.filter(o => !o.recommended)];

function turnEl(t, live) {
  if (t.from === 'you') {
    const at = el('span', { class: 'at' }, `You${t.via ? ', from the ' + t.via : ''} · ${clock(t.at)}`);
    return t.lockin
      ? el('div', { class: 'turn you lock' }, el('b', {}, `Locked in: option ${t.lockin.n}`), el('p', {}, t.lockin.title), at)
      : el('div', { class: 'turn you' }, el('p', {}, t.text), at);
  }
  const bubble = el('div', { class: 'turn agent', 'data-turn': t.id }, el('div', { class: 'md' }, blocksEl(t)),
    el('span', { class: 'at' }, el('span', {}, clock(t.at)),
      voiceOn ? el('button', { class: 'spk', 'data-turn': t.id, on: () => speak(t, live) }, 'Listen') : null));
  if (!t.options) return bubble;
  if (!live) return [bubble, el('ul', { class: 'old' }, el('li', {}, 'Offered then: ' + t.options.map(o => `${o.n}, ${o.title}`).join('; ')))];
  // D14: every option at once as a compact row (title + byline), the
  // recommended one first; tap the row for the detail; "Pick this" on the
  // row itself, so a pick never needs an expand first.
  return [bubble, el('div', { class: 'opts' }, sortedOptions(t.options).map(o => {
    const id = `opt-${t.id}-${o.n}`, open = expanded.has(`${t.id}:${o.n}`);
    const detail = o.detail ? el('p', { class: 'detail', id, hidden: !open }, o.detail) : null;
    const more = detail ? el('span', { class: 'more' }, open ? 'Hide details ▴' : 'Details ▾') : null;
    // The whole text side of the row is the Details button: a big target,
    // with the visible "Details" at the bottom so it reads as "more about
    // this option", not "more options".
    const head = el('button', { class: 'optx', 'aria-expanded': detail ? open : null, 'aria-controls': detail ? id : null,
      on: () => {
        if (!detail) return;
        const now = !expanded.delete(`${t.id}:${o.n}`);
        if (now) expanded.add(`${t.id}:${o.n}`);
        head.setAttribute('aria-expanded', now); detail.hidden = !now;
        more.textContent = now ? 'Hide details ▴' : 'Details ▾';
      } },
      el('span', { class: 'top' }, el('span', { class: 'badge', 'aria-label': 'Option ' + o.n }, o.n), el('b', {}, o.title)),
      o.byline ? el('span', { class: 'by' }, o.byline) : null,
      // "Recommended" rides the Details line, which has room: on the byline
      // line it pushed the byline onto a second line.
      more || o.recommended ? el('span', { class: 'foot' }, more, o.recommended ? el('span', { class: 'tag' }, 'Recommended') : null) : null);
    return el('div', { class: 'opt' + (o.recommended ? ' r' : ''), 'data-n': o.n }, head,
      el('button', { class: 'b pick', disabled: !last.wait, on: () => confirmLockin(o) }, 'Pick this'), detail);
  }))];
}

function statusEls(v, late) {
  const els = statusLine(v, late);
  // D17: Close sits at the bottom, where new actions arrive, as soon as the
  // server says the task may be closed.
  if (v.can_close && !readOnly(v)) els.push(el('button', { class: 'b closer', id: 'close', on: () => closeTask(v.task) }, 'Mark as done'));
  // D18: a read-only view has nothing to answer, so going back is the
  // action, and it sits at the bottom too.
  if (readOnly(v)) els.push(el('button', { class: 'b closer', id: 'back-bottom', on: showQueue }, 'Back to the list'));
  return els;
}
// "You answered 1 of 3", for a task of several questions (the gate).
function answeredLine(v) {
  const p = v.progress;
  if (!p) return null;
  return `You answered ${p.answered} of ${p.total}. ` + (p.answered < p.total ? `Getting question ${p.answered + 1}…` : 'The session is finishing up…');
}
function statusLine(v, late) {
  if (v.closed_at) return [el('p', { class: 'status mid', role: 'status' }, 'Closed. This is a read-only copy.')];
  if (v.state === 'desk') return [el('p', { class: 'status mid', role: 'status' }, 'Waiting for a keystroke at the desk. Nothing to send from here.')];
  if (v.state === 'ended') return [note('This session has ended', 'Your text is kept below so you can copy it to the desk.')];
  if (v.pending && late) {
    return [note('Delivered, but not picked up yet',
      "It is waiting unread for the session, which may be busy or stuck. If it is stuck, answer at the desk. Your text is kept here.",
      sentCopy() ? el('button', { class: 'b', on: restoreSent }, 'Put my text back in the box') : null)];
  }
  if (v.pending) return [el('p', { class: 'status', role: 'status' }, v.pending.status === 'picked_up'
    ? answeredLine(v) || 'Picked up, the session is working…' : 'Delivered')];
  if (v.state === 'working') return [el('p', { class: 'status mid', role: 'status' }, answeredLine(v) || "The session is working. It isn't waiting for you.")];
  return [];
}
const note = (head, line, button) => el('div', { class: 'note', role: 'status' }, el('b', {}, head), el('p', {}, line), button);

// ---- Close (D13, D17) -------------------------------------------------------
// "Mark as done", offered only where the server says the task may be closed:
// never while it waits on Craig or at the desk, nor while his answer is in
// flight (D13, D18). It moves the task to the Done tab.
async function closeTask(slug) {
  try {
    const { status, data } = await api('/api/close', { task: slug });
    if (status === 200 && data.ok) {
      if (view === 'chat') return showQueue();
    } else toast({ still_waiting: 'It is waiting again, so it stays open.', in_flight: 'Your answer is still with the session.' }[data && data.reason]
      || "That didn't close.");
  } catch (e) {
    if (!(e instanceof Unreachable)) throw e;
    toast("Can't reach the desktop.");
  }
  renderedKey = ''; refresh();
}

// ---- compose + send -------------------------------------------------------
const canSend = () => !!(last && last.state === 'waiting' && last.wait && !sending);
function updateSend() { setFlag($('send'), 'disabled', !canSend() || !$('box').value.trim()); }
function saveDraft() { if (task) store.set('draft:' + task, $('box').value || null); updateSend(); }
$('box').addEventListener('input', saveDraft);   // Enter stays a newline: only Send sends.
$('send').addEventListener('click', () => {
  const text = $('box').value;
  if (canSend() && text.trim()) post({ kind: 'text', text, wait: last.wait });
});

// The wait is captured HERE, when Craig picks, and travels with the attempt:
// if the session moves on while the sheet is open (or he answers at the
// desk), the server refuses the stale wait instead of matching the bare
// option label against the NEXT question's options.
function confirmLockin(o) {
  const wait = last.wait;
  openSheet(`Lock in option ${o.n}?`, `This sends one fixed line to ${last.title}:`,
    [el('p', { class: 'mono' }, o.line)],
    [['Lock it in', () => { closeSheet(); post({ kind: 'lockin', n: o.n, line: o.line, wait }); }, true], ['Back', closeSheet]]);
}

// One send attempt, text or lock-in, against the wait it was made for. "Try
// again" resends the same attempt, so a session that moved on meanwhile
// answers stale_wait rather than taking the answer for a different question.
async function post(attempt) {
  if (!last) return;
  const forTask = task;
  const body = attempt.kind === 'text' ? { task, wait: attempt.wait, text: attempt.text } : { task, wait: attempt.wait, option: attempt.n, line: attempt.line };
  hush();   // he has answered: stop reading the question out (D18)
  sending = true; updateSend();
  try {
    const { status, data } = await api(attempt.kind === 'text' ? '/api/send' : '/api/lockin', body);
    if (status === 200 && data.ok) {
      if (attempt.kind === 'text') {
        store.set('sent:' + forTask, JSON.stringify({ message: data.message, text: attempt.text }));
        store.set('draft:' + forTask, null);
        if (task === forTask && $('box').value === attempt.text) $('box').value = '';
      }   // a lock-in shows as its green bubble: no toast over the status (D18)
    } else {
      if (task === forTask && !$('box').value && data.text) { $('box').value = data.text; saveDraft(); }
      refused(data, attempt);
    }
  } catch (e) {
    if (!(e instanceof Unreachable)) throw e;
    openSheet("Can't reach the desktop",
      attempt.kind === 'text' ? "Your message wasn't sent. It's still in the box." : "Your lock-in wasn't sent.", [],
      [['Try again', () => { closeSheet(); post(attempt); }, true], ['Close', closeSheet]]);
  } finally { sending = false; updateSend(); refresh(); }
}
// What remote/keyboard.py refuses, and why, in words (errors only, D19).
// Nothing is cleaned: the text stays in the box for Craig to change.
const REFUSALS = {
  empty: 'There is nothing to send.',
  too_long: 'Too long to send: 4000 characters at most.',
  control_char: "It has a character that can't be typed into the session (a control or invisible character).",
  command: "It can't start with / or !: the session would take that as a command.",
  lockin_prefix: 'No line may start "LOCK-IN from the phone:". To lock in, use Pick this.',
  header: 'No line may start "PHONE MESSAGE FROM THE OPERATOR:".',
  unreachable: "The desktop can't reach the session's terminal.",
};
function refused(data, attempt) {
  const reason = data && data.reason, kept = attempt.kind === 'text' ? ' Your text is kept.' : ' Nothing was locked in.';
  // session_ended has no sheet: the conversation's own note says it, once.
  if (reason === 'session_ended') return;
  if (reason === 'stale_wait') openSheet('The session moved on', "It's no longer waiting for that answer (maybe you answered at the desk)." + kept, [], [['Close', closeSheet]]);
  else if (REFUSALS[reason]) toast(REFUSALS[reason] + (reason === 'empty' ? '' : kept));
  else openSheet("That didn't go through", `The desktop said: ${reason || (data && data.error) || 'unknown error'}.` + kept, [], [['Close', closeSheet]]);
}

// ---- sheets -----------------------------------------------------------------
function openSheet(head, line, extra, buttons) {
  $('sheet').replaceChildren(el('h2', { id: 'sheet-h' }, head), line ? el('p', {}, line) : null, ...extra,
    ...buttons.map(([label, fn, primary]) => el('button', { class: 'b' + (primary ? ' go' : ''), on: fn }, label)));
  $('sheet').classList.add('on'); $('shade').classList.add('on'); $('sheet').focus();
}
function closeSheet() { $('sheet').classList.remove('on'); $('shade').classList.remove('on'); }
$('shade').addEventListener('click', closeSheet);
document.addEventListener('keydown', e => { if (e.key === 'Escape') closeSheet(); });
$('back').addEventListener('click', showQueue);

// ---- read aloud -------------------------------------------------------------
// A Listen press reads one reply; autoplay (D11) reads a waiting reply when
// it is shown. A live reply is read with its options, one utterance each,
// and the option being read is kept fully on screen (D17) until Craig
// scrolls by hand. Voice off silences all.
const synth = window.speechSynthesis;
let speakingId = null, speechJob = 0, following = false, scrollMark = -1;
function parts(turn, live) {
  // `say` may be "" (a reply that was only a rule): speak nothing, not
  // the raw symbols (critique r4 R6).
  const text = turn.say ?? turn.text;
  if (!live || !turn.options) return [{ text }];
  return [{ text }, ...sortedOptions(turn.options).map(o =>
    ({ n: o.n, text: `Option ${o.n}${o.recommended ? ', recommended' : ''}: ${o.title}.${o.byline ? ' ' + o.byline + '.' : ''}` }))];
}
// Every scroll the page makes goes through here, so a scroll event that
// lands anywhere else was Craig's thumb.
function scrollTurns(top) { const box = $('turns'); box.scrollTop = top; scrollMark = box.scrollTop; }
$('turns').addEventListener('scroll', () => { if (Math.abs($('turns').scrollTop - scrollMark) > 2) following = false; });
// The least scroll that shows the whole row: nothing if it is already on
// screen, else just enough at the bottom (or the top).
function showRow(n) {
  const box = $('turns'), row = box.querySelector(`.opt[data-n="${CSS.escape(String(n))}"]`);
  if (!row) return;
  const b = box.getBoundingClientRect(), r = row.getBoundingClientRect();
  if (r.bottom > b.bottom) scrollTurns(box.scrollTop + Math.min(r.bottom - b.bottom + 8, r.top - b.top - 6));
  else if (r.top < b.top) scrollTurns(box.scrollTop - (b.top - r.top + 6));
}
function speak(turn, live, auto) {
  if (!auto && speakingId === turn.id) return hush();
  hush();
  if (!synth) return auto ? null : toast("This browser can't read aloud.");
  const job = ++speechJob, list = parts(turn, live);
  let started = false;
  following = true; scrollMark = $('turns').scrollTop;
  const done = () => { if (job === speechJob) { speakingId = null; markSpeakers(); } };
  const mute = msg => { if (job === speechJob) { done(); toast(msg || "No voice came out. Check the phone's text-to-speech voice."); } };
  const say = i => {
    if (job !== speechJob) return;
    if (i >= list.length) return done();
    const utter = new SpeechSynthesisUtterance(list[i].text);
    utter.lang = 'en-NZ'; utter.rate = 0.95; utter.gcPart = i;
    utter.onstart = () => { started = true; if (list[i].n != null && following && job === speechJob) showRow(list[i].n); };
    utter.onend = () => say(i + 1);
    utter.onerror = e => (e.error === 'interrupted' || e.error === 'canceled' ? done()
      : mute(e.error === 'not-allowed' ? 'The browser would not read aloud on its own. Press Listen.' : null));
    synth.speak(utter);
  };
  speakingId = turn.id; markSpeakers(); say(0);
  // Some phones accept the utterance and never speak: say so rather than hang.
  setTimeout(() => { if (job === speechJob && speakingId && !started && !synth.speaking && !synth.pending) mute(); }, 2500);
}
function hush() { speechJob++; speakingId = null; if (synth) { synth.resume(); synth.cancel(); } markSpeakers(); }
function markSpeakers() {
  document.querySelectorAll('.spk').forEach(b => {
    const on = b.dataset.turn === speakingId;
    b.setAttribute('aria-pressed', on); b.textContent = on ? 'Stop' : 'Listen';
    b.setAttribute('aria-label', on ? 'Stop reading' : 'Read this aloud');
  });
}

// ---- settings -----------------------------------------------------------------
function openSettings() {
  openSheet('Settings', 'Kept on this phone.', [
    el('button', { class: 'b', id: 'set-voice', 'aria-pressed': voiceOn, on: () => {
      voiceOn = !voiceOn; store.set('voice', voiceOn ? 'on' : 'off');
      if (!voiceOn) hush();
      renderedKey = ''; openSettings(); refresh();
    } }, voiceOn ? 'Voice: on' : 'Voice: off (no reading aloud, no Listen buttons)'),
    el('button', { class: 'b', id: 'set-autoplay', 'aria-pressed': autoplay, disabled: !voiceOn, on: () => {
      autoplay = !autoplay; store.set('autoplay', autoplay ? 'on' : 'off'); openSettings();
    } }, autoplay ? 'Read a waiting reply aloud when it opens: on' : 'Read a waiting reply aloud when it opens: off')],
    [['Close', closeSheet]]);
}
$('settings').addEventListener('click', openSettings);

// ---- demo controls ----------------------------------------------------------
function showArmed(next) {
  const choice = DEMO_CHOICES.find(([k]) => k === next);
  $('demo-pill').textContent = next && next !== 'none' && choice ? 'Demo: ' + choice[1] : 'Demo';
}
async function demoPost(body) {
  try { const r = await api('/api/demo', body); showArmed(r.data.next_failure); closeSheet(); }
  catch (e) { if (!(e instanceof Unreachable)) throw e; toast("Can't reach the desktop."); }
  refresh();
}
// A reset restarts the demo's ids, so forget which option rows were open.
const resetDemo = () => { expanded.clear(); return demoPost({ reset: true }); };
$('demo-pill').addEventListener('click', async () => {
  let armed;
  try { armed = (await api('/api/demo')).data.next_failure; }
  catch (e) { if (!(e instanceof Unreachable)) throw e; return toast("Can't reach the desktop."); }
  openSheet('Demo controls', 'What should the next send do?', [
    ...DEMO_CHOICES.map(([k, label]) => el('button', { class: 'b', 'aria-pressed': k === armed,
      on: () => demoPost({ next: k }) }, label)),
    el('a', { href: '/check' }, 'Connection check')],
    [['Reset demo', resetDemo], ['Close', closeSheet]]);
});

refresh();
