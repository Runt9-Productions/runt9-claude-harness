"""Starting headless Claude Code runs, and telling a finished one from one a usage limit cut off."""

import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from review_replay.repositories import base_environment

# Claude Code sets these in every command it runs. Left in, a review started from a session would inherit that session's
# effort and identity, and differ from one started from a terminal.
SESSION_VARIABLES = (
    "CLAUDECODE",
    "CLAUDE_CODE_CHILD_NOTES_DIR",
    "CLAUDE_CODE_CHILD_SESSION",
    "CLAUDE_CODE_ENTRYPOINT",
    "CLAUDE_CODE_EXECPATH",
    "CLAUDE_CODE_MESSAGING_SOCKET",
    "CLAUDE_CODE_MESSAGING_TOKEN",
    "CLAUDE_CODE_SESSION_ATTENDED",
    "CLAUDE_CODE_SESSION_ID",
    "CLAUDE_CODE_STARTER_READS_FOLDER_SETTINGS",
    "CLAUDE_EFFORT",
    "CLAUDE_PID",
    "CLAUDE_TMPDIR",
)
LIMIT_MESSAGE = re.compile(
    r"\b(hit|reached|exceeded?)\b.*\blimit\b|\blimit\b.*\b(reached|resets?)\b|\brate.?limit|\bout of (extra )?usage\b"
    r"|\bcredit balance\b",
    re.IGNORECASE,
)
# A report is longer than this, so a finding about a limit in the code under review is not taken for Claude's own.
LIMIT_MESSAGE_LENGTH = 300


@dataclass(frozen=True)
class Reply:
    """What `claude -p --output-format json` printed."""

    text: str
    structured: Any
    is_error: bool
    cost: float
    output_tokens: int

    def cut_off(self) -> str | None:
        """Why a usage limit, or anything else that stops every run alike, ended this one; None when nothing did.

        Claude Code can end such a run as a success, so `is_error` does not tell.
        """
        text = self.text.strip()
        is_one_line = "\n" not in text and len(text) <= LIMIT_MESSAGE_LENGTH
        if is_one_line and LIMIT_MESSAGE.search(text):
            return text
        if self.output_tokens == 0:
            return f"Claude produced nothing: {text[:LIMIT_MESSAGE_LENGTH] or 'an empty answer'}"
        return None


class ClaudeError(Exception):
    """Claude printed no result; the message holds the end of what it said instead."""


def read_reply(path: Path) -> Reply:
    try:
        printed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ClaudeError(f"no result in {path.name}") from None
    # With the verbose setting on, the result is the last message of a list.
    result = printed[-1] if isinstance(printed, list) and printed else printed
    if not isinstance(result, dict) or result.get("type") != "result":
        raise ClaudeError(f"no result in {path.name}")
    # A run whose work all happened in a forked skill reports zeros in `usage`, and the true counts in `modelUsage`.
    models = result.get("modelUsage") or {}
    return Reply(
        text=result.get("result") or "",
        structured=result.get("structured_output"),
        is_error=bool(result.get("is_error")),
        cost=result.get("total_cost_usd") or 0.0,
        output_tokens=sum(usage.get("outputTokens") or 0 for usage in models.values()),
    )


def run_claude(directory: Path, prompt: str, arguments: list[str], printed: Path) -> Reply:
    """Run one headless session in directory, keeping what it prints at printed and its stderr beside that."""
    environment = {name: value for name, value in base_environment().items() if name not in SESSION_VARIABLES}
    # The prompt goes through stdin, because an argument that takes a list would swallow one that follows it.
    command = ["claude", "-p", *arguments, "--output-format", "json"]
    errors = printed.with_suffix(".stderr")
    with printed.open("wb") as output, errors.open("wb") as error_output:
        result = subprocess.run(
            command,
            cwd=directory,
            env=environment,
            input=prompt.encode(),
            stdout=output,
            stderr=error_output,
            check=False,
        )
    try:
        return read_reply(printed)
    except ClaudeError as error:
        said = " ".join(errors.read_text(encoding="utf-8", errors="replace").split())[-300:]
        raise ClaudeError(f"claude exited {result.returncode} with {error}: {said}") from None
