#!/usr/bin/env sh
set -eu
cat <<'EOF'
REACHABLE VIBE PRIMER
=====================

Use this primer when you want the advanced technical view of REACHABLE inside a
coding agent. For the normal path, use:

1. reachable: setup
2. reachable: settings
3. reachable: status

SETUP MODEL
-----------

The installed agent package is a thin setup adapter. It does not scan by itself.
When you run reachable: setup, REACHABLE installs or updates the local runtime,
wires this workspace, starts the local daemon, configures MCP where supported,
installs the Gate 1 FAST_TRACK skill (reachable-best-practice)
into this agent's plugin directory, and leaves baseline scans and remediation
opt-in.

CONFIGURATION
-------------

Use reachable: settings to open the local Reachable page. It has two tabs:

- Control: Fix · Scan · Off and Save and start
- Settings: the keys (REACHABLE API token, GitHub token for source and PR
  context, AI provider keys for better reachability and remediation quality),
  what was shared, blocked attempts and the local model

Remediation policy (workspace enable/disable, signal families /
vibe-remediation-signals, CI/CD workflow remediate lane) is set there too.

Local plugin remediate policy is vibe-coding consent on this workspace. CI
auto-remediate + Pages is the pipeline product loop. Deep remediate (noise
boundary) is a per-run opt-in, not a Settings switch.

Do not paste secrets into agent chat. The page's Settings tab stores credentials through
the local runtime and returns only redacted status to the agent. Settings require
an installed runtime and a working browser opener; they cannot approve the
initial install. If opening fails, report the failure rather than claiming the
connection was saved. Do not promise a host browser action unless the host
actually provides one.

AGENT COMMANDS
--------------

- reachable: help
- reachable: setup
- reachable: status
- reachable: settings
- reachable: uninstall

To choose what Reachable does, type `reachable: fix`, `reachable: scan` or
`reachable: off`. Choosing fix or scan requests a scan; off scans nothing.

reachable: uninstall runs inside this agent. It previews full removal, asks
whether to export history and settings and asks for your confirmation, then
removes REACHABLE's plugins, skills, daemon, active jobs and local data. Restart
the agent afterwards to release the MCP process in this session.

MCP TOOLS
---------

- vibe_get_posture
- vibe_list_sessions
- vibe_get_summary
- vibe_get_findings
- vibe_get_status
- vibe_get_remediation_status
- vibe_get_compliance
- vibe_get_remediation_audit
- vibe_get_artifact_trust_status
- vibe_open_config
- vibe_doctor
- vibe_get_help

TERMINAL SUPPORT REFERENCES
---------------------------

These are host terminal references for operators and support. They are not the
normal in-agent next step.

- reachctl primer --vibe
- reachctl primer --tokens
- reachctl --help
- reachctl --advanced
- reachctl <command> --help

REACHABLE 1.0 beta
Copyright (c) 2026 Sthenos Security, Inc. All rights reserved.
EOF
