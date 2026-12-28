#!/usr/bin/env bash
# add-project.sh <name> - one Bugsink project for one running service, with its
# alert webhook pointed at error-door, and its DSN on stdout.
#
#   bash scripts/errors/add-project.sh basket | bash scripts/set-secret.sh ...
#
# The DSN is a credential: it is the only thing printed, one line, and nothing
# here puts it in a log or a command line; pipe it to the secret store
# (docs/runbook.md "Error tracker and its door", step 5). Run on the server as
# the admin account (docker access). Re-running finds the project and the
# webhook again and prints the same DSN: it creates nothing twice.
#
# <name> is the service's name as a request id carries it (lowercase words and
# hyphens): error-door builds err-<name>-<issue>-<reason> from it.
# BUGSINK_CONTAINER names the running Bugsink container (default
# bugsink-bugsink-1, compose project `bugsink`).
set -euo pipefail
set +x

name="${1:-}"
[[ "${name}" =~ ^[a-z][a-z0-9-]{1,38}$ ]] || { echo "usage: add-project.sh <service name: lowercase words and hyphens>" >&2; exit 2; }
container="${BUGSINK_CONTAINER:-bugsink-bugsink-1}"
webhook="${ERRORS_WEBHOOK_URL:-http://error-door:8100/hook}"

out="$(docker exec -i -e "ERRORS_PROJECT=${name}" -e "ERRORS_WEBHOOK=${webhook}" "${container}" \
  bugsink-manage shell -c '
import json, os
from alerts.models import MessagingServiceConfig
from projects.models import Project
from teams.models import Team

name, hook = os.environ["ERRORS_PROJECT"], os.environ["ERRORS_WEBHOOK"]
team, _ = Team.objects.get_or_create(name="lifekit")
project, _ = Project.objects.get_or_create(slug=name, defaults={"team": team, "name": name})
config = json.dumps({"webhook_url": hook})
if not MessagingServiceConfig.objects.filter(project=project, kind="custom", config=config).exists():
    MessagingServiceConfig.objects.create(project=project, kind="custom", display_name="error-door", config=config)
# The services reach Bugsink by its name on lifekit-shared, not by BASE_URL.
print("DSN=http://%s@bugsink:8000/%d" % (project.sentry_key.hex, project.id))
')"
dsn="$(printf '%s\n' "${out}" | sed -n 's/^DSN=//p')"
[[ -n "${dsn}" ]] || { echo "add-project: Bugsink gave no DSN (is ${container} running?)" >&2; exit 1; }
printf '%s\n' "${dsn}"
