"""wger's own settings, plus lifekit's one extra endpoint (lifekit_urls.py).

The `web` service selects this module with DJANGO_SETTINGS_MODULE
(compose/wger/docker-compose.yml).
"""

from settings.main import *  # noqa: F401,F403

ROOT_URLCONF = "lifekit_urls"
