"""Rebuilding a pull request as it stood when a human reviewed it, with the review setup under test laid over it."""

import hashlib
import re
import shutil
import subprocess
import tempfile
from pathlib import Path, PurePosixPath

from review_replay.bench import Bench, Companion, Repository, Run, Version
from review_replay.keys import Key
from review_replay.repositories import base_environment, borrow, commit_id, copy_git, git
from review_replay.tables import BenchError

# What Claude Code loads as instructions, which can name a path outside the replay even where the setup does not.
INSTRUCTION_FILES = ("CLAUDE.md", "CLAUDE.local.md", "AGENTS.md")


def fill(text: str, values: dict[str, str]) -> str:
    # str.format would choke on the braces of a JSON argument.
    for name, value in values.items():
        text = text.replace(f"{{{name}}}", value)
    return text


def replayed_source(bench: Bench, run: Run) -> Path:
    return run.replay / bench.source.path.name


def placeholders(bench: Bench, run: Run, key: Key) -> dict[str, str]:
    return {
        "base": key.base,
        "head": key.head,
        "replay": str(replayed_source(bench, run)),
        "output": str(run.output),
    }


def pinned_commit(bench: Bench, companion: Companion, key: Key) -> str:
    """The companion's commit that the reviewed change builds against."""
    path = companion.repository.path
    if companion.pattern is None:
        return commit_id(path, str(companion.commit))
    text = git(bench.source.path, "show", f"{key.head}:{companion.file}")
    pins = set(companion.pattern.findall(text))
    if len(pins) != 1:
        raise BenchError(
            f"companion {path.name}: `pattern` finds {len(pins)} different pins in {companion.file} at {key.pr}'s head,"
            " and must find one"
        )
    return commit_id(path, fill(companion.ref, {"pin": pins.pop()}))


def check_setup(bench: Bench, key: Key) -> None:
    """Fail on what would stop a replay being built, before any review is paid for."""
    if bench.setup.commit is not None:
        commit_id(bench.source.path, bench.setup.commit)
    for companion in bench.companions:
        pinned_commit(bench, companion, key)


def copy_companion(bench: Bench, companion: Companion, run: Run, key: Key) -> None:
    source = companion.repository.path
    commit = pinned_commit(bench, companion, key)
    copy = run.replay / source.name
    borrow(source, copy, commit)
    # A pin is often a tag. Without it in the copy, a reviewer who looks it up goes looking in the original.
    tags = git(source, "for-each-ref", f"--merged={commit}", "--format=%(refname) %(objectname)", "refs/tags")
    for line in tags.splitlines():
        name, target = line.split()
        copy_git(copy, "update-ref", name, target)


def remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def overlay_setup(bench: Bench, repo: Path, values: dict[str, str]) -> None:
    """Replace each setup path whole, so nothing of an older setup stays beside the new one."""
    for name in bench.setup.paths:
        target = repo / name
        remove(target)
        if bench.setup.commit is not None:
            commit = commit_id(bench.source.path, bench.setup.commit)
            copy_git(repo, "--literal-pathspecs", "restore", f"--source={commit}", "--worktree", "--", name)
            continue
        origin = Path(str(bench.setup.directory)) / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if origin.is_dir():
            shutil.copytree(origin, target, symlinks=True)
        else:
            shutil.copy(origin, target)
    for replacement in bench.setup.replacements:
        path = repo / replacement.file
        text = path.read_text(encoding="utf-8") if path.is_file() else ""
        if replacement.old not in text:
            raise BenchError(f"bench.toml, [setup]: {replacement.file} in the replay does not hold {replacement.old!r}")
        path.write_text(text.replace(replacement.old, fill(replacement.new, values)), encoding="utf-8")


def spellings(repository: Repository) -> list[str]:
    path = repository.path
    found = {str(path), str(path.resolve()), *repository.also}
    if path.is_relative_to(Path.home()):
        inside_home = path.relative_to(Path.home())
        found.update(f"{home}/{inside_home}" for home in ("~", "$HOME", "${HOME}"))
    return sorted(found)


def point_at_copies(bench: Bench, run: Run, repo: Path) -> None:
    """Rewrite each mention of an original repository in the setup and instruction files to name its copy."""
    copies = {}
    for repository in (bench.source, *(companion.repository for companion in bench.companions)):
        for spelling in spellings(repository):
            copies[spelling.encode()] = str(run.replay / repository.path.name).encode()
    # Longest first, for an original that lies inside another.
    ordered = sorted(copies, key=len, reverse=True)
    alternatives = b"|".join(re.escape(spelling) for spelling in ordered)
    # The edges keep /code/shop from matching in /code/shop-admin, /code/shop.old or /mnt/code/shop.
    mention = re.compile(rb"(?<![\w.-])(?:" + alternatives + rb")(?![\w-]|\.\w)")
    setup_paths = [PurePosixPath(path) for path in (".claude", *bench.setup.paths)]
    for name in repository_files(repo, ignored=True):
        path = PurePosixPath(name)
        is_setup = any(path.is_relative_to(setup_path) for setup_path in setup_paths)
        file = repo / name
        if not is_setup and path.name not in INSTRUCTION_FILES:
            continue
        if file.is_symlink() or not file.is_file():
            continue
        text = file.read_bytes()
        pointed = mention.sub(lambda match: copies[match.group()], text)
        if pointed != text:
            file.write_bytes(pointed)


def repository_files(repo: Path, *, ignored: bool) -> list[str]:
    excluded = () if ignored else ("--exclude-standard",)
    names = copy_git(repo, "ls-files", "-z", "--cached", "--others", *excluded)
    return sorted({name.decode(errors="surrogateescape") for name in names.split(b"\0") if name})


def snapshot(repo: Path, *, ignored: bool = False) -> dict[str, str]:
    """A hash of every file, and of every ref, so that two snapshots differ exactly where the tree changed."""
    state = {"refs": copy_git(repo, "for-each-ref", "--format=%(refname) %(objectname)").decode()}
    state["HEAD"] = copy_git(repo, "rev-parse", "--symbolic-full-name", "HEAD").decode()
    for name in repository_files(repo, ignored=ignored):
        path = repo / name
        if path.is_symlink():
            state[name] = f"link to {path.readlink()}"
        elif path.is_file():
            is_executable = bool(path.stat().st_mode & 0o100)
            state[name] = f"{is_executable} {hashlib.sha256(path.read_bytes()).hexdigest()}"
        else:
            state[name] = "a directory" if path.is_dir() else "missing"
    return state


def changed(before: dict[str, str], after: dict[str, str]) -> list[str]:
    return sorted(name for name in before.keys() | after.keys() if before.get(name) != after.get(name))


def apply_version(program: Path, repo: Path, version: str, base: str) -> None:
    before = snapshot(repo, ignored=True)
    result = subprocess.run(
        [str(program), str(repo)],
        cwd=program.parent,
        env={**base_environment(), "REVIEW_REPLAY_BASE": base},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
    )
    if result.returncode != 0:
        raise BenchError(f"versions/{version}: exited {result.returncode}: {result.stderr.strip()[-500:]}")
    # A version whose edit no longer matches anything would be measured as the baseline under another name.
    if not changed(before, snapshot(repo, ignored=True)):
        raise BenchError(f"versions/{version}: changed nothing in the replay")


def check_history(repo: Path, head: str) -> None:
    refs = copy_git(repo, "for-each-ref", "--format=%(refname) %(objectname)").decode().split()
    current = copy_git(repo, "rev-parse", "HEAD").decode().strip()
    remotes = copy_git(repo, "remote").decode().split()
    if refs != ["refs/heads/replay", head] or current != head or remotes:
        raise BenchError("the replay must keep the reviewed commit as its only ref, with no remote; leave git alone")


def split_names(output: bytes) -> list[bytes]:
    return [name for name in output.split(b"\0") if name]


def untracked(repo: Path) -> list[bytes]:
    return split_names(copy_git(repo, "ls-files", "-z", "--others", "--exclude-standard"))


def ignore_rule(path: bytes) -> bytes:
    """The line that ignores exactly this path, counted from the directory the rule is for."""
    return b"/" + re.sub(rb"([\\*?\[ ])", rb"\\\1", path) + b"\n"


def hide_uncommitted(repo: Path) -> None:
    """Keep the setup and the version's edits out of `git status` and `git diff`, deletions included.

    A reviewer that edits takes every uncommitted change for part of what it was asked to work on.
    """
    tracked = copy_git(repo, "diff", "--name-only", "--no-renames", "-z", "HEAD")
    copy_git(repo, "update-index", "--skip-worktree", "-z", "--stdin", given=tracked)
    exclude = repo / ".git" / "info" / "exclude"
    exclude.parent.mkdir(exist_ok=True)
    exclude.write_bytes(b"".join(ignore_rule(path) for path in untracked(repo)))
    # A .gitignore that lets a path back in, as `!.claude/agents/` does, outranks the exclude file. Only one at least as
    # deep outranks that.
    for path in untracked(repo):
        directory, _, name = path.rpartition(b"/")
        ignore_beside(repo, directory.decode(errors="surrogateescape"), name)
    shown = copy_git(repo, "status", "--porcelain", "--untracked-files=all").decode(errors="replace")
    if shown:
        raise BenchError(f"the setup still shows in the replay's `git status`: {shown.strip()[:300]}")


def ignore_beside(repo: Path, directory: str, name: bytes) -> None:
    path = str(PurePosixPath(directory, ".gitignore"))
    file = repo / path
    present = file.read_bytes() if file.is_file() else b""
    if copy_git(repo, "ls-files", "-z", "--", f":(literal){path}"):
        copy_git(repo, "update-index", "--skip-worktree", "--", path)
    elif not present:
        present = ignore_rule(b".gitignore")
    # The line break ends a last line that lacks its own.
    file.write_bytes(present + b"\n" + ignore_rule(name))


def written_tree(repo: Path, head: str) -> str:
    """The id of a git tree of the files as they are on disk, whatever has been staged or committed since head.

    It starts from head's files, so a file tracked there counts even where an ignore rule names it.
    """
    with tempfile.TemporaryDirectory() as directory:
        index = Path(directory) / "index"
        copy_git(repo, "read-tree", head, index=index)
        copy_git(repo, "add", "--all", index=index)
        return copy_git(repo, "write-tree", index=index).decode().strip()


def build_replay(bench: Bench, run: Run, key: Key, version: Version) -> Path:
    """Build run's replay, beside its companions, and return the repository to review."""
    repo = replayed_source(bench, run)
    borrow(bench.source.path, repo, key.head)
    for companion in bench.companions:
        copy_companion(bench, companion, run, key)
    overlay_setup(bench, repo, placeholders(bench, run, key))
    if version.program is not None:
        apply_version(version.program, repo, version.name, key.base)
    # After the version, whose own files can name an original too.
    point_at_copies(bench, run, repo)
    if version.is_editing:
        hide_uncommitted(repo)
    check_history(repo, key.head)
    run.patch.write_bytes(copy_git(repo, "diff", key.base, key.head))
    return repo
