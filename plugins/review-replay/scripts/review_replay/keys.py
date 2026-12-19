"""Answer keys: what the human reviewer wanted on one pull request."""

import hashlib
import re
from collections import Counter
from dataclasses import dataclass
from enum import StrEnum

from review_replay.bench import Bench, checked_name
from review_replay.repositories import commit_id, git
from review_replay.tables import BenchError, Table, read_toml

COMMIT = re.compile(r"[0-9a-f]{7,64}")
POINT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")


class Kind(StrEnum):
    BUG = "bug"
    REQUIREMENT = "requirement"
    DESIGN = "design"
    DUPLICATION = "duplication"
    UNNEEDED = "unneeded code"
    CONVENTION = "convention"
    NAMING = "naming"
    STYLE = "style"
    TESTS = "tests"
    OTHER = "other"


class Needs(StrEnum):
    """What a reviewer had to have seen to raise the point."""

    DIFF = "diff"
    REPOSITORY = "repository"
    UNWRITTEN = "unwritten"


@dataclass(frozen=True)
class Point:
    id: str
    kind: Kind
    needs: Needs
    is_soft: bool
    where: str
    wanted: str


@dataclass(frozen=True)
class Declined:
    id: str
    where: str
    raised: str


@dataclass(frozen=True)
class Key:
    pr: str
    base: str
    head: str
    points: tuple[Point, ...]
    declined: tuple[Declined, ...]

    def for_matcher(self) -> str:
        """The key as the matcher reads it.

        Kind, needs and softness stay out: they say how a point is counted, which could sway whether it is matched.

            # Points

            ## P1, src/cart.py:12

            The total should be rounded once, after the sum.

            # Declined

            ## D1, src/cart.py:30

            Asked for a cache, and was told it is not worth it yet.
        """
        points = [f"## {point.id}, {point.where}\n\n{point.wanted.strip()}\n" for point in self.points]
        declined = [f"## {point.id}, {point.where}\n\n{point.raised.strip()}\n" for point in self.declined]
        return "\n".join(["# Points\n", *points, "# Declined\n", *(declined or ["None.\n"])])

    def digest(self) -> str:
        return hashlib.sha256(self.for_matcher().encode()).hexdigest()


def choice(table: Table, name: str, options: type[StrEnum]) -> str:
    value = table.take(name, str)
    if value not in list(options):
        allowed = ", ".join(f'"{option}"' for option in options)
        raise table.error(f"`{name}` is {value!r}, and must be one of {allowed}")
    return value


def take_id(table: Table) -> str:
    value = table.take("id", str)
    if not POINT_ID.fullmatch(value):
        raise table.error(f"`id` is {value!r}, and may hold only letters, digits, dashes and underscores")
    table.where = f"{table.where} ({value})"
    return value


def read_point(table: Table) -> Point:
    point = Point(
        id=take_id(table),
        kind=Kind(choice(table, "kind", Kind)),
        needs=Needs(choice(table, "needs", Needs)),
        is_soft=table.take("soft", bool, False),
        where=table.take("where", str),
        wanted=table.take("wanted", str),
    )
    table.finish()
    return point


def read_declined(table: Table) -> Declined:
    declined = Declined(take_id(table), table.take("where", str), table.take("raised", str))
    table.finish()
    return declined


def parse_key(pr: str, table: Table) -> Key:
    key = Key(
        pr=pr,
        base=table.take("base", str),
        head=table.take("head", str),
        points=tuple(read_point(entry) for entry in table.tables("points")),
        declined=tuple(read_declined(entry) for entry in table.tables("declined")),
    )
    table.finish()
    if not key.points:
        raise table.error("has no [[points]], so there is nothing to score a review against")
    uses = Counter([*(point.id for point in key.points), *(point.id for point in key.declined)])
    repeated = [point_id for point_id, count in uses.items() if count > 1]
    if repeated:
        raise table.error(f"more than one point has the id {', '.join(repeated)}")
    return key


def load_key(bench: Bench, pr: str) -> Key:
    """The key with both commits as full ids the source repository holds."""
    label = f"keys/{checked_name(pr, 'pull request')}.toml"
    table = read_toml(bench.root / "keys" / f"{pr}.toml", label)
    key = parse_key(pr, table)
    commits = {}
    for name, value in (("base", key.base), ("head", key.head)):
        # A branch or tag can move, and the review would then be of another change.
        if not COMMIT.fullmatch(value):
            raise table.error(f"`{name}` is {value!r}, and must be a commit id of at least 7 characters")
        try:
            commits[name] = commit_id(bench.source.path, value)
        except BenchError as error:
            raise table.error(f"`{name}`: {error}") from None
    merge_base = git(bench.source.path, "merge-base", commits["base"], commits["head"]).strip()
    if merge_base != commits["base"]:
        raise table.error(
            f"`base` is not an ancestor of `head`, so the range would undo other work. Their merge base is {merge_base}"
        )
    if commits["base"] == commits["head"]:
        raise table.error("`base` and `head` are the same commit")
    return Key(pr, commits["base"], commits["head"], key.points, key.declined)
