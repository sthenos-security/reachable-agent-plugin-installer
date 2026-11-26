---
name: uninstall
description: "Reachable: remove Reachable from this computer. Use when the user says reachable: uninstall, /reachable:uninstall, or asks for this in their own words."
---

# reachable: uninstall

This is an in-agent command for full removal from this computer. Keep the
current app folder as the working directory. Use only this packaged wrapper;
do not run raw `reachctl`, curl or manual file deletion.

1. Preview without removal: Resolve `$PLUGIN_ROOT` to the absolute plugin package directory containing `scripts/` and `skills/`, then run `$PLUGIN_ROOT/scripts/uninstall.sh --preview` from the current workspace.
2. Show the user exactly the lines printed before "Details:", word for word, and nothing
   else (§16d D26, D27). Do not list files or agents.
   - If the user says "details", show the lines after "Details:" as they are, then ask
     "Remove it?" again; the user answers by typing `reachable: continue` or `reachable: exit`.
   - If the user says "everywhere", run `$PLUGIN_ROOT/scripts/uninstall.sh --preview --everywhere` and show
     its lines before "Details:" the same way.
   - If the user declines, stop.
3. After an explicit yes, run `$PLUGIN_ROOT/scripts/uninstall.sh --yes` (add `--everywhere` if the user
   said "everywhere"). The host may also ask for permission to run the command.
4. Show the user exactly the lines printed before "Details:", word for word, and nothing
   else. Show the details only if the user says "details".
