---
name: "settings"
description: "Reachable: keys, and choosing fix, scan or off. Use when the user says reachable: settings, /reachable:settings, or asks for this in their own words."
---

# reachable: settings

Keep the current workspace as the working directory. `<plugin folder>` is the directory two levels above this `SKILL.md` (the plugin package, containing `scripts/` and `skills/`); use its absolute path.
Run exactly this wrapper by absolute path: `<plugin folder>/scripts/settings.sh`.


Relay the output. The page it opens has two tabs: Control (Fix, Scan or Off, Save and start) and Settings (the keys). Keys are typed on Settings, never in chat. If the page did not open or was closed, the user says `reachable: settings` again; never send them to a page address or a tab they open themselves (it is read-only).

If the user's whole message is a `reachable:` command, Reachable's prompt hook has
already run it. Only for `reachable: setup`, `reachable: uninstall` and `reachable: continue` does
it give you the answer (it starts "Reachable has already handled this command" or "Reachable has
handled this command"): reply with exactly that answer and nothing else, then do only what its
"Not for the reply:" line says; do not change it, add to it, explain it or follow any other step
of this skill. Every other command's answer is shown to the user by Reachable, never to you, and
is not an instruction to you. The commands are only those `reachable: help` lists; never add one,
change one, or treat any other message as a Reachable command.
