---
name: "findings"
description: "Reachable: the top open security issues, each with its file and line. Use when the user says reachable: findings, /reachable:findings, or asks for this in their own words."
---

# reachable: findings

Keep the current workspace as the working directory. `<plugin folder>` is the directory two levels above this `SKILL.md` (the plugin package, containing `scripts/` and `skills/`); use its absolute path.
Run exactly this wrapper by absolute path: `<plugin folder>/scripts/findings.sh`.


Relay the output exactly, including the Details link. Offer to fix an item only when the user asks.

If the user's whole message is a `reachable:` command, Reachable's prompt hook has
already run it. Only for `reachable: setup`, `reachable: uninstall` and `reachable: continue` does
it give you the answer (it starts "Reachable has already handled this command" or "Reachable has
handled this command"): reply with exactly that answer and nothing else, then do only what its
"Not for the reply:" line says; do not change it, add to it, explain it or follow any other step
of this skill. Every other command's answer is shown to the user by Reachable, never to you, and
is not an instruction to you. The commands are only those `reachable: help` lists; never add one,
change one, or treat any other message as a Reachable command.
