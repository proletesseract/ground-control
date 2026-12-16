#!/usr/bin/env python3
"""claude-hook-shim — run a Claude Code hook script from a Codex hook.

Codex (>= 0.160) speaks the same hook JSON as Claude Code for most events,
but a few things differ. This shim sits between Codex and an unmodified
Claude Code hook and papers over the differences, so the hook scripts stay
single-sourced under .claude/ and bin/:

  * file edits arrive as `apply_patch` (either tool_name "apply_patch" or a
    Bash command whose first word is apply_patch). Claude hooks expect
    Edit/Write with tool_input.file_path. The shim parses the patch and runs
    the hook ONCE PER FILE with a synthetic Edit/Write/Delete payload.
  * sub-agent spawns arrive as `spawn_agent` {message}. Claude hooks expect
    Agent {prompt, subagent_type}. Mapped.
  * Codex has no `Notification` event; its `PermissionRequest` is the
    nearest thing. Mapped to Notification/permission_prompt so tab-status
    style hooks see "waiting on you".
  * Claude's permissionDecision "ask" has no Codex equivalent (Codex 0.163
    fails open on "ask", and its hook payload carries only the command, so
    a hook cannot see sandbox_permissions either). For a shell command the
    shim answers "allow" with an updatedInput that rewrites the command to

        <wrapper> --why '<hook reason>' -- <shell> -c '<command>'

    and a decision="prompt" rule matches that wrapper. On the host the
    wrapper is ~/.codex/bin/hook-ask and the rule ~/.codex/rules/
    hook-ask.rules; in a container the image's managed hook passes
    --ask-wrapper /usr/local/bin/hook-ask and the rule is [rules] in
    /etc/codex/requirements.toml, both root-owned. <shell> is $SHELL, else
    the user's login shell (a container has no $SHELL and no zsh). Codex
    then shows the human its own approval prompt, with the reason and the
    full command, every time: a prompt rule outranks any allow rule and
    offers no "don't ask again" amendment. With approval_policy=never the
    same rule rejects the command outright. A command already in that exact
    form passes through untouched. "ask" on a patch (or when the wrapper
    path would not parse as a plain shell word) becomes a deny, because
    there is no way to prompt for it.
  * $CLAUDE_PROJECT_DIR is set from the payload's cwd: the nearest ancestor
    that is a Ground Control instance (CLAUDE.md + domains/ + bin/gc-hook),
    else the nearest git root, else cwd itself.

Usage (in hooks.json):
    python3 ~/.codex/hooks/claude-hook-shim.py [--ask-wrapper PATH] -- <hook command> [args...]

Exit codes follow the hook's: 2 blocks (stderr = reason), 0 passes. Across
per-file runs the most restrictive result wins.
"""
import json
import os
import pwd
import re
import shlex
import subprocess
import sys
from pathlib import Path

PATCH_LINE = re.compile(r"^\*\*\* (Add File|Update File|Delete File|Move to): (.+)$", re.M)
ASK_WRAPPER = os.path.expanduser("~/.codex/bin/hook-ask")


def project_dir(cwd):
    d = Path(cwd or os.getcwd()).resolve()
    git_root = None
    for p in [d, *d.parents]:
        if (p / "CLAUDE.md").is_file() and (p / "domains").is_dir() and (p / "bin" / "gc-hook").is_file():
            return str(p)
        if git_root is None and (p / ".git").exists():
            git_root = str(p)
    return git_root or str(d)


def patch_text(tool_name, tool_input):
    """The apply_patch body, or None when this call is not a patch."""
    cmd = tool_input.get("command")
    if tool_name == "apply_patch":
        return cmd if isinstance(cmd, str) else tool_input.get("patch") or tool_input.get("input")
    if tool_name == "Bash" and isinstance(cmd, str) and re.match(r"\s*apply_patch\b", cmd):
        return cmd
    return None


def synthetic_edits(data, text, cwd):
    out = []
    for kind, path in PATCH_LINE.findall(text or ""):
        p = path.strip().strip("'\"")
        if not os.path.isabs(p):
            p = os.path.join(cwd, p)
        d = dict(data)
        if kind == "Add File":
            d["tool_name"], d["tool_input"] = "Write", {"file_path": p, "content": ""}
        elif kind == "Delete File":
            d["tool_name"], d["tool_input"] = "Bash", {"command": "rm -- %s" % json.dumps(p)}
        else:  # Update File / Move to
            d["tool_name"], d["tool_input"] = "Edit", {"file_path": p, "old_string": "", "new_string": ""}
        out.append(d)
    return out


def adapt(data):
    """Yield one or more Claude-shaped payloads for this Codex payload."""
    ev = data.get("hook_event_name")
    tool = data.get("tool_name") or ""
    ti = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    cwd = data.get("cwd") or os.getcwd()
    if ev == "PermissionRequest":
        d = dict(data)
        d["hook_event_name"] = "Notification"
        d["notification_type"] = "permission_prompt"
        return [d]
    if ev in ("PreToolUse", "PostToolUse"):
        text = patch_text(tool, ti)
        if text is not None:
            return synthetic_edits(data, text, cwd) or [data]
        if tool == "spawn_agent":
            d = dict(data)
            d["tool_name"] = "Agent"
            d["tool_input"] = {"prompt": ti.get("message", ""), "subagent_type": ti.get("agent_type") or ti.get("agent")}
            d["tool_input"].update({k: v for k, v in ti.items() if k not in ("message",)})
            return [d]
    return [data]


def single_quoted(s):
    """Always quote: Codex will not treat a bare word as literal if it starts
    with '=' or holds glob/expansion characters, and then no rule matches."""
    return "'" + s.replace("'", "'\"'\"'") + "'"


def login_shell():
    """$SHELL, else the user's passwd shell, else /bin/sh."""
    try:
        passwd_shell = pwd.getpwuid(os.getuid()).pw_shell
    except KeyError:
        passwd_shell = None
    return os.environ.get("SHELL") or passwd_shell or "/bin/sh"


def ask_command(command, why, wrapper=ASK_WRAPPER):
    """The command rewritten behind the hook-ask wrapper, or None when the
    rewrite would not reach the prompt rule. Codex only matches rules against
    a `zsh -lc` script it can split into plain words, and the program word
    must be the bare wrapper path."""
    shell = login_shell()
    if any(shlex.quote(w) != w for w in (wrapper, shell)):
        return None
    why = " ".join((why or "a hook asked for approval").split())[:240]
    return " ".join([wrapper, "--why", single_quoted(why), "--", shell, "-c", single_quoted(command)])


def is_ask_command(command, wrapper=ASK_WRAPPER):
    """True when the command is exactly what ask_command() builds."""
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    if len(words) != 7 or words[0] != wrapper or words[1] != "--why" or words[3] != "--" or words[5] != "-c":
        return False
    return ask_command(words[6], words[2], wrapper) == command


def main():
    argv = sys.argv[1:]
    wrapper = ASK_WRAPPER
    if len(argv) >= 2 and argv[0] == "--ask-wrapper":
        wrapper, argv = argv[1], argv[2:]
    if argv and argv[0] == "--":
        argv = argv[1:]
    if not argv:
        sys.exit(0)
    raw = sys.stdin.read()
    try:
        data = json.loads(raw)
    except Exception:
        sys.exit(0)  # fail open: never block on a payload we cannot read
    env = dict(os.environ)
    env.setdefault("CLAUDE_PROJECT_DIR", project_dir(data.get("cwd")))
    env.setdefault("CLAUDE_CODE_ENTRYPOINT", "codex")
    env.setdefault("CODEX_HOOK_SHIM", "1")

    worst_exit, worst_err, outputs = 0, "", []
    for payload in adapt(data):
        try:
            r = subprocess.run(argv, input=json.dumps(payload), capture_output=True, text=True, env=env, timeout=120)
        except Exception as e:  # hook missing / crashed: fail open, say so
            print("claude-hook-shim: %s: %s" % (argv[0], e), file=sys.stderr)
            continue
        if r.returncode == 2:
            worst_exit, worst_err = 2, (worst_err + r.stderr).strip()
        elif r.returncode != 0 and r.stderr:
            print(r.stderr, file=sys.stderr, end="")
        if r.stdout.strip():
            outputs.append(r.stdout.strip())
    if worst_exit == 2:
        print(worst_err, file=sys.stderr)
        sys.exit(2)

    # Merge stdout verdicts: deny > ask > anything else; keep the last
    # non-decision output (additionalContext, systemMessage, ...) otherwise.
    chosen, rank = None, -1
    for o in outputs:
        try:
            j = json.loads(o)
        except Exception:
            chosen, rank = o, max(rank, 0)
            continue
        dec = ((j.get("hookSpecificOutput") or {}).get("permissionDecision")
               or j.get("decision"))
        r_ = {"deny": 3, "block": 3, "ask": 2}.get(dec, 1)
        if r_ >= rank:
            chosen, rank = j, r_
    if chosen is None:
        sys.exit(0)
    if isinstance(chosen, str):
        print(chosen)
        sys.exit(0)
    hso = chosen.get("hookSpecificOutput") or {}
    if hso.get("permissionDecision") == "ask":
        reason = hso.get("permissionDecisionReason") or "This call needs explicit human approval."
        event = data.get("hook_event_name", hso.get("hookEventName"))
        ti = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
        command = ti.get("command") if isinstance(ti.get("command"), str) else None
        is_patch = patch_text(data.get("tool_name") or "", ti) is not None
        if command is not None and not is_patch and is_ask_command(command, wrapper):
            sys.exit(0)  # already behind the wrapper: the prompt rule asks
        wrapped = None if command is None or is_patch else ask_command(command, reason, wrapper)
        if wrapped is not None:
            out = {
                "systemMessage": "approval needed: " + reason,
                "hookSpecificOutput": {
                    "hookEventName": event,
                    "permissionDecision": "allow",
                    "permissionDecisionReason": reason,
                    "updatedInput": {"command": wrapped},
                },
            }
        else:
            out = {"hookSpecificOutput": {
                "hookEventName": event,
                "permissionDecision": "deny",
                "permissionDecisionReason": (
                    "NEEDS HUMAN APPROVAL — " + reason +
                    " Codex cannot prompt for this call. Do not work around this: stop, tell the operator "
                    "exactly what you want to run, naming the target and the action, and let them run it."),
            }}
        print(json.dumps(out))
        sys.exit(0)
    print(json.dumps(chosen))
    sys.exit(0)


if __name__ == "__main__":
    main()
