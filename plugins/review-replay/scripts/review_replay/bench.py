"""The bench directory: its config, where everything in it lives, and creating one."""

import fcntl
import re
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from review_replay.repositories import git, inside_repository
from review_replay.tables import BenchError, Table, read_toml

TEMPLATES = Path(__file__).resolve().parent / "templates"
CONFIG = "bench.toml"
BASELINE = "baseline"
VERSION_SETTINGS = "version.toml"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


@dataclass(frozen=True)
class Repository:
    """A local repository, with every other way the review setup may spell its path."""

    path: Path
    also: tuple[str, ...]


@dataclass(frozen=True)
class Companion:
    """Pinned by `commit`, or by the first group of `pattern` in `file` at the reviewed commit, put into `ref`."""

    repository: Repository
    commit: str | None
    file: str | None
    pattern: re.Pattern[str] | None
    ref: str


@dataclass(frozen=True)
class Replacement:
    file: str
    old: str
    new: str


@dataclass(frozen=True)
class Setup:
    commit: str | None
    directory: Path | None
    paths: tuple[str, ...]
    replacements: tuple[Replacement, ...]


@dataclass(frozen=True)
class Bench:
    root: Path
    source: Repository
    prompt: str
    claude_args: tuple[str, ...]
    parallel: int
    report: str | None
    grader_args: tuple[str, ...]
    setup: Setup
    companions: tuple[Companion, ...]


@dataclass(frozen=True)
class Version:
    """One reviewer under test: what to ask, where its report is, and the program that edits its replay."""

    name: str
    program: Path | None
    prompt: str
    report: str | None
    is_editing: bool


@dataclass(frozen=True, order=True)
class Run:
    """One review of one pull request by one version, and the files it leaves."""

    round: int
    pr: str
    version: str
    bench_root: Path

    def __str__(self) -> str:
        return f"{self.pr} {self.version} round {self.round}"

    @property
    def root(self) -> Path:
        return self.bench_root / "runs" / self.pr / self.version / str(self.round)

    @property
    def replay(self) -> Path:
        """Holds the rebuilt repository and, beside it, its companions: all a reviewer should read."""
        return self.root / "replay"

    @property
    def output(self) -> Path:
        return self.root / "output"

    @property
    def transcript(self) -> Path:
        return self.root / "transcript"

    @property
    def report(self) -> Path:
        return self.root / "report.md"

    @property
    def patch(self) -> Path:
        return self.root / "patch.diff"

    @property
    def edits(self) -> Path:
        """What an editing reviewer changed."""
        return self.root / "edits.diff"


def checked_name(name: str, what: str) -> str:
    if not NAME.fullmatch(name):
        raise BenchError(f"{name!r} cannot name a {what}: use letters, digits, dots, dashes and underscores")
    return name


def replay_path(table: Table, name: str) -> str:
    return inside_replay(table, table.take(name, str))


def inside_replay(table: Table, value: str) -> str:
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or path.parts[:1] in ((), (".git",)):
        raise table.error(f"{value!r} must be a path inside the repository")
    return str(path)


def read_repository(table: Table) -> Repository:
    path = Path(table.take("path", str)).expanduser()
    if not path.is_absolute():
        raise table.error(f"`path` must be absolute, not {str(path)!r}")
    if not path.is_dir():
        raise table.error(f"`path` names no directory: {path}")
    return Repository(path, table.texts("also", []))


def read_companion(table: Table) -> Companion:
    repository = read_repository(table)
    commit = table.take("commit", str, None)
    file = table.take("file", str, None)
    pattern = table.take("pattern", str, None)
    ref = table.take("ref", str, "{pin}")
    table.finish()
    is_found = file is not None and pattern is not None
    if (commit is None) != is_found:
        raise table.error("give either `commit`, or both `file` and `pattern`")
    if pattern is None:
        return Companion(repository, commit, None, None, ref)
    try:
        compiled = re.compile(pattern, re.MULTILINE)
    except re.error as error:
        raise table.error(f"`pattern` is not a regular expression: {error}") from None
    if compiled.groups != 1:
        raise table.error("`pattern` needs exactly one group, around the version or commit")
    return Companion(repository, None, file, compiled, ref)


def read_setup(table: Table) -> Setup:
    commit = table.take("commit", str, None)
    directory = table.take("directory", str, None)
    paths = tuple(inside_replay(table, path) for path in table.texts("paths", []))
    replacements = []
    for entry in table.tables("replace"):
        replacements.append(Replacement(replay_path(entry, "file"), entry.take("old", str), entry.take("new", str)))
        entry.finish()
    table.finish()
    if commit is not None and directory is not None:
        raise table.error("give `commit` or `directory`, not both")
    has_origin = commit is not None or directory is not None
    if has_origin != bool(paths):
        raise table.error("`paths` and one of `commit` and `directory` go together")
    folder = None if directory is None else Path(directory).expanduser()
    for path in paths if folder else ():
        if not (folder / path).exists():
            raise table.error(f"`directory` holds no {path}")
    return Setup(commit, folder, paths, tuple(replacements))


def load_bench(root: Path) -> Bench:
    root = root.resolve()
    if not (root / CONFIG).is_file():
        raise BenchError(f"{root} is not a bench: it has no {CONFIG}. Create one with `init`, or name it with --bench.")
    config = read_toml(root / CONFIG, CONFIG)
    source = config.table("source")
    review = config.table("review")
    grader = config.table("grader")
    bench = Bench(
        root=root,
        source=read_repository(source),
        prompt=review.take("prompt", str, "/lens-review {base}..{head}"),
        claude_args=review.texts("claude_args", ["--permission-mode", "auto", "--strict-mcp-config"]),
        parallel=review.take("parallel", int, 3),
        report=review.take("report", str, None),
        grader_args=grader.texts("claude_args", ["--model", "opus", "--effort", "high"]),
        setup=read_setup(config.table("setup")),
        companions=tuple(read_companion(entry) for entry in config.tables("companions")),
    )
    for table in (source, review, grader, config):
        table.finish()
    if bench.parallel < 1:
        raise review.error("`parallel` must be at least 1")
    names = [bench.source.path.name, *(companion.repository.path.name for companion in bench.companions)]
    if len(set(names)) != len(names):
        raise config.error("the source and its companions sit side by side, so their directory names must differ")
    return bench


def load_version(bench: Bench, name: str) -> Version:
    """The version as its directory describes it; `baseline` needs no directory."""
    directory = bench.root / "versions" / checked_name(name, "version")
    if not directory.is_dir():
        if name == BASELINE:
            return Version(name, None, bench.prompt, bench.report, is_editing=False)
        raise BenchError(f"versions/{name}: no such directory")
    label = f"versions/{name}/{VERSION_SETTINGS}"
    settings = Table(label, {})
    if (directory / VERSION_SETTINGS).exists():
        settings = read_toml(directory / VERSION_SETTINGS, label)
    version = Version(
        name=name,
        program=version_program(directory),
        prompt=settings.take("prompt", str, bench.prompt),
        report=settings.take("report", str, bench.report, may_be_empty=True) or None,
        is_editing=settings.take("edits", bool, False),
    )
    settings.finish()
    is_distinct = version.program is not None or version.prompt != bench.prompt
    if name != BASELINE and not is_distinct:
        raise BenchError(
            f"versions/{name}: has no program named `apply` and no prompt of its own, so it would be measured as the"
            " baseline under another name"
        )
    return version


def version_program(directory: Path) -> Path | None:
    programs = [path for path in sorted(directory.glob("apply*")) if path.stem == "apply"]
    if not programs:
        return None
    if len(programs) > 1:
        raise BenchError(f"versions/{directory.name}: has more than one program named `apply`")
    if not programs[0].stat().st_mode & 0o100:
        raise BenchError(f"versions/{directory.name}/{programs[0].name}: is not executable (chmod +x)")
    return programs[0]


def existing_runs(bench: Bench) -> list[Run]:
    runs = []
    for directory in (bench.root / "runs").glob("*/*/*"):
        if directory.is_dir() and directory.name.isdigit():
            pr, version, number = directory.parts[-3:]
            runs.append(Run(int(number), pr, version, bench.root))
    return sorted(runs)


@contextmanager
def locked(bench: Bench) -> Iterator[None]:
    """Two commands at once would each rebuild the other's unfinished runs."""
    with (bench.root / ".lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BenchError(f"another review-replay command is working in {bench.root}") from None
        yield


def init_bench(root: Path) -> None:
    root = root.resolve()
    existing = root
    while not existing.is_dir():
        existing = existing.parent
    if inside_repository(existing) and git(existing, "remote").strip():
        raise BenchError(
            f"{root} is inside a git repository that has a remote. A bench holds private code and comments, so put it"
            " outside, or in a repository of its own with no remote."
        )
    templates = [path for path in sorted((TEMPLATES / "bench").rglob("*")) if path.is_file()]
    # A dotfile among the templates would act on this repository, so the template's name leaves the dot out.
    targets = [root / path.relative_to(TEMPLATES / "bench") for path in templates]
    targets = [target.with_name(".gitignore") if target.name == "gitignore" else target for target in targets]
    taken = [str(target) for target in targets if target.exists()]
    if taken:
        raise BenchError(f"nothing written, since these exist already: {', '.join(taken)}")
    for template, target in zip(templates, targets, strict=True):
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(template, target)
