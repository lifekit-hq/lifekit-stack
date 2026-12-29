#!/usr/bin/env bash
# add-project.sh <name> - one Bugsink project for one running service, with its
# alert webhook pointed at error-door, and its DSN on stdout.
#
# The DSN is a credential: it is the only thing printed, one line, and nothing
# here puts it in a log or a command line. Never run it on a terminal: the crew
# runs it as the source of an `infinitary-secrets-axi bring`, then adds the
# value to the master file with set-secret.sh --publish master --add
# (docs/runbook.md "Error tracker and its door", step 3). Run on the server as
# the admin account (docker access). Re-running finds the project and the
# webhook again and prints the same DSN: it creates nothing twice.
#
# <name> is the service's name as a request id carries it (lowercase words and
# hyphens): error-door builds err-<name>-<issue>-<reason> from it. The webhook
# URL carries error-door's secret path token, read from its spool, so no other
# container on lifekit-shared can post a note.
# BUGSINK_CONTAINER and ERRORS_DOOR_CONTAINER name the running containers
# (defaults bugsink-bugsink-1 and bugsink-error-door-1, compose project `bugsink`).
set -euo pipefail
set +x

name="${1:-}"
[[ "${name}" =~ ^[a-z][a-z0-9-]{1,38}$ ]] || { echo "usage: add-project.sh <service name: lowercase words and hyphens>" >&2; exit 2; }
container="${BUGSINK_CONTAINER:-bugsink-bugsink-1}"
door="${ERRORS_DOOR_CONTAINER:-bugsink-error-door-1}"
token="$(docker exec "${door}" cat /spool/hook-token 2>/dev/null | tr -d '[:space:]')" || true
[[ -n "${token}" ]] || { echo "add-project: error-door has no hook token yet (is ${door} running?)" >&2; exit 1; }
webhook="${ERRORS_WEBHOOK_URL:-http://error-door:8100/hook}/${token}"

# The token-bearing URL goes by name only: a value on docker exec's command line
# is readable by every local account in /proc.
export ERRORS_PROJECT="${name}" ERRORS_WEBHOOK="${webhook}"
out="$(docker exec -i -e ERRORS_PROJECT -e ERRORS_WEBHOOK "${container}" \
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
    MessagingServiceConfig.objects.filter(project=project, kind="custom", display_name="error-door").delete()
    MessagingServiceConfig.objects.create(project=project, kind="custom", display_name="error-door", config=config)
# The services reach Bugsink by its name on lifekit-shared, not by BASE_URL.
print("DSN=http://%s@bugsink:8000/%d" % (project.sentry_key.hex, project.id))
')"
dsn="$(printf '%s\n' "${out}" | sed -n 's/^DSN=//p')"
[[ -n "${dsn}" ]] || { echo "add-project: Bugsink gave no DSN (is ${container} running?)" >&2; exit 1; }
printf '%s\n' "${dsn}"
