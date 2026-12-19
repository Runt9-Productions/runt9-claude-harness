"""Matching a report to an answer key with a separate agent, and checking that agent on a known answer."""

import json
import shutil
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from review_replay.bench import TEMPLATES, Bench
from review_replay.claude import ClaudeError, run_claude
from review_replay.keys import Key, parse_key
from review_replay.tables import BenchError, read_toml

KNOWN = Path(__file__).resolve().parent / "known"
# --restricted confines Read to the directory the matcher starts in and loads no settings, plugins or instructions.
CONFINED = ("--restricted", "--strict-mcp-config", "--tools", "Read", "--no-session-persistence")


class Match(StrEnum):
    HIT = "hit"
    PARTIAL = "partial"
    DECLINED = "declined"
    REAL = "real"
    NOISE = "noise"


SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["findings"],
    "properties": {
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["finding", "class", "points", "why"],
                "properties": {
                    "finding": {"type": "string"},
                    "class": {"enum": list(Match)},
                    "points": {"type": "array", "items": {"type": "string"}},
                    "why": {"type": "string"},
                },
            },
        }
    },
}


class CutOffError(Exception):
    """A usage limit ended a run, so any other started now would end the same way."""


class GradeError(Exception):
    """The matcher's answer cannot be used; grading again may give one that can."""


@dataclass(frozen=True)
class Finding:
    summary: str
    match: Match
    points: tuple[str, ...]
    why: str


@dataclass(frozen=True)
class Grade:
    key_digest: str
    findings: tuple[Finding, ...]

    def matched(self, match: Match) -> set[str]:
        return {point for finding in self.findings if finding.match is match for point in finding.points}

    def count(self, match: Match) -> int:
        return sum(finding.match is match for finding in self.findings)


def read_findings(values: list[dict[str, Any]], key: Key) -> tuple[Finding, ...]:
    points = {point.id for point in key.points}
    declined = {point.id for point in key.declined}
    allowed = {Match.HIT: points, Match.PARTIAL: points, Match.DECLINED: declined}
    findings = []
    for value in values:
        finding = Finding(value["finding"], Match(value["class"]), tuple(value["points"]), value["why"])
        if finding.match in allowed:
            unknown = set(finding.points) - allowed[finding.match]
            if unknown or not finding.points:
                named = ", ".join(sorted(unknown)) or "no point"
                raise GradeError(f"the matcher called a finding {finding.match} and named {named}")
        elif finding.points:
            raise GradeError(f"the matcher called a finding {finding.match} and still named a point")
        findings.append(finding)
    return tuple(findings)


def grade_report(bench: Bench, key: Key, report: Path, patch: Path, directory: Path) -> Grade:
    """Match report to key in directory/match, and leave the grade in directory/match.json."""
    workplace = directory / "match"
    result = directory / "match.json"
    result.unlink(missing_ok=True)
    if workplace.exists():
        shutil.rmtree(workplace)
    workplace.mkdir(parents=True)
    (workplace / "answer-key.md").write_text(key.for_matcher(), encoding="utf-8")
    shutil.copy(report, workplace / "review.md")
    shutil.copy(patch, workplace / "patch.diff")
    prompt = (TEMPLATES / "matcher.md").read_text(encoding="utf-8")
    arguments = [*CONFINED, *bench.grader_args, "--json-schema", json.dumps(SCHEMA)]
    try:
        # Printed outside the matcher's directory, where it could read it.
        reply = run_claude(workplace, prompt, arguments, directory / "match-reply.json")
    except ClaudeError as error:
        raise GradeError(str(error)) from None
    cut_off = reply.cut_off()
    if cut_off:
        raise CutOffError(cut_off)
    if reply.is_error or not isinstance(reply.structured, dict):
        raise GradeError(f"the matcher gave no grade: {reply.text[:300]}")
    grade = Grade(key.digest(), read_findings(reply.structured["findings"], key))
    saved = {"key": grade.key_digest, "findings": reply.structured["findings"]}
    write_json(result, saved)
    return grade


def load_grade(directory: Path, key: Key) -> Grade | None:
    """The grade given against key as it now reads; None when there is none."""
    path = directory / "match.json"
    if not path.exists():
        return None
    saved = json.loads(path.read_text(encoding="utf-8"))
    if saved["key"] != key.digest():
        return None
    return Grade(saved["key"], read_findings(saved["findings"], key))


def write_json(path: Path, value: Any) -> None:
    """Whole or not at all, since a file half written by a stopped command would read as a result."""
    partial = path.with_suffix(".partial")
    partial.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    partial.replace(path)


def check_grader(bench: Bench) -> list[str]:
    """Grade the known report and say where the matcher differs from the right answer."""
    key = parse_key("known", read_toml(KNOWN / "key.toml", "the known key"))
    right = json.loads((KNOWN / "answer.json").read_text(encoding="utf-8"))
    try:
        grade = grade_report(bench, key, KNOWN / "report.md", KNOWN / "patch.diff", bench.root / "check")
    except (CutOffError, GradeError) as error:
        raise BenchError(f"the grader was not checked: {error}") from None
    problems = []
    for match in (Match.HIT, Match.PARTIAL, Match.DECLINED):
        expected, given = right[match], sorted(grade.matched(match))
        if given != expected:
            problems.append(f"{match}: gave {given}, and the right answer is {expected}")
    for match in (Match.REAL, Match.NOISE):
        if grade.count(match) != right[match]:
            problems.append(f"{match}: gave {grade.count(match)} findings, and the right answer is {right[match]}")
    return problems
