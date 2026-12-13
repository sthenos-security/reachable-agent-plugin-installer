#!/usr/bin/env bash
# Claude Code SessionStart (Gate 1 C1, SECURITY-FAST-SLOW-PATH-v4 rules 60, 64).
# Emits bootstrap-directive.txt as session context and records the activation
# so status and doctor can answer "did the agent get told?" (§13).
# Local file read only. No network. No backend dependency. Never blocks.
set -euo pipefail

reachable_setup_replacing() {
  reachable_sr="$1/setup-running"
  if [ ! -d "$reachable_sr" ] || [ -f "$reachable_sr/exit" ]; then return 1; fi
  reachable_sr_pid="$(cat "$reachable_sr/pid" 2>/dev/null || true)"
  if [ -n "$reachable_sr_pid" ]; then
    if kill -0 "$reachable_sr_pid" 2>/dev/null; then
      # A pid reused by another process after a restart is not setup: setup's command line names its folder. Read
      # whole (no pipe), so a caller's `pipefail` cannot misread it.
      command -v ps >/dev/null 2>&1 || return 0
      reachable_sr_cmd="$(ps -ww -p "$reachable_sr_pid" -o command= 2>/dev/null || true)"
      case "$reachable_sr_cmd" in *"$reachable_sr"*) return 0 ;; esac
    fi
    echo "Reachable: setup (process $reachable_sr_pid) stopped before it finished; its checks run again. Type \`reachable: setup\` to finish it." >&2
    return 1
  fi
  reachable_sr_at="$(cat "$reachable_sr/started_at" 2>/dev/null || true)"
  case "$reachable_sr_at" in ''|*[!0-9]*) reachable_sr_at=0 ;; esac
  if [ $(( $(date +%s) - reachable_sr_at )) -lt 60 ]; then return 0; fi
  echo "Reachable: setup started but never ran; its checks run again. Type \`reachable: setup\` to finish it." >&2
  return 1
}
reachable_setup_skipped() {
  printf '%s\t%s\t%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$2" "$PWD" >> "$1/setup-running/hooks-skipped.log" \
    || echo "Reachable could not record a check skipped during setup ($2) in $1/setup-running" >&2
}
if reachable_setup_replacing "${REACHABLE_HOME:-$HOME/.reachable}"; then
  reachable_setup_skipped "${REACHABLE_HOME:-$HOME/.reachable}" "$(basename "$0")"
  exit 0
fi

ROOT="${CLAUDE_PLUGIN_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
DIRECTIVE="$ROOT/context/bootstrap-directive.txt"
# The same home the runtime uses (REACHABLE_HOME before HOME), so the records
# land where `reachctl vibe status` reads them.
REACHABLE_HOME_DIR="${REACHABLE_HOME:-$HOME/.reachable}"
LOG_DIR="${REACHABLE_STATE_DIR:-$REACHABLE_HOME_DIR}"
ADHERENCE="$LOG_DIR/adherence.jsonl"
# Unified design §16i I3: before Reachable is installed (no venv) no hook writes anything, anywhere.
[ -d "$REACHABLE_HOME_DIR/venv" ] || ADHERENCE=/dev/null
HOOK_NAME=inject-directive.sh

# Claude passes {"session_id","cwd","hook_event_name","source"} on stdin.
INPUT="$(cat 2>/dev/null || true)"

# Rule 56: a non-blocking hook that fails records `hook_degraded` (the error's type and message)
# through the runtime and still exits 0; if even that fails, one line on stderr. Only after
# install: the runtime it records through lives in the venv (§16i I3).
_degraded() {  # reason
  # Rule 57: only the pinned launcher (`reachctl`) talks to the daemon; an inline interpreter is refused.
  local rc="$REACHABLE_HOME_DIR/venv/bin/reachctl"
  if [ -x "$rc" ] && printf '%s' "$INPUT" | "$rc" hook-check --degraded "--reason=${1:0:400}" >/dev/null 2>&1; then
    return 0
  fi
  printf "Reachable: %s failed and could not record it: %s\n" "$HOOK_NAME" "${1:0:400}" >&2
}

# Unified design §16h H3 (rev 5.8): in a folder setup never registered this hook does nothing.
# Exit 3 from the check = not set up; any other failure (an unreadable registry) is recorded and the
# hook goes on: "could not tell" never reads as "not set up".
if [ -x "$REACHABLE_HOME_DIR/venv/bin/python" ]; then
  set_up_rc=0
  set_up_err="$(printf '%s' "$INPUT" | "$REACHABLE_HOME_DIR/venv/bin/python" -I -c 'import sys; from reach_agent.app_setting import set_up_for_hook_payload; sys.exit(0 if set_up_for_hook_payload(sys.stdin.read()) else 3)' 2>&1 >/dev/null)" || set_up_rc=$?
  if [ "$set_up_rc" -eq 3 ]; then
    exit 0
  elif [ "$set_up_rc" -ne 0 ]; then
    _degraded "$HOOK_NAME: set-up check exited $set_up_rc: ${set_up_err##*$'\n'}"
  fi
fi

if [ "$ADHERENCE" != /dev/null ] && ! err="$(mkdir -p "$LOG_DIR" 2>&1)"; then
  _degraded "$HOOK_NAME: mkdir $LOG_DIR: $err"
fi
HAVE_PY=0
command -v python3 >/dev/null 2>&1 && HAVE_PY=1

# One record per line. python3 writes the JSON (a cwd containing a quote must
# not break the file, §19); without python3 the fields are reduced to what
# bash can quote safely.
# A record that could not be written is kept as `hook_degraded` (rule 56); the session goes on.
read -r -d '' RECORD_PY <<'PY' || true
import json, os, time
try:
    p = json.loads(os.environ["REACHABLE_GATE1_INPUT"] or "{}")
except ValueError:
    p = {}
if not isinstance(p, dict):
    p = {}
rec = {
    "event": os.environ["REACHABLE_GATE1_EVENT"],
    "host": "claude-code",
    "session": str(p.get("session_id") or "unknown"),
    "cwd": str(p.get("cwd") or os.getcwd()),
    "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
}
if os.environ.get("REACHABLE_GATE1_VERSION"):
    rec["directive_version"] = os.environ["REACHABLE_GATE1_VERSION"]
    rec["track"] = "FAST_TRACK"
if os.environ.get("REACHABLE_GATE1_REASON"):
    rec["reason"] = os.environ["REACHABLE_GATE1_REASON"]
if os.environ.get("REACHABLE_GATE1_ERROR"):
    rec["error"] = os.environ["REACHABLE_GATE1_ERROR"][:300]
if os.environ.get("REACHABLE_GATE1_PID"):
    rec["pid"] = int(os.environ["REACHABLE_GATE1_PID"])
with open(os.environ["REACHABLE_GATE1_ADHERENCE"], "a", encoding="utf-8") as fh:
    fh.write(json.dumps(rec, separators=(",", ":")) + "\n")
PY
_record() {  # event [reason [error [pid]]]
  local err nl=$'\n'
  if [[ $HAVE_PY == 1 ]]; then
    if ! err="$(REACHABLE_GATE1_EVENT="$1" REACHABLE_GATE1_REASON="${2:-}" \
        REACHABLE_GATE1_ERROR="${3:-}" REACHABLE_GATE1_PID="${4:-}" \
        REACHABLE_GATE1_INPUT="$INPUT" REACHABLE_GATE1_VERSION="${VERSION:-}" \
        REACHABLE_GATE1_ADHERENCE="$ADHERENCE" python3 -I -c "$RECORD_PY" 2>&1 >/dev/null)"; then
      _degraded "$HOOK_NAME: record $1: ${err##*"$nl"}"
    fi
  elif ! err="$( { printf '{"event":"%s","host":"claude-code","session":"unknown","cwd":"unknown","ts":"%s"%s%s}\n' \
      "$1" "$(date -u +%FT%TZ)" "${2:+,\"reason\":\"$2\"}" "${4:+,\"pid\":$4}" >> "$ADHERENCE"; } 2>&1)"; then
    _degraded "$HOOK_NAME: record $1: ${err##*"$nl"}"
  fi
}

if [[ ! -r "$DIRECTIVE" ]]; then
  _record skills_activation_miss directive_unreadable
  exit 0   # never block the session
fi

# Rev 6 G2/§7.3: the directive is the trust root, so it is printed only if it matches the signed
# pack, checked by the runtime on every session (audit 2026-11-25 skills-channel S14: it was printed
# with no pin check). The runtime reads it once and returns the bytes it verified; those are printed.
# No runtime, or a mismatch: nothing is printed and the miss is recorded. Never blocks the session.
# The check's error (its last stderr line) is recorded with the miss, so a runtime that cannot
# import the checker and a directive that does not match the pack are told apart.
RUNTIME_PY="$REACHABLE_HOME_DIR/venv/bin/python"
DIRECTIVE_TEXT=""
if [[ ! -x "$RUNTIME_PY" ]]; then
  _record skills_activation_miss directive_unverified "runtime missing: $RUNTIME_PY"
  exit 0
fi
if ! VERIFY_ERR_FILE="$(mktemp "${TMPDIR:-/tmp}/reachable-directive.XXXXXX" 2>&1)"; then
  _degraded "$HOOK_NAME: mktemp: $VERIFY_ERR_FILE"
  VERIFY_ERR_FILE=/dev/null  # the check still runs; only its error text is lost, and that is recorded
fi
if ! DIRECTIVE_TEXT="$("$RUNTIME_PY" -I -c 'import sys; from pathlib import Path; from reach_agent.fast_path.pack_manifest import verified_directive_text; sys.stdout.write(verified_directive_text(Path(sys.argv[1])))' "$DIRECTIVE" 2>"$VERIFY_ERR_FILE")"; then
  VERIFY_ERR="$(tail -n 1 "$VERIFY_ERR_FILE" 2>/dev/null || true)"
  [ "$VERIFY_ERR_FILE" = /dev/null ] || rm -f "$VERIFY_ERR_FILE"
  _record skills_activation_miss directive_unverified "${VERIFY_ERR:-no error text}"
  exit 0
fi
[ "$VERIFY_ERR_FILE" = /dev/null ] || rm -f "$VERIFY_ERR_FILE"

# The version the directive itself declares, not a pin that goes stale.
VERSION="$(printf '%s\n' "$DIRECTIVE_TEXT" | sed -n '1s/.*directive v\([0-9][0-9.]*\).*/\1/p')"
VERSION="${VERSION:-unknown}"

_record skills_activated

# C1 async tool-warm only -- never block SessionStart on caches or scans.
# The runtime lives in $REACHABLE_HOME/venv/bin, which is not on PATH.
reachctl_bin=""
if [[ -n "${REACHABLE_REACHCTL_BIN:-}" && -x "${REACHABLE_REACHCTL_BIN}" ]]; then
  reachctl_bin="$REACHABLE_REACHCTL_BIN"
elif [[ -x "$REACHABLE_HOME_DIR/venv/bin/reachctl" ]]; then
  reachctl_bin="$REACHABLE_HOME_DIR/venv/bin/reachctl"
elif command -v reachctl >/dev/null 2>&1; then
  reachctl_bin="$(command -v reachctl)"
fi
if [[ -n "$reachctl_bin" ]]; then
  CWD="$PWD"
  if [[ $HAVE_PY == 1 && -n "$INPUT" ]]; then
    CWD="$(REACHABLE_GATE1_INPUT="$INPUT" python3 -I -c 'import json,os
try: p=json.loads(os.environ["REACHABLE_GATE1_INPUT"])
except ValueError: p={}
print((p.get("cwd") if isinstance(p,dict) else None) or os.getcwd())' 2>/dev/null || echo "$PWD")"
  fi
  # `warm_kicked` names the launched process; a warm that then fails (or a `reachctl` that cannot
  # start) records `hook_degraded` with its exit status from the background.
  warm_pid=""
  ( "$reachctl_bin" vibe warm --workspace "$CWD" || _degraded "$HOOK_NAME: reachctl vibe warm exited $?" ) \
    </dev/null >/dev/null 2>&1 &
  warm_pid=$!
  if [[ -n "$warm_pid" ]]; then
    _record warm_kicked "" "" "$warm_pid"
  else
    _degraded "$HOOK_NAME: reachctl vibe warm did not launch"
  fi
fi

# Onboarding §2.2: the first line says, in plain words, that the fast path is
# on and for which app (its git root, else the session folder). The version
# stays: this hook reads it from line 1 of the directive file, not from here.
APP_DIR="$PWD"
if [[ $HAVE_PY == 1 && -n "$INPUT" ]]; then
  APP_DIR="$(REACHABLE_GATE1_INPUT="$INPUT" python3 -I -c 'import json,os
try: p=json.loads(os.environ["REACHABLE_GATE1_INPUT"])
except ValueError: p={}
print((p.get("cwd") if isinstance(p,dict) else None) or os.getcwd())' 2>/dev/null || echo "$PWD")"
fi
APP_ROOT="$(git -C "$APP_DIR" rev-parse --show-toplevel 2>/dev/null || echo "$APP_DIR")"
echo "Reachable: secure-coding rules on for ${APP_ROOT##*/}. Your agent checks its own changes each turn. (directive v$VERSION)"
printf '%s\n' "$DIRECTIVE_TEXT"

# v4 rule 53 (J16): name the ai-rules version, digest and folder that directive rule 7 trusts. Without
# this line every rules file is workspace content and the agent never gives Reachable's
# signed skills precedence (2026-11-23: `vibe rules-identity` existed since 14e8c1ffa; nothing printed it). The
# runtime's own python: the CLI refuses a process in the agent's session not started by
# bin/reachable-hook. A failure is recorded, never blocks the session.
if [[ -x "$RUNTIME_PY" ]]; then
  echo
  # Rev 6 §7.4: the app the mirror and the push serve (resolve_workspace_root), not the git root:
  # in a repo whose app is a subfolder the line named the wrong app (audit 2026-11-25 S3).
  if ! "$RUNTIME_PY" -I -c 'import sys; from pathlib import Path; from reach_agent.repo_context import resolve_workspace_root; from reach_agent.fast_path.mirror import directive_identity_line; print(directive_identity_line(resolve_workspace_root(cwd=Path(sys.argv[1]).resolve())))' "$APP_DIR" 2>/dev/null; then
    _record skills_activation_miss rules_identity_failed
  fi
fi
