"""Frontmatter document grammar — parse once, splice bytes.

The ONE reader of a backlog file's byte-level shape, shared by the
read adapter (kinds/backlog.py) and the write path (write.py) so the
two can never disagree about what a file contains (one grammar, loud
arms — build playbook). No schema knowledge, no tree knowledge, no
filesystem access: text in, structure and splices out.

Write mechanism (spike-verified): PyYAML `compose()`
marks carry character offsets into the original string; edits splice
replacement text at those offsets and untouched bytes NEVER pass
through a serializer — byte-identity for everything not edited holds
by construction, including engine-written inline comments (F2, F9).

Needs-repair conditions (design AC2): YAML that does not parse,
duplicate top-level keys (PyYAML composes them silently, last wins —
F37's caveat, so the walk below detects them explicitly), and
anchor/alias/tag nodes (a splice cannot know what an alias expands
to). Files in these states are rendered with their error and every
write to them is refused; the raw-editor path is the repair vehicle.
"""
import json
import re

import yaml

BOM = "﻿"


class DocError(Exception):
    """This file cannot be safely spliced; .reason says why. Readers
    render it as a needs-repair row; writers refuse with it."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class Doc(object):
    """A split + parsed frontmatter document, ranges retained.

    Offsets in .fields are into .text — the EXACT string handed to
    parse() — so splices slice the same string that was composed
    (marks are character offsets, safe because both are the same
    Python str: F37).
    """

    def __init__(self, text, bom, eol, fm_start, fm_end, body_start,
                 fields, values):
        self.text = text
        self.bom = bom            # "" or the BOM that led the file
        self.eol = eol            # dominant line ending, "\n" or "\r\n"
        self.fm_start = fm_start  # offset of the first byte AFTER the
                                  # opening delimiter line
        self.fm_end = fm_end      # offset of the closing delimiter line
        self.body_start = body_start  # offset of the first byte after
                                      # the closing delimiter line
        self.fields = fields      # {key: (key_start, val_start, val_end)}
        self.values = values      # {key: loaded value} (last-wins ONLY
                                  # after the dupe check has passed)

    # -------------------------------------------------------- queries --

    def value(self, key, default=None):
        return self.values.get(key, default)

    def has(self, key):
        return key in self.fields

    def body(self):
        return self.text[self.body_start:]

    # -------------------------------------------------------- splices --

    def replace_value(self, key, value):
        """(start, end, replacement) splicing this key's VALUE bytes —
        the inline comment and everything else on the line survive."""
        if key not in self.fields:
            raise KeyError(key)
        _, vs, ve = self.fields[key]
        return (vs, ve, format_value(value))

    def append_field(self, key, value):
        """(start, end, replacement) inserting `key: value` as the LAST
        frontmatter line, before the closing delimiter."""
        line = "%s: %s%s" % (key, format_value(value), self.eol)
        return (self.fm_end, self.fm_end, line)

    def remove_field(self, key):
        """(start, end, "") removing the key's whole line(s), trailing
        comment included."""
        if key not in self.fields:
            raise KeyError(key)
        ks, _, ve = self.fields[key]
        # From the start of the key's line to the start of the line
        # after the value ends (the value may span lines; the trailing
        # comment sits between value end and the newline).
        line_start = self.text.rfind("\n", 0, ks) + 1
        nl = self.text.find("\n", ve)
        line_end = len(self.text) if nl == -1 else nl + 1
        return (line_start, line_end, "")

    def replace_body(self, new_body):
        """(start, end, replacement) swapping everything after the
        closing delimiter line. Frontmatter bytes untouched. The NEW
        body's line endings are normalized to the file's dominant EOL
        here, once, for every writer — callers compose with plain \\n
        (an MDEditor buffer, a resolve note) and a CRLF file must not
        come out mixed (critique r1 B4). Untouched-bytes preservation
        is about bytes the caller did NOT supply; this text is the
        caller's own."""
        if self.eol != "\n":
            new_body = new_body.replace("\r\n", "\n").replace(
                "\n", self.eol)
        return (self.body_start, len(self.text), new_body)

    def apply(self, splices):
        """The new document text after applying splices — each a
        (start, end, replacement) from the methods above, against THIS
        parse. Applied back-to-front so earlier offsets stay valid;
        overlapping splices are a caller bug and refused."""
        ordered = sorted(splices, key=lambda s: (s[0], s[1]), reverse=True)
        for later, earlier in zip(ordered, ordered[1:]):
            if earlier[1] > later[0]:
                raise ValueError("overlapping splices")
        out = self.text
        for start, end, repl in ordered:
            out = out[:start] + repl + out[end:]
        return self.bom + out


def parse(raw):
    """Split + compose one backlog file. Returns a Doc, or raises
    DocError for every needs-repair condition."""
    bom = ""
    text = raw
    if text.startswith(BOM):
        bom, text = BOM, text[len(BOM):]

    eol = "\r\n" if text.count("\r\n") * 2 > text.count("\n") else "\n"

    m = re.match(r"^---[ \t]*\r?\n", text)
    if not m:
        raise DocError("no frontmatter block (missing opening ---)")
    fm_start = m.end()
    close = re.search(r"(?m)^(---|\.\.\.)[ \t]*(\r?\n|\Z)", text[fm_start:])
    if not close:
        raise DocError("frontmatter never closes (missing closing ---)")
    fm_end = fm_start + close.start()
    body_start = fm_start + close.end()

    fm_text = text[fm_start:fm_end]
    try:
        # Anchors and aliases are visible only on the EVENT stream —
        # composed Node objects carry no anchor attribute, and the
        # composer silently resolves an alias into the anchored node.
        for ev in yaml.parse(fm_text):
            if isinstance(ev, yaml.AliasEvent):
                raise DocError("frontmatter uses a YAML alias (*%s)"
                               % ev.anchor)
            if getattr(ev, "anchor", None):
                raise DocError("frontmatter uses a YAML anchor (&%s)"
                               % ev.anchor)
        node = yaml.compose(fm_text)
    except DocError:
        raise
    except yaml.YAMLError as e:
        raise DocError("frontmatter does not parse: %s" % _oneline(e))
    if node is None:
        raise DocError("frontmatter block is empty")
    if not isinstance(node, yaml.MappingNode):
        raise DocError("frontmatter is not a key: value mapping")
    if node.flow_style:
        # A line-scoped remover cannot edit a mapping whose keys share
        # lines (critique r1 B1: remove_field on {a: 1, b: 2} takes
        # neighbours and the brace with it). Top level only — nested
        # flow SEQUENCES (related: [a, b], the template's own spelling)
        # stay legal.
        raise DocError(
            "frontmatter is a flow-style mapping ({...}) — block style "
            "(one key per line) is required")

    _refuse_exotic(node)

    fields, values = {}, {}
    seen = set()
    for key_node, val_node in node.value:
        if not isinstance(key_node, yaml.ScalarNode):
            raise DocError("non-scalar mapping key in frontmatter")
        key = key_node.value
        if key in seen:
            # PyYAML composes duplicates without error, last wins —
            # exactly the silent data loss a write must refuse (F37).
            raise DocError("duplicate key %r in frontmatter" % key)
        seen.add(key)
        fields[key] = (fm_start + key_node.start_mark.index,
                       fm_start + val_node.start_mark.index,
                       fm_start + val_node.end_mark.index)
        try:
            values[key] = yaml.safe_load(
                fm_text[val_node.start_mark.index:val_node.end_mark.index])
        except yaml.YAMLError as e:
            raise DocError("value of %r does not load: %s"
                           % (key, _oneline(e)))

    return Doc(text, bom, eol, fm_start, fm_end, body_start, fields, values)


def _refuse_exotic(node, _depth=0):
    """Custom tags anywhere in the mapping — a splice edits bytes it
    can see, and a tag makes bytes mean something it cannot see.
    (Anchors/aliases are refused off the event stream in parse().)"""
    if _depth > 32:
        raise DocError("frontmatter nesting too deep")
    if isinstance(node, yaml.Node):
        if node.tag.startswith("!"):
            raise DocError("frontmatter uses a custom tag (%s)" % node.tag)
        if isinstance(node, yaml.MappingNode):
            for k, v in node.value:
                _refuse_exotic(k, _depth + 1)
                _refuse_exotic(v, _depth + 1)
        elif isinstance(node, yaml.SequenceNode):
            for v in node.value:
                _refuse_exotic(v, _depth + 1)


_PLAIN_SAFE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _./+-]*$")


def format_value(value):
    """A single-line YAML scalar (or flow list) for a spliced value.

    Strings that are unambiguously plain-safe are emitted bare; every
    other string is emitted as a DOUBLE-QUOTED single-line scalar via
    json.dumps (JSON string syntax is valid YAML double-quoted syntax,
    escapes included), so multi-line and adversarial values survive as
    exactly what the UI showed (AC7). Floats are the rank path's and
    arrive pre-checked against its format invariant (FM-10)."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, (int, float)):
        return json.dumps(value)
    if isinstance(value, (list, tuple)):
        return "[%s]" % ", ".join(format_value(v) for v in value)
    s = str(value)
    if _PLAIN_SAFE_RE.match(s) and s.rstrip() == s:
        loaded = yaml.safe_load(s)
        if isinstance(loaded, str) and loaded == s:
            return s
    return json.dumps(s, ensure_ascii=False)


def _oneline(exc):
    return " ".join(str(exc).split())
