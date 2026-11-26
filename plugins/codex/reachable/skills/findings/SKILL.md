---
name: findings
description: "Reachable: the top open problems, each with its file and line. Use when the user says reachable: findings, /reachable:findings, or asks for this in their own words."
---

# reachable: findings

Keep the current workspace as the working directory. Resolve the plugin package
root as the directory that contains both `scripts/` and `skills/`,
then run exactly this wrapper by absolute path: `$PLUGIN_ROOT/scripts/findings.sh`.


Relay the output exactly, including the Details link. Offer to fix an item only when the user asks.
