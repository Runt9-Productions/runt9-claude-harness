"""The tables: every run on its own row, then a total per version, in full or in a form that may leave the machine."""

import json
import math
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from review_replay.bench import Bench, Run, existing_runs
from review_replay.grading import RATED, Grade, Match, load_grade, write_json
from review_replay.keys import RISK_LEVELS, Key, Kind, Needs, Point
from review_replay.runs import State, progress
from review_replay.tables import BenchError
from review_replay.transcripts import Call, spent, suspect_calls

ABSENT = "-"
WEIGHTED = "risk-weighted"


@dataclass
class Tally:
    """Points raised out of points there were, under each heading."""

    raised: Counter[str] = field(default_factory=Counter)
    possible: Counter[str] = field(default_factory=Counter)

    def add(self, heading: str, is_raised: bool, weight: int = 1) -> None:
        self.raised[heading] += is_raised * weight
        self.possible[heading] += weight

    def show(self, heading: str) -> str:
        return f"{self.raised[heading]}/{self.possible[heading]}" if self.possible[heading] else ABSENT


@dataclass
class Score:
    """Numbers only, so that the table for sharing has nothing else to print."""

    points: Tally = field(default_factory=Tally)
    partial: int = 0
    declined: int = 0
    real: int = 0
    noise: int = 0
    found: Counter[int] = field(default_factory=Counter)
    # Runs whose grade rated its findings for risk, and runs graded before the grader did. `found` holds the first only.
    rated: int = 0
    unrated: int = 0
    excluded: int = 0
    cost: float = 0.0
    seconds: float = 0.0
    output_tokens: int = 0
    turns: int | None = 0
    peak_context: int | None = 0
    suspects: int | None = 0


@dataclass(frozen=True)
class Scored:
    run: Run
    score: Score
    grade: Grade
    firm: tuple[Point, ...]
    calls: list[Call] | None


@dataclass(frozen=True)
class Results:
    scored: dict[Run, Scored]
    missing: dict[Run, State]
    details: dict[Run, str]

    def versions(self) -> list[str]:
        return sorted({run.version for run in self.runs()})

    def runs(self) -> list[Run]:
        return sorted([*self.scored, *self.missing], key=lambda run: (run.version, run.pr, run.round))


def at_risk(level: int) -> str:
    return f"at risk {level}"


def excluded_points(run: Run, key: Key) -> set[str]:
    """The ids in the run's excluded.txt, which a person writes: one to a line, with anything after # as the reason."""
    path = run.root / "excluded.txt"
    if not path.exists():
        return set()
    lines = [line.partition("#")[0].strip() for line in path.read_text(encoding="utf-8").splitlines()]
    excluded = {line for line in lines if line}
    unknown = excluded - {point.id for point in key.points}
    if unknown:
        raise BenchError(f"{path}: no point of keys/{key.pr}.toml has the id {', '.join(sorted(unknown))}")
    return excluded


def score_run(bench: Bench, run: Run, key: Key, grade: Grade) -> Scored:
    review = json.loads((run.root / "review.json").read_text(encoding="utf-8"))
    excluded = excluded_points(run, key)
    counted = [point for point in key.points if point.id not in excluded]
    firm = tuple(point for point in counted if not point.is_soft)
    hits = grade.matched(Match.HIT)
    calls = suspect_calls(bench, run)
    usage = spent(run.transcript)
    score = Score(
        partial=len((grade.matched(Match.PARTIAL) - hits) & {point.id for point in firm}),
        declined=grade.count(Match.DECLINED),
        real=grade.count(Match.REAL),
        noise=grade.count(Match.NOISE),
        found=Counter(finding.risk for finding in grade.findings if finding.match in RATED),
        rated=int(grade.is_rated),
        unrated=int(not grade.is_rated),
        excluded=len(excluded),
        cost=review["cost"],
        seconds=review["seconds"],
        output_tokens=review["output_tokens"],
        turns=usage.turns if usage else None,
        peak_context=usage.peak_context if usage else None,
        suspects=None if calls is None else len(calls),
    )
    for point in firm:
        for heading in ("firm", point.kind, point.needs):
            score.points.add(heading, point.id in hits)
        if point.risk is not None:
            score.points.add(WEIGHTED, point.id in hits, weight=point.risk)
            score.points.add(at_risk(point.risk), point.id in hits)
    for point in counted:
        if point.is_soft:
            score.points.add("soft", point.id in hits)
    return Scored(run, score, grade, firm, calls)


def total(scores: list[Score]) -> Score:
    """Sums, except that the peak context is the highest any run reached."""
    result = Score()
    for score in scores:
        result.points.raised.update(score.points.raised)
        result.points.possible.update(score.points.possible)
        result.found.update(score.found)
        for name in (
            "partial",
            "declined",
            "real",
            "noise",
            "rated",
            "unrated",
            "excluded",
            "cost",
            "seconds",
            "output_tokens",
        ):
            setattr(result, name, getattr(result, name) + getattr(score, name))
        result.turns = combine(result.turns, score.turns, sum)
        result.suspects = combine(result.suspects, score.suspects, sum)
        result.peak_context = combine(result.peak_context, score.peak_context, max)
    return result


def combine(first: int | None, second: int | None, operation: Callable[[Iterable[int]], int]) -> int | None:
    """None when either is unknown, since a total over the known ones alone would pass for the whole."""
    if first is None or second is None:
        return None
    return operation((first, second))


def collect(bench: Bench, keys: dict[str, Key]) -> Results:
    """Score every run there is, and count as missing each that one version has and another lacks."""
    present = existing_runs(bench)
    scored, missing, details = {}, {}, {}
    for slot in {(run.pr, run.round) for run in present}:
        for version in {run.version for run in present}:
            run = Run(slot[1], slot[0], version, bench.root)
            key = keys[run.pr]
            current = progress(run, key)
            grade = load_grade(run.root, key) if current.state is State.DONE else None
            if grade is None:
                missing[run], details[run] = current.state, current.detail
            else:
                scored[run] = score_run(bench, run, key, grade)
    return Results(scored, missing, details)


def duration(seconds: float) -> str:
    minutes, rest = divmod(math.floor(seconds), 60)
    return f"{minutes}m{rest:02d}s"


def thousands(tokens: int | None) -> str:
    return "unknown" if tokens is None else f"{math.floor(tokens / 1000 + 0.5)}k"


def known(value: int | None) -> str:
    return "unknown" if value is None else str(value)


def table(header: list[str], rows: list[list[str]]) -> str:
    """A Markdown table padded to read as plain text.

    | PR  | Version  | Round | Firm |
    |-----|----------|-------|------|
    | 101 | baseline | 1     | 3/5  |
    """
    widths = [max(len(row[column]) for row in [header, *rows]) for column in range(len(header))]
    lines = []
    for row in [header, *rows]:
        cells = [cell.ljust(width) for cell, width in zip(row, widths, strict=True)]
        lines.append(f"| {' | '.join(cells)} |")
    lines.insert(1, f"|{'|'.join('-' * (width + 2) for width in widths)}|")
    return "\n".join(lines)


def result_table(
    results: Results, labels: dict[str, str], header: list[str], cells: Callable[[Score], list[str]]
) -> str:
    """One row per run, each version's runs followed by its total. A missing run says why it has no score."""
    rows = []
    for version in results.versions():
        runs = [run for run in results.runs() if run.version == version]
        for run in runs:
            if run in results.scored:
                values = cells(results.scored[run].score)
            else:
                values = [f"missing: {results.missing[run]}", *[ABSENT] * (len(header) - 1)]
            rows.append([labels[run.pr], version, str(run.round), *values])
        scores = [results.scored[run].score for run in runs if run in results.scored]
        rows.append(["total", version, f"{len(scores)} of {len(runs)}", *cells(total(scores))])
    return table(["PR", "Version", "Round", *header], rows)


def score_cells(score: Score) -> list[str]:
    return [
        score.points.show("firm"),
        str(score.partial),
        score.points.show("soft"),
        str(score.declined),
        str(score.real),
        str(score.noise),
        f"${score.cost:.2f}",
        duration(score.seconds),
        known(score.turns),
        thousands(score.output_tokens),
        thousands(score.peak_context),
        known(score.suspects),
        str(score.excluded),
    ]


SCORE_HEADER = [
    "Firm hit",
    "Firm partial",
    "Soft hit",
    "Declined",
    "Real",
    "Noise",
    "Cost",
    "Time",
    "Turns",
    "Output",
    "Peak context",
    "To judge",
    "Excluded",
]


def tables(results: Results, labels: dict[str, str]) -> str:
    """What both reports hold: counts, versions as the user named them, and labels for the pull requests."""
    everything = total([scored.score for scored in results.scored.values()])
    possible = everything.points.possible
    sections = ["## Scores", result_table(results, labels, SCORE_HEADER, score_cells)]
    by_risk = (WEIGHTED, at_risk(3), at_risk(2))
    for title, names in (
        ("## Firm hits by kind", Kind),
        ("## Firm hits by what the point needed", Needs),
        ("## Firm hits by risk", by_risk),
    ):
        headings = [str(name) for name in names if possible[name]]
        if headings:

            def cells(score: Score, headings: list[str] = headings) -> list[str]:
                return [score.points.show(heading) for heading in headings]

            sections += [title, result_table(results, labels, headings, cells)]
    # Left out where no key gives risk, since the findings' risk says little without the points' risk beside it.
    if possible[WEIGHTED]:
        levels = sorted(RISK_LEVELS, reverse=True)
        header = [at_risk(level) for level in levels]
        if everything.unrated:
            header.append("Unrated runs")

        def found(score: Score) -> list[str]:
            """A run graded before the grader rated risk reads `unrated`, and a total counts the rated runs alone."""
            counts = [str(score.found[level]) if score.rated else "unrated" for level in levels]
            if everything.unrated:
                counts.append(str(score.unrated))
            return counts

        title = "## Findings the key does not name, by the risk the grader gave them"
        sections += [title, result_table(results, labels, header, found)]
    return "\n\n".join(sections)


def missed_line(scored: Scored) -> str:
    """Sample: `- 101 baseline round 1: missed P2 P5, partial P3`."""
    hits = scored.grade.matched(Match.HIT)
    partial = scored.grade.matched(Match.PARTIAL) - hits
    names = {
        "missed": [point.id for point in scored.firm if point.id not in hits | partial],
        "partial": [point.id for point in scored.firm if point.id in partial],
    }
    parts = [f"{name} {' '.join(ids)}" for name, ids in names.items() if ids]
    if not scored.grade.findings:
        parts.append(f"the report makes no findings, so check that {scored.run.report} is the review")
    return f"- {scored.run}: {', '.join(parts) or 'every firm point hit'}"


def call_lines(scored: Scored) -> list[str]:
    if scored.calls is None:
        return [f"- {scored.run}: no transcript was found, so where it looked is not known"]
    lines = [f"  - {call.why}: {call.tool} `{call.shown}`" for call in scored.calls]
    return [f"- {scored.run}", *lines] if lines else []


def full_report(bench: Bench, keys: dict[str, Key]) -> str:
    results = collect(bench, keys)
    scored = [results.scored[run] for run in results.runs() if run in results.scored]
    sections = [tables(results, {pr: pr for pr in keys}), "## Firm points not hit", "\n".join(map(missed_line, scored))]
    if results.missing:
        lines = []
        for run in results.runs():
            if run in results.missing:
                detail = results.details[run]
                lines.append(f"- {run}: {results.missing[run]}{f', {detail}' if detail else ''}")
        sections += ["## Missing runs", "\n".join(lines)]
    calls = [line for one in scored for line in call_lines(one)]
    if calls:
        explanation = (
            "Each call went somewhere an answer could have been. Where one was seen, add the point's id to excluded.txt"
            " in the run's directory."
        )
        sections += ["## Calls to judge", explanation, "\n".join(calls)]
    return "\n\n".join(sections) + "\n"


def shared_labels(bench: Bench, prs: Iterable[str]) -> dict[str, str]:
    """A number for each pull request, remembered in the bench so that a later table gives it the same one."""
    path = bench.root / "shared-names.json"
    labels = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    for pr in sorted(set(prs) - labels.keys()):
        labels[pr] = f"PR {len(labels) + 1}"
    write_json(path, labels)
    return labels


def shared_report(bench: Bench, keys: dict[str, Key]) -> str:
    return tables(collect(bench, keys), shared_labels(bench, keys)) + "\n"
