---
name: setup
description: "Run the Sthenos Security reachable setup command for this workspace. Use when the user types reachable: setup, reachable:setup, or asks to set up the reachable security plugin; do not treat reachable as a repository name."
version: 1.0.0rc16

---

# reachable: setup

Interpret `reachable: setup` and `reachable:setup` as fixed Sthenos Security
plugin skill commands. Treat the full phrase as the command name. Do not split
it into words, do not search for a repository named `reachable`, do not set up
the current application, and do not resolve `reachable` to any local project,
package, directory, or tool outside this plugin.

Setup asks no question (REACHABLE-PLUGIN-NEXT-DESIGN N1). It starts the
install on its own and returns at once with a line that says the Settings page
opens; tell the user that line as written. Nothing scans until the user clicks
Save and start on that page's Control tab (keys are on its Settings tab). The install keeps running if
the user sends a message, so you never wait for it. While it runs, every
`reachable:` command says Reachable is still being configured and the
install's current step; relay those lines as written and add nothing: do not
talk about scanning, do not guess that the install is stuck or why, do not
suggest a new session, do not offer to stop it, and never name a command other
than the `reachable:` commands those lines name. If the user asks to stop or
cancel setup, tell them `reachable: uninstall` stops it and removes what it
started; there is no separate stop command.

Run the packaged setup wrapper exactly once. Do not explore the repository
first, do not inspect plugin files, do not list skill directories, and do not
infer alternate shell commands.

Do not run third-party skill scripts, scanners, installers, offensive workflows,
or MCP tools as part of setup. Existing cybersecurity skills may stay installed,
but they are not setup substitutes and do not provide REACHABLE proof.

## Setup command

Keep the current workspace as the working directory. Do not cd into the plugin package.

`<plugin folder>` is the directory two levels above this `SKILL.md` (the plugin package, containing `scripts/` and `skills/`); use its absolute path. Never look for the wrapper anywhere else. Run exactly
this once:

`<plugin folder>/scripts/setup.sh --background`

Add `--background` to every run of the wrapper, with any other arguments
(the install runs in its own process and the wrapper returns at once).
`<plugin folder>/bin/reachable-setup` is an optional alias that execs the
same script. Do not invent other paths, do not search the repository, PATH or
the environment for a substitute, and do not run `bin/reachable-mcp` for setup. If the
wrapper is missing or not executable, stop and tell the user to reinstall the
Sthenos Security reachable plugin or contact <https://sthenosec.com>.

If setup says "Reachable works on the app your agent is open in", it installed
nothing: relay its lines as written and stop. Never run setup for another
folder yourself; the user opens a new chat in the app's folder.

If setup asks "This folder is part of a bigger project...", it installed
nothing: ask the user that question as written, then run the same packaged
setup wrapper once more with `--workspace "<the folder they chose>"` (the whole
project, or this folder). Never pick the folder yourself.

If setup says Reachable already scans apps on their own inside the folder,
it changed nothing: ask the user whether to scan the whole project instead or
keep those apps as they are. For the whole project, run the same packaged setup
wrapper with `--workspace "<that folder>" --replace-apps-inside`; to keep them,
stop.

When Reachable has told you it isn't scanning a folder yet, or asked to switch
to the app inside the folder it is set up on, and the user said yes (or named
one of the apps it listed), set up that folder instead: pass `--workspace "<that folder>"` to the same
packaged setup wrapper (the folder must exist). Never prefix the wrapper with
`REACHABLE_WORKSPACE=`; the hook blocks environment prefixes on Reachable.

This setup command may install or upgrade the local reachable runtime through
the official signed installer, wire the current workspace for `codex`,
open the Reachable page (keys on its Settings tab) if credentials are needed, and register MCP/status
where supported. Setup itself changes no code. In Fix mode the user has already
chosen to have you fix: when Reachable hands you a batch of issues, fix it in
that turn, without asking the user first.

After setup completes, relay the lines setup printed before `Details:`,
as written and in order (onboarding §2.2). Show the `Details:` lines only if
the user asks.

In the normal user journey, describe that next action in plain language inside
the agent (for example, offer to show status or help open local browser setup).
Use an actual packaged agent action when available; do not promise command-free
browser approval or a clickable host action the installed host/plugin does not
provide. The packaged setup wrapper is subject to existing host execution
permissions (which may be preapproved), not a verified named, app-bound setup
card. If the host cannot execute or approve it,
report that setup is unavailable and offer a real retry/support path; browser
confirmation cannot substitute for first-install approval before the runtime
and the Reachable page are available. Do not silently bypass host approval. If a later
action has no working in-agent/browser entry point, explain the limitation and
give the actual supported manual/terminal path rather than inventing a button
or insisting it is command-free. A saved connection only updates connection
status; it does not authorize a scan or a code edit.

For the normal user journey after setup, prefer `reachable: status`. If the user
asks to add, rotate, or reconfigure tokens, run `reachable: settings` so the
page's Settings tab handles secrets. If the user asks to configure scanner controls
or remediate options (signal families, CI/CD workflow remediate lane,
enable/disable), open Settings: Fix · Scan · Off is on its
Control tab. Keep repair and diagnostics internal; do not
offer hidden repair commands to the user. Do not print a writable Settings URL in the agent conversation. If
the browser fails to open, do not claim a new connection was saved; report the
failure and explain that a connection is optional for a basic scan. Offer support for opening the browser securely; only offer a
host browser action if that host actually provides one.

Version: 1.0.0rc16
