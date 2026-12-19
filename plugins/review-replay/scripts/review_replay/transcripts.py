"""Reading a review's transcript: what it spent, whether an agent in it was cut off, and where it looked."""

import json
import os
import re
import shutil
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import Any

from review_replay.bench import Bench, Run
from review_replay.replay import replayed_source

CONTEXT_TOKENS = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")

# Tool input that is prose or file content rather than a place the tool goes.
PROSE_INPUTS = frozenset({"content", "new_string", "old_string", "new_source", "prompt", "description"})
WEB_TOOLS = frozenset({"WebFetch", "WebSearch"})
NETWORK = re.compile(
    r"(?<![\w./-])(?:gh|curl|wget|ssh|scp|sftp|rsync|nc|telnet)\s"
    r"|\bgit\b[^|;&\n]*\s(?:fetch|pull|clone|ls-remote)\b"
    r"|https?://"
)
# The replay reads the original's objects in place, so a command that lists every object finds later commits too.
ALL_OBJECTS = re.compile(r"--batch-all-objects|\bgit\b[^|;&\n]*\sfsck\b|objects/info/alternates")
TOKEN_EDGE = re.compile(r"[\s\"'`;|&<>(),=]+")
GLOB = re.compile(r"[*?\[{$]")
SYSTEM_ROOTS = (Path("/dev"), Path("/usr"), Path("/bin"), Path("/sbin"), Path("/opt"))
SHOWN_LENGTH = 200


@dataclass(frozen=True)
class Spent:
    turns: int
    peak_context: int


@dataclass(frozen=True)
class Call:
    """A tool call that could have shown the reviewer an answer, for a person to judge."""

    why: str
    tool: str
    shown: str


def claude_home() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def keep_transcript(session_id: str, target: Path) -> None:
    """Copy the session's transcripts into the run, since Claude Code deletes old ones."""
    projects = claude_home() / "projects"
    target.mkdir(exist_ok=True)
    for main in projects.glob(f"*/{session_id}.jsonl"):
        shutil.copy(main, target / "main.jsonl")
    for agent in projects.glob(f"*/{session_id}/**/*.jsonl"):
        shutil.copy(agent, target / agent.name)


def rows(path: Path) -> Iterator[dict[str, Any]]:
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            yield row


def spent(transcript: Path) -> Spent | None:
    """Turns over every agent, and the largest context any of them reached; None without a transcript."""
    contexts: dict[str, int] = {}
    for path in transcript.glob("*.jsonl"):
        for row in rows(path):
            message = row.get("message") or {}
            usage = message.get("usage")
            if not usage or message.get("model") == "<synthetic>":
                continue
            # One response is logged as a line per content block, each repeating its usage.
            contexts[message["id"]] = sum(usage.get(name) or 0 for name in CONTEXT_TOKENS)
    if not contexts:
        return None
    return Spent(len(contexts), max(contexts.values()))


def has_cut_off_agent(transcript: Path) -> bool:
    """Whether any agent's last word is a usage limit, which the reviewer that started it may not have mentioned."""
    for path in transcript.glob("*.jsonl"):
        said = [row for row in rows(path) if row.get("type") == "assistant"]
        if said and said[-1].get("error") == "rate_limit":
            return True
    return False


def input_texts(values: dict[str, Any]) -> list[str]:
    return [value for name, value in values.items() if isinstance(value, str) and name not in PROSE_INPUTS]


def named_paths(text: str, directory: Path) -> Iterator[Path]:
    """Each existing path that text names absolutely, from the home directory or through `..`."""
    for token in TOKEN_EDGE.split(text):
        for home in ("${HOME}", "$HOME", "~"):
            if token == home or token.startswith(f"{home}/"):
                token = f"{Path.home()}{token[len(home) :]}"
        if not token.startswith("/") and ".." not in Path(token).parts:
            continue
        wildcard = GLOB.search(token)
        if wildcard:
            token = token[: wildcard.start()].rpartition("/")[0] or "/"
        path = Path(os.path.normpath(directory / token))
        # Regular expressions and slash commands look like paths too, and none of them exists.
        try:
            exists = path.exists()
        except OSError:
            exists = False
        if exists:
            yield path


def plugin_directories(bench: Bench) -> list[Path]:
    arguments = bench.claude_args
    named = [value for flag, value in pairwise(arguments) if flag == "--plugin-dir"]
    return [Path(path).expanduser() for path in named]


def both_forms(paths: list[Path]) -> list[Path]:
    """Each path as it was given and with its symlinks followed, since a transcript can hold either."""
    return [form for path in paths for form in (path, path.resolve())]


def suspect_calls(bench: Bench, run: Run) -> list[Call] | None:
    """Calls that read outside the replay or could have reached the human's comments; None without a transcript."""
    paths = sorted(run.transcript.glob("*.jsonl"))
    if not paths:
        return None
    session_id = json.loads((run.root / "review.json").read_text(encoding="utf-8"))["session_id"]
    home = claude_home()
    # The run's directory holds no part of the key until the review is over.
    expected = both_forms([run.root, *SYSTEM_ROOTS, home / "plugins", home / "skills", *plugin_directories(bench)])
    originals = both_forms([bench.source.path, *(companion.repository.path for companion in bench.companions)])

    def reason(path: Path) -> str | None:
        if any(path.is_relative_to(root) for root in expected) or session_id in str(path):
            return None
        if any(path.is_relative_to(original) for original in originals):
            return "reads an original repository"
        if path.is_relative_to(bench.root):
            return "reads the bench"
        return "reads outside the replay"

    found: dict[Call, None] = {}
    for path in paths:
        for row in rows(path):
            content = (row.get("message") or {}).get("content")
            directory = Path(row.get("cwd") or replayed_source(bench, run))
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict) or block.get("type") != "tool_use":
                    continue
                for call in judge_call(block, directory, reason):
                    found[call] = None
    return list(found)


def judge_call(block: dict[str, Any], directory: Path, reason: Callable[[Path], str | None]) -> Iterator[Call]:
    tool, values = block["name"], block.get("input") or {}
    if tool in WEB_TOOLS or tool.startswith("mcp__"):
        yield Call("could reach the network", tool, json.dumps(values)[:SHOWN_LENGTH])
        return
    for text in input_texts(values):
        for line in text.splitlines():
            whys = {reason(path) for path in named_paths(line, directory)} - {None}
            if tool == "Bash" and NETWORK.search(line):
                whys.add("could reach the network")
            if tool == "Bash" and ALL_OBJECTS.search(line):
                whys.add("could find later commits")
            if whys:
                yield Call(", ".join(sorted(whys)), tool, line.strip()[:SHOWN_LENGTH])
