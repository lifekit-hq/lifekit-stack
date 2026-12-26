"""Where a reader's env file is, from Python.

Runs `env_file_of` from env-files.sh beside it, so the path and the fallback
to the shared file an earlier render wrote live in that one file.

    path = env_files.env_file_of("openclaw")   # a Path; the file may not exist
    env = env_files.read_keys(path, {"NAME"})  # only those keys, values unquoted
"""

from __future__ import annotations

import subprocess
from pathlib import Path

LIB = Path(__file__).resolve().with_name("env-files.sh")


def env_file_of(name: str) -> Path:
    p = subprocess.run(
        ["bash", "-c", 'source "$1" && env_file_of "$2"', "env-files", str(LIB), name],
        capture_output=True,
        text=True,
        check=True,
    )
    return Path(p.stdout.strip())


def read_keys(path: str | Path, keys: set[str]) -> dict[str, str]:
    """The `NAME=value` lines of `path` whose name is in `keys`; the rest of the
    file is never kept. An `export ` prefix and one pair of matching quotes
    around a value are dropped. A missing file reads as empty."""
    out: dict[str, str] = {}
    try:
        text = Path(path).read_text()
    except FileNotFoundError:
        return out
    for line in text.splitlines():
        key, sep, value = line.strip().partition("=")
        key = key.removeprefix("export ").strip()
        if not sep or key not in keys:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        out[key] = value
    return out
