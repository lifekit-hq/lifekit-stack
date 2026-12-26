"""Where a reader's env file is, from Python.

Runs `env_file_of` from env-files.sh beside it, so the path and the fallback
to the shared file an earlier render wrote live in that one file.

    path = env_files.env_file_of("openclaw")   # a Path; the file may not exist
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
