"""The ONLY path from the remote to a session's keyboard (D20).

A phone message is typed into the session's terminal through the Docker
Engine attach API (F31): the bytes arrive as if typed at the desk. So
everything that reaches a terminal is checked here first, by ONE
allowlist filter, and a message that fails it is refused, never cleaned:
the page keeps the text and says why, and nothing is guessed at.

Every message is untrusted, typed or dictated alike (voice-to-text runs
through a model). The filter therefore refuses anything that could act
on the terminal rather than be read by the agent: control and invisible
characters (an ESC could end the paste early, a CR presses Enter), a
leading "/" or "!" (a slash command, a shell escape), and any line that
fakes a lock-in or a second phone message.

What goes in is a bracketed paste, then Enter as a separate write (F32):
one prompt with its line breaks. The paste opens with a blank line so a
half-typed desk line is not joined onto the header.

Nothing else in remote/ may open the Docker socket. Stdlib only.
"""
import json
import os
import re
import socket
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
from gclib import CONTAINER_PREFIX  # noqa: E402

HEADER = "PHONE MESSAGE FROM THE OPERATOR:"     # every phone message's first line
LOCKIN_PREFIX = "LOCK-IN from the phone:"       # demo.lockin_line's prefix
MAX_CHARS = 4000

PASTE_START = b"\x1b[200~"
PASTE_END = b"\x1b[201~"
ENTER = b"\r"
# Between the paste and Enter, so the terminal has taken the paste whole.
ENTER_AFTER = 0.3
TIMEOUT = 5
# An inspect answer is a few KB; anything far bigger is not Docker.
MAX_INSPECT = 4 * 1024 * 1024

# Categories refused on top of str.isprintable(): format characters (bidi
# overrides, zero-width joiners), controls, surrogates, private use,
# unassigned, and the line/paragraph separators.
BAD_CATEGORIES = {"Cf", "Cc", "Cs", "Co", "Cn", "Zl", "Zp"}

# gc launch names every container CONTAINER_PREFIX + its launch id, and
# the launch id is lib/events.py new_id(): a lowercase UUID string.
CONTAINER_RE = re.compile(re.escape(CONTAINER_PREFIX)
                          + r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}"
                            r"-[0-9a-f]{4}-[0-9a-f]{12}")


class Refused(Exception):
    """The message, or the session, is refused. `reason` is the token the
    page shows a sentence for; `detail` is for the log."""

    def __init__(self, reason, detail=""):
        super().__init__("%s: %s" % (reason, detail) if detail else reason)
        self.reason, self.detail = reason, detail


class Unreachable(Exception):
    """The desktop cannot type: the Docker socket did not answer."""

    def __init__(self, detail=""):
        super().__init__(detail)
        self.detail = detail


class MaybeTyped(Unreachable):
    """The socket failed after the attach opened: some or all of the paste,
    perhaps not the Enter, may be sitting in the session's prompt box. The
    caller must not invite a retry, which would paste a second copy behind
    it (critique r3 D-def4)."""


# ---- the filter ----------------------------------------------------------

def _check_chars(text):
    if not text.strip():
        raise Refused("empty", "nothing but whitespace")
    if len(text) > MAX_CHARS:
        raise Refused("too_long", "%d characters, at most %d"
                      % (len(text), MAX_CHARS))
    for i, ch in enumerate(text):
        if ch in "\n\t":
            continue
        if not ch.isprintable() or unicodedata.category(ch) in BAD_CATEGORIES:
            raise Refused("control_char", "U+%04X at %d" % (ord(ch), i))


def _starts(line, prefix):
    return line.lstrip().casefold().startswith(prefix.casefold())


def check_text(text):
    """Return `text` unchanged, or raise Refused. Allow, never clean."""
    _check_chars(text)
    if text.lstrip()[0] in "/!":
        raise Refused("command", "starts with %r" % text.lstrip()[0])
    lines = text.split("\n")
    if any(_starts(line, LOCKIN_PREFIX) for line in lines):
        raise Refused("lockin_prefix", "a line fakes a lock-in")
    if any(_starts(line, HEADER) for line in lines):
        raise Refused("header", "a line fakes a phone message")
    return text


class _Framed(bytes):
    """Bytes built by message_bytes or lockin_bytes, and only by them.
    type_into refuses anything else, so a caller cannot reach the keyboard
    without passing the filter: the wall is the type, not a convention."""


def _framed(body):
    return _Framed(PASTE_START + ("\n" + body).encode("utf-8") + PASTE_END)


def message_bytes(text):
    """The paste for a typed message: a blank line, HEADER, the text.
    Enter is not in it: type_into sends it as a write of its own."""
    return _framed(HEADER + "\n" + check_text(text))


def lockin_bytes(line):
    """The paste for a lock-in. `line` is demo.lockin_line(option): it is
    its own header, so no HEADER line. One line, so a newline (which
    could carry a second line in from an option title) is refused."""
    if not isinstance(line, str) or not line.startswith(LOCKIN_PREFIX):
        raise Refused("lockin_prefix", "not a lock-in line")
    _check_chars(line)
    if "\n" in line:
        raise Refused("control_char", "a lock-in is one line")
    return _framed(line)


# ---- the Docker socket ------------------------------------------------------

def socket_path():
    """The unix socket of the daemon `gc launch`'s docker CLI talks to.
    DOCKER_HOST wins, as it does for the CLI; without it the CLI is ASKED
    for its current context's endpoint (DOCKER_CONTEXT and the CLI's own
    config decide it, and are left to decide it), never read by hand.
    Anything but a local unix socket is refused: typing to another daemon
    would read as a session that ended (critique r3 D-def10). Asked on
    every send, so a context switch needs no restart."""
    host = os.environ.get("DOCKER_HOST", "")
    if not host:
        try:
            r = subprocess.run(
                ["docker", "context", "inspect", "--format",
                 "{{.Endpoints.docker.Host}}"],
                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                timeout=TIMEOUT)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise Unreachable("cannot ask docker for its endpoint: %s" % e)
        if r.returncode != 0:
            raise Unreachable("docker context inspect failed: %s"
                              % r.stderr.strip()[:200])
        host = r.stdout.strip()
    if host.startswith("unix://") and len(host) > len("unix://"):
        return host[len("unix://"):]
    raise Unreachable("Docker's endpoint is %r; the remote types only "
                      "through a local unix socket" % host[:200])


def _connect(path):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(TIMEOUT)
    try:
        s.connect(path)
    except BaseException:
        s.close()
        raise
    return s


def _request(s, method, target, extra=""):
    s.sendall(("%s %s HTTP/1.1\r\nHost: docker\r\n%s\r\n"
               % (method, target, extra)).encode("ascii"))


def _read_head(s):
    """(status, {lowercased header: value}, bytes already read past it)."""
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = s.recv(65536)
        if not chunk:
            raise Unreachable("Docker closed the connection mid-answer")
        buf += chunk
        if len(buf) > 65536:
            raise Unreachable("Docker's answer has no end of headers")
    head, rest = buf.split(b"\r\n\r\n", 1)
    lines = head.decode("latin-1").split("\r\n")
    parts = lines[0].split(" ", 2)
    if len(parts) < 2 or not parts[1].isdigit():
        raise Unreachable("not an HTTP answer: %r" % lines[0][:80])
    headers = {}
    for line in lines[1:]:
        k, _, v = line.partition(":")
        headers[k.strip().lower()] = v.strip()
    return int(parts[1]), headers, rest


def _read_exact(s, buf, n):
    while len(buf) < n:
        chunk = s.recv(65536)
        if not chunk:
            raise Unreachable("Docker closed the connection mid-body")
        buf += chunk
    return buf


def _read_body(s, headers, buf):
    """The body, by Content-Length, chunked, or to EOF (Connection: close
    was asked for). Docker answers inspect either way."""
    if "chunked" in headers.get("transfer-encoding", "").lower():
        body = b""
        while True:
            while b"\r\n" not in buf:
                buf = _read_exact(s, buf, len(buf) + 1)
            size, buf = buf.split(b"\r\n", 1)
            try:
                n = int(size.split(b";")[0].strip(), 16)
            except ValueError:
                raise Unreachable("bad chunk size from Docker")
            if n == 0:
                return body
            if len(body) + n > MAX_INSPECT:
                raise Unreachable("Docker's answer is too large")
            buf = _read_exact(s, buf, n + 2)
            body, buf = body + buf[:n], buf[n + 2:]
    if "content-length" in headers:
        try:
            n = int(headers["content-length"])
        except ValueError:
            raise Unreachable("bad Content-Length from Docker")
        if n < 0 or n > MAX_INSPECT:
            raise Unreachable("Docker's answer is too large")
        return _read_exact(s, buf, n)[:n]
    while True:
        chunk = s.recv(65536)
        if not chunk:
            return buf
        buf += chunk
        if len(buf) > MAX_INSPECT:
            raise Unreachable("Docker's answer is too large")


def _inspect(path, container):
    s = _connect(path)
    try:
        _request(s, "GET", "/containers/%s/json" % container,
                 "Connection: close\r\n")
        status, headers, rest = _read_head(s)
        if status == 404:
            raise Refused("session_ended", "no container %s" % container)
        if status != 200:
            raise Unreachable("inspect answered HTTP %d" % status)
        body = _read_body(s, headers, rest)
    finally:
        s.close()
    try:
        info = json.loads(body)
        running = info["State"]["Running"]
        tty = info["Config"]["Tty"]
    except (ValueError, KeyError, TypeError):
        raise Unreachable("inspect answer is not a container")
    if running is not True:
        raise Refused("session_ended", "container %s is not running"
                      % container)
    if tty is not True:
        raise Refused("not_a_terminal", "container %s has no terminal"
                      % container)


def type_into(container, payload, *, sock=None):
    """Type `payload` (from message_bytes or lockin_bytes) into the
    container's terminal, then Enter. `sock` overrides the Docker socket
    path (tests). Raises Refused (bad_container, unfiltered,
    session_ended, not_a_terminal) or Unreachable — MaybeTyped, a kind of
    Unreachable, once any byte of the paste may have gone out."""
    if not isinstance(container, str) or not CONTAINER_RE.fullmatch(container):
        raise Refused("bad_container", "not a gc launch container")
    if type(payload) is not _Framed:
        raise Refused("unfiltered", "not built by message_bytes/lockin_bytes")
    path = sock or socket_path()
    typing = False
    try:
        _inspect(path, container)
        s = _connect(path)
        try:
            _request(s, "POST", "/containers/%s/attach?stream=1&stdin=1"
                     "&stdout=0&stderr=0" % container,
                     "Connection: Upgrade\r\nUpgrade: tcp\r\n"
                     "Content-Type: application/vnd.docker.raw-stream\r\n")
            status, _, _ = _read_head(s)
            if status == 404:
                raise Refused("session_ended", "no container %s" % container)
            if status not in (101, 200):
                raise Unreachable("attach answered HTTP %d" % status)
            typing = True
            s.sendall(payload)
            time.sleep(ENTER_AFTER)
            s.sendall(ENTER)
        finally:
            s.close()
    except OSError as e:   # socket.timeout is an OSError too
        if typing:
            raise MaybeTyped("Docker socket %s, while typing: %s" % (path, e))
        raise Unreachable("Docker socket %s: %s" % (path, e))
