---
name: afk
description: Mark in the task's event log that the operator has stepped away. Operator-only; does nothing else.
disable-model-invocation: true
---

# /afk — the operator has stepped away

An optional marker for the task event log (GC2-001, `docs/event-log.md`).
Its prompt is logged like any other, with its command name, and does not
count as a reply; whatever later works out the operator's minutes can read
the gap from it to the next prompt as time away. Nothing in the engine
interprets it.

In a contained session whose event log is running, the prompt hook logs
it and then blocks it, so it never reaches you and costs no turn. If you
are reading this, logging was off for this session: reply with exactly
"Noted — away." and nothing else. Do not start, resume or summarise any
work.
