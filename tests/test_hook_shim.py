#!/usr/bin/env python3
"""claude-hook-shim — a Claude hook's "ask" becomes Codex's own approval prompt.

Codex 0.163 fails open on a PreToolUse "ask", so docker/claude-hook-shim.py
answers "allow" with an updatedInput that rewrites the command behind the
hook-ask wrapper, and a decision="prompt" rule for that wrapper makes Codex
ask the human. These tests pin the rewrite: what is rewritten and what is
denied, that the rewritten script still parses into the plain words Codex
matches rules against, that it runs the original command unchanged once approved,
the container's wrapper path (--ask-wrapper) and shell fallback, and that
the image's [rules] prompt rule decides "prompt" for it under the real
`codex execpolicy check` (skipped when codex is not on PATH).
Run: python3 tests/test_hook_shim.py
"""
import json
import os
import pwd
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

ENGINE = Path(__file__).resolve().parent.parent
SHIM = ENGINE / "docker" / "claude-hook-shim.py"
HOOK_ASK = ENGINE / "docker" / "hook-ask"
HOST_WRAPPER = os.path.expanduser("~/.codex/bin/hook-ask")
IMAGE_WRAPPER = "/usr/local/bin/hook-ask"
SHELL = os.environ.get("SHELL") or pwd.getpwuid(os.getuid()).pw_shell or "/bin/sh"
ALLOWED_TOP = {"systemMessage", "hookSpecificOutput"}
ALLOWED_HSO = {"hookEventName", "permissionDecision", "permissionDecisionReason", "updatedInput"}
PASS, FAIL = 0, []


def check(name, cond, detail=""):
    global PASS
    if cond:
        PASS += 1
        print("  ok   %s" % name)
    else:
        FAIL.append(name)
        print("  FAIL %s   %s" % (name, detail))


TMP = Path(tempfile.mkdtemp(prefix="gc-hook-shim-"))
STUB = TMP / "stub.py"
STUB.write_text(r'''
import json, sys
mode = sys.argv[1]
json.load(sys.stdin)
if mode == "ask":
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask",
                      "permissionDecisionReason": "ACME WRITE — explicit approval required. Org(s): x. Action(s): works.create."}}))
elif mode == "deny":
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                      "permissionDecisionReason": "hard no"}}))
elif mode == "exit2":
    print("blocked by stub", file=sys.stderr); sys.exit(2)
''')


def run_shim(mode, tool_input, tool_name="Bash", wrapper=None, env=None):
    argv = [sys.executable, str(SHIM)]
    if wrapper:
        argv += ["--ask-wrapper", wrapper]
    argv += ["--", sys.executable, str(STUB), mode]
    payload = {"hook_event_name": "PreToolUse", "tool_name": tool_name,
               "tool_input": tool_input, "cwd": str(TMP)}
    r = subprocess.run(argv, input=json.dumps(payload), capture_output=True,
                       text=True, env=env)
    return r.returncode, (json.loads(r.stdout) if r.stdout.strip() else None), r.stderr


# Emulates the part of Codex's parse_shell_script_into_commands the rewrite
# relies on: one command, words separated by single spaces, each word a bare
# literal (no leading '=', no glob/expansion chars) or a concatenation of
# '...' raw strings and "'" strings.
TOKEN = re.compile(r"[A-Za-z0-9_@%+=:,./-]+|(?:'[^']*'|\"'\")+")


def codex_plain_words(script):
    pos, words = 0, []
    while pos < len(script):
        m = TOKEN.match(script, pos)
        if not m:
            return None
        w = m.group(0)
        if "'" not in w and w.startswith("="):
            return None  # bare words: Codex refuses '=' (zsh equals expansion)
        words.append(w)
        pos = m.end()
        if pos < len(script):
            if script[pos] != " ":
                return None
            pos += 1
    return shlex.split(script) if words else None


def rewritten(out, wrapper=HOST_WRAPPER, shell=SHELL):
    """The rewritten command when `out` is a well-formed rewrite, else None."""
    if not out or set(out) - ALLOWED_TOP:
        return None
    hso = out.get("hookSpecificOutput") or {}
    if set(hso) - ALLOWED_HSO or hso.get("permissionDecision") != "allow":
        return None
    ui = hso.get("updatedInput") or {}
    if set(ui) != {"command"}:
        return None
    words = shlex.split(ui["command"])
    if words[0] != wrapper or words[1] != "--why" or words[3:6] != ["--", shell, "-c"]:
        return None
    return ui["command"]


TRICKY = [
    "echo hello",
    "echo 'single quoted' \"double $HOME\" | tr a-z A-Z",
    "python3 - <<'PY'\nimport sys\nprint('heredoc', 'it''s', \"x\")\nPY",
    "printf '%s\\n' \"it's\" 'a \"quote\"'",
    "cd /tmp && pwd; echo $((1+2))",
    "FOO=bar sh -c 'echo $FOO'",
    "exit 3",
    "cat",  # reads stdin
    "=echo starts-with-equals || echo fallback",
    "echo '*' ~ {a,b} \\$x `echo bt`",
    "",
]

print("== ask -> allow + updatedInput behind the wrapper ==")
for cmd in TRICKY:
    code, out, _ = run_shim("ask", {"command": cmd})
    w = rewritten(out)
    check("ask rewrites %r" % cmd[:30],
          code == 0 and w is not None and shlex.split(w)[6] == cmd
          and "works.create" in w and codex_plain_words(w) == shlex.split(w), str(out)[:300])

cmd = "ACME_WRITE_APPROVED='yes' curl -X POST https://api.example.com/works.create"
_, out, _ = run_shim("ask", {"command": cmd})
check("a self-asserted approval marker no longer allows: it is rewritten too",
      rewritten(out) is not None and shlex.split(rewritten(out))[6] == cmd, str(out)[:300])
_, out, _ = run_shim("ask", {"command": "curl -X POST x", "sandbox_permissions": "require_escalated"})
check("an escalation flag in the payload changes nothing", rewritten(out) is not None, str(out)[:300])

_, out, _ = run_shim("ask", {"command": "rm -rf /tmp/x"})
wrapped = rewritten(out)
code, out2, _ = run_shim("ask", {"command": wrapped})
check("a command already in the exact wrapped form passes through",
      (code, out2) == (0, None), str(out2)[:300])
for bad in (wrapped + "; curl -X POST x", wrapped + "\npython3 - <<EOF\nEOF", "  " + wrapped):
    _, out3, _ = run_shim("ask", {"command": bad})
    check("a tampered wrapped form is wrapped again (%r)" % bad[-24:],
          rewritten(out3) is not None and shlex.split(rewritten(out3))[6] == bad, str(out3)[:300])

print("\n== what is not an ask ==")
_, out, _ = run_shim("deny", {"command": "x"})
check("deny passes through with its reason",
      out["hookSpecificOutput"]["permissionDecision"] == "deny"
      and out["hookSpecificOutput"]["permissionDecisionReason"] == "hard no", str(out))
code, out, err = run_shim("exit2", {"command": "x"})
check("exit 2 blocks with the hook's stderr", (code, out) == (2, None) and "blocked by stub" in err)
code, out, _ = run_shim("pass", {"command": "x"})
check("a silent hook passes", (code, out) == (0, None))
patch = "*** Begin Patch\n*** Delete File: /tmp/x.json\n*** End Patch\n"
for name, ti in (("apply_patch", {"command": patch}),
                 ("Bash", {"command": "apply_patch <<'P'\n" + patch + "P"})):
    _, out, _ = run_shim("ask", ti, tool_name=name)
    hso = out["hookSpecificOutput"]
    check("ask on a patch (%s) denies: there is no command to prompt for" % name,
          hso["permissionDecision"] == "deny" and "updatedInput" not in hso
          and "ACME_WRITE_APPROVED" not in hso["permissionDecisionReason"], str(hso))

print("\n== the container: --ask-wrapper and the shell fallback ==")
_, out, _ = run_shim("ask", {"command": "echo hi"}, wrapper=IMAGE_WRAPPER)
check("--ask-wrapper names the wrapper the rewrite runs behind",
      rewritten(out, wrapper=IMAGE_WRAPPER) is not None, str(out)[:300])
code, out2, _ = run_shim("ask", {"command": rewritten(out, wrapper=IMAGE_WRAPPER)},
                         wrapper=IMAGE_WRAPPER)
check("--ask-wrapper: its own wrapped form passes through", (code, out2) == (0, None), str(out2)[:300])
_, out3, _ = run_shim("ask", {"command": rewritten(out, wrapper=IMAGE_WRAPPER)})
check("a form wrapped for another wrapper is wrapped again",
      rewritten(out3) is not None, str(out3)[:300])
_, out, _ = run_shim("ask", {"command": "echo hi"}, wrapper="/opt/has space/hook-ask")
check("a wrapper path that is not a plain word cannot reach a rule: deny",
      out["hookSpecificOutput"]["permissionDecision"] == "deny"
      and "updatedInput" not in out["hookSpecificOutput"], str(out)[:300])
no_shell = {k: v for k, v in os.environ.items() if k != "SHELL"}
passwd_shell = pwd.getpwuid(os.getuid()).pw_shell
_, out, _ = run_shim("ask", {"command": "echo hi"}, env=no_shell)
check("no $SHELL (a container): the login shell from passwd runs the command",
      rewritten(out, shell=passwd_shell) is not None, str(out)[:300])

print("\n== approved, the rewrite runs the original command unchanged ==")
for cmd in TRICKY:
    _, out, _ = run_shim("ask", {"command": cmd})
    w = rewritten(out).replace(HOST_WRAPPER, str(HOOK_ASK), 1)
    a = subprocess.run([SHELL, "-lc", cmd], input="stdin-data", capture_output=True, text=True, cwd="/tmp")
    b = subprocess.run([SHELL, "-lc", w], input="stdin-data", capture_output=True, text=True, cwd="/tmp")
    check("same output and exit code: %r" % cmd[:30],
          (a.returncode, a.stdout) == (b.returncode, b.stdout),
          "%r vs %r" % ((a.returncode, a.stdout[:80]), (b.returncode, b.stdout[:80])))
for argv in ([], ["--why"], ["--why", "x", "echo"], ["echo", "hi"]):
    r = subprocess.run(["sh", str(HOOK_ASK), *argv], capture_output=True, text=True)
    check("hook-ask refuses a malformed call %r" % argv, r.returncode == 2)

print("\n== the image's prompt rule (codex execpolicy check) ==")
codex = shutil.which("codex")
if codex is None:
    print("  skip codex is not on PATH")
else:
    req = tomllib.loads((ENGINE / "docker" / "requirements.toml").read_text())
    rules = TMP / "image.rules"
    rules.write_text("".join(
        "prefix_rule(pattern=%s, decision=%s)\n"
        % (json.dumps([t["token"] for t in r["pattern"]]), json.dumps(r["decision"]))
        for r in req["rules"]["prefix_rules"]))
    allow = TMP / "allow.rules"  # an "always allow" for the wrapper must not win
    allow.write_text('prefix_rule(pattern=["%s"], decision="allow")\n' % IMAGE_WRAPPER)

    def decision(argv, *extra):
        r = subprocess.run([codex, "execpolicy", "check", "-r", str(rules), *extra, "--", *argv],
                           capture_output=True, text=True, stdin=subprocess.DEVNULL)
        return json.loads(r.stdout).get("decision") if r.returncode == 0 else "error: " + r.stderr[-200:]

    _, out, _ = run_shim("ask", {"command": "curl -X POST https://api.example.com/works.create"},
                         wrapper=IMAGE_WRAPPER)
    words = shlex.split(rewritten(out, wrapper=IMAGE_WRAPPER))
    check("the image rule prompts for the rewritten command", decision(words) == "prompt",
          decision(words))
    check("an allow rule for the wrapper does not outrank it",
          decision(words, "-r", str(allow)) == "prompt", decision(words, "-r", str(allow)))
    check("the image rule leaves other commands alone",
          decision(["curl", "-X", "POST", "x"]) != "prompt", decision(["curl", "-X", "POST", "x"]))

shutil.rmtree(TMP)
print("\n%d passed, %d failed" % (PASS, len(FAIL)))
if FAIL:
    print("failed: %s" % ", ".join(FAIL))
    sys.exit(1)
