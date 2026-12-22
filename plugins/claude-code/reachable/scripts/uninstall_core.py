# Copyright © 2026 Sthenos Security. All rights reserved.
"""The uninstall steps that need no REACHABLE runtime (design "Two Uninstalls" U3, U9).

ONE implementation of each of these steps, used two ways:

- `reach_agent.full_uninstall` calls them for `reachctl vibe uninstall --full`
  (the runtime path), passing the runtime's own lock and atomic-write helpers.
- The plugin package ships this file as `scripts/uninstall_core.py`, next to
  `scripts/uninstall-layout.json`, which `full_uninstall.uninstall_layout()`
  generates from the same tables the runtime uses (`reach_agent.host_table`,
  `fast_path.install`, `reachable.core.settings`). The packaged `uninstall.sh`
  runs this file with `python3 -I` when the runtime is missing or broken, so a
  half-installed machine can still be cleaned (U9).

Standard library only, no `reach_agent` or `reachable` import (a machine with
no runtime has neither), and Python 3.9 syntax (macOS's own python3). What is
ours is decided by evidence, never by name: a marker file in a package
directory, `_reach_gate1_managed` on a hook entry, our managed-block markers,
our plugin ids in the host's own listing. Every step raises
`FullUninstallError` naming what is left. Every step takes `act`: with
`act=False` it changes nothing and returns what it WOULD remove.
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import enum
import errno
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, ContextManager, Dict, Iterator, List, Optional, Tuple

#: Files only a REACHABLE package or overlay directory carries.
#: `reachable-plugin.json`: package metadata `install-plugin.sh` requires.
#: `.reachable-plugin-installer.json`: marker the plugin installer writes.
#: `.gate1-overlay-files`: Gate 1 overlay record (`fast_path/install.py`).
PACKAGE_MARKERS: Tuple[str, ...] = (
    "reachable-plugin.json",
    ".reachable-plugin-installer.json",
    ".gate1-overlay-files",
)
#: The key Gate 1 puts on every hook entry it writes into a user's hook file.
GATE1_MANAGED_KEY = "_reach_gate1_managed"
#: Claude Code plugin ids REACHABLE publishes (catalog and local build).
CLAUDE_PLUGIN_IDS = frozenset({"reachable@sthenos-security", "reachable@reachable-local"})
#: What reach-dist `install.sh` `configure_shell_path` appends to a shell
#: startup file: a blank line, this marker, this PATH line.
INSTALLER_PATH_MARKER = "# Added by REACHABLE installer"
INSTALLER_PATH_LINE = 'export PATH="$HOME/.reachable/bin:$PATH"'
#: Earlier installers put the whole venv on PATH (python3 and pip then resolved to Reachable's interpreter);
#: a machine installed by one still has this line, and an uninstall removes it too.
LEGACY_INSTALLER_PATH_LINE = 'export PATH="$HOME/.reachable/venv/bin:$PATH"'
#: Every file `_shell_rc_path` in install.sh may pick.
SHELL_STARTUP_FILES: Tuple[str, ...] = (".zshrc", ".bashrc", ".bash_profile", ".profile")

#: Read a user's file under its lock, call `change(text)`, and when it returns new text back the file up and
#: write that text (mode kept); None leaves the file unwritten.
EditText = Callable[[Path, Callable[[str], Optional[str]]], None]
#: `lock(path)`: hold the file's lock while it is read and rewritten.
Lock = Callable[[Path], ContextManager[None]]
#: `write_bytes(path, data)`: replace a user's file atomically, keeping its mode.
WriteBytes = Callable[[Path, bytes], None]
Step = Callable[[bool], List[str]]


class FullUninstallError(RuntimeError):
    """A U3 step could not complete. The message names the step and what is left."""

    def __init__(self, step: str, detail: str) -> None:
        super().__init__(f"{step}: {detail}")
        self.step = step


class ManagedBlockConflict(ValueError):
    """Our managed block cannot be removed safely; the reason names `managed_block_conflict`."""


def is_reachable_package_dir(path: Path) -> bool:
    return path.is_dir() and any((path / marker).is_file() for marker in PACKAGE_MARKERS)


#: What `claude mcp get <name>` prints for a server that is not registered (any exit status).
NO_MCP_SERVER = "No MCP server named"


def run_host_cli(step: str, argv: List[str], *, timeout: float, cwd: Path) -> str:
    """Run a host CLI in `cwd`, never in the caller's folder: the uninstall deletes folders in the Reachable home, and a
    chat's shell may stand in one (rc9 tester 2026-12-18: `claude plugin marketplace list --json` from a deleted
    ~/.reachable/transient/vibe/<app>/ai-rules exited 1, "The current directory no longer exists")."""
    result = subprocess.run(argv, capture_output=True, text=True, cwd=cwd, timeout=timeout)
    if result.returncode != 0:
        raise FullUninstallError(
            step,
            f"`{' '.join(argv)}` exited {result.returncode}: {(result.stderr or result.stdout).strip()}",
        )
    return result.stdout


# ------------------------------------------------------------ U3.3 host plugins


def claude_cli(home: Path) -> Optional[str]:
    """The `claude` CLI, or None when there is no marked Claude plugin evidence.

    A partial install may have a marketplace checkout but no installed-plugins
    registry. That checkout still needs the host CLI to unregister it.
    """
    registry = home / ".claude" / "plugins" / "installed_plugins.json"
    marketplaces = home / ".claude" / "plugins" / "marketplaces"
    marked_marketplace = False
    if marketplaces.is_dir():
        for marketplace in marketplaces.iterdir():
            plugins = marketplace / "plugins"
            if not plugins.is_dir():
                continue
            if any(holds_only_our_packages(child) for child in plugins.iterdir() if child.is_dir()):
                marked_marketplace = True
                break
    marked_registry = False
    found_id = "reachable@reachable-local"  # B7 M-e: the remedy names the id the registry holds, when it holds one
    if registry.is_file():
        try:
            document = json.loads(registry.read_text(encoding="utf-8"))
            plugins = document.get("plugins", {})
            for plugin_id, installs in plugins.items():
                if plugin_id in CLAUDE_PLUGIN_IDS or any(
                    is_reachable_package_dir(Path(entry.get("installPath", "")))
                    for entry in installs
                    if isinstance(entry, dict)
                ):
                    marked_registry, found_id = True, plugin_id
                    break
        except (OSError, ValueError, AttributeError, TypeError) as exc:
            raise FullUninstallError("claude code plugin", f"cannot inspect {registry}: {exc}") from exc
    if not marked_registry and not marked_marketplace:
        return None
    claude = shutil.which("claude")
    if claude is None:
        raise FullUninstallError(
            "claude code plugin",
            f"{registry if marked_registry else marketplaces} has REACHABLE plugin evidence but "
            "the `claude` CLI is not on PATH, so the "
            "REACHABLE plugin cannot be unregistered; run "
            f"`claude plugin uninstall {found_id}` from a shell that has it",
        )
    return claude


def _claude_registry_names_ours(registry: Path) -> bool:
    """B7 M1: `installed_plugins.json` names our plugin id or a marked package dir. A record that cannot be read
    counts as ours (the agent stays present: the safe side)."""
    try:
        plugins = json.loads(registry.read_text(encoding="utf-8")).get("plugins", {})
        return any(plugin_id in CLAUDE_PLUGIN_IDS
                   or any(is_reachable_package_dir(Path(entry.get("installPath", "")))
                          for entry in installs if isinstance(entry, dict))
                   for plugin_id, installs in plugins.items())
    except (OSError, ValueError, AttributeError, TypeError) as exc:
        print(f"Reachable could not read {registry} ({type(exc).__name__}: {exc}); it counts Claude Code's plugin "
              "as installed.", file=sys.stderr)
        return True


_CODEX_PLUGIN_TABLE = re.compile(r'^\s*\[plugins\."reachable@[^"]*"\]', re.MULTILINE)


def _codex_config_names_ours(config: Path) -> bool:
    """B7 M1: `~/.codex/config.toml` holds the `[plugins."reachable@<marketplace>"]` table Codex writes on enable. A
    file that cannot be read counts as ours (the agent stays present)."""
    try:
        return bool(_CODEX_PLUGIN_TABLE.search(config.read_text(encoding="utf-8")))
    except (OSError, UnicodeDecodeError) as exc:
        print(f"Reachable could not read {config} ({type(exc).__name__}: {exc}); it counts Codex's plugin as "
              "installed.", file=sys.stderr)
        return True


def _claude_settings_enable_ours(settings: Path) -> bool:
    """B7 C10: a settings scope holding `"reachable@<marketplace>": true` under `enabledPlugins` loads our plugin with no
    install (local-path marketplace; a git one after `/reload-plugins`). A file that cannot be read counts as ours."""
    try:
        enabled = json.loads(settings.read_text(encoding="utf-8")).get("enabledPlugins") or {}
        return any(enabled.get(plugin_id) is True for plugin_id in enabled if str(plugin_id).startswith("reachable@"))
    except (OSError, ValueError, AttributeError, TypeError) as exc:
        print(f"Reachable could not read {settings} ({type(exc).__name__}: {exc}); it counts Claude Code's plugin "
              "as installed.", file=sys.stderr)
        return True


#: B7 C10: the Claude Code settings scopes both readers visit (this module and the hook launcher's sh copy): (where,
#: file name); "user" is `~/.claude` (`$CLAUDE_CONFIG_DIR` in the launcher), "project" a set-up app's `.claude` (the
#: launcher's own project folder).
CLAUDE_SETTINGS_SCOPES: Tuple[Tuple[str, str], ...] = (
    ("user", "settings.json"), ("user", "settings.local.json"),
    ("project", "settings.json"), ("project", "settings.local.json"),
)
#: The launcher's sh copy of `_claude_settings_enable_ours` (ERE over the file with newlines made spaces): our id set
#: `true` inside the `enabledPlugins` object.
CLAUDE_ENABLED_SHELL = r'"enabledPlugins"[[:space:]]*:[[:space:]]*\{[^}]*"reachable@[^"]*"[[:space:]]*:[[:space:]]*true'


def claude_settings_files(home: Path, workspaces: Tuple[Path, ...] = ()) -> List[Path]:
    """Every Claude Code settings scope Reachable can see from files (`CLAUDE_SETTINGS_SCOPES`): the user's, and each
    set-up app's project and local files."""
    user = home / ".claude"
    return [(user if where == "user" else Path(w) / ".claude") / name
            for where, name in CLAUDE_SETTINGS_SCOPES for w in ((None,) if where == "user" else workspaces)]


def host_registers_our_plugin(agent: str, home: Path, workspaces: Tuple[Path, ...] = ()) -> bool:
    """B7 M1: whether the host's own plugin record FILE names our plugin, read from the file, never the host's CLI.
    Only Claude Code and Codex keep such a record; every other agent's plugin is its marked package dir.

    B7 C10 (M1 tightened): a marketplace clone or catalog entry with no installed plugin runs nothing, so it does not
    count. Claude Code: `installed_plugins.json`, or our plugin set `true` under `enabledPlugins` in any scope."""
    if agent == "claude_code":
        registry = home / ".claude" / "plugins" / "installed_plugins.json"
        if registry.exists() and _claude_registry_names_ours(registry):
            return True
        return any(_claude_settings_enable_ours(path) for path in claude_settings_files(home, workspaces)
                   if path.exists())
    if agent == "codex":
        config = home / ".codex" / "config.toml"
        if config.exists() and _codex_config_names_ours(config):
            return True
        return bool(codex_marketplaces_with_ours(home))
    return False


def holds_only_our_packages(entry: Path) -> bool:
    """An entry under `<marketplace>/plugins/` is ours in either layout.

    Directory-source marketplaces put the package there (`plugins/<pkg>`); the
    published GitHub marketplace nests it one level deeper
    (`plugins/claude-code/reachable`) -- the same two depths as
    `host_table` HOST_LOADED globs. Missing the nested layout left our own
    marketplace registered with its packages deleted (b260, G20/G21).
    """
    if is_reachable_package_dir(entry):
        return True
    nested = [child for child in entry.iterdir() if child.is_dir()]
    return bool(nested) and all(is_reachable_package_dir(child) for child in nested)


def marketplace_clone_dirs(agent: str, home: Path) -> Tuple[Path, ...]:
    """B7 C10: our marketplace registration's own files, a machine piece (kept until the plugin-owned last copy, removed
    then with the registration): Claude Code's marketplace checkouts under ~/.claude/plugins/marketplaces/ that hold
    only our packages, and the package Codex's personal catalog (~/.agents/plugins/marketplace.json) points at. They run
    nothing, so they never make the agent present."""
    if agent == "claude_code":
        root = home / ".claude" / "plugins" / "marketplaces"
        found = []
        for marketplace in sorted(root.iterdir()) if root.is_dir() else ():
            plugins = marketplace / "plugins"
            children = [child for child in plugins.iterdir() if child.is_dir()] if plugins.is_dir() else []
            if children and all(holds_only_our_packages(child) for child in children):
                found.append(marketplace)
        return tuple(found)
    if agent == "codex":
        package = home / ".agents" / "plugins" / "plugins" / "reachable"
        return (package,) if is_reachable_package_dir(package) else ()
    return ()


#: B7 C10: our marketplace registration kept (not the last copy, or a terminal-owned last copy), named under details.
CLAUDE_MARKETPLACE_KEPT = ("claude code marketplace {name} -- kept: it is where Reachable's plugin installs from and "
                           "runs nothing; remove it with `claude plugin marketplace remove {name}`")
CODEX_CATALOG_KEPT = ("codex marketplace entry in {path} -- kept: it is where Reachable's plugin installs from and runs "
                      "nothing; remove it by deleting the `reachable` entry from {path} and the folder {package}")


def our_claude_marketplaces(*, home: Path, timeout: float) -> List[Tuple[str, Path]]:
    """(name, install location) of every Claude Code marketplace holding only our plugins.

    Ours only when every plugin it holds is ours: removing a marketplace that
    also carries someone else's plugin would uninstall theirs. The host-plugin
    step removes these; the package-dir preview skips package dirs under them,
    because they are gone by the time that step runs.
    """
    claude = claude_cli(home)
    if claude is None:
        return []
    ours: List[Tuple[str, Path]] = []
    listing = json.loads(
        run_host_cli("claude code plugin", [claude, "plugin", "marketplace", "list", "--json"], timeout=timeout,
                     cwd=home)
    )
    for marketplace in listing:
        location = Path(marketplace["installLocation"])
        plugins_dir = location / "plugins"
        children = [child for child in plugins_dir.iterdir() if child.is_dir()] if plugins_dir.is_dir() else []
        if children and all(holds_only_our_packages(child) for child in children):
            ours.append((marketplace["name"], location))
    return ours


def remove_claude_code_plugins(*, home: Path, act: bool, timeout: float, keep_marketplaces: bool = False) -> List[str]:
    """U3 step 3 for Claude Code. `keep_marketplaces` (B7 C10): our marketplace registration is a machine piece; an
    uninstall that keeps the machine keeps it and names it with its removal command."""
    step = "claude code plugin"
    claude = claude_cli(home)
    if claude is None:
        return []
    removed: List[str] = []
    # Before the uninstall: a directory-source marketplace lives outside
    # ~/.claude, so once installed_plugins.json drops us nothing names it.
    marketplaces = our_claude_marketplaces(home=home, timeout=timeout)
    plugins = json.loads(run_host_cli(step, [claude, "plugin", "list", "--json"], timeout=timeout, cwd=home))
    for plugin in plugins:
        if plugin["id"] not in CLAUDE_PLUGIN_IDS:
            if "installPath" not in plugin and str(plugin["id"]).rpartition("@")[2] == "builtin":
                # Claude Code's own plugins (`<name>@builtin`) ship inside the host and have no
                # installPath: they are not our package, so they are not removed.
                continue
            if "installPath" not in plugin:
                raise FullUninstallError(
                    step,
                    f"{plugin['id']} has no installPath in `claude plugin list --json`, so whether it is "
                    "ours cannot be read",
                )
            if not is_reachable_package_dir(Path(plugin["installPath"])):
                continue
        scope = plugin["scope"]
        cwd = home
        if scope in ("project", "local"):
            if "projectPath" not in plugin:
                raise FullUninstallError(
                    step,
                    f"{plugin['id']} is installed at {scope} scope with no projectPath in `claude plugin list --json`",
                )
            cwd = Path(plugin["projectPath"])
            why = ("no longer exists" if not cwd.is_dir() else
                   "can't be entered (no permission)" if not os.access(cwd, os.X_OK) else None)
            if why:
                # Claude Code reads a project's plugins from that folder: with no folder to ask it in, asking again
                # can never succeed. Named, and the uninstall goes on.
                removed.append(PROJECT_PLUGIN_KEPT.format(plugin=plugin["id"], scope=scope, path=cwd, why=why))
                continue
        elif scope != "user":
            raise FullUninstallError(step, f"{plugin['id']} has unknown scope {scope!r}")
        if act:
            run_host_cli(step, [claude, "plugin", "uninstall", plugin["id"], "--scope", scope], cwd=cwd, timeout=timeout)
        removed.append(f"claude code plugin {plugin['id']} ({scope})")

    for name, _location in marketplaces:
        if keep_marketplaces:
            removed.append(CLAUDE_MARKETPLACE_KEPT.format(name=name))
            continue
        if act:
            run_host_cli(step, [claude, "plugin", "marketplace", "remove", name], timeout=timeout, cwd=home)
        removed.append(f"claude code marketplace {name}")
    return removed


def remove_claude_code_marketplaces(*, home: Path, act: bool, timeout: float) -> List[str]:
    """B7 C10: the machine piece alone (plugin-owned last copy): our Claude Code marketplaces, through the host CLI.
    Evidence with no `claude` on PATH stops here (U4), as for plugins."""
    claude = claude_cli(home)
    if claude is None:
        return []
    removed: List[str] = []
    for name, _location in our_claude_marketplaces(home=home, timeout=timeout):
        if act:
            run_host_cli("claude code marketplace", [claude, "plugin", "marketplace", "remove", name],
                         timeout=timeout, cwd=home)
        removed.append(f"claude code marketplace {name}")
    return removed


#: A project- or local-scope registration whose project folder no longer exists or can't be entered (reviews of
#: 9ec1609ab D2 and 750d88da2).
PROJECT_PLUGIN_KEPT = ("claude code plugin {plugin} ({scope}) -- kept: it is registered for {path}, which {why}, so "
                       "Claude Code cannot be asked to remove it there. Once that folder can be opened, run "
                       "`claude plugin uninstall {plugin} --scope {scope}` in it.")


#: The Codex marketplaces our plugin is installed from: the curl installer's
#: personal catalog, and the public GitHub catalog (`codex plugin marketplace add`).
CODEX_MARKETPLACES = ("personal", "sthenos-security")


def codex_marketplaces_with_ours(home: Path) -> List[str]:
    """Our marketplaces whose Codex cache holds our package.

    Measured on codex-cli 0.169: `codex plugin add reachable@sthenos-security`
    writes ~/.codex/plugins/cache/sthenos-security/reachable/<version>/.
    """
    return [
        marketplace
        for marketplace in CODEX_MARKETPLACES
        if any(
            is_reachable_package_dir(version_dir)
            for version_dir in sorted((home / ".codex" / "plugins" / "cache" / marketplace / "reachable").glob("*"))
        )
    ]


def remove_codex_plugins(*, home: Path, act: bool, timeout: float, edit_text: EditText,
                         keep_catalog: bool = False) -> List[str]:
    """U3 step 3 for Codex. `keep_catalog` (B7 C10): our personal-catalog entry is a machine piece; an uninstall that
    keeps the machine keeps it and names it."""
    step = "codex plugin"
    # The `personal` marketplace file is written by the plugin installer and
    # may list other people's plugins too: only entries pointing at ours count.
    marketplace_json = home / ".agents" / "plugins" / "marketplace.json"
    ours_listed = False
    removed: List[str] = []
    if marketplace_json.is_file():
        try:
            document = json.loads(marketplace_json.read_text(encoding="utf-8"))
            ours_listed = any(our_codex_catalog_entry(entry, home) for entry in document["plugins"])
        except (ValueError, KeyError, TypeError) as exc:
            removed.append(JSON_KEPT_NOT_PARSED.format(path=marketplace_json, reason=f"{type(exc).__name__}: {exc}"))

    # 2026-11-19 (Al, Claude Code only): `reachable: uninstall` stopped on
    # `codex plugin list --json` timing out at 60 s. A full listing fetches
    # Codex's remote catalog (69 s measured, codex-cli 0.169) on a machine
    # where Reachable was never registered with Codex. The CLI is asked only
    # when Codex holds a trace of our plugin, and only about our marketplaces
    # (`-m`, under 1 s measured).
    codex = shutil.which("codex")
    # Only a marketplace holding a trace of ours is asked about, so a missing
    # marketplace never stops the uninstall (audit of 184d55d63).
    to_ask = codex_marketplaces_with_ours(home)
    if ours_listed and "personal" not in to_ask:
        to_ask.insert(0, "personal")
    if codex is not None and to_ask:
        for marketplace in to_ask:
            try:
                listing = json.loads(run_host_cli(
                    step, [codex, "plugin", "list", "--json", "-m", marketplace], timeout=timeout, cwd=home
                ))
            except FullUninstallError as exc:
                # Older Codex CLIs can be present without supporting plugin
                # commands. Our installer writes a local personal catalog; its
                # marked entries are removed below and its marked package by the
                # package-dir step. Unrelated CLI errors still stop.
                unsupported = (
                    "unexpected argument 'list'" in str(exc)
                    or "unrecognized subcommand 'plugin'" in str(exc)
                    or "unexpected argument '-m'" in str(exc)
                )
                if not unsupported:
                    raise
                listing = {"installed": []}
            for plugin in listing["installed"]:
                if is_reachable_package_dir(Path(plugin["source"]["path"])):
                    if act:
                        run_host_cli(step, [codex, "plugin", "remove", plugin["pluginId"]], timeout=timeout,
                                     cwd=home)
                    removed.append(f"codex plugin {plugin['pluginId']}")
    if ours_listed and keep_catalog:
        removed.append(CODEX_CATALOG_KEPT.format(path=marketplace_json,
                                                 package=home / ".agents" / "plugins" / "plugins" / "reachable"))
    elif ours_listed:
        if act:
            # Re-read under the file's lock and cut only our entries out of its own text: the file lists other
            # people's plugins, and every other byte stays as it was (backup first, mode kept).
            def drop_ours(text: str) -> Optional[str]:
                current = json.loads(text)
                top, _end = json_layout(text)
                plugins = _member(top, "plugins")
                drop = [our_codex_catalog_entry(entry, home) for entry in current["plugins"]]
                if plugins is None or not any(drop):
                    return None
                updated = splice_out(text, _drop_ranges(plugins[1]["items"], drop))
                expected = {**current, "plugins": [e for e in current["plugins"] if not our_codex_catalog_entry(e, home)]}
                if json.loads(updated) != expected:
                    raise ValueError(f"{marketplace_json}: cutting our entries out of the text failed")
                return updated

            edit_text(marketplace_json, drop_ours)
        removed.append(f"codex marketplace entry in {marketplace_json}")
    removed.extend(remove_codex_host_plugin_tables(home=home, act=act, edit_text=edit_text))
    return removed


def our_codex_catalog_entry(entry: Any, home: Path) -> bool:
    """Match our marked package, or our installer's exact stale catalog path."""
    if not isinstance(entry, dict):
        return False
    source = entry.get("source")
    if not isinstance(source, dict) or not isinstance(source.get("path"), str):
        return False
    path = (home / source["path"]).resolve()
    if is_reachable_package_dir(path):
        return True
    return entry.get("name") == "reachable" and path == (home / ".agents/plugins/plugins/reachable").resolve()


# -------------------------------------------------------- U3.5 package directories


#: First-line marker of the one-line plugin file the opencode package's installer writes beside the package
#: (`plugin_packages.OPENCODE_SHIM`; opencode loads single files from its plugins folder).
PLUGIN_SHIM_MARKER = "reachable-plugin-shim"


def is_plugin_shim(path: Path) -> bool:
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        return PLUGIN_SHIM_MARKER in handle.readline()


def remove_package_dirs(
    *,
    home: Path,
    parents: Tuple[Path, ...],
    link_roots: Tuple[Path, ...],
    act: bool,
    removed_by_host_cli: Tuple[Path, ...],
) -> List[str]:
    """Delete every marked package/overlay dir that is a child of `parents`, and links into them.

    `parents` may hold `*` segments (`marketplaces/*/plugins`), expanded here.
    `removed_by_host_cli`: marketplace locations the host-plugin step removes
    first; the preview does not list package dirs under them. When acting they
    no longer exist, so the caller passes `()`.
    """
    removed_dirs: List[Path] = []
    emptied: List[Path] = []
    for parent in parents:
        # The fixed part of the pattern (`.claude/plugins/cache` of `cache/*/*`):
        # folders below it that held only our package go with it (J4 left an empty
        # `cache/sthenos-security`, agent end-to-end run 44406868226).
        rel = parent.relative_to(home)
        fixed = home.joinpath(*[part for part in rel.parts[: next(
            (i for i, part in enumerate(rel.parts) if "*" in part), len(rel.parts))]])
        for directory in sorted(home.glob(str(rel))):
            if not directory.is_dir():
                continue
            if any(directory == root or root in directory.parents for root in removed_by_host_cli):
                continue
            gone = set()
            for child in sorted(directory.iterdir()):
                if child.is_file() and not child.is_symlink() and is_plugin_shim(child):
                    if act:
                        child.unlink()
                    removed_dirs.append(child)
                    gone.add(child)
                    continue
                if not child.is_symlink() and is_reachable_package_dir(child):
                    if act:
                        shutil.rmtree(child)
                    removed_dirs.append(child)
                    gone.add(child)
            # The same answer for a preview and a run: a folder goes when all it
            # held was going (the preview lists exactly what the run removes).
            folder = directory
            while gone and folder != fixed and fixed in folder.parents and folder.is_dir() and all(
                entry in gone for entry in folder.iterdir()
            ):
                if act:
                    folder.rmdir()
                emptied.append(folder)
                gone = {folder}
                folder = folder.parent
    removed = [f"package dir {path}" for path in removed_dirs]
    removed.extend(f"empty folder {path}" for path in emptied)
    # Skill links `install-plugin.sh` makes into a package dir (devin).
    for root in link_roots:
        if not root.is_dir():
            continue
        for link in sorted(root.iterdir()):
            if not link.is_symlink():
                continue
            target = Path(os.readlink(link))
            if not target.is_absolute():
                target = link.parent / target
            if any(target == path or path in target.parents for path in removed_dirs):
                if act:
                    link.unlink()
                removed.append(f"skill link {link}")
    return removed


def is_shipped_copy(skill_dir: Path, digests: frozenset) -> bool:
    """True when `skill_dir` is exactly one `SKILL.md` that an earlier pack shipped."""
    if skill_dir.is_symlink() or not skill_dir.is_dir():
        return False
    entries = sorted(p.relative_to(skill_dir).as_posix() for p in skill_dir.rglob("*"))
    if entries != ["SKILL.md"]:
        return False
    skill_md = skill_dir / "SKILL.md"
    if skill_md.is_symlink() or not skill_md.is_file():
        return False
    return hashlib.sha256(skill_md.read_bytes()).hexdigest() in digests


#: Tree digest (`skill_tree_digest`) of every Gate 1 skill folder a released build's setup copied into a
#: copy-installed skill root (`fast_path.install.GATE1_SKILLS_ROOT_BY_AGENT`), computed from the release tags'
#: `reach_agent/fast_path/pack/<skill>/`. The copies carry no marker: an exact tree match is the only evidence a
#: folder is ours, so the package installer's link step replaces it on upgrade and refuses anything else.
#: The current pack's digest is added when the installer script is generated (`plugin_packages`).
SHIPPED_GATE1_SKILL_TREES: Dict[str, frozenset] = {
    "reachable-best-practice": frozenset({
        "387ae7033a215424c0da8bb62fe5464f2102bd26ae1f97795c4791ab678ee275",  # b190-b199
        "083d9d16ab8f0ddb687e1a877faf25d23d3e71b3c6699e1da4224c3c02d1706a",  # b200-b209
        "d108e8b4a75eb08a0cbc7d13d99d6f7d7ca288b1956e8036578140beb7f0fc59",  # b210-b235
        "03a66138d90c5b8760bde35275e74718d79199e2d0d8b83857a8e54228bcb98e",  # b236-b271
        "f0b1b3cb55854638e60ddbdbd8536bfdfacb56c0e63e3c59cadfa98810a96acf",  # b272-b283
        "05891d29b5106f22d48f8e5beda0dc5cc146c2c4ccbf105fe985634cfc8e7f70",  # b284-b285
        "d7e6c52923d3bb4ad76fb5859f70ce02ada3fb2600ee32f5f503059b45a5875f",  # b286-b290
        "84f2297f306f3233bd315c1bd0e0c72f28ea4b4ec68e1bfd01e50cb5736d30d3",  # b291-b293
    }),
    "reachable-cli-boundary": frozenset({
        "ded95708a77268094b4960a68485703e8089f67ec58d13e8e99469f4ab7e8e47",  # b266-b267
        "01ba9ffc70802776c40ce59fe62a73362d1779eefe19ecb44a7efe9bbfce0fb5",  # b268-b275
        "64bc9f686d2a9c3e64f1933d7b87e981c4db0edfc210bb5b2c1552ab271892f3",  # b276-b282
        "795c22088f2ec0d1ea3faf3c720d02751b497feac7b0b57dda9fc36d7b6ad6f2",  # b283
        "16699fe7c2369fd2d549e75ea8455e14e0b65d2f30fa1f00cd9e15cbb2601756",  # b284
        "132a5a4161737f1bb63930c1a5f4167ccf0193ac21676fd173ddff525f981f71",  # b285
        "5fd45b4b5dba814e00f515fc1dd1320e3ecfffeb5b1ef9732dfadd0775f96775",  # b286-b290
        "84c5429761d8511cb4f5e45e4290d41bbac3477ec05f47101ea2ea0c128851f2",  # b291-b293
    }),
}


def skill_tree_digest(skill_dir: Path) -> str:
    """sha256 over `<sha256 of file>  ./<relpath>` lines, one per regular file, sorted by path bytes.

    The same value `sha256sum` / `shasum -a 256` give for the installer's `tree_digest` shell function."""
    lines = []
    for rel in sorted(("./" + p.relative_to(skill_dir).as_posix() for p in skill_dir.rglob("*") if p.is_file()),
                      key=lambda r: r.encode("utf-8")):
        lines.append(f"{hashlib.sha256((skill_dir / rel[2:]).read_bytes()).hexdigest()}  {rel}\n")
    return hashlib.sha256("".join(lines).encode("utf-8")).hexdigest()


def withdrawn_skills_in(
    skills_root: Path, withdrawn: Dict[str, frozenset], *, act: bool
) -> Tuple[List[Path], List[Path]]:
    """(removed, left): our exact copies of withdrawn skills go; anything else is left and reported."""
    removed: List[Path] = []
    left: List[Path] = []
    for name, digests in withdrawn.items():
        skill_dir = skills_root / name
        if not (skill_dir.exists() or skill_dir.is_symlink()):
            continue
        if is_shipped_copy(skill_dir, digests):
            if act:
                shutil.rmtree(skill_dir)
            removed.append(skill_dir)
        else:
            left.append(skill_dir)
    return removed, left


SKILL_KEPT_NOT_PROVEN = ("{path} -- kept: its contents match no Reachable release, so it is not proven to be "
                         "Reachable's. Delete it yourself if it is.")


def is_shipped_tree(skill_dir: Path, digests: frozenset) -> bool:
    """True when `skill_dir` is a real folder, no link anywhere in it, whose tree digest a release shipped."""
    if skill_dir.is_symlink() or not skill_dir.is_dir():
        return False
    if any(p.is_symlink() for p in skill_dir.rglob("*")):
        return False
    return skill_tree_digest(skill_dir) in digests


def remove_ledgered_skills(
    *, roots: List[str], names: Tuple[str, ...], withdrawn: Dict[str, frozenset],
    shipped: Dict[str, frozenset], kept: List[str], act: bool,
    only_roots: Optional[Tuple[Path, ...]] = None,
) -> List[str]:
    """Gate 1 skills copied into hosts with no package format, from the roots the record holds.

    A copy carries no marker: a folder goes only when its tree digest matches a released pack (`shipped`,
    the same proof as the withdrawn skills). A folder of that name with other contents is the user's: it
    stays and its path is appended to `kept`.

    `only_roots`: one agent's skill roots (§16d D27); None is every root."""
    removed: List[str] = []
    for root in roots:
        if only_roots is not None and Path(root) not in only_roots:
            continue
        for name in names:
            skill_dir = Path(root) / name
            if not (skill_dir.exists() or skill_dir.is_symlink()):
                continue
            if is_shipped_tree(skill_dir, shipped[name]):
                if act:
                    shutil.rmtree(skill_dir)
                removed.append(f"skill {skill_dir}")
            else:
                kept.append(str(skill_dir))
        gone, left = withdrawn_skills_in(Path(root), withdrawn, act=act)
        removed.extend(f"skill {skill_dir}" for skill_dir in gone)
        kept.extend(str(skill_dir) for skill_dir in left)
    return removed


# ------------------------------------------------------------ U3.6 user-level tells


#: Scripts our package ships that a hook entry runs (design U12, I3).
SHIPPED_HOOK_SCRIPTS: Tuple[str, ...] = ("hooks/inject-directive.sh", "bin/reachable-hook")


def legacy_hook_scripts(home: Path, package_dirs: Tuple[str, ...]) -> frozenset:
    """Every absolute script path an older build put in a user hook file: a
    shipped script under a package folder only our installer writes (I3)."""
    return frozenset(str(home / d / s) for d in package_dirs for s in SHIPPED_HOOK_SCRIPTS)


def _hook_command_script(command: Any) -> Optional[str]:
    """The program a hook command runs: its first word, or the quoted string it
    starts with (ours are written with `shlex.quote`/`shlex.join`)."""
    if not isinstance(command, str) or not command.strip():
        return None
    text = command.strip()
    if text[0] in "\"'":
        end = text.find(text[0], 1)
        return text[1:end] if end > 0 else None
    return text.split()[0]


def is_legacy_hook_group(group: Any, legacy_scripts: frozenset) -> bool:
    """An unmarked hook group whose every hook runs one of our shipped scripts (I3)."""
    if not isinstance(group, dict) or group.get(GATE1_MANAGED_KEY):
        return False
    inner = group.get("hooks")
    if not isinstance(inner, list) or not inner:
        return False
    return all(isinstance(h, dict) and _hook_command_script(h.get("command")) in legacy_scripts for h in inner)


def _is_our_hook_group(entry: Any, legacy_scripts: frozenset) -> bool:
    """A hook group we wrote: marked `_reach_gate1_managed`, or an unmarked one an older build wrote (I3).

    Plain if-statements on purpose: the wheel compiles this module with Cython, and the inline
    `isinstance(e, dict) and bool(...) or is_legacy_hook_group(...)` this replaces appended the C int 1
    as an object pointer there, a segfault in every Copilot and Devin uninstall (installer matrix 49067593852)."""
    if isinstance(entry, dict) and entry.get(GATE1_MANAGED_KEY):
        return True
    return is_legacy_hook_group(entry, legacy_scripts)


def strip_managed_hook_entries(hooks: Dict[str, Any], *, legacy_scripts: frozenset) -> Tuple[int, int]:
    """Drop our hook groups from every event: `_reach_gate1_managed` ones, and
    unmarked ones an older build wrote (I3). Returns (marked, legacy) counts."""
    marked = legacy = 0
    for event in list(hooks):
        entries = hooks[event]
        if not isinstance(entries, list):
            continue
        kept = []
        for entry in entries:
            if isinstance(entry, dict) and entry.get(GATE1_MANAGED_KEY):
                marked += 1
            elif is_legacy_hook_group(entry, legacy_scripts):
                legacy += 1
            else:
                kept.append(entry)
        if kept:
            hooks[event] = kept
        else:
            del hooks[event]
    return marked, legacy


def backup_copy(path: Path) -> Path:
    """`<path>.reachable-backup-<UTC stamp>` beside `path`, same mode (U10 "Backup")."""
    from datetime import datetime, timezone

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = path.with_name(f"{path.name}{BACKUP_INFIX}{stamp}")
    count = 1
    while target.exists():
        count += 1
        target = path.with_name(f"{path.name}{BACKUP_INFIX}{stamp}-{count}")
    shutil.copy2(path, target)
    return target


#: The journal's event name for the read grant in Claude Code's user settings (J18 b): the
#: `hook_entries` row (path, READ_GRANT_EVENT, folder) records the exact value setup added.
READ_GRANT_EVENT = "permissions.additionalDirectories"


def read_grants_by_path(entries: List[Tuple[str, str, str]]) -> Dict[str, Tuple[str, ...]]:
    """The journalled read-grant values per settings file, from `InstallRecord.hook_entries()`."""
    grants: Dict[str, List[str]] = {}
    for path, event, value in entries:
        if event == READ_GRANT_EVENT:
            grants.setdefault(path, []).append(value)
    return {path: tuple(values) for path, values in grants.items()}


def remove_read_grants(document: Dict[str, Any], values: Any, *, path: Path) -> int:
    """Remove exactly `values` from `permissions.additionalDirectories`; drop the list, then
    `permissions`, only when that removal emptied them. Returns how many were removed."""
    permissions = document.get("permissions")
    if permissions is None:
        return 0
    if not isinstance(permissions, dict):
        raise ValueError(f"{path}: 'permissions' is not a JSON object")
    directories = permissions.get("additionalDirectories")
    if directories is None:
        return 0
    if not isinstance(directories, list):
        raise ValueError(f"{path}: 'permissions.additionalDirectories' is not a JSON array")
    kept = [item for item in directories if item not in values]
    removed = len(directories) - len(kept)
    if not removed:
        return 0
    if kept:
        permissions["additionalDirectories"] = kept
    else:
        del permissions["additionalDirectories"]
        if not permissions:
            del document["permissions"]
    return removed


_JSON_WHITESPACE = " \t\n\r"


def _json_skip(text: str, i: int) -> int:
    while i < len(text) and text[i] in _JSON_WHITESPACE:
        i += 1
    return i


def json_layout(text: str, i: int = 0) -> Tuple[Dict[str, Any], int]:
    """Where every member of every object and array in the JSON `text` sits, as character spans.

    A node is `{"kind", "start", "end", "items"}`; the items of an object are `(key, start, end, node)`
    (the span runs from the key to the end of the value), of an array `(None, start, end, node)`.
    The text must already parse (`json.loads`); this only locates what the parser has accepted."""
    i = _json_skip(text, i)
    start = i
    if text[i] in "{[":
        kind = "object" if text[i] == "{" else "array"
        close = "}" if kind == "object" else "]"
        items: List[Tuple[Optional[str], int, int, Dict[str, Any]]] = []
        i = _json_skip(text, i + 1)
        while text[i] != close:
            member_start = i
            key = None
            if kind == "object":
                key, i = json.JSONDecoder().raw_decode(text, i)
                i = _json_skip(text, i)
                if text[i] != ":":
                    raise ValueError(f"expected ':' at {i}")
                i = _json_skip(text, i + 1)
            node, i = json_layout(text, i)
            items.append((key, member_start, node["end"], node))
            i = _json_skip(text, i)
            if text[i] == ",":
                i = _json_skip(text, i + 1)
            elif text[i] != close:
                raise ValueError(f"expected ',' or {close!r} at {i}")
        return {"kind": kind, "start": start, "end": i + 1, "items": items}, i + 1
    _value, end = json.JSONDecoder().raw_decode(text, i)
    return {"kind": "scalar", "start": start, "end": end, "items": []}, end


def _drop_ranges(items: List[Tuple[Optional[str], int, int, Dict[str, Any]]], drop: List[bool]) -> List[Tuple[int, int]]:
    """Character ranges that remove the dropped members and their separators, nothing else.

    A dropped member goes with the text up to the next kept member; a trailing run goes with the text after
    the last kept member before it. Every kept member and the whitespace around it stays byte for byte."""
    kept_idx = [n for n, flag in enumerate(drop) if not flag]
    ranges: List[Tuple[int, int]] = []
    for n, flag in enumerate(drop):
        if not flag:
            continue
        after = next((k for k in kept_idx if k > n), None)
        if after is not None:
            ranges.append((items[n][1], items[after][1]))
        else:
            before = max((k for k in kept_idx if k < n), default=None)
            # With nothing kept at all, the run starts at the first member, so the commas between dropped members go
            # too (B7 Hole 1: `hooks` and the read grant both dropped from settings.json left `{ , }`).
            ranges.append((items[before][2] if before is not None else items[0][1], items[n][2]))
    return ranges


def _member(node: Dict[str, Any], key: str) -> Optional[Tuple[int, Dict[str, Any]]]:
    """(index, value node) of the last member `key` of an object node: the one `json.loads` keeps."""
    found = None
    for n, (k, _s, _e, child) in enumerate(node["items"]):
        if k == key:
            found = (n, child)
    return found


def json_hook_removals(
    text: str, document: Dict[str, Any], *, legacy_scripts: frozenset, grants: Any, path: Path,
) -> List[Tuple[int, int]]:
    """Character ranges of `text` that hold only our hook groups and journalled read grants.

    The same entries `strip_managed_hook_entries` and `remove_read_grants` drop, and the containers that
    removal empties, located in the original text."""
    top, _end = json_layout(text)
    drop_top = [False] * len(top["items"])
    ranges: List[Tuple[int, int]] = []

    hooks_at = _member(top, "hooks")
    if hooks_at is not None and isinstance(document.get("hooks"), dict):
        hooks_node = hooks_at[1]
        drop_events = [False] * len(hooks_node["items"])
        for n, (event, _s, _e, array) in enumerate(hooks_node["items"]):
            entries = document["hooks"].get(event)
            if array["kind"] != "array" or not isinstance(entries, list) or _member(hooks_node, event)[0] != n:
                continue
            drop = [_is_our_hook_group(entry, legacy_scripts) for entry in entries]
            if not any(drop):
                continue
            if all(drop):
                drop_events[n] = True
            else:
                ranges.extend(_drop_ranges(array["items"], drop))
        if all(drop_events) and drop_events:
            drop_top[hooks_at[0]] = True
        else:
            ranges.extend(_drop_ranges(hooks_node["items"], drop_events))

    permissions_at = _member(top, "permissions")
    permissions = document.get("permissions")
    if permissions_at is not None and permissions is not None and grants:
        if not isinstance(permissions, dict):
            raise ValueError(f"{path}: 'permissions' is not a JSON object")
        directories = permissions.get("additionalDirectories")
        if directories is not None and not isinstance(directories, list):
            raise ValueError(f"{path}: 'permissions.additionalDirectories' is not a JSON array")
        if directories:
            drop = [item in grants for item in directories]
            if any(drop):
                perm_node = permissions_at[1]
                dirs_at = _member(perm_node, "additionalDirectories")
                if all(drop):
                    drop_perm = [False] * len(perm_node["items"])
                    drop_perm[dirs_at[0]] = True
                    if all(drop_perm):
                        drop_top[permissions_at[0]] = True
                    else:
                        ranges.extend(_drop_ranges(perm_node["items"], drop_perm))
                else:
                    ranges.extend(_drop_ranges(dirs_at[1]["items"], drop))

    if any(drop_top):
        ranges.extend(_drop_ranges(top["items"], drop_top))
    return ranges


def splice_out(text: str, ranges: List[Tuple[int, int]]) -> str:
    """`text` without the character ranges (merged where they overlap)."""
    merged: List[List[int]] = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    for start, end in reversed(merged):
        text = text[:start] + text[end:]
    return text


def host_path(home: Path, rel: str, *, env: Dict[str, str], host_homes: Dict[str, str]) -> Path:
    """`home/rel`, or under the host's own folder variable when it is set (FIX-CAMPAIGN v2.34 (4)): `.grok/...` under
    `$GROK_HOME`, `.copilot/...` under `$COPILOT_HOME`, as the install writes them."""
    first, _, rest = rel.partition("/")
    base = (env.get(host_homes.get(first, ""), "") or "").strip()
    if base:
        return Path(os.path.expanduser(base)) / rest
    return home / rel


def remove_marked_skill_dirs(*, roots: Tuple[Tuple[Path, str], ...], act: bool) -> List[str]:
    """FIX-CAMPAIGN v2.34 (4): every folder directly in `root` that holds the `marker` file (one Reachable wrote in
    another host's skill folder: Grok's). A symlink, or a folder without the marker, is the user's and stays."""
    removed: List[str] = []
    for root, marker in roots:
        if not root.is_dir() or root.is_symlink():
            continue
        for folder in sorted(root.iterdir()):
            if folder.is_symlink() or not folder.is_dir() or not (folder / marker).is_file():
                continue
            if act:
                shutil.rmtree(folder)
            removed.append(f"skill folder {folder}")
    return removed


def _nothing_left(document: Dict[str, Any]) -> bool:
    """A hook file that is ours alone holds nothing of the user's: no hook, no key but `version` (Copilot's)."""
    return not document.get("hooks") and set(document) <= {"hooks", "version"}


def remove_hook_tells(
    *, files: Tuple[Path, ...], legacy_scripts: frozenset, act: bool, lock: Lock, write_bytes: WriteBytes,
    read_grants: Dict[str, Tuple[str, ...]], own_files: Tuple[Path, ...] = (),
) -> List[str]:
    """Our hook groups in each user hook file (marked, and I3 older unmarked ones),
    and the read grant setup journalled for that file (J18 b, by exact value);
    the rest is the user's. A file in `own_files` (ours alone: Grok's and Copilot's `hooks/reachable.json`,
    FIX-CAMPAIGN v2.34 (4)) that had our entries and keeps nothing else is deleted, after its backup.

    The user's file is never re-serialised: our entries are cut out of its own text and every other byte is
    written back as it was, after a backup beside it. A file with nothing of ours is not written. A file
    that is not JSON of the expected shape is kept untouched and named in the result."""
    removed: List[str] = []
    for path in files:
        if not path.is_file():
            continue
        with lock(path):
            text = path.read_bytes().decode("utf-8")
            if not text.strip():
                continue
            try:
                document = json.loads(text)
                if not isinstance(document, dict):
                    raise ValueError(f"{path}: not a JSON object")
                expected = copy.deepcopy(document)
                hooks = expected.get("hooks")
                marked = legacy = 0
                if isinstance(hooks, dict):
                    marked, legacy = strip_managed_hook_entries(hooks, legacy_scripts=legacy_scripts)
                    if not hooks:
                        del expected["hooks"]
                grants = read_grants.get(str(path.resolve()), ())
                granted = remove_read_grants(expected, grants, path=path)
                if not (marked or legacy or granted):
                    continue
                ranges = json_hook_removals(text, document, legacy_scripts=legacy_scripts, grants=grants, path=path)
                updated = splice_out(text, ranges)
                if json.loads(updated) != expected:
                    raise ValueError(f"{path}: cutting our entries out of the text did not give the expected document")
            except ValueError as exc:  # JSONDecodeError is a ValueError
                removed.append(JSON_KEPT_NOT_PARSED.format(path=path, reason=str(exc).splitlines()[0]))
                continue
            whole = path in own_files and marked and _nothing_left(expected)
            if act:
                backup_copy(path)
                if whole:
                    path.unlink()
                else:
                    write_bytes(path, updated.encode("utf-8"))
            if whole:
                removed.append(f"Reachable's hook file {path}")
            elif marked:
                removed.append(f"Reachable's safety hooks in {path}")
            if legacy:
                removed.append(f"{legacy} Reachable hook entries from an older version in {path}")
            if granted:
                removed.append(f"Reachable's read access to its rules folder in {path}")
    return removed


JSON_KEPT_NOT_PARSED = ("{path} -- kept unchanged: Reachable could not safely cut its entries out of it ({reason}). "
                        "If it holds Reachable entries, remove them by hand.")


def block_digest(block_text: str) -> str:
    """The digest recorded for a managed block when it was written."""
    return hashlib.sha256(block_text.encode("utf-8")).hexdigest()


def removable_block(
    existing: str, *, path: Path, begin: str, end: str, last_sha256: Optional[str]
) -> Optional[Tuple[int, int]]:
    """(begin index, end index) of our block in `existing`, or None when absent.

    Raises ManagedBlockConflict for duplicate or unbalanced markers, or a
    block edited after we wrote it (`last_sha256`: the digest recorded then).
    """
    if existing.count(begin) > 1 or existing.count(end) > 1:
        raise ManagedBlockConflict(
            f"managed_block_conflict: {path} has duplicate reachable markers; "
            "refusing to guess which block to remove"
        )
    begin_i = existing.find(begin)
    end_i = existing.find(end)
    if begin_i == -1 and end_i == -1:
        return None
    if (begin_i == -1) != (end_i == -1):
        raise ManagedBlockConflict(
            f"managed_block_conflict: {path} has an unbalanced reachable block; "
            "remove it by hand"
        )
    old_block = existing[begin_i : end_i + len(end)]
    if last_sha256 is not None and block_digest(old_block + "\n") != last_sha256:
        raise ManagedBlockConflict(
            f"managed_block_conflict: {path}'s reachable block was edited after "
            "we wrote it; refusing to delete those edits -- remove it by hand"
        )
    return begin_i, end_i


def without_block(existing: str, begin_i: int, end_i: int, end: str) -> str:
    """`existing` with our block (and the newline after it) cut out."""
    after = existing[end_i + len(end) :]
    if after.startswith("\n"):
        after = after[1:]
    return existing[:begin_i] + after


# ------------------------------------------------------------- marked spans (U10)

#: Begin/end markers of the spans setup writes into a file that is not ours
#: (design "Two Uninstalls" U10). The begin marker is the anchor the record keeps.
MCP_BEGIN = "# BEGIN REACHABLE MCP -- managed by REACHABLE, removed by reachable uninstall"
MCP_END = "# END REACHABLE MCP"
RULES_BEGIN = "<!-- BEGIN REACHABLE RULES -- managed by REACHABLE, removed by reachable uninstall -->"
RULES_END = "<!-- END REACHABLE RULES -->"
#: The record's key in `managed-blocks.json` (beside the Gate 1 `blocks`).
FILES_KEY = "files"
#: The record's key for the folders setup created for those files.
FOLDERS_KEY = "folders"
#: The record's key for MCP registrations made through a host CLI.
REGISTRATIONS_KEY = "registrations"
#: What a marked file is written in; "json" is re-parsed after a cut (U10).
SPAN_SYNTAXES: Tuple[str, ...] = ("json", "toml", "yaml", "text")
#: The record's `owner` of a file's MCP entry (`mcp_config` writes every host's MCP span under it, JSON YAML or TOML).
MCP_SPAN_OWNER = "mcp"
#: `<file>.reachable-backup-<UTC stamp>`: the copy taken before a change.
BACKUP_INFIX = ".reachable-backup-"


def span_digest(text: str) -> str:
    """sha256 of a span (or of what surrounds the spans), as the record keeps it."""
    return hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()


def read_text_exact(path: Path) -> str:
    """The file's text with every byte kept (`newline=""`: no CRLF translation)."""
    with open(path, encoding="utf-8", errors="surrogateescape", newline="") as handle:
        return handle.read()


def text_bytes(text: str) -> bytes:
    return text.encode("utf-8", "surrogateescape")


# ------------------------------------------------------------ the install record (U12)

#: `~/.reachable/install.db` (design §16e, U12): every change setup makes
#: outside REACHABLE_HOME. Standard library only, read with no runtime (U9).
INSTALL_DB_NAME = "install.db"
INSTALL_DB_SCHEMA_VERSION = 1
#: What a `changes` journal row is about. A new kind is a schema change.
CHANGE_KINDS: Tuple[str, ...] = (
    "span", "owned_file", "json_entry", "created_dir", "registration", "skill_copy", "managed_block",
)
_INSTALL_DB_DDL: Tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS install (
        schema_version INTEGER NOT NULL,
        created_utc TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS changes (
        id INTEGER PRIMARY KEY,
        kind TEXT NOT NULL,
        path TEXT NOT NULL,
        anchor TEXT NOT NULL,
        writer TEXT NOT NULL,
        version TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('pending', 'done')),
        written_utc TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS marked_files (
        path TEXT PRIMARY KEY,
        owner TEXT NOT NULL,
        syntax TEXT NOT NULL,
        restore_mode INTEGER,
        created INTEGER NOT NULL,
        owned INTEGER NOT NULL,
        rest_sha256 TEXT,
        written_utc TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS marked_spans (
        path TEXT NOT NULL REFERENCES marked_files(path) ON DELETE CASCADE,
        position INTEGER NOT NULL,
        anchor TEXT NOT NULL,
        anchor_offset INTEGER NOT NULL,
        length INTEGER NOT NULL,
        sha256 TEXT NOT NULL,
        PRIMARY KEY (path, position))""",
    """CREATE TABLE IF NOT EXISTS created_dirs (
        path TEXT PRIMARY KEY,
        position INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS registrations (
        cli TEXT NOT NULL,
        name TEXT NOT NULL,
        scope TEXT NOT NULL,
        PRIMARY KEY (cli, name, scope))""",
    """CREATE TABLE IF NOT EXISTS managed_blocks (
        path TEXT PRIMARY KEY,
        sha256 TEXT NOT NULL,
        written_utc TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS skill_roots (
        root TEXT PRIMARY KEY,
        host TEXT NOT NULL,
        pack_version TEXT NOT NULL,
        pack_manifest_sha256 TEXT,
        installed_utc TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS skill_files (
        root TEXT NOT NULL REFERENCES skill_roots(root) ON DELETE CASCADE,
        relpath TEXT NOT NULL,
        sha256 TEXT NOT NULL,
        PRIMARY KEY (root, relpath))""",
    """CREATE TABLE IF NOT EXISTS hook_entries (
        path TEXT NOT NULL,
        event TEXT NOT NULL,
        command TEXT NOT NULL,
        PRIMARY KEY (path, event, command))""",
)


def _utc_now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()


class InstallRecord:
    """`install.db`. One short connection per call, so a daemon thread and a
    setup process each see the other's commits. `timeout` is SQLite's busy
    wait: the global config's `sqlite_connect_seconds`, passed in."""

    def __init__(self, path: Path, *, timeout: float) -> None:
        self.path = Path(path)
        self.timeout = float(timeout)

    @contextlib.contextmanager
    def _connect(self, *, write: bool) -> Iterator[Any]:
        import sqlite3

        # Readers return "nothing recorded" for a record not created yet; a
        # read that reaches here without the file is a bug in this class.
        if not write and not self.path.is_file():
            raise FileNotFoundError(f"{self.path}: no install record")
        if write and not self.path.exists():
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # Created 0600 before SQLite opens it: it names every file setup touched.
            # O_CREAT without O_EXCL: two setups creating it at once both succeed.
            os.close(os.open(str(self.path), os.O_CREAT | os.O_WRONLY, 0o600))
        con = sqlite3.connect(str(self.path), timeout=self.timeout, isolation_level=None)
        try:
            con.execute("PRAGMA foreign_keys = ON")
            con.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            if write:
                for statement in _INSTALL_DB_DDL:
                    con.execute(statement)
                if con.execute("SELECT COUNT(*) FROM install").fetchone()[0] == 0:
                    con.execute("INSERT INTO install (schema_version, created_utc) VALUES (?, ?)",
                                (INSTALL_DB_SCHEMA_VERSION, _utc_now()))
            row = con.execute("SELECT schema_version FROM install").fetchone()
            if row is None or row[0] != INSTALL_DB_SCHEMA_VERSION:
                raise ValueError(f"{self.path}: install record schema {row} is not {INSTALL_DB_SCHEMA_VERSION}")
            yield con
            con.execute("COMMIT")
        except BaseException:
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise
        finally:
            con.close()

    # -- the journal: pending before a change, done after it -----------------

    def begin(self, *, kind: str, path: str, anchor: str, writer: str, version: str) -> int:
        if kind not in CHANGE_KINDS:
            raise ValueError(f"unknown install-record kind {kind!r}; expected one of {CHANGE_KINDS}")
        with self._connect(write=True) as con:
            cursor = con.execute(
                "INSERT INTO changes (kind, path, anchor, writer, version, state, written_utc)"
                " VALUES (?, ?, ?, ?, ?, 'pending', ?)",
                (kind, path, anchor, writer, version, _utc_now()),
            )
            return int(cursor.lastrowid)

    def done(self, change_id: int) -> None:
        """Mark a change made; it replaces the older done row for the same (kind, path, anchor)."""
        with self._connect(write=True) as con:
            row = con.execute("SELECT kind, path, anchor FROM changes WHERE id = ?", (change_id,)).fetchone()
            if row is None:
                raise KeyError(f"{self.path}: no change {change_id}")
            con.execute("DELETE FROM changes WHERE kind = ? AND path = ? AND anchor = ? AND id != ?",
                        (row[0], row[1], row[2], change_id))
            con.execute("UPDATE changes SET state = 'done' WHERE id = ?", (change_id,))

    def close_changes(self, *, path: str) -> None:
        """Forget every journal row for `path`: its change was undone, or checked and settled."""
        with self._connect(write=True) as con:
            con.execute("DELETE FROM changes WHERE path = ?", (path,))

    def changes(self, *, state: Optional[str] = None) -> List[Dict[str, Any]]:
        if not self.path.is_file():
            return []
        keys = ("id", "kind", "path", "anchor", "writer", "version", "state", "written_utc")
        query = f"SELECT {', '.join(keys)} FROM changes"
        with self._connect(write=False) as con:
            if state is None:
                rows = con.execute(query + " ORDER BY id").fetchall()
            else:
                rows = con.execute(query + " WHERE state = ? ORDER BY id", (state,)).fetchall()
        return [dict(zip(keys, row)) for row in rows]

    # -- marked spans and owned files (U10) ----------------------------------

    def files(self) -> Dict[str, Any]:
        """Every marked or owned file record, in the shape `cut_spans` reads."""
        if not self.path.is_file():
            return {}
        with self._connect(write=False) as con:
            heads = con.execute(
                "SELECT path, owner, syntax, restore_mode, created, owned, rest_sha256, written_utc FROM marked_files"
            ).fetchall()
            spans = con.execute(
                "SELECT path, anchor, anchor_offset, length, sha256 FROM marked_spans ORDER BY path, position"
            ).fetchall()
        by_path: Dict[str, List[Dict[str, Any]]] = {}
        for path, anchor, offset, length, sha in spans:
            by_path.setdefault(path, []).append({"anchor": anchor, "offset": offset, "length": length, "sha256": sha})
        return {
            path: {"owner": owner, "syntax": syntax, "restore_mode": restore_mode, "created": bool(created),
                   "owned": bool(owned), "rest_sha256": rest, "spans": by_path.get(path, []), "written_at": written}
            for path, owner, syntax, restore_mode, created, owned, rest, written in heads
        }

    def save_file(self, path: str, record: Optional[Dict[str, Any]]) -> None:
        with self._connect(write=True) as con:
            _save_file(con, path, record)

    # -- folders setup created ----------------------------------------------

    def folders(self) -> List[str]:
        if not self.path.is_file():
            return []
        with self._connect(write=False) as con:
            return [row[0] for row in con.execute("SELECT path FROM created_dirs ORDER BY position")]

    def add_folders(self, folders: List[str]) -> None:
        with self._connect(write=True) as con:
            _add_folders(con, folders)

    def forget_folders(self, folders: List[str]) -> None:
        with self._connect(write=True) as con:
            con.executemany("DELETE FROM created_dirs WHERE path = ?", [(f,) for f in folders])

    # -- host-CLI registrations ---------------------------------------------

    def registrations(self) -> List[Dict[str, str]]:
        if not self.path.is_file():
            return []
        with self._connect(write=False) as con:
            rows = con.execute("SELECT cli, name, scope FROM registrations ORDER BY cli, name, scope").fetchall()
        return [{"cli": cli, "name": name, "scope": scope} for cli, name, scope in rows]

    def add_registration(self, *, cli: str, name: str, scope: str) -> None:
        with self._connect(write=True) as con:
            con.execute("INSERT OR IGNORE INTO registrations (cli, name, scope) VALUES (?, ?, ?)", (cli, name, scope))

    def forget_registration(self, *, cli: str, name: str) -> None:
        with self._connect(write=True) as con:
            con.execute("DELETE FROM registrations WHERE cli = ? AND name = ?", (cli, name))

    # -- Gate 1 managed blocks (`~/.codex/AGENTS.md`) -------------------------

    def block_digest(self, path: str) -> Optional[str]:
        if not self.path.is_file():
            return None
        with self._connect(write=False) as con:
            row = con.execute("SELECT sha256 FROM managed_blocks WHERE path = ?", (path,)).fetchone()
        return None if row is None else str(row[0])

    def save_block(self, path: str, sha256: str) -> None:
        with self._connect(write=True) as con:
            con.execute("INSERT OR REPLACE INTO managed_blocks (path, sha256, written_utc) VALUES (?, ?, ?)",
                        (path, sha256, _utc_now()))

    # -- copied Gate 1 skills --------------------------------------------------

    def skill_roots(self) -> Dict[str, Dict[str, Any]]:
        if not self.path.is_file():
            return {}
        with self._connect(write=False) as con:
            roots = con.execute(
                "SELECT root, host, pack_version, pack_manifest_sha256, installed_utc FROM skill_roots"
            ).fetchall()
            files = con.execute("SELECT root, relpath, sha256 FROM skill_files").fetchall()
        digests: Dict[str, Dict[str, str]] = {}
        for root, rel, sha in files:
            digests.setdefault(root, {})[rel] = sha
        return {
            root: {"host": host, "pack_version": version, "pack_manifest_sha256": manifest,
                   "installed_at": installed, "files": digests.get(root, {})}
            for root, host, version, manifest, installed in roots
        }

    def save_skill_root(self, root: str, entry: Dict[str, Any]) -> None:
        with self._connect(write=True) as con:
            _save_skill_root(con, root, entry)

    # -- Gate 1 hook entries in user hook files ------------------------------

    def hook_entries(self) -> List[Tuple[str, str, str]]:
        if not self.path.is_file():
            return []
        with self._connect(write=False) as con:
            rows = con.execute("SELECT path, event, command FROM hook_entries ORDER BY path, event, command")
            return [(str(p), str(e), str(c)) for p, e, c in rows]

    def set_hook_entries(self, path: str, entries: List[Tuple[str, str]]) -> None:
        """The (event, command) pairs that are ours in `path` now; replaces what was recorded for it."""
        with self._connect(write=True) as con:
            con.execute("DELETE FROM hook_entries WHERE path = ?", (path,))
            con.executemany("INSERT OR IGNORE INTO hook_entries (path, event, command) VALUES (?, ?, ?)",
                            [(path, event, command) for event, command in entries])

    # -- older records -------------------------------------------------------

    def import_legacy(self, *, managed_blocks_json: Path, skills_ledger_json: Path) -> List[Path]:
        """Copy an older install's `managed-blocks.json` and `skills-ledger.json` into
        this record in one transaction; return the files read (the caller deletes them)."""
        read: List[Path] = []
        with self._connect(write=True) as con:
            if managed_blocks_json.is_file():
                _import_managed_blocks(con, managed_blocks_json)
                read.append(managed_blocks_json)
            if skills_ledger_json.is_file():
                _import_skills_ledger(con, skills_ledger_json)
                read.append(skills_ledger_json)
        return read


def _save_file(con: Any, path: str, record: Optional[Dict[str, Any]]) -> None:
    con.execute("DELETE FROM marked_files WHERE path = ?", (path,))
    if record is None:
        return
    con.execute(
        "INSERT INTO marked_files (path, owner, syntax, restore_mode, created, owned, rest_sha256, written_utc)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (path, record["owner"], record["syntax"], record["restore_mode"], int(bool(record["created"])),
         int(bool(record["owned"])), record["rest_sha256"], record["written_at"]),
    )
    con.executemany(
        "INSERT INTO marked_spans (path, position, anchor, anchor_offset, length, sha256) VALUES (?, ?, ?, ?, ?, ?)",
        [(path, i, s["anchor"], s["offset"], s["length"], s["sha256"]) for i, s in enumerate(record["spans"])],
    )


def _add_folders(con: Any, folders: List[str]) -> None:
    start = con.execute("SELECT COALESCE(MAX(position), -1) + 1 FROM created_dirs").fetchone()[0]
    for offset, folder in enumerate(folders):
        con.execute("INSERT OR IGNORE INTO created_dirs (path, position) VALUES (?, ?)", (folder, start + offset))


def _save_skill_root(con: Any, root: str, entry: Dict[str, Any]) -> None:
    con.execute("DELETE FROM skill_roots WHERE root = ?", (root,))
    con.execute(
        "INSERT INTO skill_roots (root, host, pack_version, pack_manifest_sha256, installed_utc) VALUES (?, ?, ?, ?, ?)",
        (root, entry["host"], entry["pack_version"], entry["pack_manifest_sha256"], entry["installed_at"]),
    )
    con.executemany("INSERT INTO skill_files (root, relpath, sha256) VALUES (?, ?, ?)",
                    [(root, rel, sha) for rel, sha in sorted(entry["files"].items())])


def _import_managed_blocks(con: Any, path: Path) -> None:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"{path}: managed-blocks state is not an object")
    for name, record in load_span_records(path).items():
        # A record from before `written_at` existed is stamped with the import time.
        stamped = record if "written_at" in record else {**record, "written_at": _utc_now()}
        _save_file(con, name, stamped)
    _add_folders(con, load_created_folders(path))
    for registration in load_registrations(path):
        con.execute("INSERT OR IGNORE INTO registrations (cli, name, scope) VALUES (?, ?, ?)",
                    (registration["cli"], registration["name"], registration["scope"]))
    blocks = payload["blocks"] if "blocks" in payload else {}
    if not isinstance(blocks, dict):
        raise ValueError(f"{path}: managed-blocks state 'blocks' is not an object")
    for name, block in blocks.items():
        con.execute("INSERT OR REPLACE INTO managed_blocks (path, sha256, written_utc) VALUES (?, ?, ?)",
                    (name, block["sha256"], block["written_at"] if "written_at" in block else _utc_now()))


def _import_skills_ledger(con: Any, path: Path) -> None:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("roots"), dict):
        raise ValueError(f"{path}: skills ledger is not {{'roots': {{...}}}}")
    for root, entry in payload["roots"].items():
        _save_skill_root(con, root, {
            "host": entry["host"],
            "pack_version": entry["pack_version"],
            "pack_manifest_sha256": entry["pack_manifest_sha256"] if "pack_manifest_sha256" in entry else None,
            "installed_at": entry["installed_at"] if "installed_at" in entry else _utc_now(),
            "files": entry["files"] if entry.get("files") is not None else {},
        })


#: The JSON records an install made before `install.db` (U12: read, never written).
LEGACY_RECORD_NAMES: Tuple[str, str] = ("managed-blocks.json", "skills-ledger.json")
#: How uninstall found what setup recorded; named in the preview (U12).
RECORD_DB, RECORD_LEGACY, RECORD_NONE = "install record", "older install record", "no install record"


def open_install_record(reachable_home: Path, *, timeout: float) -> Tuple[InstallRecord, str]:
    """The record uninstall reads and how it was found. An older install's JSON
    records are copied into a scratch `install.db` (removed at exit) so one
    reader serves both; with neither, an empty scratch record."""
    db = reachable_home / INSTALL_DB_NAME
    if db.is_file():
        return InstallRecord(db, timeout=timeout), RECORD_DB
    scratch_dir = Path(tempfile.mkdtemp(prefix="reachable-uninstall-record-"))
    import atexit

    atexit.register(shutil.rmtree, scratch_dir, True)
    record = InstallRecord(scratch_dir / INSTALL_DB_NAME, timeout=timeout)
    managed, ledger = (reachable_home / name for name in LEGACY_RECORD_NAMES)
    read = record.import_legacy(managed_blocks_json=managed, skills_ledger_json=ledger)
    return record, RECORD_LEGACY if read else RECORD_NONE


def load_span_records(state_path: Path) -> Dict[str, Any]:
    """`managed-blocks.json`'s `files` record (empty when setup never recorded one)."""
    if not state_path.is_file():
        return {}
    payload = json.loads(state_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get(FILES_KEY, {}), dict):
        raise ValueError(f"{state_path}: managed-blocks state has no {FILES_KEY!r} mapping")
    return payload.get(FILES_KEY, {})


def load_created_folders(state_path: Path) -> List[str]:
    if not state_path.is_file():
        return []
    folders = json.loads(state_path.read_text(encoding="utf-8")).get(FOLDERS_KEY, [])
    if not isinstance(folders, list):
        raise ValueError(f"{state_path}: managed-blocks state {FOLDERS_KEY!r} is not a list")
    return [str(folder) for folder in folders]


def load_registrations(state_path: Path) -> List[Dict[str, Any]]:
    if not state_path.is_file():
        return []
    payload = json.loads(state_path.read_text(encoding="utf-8"))
    registrations = payload.get(REGISTRATIONS_KEY, [])
    if not isinstance(registrations, list):
        raise ValueError(f"{state_path}: managed-blocks state {REGISTRATIONS_KEY!r} is not a list")
    return registrations


class SpanEdited(ManagedBlockConflict):
    """A marked span is there but its bytes differ from what setup wrote."""


#: What `cut_spans` found for one file.
SPANS_REMOVED, SPANS_GONE, FILE_IS_OURS = "removed", "gone", "ours"

#: What a refused edit tells the user to do (design D27 amendment, 2026-11-26): the file is left as it is.
SPAN_EDITED_REMEDY = "remove the REACHABLE entry from that file by hand, then run `reachable: setup` again"

#: The tables the Codex CLI itself adds when it enables our plugin (b289 codex upgrade, CI run 45873489425).
#: Its TOML editor places them inside our markers; they are the host's, never ours. Exactly these headers and
#: their `key = value` lines: any other table inside the markers is still an edit (design rules 75 and 80).
#: `personal` is the b289 measurement; `sthenos-security` is our published marketplace
#: (`codex plugin marketplace add`, `codex plugin add reachable@sthenos-security`; CODEX_MARKETPLACES), whose
#: plugin and marketplace tables land inside the markers when the plugin is updated after setup
#: (b290 -> b294 upgrade, CI run 47989443206).
HOST_PLUGIN_TABLE_HEADERS: Tuple[str, ...] = (
    '[plugins."reachable@personal"]',
    '[plugins."reachable@sthenos-security"]',
    '[marketplaces.sthenos-security]',
)
#: Codex's `/hooks` review stores each trusted hook as `[hooks.state."<hook key>"]` through the same editor
#: (MANAGED-SPAN-HOST-INSERTIONS.md §3a, run 48825041463): any quoted key, the host's own table too.
_HOST_HOOK_TRUST_HEADER = r'\[hooks\.state(?:\."[^"\n]*")?\]'  # its editor writes an empty `[hooks.state]` first
_HOST_KEY = r"""[ \t]*(?:[A-Za-z0-9_-]+|"[^"\n]*"|'[^'\n]*')[ \t]*=[^\n]*\n"""
#: One such table, with the one blank line the host's editor puts before it when there is one.
_HOST_PLUGIN_TABLE = re.compile(
    r"(?:(?<=\n)\n)?(?:" + "|".join(re.escape(h) for h in HOST_PLUGIN_TABLE_HEADERS)
    + "|" + _HOST_HOOK_TRUST_HEADER + r")[ \t]*(?:#[^\n]*)?\n(?:" + _HOST_KEY + r")*")
_CODEX_TOML_TABLE = re.compile(
    r"(?m)^[ \t]*(?P<open>\[\[|\[)(?P<body>[^\]\r\n]+)(?P<close>\]\]|\])[ \t]*(?:#[^\r\n]*)?(?:\r?\n|$)"
)
_CODEX_PLUGIN_TABLE_KEY = re.compile(r"^plugins\.(?:\"(?P<double>[^\"]+)\"|'(?P<single>[^']+)')(?:\.|$)")


def _codex_reachable_plugin_table(body: str) -> bool:
    """Whether a TOML table header belongs to one of our Codex plugin ids."""
    key = _CODEX_PLUGIN_TABLE_KEY.match(body)
    if key is None:
        return False
    plugin_id = key.group("double") or key.group("single")
    return any(plugin_id == f"reachable@{marketplace}" for marketplace in CODEX_MARKETPLACES)


def _codex_other_marketplace_use(headers: List[Any], home: Path) -> bool:
    """Keep our marketplace table when another plugin or package still uses it."""
    for match in headers:
        body = match.group("body")
        key = _CODEX_PLUGIN_TABLE_KEY.match(body)
        if key is None:
            continue
        plugin_id = key.group("double") or key.group("single")
        if plugin_id.endswith("@sthenos-security") and plugin_id != "reachable@sthenos-security":
            return True
    cache_root = home / ".codex" / "plugins" / "cache" / "sthenos-security"
    if cache_root.is_symlink():
        return True
    if cache_root.is_dir():
        try:
            if any(child.name != "reachable" for child in cache_root.iterdir()):
                return True
        except OSError as exc:
            # If the sibling packages cannot be inspected, preserve the shared marketplace.
            print(f"Reachable kept the Codex marketplace: could not list its installed packages ({exc.strerror}).",
                  file=sys.stderr)
            return True
    return False


def remove_codex_host_plugin_tables(*, home: Path, act: bool, edit_text: EditText) -> List[str]:
    """Remove only Codex's exact Reachable plugin tables; keep unrelated Codex settings.

    The host CLI normally removes these registrations. This file-based cleanup also handles an
    absent or older CLI. The published marketplace table is shared, so it stays when another
    plugin table or cached package still uses that marketplace.
    """
    path = home / ".codex" / "config.toml"
    if not path.is_file():
        return []

    removed_tables: List[str] = []

    def change(text: str) -> Optional[str]:
        headers = list(_CODEX_TOML_TABLE.finditer(text))
        if not headers:
            return None
        keep_marketplace = _codex_other_marketplace_use(headers, home)
        ranges: List[Tuple[int, int]] = []
        names: List[str] = []
        for index, match in enumerate(headers):
            body = match.group("body")
            is_plugin = _codex_reachable_plugin_table(body)
            is_marketplace = body == "marketplaces.sthenos-security"
            if not is_plugin and not (is_marketplace and not keep_marketplace):
                continue
            end = headers[index + 1].start() if index + 1 < len(headers) else len(text)
            ranges.append((match.start(), end))
            name = body.split(".", 1)[-1]
            names.append(f"Codex table {name} in {path}")
        if not ranges:
            return None
        updated = text
        for start, end in reversed(ranges):
            updated = updated[:start] + updated[end:]
        removed_tables.extend(names)
        return updated

    if act:
        edit_text(path, change)
    else:
        change(path.read_text(encoding="utf-8"))
    return removed_tables


def cut_spans(text: str, record: Dict[str, Any], *, path: Path, hoist: Optional[List[str]] = None) -> Tuple[str, str]:
    """(`text` without our recorded spans, outcome).

    Each span is found at its anchor and must hash to the recorded digest.
    An anchor present with no matching span raises SpanEdited: the user edited
    inside the markers, and nothing in the file is removed. A file recorded as
    ours whole is FILE_IS_OURS only when its digest matches.

    One exception, TOML only: the host's own plugin tables (HOST_PLUGIN_TABLE_HEADERS and their
    keys) may sit inside the markers; it is taken out before the digest is compared and is
    never ours. Whatever else differs still raises SpanEdited. Where it goes:
    - `hoist` is None (uninstall): our span is removed and the table is left where it was;
    - `hoist` is a list (setup's rewrite): the table is removed from the file, in the span
      or right after it, and appended to `hoist` so the caller writes it back after the new END.
    """
    if record.get("owned"):
        if span_digest(text) != record["rest_sha256"]:
            raise SpanEdited(f"{path}: the REACHABLE file was edited after setup wrote it")
        return "", FILE_IS_OURS
    toml = record["syntax"] == "toml"
    #: start -> (end, table inside the span or None, table right after it or None)
    taken: Dict[int, Tuple[int, Optional[str], Optional[str]]] = {}
    for span in record["spans"]:
        anchor, offset, length = span["anchor"], int(span["offset"]), int(span["length"])
        hit: Optional[int] = None
        inside: Optional[str] = None
        anchor_seen = False
        at = text.find(anchor)
        while at != -1:
            anchor_seen = True
            start = at - offset
            overlaps = any(start < end and s < start + length for s, (end, _i, _a) in taken.items())
            if start >= 0 and not overlaps:
                if span_digest(text[start : start + length]) == span["sha256"]:
                    hit = start
                    break
                if toml:
                    # Take the host's tables out one by one, in file order, until the rest hashes to ours.
                    cursor, region_end, kept_text, tables = start, start + length, "", []
                    found = _HOST_PLUGIN_TABLE.search(text, cursor)
                    while found is not None and found.start() < region_end:
                        kept_text += text[cursor : found.start()]
                        tables.append(found.group())
                        region_end += len(found.group())
                        cursor = found.end()
                        if span_digest(kept_text + text[cursor:region_end]) == span["sha256"]:
                            inside = "".join(tables)
                            break
                        found = _HOST_PLUGIN_TABLE.search(text, cursor)
                    if inside is not None:
                        hit = start
                        break
            at = text.find(anchor, at + 1)
        if hit is None:
            if anchor_seen:
                raise SpanEdited(f"{path}: the REACHABLE entry was edited after setup wrote it; {SPAN_EDITED_REMEDY}")
            continue
        end = hit + length + (len(inside) if inside else 0)
        after: Optional[str] = None
        if toml and inside is None:
            following = _HOST_PLUGIN_TABLE.match(text, end)
            while following is not None:
                after = (after or "") + following.group()
                following = _HOST_PLUGIN_TABLE.match(text, following.end())
        taken[hit] = (end, inside, after)
    if not taken:
        return text, SPANS_GONE
    for start in sorted(taken, reverse=True):
        end, inside, after = taken[start]
        host = inside if inside is not None else after
        kept = ""
        if host is not None:
            table = host.lstrip("\n")
            if hoist is not None:
                hoist.append(table)
            elif inside is not None:
                kept = table
        # Setup's rewrite also removes a host table that sits right after END (it is written back after the new END).
        cut_to = end + (len(after) if after is not None and hoist is not None else 0)
        text = text[:start] + kept + text[cut_to:]
        if record["syntax"] == "json":
            text = _drop_comma_left_for_us(text, start)
    if record["syntax"] == "json" and text.strip():
        try:
            json.loads(text)
        except ValueError as exc:
            # The user edited next to our line (a comma after it, say): cutting
            # it would leave a file their host cannot read.
            raise SpanEdited(f"{path}: removing the REACHABLE entry would leave invalid JSON ({exc}); {SPAN_EDITED_REMEDY}") from exc
    return text, SPANS_REMOVED


def _drop_comma_left_for_us(text: str, at: int) -> str:
    """After our JSON line is cut at `at`: a comma the user put before it, now
    followed by the end of the object or array, is dropped -- it separated
    their member from ours, and JSON allows no trailing comma."""
    before = at
    while before > 0 and text[before - 1] in " \t\r\n":
        before -= 1
    after = at
    while after < len(text) and text[after] in " \t\r\n":
        after += 1
    if before > 0 and text[before - 1] == "," and after < len(text) and text[after] in "}]":
        return text[: before - 1] + text[before:]
    return text


def prune_created_folders(folders: List[str], *, act: bool) -> List[str]:
    """The folders setup created that are empty now, deepest first; a folder
    holding anything (the user's files) is kept. Returns those removed."""
    removed: List[str] = []
    for name in sorted(set(folders), key=lambda f: (-len(Path(f).parts), f)):
        folder = Path(name)
        if not folder.is_dir() or any(p for p in folder.iterdir() if str(p) not in removed):
            continue
        if act:
            folder.rmdir()
        removed.append(name)
    return removed


def agent_of_file(layout: Dict[str, Any], home: Path, path: Path) -> Optional[str]:
    """The agent whose file `path` is, by the layout's per-agent files (install.db records no agent, only the file);
    None: no agent's, or shared by all."""
    owners = [agent for agent, spec in layout["agents"].items()
              if path in [home / rel for key in ("hook_tell_files", "managed_block_files", "mcp_config_files")
                          for rel in spec[key]]
              or any(path.as_posix().endswith("/" + rel) for rel in spec["workspace_files"])]
    if len(owners) > 1:
        raise ValueError(f"{path} is listed for more than one agent: {owners}")
    return owners[0] if owners else None


def remove_marked_entries(
    records: Dict[str, Any],
    *,
    act: bool,
    lock: Lock,
    write_bytes: WriteBytes,
    only: Optional[Tuple[Path, ...]] = None,
) -> Tuple[List[str], List[str], List[str]]:
    """Cut every recorded span out of its file (U10): (removed, warnings, done paths).

    A file left holding only what setup created around the spans is deleted.
    A span edited by the user leaves its file unchanged and is a warning. `only` limits the run to those files (one agent's uninstall).
    """
    removed: List[str] = []
    warnings: List[str] = []
    done: List[str] = []
    wanted = None if only is None else {str(p) for p in only}
    for name in sorted(records):
        if wanted is not None and name not in wanted:
            continue
        record = records[name]
        path = Path(name)
        if not path.is_file():
            done.append(name)
            continue
        with lock(path):
            text = read_text_exact(path)
            try:
                rest, outcome = cut_spans(text, record, path=path)
            except SpanEdited as exc:
                warnings.append(f"warning: {exc}; left unchanged")
                continue
            done.append(name)
            if outcome == SPANS_GONE:
                continue
            if outcome == FILE_IS_OURS or (record.get("created") and span_digest(rest) == record["rest_sha256"]):
                removed.append(f"{path} (created by setup)")
                if act:
                    path.unlink()
                continue
            # No new backup here: the file comes back to the bytes setup found,
            # which setup's own backup next to it holds; a backup taken now
            # would keep our entry (an MCP bearer token, say) on disk after
            # uninstall.
            if act:
                write_bytes(path, text_bytes(rest))
                if record.get("restore_mode") is not None:
                    os.chmod(path, int(record["restore_mode"]))
            removed.append(f"REACHABLE entries in {path}")
    return removed, warnings, done


# ------------------------------------------------------------- installer PATH line


def remove_installer_path_lines(*, home: Path, act: bool, write_bytes: WriteBytes) -> List[str]:
    """The installer's PATH line and its marker, from each shell startup file.

    Only those two exact lines (and the blank line the installer wrote before
    the marker); everything else in the file is the user's and is kept. Left
    in place, every new shell put a deleted folder on PATH."""
    removed: List[str] = []
    for name in SHELL_STARTUP_FILES:
        startup = home / name
        if not startup.is_file():
            continue
        try:
            lines = startup.read_text(encoding="utf-8", errors="surrogateescape").splitlines(keepends=True)
        except OSError as exc:
            raise FullUninstallError("shell PATH line", f"cannot read {startup}: {exc}") from exc
        kept: List[str] = []
        for line in lines:
            text = line.rstrip("\r\n")
            if text == INSTALLER_PATH_MARKER:
                if kept and not kept[-1].strip():
                    kept.pop()
                continue
            if text in (INSTALLER_PATH_LINE, LEGACY_INSTALLER_PATH_LINE):
                continue
            kept.append(line)
        if len(kept) == len(lines):
            continue
        if act:
            try:
                write_bytes(startup, "".join(kept).encode("utf-8", errors="surrogateescape"))
            except OSError as exc:
                raise FullUninstallError("shell PATH line", f"cannot write {startup}: {exc}") from exc
        removed.append(f"REACHABLE PATH line in {startup}")
    return removed


# ------------------------------------------------------------ U3.9 data directories


#: What uninstall keeps in `~/.reachable-cache` (Al, 2026-11-18: "ledger should
#: survive"): the governance audit ledger and its signing key, which is also the
#: air-gap enclave key registered with Sthenos. A reinstall continues the same
#: chain from the same path. Everything else there is a rebuildable cache.
LEGACY_CACHE_KEPT = ("audit-logs",)
#: Files in `audit-logs/` that are signing keys (never exported, never described as the ledger).
LEDGER_KEY_PREFIX = ".ledger-"
#: The data step's name: with `purge` its items are not written to the ledger it just deleted.
DATA_STEP = "delete REACHABLE data"


def kept_note(folder: Path) -> str:
    """What a kept folder holds, read from the folder (amendment v5.4 P10 item 3): the old note
    named a signing key that was not there."""
    files = sorted(item for item in folder.iterdir() if item.is_file() and not item.is_symlink())
    keys = [item for item in files if item.name.startswith(LEDGER_KEY_PREFIX)]
    ledger = [item for item in files if item not in keys]
    holds = []
    if ledger:
        holds.append(f"your audit ledger ({len(ledger)} file{'' if len(ledger) == 1 else 's'})")
    if keys:
        holds.append("its signing key")
    held = " and ".join(holds) if holds else "nothing but empty folders"
    return f"kept: {held} (delete that folder yourself if you don't need {'it' if len(holds) < 2 else 'them'})"


#: The app names Reachable's own folders are named for (`state.APP_NAMES`).
APP_FOLDER_NAMES = ("reach-vibe", "reach-agent")
def read_only_uri(path: Path) -> str:
    """A read-only SQLite URI for one of Reachable's databases. state.db is in WAL mode: with no `-wal` file beside it
    (the daemon stopped and checkpointed it), a `mode=ro` open must create the `-shm` file and fails ("unable to open
    database file", measured with macOS's /usr/bin/python3), so the file is opened as immutable, which reads the whole
    database. With a `-wal` file, `mode=ro` reads it with the WAL."""
    wal = path.with_name(path.name + "-wal")
    return f"{path.as_uri()}?mode=ro" if wal.exists() else f"{path.as_uri()}?mode=ro&immutable=1"


#: SQLite tables only Reachable's databases have: state.db (`state_db/001_lifecycle.sql`) and install.db (U12).
_PROVING_TABLES = {"state.db": {"machine", "apps"}, "install.db": {"install", "registrations"}}


def _default_reachable_folders(home: Path) -> Tuple[Path, ...]:
    """The folders Reachable makes when no variable moves them: ~/.reachable, ~/.reachable-cache, and the app folders
    at the platform's default places. A folder reached only through REACHABLE_HOME, REACH_VIBE_HOME or an XDG
    variable is not here: such a folder must prove itself (`_holds_a_reachable_database`)."""
    plain_env = {key: value for key, value in os.environ.items()
                 if key not in ("REACH_VIBE_HOME", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME",
                                "XDG_RUNTIME_DIR")}
    return (home / ".reachable", home / ".reachable-cache",
            *app_dir_candidates(APP_FOLDER_NAMES, home=home, platform=sys.platform, env=plain_env, uid=os.getuid(),
                                tmp=tempfile.gettempdir()))


def _holds_a_reachable_database(directory: Path, *, sqlite_timeout: float) -> bool:
    """True when the folder holds state.db or install.db with Reachable's own tables, opened read-only. A file merely
    named state.db proves nothing."""
    import sqlite3

    for name, tables in _PROVING_TABLES.items():
        path = directory / name
        if not path.is_file() or path.is_symlink():
            continue
        try:
            with contextlib.closing(sqlite3.connect(read_only_uri(path), uri=True,
                                                    timeout=sqlite_timeout)) as db:
                found = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        except sqlite3.DatabaseError as exc:
            # Not a database, or not one this can read: it proves nothing, and the folder is kept and named.
            print(f"Reachable could not read {path} as its database ({exc}); it does not prove {directory} is "
                  "Reachable's.", file=sys.stderr)
            continue
        if tables <= found:
            return True
    return False


#: B7 C1: who installed the runtime. `install_ledger.installed_by` (reach_agent/state_db/037_install_owner.sql).
OWNER_PLUGIN_SETUP = "plugin_setup"
OWNER_TERMINAL = "terminal"


def runtime_owner(reachable_home: Path, *, sqlite_timeout: float) -> str:
    """B7 C1 (4): `plugin_setup` only when the oldest ledger row (rows marked `runtime_job` ignored) says
    `plugin_setup` and no row says `terminal`. Everything else is `terminal`, the side that keeps the runtime: no
    state.db, an unreadable one, no ledger table or column (an install from before 037), no row, an oldest row with no
    value, any `terminal` row. state.db is opened read-only, as the delete guard opens it."""
    import sqlite3

    state_db = reachable_home / "state.db"
    if not state_db.is_file():
        return OWNER_TERMINAL
    try:
        with contextlib.closing(sqlite3.connect(read_only_uri(state_db), uri=True,
                                                timeout=sqlite_timeout)) as db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(install_ledger)")}
            if "installed_by" not in columns:  # no ledger, or a ledger written before 037: no record
                return OWNER_TERMINAL
            owners = [row[0] for row in db.execute(
                "SELECT installed_by FROM install_ledger WHERE installed_by IS NOT 'runtime_job' ORDER BY id")]
    except sqlite3.DatabaseError as exc:
        print(f"Reachable could not read who installed it from {state_db} ({exc}); it keeps itself on this computer.",
              file=sys.stderr)
        return OWNER_TERMINAL
    plugin_owned = bool(owners) and owners[0] == OWNER_PLUGIN_SETUP and OWNER_TERMINAL not in owners
    return OWNER_PLUGIN_SETUP if plugin_owned else OWNER_TERMINAL


#: An existing folder the data step may not prove is Reachable's: kept, never deleted (review of 96f8b0f9e).
FOLDER_NOT_PROVEN = ("{path} -- kept: not proven to be Reachable's (it is not one of Reachable's default folders and "
                     "holds no state.db or install.db of Reachable's), so nothing in it was deleted. If it is "
                     "Reachable's, delete it yourself")


def _refuse_to_delete_a_home(directory: Path) -> None:
    """Never `/`, the user's home or a folder that holds it: a REACHABLE_HOME or REACH_VIBE_HOME set to one of them is
    refused before anything is listed."""
    target = directory.expanduser().resolve(strict=False)
    home = Path(os.path.expanduser("~")).resolve(strict=False)
    if target == Path(target.anchor) or target == home or target in home.parents:
        raise FullUninstallError(DATA_STEP, f"refused to delete {directory}: it is / or the home folder or holds it, "
                                            "not a folder of Reachable's. Nothing was deleted by this step")


def _proven_reachables(directory: Path, *, sqlite_timeout: float) -> bool:
    """Only a folder Reachable provably made is deleted (N84; review of 96f8b0f9e): one of its default folders, or one
    holding Reachable's own state.db or install.db. Never by name or by contents alone."""
    home = Path(os.path.expanduser("~"))
    defaults = {path.resolve(strict=False) for path in _default_reachable_folders(home)}
    return (directory.resolve(strict=False) in defaults
            or _holds_a_reachable_database(directory, sqlite_timeout=sqlite_timeout))


class FolderProof:
    """Whether each folder is provably Reachable's (`_proven_reachables`), read once per run, the first time it is asked:
    when the run lists its steps (TP-D6), before any step acts. The run's own steps create install.db in the
    Reachable home (and delete state.db) before the data step; read again there, the proof would no longer be what the
    list said: a folder listed as kept would be deleted (U4)."""

    def __init__(self, *, sqlite_timeout: float) -> None:
        self.sqlite_timeout = sqlite_timeout
        self._read: Dict[Path, bool] = {}

    def proven(self, directory: Path) -> bool:
        key = directory.resolve(strict=False)
        if key not in self._read:
            self._read[key] = _proven_reachables(directory, sqlite_timeout=self.sqlite_timeout)
        return self._read[key]


def remove_reachable_dirs(
    dirs: Tuple[Path, ...], *, act: bool, kept: Dict[Path, Tuple[str, ...]], proof: FolderProof, purge: bool = False
) -> List[str]:
    """REACHABLE_HOME and every other directory REACHABLE owns outright.

    `kept`: a directory -> the names inside it that stay; the rest of it goes.
    `purge` (amendment v5.4 P10, A3): the user typed the word, so nothing stays: the logs are removed
    with their folder instead of being moved to `~/reachable-logs-<stamp>`, and the audit ledger goes."""
    removed: List[str] = []
    for directory in dict.fromkeys(dirs):  # every folder is checked before any is touched
        _refuse_to_delete_a_home(directory)
    not_proven = {directory for directory in dict.fromkeys(dirs)
                  if (directory.exists() or directory.is_symlink()) and not proof.proven(directory)}
    seen = set()
    for directory in dirs:
        if directory in seen:
            continue
        seen.add(directory)
        if directory in not_proven:
            removed.append(FOLDER_NOT_PROVEN.format(path=directory))
            continue
        keep = () if purge else kept.get(directory, ())
        if keep and directory.is_dir() and not directory.is_symlink() and any(
            (directory / name).exists() for name in keep
        ):
            for child in sorted(directory.iterdir()):
                if child.name in keep:
                    continue
                if act:
                    if child.is_dir() and not child.is_symlink():
                        shutil.rmtree(child)
                    else:
                        child.unlink()
                removed.append(str(child))
            removed.extend(f"{directory / name} -- {kept_note(directory / name)}" for name in keep
                           if (directory / name).exists())
            continue
        if directory.is_symlink() or directory.is_file():
            if act:
                directory.unlink()
        elif directory.is_dir():
            if not purge:
                removed.extend(_keep_logs(directory, act=act))
            if act:
                shutil.rmtree(directory)
        else:
            continue
        removed.append(str(directory))
    return removed


#: Unified design §16i I6: what a removal keeps, moved out before the folder goes, so a failure
#: that preceded it can still be diagnosed.
KEPT_LOGS = ("logs", "no-verdict.log", "adherence.jsonl")


def _keep_logs(directory: Path, *, act: bool) -> List[str]:
    """Move `directory`'s logs to a dated folder beside it; the lines that say where."""
    present = [directory / name for name in KEPT_LOGS if (directory / name).exists()]
    if not present:
        return []
    # Microseconds: two removals in one second (a rerun, U12 "every removal step skips what is
    # already gone", or two app folders under one parent) must not name the same folder.
    now = time.time()
    stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime(now)) + f"{int(now % 1 * 1_000_000):06d}Z"
    destination = directory.parent / f"reachable-logs-{stamp}"
    if not act:
        # The stamp is the time of the move: a listing names no folder that does not exist (rc9 tester 2026-12-18 read
        # "Logs kept in ~/reachable-logs-<stamp>" after a failed uninstall that never made it).
        return [f"{item} -- logs to be kept in a new dated reachable-logs folder in {directory.parent}"
                for item in present]
    destination.mkdir()
    for item in present:
        shutil.move(str(item), str(destination / item.name))
    return [f"{item} -- logs kept in {destination}" for item in present]


def app_dir_candidates(
    app_names: Tuple[str, ...], *, home: Path, platform: str, env: Dict[str, str], uid: int, tmp: str
) -> Tuple[Path, ...]:
    """Every directory the daemon's app folders (`reach_agent.state.app_dirs`) can resolve to.

    platformdirs picks the real one at run time; with no runtime there is no
    platformdirs, so this lists every place its rules can pick, each named for
    our app (one that does not exist is skipped). Linux's log dir is
    `<state>/<app>/log`: the app-named parent is listed, so nothing empty is
    left. `test_uninstall_footprint` checks that this set covers `app_dirs()`.
    `REACH_VIBE_HOME` replaces the platform folders, as in `state._override_root`.
    The design names `~/.config/reach-agent` (the MCP bearer secret) on every
    platform, so `~/.config/<app>` is always listed.
    """
    named = tuple(home / ".config" / name for name in app_names)
    override = env.get("REACH_VIBE_HOME")
    if override:
        return tuple(sorted({Path(override).expanduser(), *named}))
    bases: List[Path] = []
    if platform == "darwin":
        library = home / "Library"
        bases = [library / "Caches" / "TemporaryItems", library / "Caches", library / "Logs",
                 library / "Application Support"]
    elif platform.startswith("linux"):
        for var, default in (("XDG_CACHE_HOME", home / ".cache"), ("XDG_CONFIG_HOME", home / ".config"),
                             ("XDG_STATE_HOME", home / ".local" / "state")):
            bases.append(default)
            if env.get(var) and os.path.isabs(env[var]):
                bases.append(Path(env[var]))
        bases.append(Path("/run/user") / str(uid))
        bases.append(Path(tmp) / f"runtime-{uid}")
        if env.get("XDG_RUNTIME_DIR") and os.path.isabs(env["XDG_RUNTIME_DIR"]):
            bases.append(Path(env["XDG_RUNTIME_DIR"]))
    else:
        raise FullUninstallError("delete REACHABLE data", f"no app-folder rules for platform {platform!r}")
    return tuple(sorted({*(base / name for base in bases for name in app_names), *named}))


def folders_an_uninstall_deletes(layout: Dict[str, Any], *, home: Path, reachable_home: Path,
                                 env: Dict[str, str]) -> Tuple[Path, ...]:
    """Every folder an uninstall deletes or deletes inside: the Reachable home, REACH_VIBE_HOME, Reachable's data and
    app folders, and every agent's plugin folders (each up to its first wildcard)."""
    roots: List[Path] = [reachable_home, *(home / rel for rel in layout["data_dirs"])]
    if env.get("REACH_VIBE_HOME"):
        roots.append(Path(env["REACH_VIBE_HOME"]).expanduser())
    roots.extend(app_dir_candidates(tuple(layout["app_names"]), home=home, platform=sys.platform, env=env,
                                    uid=os.getuid(), tmp=tempfile.gettempdir()))
    for spec in layout["agents"].values():
        roots.extend(home / rel.split("*", 1)[0].rstrip("/") for rel in spec["plugin_parent_dirs"])
    return tuple(dict.fromkeys(roots))


def leave_folders_an_uninstall_deletes(layout: Dict[str, Any], *, home: Path, reachable_home: Path,
                                       env: Dict[str, str]) -> Optional[Path]:
    """An uninstall must not run in a folder it deletes: this process's folder and every child's, which inherit it
    (rc9 tester 2026-12-18: a chat's shell sat in ~/.reachable/transient/vibe/<app>/ai-rules, the uninstall deleted it,
    and `claude` then exited 1). From such a folder, or one already gone, it moves to the home folder, or to `/` when
    the home is itself in one of them or does not exist. Returns where it moved, None when it stayed. Creates nothing."""
    roots = [root.resolve(strict=False) for root in folders_an_uninstall_deletes(
        layout, home=home, reachable_home=reachable_home, env=env)]

    def inside(path: Path) -> bool:
        return any(path == root or root in path.parents for root in roots)

    try:
        here: Optional[Path] = Path.cwd().resolve()
    except FileNotFoundError:
        here = None  # the folder it was started in is gone
    if here is not None and not inside(here):
        return None
    resolved_home = home.resolve(strict=False)
    target = home if home.is_dir() and not inside(resolved_home) else Path("/")
    os.chdir(target)
    return target


# ======================================================== U9: run with no runtime

LAYOUT_FILE = "uninstall-layout.json"
NO_RUNTIME_NOTE = "Remove Reachable for one agent when its program is missing or not working (U9, §16d D27)."
KEPT_NOT_PROVEN = ("{path}: names Reachable in text that no install record or Reachable marker proves is ours; kept "
                   "unchanged. If an entry in it is Reachable's, remove it by hand.")
#: B7 C2 M1: on a run that keeps the machine pieces, what an agent whose plugin is gone left behind.
LEFT_BY_PLUGIN_REMOVAL = "left by {agent}'s plugin removal: {item}"
LEFT_BY_HAND = "Reachable's entries in {path} may stay; remove lines mentioning reachable by hand if you want them gone."

# §16d D26/D27, the owner's lines (2026-11-22). The preview is at most 3 lines; every path and
# per-agent item is printed after DETAILS_HEADER, which the agent shows only when the user says
# "details".
DETAILS_HEADER = "Details:"
YOUR_CODE = "Your code isn't touched."
OTHER_FILES_STAY = "Reachable files from other agents stay."  # only when no other agent uses it (machine goes)
#: Amended 2026-11-28 (owner): one rule. The program keeps running while other apps or agents use it.
KEEPS_RUNNING = "Reachable keeps running for your other apps."
# N105 (Al 2026-12-13): the typed `reachable: uninstall` asks nothing; these are the terminal's and the page's preview.
ASK = "Remove it?"
ASK_DETAILS = 'Say "details" to see every file first.'
ASK_DETAILS_EVERYWHERE = ('Say "details" to see every file first, or "everywhere" '
                          "to remove it from {agent}.")
LAST_PLUGIN = ("This removes Reachable from this computer: the plugin, its settings, saved keys and scan "
               "database. Your scans won't be kept. " + YOUR_CODE)
NEVER_SET_UP = "This removes the Reachable plugin from {agent}. " + YOUR_CODE
FROM_AGENT = "This removes Reachable from {agent}. " + YOUR_CODE
FROM_APP = "This removes Reachable from {app}{db}. " + YOUR_CODE + " Your other apps keep Reachable."
FROM_APP_DB = ", including its scan database; its scans won't be kept"
REMOVED = "Reachable is removed."
#: B7 C4 (Al 2026-12-19): the last copy, owner `plugin_setup`: everything went.
REMOVED_ALL = ("Reachable is removed from this computer: its scans, settings, fix memory and sign-in are deleted. "
               + YOUR_CODE)
#: B7 C4: the one-liner that removes everything, as plain text (U7: never a link, never offered to run).
ONE_LINER = "curl -fsSL https://sthenosec.com/download/install.sh | bash -s -- --uninstall"
#: B7 C4: the last copy, owner `terminal`: the runtime and ~/.reachable stay.
REMOVED_TERMINAL_KEPT = ("Reachable is removed from {agent}. Reachable itself stays on this computer because it was "
                         "installed from a terminal; its scans, settings and sign-in are kept.")
REMOVE_COMPLETELY = "To remove it completely, run this in a terminal: " + ONE_LINER
FROM_AGENT_TERMINAL_KEPT = ("This removes Reachable from {agent}. Reachable stays on this computer (installed from a "
                            "terminal). " + YOUR_CODE)
#: B7 C4 (reviewer 2026-12-19): not the last copy, for an agent's uninstall; one app's row keeps "other apps".
KEEPS_RUNNING_AGENTS = "Reachable keeps running for your other coding agents."
#: B7 C4 "With no runtime, in an open session" (T15): SessionStart and the prompt hook say it once per session.
NO_RUNTIME_LINE = ("Reachable isn't installed on this computer any more, but its plugin is still in {agent}. Type "
                   "`reachable: setup` to install it again, or `reachable: uninstall` to remove the plugin.")
#: B7 C10 T15 option 1: in the package root, written by setup after `plugin_bootstrap` returns 0 and by the hook
#: launcher whenever it finds a working runtime. With it and no runtime, the runtime was removed (not "not set up yet").
SET_UP_MARK = ".reachable-set-up"
#: B7 C10 T15: in `${TMPDIR:-/tmp}/reachable-<uid>/`, the mark the hook launcher could not write (`reachable: status`
#: lists it under details).
MARK_WRITE_FAILED = "set-up-mark-not-written"
PAGE_STAYS_AGENTS = KEEPS_RUNNING_AGENTS + " Close the Reachable tab in your browser if you don't need it."
REMOVED_FROM = "Reachable is removed from {where}."
AUDIT_KEPT = "Your audit trail is kept in ~/.reachable-cache/audit-logs; delete it if you don't need it."
#: Amendment v5.4 P10 item 1: every hook of the open session fails until the agent restarts.
RESTART = "Restart {agent} to finish."
#: Amended 2026-11-28 (owner): the Reachable page outlives the removal; say what to do with it.
PAGE_CLOSE = "You can close the Reachable tab in your browser."
PAGE_STAYS = KEEPS_RUNNING + " Close the Reachable tab in your browser if you don't need it."
#: P10 items 2 and 4: said once, in the preview: which folders stay and the one command that removes them.
LOGS_FOLDER = "your logs (in a ~/reachable-logs-<date> folder)"
AUDIT_FOLDER = "your audit trail (~/.reachable-cache/audit-logs)"
FOLDERS_STAY = "{count} {folder} stay{s}: {folders}. To remove {them} too, say `reachable: uninstall purge`."
PURGE_REMOVES = "Purge also removes {folders}."
PURGE_NOT_LAST = ("purge removes the logs and the audit trail, which another agent's Reachable still uses; "
                  "purge it when you remove Reachable from the last agent.")
#: B7 C2: purge with a terminal-owned last copy, whose machine pieces stay.
PURGE_TERMINAL_KEPT = ("purge removes the logs and the audit trail, which stay while Reachable stays on this computer. "
                       "Remove everything with: `" + ONE_LINER + "`")
LEFT_LINE = '{count} old settings entr{ies} {were} left; say "details" to see {them}.'
DIDNT_FINISH = 'Reachable couldn\'t finish removing itself; say "details" to see what\'s left.'
#: A failed last-plugin uninstall after the agent's plugin is gone: it can't be typed in that agent again (review of
#: 9ec1609ab, D3).
FINISH_IN_A_TERMINAL = ("{agent}'s Reachable plugin is already removed, so `reachable: uninstall` can't be typed there "
                        "again. To finish, run `reachctl vibe uninstall --full` in a terminal.")
#: The same, while another agent still uses Reachable: `--full` would remove that agent's Reachable too.
FINISH_THIS_AGENT_IN_A_TERMINAL = (
    "{agent}'s Reachable plugin is already removed, so `reachable: uninstall` can't be typed there again. Another agent "
    "still uses Reachable, so don't run `--full`. To finish removing {agent}'s parts only, run `reachctl vibe uninstall "
    "--from-chat --agent {agent_id} --everywhere --yes` in a terminal.")
#: The agents whose plugin is registered with their own CLI (`agent_steps`' "unregister the agent plugin"); every other
#: agent's plugin is its package folder ("delete plugin packages").
HOST_CLI_AGENTS = ("claude_code", "codex")


def plugin_step_of(agent: str) -> str:
    """The step of `agent_steps` after which `agent` no longer loads Reachable's plugin."""
    return "unregister the agent plugin" if agent in HOST_CLI_AGENTS else "delete plugin packages"


#: How a step's listing marks an item it keeps (`<path> -- kept: <why>`), beside the items it removes.
KEPT_MARK = " -- kept"
_COUNT_WORDS = ("Zero", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten")


def _folders(*, logs: bool, audit: bool) -> List[str]:
    return [text for present, text in ((logs, LOGS_FOLDER), (audit, AUDIT_FOLDER)) if present]


def folders_line(*, logs: bool, audit: bool, purge: bool) -> str:
    """P10 items 2 and 4: which folders stay (or, for purge, go too); "" when there are none."""
    folders = _folders(logs=logs, audit=audit)
    if not folders:
        return ""
    if purge:
        return PURGE_REMOVES.format(folders=" and ".join(folders))
    return FOLDERS_STAY.format(count=_COUNT_WORDS[len(folders)], folder="folder" if len(folders) == 1 else "folders",
                               s="s" if len(folders) == 1 else "",
                               folders=" and ".join(folders), them="it" if len(folders) == 1 else "them")


def preview_lines(*, scope: str, agent: str, app: str = "", set_up: bool, machine: bool,
                  other_files: bool, db_goes: bool = False, purge: bool = False,
                  logs: bool = False, audit: bool = False, terminal_kept: bool = False) -> List[str]:
    """The user's preview (§16d D27 (4)). `scope`: "app" or "agent"; `machine`: the last plugin goes.
    `terminal_kept`: the last copy of a terminal-owned runtime, whose machine pieces stay (B7 C2, C4).

    `logs` and `audit`: the folders that exist and would stay (P10); the preview stays within its
    three lines, so their sentence joins the first line."""
    if purge and not (machine and scope == "agent"):
        raise FullUninstallError("purge", PURGE_TERMINAL_KEPT if terminal_kept else PURGE_NOT_LAST)
    if terminal_kept and scope == "agent" and set_up:
        return [FROM_AGENT_TERMINAL_KEPT.format(agent=agent), REMOVE_COMPLETELY, ASK_DETAILS]
    if scope == "app":
        return [FROM_APP.format(app=app, db=FROM_APP_DB if db_goes else ""),
                ASK_DETAILS_EVERYWHERE.format(agent=agent)]
    if not set_up:
        first = NEVER_SET_UP.format(agent=agent)
    elif machine:
        first = LAST_PLUGIN
        extra = folders_line(logs=logs, audit=audit, purge=purge)
        if extra:
            first += " " + extra
    else:
        first = FROM_AGENT.format(agent=agent)
    if set_up and not machine:
        return [first, KEEPS_RUNNING_AGENTS, ASK_DETAILS]
    if other_files:
        return [first, OTHER_FILES_STAY, ASK_DETAILS]
    return [first, ASK if not set_up else ASK_DETAILS]


def done_lines(*, scope: str, agent: str, app: str = "", machine: bool, left: int, audit_kept: bool,
               purge: bool = False, terminal_kept: bool = False) -> List[str]:
    """What the user reads after yes (§16d D26 (7), D27 (4), B7 C4). With `purge` nothing is kept, so no
    kept-audit line; the plugin is gone from `agent`, so the last line says to restart it (P10).
    `terminal_kept`: the last copy of a terminal-owned runtime (B7 C2): the one-liner is named."""
    if scope == "app":
        lines = [REMOVED_FROM.format(where=app)]
    elif machine:
        lines = [REMOVED_ALL] + ([AUDIT_KEPT] if audit_kept and not purge else [])
    elif terminal_kept:
        lines = [REMOVED_TERMINAL_KEPT.format(agent=agent), REMOVE_COMPLETELY]
    else:
        lines = [REMOVED_FROM.format(where=agent)]
    if left:
        count = _COUNT_WORDS[left] if left < len(_COUNT_WORDS) else str(left)
        lines.append(LEFT_LINE.format(count=count, ies="y" if left == 1 else "ies",
                                      were="was" if left == 1 else "were", them="it" if left == 1 else "them"))
    if scope == "agent":
        lines.append(RESTART.format(agent=agent))
        if machine:
            lines.append(PAGE_CLOSE)
        elif not terminal_kept:
            lines.append(PAGE_STAYS_AGENTS)
    elif scope == "app":
        lines.append(PAGE_STAYS)
    return lines
#: The first of the machine steps (`NoRuntimeUninstall.machine_steps`): after it no daemon runs, so its lock is free.
STOP_STEP = "stop REACHABLE processes"
HOLD_LOCK_STEP = "hold the daemon's lock"


@contextlib.contextmanager
def holding_daemon_lock(lockfile: Path) -> Iterator[None]:
    """N37: the full uninstall holds the daemon's singleton lock (the flock `Daemon._claim_pidfile` takes) while it
    deletes, so a daemon a hook launches meanwhile finds it taken and exits (H1) instead of writing into the folder
    being deleted (CI run 48371931748: "Directory not empty: '~/.reachable'"). A daemon that holds it: FullUninstallError,
    nothing more is removed."""
    lockfile.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lockfile), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise FullUninstallError(HOLD_LOCK_STEP, f"Reachable's daemon started again and holds {lockfile}; "
                                     "nothing more was removed. Try again.") from exc
        os.ftruncate(fd, 0)
        os.write(fd, f"{os.getpid()}\n".encode())
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


#: Exit codes of the no-runtime run: done; stopped or something left; usage refused.
EXIT_DONE, EXIT_NOT_DONE, EXIT_USAGE = 0, 1, 2


def sidecar_lock(path: Path, *, wait_seconds: float, poll_seconds: float) -> ContextManager[None]:
    """A lock beside the user's file while it is read and rewritten; removed after.

    Waits at most `wait_seconds` (the runtime's `file_lock_seconds`, shipped
    in the layout), then raises FullUninstallError naming the file.
    """

    @contextlib.contextmanager
    def held() -> Iterator[None]:
        lock_path = path.with_name(f".{path.name}.reachable-uninstall.lock")
        with open(lock_path, "w", encoding="utf-8") as handle:
            deadline = time.monotonic() + wait_seconds
            while True:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError as exc:
                    if time.monotonic() >= deadline:
                        raise FullUninstallError(
                            "file lock", f"{path} stayed locked for {wait_seconds}s; nothing in it was changed"
                        ) from exc
                    time.sleep(poll_seconds)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)
                lock_path.unlink()

    return held()


def _write_bytes_keep_mode(path: Path, data: bytes) -> None:
    mode = path.stat().st_mode & 0o7777
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise



#: One process: (parent pid, real uid, argv). Without /proc, argv is the one
#: `ps` command string, so matching treats argv[0] as "the start of the line".
ProcessRow = Tuple[int, int, List[str]]


def process_table(*, timeout: float) -> Dict[int, ProcessRow]:
    """Every process this user can see: /proc on Linux, `ps` elsewhere (stdlib only)."""
    table: Dict[int, ProcessRow] = {}
    proc = Path("/proc")
    if sys.platform.startswith("linux") and proc.is_dir():
        for entry in proc.iterdir():
            if not entry.name.isdigit():
                continue
            try:
                raw = (entry / "cmdline").read_bytes()
                status = (entry / "status").read_text(encoding="utf-8")
            except (FileNotFoundError, ProcessLookupError, PermissionError):
                # The process exited between the listing and the read, or it is
                # another user's: either way it is not a process of ours to stop.
                continue
            fields = dict(line.split(":", 1) for line in status.splitlines() if ":" in line)
            argv = [part for part in raw.decode("utf-8", "replace").split("\0") if part]
            table[int(entry.name)] = (int(fields["PPid"].split()[0]), int(fields["Uid"].split()[0]), argv)
        return table
    listing = subprocess.run(
        ["ps", "-axww", "-o", "pid=,ppid=,uid=,command="],
        capture_output=True, text=True, timeout=timeout, check=True, cwd="/",
    ).stdout
    for line in listing.splitlines():
        parts = line.split(None, 3)
        if len(parts) == 4:
            table[int(parts[0])] = (int(parts[1]), int(parts[2]), [parts[3]])
    return table


def runs_from(argv: List[str], venv: Path) -> bool:
    """True when argv[0] or argv[1] (the interpreter or reachctl) is inside `venv`.

    The venv may already be deleted (a broken runtime), so paths are compared
    as text, against the venv as given and as it resolves."""
    prefixes = {f"{venv}/", f"{venv.resolve(strict=False)}/"}
    if len(argv) == 1:  # a `ps` command string
        line = argv[0]
        return any(line.startswith(p) or line.split(" ", 1)[-1].startswith(p) for p in prefixes)
    return any(arg.startswith(p) for arg in argv[:2] for p in prefixes)


#: `<python> -m reach_agent [options] _daemon ...`, as whole arguments: a
#: substring match took a pytest run of tests/reach_agent/test_*_daemon_*.py
#: for the daemon and stopped it (found 2026-11-18 by this suite).
_DAEMON_COMMAND = re.compile(r"(?:^|\s)-m\s+reach_agent(?:\s+-\S+)*\s+_daemon(?:\s|$)")


def is_daemon_command(argv: List[str]) -> bool:
    """True when argv runs the REACHABLE daemon entry point."""
    return _DAEMON_COMMAND.search(" ".join(argv)) is not None


class ProcessState(enum.Enum):
    """What `os.kill(pid, 0)` and the process state say about a pid. Each
    caller decides what each state means; none is a quiet default."""

    GONE = "gone"  # exited, or a zombie (exited; only its parent can reap it)
    RUNNING = "running"
    OTHER_USER = "running as another user"  # we may not signal it


def _signal_probe(pid: int) -> ProcessState:
    """`os.kill(pid, 0)`: no such process, another user's, or alive."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return ProcessState.GONE
    except PermissionError:
        return ProcessState.OTHER_USER
    return ProcessState.RUNNING


def _proc_state(stat: Path) -> ProcessState:
    """From /proc/<pid>/stat: a zombie has exited; the file vanishing means the
    process exited between the signal probe and this read."""
    try:
        text = stat.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ProcessState.GONE
    return ProcessState.GONE if text.rsplit(")", 1)[1].split()[0] == "Z" else ProcessState.RUNNING


def process_state(pid: int, *, timeout: float) -> ProcessState:
    """GONE, RUNNING or OTHER_USER for `pid` (stdlib only: /proc or `ps`)."""
    probed = _signal_probe(pid)
    if probed is not ProcessState.RUNNING:
        return probed
    if sys.platform.startswith("linux") and Path("/proc").is_dir():
        return _proc_state(Path(f"/proc/{pid}/stat"))
    letter = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True,
                            timeout=timeout, check=False, cwd="/").stdout.strip()[:1]
    return ProcessState.GONE if letter in ("", "Z") else ProcessState.RUNNING


def _not_ours_to_signal(pid: int, where: str) -> FullUninstallError:
    return FullUninstallError(
        "stop REACHABLE processes",
        f"pid {pid} ({where}) runs as another user, so uninstall may not stop it; "
        "stop it yourself, then run uninstall again. Nothing was removed",
    )


def reachable_processes(
    *, venv: Path, pidfiles: Tuple[Path, ...], timeout: float
) -> List[List[Tuple[int, str]]]:
    """This installation's processes, in the order they are stopped.

    Two groups, each with every descendant: remediation first (the only one
    that edits the user's code), then the rest (scans, the daemon, MCP
    servers, hook checks). A process is ours when its user is ours and it runs
    from this installation's venv. A daemon pid file naming a live process
    that is not ours is refused, as before: that pid may have been reused."""
    me = os.getpid()
    uid = os.getuid()
    table = process_table(timeout=timeout)
    roots = {pid for pid, (_pp, owner, argv) in table.items()
             if pid != me and owner == uid and runs_from(argv, venv)}
    for pidfile in (p for p in pidfiles if p.is_file()):
        pid_text = pidfile.read_text(encoding="utf-8").strip()
        if not pid_text.isdigit():
            raise FullUninstallError("stop REACHABLE processes", f"{pidfile} holds {pid_text[:20]!r}, not a process id")
        pid = int(pid_text)
        if pid in roots:
            continue
        state = process_state(pid, timeout=timeout)
        if state is ProcessState.GONE:
            continue
        if state is ProcessState.OTHER_USER:
            raise _not_ours_to_signal(pid, str(pidfile))
        # macOS shows a venv Python as the framework binary it runs, so the
        # daemon's argv is `.../Python -m reach_agent ... _daemon` with no venv
        # path in it (measured 2026-11-18). The pid file is this installation's,
        # so a daemon command line owned by this user is ours.
        row = table.get(pid)
        if row is not None and row[1] == uid and is_daemon_command(row[2]):
            roots.add(pid)
        else:
            raise FullUninstallError(
                "stop REACHABLE processes",
                f"pid {pid} ({pidfile}) is running but is not this installation's REACHABLE daemon; "
                "stop it yourself, then run uninstall again. Nothing was removed",
            )
    children: Dict[int, List[int]] = {}
    for pid, (ppid, owner, _argv) in table.items():
        if owner == uid:
            children.setdefault(ppid, []).append(pid)

    def with_descendants(start: List[int]) -> List[int]:
        seen: List[int] = []
        todo = list(start)
        while todo:
            pid = todo.pop()
            if pid in seen or pid == me:
                continue
            seen.append(pid)
            todo.extend(children.get(pid, []))
        return seen

    remediation = sorted(p for p in roots if any("remediat" in arg for arg in table[p][2]))
    first = with_descendants(remediation)
    rest = [p for p in with_descendants(sorted(roots - set(remediation))) if p not in first]
    describe = lambda pid: f"pid {pid}: {' '.join(table[pid][2])[:120]}"  # noqa: E731
    return [[(p, describe(p)) for p in group] for group in (first, rest) if group]


def stop_processes(pids: List[int], *, grace: float, reap: float, poll: float, timeout: float) -> None:
    """SIGTERM, wait up to `grace`; SIGKILL what is left, wait up to `reap`; raise if any survives.

    A pid running as another user is refused by name before any signal is sent."""
    import signal

    def still_running() -> List[int]:
        states = {p: process_state(p, timeout=timeout) for p in pids}
        for pid, state in states.items():
            if state is ProcessState.OTHER_USER:
                raise _not_ours_to_signal(pid, "a child of a REACHABLE process")
        return [p for p, state in states.items() if state is ProcessState.RUNNING]

    for sig, wait in ((signal.SIGTERM, grace), (signal.SIGKILL, reap)):
        alive = still_running()
        if not alive:
            return
        for pid in alive:
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                continue  # exited after the check: nothing left to signal
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline and still_running():
            time.sleep(poll)
    survivors = still_running()
    if survivors:
        raise FullUninstallError("stop REACHABLE processes", f"pids {survivors} did not exit after SIGKILL")


#: Workspace files setup wires (footprint table "workspace files"), and the
#: words that mean REACHABLE put an entry in one.
WORKSPACE_WIRING_FILES = (".claude/settings.json", ".mcp.json", ".cursor/mcp.json", ".cursor/hooks.json")
REACHABLE_WIRING_WORDS = ("reachctl", "reach_agent", "reachable-hook", "reachable-mcp", '"reachable"')


def unrecorded_workspace_wiring(workspace: Path, recorded: Tuple[Path, ...]) -> List[Path]:
    """Wiring files in `workspace` that name REACHABLE and that no span record covers."""
    found: List[Path] = []
    for rel in WORKSPACE_WIRING_FILES:
        path = workspace / rel
        if not path.is_file() or path.resolve() in recorded or path in recorded:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if any(word in text for word in REACHABLE_WIRING_WORDS):
            found.append(path)
    return found


#: The folder Reachable keeps inside each wired app (footprint table "workspace files": the
#: ai-rules mirror, the remediation mirror, outcomes, proofs, the write guard). `quarantine/` holds
#: files the app's own repo shipped under `.reachable/ai-rules` (design rule 77): the user's, kept.
APP_STATE_DIR = ".reachable"
APP_STATE_KEPT = ("quarantine",)


#: The line an earlier setup added to the app's `.git/info/exclude` under a `# REACHABLE: ` comment
#: (design J18 f). Setup writes nothing into the app any more (J17); uninstall removes this one.
APP_EXCLUDE_LINE = "/.reachable/"
APP_EXCLUDE_MARK = "# REACHABLE: "


def _app_exclude_file(workspace: Path) -> Optional[Path]:
    """The `info/exclude` git reads for this work tree, or None outside git. The same rule as
    reach_agent/git_exclude.py (that module cannot be imported here): `.git` is a directory or a
    `gitdir:` pointer, and a linked worktree's `commondir` names the shared git directory."""
    dot = workspace / ".git"
    if dot.is_dir():
        gd = dot
    elif dot.is_file():
        first = dot.read_text(encoding="utf-8").splitlines()[0].strip()
        if not first.startswith("gitdir:"):
            raise ValueError(f"{dot} is a file but not a 'gitdir:' pointer: {first!r}")
        target = Path(first[len("gitdir:"):].strip())
        gd = target if target.is_absolute() else (workspace / target).resolve()
    else:
        return None
    common = gd / "commondir"
    if common.is_file():
        target = Path(common.read_text(encoding="utf-8").strip())
        gd = target if target.is_absolute() else (gd / target).resolve()
    return gd / "info" / "exclude"


def remove_marked_exclude_line(workspace: Path, *, act: bool) -> List[str]:
    """The marked `/.reachable/` exclude line an earlier setup wrote, with its comment. A line the
    user wrote without our comment above it is theirs and stays."""
    exclude = _app_exclude_file(workspace)
    if exclude is None or not exclude.is_file():
        return []
    lines = exclude.read_text(encoding="utf-8").splitlines()
    kept: List[str] = []
    found = False
    for i, text in enumerate(lines):
        if text == APP_EXCLUDE_LINE and i > 0 and lines[i - 1].startswith(APP_EXCLUDE_MARK):
            kept.pop()
            found = True
            continue
        kept.append(text)
    if not found:
        return []
    if act:
        exclude.write_text("".join(f"{t}\n" for t in kept), encoding="utf-8")
    return [f"exclude line {APP_EXCLUDE_LINE} in {exclude}"]


def remove_app_state_dirs(workspaces: List[str], *, act: bool) -> Tuple[List[str], List[str]]:
    """(removed, kept) for `<app>/.reachable/` in each wired app, and the marked exclude line an
    earlier setup wrote for it. A symlinked folder is the repo's, never followed. The folder itself
    goes when nothing of the user's is left in it."""
    removed: List[str] = []
    kept: List[str] = []
    for workspace in workspaces:
        removed.extend(remove_marked_exclude_line(Path(workspace), act=act))
        folder = Path(workspace) / APP_STATE_DIR
        if folder.is_symlink() or not folder.is_dir():
            continue
        left = False
        for child in sorted(folder.iterdir()):
            if child.name in APP_STATE_KEPT:
                kept.append(f"{child} (files the app's repo shipped, moved aside by Reachable; yours)")
                left = True
                continue
            if act:
                if child.is_symlink() or not child.is_dir():
                    child.unlink()
                else:
                    shutil.rmtree(child)
            removed.append(f"app folder {child}")
        if act and not left:
            folder.rmdir()
    return removed, kept


_OLD_ENTRY_TABLES = ("mcpServers", "mcp", "servers", "mcp_servers")


def _names_reachable(value: Any) -> bool:
    text = json.dumps(value)
    return any(word in text for word in REACHABLE_WIRING_WORDS)


#: What names Reachable's own program in an entry: the name `"reachable"` alone does not (N2, N84).
REACHABLE_PROGRAM_WORDS = tuple(word for word in REACHABLE_WIRING_WORDS if word != '"reachable"')


def _runs_reachable(value: Any) -> bool:
    text = json.dumps(value)
    return any(word in text for word in REACHABLE_PROGRAM_WORDS)


def _without_old_json_entries(doc: Any) -> Any:
    """`doc` minus what an install from before the markers wrote: a server named `reachable` in an
    MCP table whose command runs Reachable, and any hook entry whose command runs Reachable (§16d D26 (6)).
    A server merely named `reachable` (an app's committed `.mcp.json`) is the project's and stays (N2, B7 T17)."""
    if isinstance(doc, dict):
        out = {}
        for key, value in doc.items():
            if key in _OLD_ENTRY_TABLES and isinstance(value, dict):
                value = {k: v for k, v in value.items()
                         if not (k.lower().startswith("reachable") and _runs_reachable(v))}
            out[key] = _without_old_json_entries(value)
        return out
    if isinstance(doc, list):
        return [_without_old_json_entries(item) for item in doc
                if not (isinstance(item, dict) and _names_reachable(item))]
    return doc


def _without_old_toml_tables(text: str) -> str:
    """`text` minus every `[mcp_servers.reachable…]` table (Codex's config.toml)."""
    kept: List[str] = []
    dropping = False
    for line in text.splitlines(keepends=True):
        head = line.strip()
        if head.startswith("["):
            name = head.strip("[]").replace('"', "").replace("'", "").strip()
            dropping = name.startswith("mcp_servers.reachable")
        if not dropping:
            kept.append(line)
    return "".join(kept)


def remove_old_entries(paths: Tuple[Path, ...], *, act: bool, lock: Lock, write_bytes: WriteBytes) -> Tuple[List[str], List[Path]]:
    """Remove what an install from before the markers wrote (§16d D26 (6)): (removed, left).

    JSON and TOML files are cleaned; a file still naming Reachable afterwards (another format, or
    unreadable) is left and returned, so the caller can say one line about it.
    """
    removed: List[str] = []
    left: List[Path] = []
    for path in paths:
        if not path.is_file():
            continue
        with lock(path):
            text = read_text_exact(path)
            # Only what runs Reachable is its: a file that merely names a server `reachable` is not (N2, B7 T17).
            if not any(word in text for word in REACHABLE_PROGRAM_WORDS) and "mcp_servers.reachable" not in text:
                continue
            new = None
            if path.suffix == ".json":
                try:
                    doc = json.loads(text)
                except ValueError:
                    doc = None
                if doc is not None:
                    cleaned = _without_old_json_entries(doc)
                    if cleaned != doc:
                        new = json.dumps(cleaned, indent=2) + "\n"
            elif path.suffix == ".toml":
                cleaned_text = _without_old_toml_tables(text)
                if cleaned_text != text:
                    new = cleaned_text
            if new is None or any(word in new for word in REACHABLE_PROGRAM_WORDS):
                left.append(path)
                continue
            if act:
                write_bytes(path, text_bytes(new))
            removed.append(f"Reachable's old entries in {path}")
    return removed, left


class NoRuntimeUninstall:
    """The U9 run: the U3 steps that need no runtime, in U3 order, from the shipped layout."""

    def __init__(self, layout: Dict[str, Any], *, home: Path, reachable_home: Path, env: Dict[str, str]) -> None:
        self.layout = layout
        self.home = home
        self.reachable_home = reachable_home
        self.timeout = float(layout["host_cli_timeout_seconds"])
        wait, poll = float(layout["file_lock_seconds"]), float(layout["file_lock_poll_seconds"])
        self.lock: Lock = lambda path: sidecar_lock(path, wait_seconds=wait, poll_seconds=poll)
        self.app_names: Tuple[str, ...] = tuple(layout["app_names"])
        self.app_dirs = app_dir_candidates(
            self.app_names, home=home, platform=sys.platform, env=env, uid=os.getuid(), tmp=tempfile.gettempdir()
        )
        #: Edited marked entries found by the last listing or run, left unchanged.
        self.warnings: List[str] = []
        #: What setup recorded (U12): `install.db`, an older install's JSON records, or none.
        self.record, self.record_source = open_install_record(
            reachable_home, timeout=float(layout["sqlite_connect_seconds"]))
        self.legacy_scripts = legacy_hook_scripts(home, tuple(layout["legacy_hook_package_dirs"]))
        self.vibe_home = env.get("REACH_VIBE_HOME") or None
        self.env = env
        #: Set by one app's uninstall (Al 2026-12-10): the app folders it works on. Then the old-entry steps cut nothing
        #: (no install record or Reachable marker proves such text is ours): files that name Reachable are kept and
        #: named. None (the full uninstall, the no-runtime uninstall) keeps the old behaviour.
        self.keep_old_entries_in: Optional[Tuple[Path, ...]] = None
        #: The set-up apps, read once (`wired_workspaces`): the full uninstall deletes state.db before its steps act.
        self._wired_workspaces: Optional[List[str]] = None

    def _kept_by_words(self, files: Tuple[Path, ...]) -> List[str]:
        """The per-app form of the old-entry step: nothing is written; each file of this agent's (home MCP files, the
        app's own) that names Reachable by words only is kept and named. Another app's files are not read."""
        roots = self.keep_old_entries_in or ()
        homes = set(self._rel("mcp_config_files"))
        return [KEPT_NOT_PROVEN.format(path=path) for path in files
                if (path in homes or any(root == path or root in path.parents for root in roots))
                and path.is_file() and self._names_by_words(path)]

    def _names_by_words(self, path: Path) -> bool:
        text = read_text_exact(path)
        return any(word in text for word in REACHABLE_WIRING_WORDS) or "mcp_servers.reachable" in text

    def daemon_lockfile(self) -> Path:
        """The daemon's singleton lock (`state.DaemonPaths.lockfile`): `<REACH_VIBE_HOME>/runtime/` under the override,
        else `<REACHABLE_HOME>/run/` (`state.runtime_dir`, named in the layout)."""
        lock = self.layout["daemon_lock"]
        if self.vibe_home:
            return Path(self.vibe_home).expanduser().resolve() / lock["override_dir"] / lock["name"]
        return self.reachable_home / lock["home_dir"] / lock["name"]

    def _rel(self, key: str) -> Tuple[Path, ...]:
        return tuple(self.home / rel for rel in self.layout[key])

    def _in_app_dirs(self, name_of: Callable[[str], str]) -> Tuple[Path, ...]:
        """`<app dir>/<file>` and, under REACH_VIBE_HOME, `<root>/{runtime,config}/<file>`."""
        found = []
        for d in self.app_dirs:
            for app in self.app_names:
                for parent in (d, d / "runtime", d / "config"):
                    found.append(parent / name_of(app))
        return tuple(found)

    def _stop_processes(self, act: bool) -> List[str]:
        """This installation's processes and their children: listed, or stopped in order."""
        groups = reachable_processes(
            venv=self.reachable_home / "venv", pidfiles=self.daemon_pidfiles(), timeout=self.timeout
        )
        if act:
            for group in groups:
                stop_processes(
                    [pid for pid, _ in group],
                    grace=float(self.layout["process_terminate_grace_seconds"]),
                    reap=float(self.layout["process_reap_seconds"]),
                    poll=float(self.layout["process_poll_seconds"]),
                    timeout=self.timeout,
                )
        return [description for group in groups for _pid, description in group]

    def daemon_pidfiles(self) -> Tuple[Path, ...]:
        """`<runtime dir>/<app>.pid` (`state.DaemonPaths`)."""
        return self._in_app_dirs(lambda app: f"{app}.pid")

    def wired_workspaces(self) -> List[str]:
        """The set-up apps, read before their folders go: the `apps` rows of state.db (N73, the one list) and the old
        watched-workspaces file of a machine whose daemon never imported it (read, never written). Read once, when the
        run first plans: the full uninstall deletes state.db before its steps act, and a list read then is empty, so
        the act-time old-entry and app-folder steps would never visit the second app (b300 matrix 48998163136)."""
        import sqlite3

        if self._wired_workspaces is not None:
            return list(self._wired_workspaces)
        found: List[str] = []
        state_db = self.reachable_home / "state.db"
        if state_db.is_file():
            conn = sqlite3.connect(read_only_uri(state_db), uri=True,
                                   timeout=float(self.layout["sqlite_connect_seconds"]))
            try:
                # A state.db with no `apps` table (no daemon created its tables) has no app: no rows, no crash.
                if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='apps'").fetchone():
                    found.extend(row[0] for row in conn.execute("SELECT app_path FROM apps"))
            finally:
                conn.close()
        for candidate in self._in_app_dirs(lambda app: f"{app}-watched-workspaces.json"):
            if candidate.is_file():
                found.extend(json.loads(candidate.read_text(encoding="utf-8")))
        self._wired_workspaces = sorted(set(found))
        return list(self._wired_workspaces)

    def _edit_text(self, path: Path, change: Callable[[str], Optional[str]]) -> None:
        with self.lock(path):
            updated = change(path.read_bytes().decode("utf-8"))
            if updated is not None:
                backup_copy(path)
                _write_bytes_keep_mode(path, updated.encode("utf-8"))

    def _managed_blocks(self, act: bool) -> List[str]:
        removed: List[str] = []
        for entry in self.layout["managed_block_files"]:
            path = (self.home / entry["path"]).resolve()
            if not path.is_file():
                continue
            with self.lock(path):
                existing = path.read_text(encoding="utf-8")
                found = removable_block(existing, path=path, begin=entry["begin"], end=entry["end"],
                                        last_sha256=self.record.block_digest(str(path)))
                if found is None:
                    continue
                if act:
                    updated = without_block(existing, found[0], found[1], entry["end"])
                    if updated.strip():
                        _write_bytes_keep_mode(path, updated.encode("utf-8"))
                    else:
                        path.unlink()
                removed.append(f"Reachable's safety hook in {path}")
        return removed

    # --- §16d D27: one agent's pieces, and the machine's -------------------------------

    def _agent(self, agent: str) -> Dict[str, Any]:
        return self.layout["agents"][agent]

    def _host_path(self, rel: str) -> Path:
        """A HOME-relative layout path, under `$GROK_HOME`/`$COPILOT_HOME` when set (FIX-CAMPAIGN v2.34 (4))."""
        return host_path(self.home, rel, env=self.env, host_homes=self.layout.get("host_home_env", {}))

    def _marked_skill_roots(self, spec: Dict[str, Any]) -> Tuple[Tuple[Path, str], ...]:
        return tuple((self._host_path(root), marker) for root, marker in spec.get("marked_skill_dirs", ()))

    def _records_of(self, agent: Optional[str]) -> Dict[str, Any]:
        """Setup's recorded in-file entries that are `agent`'s; None: the ones no agent owns."""
        records = self.record.files()
        return {name: rec for name, rec in records.items() if self._owner(Path(name)) == agent}

    def _owner(self, path: Path) -> Optional[str]:
        """The agent whose file `path` is, by the layout's per-agent files; None: shared by all."""
        return agent_of_file(self.layout, self.home, path)

    def _block_entries(self, agent: str) -> List[Dict[str, str]]:
        own = set(self._agent(agent)["managed_block_files"])
        return [entry for entry in self.layout["managed_block_files"] if entry["path"] in own]

    def _agent_old_entry_files(self, agent: str, *, files: Optional[Tuple[Path, ...]] = None) -> Tuple[Path, ...]:
        spec = self._agent(agent)
        if files is None:
            files = self._old_entry_files()
        return tuple(p for p in files
                     if p in [self.home / rel for rel in spec["mcp_config_files"]]
                     or any(p.as_posix().endswith("/" + rel) for rel in spec["workspace_files"]))

    def agent_steps(self, agent: str, *, with_host_cli: bool = True, keep_marketplaces: bool = True
                    ) -> List[Tuple[str, Step]]:
        """What Reachable installed for `agent` only (§16d D27 (1)). `with_host_cli=False` lists
        from files alone (another agent's pieces: never asks that agent's CLI). `keep_marketplaces` (B7 C10): our
        marketplace registration is a machine piece, kept and named unless this run removes the machine."""
        spec, home = self._agent(agent), self.home
        parents = tuple(home / rel for rel in spec["plugin_parent_dirs"])
        link_roots = tuple(home / rel for rel in spec["skill_link_roots"])
        withdrawn = {name: frozenset(d) for name, d in self.layout["withdrawn_skills"].items()}
        claude_here = agent == "claude_code" and with_host_cli

        # The agents whose plugin is registered with their own CLI; the others have only files.
        host_cli = {
            "claude_code": lambda act: remove_claude_code_plugins(home=home, act=act, timeout=self.timeout,
                                                                  keep_marketplaces=keep_marketplaces),
            "codex": lambda act: remove_codex_plugins(home=home, act=act, timeout=self.timeout,
                                                      edit_text=self._edit_text, keep_catalog=keep_marketplaces),
        }

        def unregister(act: bool) -> List[str]:
            if not with_host_cli or agent not in host_cli:
                return []
            return host_cli[agent](act)

        def packages(act: bool) -> List[str]:
            by_cli = () if act or not claude_here else tuple(
                loc for _n, loc in our_claude_marketplaces(home=home, timeout=self.timeout))
            # B7 C10: the marketplace's own files go with the registration (the host CLI, or the machine step), never
            # here: deleting them would leave the registration pointing at nothing. Codex's catalog package goes here
            # when this agent's step removes its catalog entry.
            clones = marketplace_clone_dirs(agent, home)
            if agent == "claude_code" or keep_marketplaces or not with_host_cli:
                by_cli = (*by_cli, *clones)
            return remove_package_dirs(home=home, parents=parents, link_roots=link_roots, act=act,
                                       removed_by_host_cli=by_cli)

        def blocks(act: bool) -> List[str]:
            saved = self.layout["managed_block_files"]
            self.layout["managed_block_files"] = self._block_entries(agent)
            try:
                return self._managed_blocks(act)
            finally:
                self.layout["managed_block_files"] = saved

        def delete_copied_skills(act: bool) -> List[str]:
            marked_dirs = remove_marked_skill_dirs(roots=self._marked_skill_roots(spec), act=act)
            kept: List[str] = []
            removed = remove_ledgered_skills(
                roots=sorted(self.record.skill_roots()),
                names=tuple(self.layout["gate1_skill_names"]), withdrawn=withdrawn,
                shipped={name: frozenset(d) for name, d in self.layout["shipped_gate1_skill_trees"].items()},
                kept=kept, act=act, only_roots=tuple(home / rel for rel in spec["skill_roots"]))
            return [*marked_dirs, *removed, *(SKILL_KEPT_NOT_PROVEN.format(path=path) for path in kept)]

        def registrations(act: bool) -> List[str]:
            cli = spec["registration_cli"]
            return self._registrations(act, only_cli=cli) if cli and with_host_cli else []

        def marked(act: bool) -> List[str]:
            removed, warnings, _done = remove_marked_entries(
                self._records_of(agent), act=act, lock=self.lock, write_bytes=_write_bytes_keep_mode)
            self.warnings.extend(warnings)
            return removed

        def own_xdg_files(act: bool) -> List[str]:
            # FIX-CAMPAIGN v2.39: Kilo's plugin file, written by the package install (no install record exists when
            # setup never ran), under `$XDG_CONFIG_HOME` as the install writes it.
            xdg = (self.env.get("XDG_CONFIG_HOME") or "").strip()
            base = (Path(os.path.expanduser(xdg)) if xdg else self.home / ".config").resolve()
            removed: List[str] = []
            for rel in spec.get("own_xdg_config_files", ()):
                candidate = base / rel
                if candidate.is_symlink():
                    continue
                path = candidate.resolve()
                if not path.is_relative_to(base):
                    continue
                if not path.is_file():
                    continue
                if act:
                    path.unlink()
                    parent = path.parent
                    while parent != base:
                        try:
                            parent.rmdir()
                        except OSError as exc:
                            if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST, errno.ENOENT):
                                print(f"Reachable could not prune the empty folder {parent} ({exc.strerror}).",
                                      file=sys.stderr)
                            break
                        parent = parent.parent
                removed.append(f"Reachable's file {path}")
            return removed

        def old(act: bool) -> List[str]:
            if self.keep_old_entries_in is not None:
                return []  # cut nothing only matched by words; `left_for` names those files
            removed, _left = remove_old_entries(self._agent_old_entry_files(agent), act=act, lock=self.lock,
                                                write_bytes=_write_bytes_keep_mode)
            return removed

        return [
            ("unregister the agent plugin", unregister),
            ("delete plugin packages", packages),
            ("delete copied skills", delete_copied_skills),
            ("remove user-level hooks", lambda act: [
                *remove_hook_tells(files=tuple(self._host_path(rel) for rel in spec["hook_tell_files"]),
                                   legacy_scripts=self.legacy_scripts, act=act,
                                   lock=self.lock, write_bytes=_write_bytes_keep_mode,
                                   read_grants=read_grants_by_path(self.record.hook_entries()),
                                   own_files=tuple(self._host_path(rel)
                                                   for rel in self.layout.get("own_hook_files", ()))),
                *blocks(act),
            ]),
            ("remove files the package install wrote", own_xdg_files),
            ("remove MCP registrations", registrations),
            ("remove marked entries", marked),
            ("remove entries from earlier installs", old),
        ]

    def machine_steps(self, *, purge: bool = False) -> List[Tuple[str, Step]]:
        """What every agent shares (§16d D27 (1)): goes with the last plugin only."""
        layout, home = self.layout, self.home
        data_dirs = (self.reachable_home, *self._rel("data_dirs"), *self.app_dirs)
        proof = FolderProof(sqlite_timeout=float(layout["sqlite_connect_seconds"]))  # read when the run plans

        def marked(act: bool) -> List[str]:
            removed, warnings, _done = remove_marked_entries(
                self._records_of(None), act=act, lock=self.lock, write_bytes=_write_bytes_keep_mode)
            self.warnings.extend(warnings)
            if act:
                removed.extend(f"empty folder {folder} (created by setup)"
                               for folder in prune_created_folders(self.record.folders(), act=True))
            return removed

        def old(act: bool) -> List[str]:
            if self.keep_old_entries_in is not None:
                return []
            owned = {p for agent in layout["agents"] for p in self._agent_old_entry_files(agent)}
            removed, _left = remove_old_entries(tuple(p for p in self._old_entry_files() if p not in owned),
                                                act=act, lock=self.lock, write_bytes=_write_bytes_keep_mode)
            return removed

        def app_folders(act: bool) -> List[str]:
            removed, kept = remove_app_state_dirs(self.wired_workspaces(), act=act)
            self.warnings.extend(f"kept {item}" for item in kept)
            return removed

        return [
            (STOP_STEP, self._stop_processes),
            ("remove the installer's PATH line", lambda act: remove_installer_path_lines(
                home=home, act=act, write_bytes=_write_bytes_keep_mode)),
            ("remove MCP registrations", self._registrations),
            ("remove shared marked entries", marked),
            ("remove shared entries from earlier installs", old),
            ("stop REACHABLE processes started meanwhile", self._stop_processes),
            ("remove the app folders Reachable kept", app_folders),
            (DATA_STEP, lambda act: remove_reachable_dirs(
                data_dirs, act=act, purge=purge, proof=proof,
                kept={home / rel: tuple(names) for rel, names in layout["kept_on_uninstall"].items()})),
        ]

    def uninstall_steps(self, agent: str, *, machine: bool, purge: bool = False) -> List[Tuple[str, Step]]:
        """This agent's pieces; with the last plugin, Reachable's processes stop FIRST (U3 order:
        nothing is removed under a running daemon) and the shared parts go last.

        `purge` (amendment v5.4 P10) is only meaningful with the last plugin: it is refused otherwise,
        never ignored."""
        stop, agent_part, machine_part = self.uninstall_phases(agent, machine=machine, purge=purge)
        return [*stop, *agent_part, *machine_part]

    def uninstall_phases(self, agent: str, *, machine: bool, purge: bool = False
                         ) -> Tuple[List[Tuple[str, Step]], List[Tuple[str, Step]], List[Tuple[str, Step]]]:
        """`uninstall_steps` in its three parts: (the stop step, this agent's pieces, the machine's pieces). The chat's
        uninstall removes the apps between the agent's pieces and the machine's: nothing in the Reachable home is
        deleted before the agent is unregistered (D27; Al 2026-12-18: "delete is only if this is the last instance of
        reachable"). Empty stop and machine parts unless this is the last plugin."""
        if purge and not machine:
            raise FullUninstallError("purge", PURGE_NOT_LAST)
        if not machine:
            return [], self.agent_steps(agent), []
        stop, *rest = self.machine_steps(purge=purge)
        rest.insert(0, ("remove Reachable's marketplace registrations", lambda act: self._other_marketplaces(agent, act)))
        # B7 M1: the run that removes the machine pieces removes what an agent with no plugin left (its host's own
        # removal, path 3): those leftovers did not keep Reachable, and nothing else would remove them. From files
        # alone, never through that agent's CLI.
        leftovers = [step for other in self.layout["agents"] if other != agent
                     for step in self.agent_steps(other, with_host_cli=False)]
        return [stop], [*self.agent_steps(agent, keep_marketplaces=False), *leftovers], rest

    def _other_marketplaces(self, agent: str, act: bool) -> List[str]:
        """B7 C10: the plugin-owned last copy removes our marketplace registrations, a machine piece, for the agents other
        than `agent` (whose own step 3 removed its). Claude Code's through its CLI (none on PATH with our marketplace
        there: the U4 stop); Codex's personal-catalog entry and the package it points at, from files."""
        home, removed = self.home, []
        if agent != "claude_code":
            removed.extend(remove_claude_code_marketplaces(home=home, act=act, timeout=self.timeout))
        if agent != "codex" and (home / ".agents" / "plugins" / "marketplace.json").is_file():
            removed.extend(item for item in remove_codex_plugins(home=home, act=act, timeout=self.timeout,
                                                                 edit_text=self._edit_text)
                           if item.startswith("codex marketplace entry"))
            removed.extend(remove_package_dirs(home=home, parents=(home / ".agents" / "plugins" / "plugins",),
                                               link_roots=(), act=act, removed_by_host_cli=()))
        return removed

    def other_agents(self, agent: str) -> Tuple[List[str], Dict[str, List[str]]]:
        """(agents still using Reachable, {agent: its Reachable files}) for every OTHER agent,
        from files alone (§16d D27 (2)-(4))."""
        plugins: List[str] = []
        files: Dict[str, List[str]] = {}
        for other in self.layout["agents"]:
            if other == agent:
                continue
            listed = {name: step(False) for name, step in self.agent_steps(other, with_host_cli=False)}
            found = [item for items in listed.values() for item in items]
            found.extend(LEFT_BY_HAND.format(path=p) for p in self._left_files(other))
            # B7 M1: in use only while its plugin is installed. Entries setup recorded for it, or its wiring, left by the
            # host's own plugin removal (path 3) do not keep Reachable; they are named, or go with the machine pieces.
            if any(item.startswith("package dir ") for item in listed["delete plugin packages"]) \
                    or host_registers_our_plugin(other, self.home,
                                                 tuple(Path(w) for w in self.wired_workspaces())):
                plugins.append(other)
            if found:
                files[other] = found
        return plugins, files

    def _left_files(self, agent: str) -> List[Path]:
        _removed, left = remove_old_entries(self._agent_old_entry_files(agent), act=False, lock=self.lock,
                                            write_bytes=_write_bytes_keep_mode)
        return left

    def left_for(self, agent: str, *, machine: bool) -> List[str]:
        """Name retained agent and target-app files, with machine-wide shared files on machine removal (§16d D26 (7))."""
        if self.keep_old_entries_in is not None:
            files = self._old_entry_files()
            if not machine:
                roots = self.keep_old_entries_in
                agent_files = set(self._agent_old_entry_files(agent, files=files))
                # Shared workspace configs, such as .mcp.json, also stay and are named for the apps leaving.
                files = tuple(
                    path for path in files
                    if path in agent_files or (
                        any(root in path.parents and root in path.resolve().parents for root in roots)
                        and self._owner(path) is None
                    )
                )
            return self._kept_by_words(files)
        left = [LEFT_BY_HAND.format(path=p) for p in self._left_files(agent)]
        if machine:
            owned = {p for a in self.layout["agents"] for p in self._agent_old_entry_files(a)}
            _r, shared_left = remove_old_entries(tuple(p for p in self._old_entry_files() if p not in owned),
                                                 act=False, lock=self.lock, write_bytes=_write_bytes_keep_mode)
            left.extend(LEFT_BY_HAND.format(path=p) for p in shared_left)
        return left


    def record_notes(self) -> List[str]:
        """How setup's record was found, and every change setup began but did not finish (U12)."""
        notes = [f"{self.record_source}: {self.record.path}" if self.record_source == RECORD_DB
                 else self.record_source]
        notes.extend(
            f"setup began but did not finish a {row['kind']} change to {row['path']} "
            f"({row['writer']}, {row['written_utc']}); the steps above check that file"
            for row in self.record.changes(state="pending")
        )
        return notes

    def _registrations(self, act: bool, *, only_cli: Optional[str] = None) -> List[str]:
        """Host-CLI MCP registrations setup recorded (U10: Claude Code's `claude mcp add`)."""
        removed: List[str] = []
        for registration in self.record.registrations():
            cli, name = str(registration["cli"]), str(registration["name"])
            if only_cli is not None and Path(cli).name != only_cli:
                continue
            # Presence is the `Type:` line (the runtime's `_claude_get_transport`). For an absent server older
            # Claude Code exits 0, newer exits 1, both printing "No MCP server named": that answer is "absent",
            # any other failure stops the uninstall (CI new-flow run 46521162031).
            probe = subprocess.run([cli, "mcp", "get", name], capture_output=True, text=True, cwd=self.home,
                                   timeout=self.timeout)
            said = f"{probe.stdout}\n{probe.stderr}"
            if NO_MCP_SERVER in said:
                continue
            if probe.returncode != 0:
                raise FullUninstallError("remove MCP registrations",
                                         f"`{cli} mcp get {name}` exited {probe.returncode}: {said.strip()}")
            if not any(line.strip().lower().startswith("type:") for line in probe.stdout.splitlines()):
                continue
            argv = [cli, "mcp", "remove", "--scope", str(registration["scope"]), name]
            if act:
                run_host_cli("remove MCP registrations", argv, timeout=self.timeout, cwd=self.home)
            removed.append(" ".join(argv))
        return removed

    def _old_entry_files(self) -> Tuple[Path, ...]:
        recorded = tuple(Path(name) for name in self.record.files())
        files = [f for w in self.wired_workspaces() for f in unrecorded_workspace_wiring(Path(w), recorded)]
        files.extend(p for p in self._rel("mcp_config_files") if p.is_file() and p.resolve() not in recorded)
        return tuple(dict.fromkeys(files))


def logs_and_audit_present(run: "NoRuntimeUninstall") -> Tuple[bool, bool]:
    """(logs, audit): which of the two folders an uninstall of the whole machine would leave behind
    (P10 item 4), read from disk: the logs `_keep_logs` would move, and the audit ledger folder."""
    logs = any((run.reachable_home / name).exists() for name in KEPT_LOGS)
    audit = (run.home / ".reachable-cache" / LEGACY_CACHE_KEPT[0]).is_dir()
    return logs, audit


def _agent_uninstall(run: "NoRuntimeUninstall", agent: str, *, preview: bool, home: Path,
                     purge: bool = False) -> int:
    """§16d D27 without a working program: no app records can be read, so this agent's pieces go,
    and the machine's with the last plugin. The user reads the owner's lines; the rest is details."""
    if agent not in run.layout["agents"]:
        print(f"Reachable doesn't know the agent {agent!r}. Nothing was removed.", file=sys.stderr)
        return EXIT_USAGE
    name = run.layout["agents"][agent]["display_name"]
    set_up = (run.reachable_home / "venv").exists()
    try:
        plugins, other_files = run.other_agents(agent)
        # The same "last copy" as the chat's uninstall (D27 (2)): no other agent's plugin and no app another agent
        # is connected to.
        # B7 M1: another agent uses Reachable only while its plugin is installed; wiring left by its host's own
        # removal does not keep Reachable.
        last_copy = not plugins
        # B7 C2: the last copy removes the machine pieces only when plugin setup installed the runtime (C1 (4)).
        # The ledger in state.db says who installed it, venv or not (a terminal owner whose venv is gone keeps
        # ~/.reachable). No state.db reads as `terminal` (C1 (4)): a half-written first install keeps its runtime.
        # Only a machine never set up (no venv and no state.db) has nothing to keep.
        never_set_up = not set_up and not (run.reachable_home / "state.db").exists()
        machine = False
        if last_copy:
            if never_set_up:
                machine = True
            else:
                machine = runtime_owner(
                    run.reachable_home, sqlite_timeout=float(run.layout["sqlite_connect_seconds"])
                ) == OWNER_PLUGIN_SETUP
        terminal_kept = last_copy and not machine
        if purge and not machine:
            print(PURGE_TERMINAL_KEPT if terminal_kept else PURGE_NOT_LAST)  # a refusal: nothing was touched
            return EXIT_USAGE
        steps = run.uninstall_steps(agent, machine=machine, purge=purge)
        planned = [(step_name, step(False)) for step_name, step in steps]
        left = run.left_for(agent, machine=machine or terminal_kept)  # B7 Hole 1: named on the terminal-kept path
    except (FullUninstallError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        print(DIDNT_FINISH.replace("finish removing itself", "check what to remove") + " Nothing was removed.")
        print(f"\n{DETAILS_HEADER}\n  - {type(exc).__name__}: {exc}")
        return EXIT_NOT_DONE

    def details(lines: List[str]) -> None:
        print(f"\n{DETAILS_HEADER}")
        others = [] if machine else [f"not touched ({run.layout['agents'][other]['display_name']}): {item}"
                                     for other, items in sorted(other_files.items()) for item in items]
        for line in dict.fromkeys([*(f"note: {note}" for note in run.record_notes()), *lines, *others,
                                   *(f"not removed: {item}" for item in left),
                                   *(w if w.startswith("kept ") else f"not removed: {w}" for w in run.warnings)]):
            print(f"  - {line}")

    def verb(item: str, done: str) -> str:
        return f"kept {item}" if KEPT_MARK in item else f"{done} {item}"

    if preview:
        logs, audit = logs_and_audit_present(run)
        for line in preview_lines(scope="agent", agent=name, set_up=set_up, machine=machine,
                                  other_files=bool(other_files) and not machine, purge=purge, logs=logs, audit=audit,
                                  terminal_kept=terminal_kept):
            print(line)
        details([verb(item, "will remove") for _step, items in planned for item in items])
        return EXIT_DONE
    run.warnings = []
    leave_folders_an_uninstall_deletes(run.layout, home=home, reachable_home=run.reachable_home, env=run.env)
    #: What happened, as it happened (review of 9ec1609ab): the Details name what each step removed, never the plan.
    done: List[str] = []
    # N37: with the last plugin the daemon is stopped first and its lock is held until the data is deleted.
    with contextlib.ExitStack() as held:
        for index, (step_name, step) in enumerate(steps):
            try:
                done.extend(verb(item, "removed") for item in step(True))
                if machine and step_name == STOP_STEP:
                    step_name = HOLD_LOCK_STEP
                    held.enter_context(holding_daemon_lock(run.daemon_lockfile()))
            except (FullUninstallError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
                remaining: List[str] = []
                for later_index, (later_name, later) in enumerate(steps[index:], start=index):
                    try:  # what is left, read again now
                        now = [item for item in later(False) if KEPT_MARK not in item]
                    except (FullUninstallError, OSError, ValueError, subprocess.TimeoutExpired) as again:
                        remaining.append(f"not removed: what is left of '{later_name}' could not be read: "
                                         f"{type(again).__name__}: {again}")
                        continue
                    if later_index == index:  # the failed step may have done part of its work before it stopped
                        done.extend(f"removed {item}" for item in planned[index][1]
                                    if item not in now and KEPT_MARK not in item)
                    remaining.extend(f"not removed: {item}" for item in now)
                print(DIDNT_FINISH + ("" if done else " Nothing was removed."))
                details([f"stopped at '{step_name}': {type(exc).__name__}: {exc}", *done, *remaining])
                return EXIT_NOT_DONE
    audit = home / ".reachable-cache" / "audit-logs"
    for line in done_lines(scope="agent", agent=name, machine=machine, left=len(left) + len(run.warnings),
                           audit_kept=audit.is_dir(), purge=purge, terminal_kept=terminal_kept):
        print(line)
    details(done)
    return EXIT_DONE


#: B7 C3 path 4 fallback, the one-liner's words.
FULL_NOTHING = "Nothing to uninstall."
FULL_RUNNING = "Reachable is still running ({items}). Nothing was removed."
FULL_REMOVED = "Reachable is removed from this computer. Your code isn't touched."
FULL_PARTLY = "Reachable was removed except what is listed below:"
FULL_RESTART = "Restart your coding agents to finish."
FULL_PREVIEW = "This removes Reachable from this computer: every coding agent's plugin, hooks and MCP entries, and " \
               "Reachable's own folders. Your code isn't touched."


def full_steps(run: "NoRuntimeUninstall") -> List[Tuple[str, Step]]:
    """Every agent's pieces, then the machine's (B7 C3 path 4, U3 order across agents): each agent step runs for every
    agent before the next step, so every host unregister comes before any package dir is deleted. The stop step is
    not run: a live Reachable process refuses the run (`_full_uninstall`)."""
    # B7 C10: the one-liner removes our marketplace registrations too.
    per_agent = [run.agent_steps(agent, keep_marketplaces=False) for agent in run.layout["agents"]]
    ordered = [(f"{name} ({agent})", step) for column in zip(*per_agent)
               for agent, (name, step) in zip(run.layout["agents"], column)]
    _stop, *machine = run.machine_steps()
    return [*ordered, *machine]


def _full_uninstall(run: "NoRuntimeUninstall", *, preview: bool, home: Path) -> int:
    """`--full`: the one-liner's uninstall with no runtime. What the records and markers name, and nothing else; the
    delete guard decides every folder; whatever is left is listed and the exit is 1."""
    try:
        running = run._stop_processes(False)
        if running:
            print(FULL_RUNNING.format(items="; ".join(running)))
            return EXIT_NOT_DONE
        steps = full_steps(run)
        planned = [(name, step(False)) for name, step in steps]
    except (FullUninstallError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        print(f"Reachable couldn't check what to remove. Nothing was removed.\n  - {type(exc).__name__}: {exc}")
        return EXIT_NOT_DONE
    if not run.reachable_home.exists() and not any(KEPT_MARK not in item for _name, items in planned for item in items):
        print(FULL_NOTHING)
        return EXIT_DONE
    if preview:
        print(FULL_PREVIEW)
        print(f"\n{DETAILS_HEADER}")
        for _name, items in planned:
            for item in items:
                print(f"  - {'kept' if KEPT_MARK in item else 'will remove'} {item}")
        return EXIT_DONE
    run.warnings = []
    leave_folders_an_uninstall_deletes(run.layout, home=home, reachable_home=run.reachable_home, env=run.env)
    done: List[str] = []
    left: List[str] = []
    for name, step in steps:
        try:
            done.extend(step(True))
        except (FullUninstallError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
            left.append(f"'{name}' stopped: {type(exc).__name__}: {exc}")
    left.extend(item for agent in run.layout["agents"] for item in run.left_for(agent, machine=True))
    left.extend(w for w in run.warnings)  # as the agent's uninstall counts them (`done_lines` left=)
    left = list(dict.fromkeys(left))
    if left:
        print(FULL_PARTLY)
        for item in left:
            print(f"  - {item}")
        return EXIT_NOT_DONE
    print(FULL_REMOVED)
    if (home / ".reachable-cache" / "audit-logs").is_dir():
        print(AUDIT_KEPT)
    print(FULL_RESTART)
    print(f"\n{DETAILS_HEADER}")
    for item in done:
        print(f"  - {'kept' if KEPT_MARK in item else 'removed'} {item}")
    return EXIT_DONE


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="uninstall.sh", description=NO_RUNTIME_NOTE)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview", action="store_true")
    mode.add_argument("--yes", action="store_true")
    parser.add_argument("--export", metavar="PATH")
    parser.add_argument("--no-export", action="store_true")  # accepted: no export without the program
    parser.add_argument("--workspace")
    # §16d D27: the in-agent command removes that agent's Reachable; the machine's shared parts
    # only with the last plugin. Every agent at once is the terminal's `reachctl vibe uninstall --full`.
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--agent")
    # B7 C3 path 4: the one-liner's fallback when the runtime is gone (reach-dist `install.sh --uninstall`): every
    # agent in the layout, in U3 order. Only the terminal runs it; no agent, skill or hook does.
    scope.add_argument("--full", action="store_true")
    # Without a working program no app record can be read, so every run is the agent's scope.
    parser.add_argument("--everywhere", action="store_true")
    # Amendment v5.4 P10: the typed word `purge`; the logs and the audit trail go too.
    parser.add_argument("--purge", action="store_true")
    args = parser.parse_args(argv)

    layout_path = Path(__file__).resolve().parent / LAYOUT_FILE
    if not layout_path.is_file():
        # Only the built plugin package carries the layout (write_marketplace_tree);
        # a source checkout does not, and computing one here would be a guess.
        print(
            f"{LAYOUT_FILE} is not next to this script, so this is not a plugin package's "
            "uninstaller. Nothing was removed. Uninstall with `reachable: uninstall` in the "
            "agent, or `reachctl vibe uninstall --full --workspace <repo>` in a terminal "
            "(`./reachctl` from a source checkout).",
            file=sys.stderr,
        )
        return EXIT_USAGE
    if args.export:
        print("--export needs Reachable's program, which isn't working here. Nothing was removed.", file=sys.stderr)
        return EXIT_USAGE
    layout = json.loads(layout_path.read_text(encoding="utf-8"))
    home = Path.home()
    env = dict(os.environ)
    reachable_home = Path(env["REACHABLE_HOME"]).expanduser() if env.get("REACHABLE_HOME") else home / ".reachable"
    run = NoRuntimeUninstall(layout, home=home, reachable_home=reachable_home, env=env)
    if args.full:
        return _full_uninstall(run, preview=args.preview, home=home)
    return _agent_uninstall(run, args.agent, preview=args.preview, home=home, purge=args.purge)

# --- Setup's leftovers (REACHABLE-PLUGIN-NEXT-DESIGN §S12, §S16 row 9) ------------------------------------------
# The new plugin's setup.sh runs these with the system python3, beside this file, before the install: an update never
# depends on the old version's code. Rule: stop what is provably Reachable's own process and say so; ask about what
# lives in the user's or the agent's files; never touch anything else. The daemon itself is stopped by setup.sh's I-6
# block (its own start-time and home checks); these are the rows around it.

#: §S12's words, one place.
LEFTOVER_WAITS = "Reachable was updated; your agent may be woken once."
LEFTOVER_MCP = "Restart your other chats to use the new Reachable."
LEFTOVER_SCANNERS = "Reachable stopped {count} scanner process{es} left by an older copy of itself."
LEFTOVER_LOGIN_ITEM_REMOVED = "Removed {path}: Reachable no longer starts at login from it."
LEFTOVER_OTHER_INSTALL = ("Another Reachable is installed in {agent} at {where}. Remove it with `{command}`, then type "
                          "`reachable: setup` again.")

#: The background wait (`reachctl wait-scan` through the hook launcher) and the MCP launcher, as whole arguments.
_WAIT_COMMAND = re.compile(r"reach_agent\.reachctl import main; main\(\)\s+wait-scan(?:\s|$)")
_MCP_COMMAND = re.compile(r"(?:^|[\s/])reachable-mcp(?:\s|$)")
#: Where an agent-independent login item lives: launchd agents (macOS), systemd user units and XDG autostart (Linux).
LOGIN_ITEM_GLOBS = ("Library/LaunchAgents/*.plist", ".config/systemd/user/*.service", ".config/autostart/*.desktop")


def process_environment(pid: int, *, timeout: float) -> Optional[Dict[str, str]]:
    """The environment `pid` started with, or None when this user may not read it (Linux /proc; macOS `ps -E`, which
    lists `NAME=value` words after the command; a value holding " OTHER=" would be split there)."""
    environ = Path(f"/proc/{pid}/environ")
    if sys.platform.startswith("linux") and Path("/proc").is_dir():
        try:
            raw = environ.read_bytes()
        except (FileNotFoundError, PermissionError) as exc:
            # Exited since the listing, or not ours to read: its home is unknown, so nothing is done to it (§S12).
            print(f"Reachable could not read the environment of process {pid} ({type(exc).__name__}).", file=sys.stderr)
            return None
        pairs = (item.split(b"=", 1) for item in raw.split(b"\0") if b"=" in item)
        return {k.decode(errors="replace"): v.decode(errors="replace") for k, v in pairs}
    shown = subprocess.run(["ps", "-E", "-ww", "-o", "command=", "-p", str(pid)], capture_output=True, text=True,
                           timeout=timeout, check=False, cwd="/").stdout.strip()
    if not shown:
        return None
    found: Dict[str, str] = {}
    marks = list(re.finditer(r" ([A-Za-z_][A-Za-z0-9_]*)=", shown))
    for here, after in zip(marks, marks[1:] + [None]):
        found[here.group(1)] = shown[here.end():after.start() if after else len(shown)]  # the environment follows the command
    return found or None


def process_home(pid: int, *, timeout: float) -> Optional[Path]:
    """The Reachable home a process belongs to: REACHABLE_HOME in its environment, else its $HOME/.reachable."""
    env = process_environment(pid, timeout=timeout)
    if env is None:
        return None
    if env.get("REACHABLE_HOME"):
        return Path(env["REACHABLE_HOME"])
    return Path(env["HOME"]) / ".reachable" if env.get("HOME") else None


def belongs_to_home(home: Optional[Path], reachable_home: Path) -> bool:
    """§S12 "Which home": this Reachable home, or a home folder that no longer exists."""
    if home is None:
        return False
    if not home.exists():
        return True
    return home.resolve() == reachable_home.resolve()


def _leader_gone(pid: int) -> bool:
    """The process's group leader (the daemon that started it) has exited."""
    try:
        group = os.getpgid(pid)
    except ProcessLookupError:
        print(f"Process {pid} exited while setup looked at it; nothing to stop.", file=sys.stderr)
        return False
    if group == pid:
        return False
    return _signal_probe(group) is ProcessState.GONE


def scanner_orphans(table: Dict[int, ProcessRow], reachable_home: Path) -> List[int]:
    """§S12: "A scanner process left by a daemon that is gone | parent or process group was that daemon; command line
    in ~/.reachable". Reparented (parent 1), this user's, its command line in this home, its group's leader gone,
    and not the daemon, a wait or an MCP server."""
    uid = os.getuid()
    prefixes = {f"{reachable_home}/", f"{reachable_home.resolve()}/"}
    # This setup and everything above it: the setup process's own launcher is detached (parent 1, its group's
    # leader exited) and names the home's setup folder on its command line.
    above = set()
    walk = os.getpid()
    while walk not in above and walk > 1:
        above.add(walk)
        walk = table[walk][0] if walk in table else (os.getppid() if walk == os.getpid() else 1)
    found = []
    for pid, (ppid, owner, argv) in table.items():
        line = " ".join(argv)
        if pid in above or owner != uid or ppid != 1 or not any(p in line for p in prefixes):
            continue
        if is_daemon_command(argv) or _WAIT_COMMAND.search(line) or _MCP_COMMAND.search(line):
            continue
        if _leader_gone(pid):
            found.append(pid)
    return sorted(found)


def _of_this_home(table: Dict[int, ProcessRow], pattern: re.Pattern, reachable_home: Path, *, timeout: float) -> bool:
    uid = os.getuid()
    return any(owner == uid and pattern.search(" ".join(argv))
               and belongs_to_home(process_home(pid, timeout=timeout), reachable_home)
               for pid, (_pp, owner, argv) in table.items() if pid != os.getpid())


def login_items(home: Path, reachable_home: Path) -> List[Path]:
    """§S12: "A login item or service that starts Reachable (launchd, systemd) | its file points into ~/.reachable"."""
    marks = {str(reachable_home), str(reachable_home.resolve())}
    found = []
    for pattern in LOGIN_ITEM_GLOBS:
        for path in sorted(home.glob(pattern)):
            if path.is_file() and any(m in path.read_text(encoding="utf-8", errors="replace") for m in marks):
                found.append(path)
    return found


def remove_login_items(home: Path, reachable_home: Path) -> List[str]:
    """The answer yes: each item's file goes, and for a systemd unit the links that enable it."""
    said = []
    for path in login_items(home, reachable_home):
        if path.suffix == ".service":
            for link in path.parent.glob(f"*.wants/{path.name}"):
                link.unlink()
        path.unlink()
        said.append(LEFTOVER_LOGIN_ITEM_REMOVED.format(path=path))
    return said


#: What a malformed Codex catalog raises when read (a list where a dict was, a path that is not a string).
_CATALOG_UNREADABLE = (OSError, ValueError, KeyError, TypeError, AttributeError)

LEFTOVER_CODEX_CATALOG_UNREADABLE = (
    "Reachable can't read Codex's plugin list ({path}), so setup stopped and nothing "
    "was changed. Fix that file, then type `reachable: setup` again."
)


class CodexCatalogUnreadable(Exception):
    """The personal catalog that says which Codex cache copy is this install can't be read (§16d D9: said, no
    traceback, the check is not skipped)."""


def codex_this_install(home: Path, package_root: Path) -> set[Path]:
    """The folders of the one Codex plugin this package is (`reachable@<marketplace>`), resolved.

    `codex plugin add reachable@personal` copies the personal catalog's source folder (the installer writes
    ~/.agents/plugins/plugins/reachable and lists it in ~/.agents/plugins/marketplace.json) into
    ~/.codex/plugins/cache/personal/reachable/<version>/. Source and cache copy are one plugin to Codex, so neither
    is "another Reachable" to the other (rc4 G17: setup from the source stopped on its own cache copy). A copy from
    any other marketplace, or another folder in the catalog's plugins folder, is still another install (§S12).
    """
    me = package_root.resolve()
    ours = {me}
    cache = (home / ".codex" / "plugins" / "cache").resolve()
    marketplaces = set()
    if me.is_relative_to(cache) and len(me.relative_to(cache).parts) == 3:
        marketplaces.add(me.relative_to(cache).parts[0])
    catalog = home / ".agents" / "plugins" / "marketplace.json"
    if catalog.is_file():
        try:
            document = json.loads(catalog.read_text(encoding="utf-8"))
            name = document.get("name", "personal")
            sources = {
                (home / entry["source"]["path"]).resolve()
                for entry in document["plugins"]
                if entry.get("name") == "reachable" and our_codex_catalog_entry(entry, home)
            }
        except _CATALOG_UNREADABLE as exc:
            raise CodexCatalogUnreadable(catalog) from exc
        if me in sources:
            marketplaces.add(name)
        if name in marketplaces:
            ours |= sources
    for marketplace in marketplaces:
        ours |= {folder.resolve() for folder in (cache / marketplace / "reachable").glob("*")}
    return ours


def other_installs(home: Path, agent: str, package_root: Path, globs: List[str]) -> List[Path]:
    """§S12: another Reachable plugin package this agent loads (its plugin folders), other than this one."""
    me = codex_this_install(home, package_root) if agent == "codex" else {package_root.resolve()}
    found = []
    for pattern in globs:
        for folder in sorted(home.glob(pattern)):
            marker = folder / "reachable-plugin.json"
            if not marker.is_file() or folder.resolve() in me:
                continue
            if json.loads(marker.read_text(encoding="utf-8")).get("agent") == agent:
                found.append(folder)
    return found


def leftovers_main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(prog="setup.sh leftovers")
    sub = parser.add_subparsers(dest="step", required=True)
    after = sub.add_parser("after-stop")
    after.add_argument("--updating", action="store_true")
    sub.add_parser("remove-login-items")
    others = sub.add_parser("other-installs")
    others.add_argument("--agent", required=True)
    others.add_argument("--agent-name", required=True)
    others.add_argument("--package-root", required=True)
    others.add_argument("--glob", action="append", default=[])
    args = parser.parse_args(argv)
    home = Path.home()
    env = os.environ
    reachable_home = Path(env["REACHABLE_HOME"]).expanduser() if env.get("REACHABLE_HOME") else home / ".reachable"
    if args.step == "other-installs":
        try:
            found = other_installs(home, args.agent, Path(args.package_root), args.glob)
        except CodexCatalogUnreadable as exc:
            print(LEFTOVER_CODEX_CATALOG_UNREADABLE.format(path=exc.args[0]))
            return 1
        for folder in found:
            print(LEFTOVER_OTHER_INSTALL.format(agent=args.agent_name, where=folder, command=f"rm -rf {folder}"))
        return 1 if found else 0
    if args.step == "remove-login-items":
        return _print_lines(remove_login_items(home, reachable_home))
    return _after_stop(reachable_home, updating=args.updating)


def _print_lines(lines: Iterator[str] | List[str]) -> int:
    for line in lines:
        print(line)
    return 0


def _after_stop(reachable_home: Path, *, updating: bool) -> int:
    """Scanner processes a gone daemon left are stopped and counted; on an update, an older build's wait and MCP
    server are left running and their chats told (§S12)."""
    layout = json.loads((Path(__file__).resolve().parent / LAYOUT_FILE).read_text(encoding="utf-8"))
    timeout = float(layout["host_cli_timeout_seconds"])
    table = process_table(timeout=timeout)
    orphans = scanner_orphans(table, reachable_home)
    if orphans:
        stop_processes(orphans, grace=float(layout["process_terminate_grace_seconds"]),
                       reap=float(layout["process_reap_seconds"]), poll=float(layout["process_poll_seconds"]),
                       timeout=timeout)
        print(LEFTOVER_SCANNERS.format(count=len(orphans), es="" if len(orphans) == 1 else "es"))
    said = []
    if updating:
        # §S12: an older build's wait is left running (stopping it wakes the agent) and its chat is told; an older
        # runtime's MCP server held by an open chat is not stopped (it would break that chat).
        if _of_this_home(table, _WAIT_COMMAND, reachable_home, timeout=timeout):
            said.append(LEFTOVER_WAITS)
        if _of_this_home(table, _MCP_COMMAND, reachable_home, timeout=timeout):
            said.append(LEFTOVER_MCP)
    return _print_lines(said)

# --- An older or different runtime's MCP entries (REACHABLE-PLUGIN-NEXT-DESIGN N45) --------------------------------
#: One line per file whose entry install-plugin.sh took out; the install's next-step text names `reachable: setup`.
STALE_MCP_REMOVED = ("Reachable's MCP entry for the installed build is removed until `reachable: setup` writes it "
                     "for this one ({what}).")


def remove_stale_mcp_spans(run: "NoRuntimeUninstall", agent: str) -> Tuple[List[str], List[str]]:
    """Cut `agent`'s recorded MCP spans out of their files and drop their records: (what was cut, warnings).

    N45: "When the runtime is an older or different build, setup updates it." Until it does, the host must not start
    the older runtime's MCP server from the entry that build's setup wrote. Only spans whose record `owner` is
    MCP_SPAN_OWNER, in files the layout names for `agent`; with the record gone, setup's upsert
    (`managed_files.is_recorded` false) writes the entry fresh. An edited span is a warning and keeps its record."""
    records = {name: rec for name, rec in run._records_of(agent).items() if rec["owner"] == MCP_SPAN_OWNER}
    removed, warnings, done = remove_marked_entries(records, act=True, lock=run.lock,
                                                    write_bytes=_write_bytes_keep_mode)
    for name in done:
        run.record.save_file(name, None)
        run.record.close_changes(path=name)
    return removed, warnings


def stale_mcp_main(argv: List[str]) -> int:
    """install-plugin.sh, when the runtime is an older or different build than the package's stamp (N45)."""
    parser = argparse.ArgumentParser(prog="install-plugin.sh stale-mcp")
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--agent")
    # B7 C3 path 4: the one-liner's fallback when the runtime is gone (reach-dist `install.sh --uninstall`): every
    # agent in the layout, in U3 order. Only the terminal runs it; no agent, skill or hook does.
    scope.add_argument("--full", action="store_true")
    args = parser.parse_args(argv)
    home = Path.home()
    env = dict(os.environ)
    reachable_home = Path(env["REACHABLE_HOME"]).expanduser() if env.get("REACHABLE_HOME") else home / ".reachable"
    # No install.db: setup never recorded an entry, so nothing of ours is in any MCP file.
    if (reachable_home / INSTALL_DB_NAME).is_file():
        layout = json.loads((Path(__file__).resolve().parent / LAYOUT_FILE).read_text(encoding="utf-8"))
        run = NoRuntimeUninstall(layout, home=home, reachable_home=reachable_home, env=env)
        removed, warnings = remove_stale_mcp_spans(run, args.agent)
        if warnings:
            print(warnings[0], file=sys.stderr)
            return 1
        for line in removed:
            print(STALE_MCP_REMOVED.format(what=line))
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["leftovers"]:
        raise SystemExit(leftovers_main(sys.argv[2:]))
    if sys.argv[1:2] == ["stale-mcp"]:
        raise SystemExit(stale_mcp_main(sys.argv[2:]))
    raise SystemExit(main())
