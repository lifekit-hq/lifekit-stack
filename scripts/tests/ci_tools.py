"""A skip for a missing command-line tool that the CI tests job cannot take.

A test that runs a tool skips where the tool is missing, so the suite still runs
on a machine without it. The CI tests job (.github/workflows/ci.yml) installs
some tools and names them in LIFEKIT_CI_TOOLS, space-separated. A test whose
missing tools are all named there runs anyway and fails on the missing tool,
so a dropped or broken install shows as a failure, never as a quiet skip.

needs_tools decides before the test runs, from PATH. A test that learns only
while running that a tool is out of reach, such as one reached through a docker
image, calls tool_missing instead.
"""

from __future__ import annotations

import os
import shutil
from typing import NoReturn

import pytest


def _promised() -> set[str]:
    return set(os.environ.get("LIFEKIT_CI_TOOLS", "").split())


def needs_tools(*tools: str) -> pytest.MarkDecorator:
    missing = {t for t in tools if shutil.which(t) is None}
    return pytest.mark.skipif(
        bool(missing - _promised()), reason=f"needs {', '.join(tools)}"
    )


def tool_missing(tool: str, reason: str) -> NoReturn:
    # Hidden, as is any helper that calls this, so a skip or failure is
    # reported at the test's own line: -rs groups skips by that line.
    __tracebackhide__ = True
    if tool in _promised():
        pytest.fail(f"{reason}, and LIFEKIT_CI_TOOLS promises {tool}", pytrace=False)
    pytest.skip(reason)
