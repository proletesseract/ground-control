"""The remote's door: a Host allowlist, one-time pairing, a device cookie.

Any process on the desktop can reach the server's loopback port (and,
through localhost forwarding, anything on the Windows side), and a page
in a browser there can try a DNS-rebinding trick. So:

- Host allowlist: a request's Host header must be 127.0.0.1:<port>,
  localhost:<port>, or a host added with `gc remote --host NAME:PORT`
  (the tailnet name `tailscale serve` forwards unchanged, F24). Else 421,
  for every request, static ones included.
- Pairing: at start the live server makes a one-time code, held in memory
  only, good for 10 minutes and one use, burned after 5 wrong tries. The
  phone opens /pair#<code> (a fragment: never sent in a request line, so
  never in a log), and a correct code mints a device token.
- The device cookie: every /api/* call but /api/pair carries it. Only
  the token's sha256 is stored, compared in constant time.

The config lives in $XDG_CONFIG_HOME/gc-remote/devices.json (default
~/.config): outside the instance and every work repo, so no container
mounts it. The directory is 0700, the file 0600, written atomically.
Stdlib only.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

COOKIE = "gcr"
COOKIE_MAX_AGE = 365 * 86400
CODE_TTL = 600
CODE_TRIES = 5
NAME_MAX = 80

LABEL = r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?"
HOST_RE = re.compile(r"(%s(?:\.%s)*):(\d{1,5})" % (LABEL, LABEL))


def config_dir():
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "gc-remote"


def _digest(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def normal_host(text):
    """`NAME:PORT` lowercased, or None if it is not one."""
    h = (text or "").strip().lower()
    m = HOST_RE.fullmatch(h)
    if not m or not 1 <= int(m.group(2)) <= 65535:
        return None
    return h


class Store:
    """devices.json: paired devices and configured hosts. Read on every
    check, so `gc remote --forget-devices` takes effect in a running
    server at once."""

    def __init__(self, directory=None):
        self.dir = Path(directory) if directory else config_dir()
        self.path = self.dir / "devices.json"
        self._lock = threading.Lock()

    def load(self, strict=False):
        """The config. A missing file is an empty one. A damaged one
        raises ValueError when `strict` (startup says so); otherwise it
        reads as empty, so nothing is admitted (fail closed)."""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not (isinstance(data, dict)
                    and isinstance(data.get("devices", []), list)
                    and isinstance(data.get("hosts", []), list)):
                raise ValueError("not a gc-remote devices file")
        except FileNotFoundError:
            data = {}
        except (OSError, ValueError) as e:
            if strict:
                raise ValueError("%s: %s" % (self.path, e))
            data = {}
        return {"devices": [d for d in data.get("devices", [])
                            if isinstance(d, dict)
                            and isinstance(d.get("hash"), str)],
                "hosts": [h for h in data.get("hosts", [])
                          if isinstance(h, str)]}

    def _save(self, data):
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)
        fd, tmp = tempfile.mkstemp(dir=self.dir, prefix=".devices.",
                                   suffix=".tmp")   # mkstemp: mode 0600
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=1)
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def hosts(self):
        return [h.lower() for h in self.load()["hosts"]]

    def add_host(self, host):
        """Add NAME:PORT to the allowlist. True if added, False if it was
        there already. ValueError if it is not NAME:PORT."""
        h = normal_host(host)
        if h is None:
            raise ValueError("%r is not NAME:PORT" % host)
        with self._lock:
            data = self.load(strict=True)
            if h in (x.lower() for x in data["hosts"]):
                return False
            data["hosts"].append(h)
            self._save(data)
            return True

    def forget_devices(self):
        """Unpair every device; returns how many there were."""
        with self._lock:
            data = self.load(strict=True)
            n = len(data["devices"])
            data["devices"] = []
            self._save(data)
            return n

    def add_device(self, name):
        """Mint a device token; store only its sha256. Returns the token."""
        token = secrets.token_urlsafe(32)
        name = "".join(c for c in (name or "") if c.isprintable())[:NAME_MAX]
        with self._lock:
            data = self.load(strict=True)
            data["devices"].append({
                "id": secrets.token_hex(8), "name": name or "phone",
                "hash": _digest(token),
                "paired_at": datetime.now(timezone.utc).strftime(
                    "%Y-%m-%dT%H:%M:%SZ")})
            self._save(data)
        return token

    def is_paired(self, token):
        if not token:
            return False
        want = _digest(token).encode()
        ok = False
        for d in self.load()["devices"]:
            # No early exit: every stored hash is compared.
            ok |= hmac.compare_digest(want, d["hash"].encode())
        return ok


def host_allowed(header, port, configured):
    """Exact, case-insensitive match against the allowlist."""
    if not header:
        return False
    h = header.lower()
    return h in ("127.0.0.1:%d" % port, "localhost:%d" % port) \
        or h in configured


class Pairing:
    """The one-time pairing code: in memory only, CODE_TTL seconds, one
    use, burned after CODE_TRIES wrong tries."""

    def __init__(self, clock=time.time):
        self._clock = clock
        self._lock = threading.Lock()
        self.code = secrets.token_urlsafe(24)
        self.expires = clock() + CODE_TTL
        self.tries = 0

    def redeem(self, code):
        """"ok" (the code is now spent), "wrong", or "gone" (used,
        expired or burned: restart the server for a new one)."""
        with self._lock:
            if self.code is None or self._clock() > self.expires:
                self.code = None
                return "gone"
            if isinstance(code, str) and hmac.compare_digest(
                    code.encode("utf-8"), self.code.encode("utf-8")):
                self.code = None
                return "ok"
            self.tries += 1
            if self.tries >= CODE_TRIES:
                self.code = None
            return "wrong"


def cookie_token(header):
    """The device token from a Cookie header, or None. Parsed by hand:
    http.cookies raises on a malformed cookie and drops the rest."""
    for part in (header or "").split(";"):
        k, sep, v = part.strip().partition("=")
        if sep and k == COOKIE and v:
            return v
    return None


def set_cookie(token):
    return ("%s=%s; HttpOnly; Secure; SameSite=Strict; Path=/; Max-Age=%d"
            % (COOKIE, token, COOKIE_MAX_AGE))
