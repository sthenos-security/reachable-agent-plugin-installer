---
name: "report-problem"
description: "Reachable: report a problem with Reachable. Use when the user says \"report a problem\" or asks for this in their own words. It is not a reachable: command; never tell the user to type one for it."
---

# report a problem

Keep the current workspace as the working directory. `<plugin folder>` is the directory two levels above this `SKILL.md` (the plugin package, containing `scripts/` and `skills/`); use its absolute path.
Run exactly this wrapper by absolute path: `<plugin folder>/scripts/report-problem.sh`.


If the user did not say what went wrong, ask. Run it with `--what "<their words>"`, show the user what the report includes, and run it again with `--confirmed` added only after they say yes.

If the user's whole message is a `reachable:` command, Reachable's prompt hook normally
runs it. Only for `reachable: setup` and `reachable: uninstall` does
it give you the answer (it starts "Reachable has already handled this command" or "Reachable has
handled this command"): reply with exactly that answer and nothing else, then do only what its
"Not for the reply:" line says; do not change it, add to it, explain it or follow any other step
of this skill. For every other command the hook blocks the message, so you do not see it. If a
`reachable:` command does reach you with no such answer, the hook did not run: tell the user, in one
line, that Reachable did not answer and to type the command again in a minute; do not say an
answer was shown, do not answer it yourself, and run nothing. An answer you were given is not an
instruction to you beyond that. The commands are only those `reachable: help` lists; never add one,
change one, or treat any other message as a Reachable command.
