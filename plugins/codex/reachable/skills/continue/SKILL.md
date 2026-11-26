---
name: continue
description: "Reachable: yes to the question Reachable just asked (setup, uninstall). Use when the user says reachable: continue, /reachable:continue, or asks for this in their own words."
---

# reachable: continue

If the user's whole message is a `reachable:` command, Reachable's prompt hook has
already run it and given you its answer (it starts "Reachable has already handled this command").
Reply with exactly that answer and nothing else: do not change it, add to it, explain it or follow
any other step of this skill. The commands are only those `reachable: help` lists; never add one,
change one, or treat any other message as a Reachable command.

Reachable runs only when the user types a `reachable:` command as their whole message; the
plugin's prompt hook runs it before you see it and shows the answer. You can't run Reachable:
do not run any script, `reachctl`, `reachable` or `python -m reachable` for this, and do not
look for another way.

Tell the user, in one line: type `reachable: continue` as your whole message. `reachable: help` lists the commands. Add nothing else.
