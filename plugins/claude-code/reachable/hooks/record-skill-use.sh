#!/usr/bin/env bash
# Claude Code PreToolUse, non-blocking (FAST-PATH-SKILLS-ENHANCEMENT §14.3 F4; PostToolUse is not
# sent for Read in Claude Code 2.1.319, so a read is recorded when the agent asks for it).
# Records, in adherence.jsonl next to `skills_activated`, what the agent did with the
# guidance: `skill_invoked` (the skill name), `reference_read` (the file name of a file read
# under the skill's references/ folder) and `code_written` (once per session, the first
# Write/Edit/MultiEdit), and `manifest_written` (file name of a dependency manifest). Nothing else is recorded: any other Read, any other tool, and every
# path other than the reference file name is dropped (rule 79: no repo-derived text).
# Measurement only (rule 64): no transition reads it. Never blocks, never prints.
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

HOOK_NAME=record-skill-use.sh
REACHABLE_HOME_DIR="${REACHABLE_HOME:-$HOME/.reachable}"
LOG_DIR="${REACHABLE_STATE_DIR:-$REACHABLE_HOME_DIR}"
# Unified design §16i I3: before Reachable is installed (no venv) no hook writes anything, anywhere.
[ -d "$REACHABLE_HOME_DIR/venv" ] || exit 0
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

if ! err="$(mkdir -p "$LOG_DIR" 2>&1)"; then
  _degraded "$HOOK_NAME: mkdir $LOG_DIR: $err"
  exit 0
fi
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
  _degraded "$HOOK_NAME: python3 not found; skill use not recorded"
  exit 0
fi

read -r -d '' RECORD_PY <<'PY'
import json, os, re, time

try:
    p = json.loads(os.environ.get("REACHABLE_HOOK_INPUT") or "{}")
except ValueError:
    raise SystemExit(0)
if not isinstance(p, dict):
    raise SystemExit(0)
tool = p.get("tool_name")
inp = p.get("tool_input") if isinstance(p.get("tool_input"), dict) else {}
session = str(p.get("session_id") or "unknown")
path = os.environ["REACHABLE_HOOK_ADHERENCE"]

rec = None
extra = []
if tool == "Skill":
    name = str(inp.get("skill") or "")
    if re.fullmatch(r"[A-Za-z0-9:_.-]{1,80}", name):
        rec = {"event": "skill_invoked", "skill": name}
elif tool == "Read":
    fp = str(inp.get("file_path") or "")
    base = os.path.basename(fp)
    if "/reachable-best-practice/references/" in fp.replace("\\", "/") and re.fullmatch(r"[A-Za-z0-9._-]{1,80}\.md", base):
        rec = {"event": "reference_read", "file": base}
elif tool in ("Write", "Edit", "MultiEdit"):
    seen = False
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - 65536))
            tail = fh.read().decode("utf-8", "replace")
        seen = any(
            '"event":"code_written"' in line and json.dumps(session) in line for line in tail.splitlines()
        )
    except FileNotFoundError:  # nothing recorded yet; any other read error is raised and recorded
        seen = False
    if not seen:
        rec = {"event": "code_written"}
    base = os.path.basename(str(inp.get("file_path") or ""))
    if re.fullmatch(r"pom\.xml|go\.mod|package\.json|requirements[A-Za-z0-9._-]*\.txt", base):
        extra.append({"event": "manifest_written", "file": base})
recs = ([rec] if rec else []) + extra
if not recs:
    raise SystemExit(0)
common = {"host": "claude-code", "session": session, "cwd": str(p.get("cwd") or os.getcwd()),
          "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
with open(path, "a", encoding="utf-8") as fh:
    for r in recs:
        fh.write(json.dumps({**r, **common}, separators=(",", ":")) + "\n")
PY
# The record's failure is kept (its last stderr line: the exception's type and message).
if ! err="$(REACHABLE_HOOK_INPUT="$INPUT" REACHABLE_HOOK_ADHERENCE="$LOG_DIR/adherence.jsonl" \
            python3 -I -c "$RECORD_PY" 2>&1 >/dev/null)"; then
  nl=$'\n'
  _degraded "$HOOK_NAME: ${err##*"$nl"}"
fi
exit 0
