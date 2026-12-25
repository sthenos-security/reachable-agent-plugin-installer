#!/usr/bin/env sh
set -eu
# §16d D28: setup runs in its own process; this folder says whether it still runs.
reachable_setup_state="${REACHABLE_HOME:-$HOME/.reachable}/setup-running"
reachable_setup_when() {
  if [ -n "$1" ]; then python3 -I -c 'from datetime import datetime, timezone

def setup_when(stamp):
    if not stamp:
        return ""
    local = datetime.fromtimestamp(int(stamp), tz=timezone.utc).astimezone()
    today = datetime.now().astimezone().date()
    clock = local.strftime("%-I:%M %p %Z")
    if local.date() == today:
        return "Today, " + clock
    if (today - local.date()).days == 1:
        return "Yesterday, " + clock
    year = " " + str(local.year) if local.year != today.year else ""
    return local.strftime("%b") + " " + str(local.day) + year + ", " + clock

import sys
print(setup_when(sys.argv[1]))
' "$1"; fi
}
reachable_setup_started="$(reachable_setup_when "$(cat "$reachable_setup_state/started_at" 2>/dev/null || true)")"
reachable_setup_alive() {
  kill -0 "$1" 2>/dev/null || return 1
  # The pid may belong to another process after a restart: its command names the folder.
  if [ -r "/proc/$1/cmdline" ]; then
    tr '\000' ' ' < "/proc/$1/cmdline" | grep -qF "$reachable_setup_state"
    return
  fi
  if command -v ps >/dev/null 2>&1; then
    ps -ww -p "$1" -o command= 2>/dev/null | grep -qF "$reachable_setup_state"
    return
  fi
  return 0
}
# D28 (2026-11-23): the ending is that app's answer. A command in another app gets its own answer
# and leaves the ending for the app that was set up.
reachable_setup_for_here() {
  reachable_setup_ws="$(cat "$reachable_setup_state/workspace" 2>/dev/null || true)"
  [ -n "$reachable_setup_ws" ] || return 0   # a setup started before this file existed
  [ "$reachable_setup_ws" = "$(cd "${REACHABLE_WORKSPACE:-$(pwd)}" 2>/dev/null && pwd -P)" ]
}
# Field case 2026-12-01: an update's ending was never shown (its chat had ended). Hours later, after another runtime
# was installed, a new `reachable: setup` printed that old "Reachable was updated to <old build>." and installed
# nothing. A successful ending is stale when the update it reports is not the runtime installed now, or it is older
# than ENDING_KEPT_MINUTES; a stale ending is dropped (and said on stderr) and setup runs. A failed ending is kept
# whatever its age: it says why, and the runtime it wanted is not installed by design.
reachable_setup_ending_stale() {
  [ "$(cat "$1/exit" 2>/dev/null)" = 0 ] || return 1
  reachable_setup_to="$(cat "$1/updating_to" 2>/dev/null || true)"
  if [ -n "$reachable_setup_to" ]; then
    reachable_setup_now_build="$(ls -d "${REACHABLE_HOME:-$HOME/.reachable}"/venv/lib/python3*/site-packages/reachable-*.dist-info 2>/dev/null | head -n 1 | sed -E 's#.*/reachable-(.*)[.]dist-info$#\1#')"
    [ "$reachable_setup_to" != "$reachable_setup_now_build" ] && return 0
  fi
  [ -n "$(find "$1/exit" -mmin +30 2>/dev/null)" ] && return 0
  return 1
}
reachable_setup_drop_stale() {
  # A note for the log, never the chat (Al 2026-12-01: it printed in the chat as setup's answer).
  mkdir -p "${REACHABLE_HOME:-$HOME/.reachable}/logs"
  echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) dropped an earlier setup's unshown ending ($(cat "$1/started" 2>/dev/null || echo unknown time), $(cat "$1/updating_to" 2>/dev/null || echo no update)): it no longer describes this install." >> "${REACHABLE_HOME:-$HOME/.reachable}/logs/setup-endings.log"
  rm -rf "$1"
}
reachable_setup_key() {
  printf '%s' "$1" | cksum | cut -d ' ' -f 1
}
reachable_setup_ended="${REACHABLE_HOME:-$HOME/.reachable}/setup-ended"
# C-5: another app's setup needs the folder; this one ended (or was interrupted) for its own app. Move it to that
# app's key instead of deleting it: only that app reads it.
reachable_setup_park() {
  reachable_setup_park_ws="$(cat "$reachable_setup_state/workspace")"
  mkdir -p "$reachable_setup_ended"
  reachable_setup_park_to="$reachable_setup_ended/$(reachable_setup_key "$reachable_setup_park_ws")"
  rm -rf "$reachable_setup_park_to"
  mv "$reachable_setup_state" "$reachable_setup_park_to"
}
# This app's parked ending, shown once: the ending, or "interrupted" when the setup process left no exit code.
reachable_setup_show_parked() {
  reachable_setup_here="$(cd "${REACHABLE_WORKSPACE:-$(pwd)}" 2>/dev/null && pwd -P)" || return 1
  reachable_setup_parked="$reachable_setup_ended/$(reachable_setup_key "$reachable_setup_here")"
  [ -d "$reachable_setup_parked" ] || return 1
  if reachable_setup_ending_stale "$reachable_setup_parked"; then
    reachable_setup_drop_stale "$reachable_setup_parked"
    return 1
  fi
  if [ -f "$reachable_setup_parked/exit" ]; then
    reachable_setup_state_here="$reachable_setup_state"
    reachable_setup_state="$reachable_setup_parked"
    reachable_setup_show_ending
    reachable_setup_state="$reachable_setup_state_here"
  else
    rm -rf "$reachable_setup_parked"
    printf '%s\n' 'Setup was interrupted. Say `reachable: setup` to finish.'
  fi
}
reachable_setup_stop() {
  # The one stop path (Al 2026-12-06: `setup stop` is gone; a confirmed uninstall stops a running setup).
  # C-10: in its first moments the setup process has not written its pid yet. Wait for it (the
  # launcher's own limit), then stop it; a launch that failed meanwhile removed the folder.
  reachable_setup_pid="$(cat "$reachable_setup_state/pid" 2>/dev/null || true)"
  reachable_setup_waited=0
  while [ -z "$reachable_setup_pid" ] && [ -d "$reachable_setup_state" ] && [ "$reachable_setup_waited" -lt 30 ]; do
    sleep 1
    reachable_setup_waited=$((reachable_setup_waited + 1))
    reachable_setup_pid="$(cat "$reachable_setup_state/pid" 2>/dev/null || true)"
  done
  if [ -n "$reachable_setup_pid" ]; then
    python3 -I -c '
import os
import signal
import subprocess
import sys
import time

root = int(sys.argv[1])


def parents():
    rows = {}
    if os.path.isdir("/proc"):
        for name in os.listdir("/proc"):
            if not name.isdigit():
                continue
            try:
                with open("/proc/%s/stat" % name) as handle:
                    fields = handle.read().rsplit(")", 1)[1].split()
            except OSError:
                continue  # the process ended while being read
            rows[int(name)] = int(fields[1])
        return rows
    listing = subprocess.run(["ps", "-A", "-o", "pid=", "-o", "ppid="], capture_output=True, text=True, check=True)
    for line in listing.stdout.splitlines():
        pid, ppid = line.split()
        rows[int(pid)] = int(ppid)
    return rows


def tree():
    rows = parents()
    found = [root]
    for pid in found:
        found.extend(child for child, parent in rows.items() if parent == pid and child not in found)
    return found


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


targets = tree()
try:
    group = os.getpgid(root)
except ProcessLookupError:
    group = None
for sig in (signal.SIGTERM, signal.SIGKILL):
    for pid in targets:
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            continue  # already ended
    if group is not None:
        try:
            os.killpg(group, sig)
        except ProcessLookupError:
            group = None
    deadline = time.monotonic() + 10
    while any(alive(pid) for pid in targets) and time.monotonic() < deadline:
        time.sleep(0.1)
    if not any(alive(pid) for pid in targets):
        break
' "$reachable_setup_pid"
  fi
  rm -rf "$reachable_setup_state"
}
reachable_setup_phase() {
  if [ ! -d "$reachable_setup_state" ]; then echo none; return; fi
  if [ -f "$reachable_setup_state/exit" ]; then echo done; return; fi
  reachable_setup_pid="$(cat "$reachable_setup_state/pid" 2>/dev/null || true)"
  if [ -n "$reachable_setup_pid" ]; then
    if reachable_setup_alive "$reachable_setup_pid"; then echo running
    elif [ -f "$reachable_setup_state/exit" ]; then echo done
    else echo interrupted
    fi
    return
  fi
  reachable_setup_started_at="$(cat "$reachable_setup_state/started_at" 2>/dev/null || true)"
  case "$reachable_setup_started_at" in ''|*[!0-9]*) reachable_setup_started_at=0 ;; esac
  if [ $(( $(date +%s) - reachable_setup_started_at )) -lt 60 ]; then echo running; else echo interrupted; fi
}
reachable_setup_step() {
  # §16g G1: the installer's current step, read from what it printed (its "▶ " step lines),
  # and how long setup has run. install.sh is not changed (principle 9).
  # Doctor prints no "▶ " heading, only "Doctor started": the latest of the two is the step.
  reachable_setup_now="$(grep -e '^▶ ' -e '^  Doctor started' "$reachable_setup_state/install.out" 2>/dev/null | tail -n 1 | sed 's/^▶ //' || true)"
  [ -n "$reachable_setup_now" ] || return 0
  if [ "$reachable_setup_now" = "  Doctor started" ]; then
    reachable_setup_now="Installing the scanners and the vulnerability database (up to 10 min)"
  fi
  reachable_setup_t0="$(cat "$reachable_setup_state/started_at" 2>/dev/null || true)"
  case "$reachable_setup_t0" in ''|*[!0-9]*) printf 'Step: %s.\n' "$reachable_setup_now"; return 0 ;; esac
  printf 'Step: %s, %s min so far.\n' "$reachable_setup_now" "$(( ($(date +%s) - reachable_setup_t0) / 60 ))"
}
reachable_setup_show_ending() {
  reachable_setup_rc="$(cat "$reachable_setup_state/exit" 2>/dev/null || echo 1)"
  if [ -s "$reachable_setup_state/ending.out" ] || [ -s "$reachable_setup_state/ending.err" ]; then
    cat "$reachable_setup_state/ending.out" "$reachable_setup_state/ending.err" 2>/dev/null || true
  elif [ "$reachable_setup_rc" != 0 ] && grep -qF 'this workspace was NOT wired' "$reachable_setup_state/install.out" "$reachable_setup_state/install.err" 2>/dev/null; then
    # The installer's wiring failure: its CLI lines are not shown (reachable-cli-boundary); the recorded reason is.
    reachable_setup_why="$("${REACHABLE_HOME:-$HOME/.reachable}/venv/bin/python" -I -c 'from reach_agent.daemon_recovery import CrashLoop, crash_loop_path
print(CrashLoop(crash_loop_path()).last_reason() or '"'"''"'"')' 2>/dev/null || true)"
    if [ -n "$reachable_setup_why" ]; then
      printf 'Setup didn'"'"'t finish: Reachable is installed, but its background program did not start: %s. Say `reachable: setup` to try again.
' "$reachable_setup_why"
    else
      printf '%s\n' 'Setup didn'"'"'t finish: Reachable is installed, but its background program did not start. Say `reachable: setup` to try again.'
    fi
  elif [ "$reachable_setup_rc" != 0 ]; then
    # §16g G3: the step that failed and the installer's last error line.
    reachable_setup_failed_step="$(grep -e '^▶ ' "$reachable_setup_state/install.out" 2>/dev/null | tail -n 1 | sed 's/^▶ //' || true)"
    # A daemon of another home is a note on stderr (§S12). It is not why setup failed.
    reachable_setup_last_error="$(grep -v '^[[:space:]]*$' "$reachable_setup_state/install.err" 2>/dev/null | grep -v 'Reachable left the background program of another home running' | grep -v 'Reachable left a background program running' | tail -n 1 | sed 's/^[[:space:]]*//' || true)"
    if [ -z "$reachable_setup_last_error" ]; then
      reachable_setup_last_error="$(grep 'connecting it to this folder failed' "$reachable_setup_state/install.out" 2>/dev/null | tail -n 1 | sed 's/^[[:space:]]*//; s/^[^Rr]*//' || true)"
    fi
    if [ -n "$reachable_setup_failed_step" ] && [ -n "$reachable_setup_last_error" ]; then
      printf 'Setup didn'"'"'t finish: %s failed: %s. Say `reachable: setup` to try again.
' "$reachable_setup_failed_step" "$reachable_setup_last_error"
    else
      printf '%s\n' 'Setup didn'"'"'t finish. Say `reachable: setup` to try again.'
    fi
    echo ""
    echo "Details:"
    tail -n 20 "$reachable_setup_state/install.err" 2>/dev/null | sed 's/^/  /' || true
    tail -n 20 "$reachable_setup_state/install.out" 2>/dev/null | sed 's/^/  /' || true
  fi
  rm -rf "$reachable_setup_state"
}
reachable_setup_help_line=""
case "$(reachable_setup_phase)" in
  running) reachable_setup_help_line="$(if [ -s "$reachable_setup_state/updating_to" ]; then printf 'Please wait, Reachable is updating to %s (started %s).
' "$(cat "$reachable_setup_state/updating_to")" "$reachable_setup_started"; if reachable_setup_for_here; then reachable_setup_step; fi; elif reachable_setup_for_here; then printf 'Please wait, still installing Reachable (started %s).
' "$reachable_setup_started"; reachable_setup_step; else printf 'Please wait, Reachable is being installed for another app (started %s). Try again when it'"'"'s done.
' "$reachable_setup_started"; fi)" ;;
  interrupted) if reachable_setup_for_here; then reachable_setup_help_line='Setup was interrupted. Say `reachable: setup` to finish.'; fi ;;
esac
workspace="${REACHABLE_WORKSPACE:-${CLAUDE_PROJECT_DIR:-$(pwd)}}"
if [ "$#" -gt 1 ] || { [ "$#" -eq 1 ] && [ "$1" != "more" ]; }; then
  echo "usage: help.sh [more]" >&2
  exit 2
fi
if [ "${1:-}" = "more" ]; then
cat <<'EOF'
reachable: setup              set Reachable up for this app (once)
reachable: status             what Reachable is doing, what it found and fixed
reachable: findings           the top open security issues, each with its file
                              and line
reachable: settings           keys, and choosing fix, scan or off
reachable: help               show these commands and the next thing to do
reachable: uninstall          remove Reachable from this computer
reachable: fix                Your agent fixes security issues; Reachable
                              verifies every fix.
reachable: scan               Reachable finds security issues and never changes
                              your code.
reachable: off                Reachable is off: it is not scanning, fixing or
                              verifying your code.
reachable: version            which build is running
reachable: upgrades           whether your agent raises a language version when
                              a security fix needs it: `reachable: upgrades
                              auto` (the default) or `reachable: upgrades ask`
                              to be asked first
reachable: grab               use Reachable in this chat instead of another one
                              (in the same folder)
reachable: release            stop using Reachable in this chat
EOF
  exit 0
fi
if [ -n "${REACHABLE_HOME:-}" ]; then
  if [ -z "${HOME:-}" ]; then
    echo "REACHABLE_HOME is set but HOME is empty; cannot determine agent config home for reachable setup." >&2
    exit 1
  fi
  reachable_home="${REACHABLE_HOME}"
fi
if [ -z "${REACHABLE_HOME:-}" ]; then
  reachable_user_home=""
reachable_uid="$(/usr/bin/id -u 2>/dev/null || id -u 2>/dev/null || true)"
reachable_user="$(/usr/bin/id -un 2>/dev/null || id -un 2>/dev/null || true)"
if [ -n "$reachable_uid" ] && [ -x /usr/bin/getent ]; then
  reachable_user_home="$(/usr/bin/getent passwd "$reachable_uid" | /usr/bin/awk -F: '{print $6}' || true)"
fi
if [ -z "$reachable_user_home" ] && [ -n "$reachable_uid" ] && [ -x /bin/getent ]; then
  reachable_user_home="$(/bin/getent passwd "$reachable_uid" | /usr/bin/awk -F: '{print $6}' || true)"
fi
if [ -z "$reachable_user_home" ] && [ -n "$reachable_user" ] && [ -x /usr/bin/dscl ]; then
  reachable_user_home="$(/usr/bin/dscl . -read "/Users/$reachable_user" NFSHomeDirectory 2>/dev/null | /usr/bin/awk '{print $2}' || true)"
fi
if [ -z "$reachable_user_home" ]; then
  echo "Could not determine the OS account home for reachable setup." >&2
  exit 1
fi
case "$reachable_user_home" in
  /tmp/*|/private/tmp/*|/var/folders/*)
    echo "Refusing to install reachable into a temporary HOME: $reachable_user_home" >&2
    exit 1
    ;;
esac
HOME="$reachable_user_home"
export HOME
reachable_home="$HOME/.reachable"
fi
if [ -z "${PYTHON:-}" ] && [ -x "$reachable_home/venv/bin/python" ]; then
  PYTHON="$reachable_home/venv/bin/python"
  export PYTHON
fi
reachctl_bin="${REACHABLE_REACHCTL_BIN:-}"
if [ -n "$reachctl_bin" ]; then
  if "$reachctl_bin" --version >/dev/null 2>&1; then :; else
    reachable_probe_rc=$?
    if [ "$reachable_probe_rc" != 2 ]; then
      echo "Configured REACHABLE CLI is not healthy: $reachctl_bin" >&2
      exit 1
    fi
  fi
elif [ -x "$reachable_home/venv/bin/reachctl" ]; then
  if "$reachable_home/venv/bin/reachctl" --version >/dev/null 2>&1; then
    reachctl_bin="$reachable_home/venv/bin/reachctl"
  else
    reachable_probe_rc=$?
    if [ "$reachable_probe_rc" = 2 ]; then
      reachctl_bin="$reachable_home/venv/bin/reachctl"
    fi
  fi
fi
if [ -n "$reachctl_bin" ] && [ -z "${REACHABLE_REACHCTL_BIN:-}" ]; then
  reachable_stamp="$(cd "$(dirname "$0")/.." && pwd)/.reachable-runtime-build"
  if [ -f "$reachable_stamp" ]; then
    reachable_wanted="$(tr -d '[:space:]' < "$reachable_stamp")"
    reachable_have="$(ls -d "$reachable_home"/venv/lib/python3*/site-packages/reachable-*.dist-info 2>/dev/null | head -n 1 | sed -E 's#.*/reachable-(.*)[.]dist-info$#\1#')"
    if [ "$reachable_have" != "$reachable_wanted" ]; then
      echo "Reachable on this computer (${reachable_have:-unknown build}) is a different build than this plugin ($reachable_wanted). Say \`reachable: setup\` to update it."
      exit 0
    fi
  fi
fi
# No runtime: Reachable isn't installed. A runtime that fails says why; it
# used to be hidden and reported as "isn't set up" (audit 2026-11-04).
if [ -z "$reachctl_bin" ]; then
  app_line="Reachable isn't set up for $(basename "$workspace"). Say \`reachable: setup\`."
elif action_out="$("$reachctl_bin" vibe action --workspace "$workspace" 2>&1)" && [ -n "$action_out" ]; then
  app_line="$(printf '%s\n' "$action_out" | head -n 1)"
else
  app_line="App: Reachable couldn't read this folder's setting ($(printf '%s' "$action_out" | tail -n 1)). Say \`reachable: status\`."
fi
# §16d D28: while setup runs, help still shows help; the app line says setup is running.
if [ -n "$reachable_setup_help_line" ]; then
  app_line="$reachable_setup_help_line"
fi
cat <<'EOF'
Reachable makes your agent write safer code, scans your app by itself,
and can fix what it finds. Reachable may send code snippets and metadata
to the LLM you connect to improve its analysis. With a local model,
nothing leaves this computer.
EOF
echo ""
echo "$app_line"
echo ""
cat <<'EOF'
reachable: setup              set Reachable up for this app (once)
reachable: status             what Reachable is doing, what it found and fixed
reachable: findings           the top open security issues, each with its file
                              and line
reachable: settings           keys, and choosing fix, scan or off
reachable: help               show these commands and the next thing to do
reachable: uninstall          remove Reachable from this computer
reachable: fix                Your agent fixes security issues; Reachable
                              verifies every fix.
reachable: scan               Reachable finds security issues and never changes
                              your code.
reachable: off                Reachable is off: it is not scanning, fixing or
                              verifying your code.
reachable: version            which build is running
reachable: upgrades           whether your agent raises a language version when
                              a security fix needs it: `reachable: upgrades
                              auto` (the default) or `reachable: upgrades ask`
                              to be asked first
reachable: grab               use Reachable in this chat instead of another one
                              (in the same folder)
reachable: release            stop using Reachable in this chat
EOF
# REACHABLE-PLUGIN-NEXT-DESIGN §4: "the undo line moves to W1 and `help`" (setup asks nothing, N1). Fixes are ordinary
# edits in place: in git, Off then the agent undoes Reachable's fixes (§S11 "Undo"); no git, no undo.
echo ""
if command -v git >/dev/null 2>&1 && git -C "$workspace" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
cat <<'EOF'
Every fix is an ordinary edit. To undo Reachable's fixes, set Reachable to Off,
then ask your agent to undo the Reachable fixes. It sees which issues Reachable
fixed and keeps your other changes. Avoid `git restore`: it also removes your
own changes to those files.
EOF
else
cat <<'EOF'
This folder has no version history, so fixes can't be undone automatically.
Make a copy first if you want one.
EOF
fi
# Unified §5 / §5.1 (tracker 31): help ends with the next thing to do. The flow is setup, then
# status: line 1 tells the user to say setup when the app is not set up, and so does this line.
echo ""
case "$app_line" in
  *'`reachable: setup`'*) echo 'Next: say `reachable: setup`.' ;;
  *) echo 'Next: say `reachable: status` to see what Reachable is doing.' ;;
esac
# N65 (Al 2026-12-05): help, and only help, ends with the copyright and the website.
echo ""
echo "Reachable by Sthenos Security, Inc. · https://sthenosec.com · Copyright © 2026 Sthenos Security, Inc."
