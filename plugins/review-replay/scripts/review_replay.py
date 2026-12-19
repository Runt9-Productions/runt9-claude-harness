#!/usr/bin/env python3
"""Replay past pull requests through an AI code reviewer and score it against what humans said.

Needs Python 3.11 or newer, git, and `claude` on PATH. `review_replay.py <command> --help` has each command's options.
"""

# This file must parse on every Python 3, so that an old one reaches the message below instead of a syntax error.
import sys

if sys.version_info < (3, 11):  # noqa: UP036  (ruff assumes the version this check enforces)
    found = ".".join(str(part) for part in sys.version_info[:3])
    sys.exit("review-replay needs Python 3.11 or newer, and this is Python " + found + ". Run it with a newer python3.")

from review_replay.cli import main

if __name__ == "__main__":
    sys.exit(main(__doc__))
