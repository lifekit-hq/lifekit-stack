"""Suite-wide isolation for scripts/tests.

Every install-*/ensure-* script ends by writing an install stamp
(scripts/lib/install-stamp.sh, issue 689) to /var/lib/lifekit/installed unless
LIFEKIT_INSTALLED_DIR names another directory. CI runs this suite on the VPS as
the lifekit account, which can write there, so a test that runs an installer
would otherwise record a commit the host never installed. Point the variable at
a throwaway directory before any test starts; a test that checks the default
location drops it from its own subprocess environment. The host deploy lock
(scripts/lib/deploy-lock.sh, /var/lib/lifekit/deploy.lock) moves there too, so a
test that runs deploy.sh or the bump rehearsal never waits on a real deploy.
"""

from __future__ import annotations

import os
import shutil
import tempfile

import pytest

_STAMPS = tempfile.mkdtemp(prefix="lifekit-installed-")


def pytest_configure(config):
    os.environ["LIFEKIT_INSTALLED_DIR"] = _STAMPS
    os.environ["LIFEKIT_DEPLOY_LOCK"] = os.path.join(_STAMPS, "deploy.lock")
    # The deploy tests run against fake dockers that have no browser container;
    # test_openclaw_browser_checks.py turns the check back on.
    os.environ["OPENCLAW_BROWSER_CHECKS"] = "off"


def pytest_unconfigure(config):
    shutil.rmtree(_STAMPS, ignore_errors=True)


@pytest.fixture
def cron_rows(tmp_path):
    """Name -> the row `reconcile.py apply` creates from the repo manifest."""
    import test_cron_reconcile as rc

    box = rc.Box(tmp_path, manifest=None)
    box.run("apply")
    return box.jobs()


# The `logto` fixture (fake Management API) is shared by the logto-admin and people tests.
from logto_fake import logto  # noqa: E402, F401
