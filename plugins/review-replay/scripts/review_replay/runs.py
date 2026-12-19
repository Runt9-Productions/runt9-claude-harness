"""Doing the reviews and grades a command asks for, and telling what is done from what is missing."""

import json
import re
import shutil
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from enum import StrEnum

from review_replay.bench import Bench, Run, Version, load_version
from review_replay.claude import ClaudeError, Reply, run_claude
from review_replay.grading import CutOffError, GradeError, grade_report, load_grade, write_json
from review_replay.keys import Key
from review_replay.replay import build_replay, changed, fill, placeholders, snapshot, written_tree
from review_replay.repositories import copy_git
from review_replay.tables import BenchError
from review_replay.transcripts import has_cut_off_agent, keep_transcript


class State(StrEnum):
    DONE = "done"
    REVIEWED = "reviewed"
    UNGRADED = "not graded"
    CUT_OFF = "cut off"
    FAILED = "failed"
    VOID = "void"
    INTERRUPTED = "interrupted"
    NOT_RUN = "not run"


@dataclass(frozen=True)
class Progress:
    state: State
    detail: str = ""


def progress(run: Run, key: Key) -> Progress:
    if not run.root.exists():
        return Progress(State.NOT_RUN)
    record = run.root / "review.json"
    if not record.exists():
        return Progress(State.INTERRUPTED)
    review = json.loads(record.read_text(encoding="utf-8"))
    if (review["base"], review["head"]) != (key.base, key.head):
        raise BenchError(
            f"keys/{key.pr}.toml: {run} reviewed {review['base'][:12]}..{review['head'][:12]}, and the key now names"
            f" {key.base[:12]}..{key.head[:12]}. Put the key back, or delete {run.root} to review again."
        )
    if review["state"] != State.REVIEWED:
        return Progress(State(review["state"]), review["detail"])
    if load_grade(run.root, key) is None:
        return Progress(State.UNGRADED)
    return Progress(State.DONE)


EDITS_HEADING = "# Edits this reviewer made"
EDITS_EXPLAINED = """\
This reviewer changes the code instead of only describing what it found, and the diff below is everything it changed.
Count each separate edit in it as a finding: it claims that the code it replaces should read the way the edit leaves it.
An edit that the text above already describes is the same finding as that description, so count the two once. Lines that
only follow from another edit, such as an import it needs, belong to that edit."""


def with_edits(text: str, edits: str) -> str:
    """The report of a reviewer that edits: what it said, then what it did.

    I removed a duplicate helper.

    # Edits this reviewer made

    This reviewer changes the code instead of only describing what it found, ...

    ```diff
    diff --git a/shop/cart.py b/shop/cart.py
    ```
    """
    if not edits:
        return f"{text.strip()}\n\n{EDITS_HEADING}\n\nNone.\n"
    # Longer than any fence inside the diff, which would otherwise end this one.
    longest = max((len(ticks) for ticks in re.findall("`+", edits)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{text.strip()}\n\n{EDITS_HEADING}\n\n{EDITS_EXPLAINED}\n\n{fence}diff\n{edits.rstrip()}\n{fence}\n"


def judge_review(version: Version, run: Run, reply: Reply, changes: list[str]) -> Progress:
    """Whether the review may be scored; when it may, its report is in place."""
    cut_off = reply.cut_off()
    if cut_off:
        return Progress(State.CUT_OFF, cut_off)
    if reply.is_error:
        return Progress(State.FAILED, reply.text[:300])
    if has_cut_off_agent(run.transcript):
        return Progress(State.CUT_OFF, "a usage limit ended one of the reviewer's agents")
    if changes and not version.is_editing:
        return Progress(State.VOID, f"the reviewer changed the tree: {', '.join(changes[:5])}")
    text = reply.text
    if version.report is not None:
        reports = [path for path in run.output.glob(version.report) if path.is_file()]
        if len(reports) != 1:
            return Progress(State.FAILED, f"{len(reports)} files in {run.output} match `report`, and one must")
        text = reports[0].read_text(encoding="utf-8", errors="replace")
    if version.is_editing:
        text = with_edits(text, run.edits.read_text(encoding="utf-8", errors="replace"))
    run.report.write_text(text, encoding="utf-8")
    return Progress(State.REVIEWED)


def review(bench: Bench, run: Run, key: Key) -> Progress:
    """Build run's replay anew, review it, and record what came of it, a replay that cannot be built included."""
    if run.root.exists():
        shutil.rmtree(run.root)
    run.output.mkdir(parents=True)
    version = load_version(bench, run.version)
    values = placeholders(bench, run, key)
    prompt = fill(version.prompt, values)
    session_id = str(uuid.uuid4())
    arguments = [*(fill(argument, values) for argument in bench.claude_args), "--session-id", session_id]
    reply = None
    started = time.monotonic()
    try:
        repo = build_replay(bench, run, key, version)
        before = snapshot(repo)
        if version.is_editing:
            tree_before = written_tree(repo, key.head)
        started = time.monotonic()
        reply = run_claude(repo, prompt, arguments, run.root / "reply.json")
    except (BenchError, ClaudeError) as error:
        seconds = time.monotonic() - started
        outcome = Progress(State.FAILED, str(error))
    else:
        seconds = time.monotonic() - started
        keep_transcript(session_id, run.transcript)
        if version.is_editing:
            run.edits.write_bytes(copy_git(repo, "diff", tree_before, written_tree(repo, key.head)))
        outcome = judge_review(version, run, reply, changed(before, snapshot(repo)))
    record = {
        "state": outcome.state,
        "detail": outcome.detail,
        "base": key.base,
        "head": key.head,
        "prompt": prompt,
        "claude_args": arguments,
        "session_id": session_id,
        "seconds": seconds,
        "cost": reply.cost if reply else 0.0,
        "output_tokens": reply.output_tokens if reply else 0,
    }
    write_json(run.root / "review.json", record)
    return outcome


def complete(bench: Bench, run: Run, key: Key, stop: threading.Event, *, regrade: bool = False) -> str:
    """Do what run still lacks and say what came of it. Sets stop when a usage limit ends it."""
    if stop.is_set():
        return "not started"
    current = progress(run, key)
    try:
        if current.state not in (State.DONE, State.UNGRADED):
            current = review(bench, run, key)
        if current.state in (State.REVIEWED, State.UNGRADED) or (regrade and current.state is State.DONE):
            grade_report(bench, key, run.report, run.patch, run.root)
            current = Progress(State.DONE)
    except CutOffError as error:
        stop.set()
        return f"grade cut off: {error}"
    except GradeError as error:
        return f"grade failed: {error}"
    if current.state is State.CUT_OFF:
        stop.set()
    return f"{current.state}: {current.detail}" if current.detail else str(current.state)


def complete_all(bench: Bench, runs: list[Run], keys: dict[str, Key], *, regrade: bool = False) -> list[str]:
    """Complete every run, several at once, and name each one that is still missing."""
    stop = threading.Event()
    outcomes: dict[Run, str] = {}

    def work(run: Run) -> None:
        outcomes[run] = complete(bench, run, keys[run.pr], stop, regrade=regrade)
        print(f"{run}: {outcomes[run]}", file=sys.stderr)

    with ThreadPoolExecutor(max_workers=bench.parallel) as pool:
        futures = [pool.submit(work, run) for run in runs]
        try:
            for future in futures:
                future.result()
        except BaseException:
            # Ctrl-C reaches the running reviews too. Without this the pool would go on to start the rest.
            stop.set()
            raise
    return [f"{run}: {outcomes[run]}" for run in runs if outcomes[run] != State.DONE]
