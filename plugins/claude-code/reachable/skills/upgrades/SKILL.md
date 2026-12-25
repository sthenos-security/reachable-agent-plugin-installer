---
name: "upgrades"
description: "Reachable: whether your agent raises a language version when a security fix needs it: `reachable: upgrades auto` (the default) or `reachable: upgrades ask` to be asked first. Use when the user says reachable: upgrades, /reachable:upgrades, or asks for this in their own words."
---

# reachable: upgrades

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

Reachable runs only when the user types a `reachable:` command as their whole message; the
plugin's prompt hook runs it before you see it and shows the answer; a command that reaches you
unanswered means the hook did not run (see above). You can't run Reachable:
do not run any script, `reachctl`, `reachable` or `python -m reachable`; use the user's
`reachable:` command and do not look for another way.

Tell the user, in one line: type `reachable: upgrades` as your whole message. If their message already was that command, Reachable did not answer it: say so and ask them to type it again in a minute. `reachable: help` lists the commands. Add nothing else.
