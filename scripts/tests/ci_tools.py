"""A skip for a missing command-line tool that the CI tests job cannot take.

A test that runs a tool skips where the tool is missing, so the suite still runs
on a machine without it. The CI tests job (.github/workflows/ci.yml) installs
some tools and names them in LIFEKIT_CI_TOOLS, space-separated. A test whose
missing tools are all named there runs anyway and fails on the missing tool,
so a dropped or broken install shows as a failure, never as a quiet skip.
"""

from __future__ import annotations

import os
import shutil

import pytest


def needs_tools(*tools: str) -> pytest.MarkDecorator:
    promised = set(os.environ.get("LIFEKIT_CI_TOOLS", "").split())
    missing = {t for t in tools if shutil.which(t) is None}
    return pytest.mark.skipif(
        bool(missing - promised), reason=f"needs {', '.join(tools)}"
    )
