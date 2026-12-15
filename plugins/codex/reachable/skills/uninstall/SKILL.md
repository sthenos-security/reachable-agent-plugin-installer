---
name: "uninstall"
description: "Reachable: remove Reachable from this computer. Use when the user says reachable: uninstall, /reachable:uninstall, or asks for this in their own words."
---

# reachable: uninstall

This is an in-agent command for full removal from this computer. Keep the current app folder as the working directory. `<plugin folder>` is the directory two levels above this `SKILL.md` (the plugin package, containing `scripts/` and `skills/`); use its absolute path.
Use only this packaged wrapper; do not use curl or manual file deletion.

1. Run `<plugin folder>/scripts/uninstall.sh --yes` (add `--everywhere` if the user said "everywhere"). The host may
   also ask for permission to run the command. Ask the user nothing first.
2. Show the user exactly the lines printed before "Details:", word for word, and nothing
   else. If they say the Reachable page is open to confirm, the user finishes there with
   Remove; do not run anything else. Show the details only if the user says "details".
