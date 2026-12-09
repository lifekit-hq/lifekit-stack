#!/usr/bin/env python3
"""Export when the host's credentials end, for the expiry alerts.

Issue 1011 (parent 1009): the admin account's Claude `/login` runs firstmate
and every worker and ends on a hard 30-day date that nothing watched. Neither
`claude auth status --json` nor `cswap list --json` prints a token, and both
print the sign-in end (`loginExpiresAt`, the earlier of a login's two end
dates). This exporter reads exactly that field and nothing else:

- `claude auth status --json`, run as each declared Claude home's user
  (`--home NAME[:USER]`, repeatable) -> credential="claude-login", home=NAME,
  slot="".
- `cswap list --json`, run as `--cswap-user` -> credential="cswap-slot",
  home=<that user>, slot=<number>. A slot cswap holds out of rotation
  (`disabled`) keeps no date, so it is skipped; one that is enabled but shows no
  date is "unknown".

- `--fixed-dates FILE` (issue 1012): credentials no command can date, each a
  date declared in the repo (`fixed-dates.json`, installed beside this script)
  with the day it was set and where the date came from. The only one so far is
  the devclaw setup token (credential="setup-token", home="lifekit-hq/devclaw",
  slot=""), a one-year `claude setup-token` held as a GitHub Actions secret
  that nothing can read back. The file carries a date and a source, never a
  token; an entry missing either is not exported and the source reads down.

The output is the generic shape a later credential-expiry exporter (the
gateway's `openclaw models status`) can absorb by adding sources: one gauge per
credential, labelled {credential, home, slot}.

  lifekit_credential_expiry_timestamp_seconds{credential,home,slot}  when it ends
  lifekit_credential_expiry_known{credential,home,slot}  1 a date was read, 0 not
  lifekit_credential_source_up{source,home}  1 the command answered with JSON, 0 not

An unknown credential is never the same as a healthy one: a missing, failing
or unreadable source exports `source_up 0` and a credential with no date
exports `known 0`, each of which the `credential-expiry-unknown` rule alerts
on, and the pass exits 1 so the unit fails (`host-unit-down-or-failed`). No
credential value is read: only the status fields are parsed, and nothing the
commands print is logged.

Runs as root (a unit from scripts/credential-expiry), dropping to each user
with `setpriv` to run that user's own `claude` and `cswap`; as any other user it
can only run its own homes. Stdlib only. Installed by
scripts/host-gauge/install-host-gauges.sh as lifekit-credential-expiry.timer
(docs/secrets-runbook.md "Login expiry monitor").
"""

from __future__ import annotations

import argparse
import json
import os
import pwd
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

PROM_NAME = "credential_expiry.prom"
TIMEOUT_S = 60
TRIES = 2
RETRY_SLEEP_S = 5
EXPIRY = "lifekit_credential_expiry_timestamp_seconds"
KNOWN = "lifekit_credential_expiry_known"
SOURCE_UP = "lifekit_credential_source_up"
CLAUDE_LOGIN = "claude-login"
CSWAP_SLOT = "cswap-slot"
FIXED_SOURCE = "fixed-dates"
FIXED_HOME = "declared"

Sample = tuple[str, dict, float]


def epoch_seconds(value) -> float | None:
    """An ISO-8601 string or an epoch in ms, as epoch seconds; None when neither."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value / 1000
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def as_user(user: str, cmd: list[str], setpriv: str) -> list[str] | None:
    """cmd as that user, in a clean environment (no token variable can outrank
    the stored login being dated); None when this process cannot become them."""
    try:
        entry = pwd.getpwnam(user)
    except KeyError:
        return None
    env = [
        "env",
        "-i",
        f"HOME={entry.pw_dir}",
        f"PATH={entry.pw_dir}/.local/bin:/usr/local/bin:/usr/bin:/bin",
        "LANG=C.UTF-8",
    ]
    if entry.pw_uid == os.geteuid():
        return [*env, *cmd]
    if os.geteuid() != 0:
        return None
    return [
        setpriv,
        f"--reuid={entry.pw_uid}",
        f"--regid={entry.pw_gid}",
        "--init-groups",
        *env,
        *cmd,
    ]


def run_json(user: str, cmd: list[str], setpriv: str):
    """The command's JSON reply (a dict), or None when no attempt gave one.

    `claude auth status` exits non-zero when signed out but still prints JSON,
    so the exit code is not read; stdout and stderr are never logged."""
    argv = as_user(user, cmd, setpriv)
    if argv is None:
        return None
    for attempt in range(TRIES):
        if attempt:
            time.sleep(RETRY_SLEEP_S)
        try:
            proc = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                timeout=TIMEOUT_S,
                check=False,
            )
            reply = json.loads(proc.stdout)
        except (subprocess.TimeoutExpired, OSError, json.JSONDecodeError):
            continue
        if isinstance(reply, dict):
            return reply
    return None


def claude_login_samples(home: str, status: dict | None) -> list[Sample]:
    """One home's `claude auth status` reply -> samples; None = source down."""
    source = {"source": "claude-auth-status", "home": home}
    if status is None:
        return [(SOURCE_UP, source, 0)]
    labels = {"credential": CLAUDE_LOGIN, "home": home, "slot": ""}
    out: list[Sample] = [(SOURCE_UP, source, 1)]
    expires = epoch_seconds(status.get("loginExpiresAt"))
    if expires is None:
        return [*out, (KNOWN, labels, 0)]
    return [*out, (EXPIRY, labels, expires), (KNOWN, labels, 1)]


def cswap_samples(user: str, listing: dict | None) -> list[Sample]:
    """`cswap list --json` -> one set of samples per slot; None = source down."""
    source = {"source": "cswap-list", "home": user}
    accounts = listing.get("accounts") if isinstance(listing, dict) else None
    if not isinstance(accounts, list):
        return [(SOURCE_UP, source, 0)]
    out: list[Sample] = [(SOURCE_UP, source, 1)]
    for account in accounts:
        if not isinstance(account, dict):
            continue
        number = account.get("number")
        if isinstance(number, bool) or not isinstance(number, int):
            return [(SOURCE_UP, source, 0)]
        labels = {"credential": CSWAP_SLOT, "home": user, "slot": str(number)}
        expires = epoch_seconds(account.get("loginExpiresAt"))
        if expires is not None:
            out += [(EXPIRY, labels, expires), (KNOWN, labels, 1)]
        elif account.get("disabled") is not True:
            out.append((KNOWN, labels, 0))
    return out


def declared_epoch(value) -> float | None:
    """A declared YYYY-MM-DD as epoch seconds at 00:00 UTC; None for anything else."""
    if not isinstance(value, str) or len(value) != 10:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=UTC).timestamp()
    except ValueError:
        return None


def fixed_samples(declared: object) -> list[Sample]:
    """The declared-dates file's parsed JSON -> samples; None/malformed = source down.

    Every entry needs a credential, a home, an `expires` date, the day it was
    `set` and a `source` saying where the date came from; one that lacks any is
    a source that is down (the rule for unknown says so), never a silent skip."""
    source = {"source": FIXED_SOURCE, "home": FIXED_HOME}
    entries = declared.get("credentials") if isinstance(declared, dict) else None
    if not isinstance(entries, list) or not entries:
        return [(SOURCE_UP, source, 0)]
    out: list[Sample] = []
    for entry in entries:
        if not isinstance(entry, dict):
            return [(SOURCE_UP, source, 0)]
        credential, home = entry.get("credential"), entry.get("home")
        expires = declared_epoch(entry.get("expires"))
        if (
            not (isinstance(credential, str) and credential)
            or not (isinstance(home, str) and home)
            or expires is None
            or declared_epoch(entry.get("set")) is None
            or not (isinstance(entry.get("source"), str) and entry["source"])
        ):
            return [(SOURCE_UP, source, 0)]
        labels = {"credential": credential, "home": home, "slot": ""}
        out += [(EXPIRY, labels, expires), (KNOWN, labels, 1)]
    return [(SOURCE_UP, source, 1), *out]


def read_fixed(path: Path) -> object:
    """The declared-dates file's JSON, or None when it is missing or not JSON."""
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


HELP = {
    EXPIRY: "When a credential's sign-in ends (epoch seconds); only while a date was read",
    KNOWN: "1 when the credential's end date was read on the last pass, 0 when it could not be",
    SOURCE_UP: "Whether the command behind a credential answered with JSON on the last pass",
}


def esc(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def render_prom(samples: list[Sample]) -> str:
    lines: list[str] = []
    for name in (EXPIRY, KNOWN, SOURCE_UP):
        lines += [f"# HELP {name} {HELP[name]}", f"# TYPE {name} gauge"]
        for n, labels, value in samples:
            if n != name:
                continue
            text = ",".join(f'{k}="{esc(v)}"' for k, v in labels.items())
            lines.append(f"{name}{{{text}}} {value:.15g}")
    return "\n".join(lines) + "\n"


def write_atomic(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as out:
            out.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def collect(
    homes: list[str],
    cswap_user: str | None,
    setpriv: str,
    fixed_dates: Path | None = None,
) -> list[Sample]:
    samples: list[Sample] = []
    for spec in homes:
        name, _, user = spec.partition(":")
        status = run_json(user or name, ["claude", "auth", "status", "--json"], setpriv)
        samples += claude_login_samples(name, status)
    if cswap_user:
        listing = run_json(cswap_user, ["cswap", "list", "--json"], setpriv)
        samples += cswap_samples(cswap_user, listing)
    if fixed_dates:
        samples += fixed_samples(read_fixed(fixed_dates))
    return samples


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--textfile", required=True, help="node-exporter textfile directory"
    )
    parser.add_argument(
        "--home",
        action="append",
        default=[],
        metavar="NAME[:USER]",
        help="a Claude home to date, run as USER (default NAME); repeatable",
    )
    parser.add_argument(
        "--cswap-user", help="the account whose cswap slots to date (none: skip)"
    )
    parser.add_argument(
        "--fixed-dates",
        type=Path,
        help="JSON of credentials whose end date is declared in the repo (none: skip)",
    )
    parser.add_argument("--setpriv", default=os.environ.get("SETPRIV", "setpriv"))
    args = parser.parse_args(argv)
    samples = collect(args.home, args.cswap_user, args.setpriv, args.fixed_dates)
    write_atomic(Path(args.textfile) / PROM_NAME, render_prom(samples))
    healthy = all(v for n, _, v in samples if n == SOURCE_UP) and all(
        v for n, _, v in samples if n == KNOWN
    )
    return 0 if healthy else 1


if __name__ == "__main__":
    sys.exit(main())
