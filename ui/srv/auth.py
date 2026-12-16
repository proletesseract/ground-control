"""Auth — the Jupyter localhost pattern, hardened per the design's
threat model (D5, FM-M1/M2): the adversary is a hostile WEBSITE in the
same browser (DNS rebinding, CSRF, drive-by localhost scans), never a
hostile local user.

The walls, in request order:
1. Host allowlist — 127.0.0.1:<port> / localhost:<port> only. Kills DNS
   rebinding: a rebound hostname carries the attacker's Host header.
2. Per-launch token, URL -> cookie exchange. The launch URL carries
   `?token=`; the server swaps it for an HttpOnly SameSite=Lax session
   cookie and redirects to strip the token from the address bar. Both
   secrets die with the process, so a restart is a re-login via the
   freshly printed URL.
3. Cookie gate on EVERYTHING else — static files included. No session,
   no bytes: 401.
4. Mutation gate: non-GET requests additionally need (a) an Origin
   header EXACTLY equal to one of our own origins (or the single
   --dev-origin, default off), (b) the custom `X-GC-UI: 1` header, and
   (c) a JSON content type. (b) is the load-bearing one: a custom
   header makes every cross-origin attempt preflight, and we never
   answer OPTIONS with CORS approval, so the browser refuses to send
   the real request. SameSite=Lax already keeps the cookie off
   cross-site POSTs; these are the layers behind it.

Cookie name embeds port + a root-path hash (gcui_<port>_<hash8>) so two
instances' sessions never collide in the shared localhost cookie jar.
"""
import hashlib
import secrets

TOKEN_QUERY = "token"
MUTATION_HEADER = "X-GC-UI"


class Auth:
    def __init__(self, root, port, dev_origin=None):
        self.token = secrets.token_urlsafe(32)
        self._session = secrets.token_urlsafe(32)
        root_hash = hashlib.sha256(
            str(root).encode("utf-8")).hexdigest()[:8]
        self.cookie_name = "gcui_%d_%s" % (port, root_hash)
        self._hosts = {"127.0.0.1:%d" % port, "localhost:%d" % port}
        self._origins = {"http://%s" % h for h in self._hosts}
        if dev_origin:
            self._origins.add(dev_origin)

    # -- wall 1: every request -------------------------------------------
    def host_ok(self, host):
        return (host or "").lower() in self._hosts

    # -- wall 2: the exchange --------------------------------------------
    def token_ok(self, presented):
        # isascii() first: compare_digest raises TypeError on non-ASCII
        # str input, and a hostile query string must get a refusal, not
        # a dropped connection (critique r1 R3). Our secrets are
        # token_urlsafe, always ASCII.
        if not presented or not presented.isascii():
            return False
        return secrets.compare_digest(presented, self.token)

    def session_cookie(self):
        """The Set-Cookie value minting a session. Not `Secure` — this is
        plain-http loopback by design; HttpOnly + SameSite=Lax + the
        origin walls are the protections that apply here."""
        return ("%s=%s; HttpOnly; SameSite=Lax; Path=/"
                % (self.cookie_name, self._session))

    # -- wall 3: the cookie gate -----------------------------------------
    def session_ok(self, cookie_header):
        # EVERY cookie of our name is tried, not the first: any localhost
        # page can SET one (cookies are not port-scoped), and the browser
        # sends both — first-match-wins let a planted cookie lock the
        # session out (review r1 critique B6). Same non-ASCII guard as
        # token_ok: a planted value must fail, never throw.
        for part in (cookie_header or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == self.cookie_name and value.isascii() \
                    and secrets.compare_digest(value, self._session):
                return True
        return False

    # -- wall 4: mutations -----------------------------------------------
    def mutation_ok(self, origin, marker_header, content_type):
        """(ok, reason). Origin must be EXACTLY one of ours — absent
        fails too (every current browser sends Origin on same-origin
        non-GET fetches; a client that omits it is not the page we
        served)."""
        if origin not in self._origins:
            return False, "origin %r is not this UI" % (origin,)
        if marker_header != "1":
            return False, "missing %s header" % MUTATION_HEADER
        ct = (content_type or "").split(";")[0].strip().lower()
        if ct != "application/json":
            return False, "mutations are application/json only"
        return True, None
