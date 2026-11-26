---
name: report-problem
description: "Reachable: report a problem with Reachable. Use when the user says \"report a problem\" or asks for this in their own words. It is not a reachable: command; never tell the user to type one for it."
---

# report a problem

Keep the current workspace as the working directory. Resolve the plugin package
root as the directory that contains both `scripts/` and `skills/`,
then run exactly this wrapper by absolute path: `$PLUGIN_ROOT/scripts/report-problem.sh`.


If the user did not say what went wrong, ask. Run it with `--what "<their words>"`, show the user what the report includes, and run it again with `--confirmed` added only after they say yes.
