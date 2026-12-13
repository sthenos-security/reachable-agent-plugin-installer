#!/usr/bin/env sh
set -eu
if [ -n "${CLAUDE_CODE_CHILD_SESSION:-}" ]; then
  echo "Your agent can't run Reachable's setup. Type \`reachable: setup\` yourself."
  exit 2
fi
script_dir="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
package_root="$(dirname "$script_dir")"
workspace="${REACHABLE_WORKSPACE:-${CLAUDE_PROJECT_DIR:-$(pwd)}}"
# `--workspace <folder>`: set up the folder the user named, without an
# environment-variable prefix the agent may not use (AGENT-CLI-BOUNDARY §3.3,
# onboarding §5 rule 2).
# `--replace-apps-inside` (onboarding §5 rule 4): the user chose to check the
# whole folder, so apps set up on their own inside it become part of it.
# `--background` (§16d D28, §A8.6): the chat's run returns at once; the install runs in its own
# process. The typed `reachable: setup` passes it.
replace_apps_inside=""
named_workspace=""
background=""
reachable_setup_usage() {
  echo "usage: setup.sh [--workspace <existing folder> [--replace-apps-inside]] [--background]" >&2
  exit 2
}
while [ "$#" -gt 0 ]; do
  case "$1" in
    --workspace)
      if [ "$#" -lt 2 ] || [ -n "$named_workspace" ] || [ ! -d "$2" ]; then reachable_setup_usage; fi
      workspace="$(CDPATH= cd -- "$2" && pwd)"
      named_workspace=1
      shift 2
      ;;
    --replace-apps-inside)
      if [ -z "$named_workspace" ] || [ -n "$replace_apps_inside" ]; then reachable_setup_usage; fi
      replace_apps_inside=1
      shift
      ;;
    --background)
      if [ -n "$background" ]; then reachable_setup_usage; fi
      background=1
      shift
      ;;
    --remove-login-items)
      # §S12: the user's yes to "An older Reachable starts at login (<file>). Remove it?" (`reachable: continue`).
      if [ "$#" -ne 1 ]; then reachable_setup_usage; fi
      exec python3 -I "$script_dir/uninstall_core.py" leftovers remove-login-items
      ;;
    *)
      reachable_setup_usage
      ;;
  esac
done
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
reachable_setup_child="${REACHABLE_SETUP_CHILD:-}"
unset REACHABLE_SETUP_CHILD
if [ -z "$reachable_setup_child" ]; then
  if reachable_setup_show_parked; then exit 0; fi
  case "$(reachable_setup_phase)" in
    running)
      if [ -s "$reachable_setup_state/updating_to" ]; then printf 'Please wait, Reachable is updating to %s (started %s).
' "$(cat "$reachable_setup_state/updating_to")" "$reachable_setup_started"; if reachable_setup_for_here; then reachable_setup_step; fi; elif reachable_setup_for_here; then printf 'Please wait, still installing Reachable (started %s).
' "$reachable_setup_started"; reachable_setup_step; else printf 'Please wait, Reachable is being installed for another app (started %s). Try again when it'"'"'s done.
' "$reachable_setup_started"; fi
      exit 0 ;;
    done)
      # The ending is that app's answer, shown once. It used to be deleted here, so typing setup again
      # after the install finished printed only "already installed", with no word that the scan had
      # started (found 2026-11-28 on a local build).
      # A failed ending is not shown again: it told the user to type setup to try again, and this is that try
      # (field case 2026-12-03 16:03: setup replayed the 15:56 failure and installed nothing).
      if reachable_setup_ending_stale "$reachable_setup_state"; then
        reachable_setup_drop_stale "$reachable_setup_state"
      elif reachable_setup_for_here && [ "$(cat "$reachable_setup_state/exit" 2>/dev/null)" != 0 ]; then
        reachable_setup_drop_stale "$reachable_setup_state"
      elif reachable_setup_for_here; then reachable_setup_show_ending; exit 0
      else reachable_setup_park
      fi ;;
    interrupted)
      if reachable_setup_for_here; then
        reachable_setup_started="$(reachable_setup_when "$(cat "$reachable_setup_state/started_at" 2>/dev/null || true)")"
        rm -rf "$reachable_setup_state"
        printf 'Stopped an unfinished setup from %s.\n' "${reachable_setup_started:-an earlier time}"
      else
        reachable_setup_park
      fi ;;
  esac
fi
reachable_registry="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/plugins/installed_plugins.json"
if [ -f "$reachable_registry" ]; then
  reachable_others="$(python3 -I - "$reachable_registry" "$package_root" <<'PY'
import json, sys
from pathlib import Path
path = Path(sys.argv[1])
# What a malformed file raises, read anywhere below (a missing key, a list where a
# dict was, a path that is not a string). No apostrophes here: macOS sh 3.2 parses quotes in this heredoc.
UNREADABLE = (OSError, ValueError, KeyError, TypeError, AttributeError)
def stop(unreadable):
    # §16d D9: one plain line naming the file, no traceback; the check is not skipped.
    print(f"UNREADABLE Reachable can't read Claude Code's plugin list ({unreadable}), so setup stopped and nothing was changed. Fix that file, then run setup again.")
    sys.exit(0)
try:
    registry = json.loads(path.read_text(encoding="utf-8"))
    plugins = registry["plugins"].items()
except UNREADABLE:
    stop(path)
me = Path(sys.argv[2]).resolve()
# A plugin from a local folder catalog runs from that folder, while the registry
# records its cached copy: that entry is this plugin, not another one.
local_catalogs = path.parent / "known_marketplaces.json"
try:
    catalogs = json.loads(local_catalogs.read_text(encoding="utf-8")) if local_catalogs.is_file() else {}
    if not isinstance(catalogs, dict):
        raise ValueError(local_catalogs)
except UNREADABLE:
    stop(local_catalogs)
def runs_from_its_catalog(plugin_id):
    try:
        source = (catalogs.get(plugin_id.split("@", 1)[-1]) or {}).get("source") or {}
        return source.get("source") == "directory" and me.is_relative_to(Path(source["path"]).resolve())
    except UNREADABLE:
        stop(local_catalogs)
others = []
try:
    for plugin_id, entries in plugins:
        if plugin_id.split("@")[0] != "reachable":
            continue
        for entry in entries:
            # Unified design 16h H3 (rev 5.8): any scope; only another Reachable plugin refuses.
            if Path(entry["installPath"]).resolve() != me and not runs_from_its_catalog(plugin_id):
                others.append(f"{plugin_id} {entry['installPath']}")
except UNREADABLE:
    stop(path)
for other in others:
    print(other)
PY
)"
  reachable_stop="$(printf '%s\n' "$reachable_others" | grep -E '^UNREADABLE ' | head -n 1 | cut -d' ' -f2-)"
  if [ -n "$reachable_stop" ]; then
    echo "$reachable_stop"
    exit 1
  fi
  if [ -n "$reachable_others" ]; then
    printf '%s\n' "$reachable_others" | while read -r other_id other_where; do
      echo "Another Reachable is installed in Claude Code at $other_where. Remove it with \`/plugin uninstall $other_id\`, then type \`reachable: setup\` again."
    done
    exit 1
  fi
fi
# Which folder (REACHABLE-PLUGIN-NEXT-DESIGN §S5). The folder setup runs in is the folder the agent was
# opened in (the prompt hook runs it there, `prompt_command.launch_folder`; a skill runs it from the fresh
# chat's folder, §S6 / N18). "An app is set up only from a chat launched in that app's folder or a folder
# inside it. Reachable never sets up a folder below the one the agent was opened in." The home folder, or a
# folder that is not an app and holds apps below it, installs nothing and says which folder to open (the
# reopen line); a folder inside a bigger project asks whole project or this folder (both contain it).
reachable_launch="$(pwd -P)"
reachable_is_app() {
  if [ -e "$1/.git" ]; then return 0; fi
  for reachable_manifest in package.json pyproject.toml setup.py requirements.txt go.mod Cargo.toml pom.xml build.gradle build.gradle.kts Gemfile composer.json; do
    if [ -f "$1/$reachable_manifest" ]; then return 0; fi
  done
  return 1
}
reachable_reopen() {
  # $1: the folder to open the agent in (a name below the launch folder, or a full path).
  printf 'Open your agent in the app'"'"'s folder (`cd %s && claude`) and type `reachable: setup` there.
' "$1"
}
if [ -n "$named_workspace" ]; then
  # `--workspace` answers the subfolder question only (§4): the folder must contain the launch folder.
  reachable_named="$(CDPATH= cd -- "$workspace" && pwd -P)"
  case "$reachable_launch/" in
    "${reachable_named%/}"/*) ;;
    *)
      echo "Reachable works on the app your agent is open in. This chat was opened in \`$reachable_launch\`, which doesn't contain \`$reachable_named\`."
      reachable_reopen "$reachable_named"
      exit 0 ;;
  esac
fi
if [ -z "$named_workspace" ] && [ -z "${REACHABLE_WORKSPACE:-}" ]; then
  here="$(CDPATH= cd -- "$workspace" && pwd -P)"
  home_dir="$(CDPATH= cd -- "${HOME:-/}" 2>/dev/null && pwd -P || echo "${HOME:-/}")"
  # Unified design §16a rule 12 [b286 #21]: inside a git work tree, "this folder or the whole project?" comes
  # first (§S5: "a folder inside an app: asks as today").
  project=""
  if command -v git >/dev/null 2>&1; then
    project="$(git -C "$here" rev-parse --show-toplevel 2>/dev/null || true)"
  fi
  if [ -n "$project" ]; then
    project="$(CDPATH= cd -- "$project" && pwd -P)"
  fi
  if [ -n "$project" ] && [ "$project" != "$here" ] && [ "$project" != "$home_dir" ]; then
    echo "This folder is part of a bigger project. Scan just $(basename "$here"), or the whole project $project? Most people pick the whole project."
    if [ -n "${REACHABLE_TYPED_COMMAND:-}" ]; then
      echo "Type \`reachable: setup $project\` for the whole project, or \`reachable: setup $here\` for just this folder."
    else
      echo "(For the agent: ask the user, then run this setup again with --workspace and the chosen folder.)"
    fi
    exit 0
  fi
  reachable_names=""
  app_count=0
  for candidate in "$here"/*/; do
    [ -d "$candidate" ] || continue
    candidate="${candidate%/}"
    if reachable_is_app "$candidate"; then
      reachable_names="$reachable_names$(basename "$candidate")
"
      app_count=$((app_count + 1))
    fi
  done
  if [ "$here" = "$home_dir" ] || { [ "$app_count" -ge 1 ] && ! reachable_is_app "$here"; }; then
    if [ "$app_count" -eq 0 ]; then
      echo "Reachable works on the app your agent is open in. This chat was opened in \`$here\`, your home folder."
      reachable_reopen "<your app's folder>"
    else
      # "`a`", "`a` and `b`", "`a`, `b` and `c`".
      reachable_apps="$(printf '%s' "$reachable_names" | awk '{ n[NR] = "`" $0 "`" } END { for (i = 1; i <= NR; i++) { if (i > 1) printf "%s", (i == NR ? " and " : ", "); printf "%s", n[i] } }')"
      echo "Reachable works on the app your agent is open in. This chat was opened in \`$here\`, which holds $reachable_apps."
      reachable_reopen "$(printf '%s' "$reachable_names" | head -n 1)"
      if [ "$app_count" -ge 2 ]; then echo "For several apps, open one agent in each."; fi
    fi
    exit 0
  fi
fi
# REACHABLE-PLUGIN-NEXT-DESIGN N1 (Al 2026-11-30): setup asks no question. It installs, then opens the
# Settings page, where the user picks keys and the mode and clicks Save and start (§S7); nothing scans before
# that click (N2). An app with a state.db `apps` row (N73, the only list of set-up apps) is KNOWN: same build, it is told so.
reachable_state_db="${REACHABLE_HOME:-$HOME/.reachable}/state.db"
if [ -f "$reachable_state_db" ] && command -v python3 >/dev/null 2>&1; then
  if REACHABLE_STATE_DB="$reachable_state_db" REACHABLE_WORKSPACE="$workspace" python3 -I -c '
import os, sqlite3, sys
from pathlib import Path
con = sqlite3.connect("file:" + os.environ["REACHABLE_STATE_DB"] + "?mode=ro", uri=True, timeout=5)
if con.execute("PRAGMA user_version").fetchone()[0] == 0:
    sys.exit(1)  # schema v0: no daemon has run, so no app is set up
row = con.execute("SELECT 1 FROM apps WHERE app_path=?", (str(Path(os.environ["REACHABLE_WORKSPACE"]).resolve()),)).fetchone()
sys.exit(0 if row else 1)
'; then
    reachable_registered=1
  fi
fi
# §16i I7 (Al, 2026-11-22): "when you install, the vibe daemon and any scanner pipeline should not
# be running -- this should never happen." I-6 (2026-11-28): only Reachable's daemon is stopped, identified as the
# installer's `stop_managed_daemon` and the full uninstall identify it (`<python> -m reach_agent [options] _daemon`,
# uninstall_core._DAEMON_COMMAND), with its process group (its scan workers). A user's own `reachctl` run, an
# editor, a `tail`, the agent's MCP server: none is the daemon, none is stopped. The whole command line is matched,
# so a path with spaces or with "mcp" in it changes nothing. Setup starts the new daemon.
reachable_running() {
  # Never this setup or any process above it (the hook, the background launcher, the agent).
  ps -axo pid=,ppid=,uid=,command= | awk -v me="$$" -v uid="$(id -u)" '
    { ppid[$1] = $2; line[$1] = $0; owner[$1] = $3 }
    END {
      p = me
      while (p != "" && p != 0 && !(p in above)) { above[p] = 1; p = ppid[p] }
      for (pid in line) {
        if (owner[pid] != uid || (pid in above)) continue
        if (line[pid] ~ /[ 	]-m[ 	]+reach_agent([ 	]+-[^ 	]+)*[ 	]+_daemon([ 	]|$)/) print pid
      }
    }'
}
# REACHABLE-PLUGIN-NEXT-DESIGN §S12 (§S16 row 9): every setup, the same build included, stops each daemon that is
# provably Reachable's own: its command line (above), its start time (a pid reused since the listing is never
# signalled) and its home: this Reachable home, or a home folder that no longer exists. A daemon of another existing
# home (a test's scratch REACHABLE_HOME) is left running and named on stderr (Details only). Its home is
# REACHABLE_HOME in its environment, else $HOME/.reachable (Linux /proc/<pid>/environ; macOS `ps -E`).
reachable_env_of() {
  if [ -r "/proc/$1/environ" ]; then
    tr '\000' '\n' < "/proc/$1/environ" | sed -n "s/^$2=//p" | head -n 1
  else
    ps -E -ww -o command= -p "$1" | sed -n "s/.* $2=//p" | sed 's/ [A-Za-z_][A-Za-z0-9_]*=.*$//' | head -n 1
  fi
}
reachable_started_at() {
  ps -o lstart= -p "$1" 2>/dev/null | sed 's/^ *//; s/ *$//' || true  # nothing: the process has exited
}
# One line per daemon to stop: "<pid> <start time>". §S12 "Which home: any" (Al 2026-12-03: "there should be only one
# vibe daemon on the system, period"; "everything else should get killed, it is rogue"): every Reachable daemon of
# this user is one, whatever its home; only the one setup keeps (reachable_keep) is left.
reachable_ours() {
  for reachable_pid in $(reachable_running); do
    reachable_started="$(reachable_started_at "$reachable_pid")"
    [ -n "$reachable_started" ] || continue
    printf '%s %s\n' "$reachable_pid" "$reachable_started"
  done
}
# The lines of $1 whose process still runs with the same start time.
reachable_still() {
  printf '%s\n' "$1" | while read -r reachable_pid reachable_started; do
    [ -n "$reachable_pid" ] || continue
    # A zombie has exited; its parent has not reaped it yet. It is not a second daemon. A process still executing is.
    reachable_state="$(ps -o stat= -p "$reachable_pid" 2>/dev/null | sed 's/^ *//' | cut -c1 || true)"
    [ "$reachable_state" = "Z" ] && continue
    if [ "$(reachable_started_at "$reachable_pid")" = "$reachable_started" ]; then
      printf '%s %s\n' "$reachable_pid" "$reachable_started"
    fi
  done
}
# The daemon leads its own process group: signal the group so its workers stop with it.
reachable_signal() {
  reachable_still "$1" | while read -r reachable_pid reachable_started; do
    reachable_pgid="$(ps -p "$reachable_pid" -o pgid= 2>/dev/null | tr -d '[:space:]' || true)"
    if [ -n "$reachable_pgid" ] && [ "$reachable_pgid" = "$reachable_pid" ]; then
      kill "-$2" "-$reachable_pgid" 2>/dev/null || true  # gone since the check: nothing to stop
    else
      kill "-$2" "$reachable_pid" 2>/dev/null || true
    fi
  done
}
# Every setup (§S12), the same build included: run here, after the installer check, and on the same-build path of
# an app already set up, before the lifecycle restart.
reachable_stop_leftovers() {
  # N44: a daemon of a build that can drain is asked first: no new scan starts, the running ones finish (up to the
  # drain cap, then they are cancelled), what is queued is saved and replayed at the next start. A daemon that cannot
  # drain or does not answer is stopped below as before.
  # Not graceful (no daemon answered the drain, a build without it, or the drain failed): the reason goes to setup's
  # log (stderr: setup-running/install.err when setup runs on its own), and the user hears one line if a daemon was
  # then stopped without waiting for its work.
  reachable_drain_note=""
  # §S12 row 1 (Al 2026-12-02): on the same build, this home's live daemon (the singleton lock on the current lock
  # file, and a signed answer) is kept: setup only registers the app (§A8.6). Every other daemon is a leftover.
  reachable_keep=""
  if [ -n "$reachable_same_build" ] && [ -x "$reachable_venv/bin/python" ]; then
    # -v and the log: which daemon was kept, and why none was, is in setup-daemon.log (b293 matrix: setup after a
    # SIGKILL started no daemon and nothing said which branch it took).
    mkdir -p "${REACHABLE_HOME:-$HOME/.reachable}/logs"
    reachable_keep_out="$("$reachable_venv/bin/reachctl" vibe -- -v setup live-daemon --workspace "$workspace"       2>>"${REACHABLE_HOME:-$HOME/.reachable}/logs/setup-daemon.log")" || {
      echo "Setup didn't finish: it couldn't check Reachable's background program. Say \`reachable: setup\` to try again." >&2
      exit 1
    }
    # Non-scan commands write their log lines on stdout too (cli-design.md "Logging Architecture"): the pid is
    # the line that is only a number; no such line, no daemon to keep. b300 matrix 48998163136: after a SIGKILL the
    # answer was two log lines, read as a pid, so setup kept a dead daemon and never started one.
    printf '%s
' "$reachable_keep_out" >>"${REACHABLE_HOME:-$HOME/.reachable}/logs/setup-daemon.log"
    reachable_keep="$(printf '%s
' "$reachable_keep_out" | sed -n '/^[0-9][0-9]*$/p')"
    if [ "$(printf '%s' "$reachable_keep" | grep -c .)" -gt 1 ]; then
      echo "Setup didn't finish: the check of Reachable's background program named more than one. Say \`reachable: setup\` to try again." >&2
      exit 1
    fi
  fi
  if [ -n "$reachable_keep" ]; then
    :  # kept: not drained, not stopped
  elif [ -x "${REACHABLE_HOME:-$HOME/.reachable}/venv/bin/python" ]; then
    if reachable_drain_out="$("${REACHABLE_HOME:-$HOME/.reachable}/venv/bin/reachctl" vibe setup drain 2>&1)"; then
      reachable_drain_last="$(printf '%s\n' "$reachable_drain_out" | tail -n 1)"
      case "$reachable_drain_last" in
        drained) ;;
        "not drained") reachable_drain_note="no daemon answered the drain (none running, a build without it, or it did not stop in time)" ;;
        *) reachable_drain_note="the drain gave no answer: $reachable_drain_last" ;;
      esac
    else
      reachable_drain_note="the drain failed (exit $?): $(printf '%s\n' "$reachable_drain_out" | tail -n 1)"
    fi
  else
    reachable_drain_note="no installed runtime to ask for a drain"
  fi
  reachable_found="$(reachable_ours | while read -r reachable_pid reachable_started; do
    [ "$reachable_pid" = "$reachable_keep" ] || printf '%s %s\n' "$reachable_pid" "$reachable_started"
  done)"
  # Read again right before the signal: a pid whose start time changed since the listing is another process now.
  reachable_found="$(reachable_still "$reachable_found")"
  if [ -n "$reachable_found" ]; then
    # §S12 "version <v or unknown>": read before the stop (a gone process has no environment). The daemon's start
    # environment carries it (cli.py DAEMON_VERSION_ENV); a build before that has none and says "unknown".
    reachable_versions="$(printf '%s\n' "$reachable_found" | while read -r reachable_pid reachable_started; do
      printf '%s %s\n' "$reachable_pid" "$(reachable_env_of "$reachable_pid" REACHABLE_DAEMON_VERSION || true)"
    done)"
    reachable_signal "$reachable_found" TERM
    reachable_waited=0
    while [ "$reachable_waited" -lt 10 ] && [ -n "$(reachable_still "$reachable_found")" ]; do
      sleep 1
      reachable_waited=$((reachable_waited + 1))
    done
    reachable_left="$(reachable_still "$reachable_found")"
    if [ -n "$reachable_left" ]; then
      reachable_signal "$reachable_left" KILL
      # N44: the new daemon starts only after this process is gone. A force-kill returns before the process has left
      # the process list; starting then is the second copy.
      reachable_waited=0
      while [ "$reachable_waited" -lt 10 ] && [ -n "$(reachable_still "$reachable_left")" ]; do
        sleep 1
        reachable_waited=$((reachable_waited + 1))
      done
      if [ -n "$(reachable_still "$reachable_left")" ]; then
        echo "Setup didn't finish: an older copy of Reachable was still running after it was stopped. Say \`reachable: setup\` to try again." >&2
        exit 1
      fi
    fi
    printf '%s\n' "$reachable_found" | while read -r reachable_pid reachable_started; do
      reachable_version="$(printf '%s\n' "$reachable_versions" | sed -n "s/^$reachable_pid //p" | head -n 1)"
      echo "Reachable found an older copy of itself still running (started $reachable_started, version ${reachable_version:-unknown}) and stopped it."
    done
    if [ -n "$reachable_drain_note" ]; then
      echo "Reachable setup: the background service was stopped without draining: $reachable_drain_note." >&2
      echo 'Reachable restarted the old background service without waiting for its work; it rescans your apps now.'
    fi
  fi
  # §S12's other rows: scanner processes a gone daemon left (stopped), and on an update an older build's background wait
  # (left; its chat may be woken once) and MCP server (left; other chats restart). stdlib, beside this script.
  reachable_updating=""
  if [ -n "$reachable_have" ] && [ -z "$reachable_same_build" ]; then reachable_updating="--updating"; fi
  if ! python3 -I "$script_dir/uninstall_core.py" leftovers after-stop $reachable_updating; then
    echo "Setup didn't finish: it couldn't stop what an older Reachable left running. Say \`reachable: setup\` to try again." >&2
    exit 1
  fi
}
# §16i I7 (Al, 2026-11-22): "if I install and I have an already working install + vibe daemon +
# pipeline, it should just return saying this version is already installed." The build this
# plugin belongs to (the local build's stamp, else the plugin's own version) against the
# runtime's installed build. Same and healthy: nothing is reinstalled; leftover daemons are still stopped below
# (§S12), except when this app is already set up, which returns here.
reachable_wanted="1.0.0rc2"
if [ -f "$package_root/.reachable-runtime-build" ]; then
  reachable_wanted="$(tr -d '[:space:]' < "$package_root/.reachable-runtime-build")"
fi
reachable_venv="${REACHABLE_HOME:-$HOME/.reachable}/venv"
reachable_have="$(ls -d "$reachable_venv"/lib/python3*/site-packages/reachable-*.dist-info 2>/dev/null | head -n 1 | sed -E 's#.*/reachable-(.*)[.]dist-info$#\1#')"
# N45 (Al 2026-12-01): a chat opened before an update still runs the older plugin. Its setup must not put the older
# runtime back over the newer one every app shares: it changes nothing and says how to get the new one. Every host
# runs this script (Cursor, goose, ... have no prompt hook to ask first). The order is prompt_command's, beside it.
if [ -n "$reachable_have" ] && [ "$reachable_have" != "$reachable_wanted" ]; then
if ! command -v python3 >/dev/null 2>&1; then
  printf '%s\n' 'Setup didn'"'"'t finish: python3 isn'"'"'t installed. Install python3, then say `reachable: setup` to try again.' >&2
  exit 1
fi
  reachable_newer="$(python3 -I -B -c 'import sys; sys.path.insert(0, sys.argv[1]); import prompt_command as p; print(p.NEWER_RUNTIME.format(have=sys.argv[2]) if p.is_newer_release(sys.argv[2], sys.argv[3]) else "")' "$script_dir" "$reachable_have" "$reachable_wanted")"
  if [ -n "$reachable_newer" ]; then
    printf '%s\n' "$reachable_newer"
    exit 0
  fi
fi
reachable_same_build=""
# §A4.4: a runtime whose files changed after its install is not kept. The daemon refuses to start on it and names
# `reachable: setup` as the one next step, so setup reinstalls it from the signed release (the update path below).
reachable_intact=""
if [ -n "$reachable_have" ] && [ "$reachable_have" = "$reachable_wanted" ] && [ -x "$reachable_venv/bin/reachctl" ]; then
  # The check's reason ("the install ledger signature does not match its manifest") is for the log, not the chat
  # (Al 2026-12-06: the internal words reached the user); the chat gets one plain line.
  mkdir -p "${REACHABLE_HOME:-$HOME/.reachable}/logs"
  if "$reachable_venv/bin/reachctl" vibe setup runtime-intact >/dev/null       2>>"${REACHABLE_HOME:-$HOME/.reachable}/logs/setup-runtime-check.log"; then
    reachable_intact=1
  else
    echo "Reachable setup: Reachable's program changed since it was installed; installing it again." >&2
  fi
fi
if [ -n "$reachable_have" ] && [ "$reachable_have" = "$reachable_wanted" ] && [ -z "${REACHABLE_FORCE_RUNTIME_INSTALL:-}" ]     && [ -n "$reachable_intact" ] && "$reachable_venv/bin/reachctl" --version >/dev/null 2>&1; then
  reachable_same_build=1
  if [ -n "${reachable_registered:-}" ]; then
    # §S12 "on every setup, same build included": leftover daemons and scanners are stopped; this home's live daemon
    # is kept (Al 2026-12-02), and only when there is none does the lifecycle manager start one (§S16 rows 4/5).
    # An upgrade stops the old daemon and waits until that process is gone before the new one starts (N44).
    reachable_stop_leftovers
    # The live daemon was kept: nothing to replace. With none kept, a new one is started.
    echo "setup $(date -u +%Y-%m-%dT%H:%M:%SZ): live daemon kept: ${reachable_keep:-none}"       >>"${REACHABLE_HOME:-$HOME/.reachable}/logs/setup-daemon.log"
    if [ -z "$reachable_keep" ] && ! "$reachable_venv/bin/reachctl" vibe -- -v setup restart-daemon --workspace "$workspace"         >>"${REACHABLE_HOME:-$HOME/.reachable}/logs/setup-daemon.log" 2>&1; then
      echo "Setup didn't finish: Reachable couldn't restart its background program. Say \`reachable: setup\` to try again." >&2
      exit 1
    fi
    # REACHABLE-PLUGIN-NEXT-DESIGN §S7 App, Running | `reachable: setup` | same build: one line of checks, or the
    # page (to verify, or on a failed check), never "already installed".
    exec "$reachable_venv/bin/reachctl" vibe setup again --workspace "$workspace"
  fi
fi
# §S12: a separate cleanup confirmation when an old login item points into this Reachable home. It is not the
# install-consent question removed by N1. `reachable: continue` removes it (`--remove-login-items`); another message
# leaves it in place (prompt_command).
if ! command -v python3 >/dev/null 2>&1; then
  printf '%s\n' 'Setup didn'"'"'t finish: python3 isn'"'"'t installed. Install python3, then say `reachable: setup` to try again.' >&2
  exit 1
fi
if [ -z "$reachable_setup_child" ]; then
  reachable_login_items="$(python3 -I "$script_dir/uninstall_core.py" leftovers login-items)"
  if [ -n "$reachable_login_items" ]; then
    printf '%s
' "$reachable_login_items"
    echo 'To remove it, type `reachable: continue`.'
  fi
fi
if [ -z "$reachable_setup_child" ]; then
  if ! command -v python3 >/dev/null 2>&1; then
    printf '%s\n' 'Setup didn'"'"'t finish: python3 isn'"'"'t installed. Install python3, then say `reachable: setup` to try again.' >&2
    exit 1
  fi
  # D28 (3): setup said again while it runs never starts a second install. The phase check above
  # and this claim are two steps, so two setups started together both pass the check; the claim
  # is one atomic mkdir, and the one that loses it answers "still configuring" instead of
  # deleting the winner's state (b288 matrix run 45733373108: the first setup exited 1).
  mkdir -p "$(dirname -- "$reachable_setup_state")"
  if ! mkdir "$reachable_setup_state" 2>/dev/null; then
    reachable_setup_started="$(reachable_setup_when "$(cat "$reachable_setup_state/started_at" 2>/dev/null || date +%s)")"
    if [ -s "$reachable_setup_state/updating_to" ]; then printf 'Please wait, Reachable is updating to %s (started %s).
' "$(cat "$reachable_setup_state/updating_to")" "$reachable_setup_started"; if reachable_setup_for_here; then reachable_setup_step; fi; elif reachable_setup_for_here; then printf 'Please wait, still installing Reachable (started %s).
' "$reachable_setup_started"; reachable_setup_step; else printf 'Please wait, Reachable is being installed for another app (started %s). Try again when it'"'"'s done.
' "$reachable_setup_started"; fi
    exit 0
  fi
  reachable_setup_started_utc="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  reachable_setup_started_epoch="$(date +%s)"
  reachable_setup_started="$(reachable_setup_when "$reachable_setup_started_epoch")"
  printf '%s\n' "$reachable_setup_started_utc" > "$reachable_setup_state/started"
  printf '%s\n' "$reachable_setup_started_epoch" > "$reachable_setup_state/started_at"
  (cd "$workspace" && pwd -P) > "$reachable_setup_state/workspace"
  if [ -z "${reachable_same_build:-}" ] && [ -x "${REACHABLE_HOME:-$HOME/.reachable}/venv/bin/reachctl" ] \
      && [ "${reachable_have:-}" != "$reachable_wanted" ]; then
    printf '%s
' "$reachable_wanted" > "$reachable_setup_state/updating_to"
  fi
  reachable_setup_pid=$$
  # Digits only. A blank parent id (the process is already gone) must not be compared as a number:
  # zsh reports "number expected" and setup stops.
  while :; do
    case "$reachable_setup_pid" in
      ''|*[!0-9]*|0|1) break ;;
    esac
    printf '%s
' "$reachable_setup_pid"
    reachable_setup_pid="$(ps -o ppid= -p "$reachable_setup_pid" 2>/dev/null | tr -cd '0-9')"
  done > "$reachable_setup_state/parents"
  set -- --workspace "$workspace"
  if [ -n "$replace_apps_inside" ]; then set -- "$@" --replace-apps-inside; fi
  if ! REACHABLE_SETUP_CHILD="$reachable_setup_state" python3 -I -c '
import os
import subprocess
import sys
import time

state, launch_seconds, command = sys.argv[1], float(sys.argv[2]), sys.argv[3:]
pid_file = os.path.join(state, "pid")


def write(name, text):
    tmp = os.path.join(state, name + ".tmp")
    with open(tmp, "w") as handle:
        handle.write(text)
    os.replace(tmp, os.path.join(state, name))


first = os.fork()
if first:
    os.waitpid(first, 0)
    deadline = time.monotonic() + launch_seconds
    while not os.path.exists(pid_file):
        if time.monotonic() > deadline:
            sys.exit(1)
        time.sleep(0.05)
    sys.exit(0)
os.setsid()
if os.fork():
    os._exit(0)
null = os.open(os.devnull, os.O_RDWR)
out = os.open(os.path.join(state, "install.out"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
err = os.open(os.path.join(state, "install.err"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
os.dup2(null, 0)
os.dup2(out, 1)
os.dup2(err, 2)
for fd in (null, out, err):
    os.close(fd)
write("pid", str(os.getpid()))
rc = subprocess.call(command, stdin=0, stdout=1, stderr=2)
try:
    write("exit", str(rc if rc >= 0 else 128 - rc))
except FileNotFoundError:
    # Stopped (`reachable: uninstall` removed the folder): nothing is left to report to.
    print("setup ended after it was stopped", file=sys.stderr)
' \
      "$reachable_setup_state" 30 sh "$script_dir/$(basename -- "$0")" "$@" </dev/null >/dev/null 2>&1; then
    rm -rf "$reachable_setup_state"
    echo "Setup didn't finish: Reachable couldn't start the install. Say \`reachable: setup\` to try again." >&2
    exit 1
  fi
  # A first install or an update is the long run: the chat returns at once (D28). The runtime is
  # already this build: setup only talks to the daemon (A8.6), so this process waits for that answer.
  if [ -n "$background" ] && [ -z "${reachable_same_build:-}" ]; then
    if [ -x "${REACHABLE_HOME:-$HOME/.reachable}/venv/bin/reachctl" ]; then
      if [ "${reachable_have:-}" = "$reachable_wanted" ]; then printf 'Reachable is installing %s again (its program changed since it was installed); scanning stopped. The Settings page opens when the update is done. Reachable'"'"'s scanning agents may share small code snippets and metadata with your AI provider. To change the configuration after setup, type `reachable: settings`. Make sure an AI key and GitHub access are set there; without them, Reachable'"'"'s verdicts and fixes may be of lower quality.
' "$reachable_wanted"; else printf 'Reachable is updating to %s; scanning stopped. The Settings page opens when the update is done. Reachable'"'"'s scanning agents may share small code snippets and metadata with your AI provider. To change the configuration after setup, type `reachable: settings`. Make sure an AI key and GitHub access are set there; without them, Reachable'"'"'s verdicts and fixes may be of lower quality.
' "$reachable_wanted"; fi
    else
      if [ "$(uname -s)" = Darwin ]; then reachable_setup_minutes=6; else reachable_setup_minutes=12; fi; printf 'Installing Reachable (about %s min). Its Settings page opens in a few minutes, while the rest installs. Reachable'"'"'s scanning agents may share small code snippets and metadata with your AI provider. To change the configuration after setup, type `reachable: settings`. Make sure an AI key and GitHub access are set there; without them, Reachable'"'"'s verdicts and fixes may be of lower quality.
' "$reachable_setup_minutes"
    fi
    :
    exit 0
  fi
  while :; do
    case "$(reachable_setup_phase)" in
      done) break ;;
      running) sleep 1 ;;
      none)
        printf '%s\n' 'Setup was stopped. Nothing was set up. Say `reachable: setup` to start again.' >&2
        exit 1 ;;
      *)
        rm -rf "$reachable_setup_state"
        printf '%s\n' 'Setup was interrupted. Say `reachable: setup` to finish.' >&2
        exit 1 ;;
    esac
  done
  for reachable_setup_file in install.out ending.out; do
    if [ -f "$reachable_setup_state/$reachable_setup_file" ]; then cat "$reachable_setup_state/$reachable_setup_file"; fi
  done
  for reachable_setup_file in install.err ending.err; do
    if [ -f "$reachable_setup_state/$reachable_setup_file" ]; then cat "$reachable_setup_state/$reachable_setup_file" >&2; fi
  done
  reachable_setup_rc="$(cat "$reachable_setup_state/exit")"
  rm -rf "$reachable_setup_state"
  exit "$reachable_setup_rc"
fi
# The IMMUTABLE per-version asset, never the mutable front door.
#
# This plugin pins the SHA-384 of one exact install.sh. `/download/install.sh`
# changes whenever reach-dist changes it -- measured 2026-10-14: 93 commits
# since January, 7 in the last 90 days -- so pinning against it would break
# every already-installed plugin on each installer change, and plugins update
# lazily through marketplaces. The versioned release asset never changes, so
# the pin always matches.
#
# §16i I7 (2026-11-22): the runtime follows the plugin. install.sh runs with --update and this
# plugin's --version, so updating the plugin and then typing `reachable: setup` is the upgrade.
installer_url="${REACHABLE_INSTALLER_URL:-https://github.com/sthenos-security/reach-dist/releases/download/v1.0.0rc2/install.sh}"
release_manifest_url="${REACHABLE_RELEASE_MANIFEST_URL:-https://sthenosec.com/download/manifest.json}"
installer_sha384="db3d6a4839e71fc4f76e9f466c6d4c77a7d391aaf4feebf05314de9b976aae2d5de02d32396b223eeaee94f63d3197cb"
verify_plugin_installer="${REACHABLE_VERIFY_PLUGIN_INSTALLER:-1}"
# §16i I7: setup installs the release this plugin belongs to, never a newer one, so the plugin and
# the runtime are always one build (a newer runtime under an older plugin gives no verdict).
release_selector="${REACHABLE_RELEASE_SELECTOR:-1.0.0rc2}"
local_wheel="${REACHABLE_LOCAL_WHEEL:-}"
# A local build's package names its own wheel and installer (scripts/build-local-plugin-install.sh).
# They win over the shell: a terminal that sourced an older build's env.sh pointed setup at a
# deleted wheel (Al, 2026-11-22 21:11).
if [ -f "$package_root/.reachable-local-wheel" ]; then
  local_wheel="$(head -n 1 "$package_root/.reachable-local-wheel")"
  installer_url="$(head -n 1 "$package_root/.reachable-local-installer")"
  # The build writes these $HOME-relative (literal `$HOME/...`) so it can be copied to another
  # user's home (INSTALLER-PLUGIN-TEST-PLAN.md §17); expand them here.
  case "$local_wheel" in '$HOME'/*) local_wheel="$HOME${local_wheel#'$HOME'}" ;; esac
  case "$installer_url" in 'file://$HOME'/*) installer_url="file://$HOME${installer_url#'file://$HOME'}" ;; esac
fi
release_channel="${REACHABLE_RELEASE_CHANNEL:-public}"
candidate_dist_base_url="${REACHABLE_CANDIDATE_DIST_BASE_URL:-}"
bootstrap_install_args="--skip-install"
curl_connect_timeout="${REACH_LLM_CONNECT_TIMEOUT:-5}"
curl_archive_timeout="${REACH_HTTP_ARCHIVE_DOWNLOAD_TIMEOUT:-60}"
case "$release_channel" in
  public)
    if [ -n "$candidate_dist_base_url" ]; then
      echo "REACHABLE_CANDIDATE_DIST_BASE_URL requires REACHABLE_RELEASE_CHANNEL=candidate." >&2
      exit 2
    fi
    ;;
  candidate)
    # Candidate assets are private draft-release assets.  This wrapper is used
    # only by the hosted release gate: a customer package must never acquire a
    # token or silently downgrade to public latest while proving candidate N.
    if [ -z "$candidate_dist_base_url" ]; then
      echo "Candidate setup requires REACHABLE_CANDIDATE_DIST_BASE_URL." >&2
      exit 2
    fi
    if [ -z "${GITHUB_TOKEN:-}" ]; then
      echo "Candidate setup requires the CI-only release-assets token in GITHUB_TOKEN." >&2
      exit 2
    fi
    ;;
  *)
    echo "REACHABLE_RELEASE_CHANNEL must be public or candidate, got: $release_channel" >&2
    exit 2
    ;;
esac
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
if [ "$verify_plugin_installer" != "0" ]; then
  metadata="$package_root/reachable-plugin.json"
  marker="$package_root/.reachable-plugin-installer.json"
  if [ ! -f "$metadata" ]; then
    echo "REACHABLE plugin installer metadata is missing: $metadata" >&2
    exit 1
  fi
  metadata_agent="$(sed -n 's/.*"agent"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$metadata" | head -n 1 | tr '_' '-')"
  metadata_version="$(sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$metadata" | head -n 1)"
  if [ "$metadata_agent" != "claude-code" ]; then
    echo "REACHABLE plugin installer agent mismatch: expected claude-code, got $metadata_agent" >&2
    exit 1
  fi
  if [ -z "$metadata_version" ]; then
    echo "REACHABLE plugin installer version is missing in $metadata" >&2
    exit 1
  fi
  if [ -f "$marker" ]; then
    marker_version="$(sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$marker" | head -n 1)"
    marker_signature="$(sed -n 's/.*"signature_bundle"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$marker" | head -n 1)"
    if [ "$marker_version" != "$metadata_version" ]; then
      echo "REACHABLE plugin installer marker version mismatch: expected $metadata_version, got $marker_version" >&2
      exit 1
    fi
    if [ -z "$marker_signature" ]; then
      echo "REACHABLE plugin installer marker is missing signature bundle provenance" >&2
      exit 1
    fi
  elif [ "${REACHABLE_REQUIRE_PLUGIN_PROVENANCE:-0}" = "1" ]; then
    echo "REACHABLE plugin installer provenance marker is missing. Reinstall from the signed curl installer or verified marketplace." >&2
    exit 1
  fi
fi
# A8.6: the runtime is already this build. Setup only talks to the daemon. It does not
# download or verify install.sh.
if [ -z "$reachable_same_build" ]; then
tmp_dir="${REACHABLE_HOME:-$HOME/.reachable}/tmp"
mkdir -p "$tmp_dir"
tmp="$(mktemp "$tmp_dir/reachable-install.XXXXXX")"
cleanup() { rm -f "$tmp"; }
trap cleanup EXIT
curl -fsSL --connect-timeout "$curl_connect_timeout" --max-time "$curl_archive_timeout" "$installer_url" -o "$tmp"
# --- L1: verify install.sh by digest, not by signature --------------------
#
# The key, the verifier and this script all arrive in the SAME unverified plugin
# package, so a signature check against a key from that package buys nothing a
# digest does not. The digest instead:
#   * defends CDN and release tampering equally,
#   * prevents rollback equally -- an exact digest is an exact version,
#   * is immune to signing-key theft,
#   * needs only a hash tool: no Python, no venv, no network, no sudo,
#   * behaves identically in CI/CD, on a desktop and on a node.
# install.sh then does the signed-manifest work, where a real verifier exists.
#
# SHA-384 because that is what CNSA 1.0 specifies and what `openssl dgst` runs
# through the host's validated module in FIPS mode.
if [ -z "$installer_sha384" ]; then
  echo "This REACHABLE plugin package was built without an installer digest." >&2
  echo "It cannot verify the installer, so it refuses to run it." >&2
  echo "Reinstall the plugin from the signed marketplace release." >&2
  exit 1
fi
installer_actual=""
installer_digest_tool=""
installer_digest_out=""
# Each tool's output is captured before it is parsed: a tool that is present but fails (a
# FIPS-mode openssl refusing, a read error) is named with its error, never reported as missing.
if command -v openssl >/dev/null 2>&1; then
  # Preferred: on a FIPS host this runs in the validated module.
  installer_digest_tool="openssl dgst -sha384"
  if ! installer_digest_out="$(openssl dgst -sha384 "$tmp" 2>&1)"; then
    echo "REACHABLE cannot verify the installer: $installer_digest_tool failed: $installer_digest_out" >&2
    exit 1
  fi
  installer_actual="$(printf '%s
' "$installer_digest_out" | awk '{print $NF}')"
elif command -v sha384sum >/dev/null 2>&1; then
  installer_digest_tool="sha384sum"
  if ! installer_digest_out="$(sha384sum "$tmp" 2>&1)"; then
    echo "REACHABLE cannot verify the installer: $installer_digest_tool failed: $installer_digest_out" >&2
    exit 1
  fi
  installer_actual="$(printf '%s
' "$installer_digest_out" | awk '{print $1}')"
elif command -v shasum >/dev/null 2>&1; then
  installer_digest_tool="shasum -a 384"
  if ! installer_digest_out="$(shasum -a 384 "$tmp" 2>&1)"; then
    echo "REACHABLE cannot verify the installer: $installer_digest_tool failed: $installer_digest_out" >&2
    exit 1
  fi
  installer_actual="$(printf '%s
' "$installer_digest_out" | awk '{print $1}')"
fi
if [ -n "$installer_digest_tool" ] && [ -z "$installer_actual" ]; then
  echo "REACHABLE cannot verify the installer: $installer_digest_tool printed no digest." >&2
  exit 1
fi
if [ -z "$installer_actual" ]; then
  echo "REACHABLE cannot verify the installer: no SHA-384 tool was found." >&2
  echo "Install one, then re-run setup:" >&2
  echo "  Debian/Ubuntu:  sudo apt-get install -y openssl" >&2
  echo "  Fedora/RHEL:    sudo dnf install -y openssl" >&2
  echo "  Alpine:         sudo apk add openssl" >&2
  echo "  macOS:          shasum ships with macOS; check your PATH" >&2
  exit 1
fi
if [ "$installer_actual" != "$installer_sha384" ]; then
  # Three different causes land here and they need different actions, so the
  # message names all three instead of asserting the alarming one. Measured
  # 2026-10-14: sthenosec.com returns its SPA index page with HTTP 200 for any
  # missing path, and `curl -f` does NOT fail on that -- so "the URL is wrong"
  # is a routine way to reach this branch, not an exotic one.
  echo "REACHABLE installer does not match what this plugin was built against." >&2
  echo "  expected $installer_sha384" >&2
  echo "  received $installer_actual" >&2
  echo "" >&2
  if head -c 64 "$tmp" | grep -qiE "<!doctype html|<html"; then
    echo "The download is an HTML page, not a shell script. The installer URL is" >&2
    echo "wrong or is being intercepted by a proxy or captive portal:" >&2
    echo "  $installer_url" >&2
  else
    echo "Most likely, in order:" >&2
    echo "  1. This plugin is out of date and the installer has moved on." >&2
    echo "     Update the plugin, then re-run setup." >&2
    echo "  2. A proxy or CDN served something other than the real installer." >&2
    echo "  3. The installer was tampered with." >&2
  fi
  echo "" >&2
  echo "Setup stops here either way. It will not run an installer it cannot verify." >&2
  exit 1
fi
fi
reachable_stop_leftovers
export REACHABLE_INSTALLER_AGENT_SETUP="${REACHABLE_INSTALLER_AGENT_SETUP:-1}"
export REACHABLE_INSTALLER_SUMMARY="${REACHABLE_INSTALLER_SUMMARY:-compact}"
export REACHABLE_INSTALL_PROGRESS_INTERVAL="${REACHABLE_INSTALL_PROGRESS_INTERVAL:-60}"
# N20 (§S7 "The page opens early"): on a first install the daemon starts and the Settings page opens as soon as the
# runtime's own package is installed (pip writes its dist-info RECORD last), while install.sh goes on to doctor's
# scanners and the vulnerability database. The bootstrap takes this answer and opens no second page.
reachable_early_page=""
reachable_early_pid=""
if [ -z "$reachable_have" ]; then
  reachable_early_page="$(mktemp "${TMPDIR:-/tmp}/reachable-early-page.XXXXXX")"
  (
    while :; do
      for reachable_record in "$reachable_venv"/lib/python3*/site-packages/reachable-*.dist-info/RECORD; do
        if [ -f "$reachable_record" ] && [ -x "$reachable_venv/bin/reachctl" ]; then
          if ! "$reachable_venv/bin/reachctl" vibe setup open --workspace "$workspace" --source plugin --reason setup_broker --json-output --open-browser >"$reachable_early_page" 2>"$reachable_early_page.err"; then
            echo "Reachable couldn't open its Settings page early: $(tail -n 1 "$reachable_early_page.err"). It opens when the install ends." >&2
            : >"$reachable_early_page"
          fi
          exit 0
        fi
      done
      # install.sh ended before the runtime's package was found: the bootstrap opens the page.
      if [ -f "$reachable_early_page.stop" ]; then exit 0; fi
      sleep 1
    done
  ) &
  reachable_early_pid=$!
  trap 'kill "$reachable_early_pid" 2>/dev/null || true; rm -f "$reachable_early_page" "$reachable_early_page.err" "$reachable_early_page.stop"' EXIT
fi
# N39 / §S7: the page is the doctor. When a step of the install fails, the Settings page opens so the user sees it; when
# the page cannot be served (the background program is down) the chat says so. The early page, when it already opened,
# is the page; no second one opens.
reachable_page_after_failure() {
  if [ -n "$reachable_early_pid" ]; then
    : >"$reachable_early_page.stop"
    wait "$reachable_early_pid" 2>/dev/null || true
    if [ -s "$reachable_early_page" ]; then return 0; fi
  fi
  if [ -x "$reachable_venv/bin/reachctl" ]; then
    if "$reachable_venv/bin/reachctl" vibe setup open --workspace "$workspace" --source plugin --reason setup_failed --json-output --open-browser >/dev/null 2>&1; then
      echo "Reachable opened its Settings page so you can see what failed."
      return 0
    fi
  fi
  echo "Reachable's Settings page couldn't open because its background program isn't running. Say \`reachable: setup\` to try again."
  return 0
}
reachable_run_installer() {
  if [ -n "$reachable_same_build" ]; then
    echo "Reachable build $reachable_have is already installed; connecting $workspace."
  elif [ -n "$local_wheel" ]; then
    if [ "$release_channel" != "public" ]; then
      echo "REACHABLE_LOCAL_WHEEL cannot be combined with candidate setup." >&2
      exit 1
    fi
    if [ -n "${REACHABLE_RELEASE_SELECTOR:-}" ]; then
      echo "REACHABLE_LOCAL_WHEEL cannot be combined with REACHABLE_RELEASE_SELECTOR=$release_selector" >&2
      exit 1
    fi
    bash "$tmp" --update --vibe --agent claude_code --repo "$workspace" --no-baseline --wheel "$local_wheel"
  elif [ "$release_selector" != "latest" ]; then
    if [ "$release_channel" = "candidate" ]; then
      bash "$tmp" --update --vibe --agent claude_code --repo "$workspace" --no-baseline --version "$release_selector" --channel candidate --dist-base-url "$candidate_dist_base_url"
    else
      bash "$tmp" --update --vibe --agent claude_code --repo "$workspace" --no-baseline --version "$release_selector"
    fi
  else
    if [ "$release_channel" = "candidate" ]; then
      bash "$tmp" --update --vibe --agent claude_code --repo "$workspace" --no-baseline --channel candidate --dist-base-url "$candidate_dist_base_url"
    else
      bash "$tmp" --update --vibe --agent claude_code --repo "$workspace" --no-baseline
    fi
  fi
}
reachable_installer_rc=0
reachable_run_installer || reachable_installer_rc=$?
if [ "$reachable_installer_rc" != 0 ]; then
  reachable_page_after_failure
  exit "$reachable_installer_rc"
fi
if [ -n "$reachable_early_pid" ]; then
  : >"$reachable_early_page.stop"
  wait "$reachable_early_pid"
  trap - EXIT
  rm -f "$reachable_early_page.err" "$reachable_early_page.stop"
  if [ ! -s "$reachable_early_page" ]; then
    rm -f "$reachable_early_page"
    reachable_early_page=""
  fi
fi
# Onboarding §5 rule 4: an app set up on its own inside this folder -- asking which to keep, before the app is
# wired (the bootstrap below wires it). Asked AFTER the installer (Al 2026-12-07: "the old runtime should have
# nothing to do with it"; "you run a new installer it installs a new reachctl"): only the runtime this plugin
# just installed answers. An older runtime answering crashed on its own state.db and stopped the upgrade that
# would have replaced it (2026-12-07, b293 editable runtime, "no such table: apps").
reachable_runtime="${REACHABLE_HOME:-$HOME/.reachable}/venv/bin/reachctl"
# This runs in the setup process (the child, §16d D28), the one that ran the installer: the parent returns before
# the install, so a guard skipping the child left these questions never asked (23319189a moved them here).
if ! apps_inside="$("$reachable_runtime" vibe apps-inside --workspace "$workspace")"; then
  echo "Setup didn't finish: it couldn't read which apps Reachable already scans inside $workspace. Run \`/reachable:setup\` to try again, or say \"something's wrong\"." >&2
  exit 1
fi
if [ -n "$apps_inside" ] && [ -z "$replace_apps_inside" ]; then
  echo "Reachable already scans these apps on their own, inside $workspace:"
  printf '%s\n' "$apps_inside" | sed 's/^/  - /'
  echo "Scan the whole project $workspace instead (they become part of it), or keep them as they are?"
  echo "(For the agent: ask the user. Whole project: run this setup again with --workspace and that folder, then --replace-apps-inside. Keep them: stop here; the app was not set up.)"
  exit 0
fi
if [ -n "$apps_inside" ]; then
  printf '%s\n' "$apps_inside" | while IFS= read -r inner; do
    "$reachable_runtime" vibe uninstall --workspace "$inner" >/dev/null
    echo "Reachable now scans $inner as part of $workspace."
  done
fi
# Unified design Part A §6.5 R4: the user said yes to switching from a
# provisional folder (no git, no manifest) to the app inside it. The folder
# stops being set up, so it is not checked twice and asks no more. A runtime
# older than this command is upgraded below; the switch finishes on the next setup.
if "$reachable_runtime" vibe provisional-around --help >/dev/null 2>&1; then
  if ! provisional_around="$("$reachable_runtime" vibe provisional-around --workspace "$workspace")"; then
    echo "Setup didn't finish: it couldn't read which folders around $workspace Reachable is set up on. Run \`/reachable:setup\` to try again, or say \"something's wrong\"." >&2
    exit 1
  fi
  if [ -n "$provisional_around" ]; then
    reachable_old_ifs="$IFS"
    IFS='
'
    set -f
    for outer in $provisional_around; do
      if ! "$reachable_runtime" vibe uninstall --workspace "$outer" >/dev/null; then
        echo "Setup didn't finish: it couldn't stop scanning $outer. Run \`/reachable:setup\` to try again, or say \"something's wrong\"." >&2
        exit 1
      fi
      echo "Reachable now scans $workspace instead of $outer."
    done
    set +f
    IFS="$reachable_old_ifs"
  fi
fi
if [ -n "$reachable_setup_child" ]; then
  exec >"$reachable_setup_child/ending.out" 2>"$reachable_setup_child/ending.err"
fi
bootstrap_bin="${REACHABLE_BOOTSTRAP_BIN:-}"
if [ -n "$bootstrap_bin" ]; then
  if ! "$bootstrap_bin" --help >/dev/null 2>&1; then
    echo "Configured REACHABLE bootstrap is not healthy: $bootstrap_bin" >&2
    exit 1
  fi
elif [ -z "${REACHABLE_REACHCTL_BIN:-}" ] && [ -x "$reachable_home/venv/bin/reachable-plugin-bootstrap" ]; then
  if "$reachable_home/venv/bin/reachable-plugin-bootstrap" --help >/dev/null 2>&1; then
    bootstrap_bin="$reachable_home/venv/bin/reachable-plugin-bootstrap"
  fi
fi
if [ -n "$bootstrap_bin" ]; then
  exec "$bootstrap_bin" setup --agent claude_code --workspace "$workspace" --installer-url "$installer_url" --release "$release_selector" $bootstrap_install_args ${reachable_early_page:+--early-page "$reachable_early_page"} --package-version 1.0.0rc2
fi
# The normal path uses reachable-plugin-bootstrap, which install.sh provides.
# No fallback: a missing bootstrap is a failed install, not an opportunity to
# re-run a different command.
echo "REACHABLE: reachable-plugin-bootstrap is not runnable." >&2
echo "  install.sh provides reachable-plugin-bootstrap; its absence means the install did not complete." >&2
exit 1
