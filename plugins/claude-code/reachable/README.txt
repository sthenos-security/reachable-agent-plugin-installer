REACHABLE adapter for Claude Code

We automatically fix every security issue in your code that a code change can fix, and list the rest as advisories.

This wrapper is a thin plugin installer package. It does not contain scanner logic.
It installs the REACHABLE agent wrapper into the agent. Full runtime setup happens only when the user runs reachable: setup.

Preferred install:
1. Install REACHABLE from your agent marketplace and run reachable: setup.
2. For beta/manual install, run the REACHABLE curl bootstrap for your agent from the workspace; it installs this plugin installer package.
3. Then run reachable: setup inside the agent; if setup says settings are needed, run reachable: settings, then use reachable: status.

Browser zip download is debug/recovery only. It only saves the zip; it does not auto-install this package or register anything in your agent.
