"""An agent's reply, read for the phone: a closed list of blocks the page
draws, and the spoken form read from the same blocks.

The reply is agent-authored text, so nothing here produces markup. The
page gets data — a block kind from a fixed set and the strings inside it —
and puts every string in as a text node (`remote/page/app.js`,
`blocksEl`). This module is the one reader of the reply's formatting, for
the eye and the ear alike (slice 4's speech runs on the server too).

Block kinds (`k`):

- `h`    a heading: `runs`
- `p`    a paragraph: `runs`
- `li`   a list item: `runs`, `d` (depth, 0-3), `n` (`"3."` for a numbered
         item, None for a bullet)
- `pre`  a code block, or a table shown as one: `text`, verbatim

A run is `{"s": style, "t": text}`; style is "" (plain), "b", "i", "bi"
or "code"; a link is `{"s": "a", "t": label, "u": target}`, shown as text
and never followed (the target is the agent's).

Out of the subset, on purpose: tables become a code block (alignment
kept), blockquote markers and horizontal rules are dropped, anything else
shows as the characters it is. A reply over MAX_FORMATTED characters is
shown as plain paragraphs, unparsed.
"""

import re

MAX_FORMATTED = 20000
MAX_DEPTH = 3

FENCE_RE = re.compile(r" {0,3}(`{3,}|~{3,})")
# The closing hashes are cut in Python (_heading): a lazy body with an
# optional closing run backtracks across a line of blanks (critique r4 R1).
HEADING_RE = re.compile(r" {0,3}#{1,6}[ \t]+(.*)$")
RULE_RE = re.compile(r" {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
ITEM_RE = re.compile(r"([ \t]*)([-*+]|\d{1,3}[.)])[ \t]+(.*)$")
QUOTE_RE = re.compile(r"[ \t]{0,3}>[ \t]?")
TABLE_RE = re.compile(r"[ \t]*\|")
TABLE_RULE_RE = re.compile(r"[ \t]*\|?(?:[ \t]*:?-+:?[ \t]*\|)+[ \t]*(?::?-+:?[ \t]*)?$")

# Inline, one alternation, earliest match wins (finditer). Every body is a
# negated class or alternatives that differ in their first character, so
# no pattern backtracks across the line (test_richtext times each one
# against its own worst input).
INLINE_RE = re.compile(
    r"\\(?P<esc>[\\`*_\[\]()#>|~!-])"
    r"|``(?P<code2>[^\n]+?)``"
    r"|`(?P<code>[^`\n]+)`"
    r"|\[(?P<label>[^\[\]\n]+)\]\((?P<url>[^()\[\]\s]+)\)"
    r"|\*\*\*(?P<bi>[^*\n]+)\*\*\*"
    r"|\*\*(?P<b>(?:[^*\n]|\*[^*\n]+\*)+)\*\*"
    r"|(?<![\w_])__(?P<b2>[^_\n]+)__(?![\w_])"
    r"|\*(?P<i>[^*\s](?:[^*\n]*[^*\s])?)\*"
    r"|(?<![\w_])_(?P<i2>[^_\s](?:[^_\n]*[^_\s])?)_(?![\w_])")


def _runs(text, style=""):
    """Inline runs of one paragraph's text."""
    out = []

    def add(s, t, **kw):
        if not t:
            return
        if out and out[-1]["s"] == s and not kw and "u" not in out[-1]:
            out[-1]["t"] += t
        else:
            out.append(dict({"s": s, "t": t}, **kw))

    pos = 0
    for m in INLINE_RE.finditer(text):
        add(style, text[pos:m.start()])
        pos = m.end()
        g = m.groupdict()
        if g["esc"] is not None:
            add(style, g["esc"])
        elif g["code2"] is not None or g["code"] is not None:
            body = g["code2"] if g["code2"] is not None else g["code"]
            if body.startswith(" ") and body.endswith(" ") and body.strip():
                body = body[1:-1]
            add("code", body)
        elif g["label"] is not None:
            add("a", g["label"], u=g["url"])
        elif g["bi"] is not None:
            add("bi", g["bi"])
        elif g["b"] is not None or g["b2"] is not None:
            inner = g["b"] if g["b"] is not None else g["b2"]
            for r in _runs(inner, "b"):
                add(r["s"], r["t"], **({"u": r["u"]} if "u" in r else {}))
        else:
            add("bi" if style == "b" else "i",
                g["i"] if g["i"] is not None else g["i2"])
    add(style, text[pos:])
    return out


def _heading(body):
    """A heading's text without its optional closing `#` run."""
    body = body.rstrip(" \t")
    bare = body.rstrip("#")
    if bare != body and (not bare or bare[-1] in " \t"):
        body = bare.rstrip(" \t")
    return body


def blocks(text):
    """The reply's blocks, in order."""
    text = (text or "").replace("\r\n", "\n")
    if len(text) > MAX_FORMATTED:
        return [{"k": "p", "runs": [{"s": "", "t": p.strip()}]}
                for p in re.split(r"\n\s*\n", text) if p.strip()]
    out, para = [], []

    def flush():
        if para:
            out.append({"k": "p", "runs": _runs(" ".join(para))})
            para.clear()

    lines = text.split("\n")
    i = 0
    while i < len(lines):
        ln = lines[i]
        fence = FENCE_RE.match(ln)
        if fence:
            flush()
            mark, body = fence.group(1), []
            i += 1
            while i < len(lines) and not (
                    lines[i].strip().startswith(mark[0] * len(mark))
                    and not lines[i].strip().strip(mark[0])):
                body.append(lines[i])
                i += 1
            out.append({"k": "pre", "text": "\n".join(body)})
            i += 1
            continue
        if TABLE_RE.match(ln):
            flush()
            rows = []
            while i < len(lines) and TABLE_RE.match(lines[i]):
                rows.append(lines[i].strip())
                i += 1
            out.append({"k": "pre", "text": "\n".join(rows), "table": True})
            continue
        quote = QUOTE_RE.match(ln)
        if quote:
            ln = ln[quote.end():]
        heading = item = None
        if not ln.strip():
            flush()
        elif RULE_RE.match(ln):
            flush()
        elif (heading := HEADING_RE.match(ln)):
            flush()
            out.append({"k": "h", "runs": _runs(_heading(heading.group(1)))})
        elif (item := ITEM_RE.match(ln)):
            flush()
            indent, mark, body = item.groups()
            parts = [body]
            # Continuation lines: indented, and not a block of their own.
            while i + 1 < len(lines) and lines[i + 1][:1] in (" ", "\t") \
                    and lines[i + 1].strip() and not ITEM_RE.match(lines[i + 1]) \
                    and not FENCE_RE.match(lines[i + 1]):
                i += 1
                parts.append(lines[i].strip())
            depth = min(len(indent.expandtabs(4)) // 2, MAX_DEPTH)
            out.append({"k": "li", "d": depth,
                        "n": None if mark in "-*+" else mark[:-1] + ".",
                        "runs": _runs(" ".join(parts))})
        else:
            para.append(ln.strip())
        i += 1
    flush()
    return out


# ---- the spoken form -----------------------------------------------------

# Leftover markers only: a `*` or backtick run touching a word (an
# unclosed `**bold`), `~~`, and a lone `#`, `>` or `|`. "2 * 3" and "~/x"
# are read as written (critique r4 R2).
_STRAY_RE = re.compile(r"(?<=\S)[*`]+|[*`]+(?=\S)|~~|(?<!\S)#+(?=\s)"
                       r"|(?<!\S)[>|](?=\s)")


def _plain(runs):
    return "".join(r["t"] for r in runs)


def _sentence(s):
    s = " ".join(s.split())
    return s if not s or s[-1] in ".!?:;" else s + "."


def _cells(row):
    return [c.strip() for c in row.strip().strip("|").split("|")]


def spoken(bs):
    """The blocks as one text to read aloud: no markdown symbols. A code
    block is not read out; a table is read row by row, cells comma-joined."""
    out = []
    for b in bs:
        if b["k"] == "pre" and b.get("table"):
            for row in b["text"].split("\n"):
                if not TABLE_RULE_RE.match(row):
                    out.append(_sentence(", ".join(
                        _plain(_runs(c)) for c in _cells(row) if c)))
        elif b["k"] == "pre":
            out.append("Code shown on screen.")
        elif b["k"] in ("h", "li"):
            # A numbered item keeps its number: "1. Postgres. 2. SQLite."
            out.append(_sentence((b.get("n") or "") + " " + _plain(b["runs"])))
        else:
            out.append(" ".join(_plain(b["runs"]).split()))
    text = "\n".join(s for s in out if s)
    return re.sub(r"[ \t]{2,}", " ", _STRAY_RE.sub("", text)).strip()


def read(text):
    """(blocks, spoken) for one reply."""
    bs = blocks(text)
    return bs, spoken(bs)
