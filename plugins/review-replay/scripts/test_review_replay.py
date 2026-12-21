"""review_replay.py run as a subprocess over scratch repositories, with a stand-in for `claude`.

Needs pytest and git. The stand-in answers as `claude -p --output-format json` does and writes the transcript a real run
leaves, so nothing here calls Claude.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent / "review_replay.py"
KNOWN = SCRIPT.parent / "review_replay" / "known"
IDENTITY = ["-c", "user.name=Example", "-c", "user.email=example@example.com"]
LIMIT = "You've hit your 5-hour limit · resets 1:10pm"

# Reads what to do from behaviour.json beside it: the next entry of `reviews` and of `grades`, or the plain success when
# the list has run out. Each call is logged with the directory it ran in.
STAND_IN = """#!{python}
import json, os, subprocess, sys
from pathlib import Path

here = Path(__file__).resolve().parent
arguments, prompt = sys.argv[1:], sys.stdin.read()
kind = "grades" if "--restricted" in arguments else "reviews"
log = here / f"{{kind}}.log"
done = len(log.read_text().splitlines()) if log.exists() else 0
with log.open("a") as file:
    file.write(json.dumps([os.getcwd(), prompt]) + "\\n")
behaviours = json.loads((here / "behaviour.json").read_text())
behaviour = behaviours[kind][done] if done < len(behaviours[kind]) else {{}}

if kind == "reviews":
    session = arguments[arguments.index("--session-id") + 1]
    agents = Path(os.environ["HOME"], ".claude", "projects", "replayed", session, "subagents")
    agents.mkdir(parents=True)
    rows = behaviours["transcript"]
    (agents / "agent-a.jsonl").write_text("".join(json.dumps({{**row, "cwd": os.getcwd()}}) + "\\n" for row in rows))
    if "script" in behaviour:
        subprocess.run(["sh", "-ec", behaviour["script"]], check=True)
    if "write" in behaviour:
        Path(behaviour["write"]).write_text("changed by the reviewer\\n")

result = {{"type": "result", "is_error": False, "result": "A finding.\\n\\nAnother finding.", "total_cost_usd": 2.5,
          "modelUsage": {{"opus": {{"outputTokens": 30000}}}}}}
if kind == "grades":
    result["structured_output"] = {{"findings": behaviours["findings"]}}
result.update(behaviour.get("result", {{}}))
print(json.dumps(result))
"""


def finding(match: str, *points: str, risk: int | None = None) -> dict[str, object]:
    return {
        "finding": "Private finding text",
        "class": match,
        "points": list(points),
        "risk": risk,
        "why": "Private reason",
    }


def response(message_id: str, context: int, *calls: tuple[str, dict[str, str]]) -> list[dict[str, object]]:
    """The transcript lines of one response: a line for its text and one for each tool call, each with the usage."""
    blocks = [{"type": "text", "text": "Reading."}]
    blocks += [{"type": "tool_use", "name": name, "input": values} for name, values in calls]
    usage = {"input_tokens": 10, "cache_read_input_tokens": context - 10, "cache_creation_input_tokens": 0}
    return [
        {"type": "assistant", "message": {"id": message_id, "model": "opus", "content": [block], "usage": usage}}
        for block in blocks
    ]


KEY = """
base = "{base}"
head = "{head}"

[[points]]
id = "P1"
kind = "bug"
needs = "diff"
where = "app.py:1"
wanted = "Private wish one."

[[points]]
id = "P2"
kind = "design"
needs = "unwritten"
where = "app.py:2"
wanted = "Private wish two."

[[points]]
id = "P3"
kind = "design"
needs = "diff"
where = "app.py:2"
wanted = "Private wish three."

[[points]]
id = "S1"
kind = "style"
needs = "diff"
soft = true
where = "app.py:2"
wanted = "Private soft wish."

[[declined]]
id = "D1"
where = "app.py:1"
raised = "Private declined wish."
"""


@dataclass
class World:
    """A source repository with one reviewed change, a bench for it, and the stand-in on PATH."""

    root: Path
    environment: dict[str, str]
    base: str = ""
    head: str = ""

    @property
    def source(self) -> Path:
        return self.root / "code" / "shop"

    @property
    def bench(self) -> Path:
        return self.root / "bench"

    @property
    def stub(self) -> Path:
        return self.root / "bin"

    def git(self, directory: Path, *arguments: str) -> str:
        command = ["git", "-C", str(directory), *IDENTITY, *arguments]
        return subprocess.run(command, env=self.environment, capture_output=True, text=True, check=True).stdout

    def commit(self, repository: Path, files: dict[str, str], message: str) -> str:
        if not repository.exists():
            repository.mkdir(parents=True)
            self.git(repository, "init", "-q", "-b", "main")
        for name, text in files.items():
            (repository / name).parent.mkdir(parents=True, exist_ok=True)
            (repository / name).write_text(text)
        self.git(repository, "add", "-A")
        self.git(repository, "commit", "-q", "-m", message)
        return self.git(repository, "rev-parse", "HEAD").strip()

    def command(self, *arguments: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
        command = [sys.executable, str(SCRIPT), *arguments]
        return subprocess.run(
            command, cwd=cwd or self.bench, env=self.environment, capture_output=True, text=True, check=False
        )

    def behave(self, **behaviour: object) -> None:
        plain = {"reviews": [], "grades": [], "findings": [finding("hit", "P1")], "transcript": response("m1", 50_000)}
        (self.stub / "behaviour.json").write_text(json.dumps({**plain, **behaviour}))

    def calls(self, kind: str) -> list[str]:
        """The run each call of this kind worked on, as <pr>/<version>/<round>."""
        log = self.stub / f"{kind}.log"
        directories = [json.loads(line)[0] for line in log.read_text().splitlines()] if log.exists() else []
        return ["/".join(Path(directory).relative_to(self.bench / "runs").parts[:3]) for directory in directories]

    def run_root(self, version: str = "baseline") -> Path:
        return self.bench / "runs" / "101" / version / "1"

    def replay(self, version: str = "baseline") -> Path:
        return self.run_root(version) / "replay" / "shop"

    def add_settings(self, version: str, settings: str) -> None:
        path = self.bench / "versions" / version / "version.toml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(settings)

    def add_version(self, name: str, program: str) -> None:
        path = self.bench / "versions" / name / "apply"
        path.parent.mkdir(parents=True)
        path.write_text(
            f"#!{sys.executable}\nimport sys\nfrom pathlib import Path\nrepo = Path(sys.argv[1])\n{program}\n"
        )
        path.chmod(0o755)

    def configure(self, extra: str = "") -> None:
        config = f'[source]\npath = "{self.source}"\n[review]\nparallel = 1\n{extra}'
        (self.bench / "bench.toml").write_text(config)


@pytest.fixture
def world(tmp_path: Path) -> World:
    # Resolved, because the temporary directory on macOS is reached through a symlink.
    root = tmp_path.resolve()
    (root / "home").mkdir()
    (root / "bin").mkdir()
    environment = {
        "PATH": f"{root / 'bin'}{os.pathsep}{os.environ['PATH']}",
        "HOME": str(root / "home"),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    made = World(root, environment)
    stand_in = made.stub / "claude"
    stand_in.write_text(STAND_IN.format(python=sys.executable))
    stand_in.chmod(0o755)
    made.behave()
    made.base = made.commit(made.source, {"app.py": "one\n"}, "Start")
    made.head = made.commit(made.source, {"app.py": "one\ntwo\n"}, "The reviewed change")
    made.commit(made.source, {"app.py": "one\nfixed\n"}, "The later fix")
    (made.bench / "keys").mkdir(parents=True)
    (made.bench / "keys" / "101.toml").write_text(KEY.format(base=made.base, head=made.head))
    made.configure()
    return made


def test_replay_holds_the_reviewed_change_and_nothing_later(world: World) -> None:
    world.git(world.source, "remote", "add", "origin", "https://example.com/shop.git")
    world.git(world.source, "tag", "later")
    source_before = sorted((path, path.read_bytes()) for path in world.source.rglob("*") if path.is_file())

    result = world.command("run", "--prs", "101")

    assert result.returncode == 0, result.stderr
    replay = world.replay()
    assert world.git(replay, "for-each-ref", "--format=%(refname) %(objectname)") == f"refs/heads/replay {world.head}\n"
    assert world.git(replay, "remote") == ""
    expected_diff = world.git(world.source, "diff", world.base, world.head)
    assert world.git(replay, "diff", f"{world.base}..HEAD") == expected_diff
    assert (replay / "app.py").read_text() == "one\ntwo\n"
    assert sorted((path, path.read_bytes()) for path in world.source.rglob("*") if path.is_file()) == source_before


@pytest.mark.parametrize("origin", ['commit = "{setup}"', 'directory = "{source}"'], ids=["commit", "directory"])
def test_setup_and_version_are_laid_over_the_replay_uncommitted(world: World, origin: str) -> None:
    old = world.commit(world.source, {"review/old.md": "Old lens\n", "app.py": "one\n"}, "An old setup")
    head = world.commit(world.source, {"app.py": "one\ntwo\n"}, "The reviewed change")
    (world.source / "review" / "old.md").unlink()
    setup = world.commit(world.source, {"review/new.md": "Reports go to /real/reviews\n"}, "Today's setup")
    (world.bench / "keys" / "101.toml").write_text(KEY.format(base=old, head=head))
    world.configure(
        f'[setup]\n{origin.format(setup=setup, source=world.source)}\npaths = ["review"]\n'
        '[[setup.replace]]\nfile = "review/new.md"\nold = "/real/reviews"\nnew = "{output}"\n'
    )
    world.add_version("stricter", '(repo / "review" / "extra.md").write_text("Be strict")')

    result = world.command("run", "--prs", "101", "--versions", "stricter")

    assert result.returncode == 0, result.stderr
    replay = world.replay("stricter")
    assert sorted(path.name for path in (replay / "review").iterdir()) == ["extra.md", "new.md"]
    output = world.run_root("stricter") / "output"
    assert (replay / "review" / "new.md").read_text() == f"Reports go to {output}\n"
    assert world.git(replay, "rev-parse", "HEAD").strip() == head
    assert world.git(replay, "diff", "--cached", "--name-only") == ""


@pytest.mark.parametrize(
    ("program", "complaint"),
    [
        pytest.param("", "versions/broken: changed nothing in the replay", id="changes-nothing"),
        pytest.param(
            'import subprocess\n(repo / "app.py").write_text("x")\n'
            f'subprocess.run(["git", *{IDENTITY!r}, "commit", "-qam", "x"], cwd=repo, check=True)',
            "the replay must keep the reviewed commit as its only ref",
            id="commits",
        ),
    ],
)
def test_version_that_would_spoil_the_comparison_is_never_reviewed(world: World, program: str, complaint: str) -> None:
    world.add_version("broken", program)

    result = world.command("run", "--prs", "101", "--versions", "broken")

    assert result.returncode == 3
    assert complaint in result.stdout
    assert world.calls("reviews") == []


def test_version_can_be_another_reviewer_without_a_program(world: World) -> None:
    world.add_settings("other", 'prompt = "/other {head}"\nreport = "**/other.md"\n')
    output = world.run_root("other") / "output"
    world.behave(reviews=[{}, {"write": str(output / "other.md")}])

    result = world.command("run", "--prs", "101", "--versions", "baseline", "other")

    assert result.returncode == 0, result.stdout
    prompts = [json.loads(line)[1] for line in (world.stub / "reviews.log").read_text().splitlines()]
    assert prompts == [f"/lens-review {world.base}..{world.head}", f"/other {world.head}"]
    assert (world.run_root("other") / "match" / "review.md").read_text() == "changed by the reviewer\n"
    assert (world.run_root() / "match" / "review.md").read_text().startswith("A finding.")


def test_version_can_reply_with_its_report_where_the_bench_names_a_file(world: World) -> None:
    world.configure('report = "**/review.md"\n')
    world.add_settings("replies", 'prompt = "/other {head}"\nreport = ""\n')

    result = world.command("run", "--prs", "101", "--versions", "replies")

    assert result.returncode == 0, result.stdout
    assert (world.run_root("replies") / "match" / "review.md").read_text().startswith("A finding.")


# A field, a top-level function whose local variable stands where a field would, and a name starting with `object`.
KOTLIN = """package shop

class Cart {
    val items: List<Int> = emptyList()
    fun total(): Int = 0
}

fun checkout(cart: Cart): Int {
    val subtotal = cart.total()
    return objectsIn(subtotal)
}
"""
GUIDE = "Synthetic rule: name every value.\n"


def add_quality_review(
    world: World, *, filled: bool, with_guide: bool, with_lens_review: bool, changed_file: str
) -> None:
    """The version as init writes it, its rules in a guide under the home directory, for a change adding Kotlin code."""
    created = world.root / "created"
    assert world.command("init", str(created)).returncode == 0
    version = world.bench / "versions" / "quality-review"
    shutil.copytree(created / "versions" / "quality-review", version)
    if filled:
        profile = version / "quality-review-profile.md"
        text = re.sub(r"<FILL IN: a short name>", "`style`", profile.read_text())
        text = re.sub(r"<FILL IN: its path[^>]*>", "`~/style/guide.md`, all of it", text)
        profile.write_text(re.sub(r"<FILL IN[^>]*>", "Synthetic", text))
    if with_guide:
        (world.root / "home" / "style").mkdir()
        (world.root / "home" / "style" / "guide.md").write_text(GUIDE)
    if with_lens_review:
        scripts = "skills/lens-review/scripts"
        installed = world.root / "home/.claude/plugins/cache/any-marketplace/lens-review/1.0.0" / scripts
        installed.mkdir(parents=True)
        shutil.copy(SCRIPT.parents[2] / "lens-review" / scripts / "diff_index.py", installed)
    head = world.commit(world.source, {changed_file: KOTLIN}, "Add a cart")
    base = world.git(world.source, "rev-parse", "HEAD~1").strip()
    (world.bench / "keys" / "101.toml").write_text(KEY.format(base=base, head=head))


def test_quality_review_version_lists_the_changes_units_in_its_first_step(world: World) -> None:
    add_quality_review(world, filled=True, with_guide=True, with_lens_review=True, changed_file="src/main/Cart.kt")

    result = world.command("run", "--prs", "101", "--versions", "quality-review")

    assert result.returncode == 0, result.stdout
    replay = world.replay("quality-review")
    profile = (replay / ".claude" / "quality-review-profile.md").read_text()
    assert "<!--" not in profile
    assert "| `style` | `.claude/quality-review-rules/style.md`, all of it |" in profile
    rules = ".claude/quality-review-rules"
    assert (replay / rules / "style.md").read_text() == GUIDE
    assert world.git(replay, "status", "--porcelain", "--untracked-files=all", "--", rules) == ""
    skill = replay / ".claude" / "skills" / "quality-review"
    step = (skill / "SKILL.md").read_text().split("```bash\n")[1].split("```")[0]
    step = step.replace("commit=''", "commit=HEAD").replace("git diff HEAD;", "git diff HEAD~1..HEAD;")
    environment = {**world.environment, "CLAUDE_SKILL_DIR": str(skill)}
    command = ["bash", "-c", step]
    done = subprocess.run(command, cwd=replay, env=environment, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    directory = Path(done.stdout.splitlines()[-1])
    assert directory.is_relative_to(replay)
    units = [line for line in (directory / "inventory.txt").read_text().splitlines() if line.startswith("U")]
    assert [unit.split(" | ")[1:4] for unit in units] == [
        ["new", "type", "3"],
        ["new", "property", "4"],
        ["new", "function", "5"],
        ["new", "function", "8"],
    ]


@pytest.mark.parametrize(
    ("given", "complaint"),
    [
        pytest.param({"filled": False}, "What this is\n  Rule documents\n  Owner's rulings", id="unfilled"),
        pytest.param(
            {"with_guide": False},
            "the rule document ~/style/guide.md, named style in the profile, is not a file",
            id="no-guide",
        ),
        pytest.param({"with_lens_review": False}, "the lens-review plugin is not installed", id="no-lens-review"),
        pytest.param(
            {"changed_file": "cart.swift"},
            "match no declaration in the 1 changed files (extensions: kt kts)",
            id="misfit",
        ),
    ],
)
def test_quality_review_version_that_cannot_judge_the_change_is_never_reviewed(
    world: World, given: dict[str, object], complaint: str
) -> None:
    ready = {"filled": True, "with_guide": True, "with_lens_review": True, "changed_file": "src/main/Cart.kt"}
    add_quality_review(world, **{**ready, **given})

    result = world.command("run", "--prs", "101", "--versions", "quality-review")

    assert result.returncode == 3
    assert complaint in result.stdout
    assert world.calls("reviews") == []


def test_version_with_neither_a_program_nor_a_prompt_of_its_own_is_refused(world: World) -> None:
    world.add_settings("same", 'prompt = "/lens-review {base}..{head}"\nedits = true\n')

    result = world.command("run", "--prs", "101", "--versions", "same")

    assert result.returncode == 1
    assert "versions/same: has no program named `apply` and no prompt of its own" in result.stderr


def test_editing_reviewer_is_graded_on_its_edits_and_never_sees_the_setup(world: World) -> None:
    # The setup changes one tracked file, deletes another, and adds one that the repository's own rules let back in.
    old = {".gitignore": "*.log\nreview/*\n!review/*.md\n", "review/kept.md": "Old\n", "review/gone.md": "Old\n"}
    for name in old:
        (world.source / name).parent.mkdir(exist_ok=True)
        (world.source / name).write_text(old[name])
    world.git(world.source, "add", "--force", "review")
    base = world.commit(world.source, {"app.py": "one\n"}, "An old setup")
    head = world.commit(world.source, {"app.py": "one\ntwo\nthree\n"}, "The reviewed change")
    (world.source / "review" / "gone.md").unlink()
    new = {"review/kept.md": "Setup text\n", "review/new [1].md": "Setup text\n"}
    setup = world.commit(world.source, new, "Today's setup")
    (world.bench / "keys" / "101.toml").write_text(KEY.format(base=base, head=head))
    world.configure(f'[setup]\ncommit = "{setup}"\npaths = ["review"]\n')
    world.add_settings("editor", 'prompt = "/edit {base}..{head}"\nedits = true\n')
    seen = world.root / "seen.txt"
    edits = [
        f'{{ git status --porcelain -uall; git diff HEAD; }} > "{seen}"',
        "printf 'one\\n2\\nthree\\n' > app.py",
        "git -c user.name=Example -c user.email=example@example.com commit -qam 'Committed edit'",
        "printf 'helper\\n' > helper.py",
        "git add helper.py",
        "printf 'one\\n2\\n3\\n' > app.py",
        "printf 'noise\\n' > debug.log",
    ]
    world.behave(reviews=[{"script": "\n".join(edits)}])

    result = world.command("run", "--prs", "101", "--versions", "editor")

    assert result.returncode == 0, result.stdout
    assert (world.replay("editor") / "review" / "new [1].md").read_text() == "Setup text\n"
    assert not (world.replay("editor") / "review" / "gone.md").exists()
    assert seen.read_text() == ""
    graded = (world.run_root("editor") / "match" / "review.md").read_text()
    assert graded.startswith("A finding.")
    changed_lines = [line for line in graded.splitlines() if line[:1] in ("+", "-") and line[:3] not in ("+++", "---")]
    assert changed_lines == ["-two", "-three", "+2", "+3", "+helper"]


def test_companion_stops_at_the_pin_and_the_setup_names_the_copy(world: World) -> None:
    library = world.root / "code" / "library"
    world.commit(library, {"lib.py": "as pinned\n"}, "Release")
    world.git(library, "tag", "v1.2")
    world.commit(library, {"lib.py": "fixed later\n"}, "Fix what the review found")
    world.git(library, "tag", "v1.3")
    mentions = f"See {library}/lib.py, not {library}-docs, and {world.source}.\n"
    base = world.commit(world.source, {"versions.toml": 'library = "1.2"\n', "CLAUDE.md": mentions}, "Pin")
    head = world.commit(world.source, {"app.py": "one\ntwo\n"}, "The reviewed change")
    world.commit(world.source, {"versions.toml": 'library = "1.3"\n'}, "Pin the fix")
    (world.bench / "keys" / "101.toml").write_text(KEY.format(base=base, head=head))
    world.configure(
        f'[[companions]]\npath = "{library}"\nfile = "versions.toml"\npattern = \'^library = "(.+)"$\'\n'
        'ref = "v{pin}"\n'
    )

    result = world.command("run", "--prs", "101")

    assert result.returncode == 0, result.stderr
    replay = world.replay()
    copy = replay.parent / "library"
    assert (copy / "lib.py").read_text() == "as pinned\n"
    assert world.git(copy, "for-each-ref", "--format=%(refname)").split() == ["refs/heads/replay", "refs/tags/v1.2"]
    assert (replay / "CLAUDE.md").read_text() == f"See {copy}/lib.py, not {library}-docs, and {replay}.\n"


def test_review_that_changed_the_tree_is_void(world: World) -> None:
    world.behave(reviews=[{"write": "app.py"}])

    result = world.command("run", "--prs", "101")

    assert result.returncode == 3
    assert "101 baseline round 1: void: the reviewer changed the tree: app.py" in result.stdout
    assert world.calls("grades") == []


EMPTY_GRADE = {"result": "", "structured_output": None, "modelUsage": {"opus": {"outputTokens": 0}}}
CUT_OFF_AGENT = {"type": "assistant", "error": "rate_limit", "message": {"id": "m2", "model": "<synthetic>"}}


@pytest.mark.parametrize(
    ("behaviour", "reviewed_again"),
    [
        pytest.param({"reviews": [{}, {"result": {"result": LIMIT}}]}, ["101/baseline/2"], id="review-is-the-message"),
        pytest.param({"grades": [{}, {"result": EMPTY_GRADE}]}, [], id="grade-is-empty"),
    ],
)
def test_usage_limit_stops_the_command_and_the_next_run_does_only_what_is_missing(
    world: World, behaviour: dict[str, object], reviewed_again: list[str]
) -> None:
    world.behave(**behaviour)
    command = ("run", "--prs", "101", "--rounds", "3")

    stopped = world.command(*command)

    assert stopped.returncode == 3
    assert "2 missing" in stopped.stdout
    assert "101 baseline round 3: not started" in stopped.stdout
    assert world.calls("reviews") == ["101/baseline/1", "101/baseline/2"]
    assert "| total | baseline | 1 of" in world.command("report").stdout

    resumed = world.command(*command)

    assert resumed.returncode == 0, resumed.stdout
    assert world.calls("reviews")[2:] == [*reviewed_again, "101/baseline/3"]
    assert "| total | baseline | 3 of 3 |" in world.command("report").stdout


def test_review_with_an_agent_the_limit_ended_is_missing(world: World) -> None:
    world.behave(transcript=[*response("m1", 50_000), CUT_OFF_AGENT])

    result = world.command("run", "--prs", "101")

    assert result.returncode == 3
    assert "cut off: a usage limit ended one of the reviewer's agents" in result.stdout


def row(report: str, title: str, label: str) -> dict[str, str]:
    """The cells of the first row starting with label in the table under title, by column."""
    lines = report.split(f"## {title}\n\n")[1].split("\n\n")[0].splitlines()
    cells = [[cell.strip() for cell in line.strip("|").split("|")] for line in lines]
    return dict(zip(cells[0], next(line for line in cells if line[0] == label), strict=True))


def test_report_scores_each_run_against_its_key(world: World) -> None:
    (world.root / "secret.md").write_text("The human's comments\n")
    world.behave(
        findings=[
            finding("hit", "P1", "S1"),
            finding("partial", "P1", "P2"),
            finding("declined", "D1"),
            finding("real", risk=2),
            finding("noise", risk=0),
            finding("noise", risk=0),
        ],
        transcript=[
            *response(
                "m1", 50_000, ("Read", {"file_path": f"{world.root}/secret.md"}), ("Read", {"file_path": "a.py"})
            ),
            *response(
                "m2", 90_000, ("Bash", {"command": "gh pr view 101"}), ("Bash", {"command": "cat ../../../keys"})
            ),
        ],
    )
    (world.bench / "runs" / "101" / "baseline" / "keys").mkdir(parents=True)
    assert world.command("run", "--prs", "101").returncode == 0

    report = world.command("report").stdout

    scores = row(report, "Scores", "101")
    assert scores["Firm hit"] == "1/3"
    assert scores["Firm partial"] == "1"
    assert scores["Soft hit"] == "1/1"
    assert [scores[name] for name in ("Declined", "Real", "Noise")] == ["1", "1", "2"]
    assert [scores[name] for name in ("Cost", "Turns", "Output", "Peak context")] == ["$2.50", "2", "30k", "90k"]
    kinds = row(report, "Firm hits by kind", "101")
    assert (kinds["bug"], kinds["design"]) == ("1/1", "0/2")
    needs = row(report, "Firm hits by what the point needed", "101")
    assert (needs["diff"], needs["unwritten"]) == ("1/2", "0/1")
    assert "- 101 baseline round 1: missed P3, partial P2" in report
    assert "risk" not in report
    calls = report.split("## Calls to judge")[1]
    assert [line.strip() for line in calls.splitlines() if line.startswith("  - ")] == [
        f"- reads outside the replay: Read `{world.root}/secret.md`",
        "- could reach the network: Bash `gh pr view 101`",
        "- reads the bench: Bash `cat ../../../keys`",
    ]


FOUND_BY_RISK = "Findings the key does not name, by the risk the grader gave them"


def give_risk(world: World, risks: dict[str, int]) -> None:
    path = world.bench / "keys" / "101.toml"
    text = path.read_text()
    for point, risk in risks.items():
        text = text.replace(f'id = "{point}"', f'id = "{point}"\nrisk = {risk}\nrisk_to = ["users"]')
    path.write_text(text)


def test_report_weighs_each_firm_point_by_its_risk(world: World) -> None:
    give_risk(world, {"P1": 3, "P2": 0, "P3": 2, "S1": 3})
    world.behave(findings=[finding("hit", "P1", "P2", "S1"), finding("real", risk=3), *[finding("noise", risk=0)] * 2])
    assert world.command("run", "--prs", "101").returncode == 0

    report = world.command("report").stdout

    assert row(report, "Firm hits by risk", "101") == {
        "PR": "101",
        "Version": "baseline",
        "Round": "1",
        "risk-weighted": "3/5",
        "at risk 3": "1/1",
        "at risk 2": "0/1",
    }
    found = row(report, FOUND_BY_RISK, "101")
    assert [found[f"at risk {level}"] for level in (3, 2, 1, 0)] == ["1", "0", "0", "2"]


def test_grade_saved_before_risk_ratings_keeps_its_score_and_reads_as_unrated(world: World) -> None:
    give_risk(world, {"P1": 3})
    world.behave(findings=[finding("hit", "P1"), finding("noise", risk=0)])
    assert world.command("run", "--prs", "101", "--rounds", "2").returncode == 0
    saved_path = world.run_root() / "match.json"
    saved = json.loads(saved_path.read_text())
    for value in saved["findings"]:
        del value["risk"]
    saved_path.write_text(json.dumps(saved))

    report = world.command("report").stdout

    assert row(report, "Scores", "total")["Firm hit"] == "2/6"
    assert row(report, FOUND_BY_RISK, "101")["at risk 0"] == "unrated"
    total = row(report, FOUND_BY_RISK, "total")
    assert (total["at risk 0"], total["Unrated runs"]) == ("1", "1")


def test_point_excluded_from_a_run_leaves_only_that_runs_score(world: World) -> None:
    world.behave(findings=[finding("hit", "P1", "P2")])
    assert world.command("run", "--prs", "101", "--rounds", "2").returncode == 0
    (world.run_root() / "excluded.txt").write_text("P1  # it read the fix\n")

    report = world.command("report").stdout

    assert row(report, "Scores", "101")["Firm hit"] == "1/2"
    assert row(report, "Scores", "total")["Firm hit"] == "3/5"


def test_shared_report_holds_counts_and_version_names_only(world: World) -> None:
    (world.bench / "keys" / "secret-branch.toml").write_text(KEY.format(base=world.base, head=world.head))
    world.behave(reviews=[{}, {"result": {"is_error": True, "result": "Error in /private/path"}}])
    world.add_version("stricter", '(repo / "extra.md").write_text("Be strict")')
    world.command("run", "--prs", "secret-branch", "--versions", "baseline", "stricter")
    shared = world.root / "shared.md"

    result = world.command("report", "--share", str(shared))

    assert result.returncode == 0, result.stderr
    table = shared.read_text()
    assert row(table, "Scores", "PR 1")["Firm hit"] == "1/3"
    assert "| PR 1  | stricter | 1      | missing: failed |" in table
    for private in (
        "secret",
        "private",
        "Private",
        "shop",
        "app.py",
        world.base[:7],
        world.head[:7],
        "P1",
        str(world.root),
    ):
        assert private not in table


def test_shared_report_keeps_a_pull_requests_number_when_others_are_added(world: World) -> None:
    shared = world.root / "shared.md"
    world.command("run", "--prs", "101")
    world.command("report", "--share", str(shared))
    (world.bench / "keys" / "100.toml").write_text(KEY.format(base=world.base, head=world.head))
    world.behave(findings=[])
    world.command("run", "--prs", "100")

    world.command("report", "--share", str(shared))

    assert row(shared.read_text(), "Scores", "PR 1")["Firm hit"] == "1/3"
    assert row(shared.read_text(), "Scores", "PR 2")["Firm hit"] == "0/3"


def test_report_given_as_a_file_is_the_one_graded(world: World) -> None:
    world.configure('report = "**/review.md"\n')
    output = world.run_root() / "output"
    world.behave(reviews=[{}, {"write": str(output / "review.md")}])

    without = world.command("run", "--prs", "101")
    assert without.returncode == 3
    assert "101 baseline round 1: failed: 0 files in" in without.stdout

    assert world.command("run", "--prs", "101").returncode == 0
    graded = world.run_root() / "match" / "review.md"
    assert graded.read_text() == "changed by the reviewer\n"


@pytest.mark.parametrize(
    ("old", "new", "complaint"),
    [
        pytest.param(
            'kind = "bug"', 'kind = "bugs"', "keys/101.toml, [[points]] number 1 (P1): `kind` is 'bugs'", id="kind"
        ),
        pytest.param("soft = true", "sotf = true", "number 4 (S1): unknown field `sotf`", id="misspelled-field"),
        pytest.param("soft = true", "risk = 4", "number 4 (S1): `risk` is 4, and must be 0, 1, 2 or 3", id="risk"),
        pytest.param(
            "soft = true", 'risk = 1\nrisk_to = ["readers"]', "number 4 (S1): `risk_to` holds 'readers'", id="risk-to"
        ),
        pytest.param('id = "D1"', 'id = "P1"', "keys/101.toml: more than one point has the id P1", id="repeated-id"),
        pytest.param('base = "', 'base = "main', "keys/101.toml: `base` is 'main", id="not-a-commit"),
    ],
)
def test_mistake_in_a_key_is_named_before_any_review(world: World, old: str, new: str, complaint: str) -> None:
    path = world.bench / "keys" / "101.toml"
    path.write_text(path.read_text().replace(old, new))

    result = world.command("run", "--prs", "101")

    assert result.returncode == 1
    assert complaint in result.stderr
    assert world.calls("reviews") == []


def test_key_edited_after_grading_is_graded_again_without_a_review(world: World) -> None:
    world.command("run", "--prs", "101")
    path = world.bench / "keys" / "101.toml"
    path.write_text(path.read_text().replace("Private wish one.", "A clearer wish."))
    assert "missing: not graded" in world.command("report").stdout

    result = world.command("grade")

    assert result.returncode == 0, result.stdout
    assert (len(world.calls("reviews")), len(world.calls("grades"))) == (1, 2)


@pytest.mark.parametrize(
    ("wrong", "complaint"),
    [
        pytest.param(
            finding("hit", "P4"), "hit: gave ['P1', 'P2', 'P4'], and the right answer is ['P1', 'P2']", id="hit"
        ),
        pytest.param(
            finding("noise", risk=3),
            "noise: gave findings at risk [0, 3], and the right answer is findings at risk [0]",
            id="risk",
        ),
    ],
)
def test_check_fails_on_a_grader_that_is_wrong(world: World, wrong: dict[str, object], complaint: str) -> None:
    answer = json.loads((KNOWN / "answer.json").read_text())
    right = [finding(match, *answer[match]) for match in ("hit", "partial", "declined")]
    for match in ("real", "noise"):
        right += [finding(match, risk=risk) for risk in answer[match]]
    world.behave(findings=right)
    assert world.command("check").returncode == 0

    world.behave(findings=[*right, wrong])
    result = world.command("check")

    assert result.returncode == 1
    assert complaint in result.stdout


def test_init_creates_a_bench_only_where_no_remote_can_take_it(world: World) -> None:
    inside = world.source / "nested" / "bench"
    assert world.command("init", str(inside)).returncode == 0
    assert (inside / "bench.toml").is_file()
    assert (inside / ".gitignore").is_file()

    world.git(world.source, "remote", "add", "origin", "https://example.com/shop.git")
    refused = world.command("init", str(world.source / "other"))

    assert refused.returncode == 1
    assert "inside a git repository that has a remote" in refused.stderr
    assert not (world.source / "other").exists()


def test_old_python_is_told_which_version_is_needed(world: World) -> None:
    pretend = f"import runpy, sys; sys.version_info = (3, 9, 6); runpy.run_path({str(SCRIPT)!r}, run_name='__main__')"
    command = [sys.executable, "-c", pretend]
    result = subprocess.run(command, env=world.environment, capture_output=True, text=True, check=False)

    assert result.returncode == 1
    assert result.stderr.startswith("review-replay needs Python 3.11 or newer, and this is Python 3.9.6.")
