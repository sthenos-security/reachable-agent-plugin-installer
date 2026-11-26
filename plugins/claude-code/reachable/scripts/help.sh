#!/usr/bin/env sh
set -eu
# §16d D28: setup runs in its own process; this folder says whether it still runs.
reachable_setup_state="${REACHABLE_HOME:-$HOME/.reachable}/setup-running"
reachable_setup_started="$(cat "$reachable_setup_state/started" 2>/dev/null || true)"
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
  # §16g G2: when the installer's output has not changed for `setup_no_progress_seconds`, say so. Never
  # "stuck", never advice.
  reachable_setup_out_at="$(stat -c %Y "$reachable_setup_state/install.out" 2>/dev/null || stat -f %m "$reachable_setup_state/install.out" 2>/dev/null || true)"
  case "$reachable_setup_out_at" in ''|*[!0-9]*) return 0 ;; esac
  reachable_setup_idle=$(( $(date +%s) - reachable_setup_out_at ))
  if [ "$reachable_setup_idle" -ge 300 ]; then
    printf 'No progress for %s min.\n' "$(( reachable_setup_idle / 60 ))"
  fi
}
reachable_setup_show_ending() {
  reachable_setup_rc="$(cat "$reachable_setup_state/exit" 2>/dev/null || echo 1)"
  if [ -s "$reachable_setup_state/ending.out" ] || [ -s "$reachable_setup_state/ending.err" ]; then
    cat "$reachable_setup_state/ending.out" "$reachable_setup_state/ending.err" 2>/dev/null || true
  elif [ "$reachable_setup_rc" != 0 ]; then
    # §16g G3: the step that failed and the installer's last error line.
    reachable_setup_failed_step="$(grep -e '^▶ ' "$reachable_setup_state/install.out" 2>/dev/null | tail -n 1 | sed 's/^▶ //' || true)"
    reachable_setup_last_error="$(grep -v '^[[:space:]]*$' "$reachable_setup_state/install.err" 2>/dev/null | tail -n 1 | sed 's/^[[:space:]]*//' || true)"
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
  running) reachable_setup_help_line="$(printf 'Please wait, still configuring Reachable (started %s).
' "$reachable_setup_started"
    reachable_setup_step)" ;;
  interrupted) reachable_setup_help_line='Setup was interrupted. Say `reachable: setup` to finish.' ;;
esac
workspace="${REACHABLE_WORKSPACE:-$(pwd)}"
if [ "$#" -gt 1 ] || { [ "$#" -eq 1 ] && [ "$1" != "more" ]; }; then
  echo "usage: help.sh [more]" >&2
  exit 2
fi
if [ "${1:-}" = "more" ]; then
cat <<'EOF'
reachable: setup              set Reachable up for this app (once)
reachable: status             what Reachable is doing, what it found and fixed
reachable: findings           the top open problems, each with its file and line
reachable: settings           keys, and turning Reachable on or off
reachable: help               show these commands and the next thing to do
reachable: uninstall          remove Reachable from this computer
reachable: continue           yes to the question Reachable just asked (setup, uninstall)
reachable: exit               no to that question
EOF
  exit 0
fi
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
if [ -n "${REACHABLE_HOME:-}" ]; then
  reachable_home="${REACHABLE_HOME}"
else
  reachable_home="$HOME/.reachable"
fi
if [ -z "${PYTHON:-}" ] && [ -x "$reachable_home/venv/bin/python" ]; then
  PYTHON="$reachable_home/venv/bin/python"
  export PYTHON
fi
reachctl_bin="${REACHABLE_REACHCTL_BIN:-}"
if [ -n "$reachctl_bin" ]; then
  if ! "$reachctl_bin" --version >/dev/null 2>&1; then
    echo "Configured REACHABLE CLI is not healthy: $reachctl_bin" >&2
    exit 1
  fi
elif [ -x "$reachable_home/venv/bin/reachctl" ]; then
  if "$reachable_home/venv/bin/reachctl" --version >/dev/null 2>&1; then
    reachctl_bin="$reachable_home/venv/bin/reachctl"
  fi
fi
if [ -n "$reachctl_bin" ] && [ -z "${REACHABLE_REACHCTL_BIN:-}" ]; then
  reachable_stamp="$(cd "$(dirname "$0")/.." && pwd)/.reachable-runtime-build"
  if [ -f "$reachable_stamp" ]; then
    reachable_wanted="$(tr -d '[:space:]' < "$reachable_stamp")"
    reachable_have="$(ls -d "$reachable_home"/venv/lib/python3*/site-packages/reachable-*.dist-info 2>/dev/null | head -n 1 | sed -E 's#.*/reachable-(.*)[.]dist-info$#\1#')"
    if [ "$reachable_have" != "$reachable_wanted" ]; then
      echo "Reachable on this computer (${reachable_have:-unknown build}) is a different build than this plugin ($reachable_wanted). Type \`reachable: setup\` to update it."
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
and can fix what it finds. Your code stays on this computer unless an AI
key or a Reachable account is connected; `reachable: settings` shows which.
EOF
echo ""
echo "$app_line"
echo ""
cat <<'EOF'
reachable: setup              set Reachable up for this app (once)
reachable: status             what Reachable is doing, what it found and fixed
reachable: findings           the top open problems, each with its file and line
reachable: settings           keys, and turning Reachable on or off
reachable: help               show these commands and the next thing to do
reachable: uninstall          remove Reachable from this computer
reachable: continue           yes to the question Reachable just asked (setup, uninstall)
reachable: exit               no to that question
EOF
