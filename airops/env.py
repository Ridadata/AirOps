"""Load `.env` into the process environment.

`docker-compose` already reads `.env` for container environments. Python does
not, so a developer who set `AIROPS_S3_ENDPOINT` in `.env` and then ran the CLI
got no endpoint and no error -- the collector worked perfectly and silently
uploaded nothing. This closes that gap and nothing else.

**The real environment always wins.** Values already set are never overwritten,
so `.env` is a developer convenience that CI and a deployed process simply do
not have. A `.env` that could override an injected credential would be a way to
change production behaviour by leaving a file behind.

**Names are returned, values never are.** The caller can log what was loaded
without logging a secret, which is the only reason this returns anything.

Hand-rolled rather than adding `python-dotenv`: the format this needs is
`KEY=VALUE`, comments and blanks, and the file is one we write ourselves. The
parser is strict about that and refuses to guess at anything else.
"""

from __future__ import annotations

import os
from pathlib import Path

DEFAULT_PATH = Path(".env")


def parse(text: str) -> dict[str, str]:
    """Parse `.env` content. Pure, so the rules are testable without a file."""
    values: dict[str, str] = {}

    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue

        # `export FOO=bar` is what a shell user writes out of habit.
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()

        key, separator, value = line.partition("=")
        if not separator:
            # Not an assignment. Skipped rather than guessed at -- a malformed
            # line should not become a variable with an empty value.
            continue

        key = key.strip()
        if not key:
            continue

        value = value.strip()
        # Surrounding quotes are stripped; an unpaired quote is left alone,
        # because removing it would silently change the value.
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]

        values[key] = value

    return values


def load(path: Path | str = DEFAULT_PATH, *, override: bool = False) -> list[str]:
    """Load `path` into `os.environ`. Returns the NAMES set, sorted.

    Returns an empty list when the file is absent, which is the normal case in
    CI and in any deployed process -- a missing `.env` is not an error.

    An empty value is treated as unset and skipped. `.env.example` ships with
    `AIROPS_S3_ACCESS_KEY_ID=` and copying it without filling that in should
    leave the variable genuinely absent rather than present-and-empty, so the
    failure is "no credentials" rather than a confusing auth error.
    """
    file = Path(path)
    if not file.is_file():
        return []

    loaded: list[str] = []
    for key, value in parse(file.read_text(encoding="utf-8")).items():
        if not value:
            continue
        if not override and key in os.environ:
            continue
        os.environ[key] = value
        loaded.append(key)

    return sorted(loaded)
