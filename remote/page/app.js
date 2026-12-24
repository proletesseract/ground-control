/* Ground Control remote: the phone page.
   Two views (the queue of waiting tasks, one task's conversation) over the
   JSON API in remote/server.py. Slice 1 runs against the demo backend; the
   wire format read here is the one slice 2 keeps. Server text only ever
   reaches the page as text nodes (el() below), never as HTML. */
'use strict';
const $ = id => document.getElementById(id);
const QUEUE_POLL_MS = 3000, TASK_POLL_MS = 2000;
const DEMO_CHOICES = [['none', 'Normal'], ['unreachable', 'Desktop unreachable'],
  ['session_ended', 'Session ended'], ['not_picked_up', 'Delivered but not picked up']];

// ---- helpers ------------------------------------------------------------
function el(tag, props, ...kids) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (k === 'on') node.addEventListener('click', v);
    else if (k === 'class') node.className = v;
    else if (v !== false && v != null) node.setAttribute(k, v === true ? '' : v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) node.append(kid);
  return node;
}
// localStorage may be missing or throw (private mode); the page works without it.
const store = {
  get(key) { try { return localStorage.getItem('gc-remote:' + key); } catch { return null; } },
  set(key, value) {
    try { value == null ? localStorage.removeItem('gc-remote:' + key) : localStorage.setItem('gc-remote:' + key, value); } catch {}
  },
};
class Unreachable extends Error {}
// GET when body is undefined, else a POST the server will accept. A network
// error, a 502-504 or a non-JSON body all mean the desktop is out of reach.
async function api(path, body) {
  let res, data;
  try {
    res = await fetch(path, body === undefined ? { cache: 'no-store' } : {
      method: 'POST', body: JSON.stringify(body),
      headers: { 'Content-Type': 'application/json', 'X-GC-Remote': '1' } });
  } catch { throw new Unreachable(); }
  if (res.status >= 502 && res.status <= 504) throw new Unreachable();
  try { data = await res.json(); } catch { throw new Unreachable(); }
  return { status: res.status, data };
}
const minutesSince = iso => Math.max(0, Math.floor((Date.now() - Date.parse(iso)) / 60000));
function waited(iso) {
  const m = minutesSince(iso);
  return m < 1 ? 'under a minute' : m < 60 ? m + ' min' : Math.floor(m / 60) + ' h ' + (m % 60) + ' min';
}
const clock = iso => new Date(iso).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });

let toastTimer = 0;
function toast(text) {
  $('toast').textContent = text; $('toast').hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => { $('toast').hidden = true; }, 4000);
}

// ---- state + polling ----------------------------------------------------
let view = 'queue', task = null, last = null, renderedKey = '', pollGen = 0, pollTimer = 0, sending = false;
let voiceOn = store.get('voice') !== 'off';

async function poll() {
  const gen = pollGen;
  if (document.hidden) { pollTimer = setTimeout(poll, 1000); return; }
  try {
    if (view === 'queue') {
      const r = await api('/api/queue');
      if (gen !== pollGen) return;
      renderQueue(r.data);
    } else {
      const r = await api('/api/task/' + encodeURIComponent(task));
      if (gen !== pollGen) return;
      if (r.status === 404) { toast('That task is gone.'); return showQueue(); }
      renderTask(r.data);
    }
    $('offline').hidden = true;
  } catch (e) {
    if (gen !== pollGen) return;
    if (e instanceof Unreachable) $('offline').hidden = false; else console.error(e);
  }
  pollTimer = setTimeout(poll, view === 'queue' ? QUEUE_POLL_MS : TASK_POLL_MS);
}
function refresh() { pollGen++; clearTimeout(pollTimer); poll(); }
document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });

// ---- queue view -----------------------------------------------------------
function renderQueue(q) {
  showArmed(q.next_failure);
  const key = JSON.stringify([q.tasks, q.tasks.map(t => minutesSince(t.waiting_since))]);
  if (key === renderedKey) return;
  renderedKey = key;
  $('queue').replaceChildren(...(q.tasks.length ? q.tasks.map(t =>
    el('button', { class: 'row', on: () => openTask(t.task) },
      el('b', {}, t.unseen ? el('span', { class: 'dot', role: 'img', 'aria-label': 'New' }) : null, t.title),
      el('span', {}, t.line),
      el('span', { class: 'meta' }, `${t.stage} r${t.round} · waiting ${waited(t.waiting_since)}`)))
    : [el('div', { class: 'empty' }, el('p', {}, 'Nothing is waiting for you.'),
        el('button', { class: 'b', on: resetDemo }, 'Reset demo'))]));
}
function showQueue() {
  hush(); closeSheet();
  view = 'queue'; task = null; last = null; renderedKey = '';
  $('chat-view').hidden = true; $('queue-view').hidden = false;
  refresh();
}
function openTask(slug) {
  view = 'chat'; task = slug; last = null; renderedKey = '';
  $('chat-title').textContent = slug; $('chat-meta').textContent = '';
  $('turns').replaceChildren();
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

function renderTask(v) {
  last = v;
  $('chat-title').textContent = v.title;
  $('chat-meta').textContent = `${v.stage} r${v.round} · ${v.task}`;
  const late = pickupLate(v);
  if (late && !$('box').value) restoreSent();
  updateSend();
  const key = JSON.stringify([v.turns, v.state, v.wait, v.pending, late, voiceOn]);
  if (key === renderedKey) return;
  const grew = !renderedKey || $('turns').querySelectorAll('.turn').length !== v.turns.length;
  renderedKey = key;
  const liveIndex = v.state === 'waiting' ? v.turns.length - 1 : -1;
  $('turns').replaceChildren(...v.turns.map((t, i) => turnEl(t, i === liveIndex)).flat(), ...statusEls(v, late));
  markSpeakers();
  if (grew) $('turns').scrollTop = $('turns').scrollHeight;
}

function turnEl(t, live) {
  if (t.from === 'you') {
    const at = el('span', { class: 'at' }, `You${t.via ? ', from the ' + t.via : ''} · ${clock(t.at)}`);
    return t.lockin
      ? el('div', { class: 'turn you lock' }, el('b', {}, `Locked in: ${t.lockin.n} — ${t.lockin.title}`), el('span', { class: 'mono' }, t.text), at)
      : el('div', { class: 'turn you' }, el('p', {}, t.text), at);
  }
  const bubble = el('div', { class: 'turn agent' }, el('p', {}, t.text),
    el('span', { class: 'at' }, el('span', {}, clock(t.at)),
      voiceOn ? el('button', { class: 'spk', 'data-turn': t.id, on: () => speak(t) }, 'Listen') : null));
  if (!t.options) return bubble;
  if (!live) return [bubble, el('ul', { class: 'old' }, el('li', {}, 'Offered then: ' + t.options.map(o => `${o.n}, ${o.title}`).join('; ')))];
  // Recommended first; the rest keep the agent's order and their own labels.
  const sorted = [...t.options.filter(o => o.recommended), ...t.options.filter(o => !o.recommended)];
  return [bubble, el('div', { class: 'opts' }, sorted.map(o =>
    el('div', { class: 'opt' + (o.recommended ? ' r' : '') },
      el('span', { class: 'lab' }, `Option ${o.n}`, o.recommended ? el('span', { class: 'tag' }, 'Recommended') : null),
      el('b', {}, o.title), o.detail ? el('p', {}, o.detail) : null,
      el('button', { class: 'b', disabled: !last.wait, on: () => confirmLockin(o) }, 'Pick this'))))];
}

function statusEls(v, late) {
  if (v.state === 'ended') return [note('This session has ended', 'Your text is kept below so you can copy it to the desk.')];
  if (v.pending && late) {
    return [note('Delivered, but not picked up yet',
      "It is waiting unread for the session, which may be busy or stuck. If it is stuck, answer at the desk. Your text is kept here.",
      sentCopy() ? el('button', { class: 'b', on: restoreSent }, 'Put my text back in the box') : null)];
  }
  if (v.pending) return [el('p', { class: 'status', role: 'status' }, v.pending.status === 'picked_up' ? 'Picked up, the session is working…' : 'Delivered')];
  if (v.state === 'working') return [el('p', { class: 'status mid', role: 'status' }, "The session is working. It isn't waiting for you.")];
  return [];
}
const note = (head, line, button) => el('div', { class: 'note', role: 'status' }, el('b', {}, head), el('p', {}, line), button);

// ---- compose + send -------------------------------------------------------
const canSend = () => !!(last && last.state === 'waiting' && last.wait && !sending);
function updateSend() { $('send').disabled = !canSend() || !$('box').value.trim(); }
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
    [['Lock it in', () => { closeSheet(); post({ kind: 'lockin', n: o.n, wait }); }, true], ['Back', closeSheet]]);
}

// One send attempt, text or lock-in, against the wait it was made for. "Try
// again" resends the same attempt, so a session that moved on meanwhile
// answers stale_wait rather than taking the answer for a different question.
async function post(attempt) {
  if (!last) return;
  const forTask = task;
  const body = attempt.kind === 'text' ? { task, wait: attempt.wait, text: attempt.text } : { task, wait: attempt.wait, option: attempt.n };
  sending = true; updateSend();
  try {
    const { status, data } = await api(attempt.kind === 'text' ? '/api/send' : '/api/lockin', body);
    if (status === 200 && data.ok) {
      if (attempt.kind === 'text') {
        store.set('sent:' + forTask, JSON.stringify({ message: data.message, text: attempt.text }));
        store.set('draft:' + forTask, null);
        if (task === forTask && $('box').value === attempt.text) $('box').value = '';
      } else toast('Sent: ' + data.sent);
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
function refused(data, attempt) {
  const reason = data && data.reason, kept = attempt.kind === 'text' ? ' Your text is kept.' : ' Nothing was locked in.';
  if (reason === 'session_ended') openSheet('This session has ended', 'Your text is kept below so you can copy it to the desk.', [], [['Close', closeSheet]]);
  else if (reason === 'stale_wait') openSheet('The session moved on', "It's no longer waiting for that answer (maybe you answered at the desk)." + kept, [], [['Close', closeSheet]]);
  else if (reason === 'empty') toast('There is nothing to send.');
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
// Nothing speaks on its own: only a Listen press, and Voice off silences all.
const synth = window.speechSynthesis;
let speakingId = null, speechJob = 0;
function speak(turn) {
  if (speakingId === turn.id) return hush();
  hush();
  if (!synth) return toast("This browser can't read aloud.");
  const job = ++speechJob, utter = new SpeechSynthesisUtterance(turn.say || turn.text);
  utter.lang = 'en-NZ'; utter.rate = 0.95;
  const done = () => { if (job === speechJob) { speakingId = null; markSpeakers(); } };
  const mute = () => { if (job === speechJob) { done(); toast("No voice came out. Check the phone's text-to-speech voice."); } };
  utter.onend = done;
  utter.onerror = e => (e.error === 'interrupted' || e.error === 'canceled' ? done() : mute());
  speakingId = turn.id; markSpeakers(); synth.speak(utter);
  // Some phones accept the utterance and never speak: say so rather than hang.
  setTimeout(() => { if (job === speechJob && speakingId && !synth.speaking && !synth.pending) mute(); }, 2500);
}
function hush() { speechJob++; speakingId = null; if (synth) { synth.resume(); synth.cancel(); } markSpeakers(); }
function markSpeakers() {
  document.querySelectorAll('.spk').forEach(b => {
    const on = b.dataset.turn === speakingId;
    b.setAttribute('aria-pressed', on); b.textContent = on ? 'Stop' : 'Listen';
    b.setAttribute('aria-label', on ? 'Stop reading' : 'Read this aloud');
  });
}
function showVoice() { $('voice').setAttribute('aria-pressed', voiceOn); $('voice').textContent = voiceOn ? 'Voice on' : 'Voice off'; }
$('voice').addEventListener('click', () => {
  voiceOn = !voiceOn; store.set('voice', voiceOn ? 'on' : 'off'); showVoice();
  if (!voiceOn) hush();
});

// ---- demo controls ----------------------------------------------------------
function showArmed(next) {
  const choice = DEMO_CHOICES.find(([k]) => k === next);
  $('demo-pill').textContent = next && next !== 'none' && choice ? 'Demo: ' + choice[1] : 'Demo';
}
async function demoPost(body, done) {
  try { const r = await api('/api/demo', body); showArmed(r.data.next_failure); closeSheet(); toast(done(r.data)); }
  catch (e) { if (!(e instanceof Unreachable)) throw e; toast("Can't reach the desktop."); }
  refresh();
}
const resetDemo = () => demoPost({ reset: true }, () => 'Demo reset: all three tasks are waiting again.');
$('demo-pill').addEventListener('click', async () => {
  let armed;
  try { armed = (await api('/api/demo')).data.next_failure; }
  catch (e) { if (!(e instanceof Unreachable)) throw e; return toast("Can't reach the desktop."); }
  openSheet('Demo controls', 'What should the next send do?', [
    ...DEMO_CHOICES.map(([k, label]) => el('button', { class: 'b', 'aria-pressed': k === armed,
      on: () => demoPost({ next: k }, d => 'Next send: ' + DEMO_CHOICES.find(([c]) => c === d.next_failure)[1]) }, label)),
    el('a', { href: '/check' }, 'Connection check')],
    [['Reset demo', resetDemo], ['Close', closeSheet]]);
});

showVoice();
refresh();
