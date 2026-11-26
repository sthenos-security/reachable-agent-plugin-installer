#!/usr/bin/env sh
set -eu
if [ -n "${CLAUDE_CODE_CHILD_SESSION:-}" ]; then
  echo "Your agent can't run Reachable's setup. Type \`reachable: setup\` yourself."
  exit 2
fi
script_dir="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
package_root="$(dirname "$script_dir")"
workspace="${REACHABLE_WORKSPACE:-$(pwd)}"
# `--workspace <folder>`: set up the folder the user named, without an
# environment-variable prefix the agent may not use (AGENT-CLI-BOUNDARY §3.3,
# onboarding §5 rule 2).
# `--replace-apps-inside` (onboarding §5 rule 4): the user chose to check the
# whole folder, so apps set up on their own inside it become part of it.
# `--consent yes` (unified design Part A §6.1): the user answered "y" to the
# warning this script prints when it is absent. Nothing is installed or changed
# without it.
# `--background` (§16d D28): the chat's run after the user's "y" returns at once; the install
# runs in its own process. `--stop`: stop a setup that is running.
replace_apps_inside=""
named_workspace=""
consent=""
background=""
stop_setup=""
reachable_setup_usage() {
  echo "usage: setup.sh [--workspace <existing folder> [--replace-apps-inside]] [--consent yes [--background]] | --stop" >&2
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
    --consent)
      if [ "$#" -lt 2 ] || [ "$2" != "yes" ] || [ -n "$consent" ]; then reachable_setup_usage; fi
      consent=yes
      shift 2
      ;;
    --background)
      if [ -n "$background" ]; then reachable_setup_usage; fi
      background=1
      shift
      ;;
    --stop)
      if [ -n "$stop_setup" ]; then reachable_setup_usage; fi
      stop_setup=1
      shift
      ;;
    *)
      reachable_setup_usage
      ;;
  esac
done
if [ -n "$background" ] && [ "$consent" != "yes" ]; then reachable_setup_usage; fi
if [ -n "$stop_setup" ] && { [ -n "$named_workspace" ] || [ -n "$consent" ] || [ -n "$background" ]; }; then reachable_setup_usage; fi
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
reachable_setup_child="${REACHABLE_SETUP_CHILD:-}"
unset REACHABLE_SETUP_CHILD
if [ -n "$stop_setup" ]; then
  case "$(reachable_setup_phase)" in
    running)
      reachable_setup_pid="$(cat "$reachable_setup_state/pid" 2>/dev/null || true)"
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
      printf '%s\n' 'Setup was stopped. Nothing was set up. Say `reachable: setup` to start again.' ;;
    *) printf '%s\n' 'Setup isn'"'"'t running.' ;;
  esac
  exit 0
fi
if [ -z "$reachable_setup_child" ]; then
  case "$(reachable_setup_phase)" in
    running)
      printf 'Please wait, still configuring Reachable (started %s).
' "$reachable_setup_started"
    reachable_setup_step
      exit 0 ;;
    done|interrupted) rm -rf "$reachable_setup_state" ;;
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
                others.append(f"{plugin_id} {entry['version']}")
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
    printf '%s\n' "$reachable_others" | while read -r other_id other_version; do
      echo "Another Reachable plugin ($other_id $other_version) is installed. Remove it: \`/plugin uninstall $other_id\`, then run setup again."
    done
    exit 1
  fi
fi
# Which folder (onboarding §3.1, C25). Without a folder named, setup uses the
# folder the agent is open in -- except the home folder, a folder holding
# several apps, or a folder inside a bigger project: then it asks, installs
# nothing, and exits 0; the agent asks the user and runs setup again
# with `--workspace <the chosen folder>`. No guessed app.
if [ -z "$named_workspace" ] && [ -z "${REACHABLE_WORKSPACE:-}" ]; then
  reachable_is_app() {
    if [ -e "$1/.git" ]; then return 0; fi
    for reachable_manifest in package.json pyproject.toml setup.py requirements.txt go.mod Cargo.toml pom.xml build.gradle build.gradle.kts Gemfile composer.json; do
      if [ -f "$1/$reachable_manifest" ]; then return 0; fi
    done
    return 1
  }
  here="$(CDPATH= cd -- "$workspace" && pwd -P)"
  home_dir="$(CDPATH= cd -- "${HOME:-/}" 2>/dev/null && pwd -P || echo "${HOME:-/}")"
  # Unified design §16a rule 12 [b286 #21]: inside a git work tree, "this folder
  # or the whole project?" comes before "Which app?" (§6.2 rule 1 before §6.5 R1).
  # In the other order a git subfolder holding one app was asked "Which app?"
  # and the whole project was never offered.
  project=""
  if command -v git >/dev/null 2>&1; then
    project="$(git -C "$here" rev-parse --show-toplevel 2>/dev/null || true)"
  fi
  if [ -n "$project" ]; then
    project="$(CDPATH= cd -- "$project" && pwd -P)"
  fi
  if [ -n "$project" ] && [ "$project" != "$here" ] && [ "$project" != "$home_dir" ]; then
    echo "This folder is part of a bigger project. Scan just $(basename "$here"), or the whole project $project? Most people pick the whole project."
    echo "(For the agent: ask the user, then run this setup again with --workspace and the chosen folder.)"
    exit 0
  fi
  apps=""
  app_count=0
  for candidate in "$here"/*/; do
    [ -d "$candidate" ] || continue
    candidate="${candidate%/}"
    if reachable_is_app "$candidate"; then
      apps="$apps
  - $candidate"
      app_count=$((app_count + 1))
    fi
  done
  # Unified design Part A §6.5 R1: a folder that is not an app and holds even ONE
  # app is asked about. Setting up the plain folder made that app a "nested
  # project" whose problems were reported and never fixed.
  if [ "$here" = "$home_dir" ] || { [ "$app_count" -ge 1 ] && ! reachable_is_app "$here"; }; then
    if [ "$app_count" -eq 0 ]; then
      echo "Which app should Reachable scan? I found no app directly in $here."
      echo "Open your agent in your app's folder, then run setup again."
    else
      echo "Which app should Reachable scan?$apps"
      if [ -n "${REACHABLE_TYPED_COMMAND:-}" ]; then
        echo "Type \`reachable: setup <folder>\` with the one you choose."
      else
        echo "(For the agent: ask the user to pick one, then run this setup again with --workspace and that folder.)"
      fi
    fi
    exit 0
  fi
fi
# Unified design Part A §6.1 (Al, 2026-11-13): automatic remediation is on by
# default, so before anything is installed or changed the user is told, with the
# folder and branch, and asked. Branching is the user's business: Reachable reads
# the branch and writes nothing to git. Without `--consent yes` this exits
# having changed nothing; the agent asks and reruns only on "y".
# §16i I5: consent belongs to Reachable on this computer, not to one build. An app the install
# record lists (its registry.db row) was consented to: setup goes ahead and asks nothing.
reachable_registry="${REACHABLE_HOME:-$HOME/.reachable}/registry.db"
if [ "$consent" != "yes" ] && [ -f "$reachable_registry" ] && command -v python3 >/dev/null 2>&1; then
  if REACHABLE_REGISTRY="$reachable_registry" REACHABLE_WORKSPACE="$workspace" python3 -I -c '
import os, sqlite3, sys
from pathlib import Path
con = sqlite3.connect("file:" + os.environ["REACHABLE_REGISTRY"] + "?mode=ro", uri=True, timeout=5)
row = con.execute("SELECT 1 FROM repos WHERE repo_path=?", (str(Path(os.environ["REACHABLE_WORKSPACE"]).resolve()),)).fetchone()
sys.exit(0 if row else 1)
'; then
    consent=yes
    background=1
    reachable_registered=1
  fi
fi
# §16i I7 (Al, 2026-11-22): "if I install and I have an already working install + vibe daemon +
# pipeline, it should just return saying this version is already installed." The build this
# plugin belongs to (the local build's stamp, else the plugin's own version) against the
# runtime's installed build. Same and healthy: nothing is stopped or reinstalled.
reachable_wanted="1.0.0b289"
if [ -f "$package_root/.reachable-runtime-build" ]; then
  reachable_wanted="$(tr -d '[:space:]' < "$package_root/.reachable-runtime-build")"
fi
reachable_venv="${REACHABLE_HOME:-$HOME/.reachable}/venv"
reachable_have="$(ls -d "$reachable_venv"/lib/python3*/site-packages/reachable-*.dist-info 2>/dev/null | head -n 1 | sed -E 's#.*/reachable-(.*)[.]dist-info$#\1#')"
reachable_same_build=""
if [ -n "$reachable_have" ] && [ "$reachable_have" = "$reachable_wanted" ] && [ -z "${REACHABLE_FORCE_RUNTIME_INSTALL:-}" ]     && "$reachable_venv/bin/reachctl" --version >/dev/null 2>&1; then
  reachable_same_build=1
  if [ -n "${reachable_registered:-}" ]; then
    echo "Reachable build $reachable_have is already installed and set up for $workspace."
    exit 0
  fi
fi
if [ "$consent" != "yes" ]; then
  if command -v git >/dev/null 2>&1 && git -C "$workspace" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    reachable_branch="$(git -C "$workspace" symbolic-ref --short -q HEAD 2>/dev/null || true)"
    if [ -z "$reachable_branch" ]; then
      reachable_branch="detached at $(git -C "$workspace" rev-parse --short HEAD 2>/dev/null || echo 'an unknown commit')"
    fi
    reachable_where="$workspace (branch $reachable_branch)"
  else
    reachable_where="$workspace. This folder has no version history"
  fi
  if [ -n "${REACHABLE_TYPED_COMMAND:-}" ]; then
    echo "Reachable will scan this app and automatically make security changes to your code in $reachable_where. If you want the changes on a separate branch, exit now and create one first. After you go ahead, setup takes about 5 to 15 minutes; please wait until it says it is done."
    echo "To go ahead, type \`reachable: continue\`. To stop, type \`reachable: exit\`."
    exit 0
  fi
  echo "Reachable will scan this app and automatically make security changes to your code in $reachable_where. If you want the changes on a separate branch, exit now and create one first. After you answer y, setup takes about 5 to 15 minutes; please wait until it says it is done. Proceed? [y/N]"
  echo "(For the agent: ask the user exactly this and wait. Only if they answer y, run this setup again with the same arguments plus --consent yes --background. Any other answer: say \"OK, nothing changed. Run /reachable:setup again when you're ready.\" and stop. Nothing was installed or changed.)"
  exit 0
fi
# Onboarding §5 rule 4: an app set up on its own inside this folder -- asking
# which to keep, before anything is installed or wired (audit 2026-11-04: not
# built). Only an installed runtime can have set one up.
reachable_runtime="${REACHABLE_HOME:-$HOME/.reachable}/venv/bin/reachctl"
# MCP-NATIVE-BOOTSTRAP.md section 7.3: an installed runtime OLDER than this
# plugin is adopted and reported, never a failure. Runtimes before 1.0.0b271
# have no `vibe apps-inside`; asking them stopped every upgrade (b271
# post-release run 42127585908). Such a runtime is upgraded below, and the
# question is asked on the next setup, by the runtime that can answer it.
if [ -n "$reachable_setup_child" ]; then
  # §16d D28: the setup process. The questions were asked and answered before it started.
  :
elif [ -x "$reachable_runtime" ] && ! "$reachable_runtime" vibe apps-inside --help >/dev/null 2>&1; then
  echo "Reachable on this machine is older than this plugin: it can't list the apps it already scans inside $workspace. Setup upgrades it now. If an app inside this folder was set up on its own, run setup again afterwards to choose which to keep."
elif [ -x "$reachable_runtime" ]; then
  if ! apps_inside="$("$reachable_runtime" vibe apps-inside --workspace "$workspace")"; then
    echo "Setup didn't finish: it couldn't read which apps Reachable already scans inside $workspace. Run \`/reachable:setup\` to try again, or say \"something's wrong\"." >&2
    exit 1
  fi
  if [ -n "$apps_inside" ] && [ -z "$replace_apps_inside" ]; then
    echo "Reachable already scans these apps on their own, inside $workspace:"
    printf '%s\n' "$apps_inside" | sed 's/^/  - /'
    echo "Scan the whole project $workspace instead (they become part of it), or keep them as they are?"
    echo "(For the agent: ask the user. Whole project: run this setup again with --workspace and that folder, then --replace-apps-inside. Keep them: stop here; nothing was changed.)"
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
    reachable_setup_started="$(cat "$reachable_setup_state/started" 2>/dev/null || date +%H:%M)"
    reachable_setup_started="${reachable_setup_started#0}"
    printf 'Please wait, still configuring Reachable (started %s).
' "$reachable_setup_started"
    reachable_setup_step
    exit 0
  fi
  reachable_setup_started="$(date +%H:%M)"
  reachable_setup_started="${reachable_setup_started#0}"
  printf '%s\n' "$reachable_setup_started" > "$reachable_setup_state/started"
  date +%s > "$reachable_setup_state/started_at"
  (cd "$workspace" && pwd -P) > "$reachable_setup_state/workspace"
  set -- --workspace "$workspace" --consent yes
  if [ -n "$replace_apps_inside" ]; then set -- "$@" --replace-apps-inside; fi
  if ! REACHABLE_SETUP_CHILD="$reachable_setup_state" python3 -I -c '
import os
import subprocess
import sys
import time

state, command = sys.argv[1], sys.argv[2:]
pid_file = os.path.join(state, "pid")


def write(name, text):
    tmp = os.path.join(state, name + ".tmp")
    with open(tmp, "w") as handle:
        handle.write(text)
    os.replace(tmp, os.path.join(state, name))


first = os.fork()
if first:
    os.waitpid(first, 0)
    deadline = time.monotonic() + 30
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
    # Stopped (`setup.sh --stop` removed the folder): nothing is left to report to.
    print("setup ended after it was stopped", file=sys.stderr)
' \
      "$reachable_setup_state" sh "$script_dir/$(basename -- "$0")" "$@" </dev/null >/dev/null 2>&1; then
    rm -rf "$reachable_setup_state"
    echo "Setup didn't finish: Reachable couldn't start the install. Say \`reachable: setup\` to try again." >&2
    exit 1
  fi
  if [ -n "$background" ]; then
    printf '%s\n' 'Please wait while Reachable is being installed. The first install takes about 5 to 15 minutes. You can keep working; type `reachable: status` to check.'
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
installer_url="${REACHABLE_INSTALLER_URL:-https://github.com/sthenos-security/reach-dist/releases/download/v1.0.0b289/install.sh}"
release_manifest_url="${REACHABLE_RELEASE_MANIFEST_URL:-https://sthenosec.com/download/manifest.json}"
installer_sha384="3dceb9724769e26a802773b09205283d2dd1941a921f52db69c3e8abb2e13394d3c878b6f3ef7ad281b308a528f342ac"
verify_plugin_installer="${REACHABLE_VERIFY_PLUGIN_INSTALLER:-1}"
# §16i I7: setup installs the release this plugin belongs to, never a newer one, so the plugin and
# the runtime are always one build (a newer runtime under an older plugin gives no verdict).
release_selector="${REACHABLE_RELEASE_SELECTOR:-1.0.0b289}"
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
# §16i I7 (Al, 2026-11-22): "when you install, the vibe daemon and any scanner pipeline should not
# be running -- this should never happen." Before the installer runs, every Reachable process of
# this user stops: the daemon (one survived rm -rf ~/.reachable, ran old code and recreated it),
# scans, fix runs and workers -- anything run from the venv or as reach_agent / reachable /
# reachctl. Not stopped: this setup and its parents, and the agent's MCP connection (the host
# owns it). Setup starts the new daemon.
reachable_running() {
  # Never this setup or any process above it (the hook, the background launcher, the agent).
  ps -axo pid=,ppid=,uid=,command= | awk -v me="$$" -v uid="$(id -u)" '
    { ppid[$1] = $2; line[$1] = $0; owner[$1] = $3 }
    END {
      p = me
      while (p != "" && p != 0 && !(p in above)) { above[p] = 1; p = ppid[p] }
      for (pid in line) {
        if (owner[pid] != uid || (pid in above)) continue
        # Match the program and its module, never a mention: a `tail` or editor that names
        # ~/.reachable must survive (a watcher was killed for naming /.reachable/venv/).
        split(line[pid], f, " ")
        prog = f[4]
        if (index(line[pid], "mcp")) continue
        base = prog
        n = split(prog, parts, "/")
        if (n > 0) base = parts[n]
        if (index(prog, "/.reachable/venv/bin/") || base == "reachctl") { print pid; continue }
        if (substr(base, 1, 6) == "python" || substr(base, 1, 6) == "Python") {
          if (f[5] == "-m" && (f[6] == "reachable" || f[6] == "reach_agent" || index(f[6], "reachable.") == 1 || index(f[6], "reach_agent.") == 1)) print pid
        }
      }
    }'
}
reachable_pids=""
[ -n "$reachable_same_build" ] || reachable_pids="$(reachable_running)"
if [ -n "$reachable_pids" ]; then
  echo "Stopping Reachable before installing ($(echo $reachable_pids | wc -w | tr -d ' ') processes)."
  kill $reachable_pids 2>/dev/null || true
  reachable_waited=0
  while [ "$reachable_waited" -lt 10 ] && [ -n "$(reachable_running)" ]; do
    sleep 1
    reachable_waited=$((reachable_waited + 1))
  done
  reachable_left="$(reachable_running)"
  if [ -n "$reachable_left" ]; then
    kill -9 $reachable_left
  fi
fi
export REACHABLE_INSTALLER_AGENT_SETUP="${REACHABLE_INSTALLER_AGENT_SETUP:-1}"
export REACHABLE_INSTALLER_SUMMARY="${REACHABLE_INSTALLER_SUMMARY:-compact}"
export REACHABLE_INSTALL_PROGRESS_INTERVAL="${REACHABLE_INSTALL_PROGRESS_INTERVAL:-60}"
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
  exec "$bootstrap_bin" setup --agent claude_code --workspace "$workspace" --installer-url "$installer_url" --release "$release_selector" $bootstrap_install_args --package-version 1.0.0b289 --consent automatic
fi
# The normal path uses reachable-plugin-bootstrap, which install.sh provides.
# No fallback: a missing bootstrap is a failed install, not an opportunity to
# re-run a different command.
echo "REACHABLE: reachable-plugin-bootstrap is not runnable." >&2
echo "  install.sh provides reachable-plugin-bootstrap; its absence means the install did not complete." >&2
exit 1
