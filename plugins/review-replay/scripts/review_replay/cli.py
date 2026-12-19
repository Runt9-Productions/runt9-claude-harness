"""The command line."""

import argparse
import shutil
import sys
from pathlib import Path

from review_replay.bench import (
    BASELINE,
    Bench,
    Run,
    checked_name,
    existing_runs,
    init_bench,
    load_bench,
    load_version,
    locked,
)
from review_replay.grading import check_grader
from review_replay.keys import Key, load_key
from review_replay.replay import check_setup
from review_replay.report import full_report, shared_report
from review_replay.runs import State, complete_all, progress
from review_replay.tables import BenchError

FAILED = 1
MISSING = 3
INTERRUPTED = 130


def unique(values: list[str]) -> list[str]:
    return list(dict.fromkeys(values))


def need_claude() -> None:
    if shutil.which("claude") is None:
        raise BenchError("`claude` is not on PATH")


def say_missing(missing: list[str], command: str) -> int:
    if not missing:
        print("Every run named is done.")
        return 0
    print(f"{len(missing)} missing, which the same `{command}` does again:")
    print("\n".join(f"  {line}" for line in missing))
    return MISSING


def init(arguments: argparse.Namespace) -> int:
    init_bench(arguments.directory)
    print(f"Created {arguments.directory}. Fill in bench.toml, then write a key for each pull request in keys/.")
    return 0


def run(arguments: argparse.Namespace) -> int:
    bench = load_bench(arguments.bench)
    prs, versions = unique(arguments.prs), unique(arguments.versions)
    if arguments.rounds < 1:
        raise BenchError("--rounds must be at least 1")
    keys = {pr: load_key(bench, pr) for pr in prs}
    for version in versions:
        load_version(bench, version)
    for key in keys.values():
        check_setup(bench, key)
    # Round by round, so that a stop leaves every version with about as many runs as the others.
    rounds = range(1, arguments.rounds + 1)
    runs = [Run(number, pr, version, bench.root) for number in rounds for pr in prs for version in versions]
    with locked(bench):
        wanted = [one for one in runs if progress(one, keys[one.pr]).state is not State.DONE]
        print(f"{len(wanted)} of {len(runs)} runs to do, {bench.parallel} at once.", file=sys.stderr)
        if arguments.dry_run:
            print("\n".join(f"{one}: {progress(one, keys[one.pr]).state}" for one in runs))
            return 0
        need_claude()
        return say_missing(complete_all(bench, wanted, keys), "run")


def selected_runs(bench: Bench, arguments: argparse.Namespace) -> list[Run]:
    prs = {checked_name(pr, "pull request") for pr in arguments.prs or []}
    versions = {checked_name(version, "version") for version in arguments.versions or []}
    runs = [one for one in existing_runs(bench) if not prs or one.pr in prs]
    runs = [one for one in runs if not versions or one.version in versions]
    if not runs:
        raise BenchError("no runs match")
    return runs


def keys_of(bench: Bench, runs: list[Run]) -> dict[str, Key]:
    return {pr: load_key(bench, pr) for pr in sorted({one.pr for one in runs})}


def grade(arguments: argparse.Namespace) -> int:
    bench = load_bench(arguments.bench)
    need_claude()
    runs = selected_runs(bench, arguments)
    keys = keys_of(bench, runs)
    with locked(bench):
        gradable = (State.DONE, State.UNGRADED) if arguments.again else (State.UNGRADED,)
        wanted = [one for one in runs if progress(one, keys[one.pr]).state in gradable]
        print(f"{len(wanted)} of {len(runs)} runs to grade.", file=sys.stderr)
        return say_missing(complete_all(bench, wanted, keys, regrade=arguments.again), "grade")


def report(arguments: argparse.Namespace) -> int:
    bench = load_bench(arguments.bench)
    runs = existing_runs(bench)
    if not runs:
        raise BenchError("no runs yet")
    keys = keys_of(bench, runs)
    if arguments.share is None:
        print(full_report(bench, keys), end="")
        return 0
    arguments.share.write_text(shared_report(bench, keys), encoding="utf-8")
    print(f"Wrote {arguments.share}. Read it before it leaves this machine: it names versions as you named them.")
    return 0


def check(arguments: argparse.Namespace) -> int:
    bench = load_bench(arguments.bench)
    need_claude()
    with locked(bench):
        problems = check_grader(bench)
    if problems:
        print("The grader got the known report wrong, so its scores cannot be trusted:")
        print("\n".join(f"  {problem}" for problem in problems))
        print(f"Its answer is in {bench.root / 'check' / 'match.json'}.")
        return FAILED
    print("The grader got the known report right.")
    return 0


def build_parser(description: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="review_replay.py", description=description, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(required=True, metavar="<command>")

    def command(name: str, action: object, summary: str) -> argparse.ArgumentParser:
        added = commands.add_parser(name, help=summary, description=summary)
        added.set_defaults(action=action)
        return added

    added = command("init", init, "Create a bench directory with commented example content.")
    added.add_argument("directory", type=Path)

    bench_option = {"type": Path, "default": Path(), "metavar": "DIR", "help": "the bench (default: this directory)"}

    added = command("run", run, "Review and grade, skipping what is done, so the same command resumes after a stop.")
    added.add_argument("--bench", **bench_option)
    added.add_argument("--prs", nargs="+", required=True, metavar="PR", help="keys to run, named as in keys/")
    added.add_argument("--versions", nargs="+", default=[BASELINE], metavar="VERSION", help="default: baseline")
    added.add_argument("--rounds", type=int, default=1, metavar="N", help="reviews of each pair (default: 1)")
    added.add_argument("--dry-run", action="store_true", help="check the bench and list the runs, starting none")

    added = command("grade", grade, "Grade the reviews that have no grade against their key as it now reads.")
    added.add_argument("--bench", **bench_option)
    added.add_argument("--prs", nargs="+", metavar="PR", help="only these")
    added.add_argument("--versions", nargs="+", metavar="VERSION", help="only these")
    added.add_argument("--again", action="store_true", help="grade those that have a grade too")

    added = command("report", report, "Print every run's score, the points it missed and the calls to judge.")
    added.add_argument("--bench", **bench_option)
    added.add_argument("--share", type=Path, metavar="FILE", help="write FILE instead, with counts only")

    added = command("check", check, "Run the grader on a synthetic report whose right answer is known.")
    added.add_argument("--bench", **bench_option)
    return parser


def main(description: str) -> int:
    arguments = build_parser(description).parse_args()
    try:
        return arguments.action(arguments)
    except BenchError as error:
        print(f"review-replay: {error}", file=sys.stderr)
        return FAILED
    except KeyboardInterrupt:
        print("review-replay: stopped. The same command carries on from here.", file=sys.stderr)
        return INTERRUPTED
