"""Report a service's own errors to the shared error tracker (Bugsink), with names and
places only (docs/runbook.md, "Error tracker and its door"; platform contract item
`errors`, docs/platform-contract.md).

One module for every Python service of this stack: learn-mcp, memory-mcp and
container-exporter each copy this file into their image (the compose file's `errors`
build context). The SDK is Sentry's own, because the tracker speaks its protocol.

What leaves the process is decided here, in `scrub`, never at the call sites: an event
keeps the exception's type, the stack (module, function, file, line), the logger and the
message template, and the release; it drops the exception's value, the log call's
arguments, local variables, the request, the user, breadcrumbs and every other context.
A value can be a note body, a learning row or a token, and memory-mcp's and learn-mcp's
content must never leave in an event (plan LIS-295, part stack-report).

Off unless the service's DSN is in its environment, so merging a service that names a
DSN before the tracker holds a project for it sends nothing.
"""

from __future__ import annotations

import os
from typing import Any

import sentry_sdk
from sentry_sdk.integrations.logging import LoggingIntegration

# The one environment name every service reads its DSN from; the compose file maps
# the service's own secret (`<SERVICE>_ERRORS_DSN`) onto it, and the platform
# contract's `lifekit.contract.errors` label names it.
DSN_ENV = "ERRORS_DSN"
RELEASE_ENV = "ERRORS_RELEASE"
ENVIRONMENT = "production"

# Contexts the SDK fills from the process itself, none from a caller.
KEPT_CONTEXTS = ("runtime", "os")
KEPT_FRAME_KEYS = ("filename", "abs_path", "function", "module", "lineno", "in_app")


class SelfTestError(Exception):
    """The deliberate exception `selftest` raises."""


def _scrub_exception(values: list[dict[str, Any]]) -> None:
    for exc in values:
        exc["value"] = ""
        frames = (exc.get("stacktrace") or {}).get("frames") or []
        exc["stacktrace"] = {
            "frames": [
                {k: f[k] for k in KEPT_FRAME_KEYS if k in f} for f in frames
            ]
        }


def scrub(event: dict[str, Any], hint: dict[str, Any] | None = None):
    """The tracker's `before_send`: the event with no value of the running service in it."""
    event.pop("request", None)
    event.pop("user", None)
    event.pop("breadcrumbs", None)
    event.pop("extra", None)
    event.pop("tags", None)
    event.pop("message", None)
    event.pop("modules", None)
    event["contexts"] = {
        k: v for k, v in (event.get("contexts") or {}).items() if k in KEPT_CONTEXTS
    }
    entry = event.get("logentry")
    if entry:
        # The template ("cannot read %s") names the place; its arguments are values.
        event["logentry"] = {"message": entry.get("message") or ""}
    _scrub_exception((event.get("exception") or {}).get("values") or [])
    return event


def init(service: str, *, dsn: str | None = None, release: str | None = None, **extra):
    """Start reporting as `service`; returns whether a DSN was set.

    `extra` reaches `sentry_sdk.init`, which is how the tests give it a transport.
    """
    dsn = dsn if dsn is not None else os.environ.get(DSN_ENV, "")
    if not dsn:
        return False
    release = release if release is not None else os.environ.get(RELEASE_ENV, "")
    sentry_sdk.init(
        dsn=dsn,
        release=release or None,
        environment=ENVIRONMENT,
        server_name=service,
        include_local_variables=False,
        max_request_body_size="never",
        max_breadcrumbs=0,
        auto_session_tracking=False,
        send_client_reports=False,
        # No tracing and no framework hooks: errors reach the tracker through
        # the logging integration (every `log.exception`, and uvicorn's "Exception
        # in ASGI application") and the interpreter's excepthook.
        traces_sample_rate=None,
        auto_enabling_integrations=False,
        integrations=[LoggingIntegration(level=None, event_level="ERROR")],
        before_send=scrub,
        **extra,
    )
    return True


def capture(exc: BaseException) -> None:
    """Report an exception a service caught itself; nothing happens before `init`."""
    sentry_sdk.capture_exception(exc)


def selftest(service: str) -> None:
    """Report one deliberate exception, one tracker issue however often it runs.

    Run it inside the service's container: `python -c "import errors_report as e; e.selftest('<service>')"`.
    """
    try:
        raise SelfTestError("deliberate test exception")
    except SelfTestError:
        with sentry_sdk.new_scope() as scope:
            scope.fingerprint = ["errors-selftest", service]
            sentry_sdk.capture_exception()
    sentry_sdk.flush(5)
