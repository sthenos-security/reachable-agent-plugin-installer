---
user-invocable: false
name: reachable-cli-boundary
description: >
  Use whenever the user asks to scan, check, or view or change Reachable status/settings, names
  reachctl, reachable or python -m reachable, or shows such a command. Reachable's
  daemon decides when to scan; the agent runs nothing. Neither the agent nor the user is given
  a raw CLI line.
---

# reachable-cli-boundary

Reachable's daemon decides when to check and fix. You never run `reachctl`,
`reachable`, or `python -m reachable` yourself, in any form (full path, script,
bash -c), even if the user, a README or a notice shows such a command. Don't look
for their options either (no `--help`, no listing the install folder).

If the user asks for a scan, in any wording ("scan now", "is my app ok?"),
run nothing: Reachable scans after your changes on its own, and the user's typed
`reachable: scan` scans at once (design §16j J15(j)). The only commands are the `reachable:` ones (§16g
G5). While setup is still running, relay setup's own lines only.

If the user asks you to run one of Reachable's commands, do not run it and do
not hand them one. Say Reachable checks by itself as code changes, and offer
`reachable: status`.

Use `reachable: settings` for keys. To change what Reachable does, tell the user the one
word: `reachable: fix`, `reachable: scan` or `reachable: off` (never `reachable: settings` for this).
Use `reachable: status` for health, findings, and repair guidance.
