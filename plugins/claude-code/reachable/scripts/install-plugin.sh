#!/usr/bin/env sh
set -eu
script_dir="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
package_root="$(dirname "$script_dir")"
agent="claude_code"
workspace="${REACHABLE_WORKSPACE:-${CLAUDE_PROJECT_DIR:-$(pwd)}}"
target="${REACHABLE_CLAUDE_CODE_PLUGIN_DIR:-$HOME/.claude/plugins/reachable}"
if [ -z "${REACHABLE_CLAUDE_CODE_PLUGIN_DIR:-}" ]; then
  case "$target" in
    /tmp/*|/private/tmp/*|/var/folders/*)
      echo "Refusing to install reachable plugin installer into a temporary directory: $target" >&2
      exit 1
      ;;
  esac
fi
if [ ! -f "$package_root/reachable-plugin.json" ]; then
  echo "reachable plugin installer package metadata missing: $package_root/reachable-plugin.json" >&2
  exit 1
fi
reachable_home="${REACHABLE_HOME:-$HOME/.reachable}"
if [ -d "$reachable_home/venv" ]; then
  reachable_stamp="$(cd "$(dirname "$0")/.." && pwd)/.reachable-runtime-build"
  if [ -f "$reachable_stamp" ]; then
    reachable_wanted="$(tr -d '[:space:]' < "$reachable_stamp")"
    reachable_have="$(ls -d "$reachable_home"/venv/lib/python3*/site-packages/reachable-*.dist-info 2>/dev/null | head -n 1 | sed -E 's#.*/reachable-(.*)[.]dist-info$#\1#')"
    if [ "$reachable_have" != "$reachable_wanted" ]; then
      if [ -n "$reachable_have" ]; then
        if ! command -v python3 >/dev/null 2>&1; then
          echo "reachable plugin installer needs python3 to compare the installed build ($reachable_have) with this one; nothing was installed. Install python3 and run this again." >&2
          exit 1
        fi
        reachable_runtime_newer="$(python3 -I -B -c 'import sys; sys.path.insert(0, sys.argv[1]); import prompt_command as p; print("newer" if p.is_newer_release(sys.argv[2], sys.argv[3]) else "")' "$script_dir" "$reachable_have" "$reachable_wanted")"
        if [ -z "$reachable_runtime_newer" ]; then
          if ! reachable_stale_mcp="$(python3 -I "$script_dir/uninstall_core.py" stale-mcp --agent "$agent" 2>&1)"; then
            echo "reachable plugin installer could not remove the MCP entry the installed build ($reachable_have) wrote, so nothing was installed: $(printf '%s' "$reachable_stale_mcp" | tail -n 1)" >&2
            exit 1
          fi
          if [ -n "$reachable_stale_mcp" ]; then printf '%s\n' "$reachable_stale_mcp"; fi
        fi
      fi
    fi
  fi
fi
rm -rf "$target"
mkdir -p "$(dirname "$target")"
cp -R "$package_root" "$target"
if [ ! -x "$target/scripts/setup.sh" ]; then
  if ! chmod +x "$target/scripts/"*.sh; then
    echo "reachable plugin installer could not make its scripts executable in $target/scripts; nothing will run from there. Fix the folder's permissions and run this again." >&2
    exit 1
  fi
fi
if [ -x "$target/scripts/verify-content.sh" ]; then
  sh "$target/scripts/verify-content.sh" "$target"
fi
cat <<EOF
reachable plugin installer installed for $agent.
Location: $target
Workspace: $workspace

Next step: open the agent in this workspace and run:
  reachable: setup

Then verify with:
  reachable: status
EOF
