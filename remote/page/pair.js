/* Ground Control remote: pairing. `gc remote` prints a one-time link,
   /pair#<code>. The code rides in the fragment, so it is never in a request
   line or a log; this page posts it once to /api/pair, and a right code sets
   this phone's device cookie (remote/auth.py). Server text reaches the page
   as text only. */
'use strict';
(async () => {
  const $ = id => document.getElementById(id);
  const say = (head, line) => { $('pair-head').textContent = head; $('pair-line').textContent = line; };
  const code = location.hash.slice(1);   // token_urlsafe: nothing to decode
  // The link works once: take it out of the address bar and the history.
  history.replaceState(null, '', '/pair');
  if (!code) return say('No pairing code', 'Open the pairing link `gc remote` printed on the desktop, on this phone.');
  let res, data = {};
  try {
    res = await fetch('/api/pair', { method: 'POST', body: JSON.stringify({ code }),
      headers: { 'Content-Type': 'application/json', 'X-GC-Remote': '1' } });
    try { data = await res.json(); } catch {}
  } catch { return say("Can't reach the desktop", 'Is `gc remote` running? Then open the link again.'); }
  if (res.ok && data.ok) { say('Paired', 'This phone can use the remote now.'); $('pair-go').hidden = false; return; }
  if (res.status === 404) return say('Nothing to pair', 'The remote is running as the demo, which needs no pairing.');
  say("That link didn't work", data.reason === 'wrong_code'
    ? 'The code is wrong. Open the link exactly as `gc remote` printed it.'
    : 'It was used already, or it is over 10 minutes old, or too many wrong codes were tried. Restart `gc remote` for a new link.');
})();
