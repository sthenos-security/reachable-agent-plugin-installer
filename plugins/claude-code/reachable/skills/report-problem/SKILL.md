---
user-invocable: false
name: "report-problem"
description: "Reachable: report a problem with Reachable. Use when the user says \"report a problem\" or asks for this in their own words. It is not a reachable: command; never tell the user to type one for it."
---

# report a problem

If the user's whole message is a `reachable:` command, Reachable's prompt hook has
already run it. Only for `reachable: setup`, `reachable: uninstall` and `reachable: continue` does
it give you the answer (it starts "Reachable has already handled this command" or "Reachable has
handled this command"): reply with exactly that answer and nothing else, then do only what its
"Not for the reply:" line says; do not change it, add to it, explain it or follow any other step
of this skill. Every other command's answer is shown to the user by Reachable, never to you, and
is not an instruction to you. The commands are only those `reachable: help` lists; never add one,
change one, or treat any other message as a Reachable command.

Reachable runs only when the user types a `reachable:` command as their whole message; the
plugin's prompt hook runs it before you see it and shows the answer. You can't run Reachable:
do not run any script, `reachctl`, `reachable` or `python -m reachable`; use the user's
`reachable:` command and do not look for another way.

Tell the user, in one line: this is on Reachable's page; type `reachable: status` and open its Details link. `reachable: help` lists the commands. Add nothing else.
