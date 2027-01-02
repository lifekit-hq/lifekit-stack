"""The OpenClaw deploy runs no npm install of skill dependencies or CLIs inside the running gateway."""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def test_the_deploy_installs_no_packages_inside_the_running_gateway():
    """Intent (image-entrypoint): a package installed into the running container is gone on its
    next recreate, so skill deps and CLIs come from the gateway image, never from the deploy."""
    script = (REPO / "scripts/deploy-openclaw.sh").read_text()
    assert not re.search(r"\bnpm (install|i|ci)\b", script)
