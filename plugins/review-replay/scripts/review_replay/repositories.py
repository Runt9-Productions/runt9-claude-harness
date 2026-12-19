"""Running git, against the user's repositories (only ever to read) and against the copies a replay is made of."""

import os
import subprocess
from pathlib import Path

from review_replay.tables import BenchError

# Set when git itself started this process, as from a hook, and each points git at another repository than -C names.
LOCATING_VARIABLES = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_NAMESPACE",
    "GIT_PREFIX",
)


def base_environment() -> dict[str, str]:
    return {name: value for name, value in os.environ.items() if name not in LOCATING_VARIABLES}


def run_git(directory: Path, arguments: tuple[str, ...], environment: dict[str, str], given: bytes = b"") -> bytes:
    command = ["git", "-C", str(directory), *arguments]
    result = subprocess.run(command, env=environment, input=given, capture_output=True, check=False)
    if result.returncode != 0:
        reason = result.stderr.decode(errors="replace").strip() or f"exit {result.returncode}"
        raise BenchError(f"git {arguments[0]} in {directory}: {reason}")
    return result.stdout


def git(directory: Path, *arguments: str) -> str:
    """Read a repository of the user's, with the user's own git config."""
    return run_git(directory, arguments, base_environment()).decode(errors="surrogateescape")


def copy_git(directory: Path, *arguments: str, given: bytes = b"", index: Path | None = None) -> bytes:
    """Work on a replay or companion copy with no user config, whose hooks and filters could change it or go online."""
    isolated = {**base_environment(), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    if index is not None:
        isolated["GIT_INDEX_FILE"] = str(index)
    return run_git(directory, arguments, isolated, given)


def inside_repository(directory: Path) -> bool:
    command = ["git", "-C", str(directory), "rev-parse", "--git-dir"]
    environment = {**base_environment(), "LC_ALL": "C"}
    result = subprocess.run(command, env=environment, capture_output=True, text=True, check=False)
    if result.returncode == 0:
        return True
    if "not a git repository" in result.stderr:
        return False
    raise BenchError(f"git cannot tell whether {directory} is in a repository: {result.stderr.strip()}")


def commit_id(repository: Path, name: str) -> str:
    try:
        return git(repository, "rev-parse", "--verify", "--end-of-options", f"{name}^{{commit}}").strip()
    except BenchError:
        raise BenchError(f"{repository} has no commit {name!r}") from None


def borrow(source: Path, copy: Path, commit: str) -> None:
    """Check commit out at copy, as the only branch of a new repository that reads source's objects in place."""
    objects = source / git(source, "rev-parse", "--git-path", "objects").strip()
    object_format = git(source, "rev-parse", "--show-object-format").strip()
    copy.mkdir(parents=True)
    copy_git(copy, "init", "--quiet", "--template=", "--initial-branch=replay", f"--object-format={object_format}")
    alternates = copy / ".git" / "objects" / "info" / "alternates"
    alternates.parent.mkdir(exist_ok=True)
    alternates.write_text(f"{objects.resolve()}\n", encoding="utf-8")
    copy_git(copy, "update-ref", "refs/heads/replay", commit)
    copy_git(copy, "reset", "--quiet", "--hard")
