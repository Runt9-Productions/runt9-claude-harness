"""Reading the TOML a person wrote: every field is taken by name and type, and one nobody takes is a mistake."""

import tomllib
from pathlib import Path
from typing import Any


class BenchError(Exception):
    """Something the user can put right; the message names the file and what is wrong in it."""


REQUIRED = object()
TYPE_NAMES = {str: "text", int: "a whole number", bool: "true or false", list: "a list", dict: "a table"}


class Table:
    def __init__(self, where: str, values: dict[str, Any]) -> None:
        self.where = where
        self.values = dict(values)

    def error(self, problem: str) -> BenchError:
        return BenchError(f"{self.where}: {problem}")

    def take(self, name: str, kind: type, default: Any = REQUIRED, *, may_be_empty: bool = False) -> Any:
        if name not in self.values:
            if default is REQUIRED:
                raise self.error(f"`{name}` is missing")
            return default
        value = self.values.pop(name)
        # isinstance would let true through as a whole number.
        if type(value) is not kind:
            raise self.error(f"`{name}` must be {TYPE_NAMES[kind]}, not {value!r}")
        if kind is str and not value.strip() and not may_be_empty:
            raise self.error(f"`{name}` is empty")
        return value

    def texts(self, name: str, default: Any = REQUIRED) -> tuple[str, ...]:
        values = self.take(name, list, default)
        if not all(isinstance(value, str) and value for value in values):
            raise self.error(f"`{name}` must be a list of text")
        return tuple(values)

    def table(self, name: str) -> "Table":
        """The table under name, empty when the file has none."""
        return Table(f"{self.where}, [{name}]", self.take(name, dict, {}))

    def tables(self, name: str) -> list["Table"]:
        entries = self.take(name, list, [])
        if not all(isinstance(entry, dict) for entry in entries):
            raise self.error(f"`{name}` must be written as [[{name}]] tables")
        return [Table(f"{self.where}, [[{name}]] number {n}", entry) for n, entry in enumerate(entries, start=1)]

    def finish(self) -> None:
        if self.values:
            unknown = ", ".join(f"`{name}`" for name in self.values)
            raise self.error(f"unknown field {unknown}")


def read_toml(path: Path, label: str) -> Table:
    try:
        return Table(label, tomllib.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        raise BenchError(f"{label}: no such file ({path})") from None
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise BenchError(f"{label}: {error}") from None
