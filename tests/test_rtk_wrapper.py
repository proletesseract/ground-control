#!/usr/bin/env python3
"""rtk pass-through transparency — gc-hook must classify `rtk X` as `X`.

rtk (the token-compression proxy the instance wires in as the Bash
auto-rewrite hook) execs commands it does not recognize, so an explicit
`rtk` prefix would otherwise hide a command from every command-position
check while still executing it: `rtk gc round close` IS `gc round close`.
The raw-regex checks (H1 git, H6 patterns, interpreter-inline) see through
the prefix already; these tests pin the token-walk and anchored-regex
checks that had to be taught. Run: python3 tests/test_rtk_wrapper.py
"""
import importlib.machinery
import importlib.util
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

ENGINE = Path(__file__).resolve().parent.parent
PASS, FAIL = 0, []


def check(name, cond, detail=""):
    global PASS
    if cond:
        PASS += 1
        print("  ok   %s" % name)
    else:
        FAIL.append(name)
        print("  FAIL %s   %s" % (name, detail))


# --- unit level: load gc-hook as a module (main() is __main__-guarded) ---
_loader = importlib.machinery.SourceFileLoader(
    "gc_hook_mod", str(ENGINE / "bin" / "gc-hook"))
_spec = importlib.util.spec_from_loader("gc_hook_mod", _loader)
gc_hook = importlib.util.module_from_spec(_spec)
_loader.exec_module(gc_hook)


def blocks(fn, *args):
    """True if the call block()s (SystemExit 2)."""
    try:
        fn(*args)
    except SystemExit as e:
        return e.code == 2
    return False


check("split drops leading rtk",
      gc_hook._split_subcommands(shlex.split("rtk git status"))
      == [["git", "status"]])
check("split drops rtk after connector",
      gc_hook._split_subcommands(shlex.split("cd /x && rtk gh pr list"))
      == [["cd", "/x"], ["gh", "pr", "list"]])
check("split drops rtk after env-var prefix",
      gc_hook._split_subcommands(shlex.split("FOO=bar rtk git status"))
      == [["FOO=bar", "git", "status"]])
check("split keeps rtk inside quoted prose",
      gc_hook._split_subcommands(shlex.split("echo 'rtk gh pr create'"))
      == [["echo", "rtk gh pr create"]])
check("split keeps rtk as a non-command argument",
      gc_hook._split_subcommands(shlex.split("which rtk"))
      == [["which", "rtk"]])

check("H9: rtk gh mutation blocked",
      blocks(gc_hook.check_gh, "rtk gh pr create --title x"))
check("H9: rtk gh read-only allowed",
      not blocks(gc_hook.check_gh, "rtk gh pr list"))
check("H9: rtk behind timeout still classified",
      blocks(gc_hook.check_gh, "timeout 5 rtk gh pr merge 1"))
check("H9: rtk gh mutation after connector blocked",
      blocks(gc_hook.check_gh, "cd /x && rtk gh release create v1"))

check("bind chain check sees through rtk",
      gc_hook._mentions_gc_bind("cd /x && rtk gc bind t build"))

targets = gc_hook.extract_write_targets("rtk tee /etc/x", "/tmp")
check("write-target walk sees through rtk",
      targets is not None and Path("/etc/x") in targets,
      "targets=%r" % (targets,))
check("write-target walk: prose rtk untouched",
      gc_hook.extract_write_targets("echo 'rtk tee /etc/x'", "/tmp") == [])


# --- subprocess level: the anchored gc keystroke checks in check_bash ---
def hook_bash(command):
    payload = {"session_id": "rtk-transparency-test", "tool_name": "Bash",
               "tool_input": {"command": command}, "cwd": str(ENGINE)}
    env = dict(os.environ, GC_DISABLE_TEMP_ZONES="1")
    return subprocess.run(
        [sys.executable, str(ENGINE / "bin" / "gc-hook")],
        input=json.dumps(payload), capture_output=True, text=True,
        env=env, timeout=60)


r = hook_bash("rtk gc round close r1")
check("keystroke check: rtk gc round blocked",
      r.returncode == 2 and "human keystroke" in r.stderr,
      "rc=%d stderr=%s" % (r.returncode, r.stderr[:200]))
r = hook_bash("rtk gc backlog add foo")
check("keystroke check: rtk gc backlog add blocked",
      r.returncode == 2 and "human keystroke" in r.stderr,
      "rc=%d stderr=%s" % (r.returncode, r.stderr[:200]))
r = hook_bash("rtk gc bind task stage --force")
check("keystroke check: rtk gc bind --force blocked",
      r.returncode == 2 and "keystroke" in r.stderr,
      "rc=%d stderr=%s" % (r.returncode, r.stderr[:200]))
r = hook_bash("rtk gc status")
check("keystroke check: rtk gc status allowed",
      r.returncode == 0,
      "rc=%d stderr=%s" % (r.returncode, r.stderr[:200]))
r = hook_bash("rtk git status")
check("plain rtk-wrapped read allowed",
      r.returncode == 0,
      "rc=%d stderr=%s" % (r.returncode, r.stderr[:200]))

print("\n%d passed, %d failed" % (PASS, len(FAIL)))
if FAIL:
    print("failed: %s" % ", ".join(FAIL))
    sys.exit(1)
