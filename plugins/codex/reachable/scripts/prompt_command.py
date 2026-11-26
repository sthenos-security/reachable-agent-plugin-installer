# Copyright (c) 2026 Sthenos Security.
"""The user's typed `reachable: <command>`, run by the prompt hook (unified design §16i I1).

Shipped as `scripts/prompt_command.py` in every plugin package and run by `bin/reachable-hook
pre_submit_prompt` with the host's prompt payload on stdin, before the agent sees the message. It
must work before Reachable is installed, so it uses the standard library only.

    message := "reachable:" SP* command (SP+ arg)*      (also "/reachable:" and "/reachable ")
    command := help | setup | status | findings | settings | uninstall | continue | exit

The whole message, trimmed, on one line. Anything else is not a command: exit NOT_A_COMMAND,
print nothing, and the host hands the message to the agent unchanged. A command is run as an
argument list (never through a shell); its output is shown to the user and the turn ends.

`setup` and `uninstall` ask a question; the user's next typed message answers it with `continue` or
`exit`. Nothing is written to remember the question (§16i I3): it is read back from the session
transcript the host names in the payload (`transcript_path`).
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

#: Exit code: the message is not a Reachable command; the agent gets it unchanged.
NOT_A_COMMAND = 3
RELAY_INSTRUCTION = ("Reachable has already handled this command; do not run anything. Reply to the user "
                     "with exactly the text below and nothing else, as plain text, stopping before any line "
                     "that starts with \"Not for the reply:\":")
#: §16d D26 (3): the uninstall preview shows 3 lines; every path waits until the user says "details".
DETAILS_FOR_AGENT = 'Not for the reply: only if the user then says "details", reply with exactly the list below.'
_DETAILS_LINE = "\nDetails:"

#: Unified §16i I1: `reachable:` or `/reachable:`, the colon required. Without it a sentence that
#: starts with the word ("Reachable found 3 problems, fix them") never reached the agent (audit AC0).
_PREFIX = re.compile(r"^/?reachable:[ \t]*(.*)$", re.IGNORECASE)

COMMANDS = ("help", "setup", "status", "findings", "settings", "uninstall", "continue", "exit")

#: The question lines (§16i I1). setup.sh prints SETUP_QUESTION; the hook appends UNINSTALL_QUESTION
#: to the uninstall preview. `continue` finds the open question by these lines in the hook's reply.
SETUP_QUESTION = "To go ahead, type `reachable: continue`. To stop, type `reachable: exit`."
UNINSTALL_QUESTION = "To remove it, type `reachable: continue`. To keep it, type `reachable: exit`."
NOTHING_TO_CONTINUE = "There's nothing to continue. Type `reachable: setup` to set up Reachable."
NOTHING_TO_STOP = "Nothing to stop."
SETUP_DECLINED = "OK, nothing changed. Type `reachable: setup` when you're ready."
UNINSTALL_DECLINED = "OK, Reachable stays installed."

USAGE = {
    "help": "reachable: help [more]",
    "status": "reachable: status",
    "findings": "reachable: findings",
    "settings": "reachable: settings",
    "setup": "reachable: setup [<folder>] [inside]   or   reachable: setup stop",
    "uninstall": "reachable: uninstall [everywhere]",
    "continue": "reachable: continue",
    "exit": "reachable: exit",
}


class Refused(Exception):
    """A message that starts with `reachable:` but is outside the grammar; the text says why."""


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
    match = _PREFIX.match(text)
    if match is None:
        return None
    rest = match.group(1).strip()
    try:
        words = shlex.split(rest)
    except ValueError as exc:
        raise Refused(f"Couldn't read that command ({exc}).") from exc
    if not words:
        return Command("help", "help.sh", ())
    name, args = words[0].lower(), words[1:]
    if name not in COMMANDS:
        raise Refused(f"`reachable: {words[0]}` isn't a Reachable command.")
    return _COMMAND_BUILDERS[name](args)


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
    lowered = [a.lower() for a in args]
    if lowered == ["stop"]:
        return Command("setup", "setup.sh", ("--stop",))
    out: list[str] = []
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
    if lowered != []:
        raise _usage_error("uninstall")
    return Command("uninstall", "uninstall.sh", (("--everywhere",) if everywhere else ()) + ("--preview",))


_COMMAND_BUILDERS = {
    "help": _help,
    "status": _no_args("status"),
    "findings": _no_args("findings"),
    "settings": _no_args("settings"),
    "setup": _setup,
    "uninstall": _uninstall,
    "continue": lambda args: _answer("continue", args),
    "exit": lambda args: _answer("exit", args),
}


def _answer(name: str, args: list[str]) -> Command:
    if args:
        raise _usage_error(name)
    return Command(name, "", ())  # resolved against the open question by run()


def _typed_text(entry: dict) -> str | None:
    """The text of a prompt the user typed, None for any other transcript entry (tool results,
    hook output, meta entries)."""
    if entry["type"] != "user" or entry.get("isMeta"):
        return None
    content = entry["message"]["content"]
    if isinstance(content, str):
        return content
    texts = [block["text"] for block in content if block["type"] == "text"]
    if len(texts) != len(content):
        return None  # a tool result is not a typed prompt
    return "\n".join(texts)


def _hook_reply(entry: dict) -> str | None:
    if entry["type"] != "attachment":
        return None
    attachment = entry["attachment"]
    if attachment["type"] != "hook_additional_context" or attachment["hookEvent"] != "UserPromptSubmit":
        return None
    content = attachment["content"]
    return "\n".join(content) if isinstance(content, list) else str(content)


def open_question(transcript_path: str, current: str) -> Command | None:
    """The question the user's previous typed message asked, None when there is none (§16i I1).

    Asked means: the previous typed prompt in this session parses to `setup` or `uninstall`, and the
    hook's reply to it holds the question line. Any typed message in between closes it.
    """
    path = Path(transcript_path)
    if not path.exists():
        return None  # the session's first message: nothing was asked yet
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
    # The host may already have written the message being answered: it has no reply yet.
    if turns and not turns[-1][1] and turns[-1][0].strip() == current.strip():
        turns.pop()
    if not turns:
        return None
    prompt, replies = turns[-1]
    try:
        asked = parse(prompt)
    except Refused as exc:
        # The previous message was a refused `reachable:` line: it asked no question.
        print(f"prompt_command: previous message asked nothing: {type(exc).__name__}: {exc}", file=sys.stderr)
        return None
    if asked is None:
        return None
    line = {"setup": SETUP_QUESTION, "uninstall": UNINSTALL_QUESTION}.get(asked.name)
    if line is None or "--stop" in asked.args or not any(line in reply for reply in replies):
        return None
    return asked


def _resolve_answer(command: Command, payload: dict, current: str) -> Command | str:
    """`continue` → the command that carries out the question; `exit` or no question → the text."""
    asked = open_question(payload["transcript_path"], current)
    if command.name == "exit":
        if asked is None:
            return NOTHING_TO_STOP
        return SETUP_DECLINED if asked.name == "setup" else UNINSTALL_DECLINED
    if asked is None:
        return NOTHING_TO_CONTINUE
    if asked.name == "setup":
        return Command("setup", "setup.sh", asked.args + ("--consent", "yes", "--background"))
    if asked.name == "uninstall":
        kept = tuple(a for a in asked.args if a != "--preview")
        return Command("uninstall", "uninstall.sh", kept + ("--yes", "--no-export"))
    raise ValueError(f"no carry-out for question {asked.name!r}")


def _prompt_text(payload: dict) -> str:
    """The user's message in the host's prompt payload (Claude Code / Codex `prompt`)."""
    prompt = payload["prompt"]
    if not isinstance(prompt, str):
        raise TypeError(f"prompt payload field 'prompt' is {type(prompt).__name__}, not a string")
    return prompt


def run(payload: dict, scripts_dir: Path, *, timeout: float) -> tuple[int, str]:
    """(exit code, text to show the user); NOT_A_COMMAND and '' when the agent gets the message."""
    message = _prompt_text(payload)
    try:
        command = parse(message)
    except Refused as exc:
        print(f"prompt_command: refused: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 0, f"{exc}\nThe Reachable commands: " + ", ".join(f"`reachable: {c}`" for c in COMMANDS) + "."
    if command is None:
        return NOT_A_COMMAND, ""
    if command.name in ("continue", "exit"):
        resolved = _resolve_answer(command, payload, message)
        if isinstance(resolved, str):
            return 0, resolved
        command = resolved
    cwd = payload["cwd"]  # Claude Code sends the session folder with every prompt
    # The user typed this command: what it starts (a background setup outlives this hook) is not
    # the agent's, so the agent-session marker is dropped (§16i I2, D6).
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CODE_CHILD_SESSION"}
    env["REACHABLE_TYPED_COMMAND"] = "1"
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
        text = f"`reachable: {command.name}` failed (exit {done.returncode})."
    if command.name == "uninstall" and "--preview" in command.args and done.returncode == 0:
        shown, found, details = text.partition(_DETAILS_LINE)
        text = shown.rstrip() + "\n" + UNINSTALL_QUESTION
        if found and details.strip():
            text += "\n\n" + DETAILS_FOR_AGENT + _DETAILS_LINE + details
    elif command.name == "uninstall" and done.returncode == 0:
        # Rev 6 §6.4: "Paths only on `details`." After `continue` the removed paths are not relayed.
        text = text.partition(_DETAILS_LINE)[0].rstrip()
    return 0, text


def main(argv: list[str]) -> int:
    """`prompt_command.py <host> <timeout seconds>`; the host's prompt payload on stdin."""
    if len(argv) != 2:
        print("usage: prompt_command.py <host> <timeout seconds>", file=sys.stderr)
        return 1
    host, timeout = argv[0], float(argv[1])
    if host not in ("claude-code", "codex"):
        raise ValueError(f"no prompt-hook output format for host {host!r} (design §16i I1)")
    code, text = run(json.load(sys.stdin), Path(__file__).resolve().parent, timeout=timeout)
    if code == NOT_A_COMMAND:
        return NOT_A_COMMAND
    # Claude Code UserPromptSubmit (design §16i I1, Al 2026-11-22): the command already ran here. The
    # prompt goes on to the agent with the output and one instruction to relay it verbatim, so the
    # user sees a normal reply instead of Claude Code's "blocked/stopped by hook" label.
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "UserPromptSubmit",
        "additionalContext": RELAY_INSTRUCTION + "\n\n" + text,
    }}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
