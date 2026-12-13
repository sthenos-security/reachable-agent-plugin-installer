# Copyright (c) 2026 Sthenos Security.
"""The user's typed `reachable: <command>`, run by the prompt hook (unified design §16i I1).

Shipped as `scripts/prompt_command.py` in every plugin package and run by `bin/reachable-hook
pre_submit_prompt` with the host's prompt payload on stdin, before the agent sees the message. It
must work before Reachable is installed, so it uses the standard library only.

    message := "reachable:" SP* command (SP+ arg)*      (also "/reachable:" and "/reachable ")
    A trailing ".", "!" or "?" on the message is dropped. A message that is only the word and a command
    with no colon ("reachablehelp", "reachable help") is refused with UNKNOWN_COMMAND (tracker C-8).
    A semicolon in place of the colon ("reachable;setup") is the same near miss: the suggestion names
    the command, and the message is not handed to the agent.
    command := help | setup | status | findings | settings | uninstall | fix | scan | off | version | continue

The whole message, trimmed, on one line. Anything else is not a command: exit NOT_A_COMMAND,
print nothing, and the host hands the message to the agent unchanged. A command is run as an
argument list (never through a shell); its output is shown to the user and the turn ends.

`uninstall` asks a question; the user's next typed message answers it with `continue`; not typing it keeps Reachable.
Nothing is written to remember the question (§16i I3): it is read back from the session transcript the
host names in the payload (`transcript_path`). `setup` asks nothing (REACHABLE-PLUGIN-NEXT-DESIGN N1): it
installs, then opens the Settings page, where the user clicks Save and start (§S7).
"""

from __future__ import annotations

import difflib
import json
import os
import re
import shlex
import stat
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

#: Exit code: the message is not a Reachable command; the agent gets it unchanged.
NOT_A_COMMAND = 3
#: Plugin design §5.0: the plugin shows the answer word for word. Said outright because an agent in the middle of a
#: task summarised the status answer (live walk 2026-11-28). PND §M1.1 rule 7 (Al 2026-12-11): only `setup` and
#: `uninstall` with its `continue` are still relayed through the agent (`RELAYED_COMMANDS`); every other command's answer
#: is shown by the hook (`_block`).
RELAY_INSTRUCTION = ("Reachable has already handled this command; do not run anything. Reply to the user "
                     "with exactly the text below, word for word, even if you are in the middle of another task, "
                     "and nothing else: do not summarise, shorten or reword it. Relay it keeping its Markdown (bold "
                     "stays bold), stopping before any line that starts with \"Not for the reply:\":")
#: Setup's relay when its answer asks for the background wait (below): reply, then do what follows "Not for the reply:".
FIX_RELAY_INSTRUCTION = ("Reachable has handled this command. First reply to the user with exactly the text below, "
                         "keeping its Markdown, up to the line that starts with \"Not for the reply:\". Then, in "
                         "this same turn, do what follows that line.")
#: REACHABLE-PLUGIN-NEXT-DESIGN §S10 activation and §S16 ("setup's reply asks for the background wait (Claude
#: Code)", as unified §5.0 row 19): `setup` started the install, so the turn ends before the new runtime exists and
#: its Stop hook cannot ask for the wait. The answer asks for it: the wait holds through the install, Save and start
#: and the first scan, then hands batch 1 and wakes the agent.
#: Field case 2026-12-01: the agent must not narrate the wait as "starting Reachable" (it already runs). Kept equal to
#: `scan_waiter.WAIT_QUIET` (this script runs without the runtime; a test keeps them equal).
WAIT_QUIET = ("This command only waits for Reachable's results; it starts nothing. Do not tell the user about "
              "it: never say you started Reachable, a scan or a wait, and never list task IDs. If you mention it at "
              "all, say only: \"I'll fix the issues when the scan is done.\" Except when its output says to tell "
              "the user a line: tell that line.")
#: Setup asks for the same wait while the install or update is still running. The sentence has to say that,
#: not that a scan is finishing (Al 2026-12-03).
SETUP_QUIET_LINE = "Hang on. Reachable isn't done yet."
SETUP_WAIT_QUIET = ("This command only waits for Reachable; it starts nothing. Do not tell the user about "
                    "it: never say you started Reachable, a scan or a wait, and never list task IDs. If you mention it at "
                    f"all, say only: \"{SETUP_QUIET_LINE}\" Except when its output says to tell the user a line: "
                    "tell that line.")
SETUP_WAIT_LINE = ("Not for the reply: start this command in the background (run it with run_in_background; do not "
                   "wait for it), then end your turn: `\"{launcher}\" wait_scan`. When Reachable is ready its "
                   "output tells you what to fix. Run nothing else for Reachable. " + SETUP_WAIT_QUIET)
#: Setup on an app already set up and running (N39): nothing installs or updates, so "Hang on. Reachable isn't done
#: yet." (said while an install or update runs) would be false (Al 2026-12-06: "this isn't so good ... since i have
#: not added code"). The wait still makes this chat the one the next hand-over reaches; the agent says nothing about it.
ALREADY_SET_UP_START = "Reachable is already set up for "
SETUP_AGAIN_WAIT_LINE = ("Not for the reply: start this command in the background (run it with run_in_background; do "
                         "not wait for it), then end your turn: `\"{launcher}\" wait_scan`. When Reachable has issues "
                         "for you its output tells you what to fix. Run nothing else for Reachable. This command only "
                         "waits for Reachable; it starts nothing. Do not mention it to the user at all: the lines above "
                         "are the whole reply.")
#: Setup's line for an app saved Off (`page_lifecycle.OFF_NOTHING`; this script runs without the runtime, so a test
#: keeps them equal): Off does not wait, so the reply asks for no wait.
SETUP_OFF_LINE = "Reachable is off; nothing will scan."
#: daemon.ALREADY_SET_UP_OFF: setup on a set-up app that is Off starts no wait (§M4 row 19).
ALREADY_SET_UP_OFF_PART = "and is Off with your saved settings"
#: How each answer of `setup` that started an install, an update or a connect begins (`background_setup.STARTED`,
#: `STARTED_UPGRADE`, `STARTED_CONNECT`; this script runs without the runtime, so a test keeps them equal).
#: The first words of setup's reply when it started (or, for an app already set up, restarted) Reachable: on Claude
#: Code the reply asks for the background wait (§S10 activation). "Reachable build " is setup.sh's connect line on
#: the same build. The last two are `vibe setup again` (§S7 Running | setup | same build, after the lifecycle restart,
#: §S12): its one line of checks (`page_lifecycle.SET_UP_CHECKS`), or the page it opened (`cli.SETTINGS_PAGE_OPEN`).
SETUP_STARTED_STARTS = ("Installing Reachable (about ", "Reachable is updating to ", "Reachable is connecting ",
                        "Reachable build ", "Reachable is set up for ",
                        ALREADY_SET_UP_START,
                        "The Reachable page is open in your browser on Settings.",
                        "The Reachable page is open in your browser on Control.")
#: §16d D26 (3): the uninstall preview shows 3 lines; every path waits until the user says "details".
DETAILS_FOR_AGENT = 'Not for the reply: only if the user then says "details", reply with exactly the list below.'
_DETAILS_LINE = "\nDetails:"

#: Unified §16i I1: `reachable:` or `/reachable:`, the colon required. Without it a sentence that
#: starts with the word ("Reachable found 3 problems, fix them") never reached the agent (audit AC0).
#: §16i (Al: "`reachable: command` or `/reachable command`"): the slash form also takes a space.
#: Al 2026-11-30 ("this space and ':' matching is a bit silly"): spaces around the colon are taken too
#: (`reachable : off`, `reachable :off`); the colon itself stays required, so a sentence still reaches the agent.
_PREFIX = re.compile(r"^(?:/?reachable[ \t]*:|/reachable(?=[ \t]|$))[ \t]*(.*)$", re.IGNORECASE)
def is_typed_command(text: str) -> bool:
    """N84: the user's message is a `reachable:` command (the prefix of `parse`)."""
    return _PREFIX.match(text.strip()) is not None


#: Tracker C-8: the whole message is the word and one word, no colon ("reachablehelp", "reachable help").
_MISTYPED = re.compile(r"^/?reachable[ \t]*([a-z]+)$", re.IGNORECASE)
#: An unshifted colon (`reachable;setup`, `reachable; setup`). Only a whole message that is the word,
#: one semicolon and one command word: `reachable; then we deploy` still reaches the agent.
_SEMI = re.compile(r"^/?reachable[ \t]*;[ \t]*([a-z]+)[ \t]*$", re.IGNORECASE)
#: Unified §5.2: the one line for every word that is not a command (same text as the skills').
UNKNOWN_COMMAND = "This is not a valid Reachable command. See `reachable: help`."
#: Al 2026-11-30 ("say did you mean"): a near miss of the word or of a command names the command it is closest to.
DID_YOU_MEAN = "Did you mean `reachable: {}`?"


def is_did_you_mean(reply: str) -> bool:
    """A "Did you mean" reply asked nothing and answered nothing: the question or offer before it stays open (field
    case 2026-12-01: `reachable: continu` then `reachable: continue` lost the takeover offer)."""
    return DID_YOU_MEAN.partition("{}")[0] in reply
#: A misspelt `reachable` with a colon, then a command word (`reachbale: fix`, `rechable : status`). The colon and a
#: command (or a near miss of one) are both required, so an ordinary sentence still reaches the agent.
_NEAR_PREFIX = re.compile(r"^/?([a-z]+)[ \t]*:[ \t]*([a-z]+)((?:[ \t].*)?)$", re.IGNORECASE)
_CLOSE = 0.75

COMMANDS = ("help", "setup", "status", "findings", "settings", "uninstall", "fix", "scan", "off", "version",
            "continue", "grab", "release")
#: Amendment v5 A17: `remediate` is a hidden alias of `fix`; it is not listed. Al 2026-12-01: `switch` is the earlier
#: name of `grab` (N43), kept so older lines still work; not listed.
HIDDEN_ALIASES = {"remediate": "fix", "switch": "grab"}
#: REACHABLE-PLUGIN-NEXT-DESIGN §A4.5 part 2 (B6): the presence check's chat code, shown only on the Settings page.
CONFIRM = "confirm"
CONFIRM_USAGE = "reachable: confirm <the 4 digits shown on the Settings page>"
#: Said when the runtime that sends the code to the daemon is not installed.
CONFIRM_NO_RUNTIME = "Reachable is not installed on this computer, so nothing was confirmed."

#: The question line (§16i I1): the hook appends it to the uninstall preview; `continue` finds the open question by
#: it in the hook's reply. Setup asks none (REACHABLE-PLUGIN-NEXT-DESIGN N1, §4).
UNINSTALL_QUESTION = "To remove it, type `reachable: continue`."
#: Unified §5.0 state table: "continue | — | no question | unchanged | "There's nothing to continue."".
NOTHING_TO_CONTINUE = "There's nothing to continue."
#: N46: `release` in a chat that does not own the app (owner_gate.NOT_HERE, kept
#: equal; this script runs without the runtime).
NOT_HERE = "Reachable doesn't run in this chat."
#: The owner gate could not be asked, so `grab` or `release` changed nothing (§M1.1 rule 8: said, never silent).
OWNER_UNKNOWN = ("Reachable couldn't tell which chat it runs in ({reason}), so nothing was changed. "
                 "Type `reachable: {command}` again.")
UNINSTALL_DECLINED = "OK, Reachable stays installed."
#: Tracker C-6: a transcript entry outside the host's shape answers `continue` with one line.
TRANSCRIPT_UNREADABLE = "Reachable couldn't read this session's history, so `reachable: {command}` did nothing."
#: REACHABLE-PLUGIN-NEXT-DESIGN §M1.1 rule 8: a command that failed with no output.
COMMAND_FAILED = "`reachable: {command}` failed (exit {code})."

USAGE = {
    "help": "reachable: help [more]",
    "status": "reachable: status",
    "findings": "reachable: findings",
    "settings": "reachable: settings",
    "setup": "reachable: setup [<folder>] [inside]",
    "uninstall": "reachable: uninstall [everywhere] [purge]",
    "fix": "reachable: fix",
    "scan": "reachable: scan",
    "off": "reachable: off",
    "version": "reachable: version",
    "continue": "reachable: continue",
    "grab": "reachable: grab",
    "release": "reachable: release",
}


class Refused(Exception):
    """A message that starts with `reachable:` but is outside the grammar; the text says why."""


class TranscriptUnreadable(ValueError):
    """A transcript entry is not in the host's shape (tracker C-6); the text names the entry."""


def _field(entry: object, *keys: str) -> object:
    """entry[k1][k2]...; TranscriptUnreadable when the entry does not have that shape."""
    value = entry
    for key in keys:
        if not isinstance(value, dict) or key not in value:
            raise TranscriptUnreadable(f"transcript entry has no {'.'.join(keys)}: {str(entry)[:200]}")
        value = value[key]
    return value


@dataclass(frozen=True)
class Command:
    name: str
    script: str
    args: tuple[str, ...]


def parse(message: str) -> Command | None:
    """The command the message is, None when it is not a Reachable command at all.

    Raises Refused for a `reachable:` message outside the grammar (unknown command, bad argument).
    """
    text = message.strip()
    if not text or "\n" in text or "\r" in text:
        return None
    text = text.rstrip(".!?").rstrip()
    match = _PREFIX.match(text)
    if match is None:
        mistyped = _MISTYPED.match(text)
        if mistyped is not None and mistyped.group(1).lower() in (*COMMANDS, *HIDDEN_ALIASES):
            raise Refused(DID_YOU_MEAN.format(_listed(mistyped.group(1))))
        semi = _SEMI.match(text)
        if semi is not None:
            command = _close_to(semi.group(1), (*COMMANDS, *HIDDEN_ALIASES))
            if command is not None:
                raise Refused(DID_YOU_MEAN.format(_listed(command)))
        near = _NEAR_PREFIX.match(text)
        if near is not None and _close_to(near.group(1), ("reachable",)) and not near.group(3).strip():
            command = _close_to(near.group(2), (*COMMANDS, *HIDDEN_ALIASES))
            if command is not None:
                raise Refused(DID_YOU_MEAN.format(_listed(command)))
        return None
    rest = match.group(1).strip()
    try:
        words = shlex.split(rest)
    except ValueError as exc:
        raise Refused(f"Couldn't read that command ({exc}).") from exc
    if not words:
        return Command("help", "help.sh", ())
    name, args = HIDDEN_ALIASES.get(words[0].lower(), words[0].lower()), words[1:]
    if name == CONFIRM:
        # REACHABLE-PLUGIN-NEXT-DESIGN §A4.5 part 2 (B6): not in help; the Settings page shows it with its code.
        if len(args) != 1 or not re.fullmatch(r"[0-9]{4}", args[0]):
            raise Refused(f"Usage: `{CONFIRM_USAGE}`")
        return Command(CONFIRM, "", (args[0],))
    if name not in COMMANDS:
        near = _close_to(name, (*COMMANDS, *HIDDEN_ALIASES))
        raise Refused(DID_YOU_MEAN.format(_listed(near)) if near else UNKNOWN_COMMAND)
    return _COMMAND_BUILDERS[name](args)


def command_or_near_miss(message: str) -> str | None:
    """REACHABLE-PLUGIN-NEXT-DESIGN N101: the command a typed message is, by `parse`'s own patterns: the exact forms
    (`_PREFIX`, any case), a misspelt `reachable` with a colon (`_NEAR_PREFIX`), the semicolon form (`_SEMI`) and the
    word with no colon (`_MISTYPED`). Returns the command (an alias resolved, a misspelt one as the command it is closest
    to), "" for a `reachable:` message that names no known command, None when the message is not a command at all."""
    text = message.strip().rstrip(".!?").rstrip()
    one_line = bool(text) and "\n" not in text and "\r" not in text
    match = _PREFIX.match(text) if one_line else None
    if match is not None:
        words = match.group(1).split()
        return _command_named(words[0]) if words else "help"
    mistyped = _MISTYPED.match(text) if one_line else None
    if mistyped is not None and mistyped.group(1).lower() in (*COMMANDS, *HIDDEN_ALIASES):
        return _command_named(mistyped.group(1))
    semi = _SEMI.match(text) if one_line else None
    if semi is not None and _close_to(semi.group(1), (*COMMANDS, *HIDDEN_ALIASES)) is not None:
        return _command_named(semi.group(1))
    near = _NEAR_PREFIX.match(text) if one_line else None
    if near is not None and _close_to(near.group(1), ("reachable",)) is not None:
        return _command_named(near.group(2))
    return None  # one line or not, it is not a command: the agent gets the message


def _command_named(word: str) -> str:
    """The command `word` is or is a near miss of, an alias resolved; "" when it is close to none."""
    if word.lower() == CONFIRM:
        return CONFIRM
    close = _close_to(word, (*COMMANDS, *HIDDEN_ALIASES))
    return HIDDEN_ALIASES.get(close, close) if close is not None else ""


def _close_to(word: str, choices: tuple[str, ...]) -> str | None:
    """The choice `word` is, or is a near miss of (a swapped, missing, extra or wrong letter), else None."""
    word = word.lower()
    if word in choices:
        return word
    close = difflib.get_close_matches(word, choices, n=1, cutoff=_CLOSE)
    return close[0] if close else None


def _listed(word: str) -> str:
    """The listed command a word names: a hidden alias names its command (§M1.1 rule 13)."""
    word = word.lower()
    return HIDDEN_ALIASES.get(word, word)


def _usage_error(name: str) -> Refused:
    return Refused(f"Usage: `{USAGE[name]}`")


def _no_args(name: str):
    def build(args: list[str]) -> Command:
        if args:
            raise _usage_error(name)
        return Command(name, f"{name}.sh", ())
    return build


def _help(args: list[str]) -> Command:
    if args == []:
        return Command("help", "help.sh", ())
    if [a.lower() for a in args] == ["more"]:
        return Command("help", "help.sh", ("more",))
    raise _usage_error("help")


def _setup(args: list[str]) -> Command:
    # REACHABLE-PLUGIN-NEXT-DESIGN N1, §A8.6: a typed setup asks nothing; the install runs in its own process
    # (`--background`) and the answer returns at once.
    out: list[str] = ["--background"]
    rest = list(args)
    inside = bool(rest) and rest[-1].lower() == "inside"
    if inside:
        rest.pop()
    if len(rest) > 1:
        raise _usage_error("setup")
    if rest:
        if rest[0].lower() in ("yes", "inside", "stop") or rest[0].startswith("-"):
            raise _usage_error("setup")
        out += ["--workspace", rest[0]]
    if inside:
        if not rest:
            raise _usage_error("setup")
        out.append("--replace-apps-inside")
    return Command("setup", "setup.sh", tuple(out))


def _uninstall(args: list[str]) -> Command:
    lowered = [a.lower() for a in args]
    everywhere = bool(lowered) and lowered[0] == "everywhere"
    if everywhere:
        lowered = lowered[1:]
    # Amendment v5.4 P10 (A3): the typed word `purge` also removes the logs and the audit trail.
    purge = bool(lowered) and lowered[0] == "purge"
    if purge:
        lowered = lowered[1:]
    if lowered != []:
        raise _usage_error("uninstall")
    flags = (("--everywhere",) if everywhere else ()) + (("--purge",) if purge else ())
    return Command("uninstall", "uninstall.sh", flags + ("--preview",))


_COMMAND_BUILDERS = {
    "help": _help,
    "status": _no_args("status"),
    "findings": _no_args("findings"),
    "settings": _no_args("settings"),
    "fix": _no_args("fix"),
    "scan": _no_args("scan"),
    "off": _no_args("off"),
    "version": _no_args("version"),
    "setup": _setup,
    "uninstall": _uninstall,
    "continue": lambda args: _answer("continue", args),
    "grab": lambda args: _answer("grab", args),
    "release": lambda args: _answer("release", args),
}


def _answer(name: str, args: list[str]) -> Command:
    if args:
        raise _usage_error(name)
    return Command(name, "", ())  # no script: resolved against the open question, or answered by the owner gate


#: Claude Code records a slash command the user typed (`/reachable:off`) as a user entry whose whole text is these
#: tags, in either order: `<command-message>reachable:off</command-message>`,
#: `<command-name>/reachable:off</command-name>` and, when the user typed words after the command,
#: `<command-args>...</command-args>`. The skill body the host injects after it is a separate `isMeta` entry and is
#: never a typed prompt.
_SLASH_TAG = re.compile(r"[ \t\r\n]*<(command-name|command-message|command-args)>(.*?)</\1>[ \t\r\n]*", re.DOTALL)


def _slash_command(text: str) -> str | None:
    """`/reachable:off` (and its args) for a Claude Code slash-command entry, None for any other text. The whole text
    must be the tags, each once, the name a slash command: anything else around them is not this record."""
    tags: dict[str, str] = {}
    at = 0
    while at < len(text):
        match = _SLASH_TAG.match(text, at)
        if match is None or match.group(1) in tags:
            return None
        tags[match.group(1)] = match.group(2).strip()
        at = match.end()
    name = tags.get("command-name", "")
    message = tags.get("command-message", "")
    if not name.startswith("/") or not message or name[1:] != message:
        return None
    args = tags.get("command-args")  # the record has no args tag when the user typed none
    return f"{tags['command-name']} {args}" if args else tags["command-name"]


def _typed_text(entry: dict) -> str | None:
    """The text of a prompt the user typed, None for any other transcript entry (tool results,
    hook output, meta entries). A slash command the user typed in Claude Code reads as the command
    itself (`/reachable:off`), as the prompt hook received it (N36 (3), §A4.5: the user's own message)."""
    codex = _codex_message(entry)
    if codex is not None:
        role, text = codex
        # Codex adds its own context (environment, AGENTS.md, instructions) as user messages: tag blocks and the
        # AGENTS.md header are never typed; a typed prompt starts with neither.
        if role != "user" or text.startswith("<") or text.startswith("# AGENTS.md"):
            return None
        return text
    blocked = _blocked_prompt(entry)
    if blocked is not None:
        return blocked
    queued = _queued_prompt(entry)
    if queued is not None:
        slash = _slash_command(queued)
        return queued if slash is None else slash
    if _field(entry, "type") != "user" or entry.get("isMeta"):
        return None
    if _not_typed_by_the_user(entry):
        return None
    content = _field(entry, "message", "content")
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        texts = [_field(block, "text") for block in content if _field(block, "type") == "text"]
        if len(texts) != len(content):
            return None  # a tool result is not a typed prompt
        text = "\n".join(texts)
    else:
        raise TranscriptUnreadable(f"transcript message content is {type(content).__name__}: {str(entry)[:200]}")
    if not isinstance(text, str):
        raise TranscriptUnreadable(f"transcript message text is {type(text).__name__}: {str(entry)[:200]}")
    slash = _slash_command(text)
    return text if slash is None else slash


#: Claude Code's own record of a prompt its UserPromptSubmit hook blocked (PND N103 (6)): a `system` entry whose text is
#: this head, the hook's reason, then the typed line after the last `BLOCKED_PROMPT_TAIL`.
BLOCKED_PROMPT_HEAD = "UserPromptSubmit operation blocked by hook:"
BLOCKED_PROMPT_TAIL = "\n\nOriginal prompt: "


def _queued_prompt(entry: dict) -> str | None:
    """N36 (3): a line the user typed while a turn was running. Claude Code queues it and, when the running turn absorbs
    it, records no `user` entry: only an `attachment` of type `queued_command` whose `origin.kind` is `human` (run
    48913518618: `reachable: uninstall` typed during the fix turn was missed, so `continue` found no question). None
    for any other entry."""
    if not isinstance(entry, dict) or entry.get("type") != "attachment":
        return None
    attachment = entry.get("attachment")
    if not isinstance(attachment, dict) or attachment.get("type") != "queued_command":
        return None
    origin = attachment.get("origin")
    if not isinstance(origin, dict) or origin.get("kind") != "human":
        return None
    prompt = attachment.get("prompt")
    if not isinstance(prompt, str):
        raise TranscriptUnreadable(f"queued command has no prompt text: {str(entry)[:200]}")
    return prompt


def _not_typed_by_the_user(entry: dict) -> bool:
    """A `user` entry the host wrote, not the user: Claude Code marks each prompt's `origin`; only `human` is typed
    (a background task's `<task-notification>` is `task-notification`, run 48913518618). An entry with no `origin`
    (older Claude Code) is judged as before."""
    origin = entry.get("origin")
    return isinstance(origin, dict) and origin.get("kind") not in (None, "human")


def _blocked_prompt(entry: dict) -> str | None:
    """PND N103 (6), §M1.1 rule 7: the line the user typed that the prompt hook blocked, read from Claude Code's own
    record of the block (`type` system, `promptSubmitEnding.ending.kind` blocked_by_hook); None for any other entry.
    A blocked prompt has no `user` entry, so this record is the history's proof of the user's typed command (N36 (3))."""
    ending = entry.get("promptSubmitEnding") if isinstance(entry, dict) else None
    ending = ending.get("ending") if isinstance(ending, dict) else None
    if entry.get("type") != "system" or not isinstance(ending, dict) or ending.get("kind") != "blocked_by_hook":
        return None
    content = entry.get("content")
    if not isinstance(content, str) or not content.startswith(BLOCKED_PROMPT_HEAD) or BLOCKED_PROMPT_TAIL not in content:
        raise TranscriptUnreadable(f"blocked prompt record has no typed line: {str(entry)[:200]}")
    reason = ending.get("reason")
    head = f"{BLOCKED_PROMPT_HEAD}\n{reason}{BLOCKED_PROMPT_TAIL}" if isinstance(reason, str) else None
    # The hook's reason is given apart: the typed line is what follows it, whatever either holds.
    text = content[len(head):] if head and content.startswith(head) else content.rsplit(BLOCKED_PROMPT_TAIL, 1)[1]
    slash = _slash_command(text)
    return text if slash is None else slash


def _codex_message(entry: dict) -> tuple[str, str] | None:
    """(role, text) of a Codex rollout message (`response_item` of type `message`, text in `input_text` blocks), None
    for any other entry. Codex adds the prompt hook's stdout as a `developer` message right after the prompt
    (reach_agent/hook_engine.py PROMPT_PUSH; docker/lib/agent_e2e_host.sh host_hook_reply reads the same shape)."""
    if _field(entry, "type") != "response_item" or _field(entry, "payload", "type") != "message":
        return None
    content = _field(entry, "payload", "content")
    if not isinstance(content, list):
        raise TranscriptUnreadable(f"codex message content is {type(content).__name__}: {str(entry)[:200]}")
    texts = [_field(block, "text") for block in content if _field(block, "type") == "input_text"]
    return _field(entry, "payload", "role"), "\n".join(texts)


def _hook_reply(entry: dict) -> str | None:
    codex = _codex_message(entry)
    if codex is not None:
        return codex[1] if codex[0] == "developer" else None
    if _field(entry, "type") != "attachment":
        return None
    if _field(entry, "attachment", "type") != "hook_additional_context":
        return None
    if _field(entry, "attachment", "hookEvent") != "UserPromptSubmit":
        return None
    content = _field(entry, "attachment", "content")
    return "\n".join(content) if isinstance(content, list) else str(content)


def _host_transcript_roots() -> tuple[Path, ...]:
    """The folders the hosts keep session histories in: Claude Code `<config>/projects`, Codex
    `<home>/sessions`. CLAUDE_CONFIG_DIR and CODEX_HOME move them, as they move the hosts."""
    claude = Path(os.environ["CLAUDE_CONFIG_DIR"]) if "CLAUDE_CONFIG_DIR" in os.environ else Path.home() / ".claude"
    codex = Path(os.environ["CODEX_HOME"]) if "CODEX_HOME" in os.environ else Path.home() / ".codex"
    return (claude / "projects", codex / "sessions")


def _check_host_transcript(path: Path) -> None:
    """Tracker C-2: a forged history (an agent's file named in a payload it sends the hook itself) is
    refused: the file must resolve inside a host's own folder, be a regular file and be the user's."""
    real = path.resolve(strict=True)
    roots = [root.resolve() for root in _host_transcript_roots()]
    if not any(real.is_relative_to(root) for root in roots):
        raise TranscriptUnreadable(f"transcript {real} is outside the hosts' folders {[str(r) for r in roots]}")
    info = real.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        raise TranscriptUnreadable(f"transcript {real} is not a regular file owned by this user")


def open_question(transcript_path: str, current: str) -> Command | None:
    """The question the user's previous typed message asked, None when there is none (§16i I1)."""
    turn = _open_turn(transcript_path, current)
    return None if turn is None else turn[0]


def _last_turn(transcript_path: str, current: str) -> tuple[str, list[str]] | None:
    """The user's previous typed message in this session and the hook's replies to it; None when there is none.
    Any typed message after it closes it."""
    if not isinstance(transcript_path, str):
        raise TranscriptUnreadable(f"payload transcript_path is {type(transcript_path).__name__}, not a path")
    path = Path(transcript_path)
    if not path.exists():
        return None  # the session's first message: nothing was asked yet
    _check_host_transcript(path)
    entries = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    turns: list[tuple[str, list[str]]] = []  # (typed prompt, hook replies after it)
    for entry in entries:
        typed = _typed_text(entry)
        if typed is not None:
            turns.append((typed, []))
            continue
        reply = _hook_reply(entry)
        if reply is not None and turns:
            turns[-1][1].append(reply)
    # A mistyped command's "Did you mean" turn is skipped: what was open before it stays open.
    turns = [turn for turn in turns if not (turn[1] and all(is_did_you_mean(reply) for reply in turn[1]))]
    # The host may already have written the message being answered: it has no reply yet.
    if turns and not turns[-1][1] and turns[-1][0].strip() == current.strip():
        turns.pop()
    return turns[-1] if turns else None


def _open_turn(transcript_path: str, current: str) -> tuple[Command, list[str]] | None:
    """The open question and the hook's replies to it, None when there is none (§16i I1).

    Asked means: the previous typed prompt in this session parses to `uninstall` or `setup`, and the hook's reply to
    it holds the question line. Any typed message in between closes it.
    """
    turn = _last_turn(transcript_path, current)
    if turn is None:
        return None
    prompt, replies = turn
    try:
        asked = parse(prompt)
    except Refused as exc:
        # The previous message was a refused `reachable:` line: it asked no question.
        print(f"prompt_command: previous message asked nothing: {type(exc).__name__}: {exc}", file=sys.stderr)
        return None
    if asked is None:
        return None
    # The questions left: uninstall and the separate §S12 login-item cleanup prompt. Setup consent was removed (N1).
    if asked.name not in ("uninstall", "setup") or not any(UNINSTALL_QUESTION in reply for reply in replies):
        return None
    return asked, replies


def _resolve_answer(command: Command, payload: dict, current: str) -> Command | str:
    """`continue` → the command that carries out an uninstall or the separate §S12 login-item cleanup question.
    Setup has no install-consent question (N1); not typing `continue` keeps the login item in place. N51 retires
    `exit`."""
    turn = _open_turn(payload["transcript_path"], current)
    asked = None if turn is None else turn[0]
    if asked is None:
        return NOTHING_TO_CONTINUE
    if asked.name == "uninstall":
        kept = tuple(a for a in asked.args if a != "--preview")
        return Command("uninstall", "uninstall.sh", kept + ("--yes", "--no-export"))
    if asked.name == "setup":
        return Command("setup", "setup.sh", ("--remove-login-items",))
    raise ValueError(f"no carry-out for question {asked.name!r}")


def _prompt_text(payload: dict) -> str:
    """The user's message in the host's prompt payload (Claude Code / Codex `prompt`)."""
    prompt = payload["prompt"]
    if not isinstance(prompt, str):
        raise TypeError(f"prompt payload field 'prompt' is {type(prompt).__name__}, not a string")
    return prompt


#: `background_setup.STATE_DIR` (this script runs without the runtime, so it cannot import it; a test keeps them equal).
SETUP_STATE_DIR = "setup-running"


def setup_unfinished() -> bool:
    """Setup's state folder is there with no exit code: setup is running, or was interrupted (D28)."""
    state = Path(os.environ.get("REACHABLE_HOME") or Path.home() / ".reachable") / SETUP_STATE_DIR
    return state.is_dir() and not (state / "exit").is_file()


#: Every plugin package's own metadata (`plugin_packages`: `reachable-plugin.json`, beside `scripts/`).
PACKAGE_METADATA = "reachable-plugin.json"


def plugin_build(package_root: Path) -> str:
    """The build this plugin belongs to: a local build's stamp (`.reachable-runtime-build`, with its `+g<commit>`),
    else the package's own version (a release plugin has no stamp), as setup.sh's `reachable_wanted`."""
    stamp = Path(package_root) / ".reachable-runtime-build"
    if stamp.is_file():
        return stamp.read_text(encoding="utf-8").strip()
    version = json.loads((Path(package_root) / PACKAGE_METADATA).read_text(encoding="utf-8"))["version"]
    if not isinstance(version, str) or not version:
        raise ValueError(f"{PACKAGE_METADATA} names no version: {version!r}")
    return version


def _builds(scripts_dir: Path) -> tuple[str, str] | None:
    """(the runtime build installed, the build this plugin belongs to), None when no runtime is installed (§16h H4,
    the same facts as the wrappers' `_runtime_build_check_shell`)."""
    venv_lib = Path(os.environ.get("REACHABLE_HOME") or Path.home() / ".reachable") / "venv" / "lib"
    found = sorted(venv_lib.glob("python3*/site-packages/reachable-*.dist-info"))
    if not found:
        return None
    return found[0].name.removeprefix("reachable-").removesuffix(".dist-info"), plugin_build(Path(scripts_dir).parent)


def runtime_is_another_build(scripts_dir: Path) -> bool:
    """The installed runtime is a different build than the one this plugin was stamped with."""
    builds = _builds(scripts_dir)
    return builds is not None and builds[0] != builds[1]


_RELEASE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:(a|b|rc)(\d+))?")
_PRE_ORDER = {"a": 0, "b": 1, "rc": 2, None: 3}


def _release_key(build: str) -> tuple[int, ...] | None:
    """`1.0.0b291+g06836c2e6` → a key that orders releases (the part before `+`); None when it is not one."""
    match = _RELEASE.match(build)
    if match is None:
        return None
    major, minor, patch, pre, number = match.groups()
    return int(major), int(minor), int(patch), _PRE_ORDER[pre], int(number or 0)


def runtime_is_newer(scripts_dir: Path) -> str | None:
    """The installed runtime's build when it is a later release than this plugin's (a chat left open across an
    update); None otherwise, and when the order cannot be told (two local builds of one release)."""
    builds = _builds(scripts_dir)
    return None if builds is None or not is_newer_release(*builds) else builds[0]


def is_newer_release(have: str, wanted: str) -> bool:
    """`have` is a later release than `wanted`; False when the order cannot be told (two local builds of one
    release). setup.sh asks the same question through this function (`plugin_packages`, N45)."""
    have_key, wanted_key = _release_key(have), _release_key(wanted)
    return have_key is not None and wanted_key is not None and have_key > wanted_key


#: Al 2026-12-01: a chat opened before an update still runs the older plugin; its setup would put the older runtime
#: back over the newer one for every app. It does nothing and says how to get the new one.
NEWER_RUNTIME = ("Reachable on this computer was updated ({have}) after this chat started. Start a new chat to use "
                 "it; nothing was changed.")


#: The owner gate's "go": the command runs (no owner to ask, or no answer from the runtime).
_GATE_GO = {"action": "go", "line": None, "after": None}
#: The answers the gate can give (`hook_engine.owner_gate`). "done": the line is the whole answer (N46 `release`).
_GATE_ACTIONS = ("go", "refuse", "took_over", "done")
#: [True] once this hook's owner gate ran `reachctl hook-check` (for a set-up app the daemon then opened the typed
#: command's turn, N94), so `main` ends that turn after blocking the prompt (`end_command_turn`).
_GATE_ANSWERED = [False]
#: The longest the gate is waited for, so a gate that hangs still leaves the command its own time inside the hook's
#: limit (the hook's timeout covers one command run, `plugin_packages`: `prompt_command_seconds`).
GATE_TIMEOUT_SECONDS = 15.0


def owner_gate(payload: dict, host: str, typed: str, resolved: str, *, timeout: float) -> dict:
    """One-session P2-P4, asked of the daemon before a typed command runs (B5, §A8.5 `prompt.before`: the daemon owns
    the owner record and decides, `hook_engine.owner_gate`); the pinned launcher sends it as the Hook role
    (`reachctl hook-check ... --gate-command`): {"action": "go" | "refuse" | "took_over", "line": the line to show or
    None, "after": the typed prompt the P2 line answered (takeover), "elsewhere": for `fix`, the answer that says the
    owning session does the work}. With no runtime installed no app is set up, so there is no owner to ask.

    §A3.5 fail open: a gate that fails (an exit other than 0, no answer in time, an answer that is not the gate's
    JSON) is "go", said on stderr (the hook's log) and named in "failed"; the command runs, so `off`, `status`
    and `help` never depend on the runtime or the daemon. `grab` and `release`, which only the gate can carry out, say
    the reason instead (`run`)."""
    reachctl = Path(os.environ.get("REACHABLE_REACHCTL_BIN") or (
        Path(os.environ.get("REACHABLE_HOME") or Path.home() / ".reachable") / "venv" / "bin" / "reachctl"))
    if not reachctl.is_file():
        return dict(_GATE_GO)
    if setup_unfinished():
        # D28 (2)/(4): while setup runs (or was interrupted) every command answers only "still configuring" (or
        # "interrupted"), from its own script; the runtime may be half replaced, so it is not asked who owns the app
        # (field case 2026-11-30: an upgrade's `reachable: status` was blocked with "could not read ... (exit 1)").
        return {**_GATE_GO, "failed": "setup is still running"}
    try:
        done = subprocess.run(
            [str(reachctl), "hook-check", f"--tool={host}", "--event=pre_submit_prompt", f"--gate-command={typed}",
             f"--gate-resolved={resolved}"],
            input=json.dumps(payload), cwd=payload["cwd"], capture_output=True, text=True,
            timeout=min(timeout, GATE_TIMEOUT_SECONDS))
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"prompt_command: owner gate failed, the command runs: {type(exc).__name__}: {exc}", file=sys.stderr)
        return {**_GATE_GO, "failed": f"no answer from Reachable: {type(exc).__name__}"}
    # The gate reached `reachctl hook-check`: for a set-up app its prompt event opened this command's turn (N94) before
    # any answer, so the turn is ended after the block (`end_command_turn`), whatever the gate answered.
    _GATE_ANSWERED[0] = True
    if done.returncode != 0:
        print(f"prompt_command: owner gate exit {done.returncode}, the command runs: {done.stderr.strip()[-400:]}",
              file=sys.stderr)
        return {**_GATE_GO, "failed": f"Reachable stopped with exit {done.returncode}"}
    lines = done.stdout.strip().splitlines()
    try:
        answer = json.loads(lines[-1]) if lines else None
    except json.JSONDecodeError as exc:
        print(f"prompt_command: owner gate answer is not JSON, the command runs: {exc}: {lines[-1][:400]}",
              file=sys.stderr)
        return {**_GATE_GO, "failed": "Reachable's answer could not be read"}
    if not isinstance(answer, dict) or answer.get("action") not in _GATE_ACTIONS or (
            answer["action"] != "go" and not isinstance(answer.get("line"), str)):
        print(f"prompt_command: owner gate answer is not the gate's, the command runs: {done.stdout.strip()[-400:]}",
              file=sys.stderr)
        return {**_GATE_GO, "failed": "Reachable's answer could not be read"}
    return answer


#: The words of every `fix` answer that hands work to the agent (`app_setting._fix_now_part`).
_HANDS_WORK = "go to your agent"


def _with_line(line: str | None, text: str) -> str:
    return text if not line else f"{line}\n\n{text}" if text else line


def run(payload: dict, scripts_dir: Path, *, host: str, timeout: float) -> tuple[int, str]:
    """(exit code, text to show the user); NOT_A_COMMAND and '' when the agent gets the message."""
    _GATE_ANSWERED[0] = False
    message = _prompt_text(payload)
    try:
        command = parse(message)
    except Refused as exc:
        print(f"prompt_command: refused: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 0, str(exc)  # one line: UNKNOWN_COMMAND (§5.2) or the command's usage line (§16i I1)
    if command is None:
        return NOT_A_COMMAND, ""
    if command.name == CONFIRM:
        return 0, confirm(command.args[0], host=host, transcript=payload.get("transcript_path"), timeout=timeout)
    typed, answered = command.name, None
    if command.name == "continue":
        try:
            resolved = _resolve_answer(command, payload, message)
        except (TranscriptUnreadable, json.JSONDecodeError) as exc:
            print(f"prompt_command: {command.name}: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 0, TRANSCRIPT_UNREADABLE.format(command=command.name)
        if isinstance(resolved, str):
            answered = resolved
        else:
            command = resolved
    if command.name == "setup" and (newer := runtime_is_newer(scripts_dir)) is not None:
        print(f"prompt_command: setup: the runtime {newer} is newer than this plugin; not downgraded", file=sys.stderr)
        return 0, NEWER_RUNTIME.format(have=newer)
    if command.name == "setup" and runtime_is_another_build(scripts_dir):
        # Field case 2026-12-01: the old runtime's daemon refused the setup that would update it (its owner gate
        # predates N43), so the new plugin could never replace it. A setup that updates the runtime is not gated; the
        # updated daemon decides ownership from then on (`reachable: grab`).
        print("prompt_command: setup: the runtime is another build; the owner gate is skipped", file=sys.stderr)
        gate = dict(_GATE_GO)
    else:
        gate = owner_gate(payload, host, typed,
                          "" if answered is not None or command.name == typed else command.name, timeout=timeout)
    if gate["action"] in ("refuse", "done"):
        return 0, gate["line"]  # "done": the gate's line is the whole answer (`release`)
    if gate["action"] == "took_over":
        if command.name != "setup":  # a typed setup took the app over itself: it runs below
            return 0, gate["line"]  # O6
    if command.name == "release":
        # N46: the gate answered "go": the app is not set up, this chat's agent could not be identified, or no
        # runtime is installed; this chat owns nothing. A gate that could not be asked is said as such.
        if gate.get("failed"):
            return 0, OWNER_UNKNOWN.format(reason=gate["failed"], command=typed)
        return 0, NOT_HERE
    if command.name == "grab":
        if gate.get("failed"):
            # §M1.1 rule 8: a grab the gate could not carry out did not happen; said, never a status in its place.
            return 0, OWNER_UNKNOWN.format(reason=gate["failed"], command=typed)
        # Al 2026-12-01: `grab` in the owning chat (or with no runtime to ask) says so through status, which names
        # the chat Reachable runs in, or says the app is not set up.
        command = Command("status", "status.sh", ())
    # The takeover line (O6) leads the answer of the setup it let through; only the refusal's own line is dropped.
    told = gate["line"] if gate["action"] in ("go", "took_over") else None
    if answered is not None:
        return 0, _with_line(told, answered)
    if command.name == "setup":
        try:
            cwd = launch_folder(payload, host)
        except LaunchFolderUnknown as exc:
            print(f"prompt_command: setup: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 0, _with_line(told, LAUNCH_FOLDER_UNKNOWN)
        code, text = _run_command(command, payload, scripts_dir, timeout=timeout, cwd=cwd, host=host)
    else:
        code, text = _run_command(command, payload, scripts_dir, timeout=timeout, host=host)
    if gate.get("elsewhere") and _HANDS_WORK in text:
        # Al 2026-11-29: the app is set to Fix, but the owning session gets the batches: say so, and offer the move.
        return code, gate["elsewhere"]
    return code, _with_line(told, text)


def confirm(code: str, *, host: str, transcript: object, timeout: float) -> str:
    """§A4.5: the code the user typed, sent to the daemon by the pinned launcher (`reachctl presence-confirm`, the
    code, the host and the session history it names on stdin, never in argv); the daemon's words. On Claude Code the
    daemon looks for the message in that history at the click (N36 (3)). Not owner-gated: a code belongs to the page
    that showed it, not to a chat."""
    reachctl = Path(os.environ.get("REACHABLE_REACHCTL_BIN") or (
        Path(os.environ.get("REACHABLE_HOME") or Path.home() / ".reachable") / "venv" / "bin" / "reachctl"))
    if not reachctl.is_file():
        print(f"prompt_command: confirm: no runtime launcher at {reachctl}", file=sys.stderr)
        return CONFIRM_NO_RUNTIME
    try:
        sent = json.dumps({"code": code, "host": host, "transcript": transcript if isinstance(transcript, str) else None})
        done = subprocess.run([str(reachctl), "presence-confirm"], input=sent, capture_output=True, text=True,
                              timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        print(f"prompt_command: confirm: {type(exc).__name__}: {exc}", file=sys.stderr)
        return f"`reachable: confirm` didn't answer within {int(timeout)} s; nothing was confirmed."
    if done.stderr.strip():
        print(f"prompt_command: confirm: {done.stderr.strip()[-400:]}", file=sys.stderr)
    return done.stdout.strip() or f"`reachable: confirm` failed (exit {done.returncode}); nothing was confirmed."


class LaunchFolderUnknown(ValueError):
    """The folder the agent was opened in cannot be told from what the host sent; the text says why."""


#: Said when setup cannot tell the folder the agent was opened in (nothing is installed).
LAUNCH_FOLDER_UNKNOWN = ("Reachable couldn't tell which folder your agent was opened in, so setup did nothing. "
                         "Start a new chat in your app's folder and type `reachable: setup` there.")


def _claude_project_folder_name(folder: str) -> str:
    """Claude Code's name for a session's project folder under `<config>/projects`: every character that is not a
    letter or a digit becomes "-" (`/Users/me/app` → `-Users-me-app`)."""
    return re.sub(r"[^A-Za-z0-9]", "-", folder)


def launch_folder(payload: dict, host: str) -> str:
    """The folder the agent was opened in (REACHABLE-PLUGIN-NEXT-DESIGN §S5, §S6), where setup runs.

    Claude Code: `CLAUDE_PROJECT_DIR`, which stays at the session's start folder while the payload `cwd` follows
    every `cd` (measured 2026-11-30), checked against the transcript's project folder when the transcript lies in
    the host's projects folder. Codex (N18, until measured live): the payload `cwd`; setup is typed in a fresh chat,
    so the shell has not moved."""
    if host == "codex":
        return str(payload["cwd"])
    if host != "claude-code":
        raise ValueError(f"no launch folder source for host {host!r} (§S6)")
    folder = os.environ.get("CLAUDE_PROJECT_DIR")
    if not folder:
        raise LaunchFolderUnknown("CLAUDE_PROJECT_DIR is not set in the prompt hook")
    transcript = payload.get("transcript_path")
    if isinstance(transcript, str) and transcript:
        projects = _host_transcript_roots()[0].resolve()
        parent = Path(transcript).resolve().parent
        if parent.parent == projects and parent.name != _claude_project_folder_name(folder):
            raise LaunchFolderUnknown(f"CLAUDE_PROJECT_DIR {folder} does not match the transcript folder "
                                      f"{parent.name}")
    if not Path(folder).is_dir():
        raise LaunchFolderUnknown(f"CLAUDE_PROJECT_DIR {folder} is not a folder")
    return folder


#: REACHABLE-PLUGIN-NEXT-DESIGN N36 (3) (B6): what the typed command passes on to the daemon (`reachctl vibe app-mode`,
#: `command.run`): the host, and the session history and id the host named in this prompt's payload. Never inherited:
#: only this hook sets them, from the payload.
TYPED_ENV = {"REACHABLE_TYPED_HOST": None, "REACHABLE_TYPED_TRANSCRIPT": "transcript_path",
             "REACHABLE_TYPED_SESSION": "session_id"}
#: The build of the plugin this chat loaded (`plugin_build`): status says whether THIS chat must restart (2026-12-01).
TYPED_PLUGIN_BUILD = "REACHABLE_TYPED_PLUGIN_BUILD"


def _run_command(command: Command, payload: dict, scripts_dir: Path, *, timeout: float, host: str,
                 cwd: str | None = None) -> tuple[int, str]:
    if cwd is None:
        cwd = payload["cwd"]  # Claude Code sends the shell's folder with every prompt
    # The user typed this command: what it starts (a background setup outlives this hook) is not
    # the agent's, so the agent-session marker is dropped (§16i I2, D6).
    env = {k: v for k, v in os.environ.items()
           if k != "CLAUDE_CODE_CHILD_SESSION" and k not in TYPED_ENV and k != TYPED_PLUGIN_BUILD}
    env["REACHABLE_TYPED_COMMAND"] = "1"
    for name, field in TYPED_ENV.items():
        value = host if field is None else payload.get(field)
        if isinstance(value, str) and value:
            env[name] = value
    try:
        env[TYPED_PLUGIN_BUILD] = plugin_build(Path(scripts_dir).parent)
    except (OSError, ValueError, KeyError) as exc:
        # Said in the hook's log; status then does not say which chat's plugin is old.
        print(f"prompt_command: {command.name}: this plugin's build could not be read: {type(exc).__name__}: {exc}",
              file=sys.stderr)
    try:
        done = subprocess.run(
            [str(scripts_dir / command.script), *command.args],
            cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        print(f"prompt_command: {command.name}: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 0, f"`reachable: {command.name}` didn't answer within {int(timeout)} s. Type it again."
    text = (done.stdout + ("\n" + done.stderr if done.stderr.strip() else "")).strip()
    if done.returncode != 0 and not text:
        text = COMMAND_FAILED.format(command=command.name, code=done.returncode)
    if command.name == "uninstall" and "--preview" in command.args and done.returncode == 0:
        shown, found, details = text.partition(_DETAILS_LINE)
        text = shown.rstrip() + "\n" + UNINSTALL_QUESTION
        if found and details.strip():
            text += "\n\n" + DETAILS_FOR_AGENT + _DETAILS_LINE + details
    elif command.name == "uninstall" and done.returncode == 0:
        # Rev 6 §6.4: "Paths only on `details`." After `continue` the removed paths are not relayed.
        text = text.partition(_DETAILS_LINE)[0].rstrip()
    return 0, text


def _setup_started(payload: dict, text: str) -> bool:
    """The typed command was `setup` and its answer says it started an install, an update or a connect."""
    try:
        command = parse(_prompt_text(payload))
    except Refused as exc:
        print(f"prompt_command: setup wait: not a command: {type(exc).__name__}: {exc}", file=sys.stderr)
        return False
    if command is None or command.name != "setup":
        return False
    if SETUP_OFF_LINE in text or ALREADY_SET_UP_OFF_PART in text:
        return False  # §M4 row 19 (Al 2026-12-06): an app saved Off is not waited for
    return any(line.startswith(SETUP_STARTED_STARTS) for line in text.splitlines())


def main(argv: list[str]) -> int:
    """`prompt_command.py <host> <timeout seconds>`; the host's prompt payload on stdin."""
    if len(argv) != 2:
        print("usage: prompt_command.py <host> <timeout seconds>", file=sys.stderr)
        return 1
    host, timeout = argv[0], float(argv[1])
    if host not in ("claude-code", "codex"):
        raise ValueError(f"no prompt-hook output format for host {host!r} (design §16i I1)")
    payload = json.load(sys.stdin)
    try:
        code, text = run(payload, Path(__file__).resolve().parent, host=host, timeout=timeout)
    except Exception as exc:
        # §M1.1 rule 8: only a crashed parse blocks the message (this script exits non-zero, the launcher blocks).
        # A failure after the message was read as a command answers that command's failed line, so `off` always answers.
        word = _command_word(payload)
        if word is None:
            raise
        print(f"prompt_command: {word} failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        code, text = 0, COMMAND_FAILED.format(command=word, code=1)
    if code == NOT_A_COMMAND:
        return NOT_A_COMMAND
    if _relays(payload):
        print(json.dumps(_relay(payload, text, host)))
    else:
        # PND §M1.1 rule 7 (Al 2026-12-11): the typed line and the answer never reach the model. The host runs no turn
        # and so no end-of-turn hook for a blocked prompt: the turn the owner gate opened for it (N94) ends here.
        if _GATE_ANSWERED[0]:
            end_command_turn(payload, host=host, timeout=timeout)
        print(json.dumps(_block(text)))
    return 0


def _command_word(payload: dict) -> str | None:
    """The command word the user typed; None when the message is not one (a parse that crashes raises)."""
    try:
        command = parse(_prompt_text(payload))
    except Refused as exc:
        print(f"prompt_command: not a command: {type(exc).__name__}: {exc}", file=sys.stderr)
        return None
    return None if command is None else command.name


#: PND §M1.1 rule 7's exceptions, still relayed through the agent: `setup` (its turn starts the Claude Code wait, §S10
#: activation) and `uninstall` with its `continue` (rule 10 reads the question back from the session history, where
#: only a relayed answer is written; nothing may be stored).
RELAYED_COMMANDS = ("setup", "uninstall", "continue")


def _relays(payload: dict) -> bool:
    """PND §M1.1 rule 7: only `RELAYED_COMMANDS` still reach the agent. Every other `reachable:` line, a refused one
    included, is blocked."""
    try:
        command = parse(_prompt_text(payload))
    except Refused as exc:
        print(f"prompt_command: relay check: refused: {type(exc).__name__}: {exc}", file=sys.stderr)
        return False
    return command is not None and command.name in RELAYED_COMMANDS


def _block(text: str) -> dict:
    """PND §M1.1 rule 7, §A4.5: the prompt is blocked and the user sees the reason (reachctl's answer); neither the
    typed line nor the answer enters the model's context. Every command but `RELAYED_COMMANDS`, `confirm` included."""
    return {"decision": "block", "reason": text}


def end_command_turn(payload: dict, *, host: str, timeout: float) -> None:
    """PND §M1.1 rule 7, N94: a blocked prompt runs no host turn, so no Stop hook ever ends the turn the owner gate
    opened for the typed command (the command's records carry its ID). The turn end is sent as `host`'s own stop for
    the same chat: a command turn (N84) is handed nothing at its end, and Reachable's wake (K.3, which holds while the
    owner has an open turn) can then start the agent's turn, as after Fix chosen on the page (§M1.2 `fix` hands work).
    The answer already stands: a failure is said on stderr (the hook's log) and the turn ends at the chat's next
    prompt (§A3.5 fail open)."""
    reachctl = Path(os.environ.get("REACHABLE_REACHCTL_BIN") or (
        Path(os.environ.get("REACHABLE_HOME") or Path.home() / ".reachable") / "venv" / "bin" / "reachctl"))
    stop = {**payload, "hook_event_name": "Stop", "stop_hook_active": False}
    stop.pop("prompt", None)
    try:
        done = subprocess.run([str(reachctl), "hook-check", f"--tool={host}", "--event=stop"],
                              input=json.dumps(stop), cwd=payload["cwd"], capture_output=True, text=True,
                              timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"prompt_command: command turn end failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return
    if done.returncode != 0:
        print(f"prompt_command: command turn end: reachctl hook-check exit {done.returncode}: "
              f"{done.stderr.strip()[-400:]}", file=sys.stderr)


def _relay(payload: dict, text: str, host: str) -> dict:
    # Claude Code UserPromptSubmit (design §16i I1, Al 2026-11-22), `RELAYED_COMMANDS` only since PND §M1.1 rule 7: the
    # command already ran here. The prompt goes on to the agent with the output and one instruction to relay it verbatim.
    context = RELAY_INSTRUCTION + "\n\n" + text
    if host == "claude-code" and _setup_started(payload, text):
        launcher = Path(__file__).resolve().parent.parent / "bin" / "reachable-hook"
        again = any(line.startswith(ALREADY_SET_UP_START) for line in text.splitlines())
        ask = SETUP_AGAIN_WAIT_LINE if again else SETUP_WAIT_LINE
        context = FIX_RELAY_INSTRUCTION + "\n\n" + text + "\n\n" + ask.format(launcher=launcher)
    return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": context}}


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
