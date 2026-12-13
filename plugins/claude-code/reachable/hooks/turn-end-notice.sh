#!/usr/bin/env bash
# Claude Code Stop, non-blocking (FAST-PATH-SKILLS-ENHANCEMENT §14.3 F6).
# At the end of a turn in which the agent wrote code, RECORDS one line: whether the skill was
# invoked and which reference files were read, plus a warning when a dependency manifest changed and
# dependency-hygiene.md was not requested (the PreToolUse hook sees the request, not whether the host allowed the read). It reads only the records of record-skill-use.sh, records it only
# when it differs from the last line for this session, and never blocks (rule 64: an
# observation, no transition reads it). Unified design §16c U6 (UX review 2026-11-20): it goes to
# adherence.jsonl only, never the user's screen; a per-turn telemetry line was noise.
set -uo pipefail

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

HOOK_NAME=turn-end-notice.sh
REACHABLE_HOME_DIR="${REACHABLE_HOME:-$HOME/.reachable}"
LOG_DIR="${REACHABLE_STATE_DIR:-$REACHABLE_HOME_DIR}"
# Unified design §16i I3: before Reachable is installed (no venv) no hook writes anything, anywhere.
[ -d "$REACHABLE_HOME_DIR/venv" ] || exit 0
# Nothing recorded yet this install: nothing to sum up.
[ -e "$LOG_DIR/adherence.jsonl" ] || exit 0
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

if ! command -v python3 >/dev/null 2>&1; then
  _degraded "$HOOK_NAME: python3 not found; turn not summed up"
  exit 0
fi

read -r -d '' RECORD_PY <<'PY'
import json, os, time

path = os.environ["REACHABLE_HOOK_ADHERENCE"]
try:
    p = json.loads(os.environ.get("REACHABLE_HOOK_INPUT") or "{}")
except ValueError:
    raise SystemExit(0)
session = str((p if isinstance(p, dict) else {}).get("session_id") or "")
if not session:
    raise SystemExit(0)
with open(path, "rb") as fh:
    fh.seek(0, 2)
    fh.seek(max(0, fh.tell() - 262144))
    lines = fh.read().decode("utf-8", "replace").splitlines()
events = []
for line in lines:
    try:
        r = json.loads(line)
    except ValueError:
        continue
    if isinstance(r, dict) and r.get("session") == session:
        events.append(r)
if not any(r.get("event") == "code_written" for r in events):
    raise SystemExit(0)
invoked = any(r.get("event") == "skill_invoked" for r in events)
read = sorted({str(r.get("file")) for r in events if r.get("event") == "reference_read" and r.get("file")})
manifests = sorted({str(r.get("file")) for r in events if r.get("event") == "manifest_written" and r.get("file")})
line = "REACHABLE skills this turn: invoked %s; asked to read: %s" % ("yes" if invoked else "NO", ", ".join(read) or "none")
if manifests and "dependency-hygiene.md" not in read:
    line += ". WARNING: %s changed and dependency-hygiene.md was not requested" % ", ".join(manifests)
last = next((r.get("text") for r in reversed(events) if r.get("event") == "turn_notice"), None)
if last == line:
    raise SystemExit(0)
with open(path, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({"event": "turn_notice", "text": line, "host": "claude-code", "session": session,
                         "cwd": str(p.get("cwd") or os.getcwd()),
                         "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, separators=(",", ":")) + "\n")
PY
# The record's failure is kept (its last stderr line: the exception's type and message).
if ! err="$(REACHABLE_HOOK_INPUT="$INPUT" REACHABLE_HOOK_ADHERENCE="$LOG_DIR/adherence.jsonl" \
            python3 -I -c "$RECORD_PY" 2>&1 >/dev/null)"; then
  nl=$'\n'
  _degraded "$HOOK_NAME: ${err##*"$nl"}"
fi
exit 0
