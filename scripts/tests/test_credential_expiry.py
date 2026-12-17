"""Issues 1011 and 1012: the host credential-expiry gauge and its Grafana rules.

credential_expiry.py runs against fake `claude` and `cswap` binaries that print
canned status JSON, a token-shaped value included, to prove that only the end
dates are read and nothing the commands print is exported or logged. The rules
are evaluated by promtool over the exporter's own textfile output: a login 6
days out fires, 8 days out does not, and a source that did not answer is
"unknown" (its own rule fires), never "fine". Issue 1012 adds credentials no
command can date: their end date is declared in the repo
(`fixed-dates.json`), exported beside the logins and Infinitary's own sign-ins, and the setup-token rule
fires 30 days ahead (29 days out fires, 31 does not).
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shlex
import stat
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_alert_rules as alerts

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/credential-expiry/credential_expiry.py"
UNIT = REPO / "scripts/credential-expiry/lifekit-credential-expiry.service"
FIXED = REPO / "scripts/credential-expiry/fixed-dates.json"
SECRET = "sk-ant-oat01-fake-test-value"
DAY_S = 86400
# promtool evaluates at 5m = 300s after epoch 0.
AT = 300


def load():
    spec = importlib.util.spec_from_file_location("credential_expiry", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ce = load()


def iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).isoformat().replace("+00:00", "Z")


def status(epoch: float | None) -> dict:
    """`claude auth status --json`, with a token-shaped field a leak would show."""
    return {
        "loggedIn": True,
        "authMethod": "claude.ai",
        "loginExpiresAt": None if epoch is None else iso(epoch),
        "accessToken": SECRET,
    }


def listing(*slots: tuple[int, float | None, bool]) -> dict:
    return {
        "activeAccountNumber": 1,
        "accounts": [
            {
                "number": n,
                "active": n == 1,
                "disabled": disabled,
                "loginExpiresAt": None if end is None else iso(end),
                "accessToken": SECRET,
            }
            for n, end, disabled in slots
        ],
    }


def lines(samples) -> list[str]:
    return [
        line
        for line in ce.render_prom(samples).splitlines()
        if line and not line.startswith("#")
    ]


def series(samples) -> list[tuple[str, float]]:
    out = []
    for line in lines(samples):
        selector, value = line.rsplit(" ", 1)
        out.append((selector, float(value)))
    return out


# ── the exporter ──────────────────────────────────────────────────────────────


def test_a_login_end_date_is_exported_with_its_labels():
    end = AT + 6 * DAY_S
    samples = ce.claude_login_samples("denys", status(end))
    assert (
        f'lifekit_credential_expiry_timestamp_seconds{{credential="claude-login",home="denys",slot=""}} {end}'
        in lines(samples)
    )
    assert (
        'lifekit_credential_expiry_known{credential="claude-login",home="denys",slot=""} 1'
        in lines(samples)
    )
    assert (
        'lifekit_credential_source_up{source="claude-auth-status",home="denys"} 1'
        in lines(samples)
    )


def test_cswap_slots_are_dated_per_slot_and_a_disabled_slot_without_a_date_is_skipped():
    end = AT + 10 * DAY_S
    samples = ce.cswap_samples(
        "denys",
        listing(
            (1, end, False), (3, None, True), (4, end + DAY_S, True), (5, None, False)
        ),
    )
    text = "\n".join(lines(samples))
    assert f'credential="cswap-slot",home="denys",slot="1"}} {end}' in text
    # A disabled slot that still shows a date is watched too (a stale one is seen).
    assert f'credential="cswap-slot",home="denys",slot="4"}} {end + DAY_S}' in text
    # Disabled, no date: cswap keeps none, nothing to watch.
    assert 'slot="3"' not in text
    # Enabled, no date: unknown.
    assert (
        'lifekit_credential_expiry_known{credential="cswap-slot",home="denys",slot="5"} 0'
        in text
    )
    assert (
        'expiry_timestamp_seconds{credential="cswap-slot",home="denys",slot="5"}'
        not in text
    )


@pytest.mark.parametrize(
    "reply",
    [None, {"loggedIn": False}, {"loginExpiresAt": "soon"}, {"loginExpiresAt": ""}],
)
def test_a_home_with_no_readable_date_is_unknown_never_a_date(reply):
    text = "\n".join(lines(ce.claude_login_samples("fmcrew", reply)))
    assert "expiry_timestamp_seconds" not in text
    if reply is None:
        assert (
            'lifekit_credential_source_up{source="claude-auth-status",home="fmcrew"} 0'
            in text
        )
    else:
        assert (
            'lifekit_credential_expiry_known{credential="claude-login",home="fmcrew",slot=""} 0'
            in text
        )


@pytest.mark.parametrize(
    "reply",
    [None, {}, {"accounts": "none"}, {"accounts": [{"loginExpiresAt": iso(AT)}]}],
)
def test_an_unreadable_cswap_listing_is_unknown_never_empty(reply):
    text = "\n".join(lines(ce.cswap_samples("denys", reply)))
    assert 'lifekit_credential_source_up{source="cswap-list",home="denys"} 0' in text
    assert "expiry" not in text


# ── Infinitary's own Claude sign-ins ──────────────────────────────────────────
# Intent: the list includes Infinitary's sign-in on the host, read with
# `claude auth status` of its account folder.


def infinitary_home(tmp_path: Path, monkeypatch, ends: dict[str, str]) -> None:
    """A home with one folder per account; a fake `claude` answers per CLAUDE_CONFIG_DIR."""
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / "bin").mkdir()
    for account, reply in ends.items():
        folder = home / f".claude-infinitary-{account}"
        folder.mkdir()
        (folder / "reply.json").write_text(reply)
    claude = home / "bin" / "claude"
    claude.write_text(
        "#!/bin/sh\n"
        '[ "$*" = "auth status --json" ] || exit 9\n'
        'cat "$CLAUDE_CONFIG_DIR/reply.json"\n'
    )
    claude.chmod(0o755)
    monkeypatch.setattr(
        ce.pwd, "getpwnam", lambda user: type("U", (), {"pw_dir": str(home)})
    )
    monkeypatch.setattr(
        ce,
        "as_user",
        lambda user, cmd, setpriv: [
            "env",
            "-i",
            f"PATH={home}/bin:/usr/bin:/bin",
            *cmd,
        ],
    )
    monkeypatch.setattr(ce, "RETRY_SLEEP_S", 0)


def test_each_infinitary_account_folder_is_dated_from_its_own_status(
    tmp_path, monkeypatch
):
    infinitary_home(
        tmp_path,
        monkeypatch,
        {
            "4a1c096b": json.dumps(
                {**status(None), "loginExpiresAt": "2027-01-14T11:09:29.552Z"}
            ),
            "0badf00d": json.dumps(status(None)),
        },
    )
    text = "\n".join(lines(ce.collect([], None, "setpriv", infinitary_user="denys")))
    assert (
        'lifekit_credential_expiry_timestamp_seconds{credential="infinitary-login",'
        'home="denys",slot="4a1c096b"} 1799924969.552'
    ) in text
    # Signed out or undated: unknown, never a date.
    assert (
        'lifekit_credential_expiry_known{credential="infinitary-login",home="denys",slot="0badf00d"} 0'
        in text
    )
    assert SECRET not in text
    assert 'slot=""' not in text


def test_an_infinitary_folder_that_does_not_answer_is_down(tmp_path, monkeypatch):
    infinitary_home(tmp_path, monkeypatch, {"4a1c096b": "not json"})
    samples = ce.collect([], None, "setpriv", infinitary_user="denys")
    assert lines(samples) == [
        'lifekit_credential_source_up{source="infinitary-auth-status",home="denys/4a1c096b"} 0'
    ]
    assert fires(UNKNOWN, samples, ">", 0) is True


def test_no_infinitary_folder_at_all_is_down_not_silently_absent(tmp_path, monkeypatch):
    infinitary_home(tmp_path, monkeypatch, {})
    samples = ce.collect([], None, "setpriv", infinitary_user="denys")
    assert lines(samples) == [
        'lifekit_credential_source_up{source="infinitary-auth-status",home="denys"} 0'
    ]


def fake_binaries(tmp_path: Path, claude_out: str, cswap_out: str) -> None:
    for name, out in (("claude", claude_out), ("cswap", cswap_out)):
        path = tmp_path / name
        path.write_text(f"#!/bin/sh\ncat <<'JSON'\n{out}\nJSON\nexit 1\n")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)


def run_main(tmp_path, monkeypatch, capsys, claude_out, cswap_out, *extra):
    fake_binaries(tmp_path, claude_out, cswap_out)
    monkeypatch.setattr(
        ce, "as_user", lambda user, cmd, setpriv: [str(tmp_path / cmd[0]), *cmd[1:]]
    )
    monkeypatch.setattr(ce, "RETRY_SLEEP_S", 0)
    textfile = tmp_path / "textfile"
    textfile.mkdir()
    code = ce.main(
        [
            "--textfile",
            str(textfile),
            "--home",
            "denys",
            "--cswap-user",
            "denys",
            *extra,
        ]
    )
    captured = capsys.readouterr()
    return code, (textfile / "credential_expiry.prom").read_text(), captured


def test_the_pass_exports_dates_and_no_token(tmp_path, monkeypatch, capsys):
    end = AT + 8 * DAY_S
    code, prom, captured = run_main(
        tmp_path,
        monkeypatch,
        capsys,
        json.dumps(status(end)),
        json.dumps(listing((1, end, False))),
    )
    # The fake commands exit 1 like a signed-out `claude auth status`: the JSON still counts.
    assert code == 0
    assert str(end) in prom
    assert SECRET not in prom + captured.out + captured.err
    assert "accessToken" not in prom + captured.out + captured.err


def test_a_source_that_does_not_answer_fails_the_pass_and_says_unknown(
    tmp_path, monkeypatch, capsys
):
    code, prom, captured = run_main(
        tmp_path, monkeypatch, capsys, "not json at all " + SECRET, ""
    )
    assert code == 1
    assert 'source_up{source="claude-auth-status",home="denys"} 0' in prom
    assert 'source_up{source="cswap-list",home="denys"} 0' in prom
    assert "expiry_timestamp_seconds{" not in prom
    assert SECRET not in prom + captured.out + captured.err


def test_another_user_is_unreachable_without_root_and_reads_unknown(monkeypatch):
    monkeypatch.setattr(os, "geteuid", lambda: 4242)
    assert ce.as_user("root", ["claude"], "setpriv") is None
    assert ce.run_json("root", ["claude"], "setpriv") is None


def test_as_root_each_account_runs_in_a_clean_environment(monkeypatch):
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    argv = ce.as_user("nobody", ["cswap", "list", "--json"], "setpriv")
    assert argv[0] == "setpriv" and "--init-groups" in argv
    assert argv[argv.index("env") + 1] == "-i"
    assert argv[-3:] == ["cswap", "list", "--json"]
    assert not any("TOKEN" in a for a in argv)


def unit_model() -> dict[str, list[str]]:
    """The service file as systemd reads it: key -> every value, in order."""
    model: dict[str, list[str]] = {}
    for line in (
        UNIT.read_text()
        .replace("__ADMIN_USER__", "denys")
        .replace("__ADMIN_HOME__", "/home/denys")
        .splitlines()
    ):
        line = line.strip()
        if not line or line.startswith(("#", "[")):
            continue
        key, _, value = line.partition("=")
        model.setdefault(key, []).append(value)
    return model


def test_the_unit_runs_the_root_owned_copy_for_the_declared_admin_home(
    tmp_path, monkeypatch, capsys
):
    (exec_start,) = unit_model()["ExecStart"]
    argv = shlex.split(exec_start)
    assert argv[:2] == [
        "/usr/bin/python3",
        "/usr/local/lib/lifekit/credential_expiry.py",
    ]
    args = argv[2:]
    args[args.index("--textfile") + 1] = str(tmp_path / "textfile")
    # The installed copy is the repo's declaration.
    args[args.index("--fixed-dates") + 1] = str(FIXED)
    assert args[args.index("--infinitary") + 1] == "denys"
    monkeypatch.setattr(ce, "infinitary_folders", lambda user: {"4a1c096b": "/unread"})
    fake_binaries(
        tmp_path,
        json.dumps(status(AT + 8 * DAY_S)),
        json.dumps(listing((1, AT + 8 * DAY_S, False))),
    )
    monkeypatch.setattr(
        ce,
        "as_user",
        lambda user, cmd, setpriv: [
            str(tmp_path / part) if part in ("claude", "cswap") else part
            for part in (["env", *cmd] if "=" in cmd[0] else cmd)
        ],
    )
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    (tmp_path / "textfile").mkdir()
    assert ce.main(args) == 0
    prom = (tmp_path / "textfile" / "credential_expiry.prom").read_text()
    # Issue 1021: the admin account is the one declared home. lifekit and fmcrew
    # have no `claude` on the host, so declaring them failed every pass.
    assert argv[argv.index("--home") + 1] == "denys" and argv.count("--home") == 1
    assert (
        'lifekit_credential_source_up{source="claude-auth-status",home="denys"} 1'
        in prom
    )
    assert 'home="lifekit"' not in prom and 'home="fmcrew"' not in prom
    assert 'lifekit_credential_source_up{source="cswap-list",home="denys"} 1' in prom
    assert (
        'lifekit_credential_source_up{source="fixed-dates",home="declared"} 1' in prom
    )


def test_the_unit_keeps_the_capabilities_the_root_write_and_the_user_drop_need():
    model = unit_model()
    assert "User" not in model
    (caps,) = model["CapabilityBoundingSet"]
    assert set(caps.split()) == {"CAP_SETUID", "CAP_SETGID", "CAP_DAC_OVERRIDE"}
    assert (
        "/var/lib/node_exporter/textfile" in " ".join(model["ReadWritePaths"]).split()
    )
    assert model["NoNewPrivileges"] == ["yes"] and model["ProtectSystem"] == ["strict"]


ADMIN = "/home/denys"
TEXTFILE_DIR = "/var/lib/node_exporter/textfile"
# Issue 1021: every path `cswap list --json` writes as the admin account, traced
# at cswap 0.27.2 with a Python audit hook (open for write, unlink, mkdir, rename).
# The flag is unlinked on every start, present or not; the log is appended on a
# warning. `claude auth status --json` needs no write (it skips its version locks
# when they are read-only).
CSWAP_LIST_WRITES = (
    f"{ADMIN}/.local/share/.claude-swap.migrating",
    f"{ADMIN}/.local/share/claude-swap/cache/.usage.lock",
    f"{ADMIN}/.local/share/claude-swap/cache/usage.json",
    f"{ADMIN}/.local/share/claude-swap/claude-swap.log",
)


def mounts() -> dict[str, str]:
    """The unit's sandbox as path -> ro, rw or tmpfs (private, never on disk)."""
    model = unit_model()
    out = {"/": "ro" if model["ProtectSystem"] == ["strict"] else "rw"}
    if model.get("ProtectHome") == ["read-only"]:
        out["/home"] = "ro"
    if model.get("PrivateTmp") == ["yes"]:
        out["/tmp"] = "tmpfs"
    for key, kind in (
        ("TemporaryFileSystem", "tmpfs"),
        ("BindReadOnlyPaths", "ro"),
        ("ReadWritePaths", "rw"),
    ):
        for value in model.get(key, []):
            for path in value.split():
                out[path.lstrip("-+").split(":")[0].rstrip("/")] = kind
    return out


def lands_on(path: str) -> str:
    """What a write to path meets: the deepest mount at or above it."""
    table = mounts()
    best = max(
        (m for m in table if m == "/" or path == m or path.startswith(m + "/")),
        key=len,
    )
    return table[best]


def test_every_path_cswap_list_writes_is_writable_in_the_unit():
    for path in CSWAP_LIST_WRITES:
        assert lands_on(path) in ("rw", "tmpfs"), path
    # The flag lands on the private tmpfs, so no part of ~/.local/share outside
    # cswap's own cache and log is granted on disk.
    assert lands_on(CSWAP_LIST_WRITES[0]) == "tmpfs"
    assert lands_on(f"{TEXTFILE_DIR}/credential_expiry.prom") == "rw"


def test_the_unit_grants_on_disk_only_what_the_pass_writes():
    granted = {p for p, kind in mounts().items() if kind == "rw"}
    written = (f"{TEXTFILE_DIR}/credential_expiry.prom", *CSWAP_LIST_WRITES)
    for grant in granted:
        assert any(w == grant or w.startswith(grant + "/") for w in written), grant
    assert granted == {
        TEXTFILE_DIR,
        f"{ADMIN}/.local/share/claude-swap/cache",
        f"{ADMIN}/.local/share/claude-swap/claude-swap.log",
    }


@pytest.mark.parametrize(
    "path",
    [
        f"{ADMIN}/.local/share/claude-swap/credentials/1.json",
        f"{ADMIN}/.local/share/claude-swap/sequence.json",
        f"{ADMIN}/.local/share/claude-swap/bin/cswap",
        f"{ADMIN}/.local/share/claude/versions/1.0.0",
        f"{ADMIN}/.claude/.credentials.json",
        f"{ADMIN}/.claude.json",
        f"{ADMIN}/.local/state/claude/locks/1.0.0.lock",
        "/home/lifekit/.claude/.credentials.json",
    ],
)
def test_logins_and_what_the_commands_run_from_stay_read_only(path):
    # Read-only, not hidden: cswap's venv and Claude Code's versions are bound
    # back over the tmpfs, and no login can be rotated from a pass.
    assert lands_on(path) == "ro"


def test_the_prom_replaces_the_old_one_readable_by_node_exporter_whatever_the_umask(
    tmp_path,
):
    prom = tmp_path / ce.PROM_NAME
    prom.write_text("stale\n")
    prom.chmod(0o600)
    old = os.umask(0o077)
    try:
        ce.write_atomic(
            prom, ce.render_prom(ce.claude_login_samples("denys", status(AT)))
        )
    finally:
        os.umask(old)
    assert stat.S_IMODE(prom.stat().st_mode) == 0o644
    assert "stale" not in prom.read_text()
    assert [p.name for p in tmp_path.iterdir()] == [ce.PROM_NAME]


# ── the rules ─────────────────────────────────────────────────────────────────

EXPIRING = alerts.RULES["credential-expiring"]
UNKNOWN = alerts.RULES["credential-expiry-unknown"]


def test_the_expiring_rule_is_a_seven_day_warning_that_does_not_read_no_data_as_a_fire():
    assert alerts.threshold(EXPIRING) == ("lt", 7)
    assert EXPIRING["labels"]["severity"] == "warning"
    assert EXPIRING["noDataState"] == "OK"
    assert EXPIRING["for"] == "0s"


def test_the_unknown_rule_is_a_warning_that_waits_three_hourly_passes():
    assert alerts.threshold(UNKNOWN) == ("gt", 0)
    assert UNKNOWN["labels"]["severity"] == "warning"
    assert UNKNOWN["for"] == "3h"


def fires(rule: dict, samples, op: str, limit: float) -> bool:
    (expr,) = alerts.queries(rule)
    series_in = [(s, f"{v}x10") for s, v in series(samples)]
    code, output = alerts.promtool_expr_alerts(
        f"({expr}) {op} {limit}", series_in, "5m"
    )
    if code != 0:
        assert "got:" in output, output
    return code != 0


def host_samples(days: float, other_days: float = 30):
    return ce.claude_login_samples(
        "denys", status(AT + days * DAY_S)
    ) + ce.claude_login_samples("lifekit", status(AT + other_days * DAY_S))


@pytest.mark.parametrize(("days", "expect"), [(6, True), (8, False), (-1, True)])
def test_a_login_inside_seven_days_fires_and_one_outside_does_not(days, expect):
    assert fires(EXPIRING, host_samples(days), "<", 7) is expect


def test_a_cswap_slot_inside_seven_days_fires_even_when_the_login_is_fine():
    samples = host_samples(30) + ce.cswap_samples(
        "denys", listing((1, AT + 30 * DAY_S, False), (4, AT + 6 * DAY_S, True))
    )
    assert fires(EXPIRING, samples, "<", 7) is True


@pytest.mark.parametrize(
    ("samples", "expect"),
    [
        (ce.claude_login_samples("denys", status(AT + 30 * DAY_S)), False),
        (ce.claude_login_samples("denys", None), True),
        (ce.claude_login_samples("denys", status(None)), True),
        (ce.cswap_samples("denys", None), True),
        (
            ce.cswap_samples(
                "denys", listing((1, AT + 30 * DAY_S, False), (5, None, False))
            ),
            True,
        ),
        (
            ce.cswap_samples(
                "denys", listing((1, AT + 30 * DAY_S, False), (3, None, True))
            ),
            False,
        ),
    ],
)
def test_a_missing_or_unreadable_source_is_unknown_never_fine(samples, expect):
    assert fires(UNKNOWN, samples, ">", 0) is expect


def test_an_unreadable_source_does_not_fire_the_expiring_rule_so_the_unknown_rule_must():
    samples = ce.claude_login_samples("denys", None)
    assert fires(EXPIRING, samples, "<", 7) is False
    assert fires(UNKNOWN, samples, ">", 0) is True


def test_prometheus_keeps_the_credential_gauge_names_and_drops_other_textfile_names():
    config = yaml.safe_load(
        (REPO / "compose/observability/prometheus/prometheus.yml").read_text()
    )
    (job,) = [j for j in config["scrape_configs"] if j["job_name"] == "node-exporter"]
    (keep,) = [
        r
        for r in job["metric_relabel_configs"]
        if r["source_labels"] == ["exported_job", "exported_instance", "__name__"]
    ]
    for name in (ce.EXPIRY, ce.KNOWN, ce.SOURCE_UP, "lifekit_credential_refresh_ok"):
        assert re.fullmatch(keep["regex"], f";;{name}"), name
    assert not re.fullmatch(keep["regex"], ";;lifekit_credential_expiry_unlisted")


# ── declared-date credentials (issue 1012) ────────────────────────────────────

SETUP_TOKEN = alerts.RULES["setup-token-expiring"]


def declared(days_out: int, **override) -> dict:
    """A declared-dates fixture whose one entry ends `days_out` days after AT."""
    entry = {
        "credential": "setup-token",
        "home": "lifekit-hq/devclaw",
        "expires": (
            datetime.fromtimestamp(AT, UTC) + timedelta(days=days_out)
        ).strftime("%Y-%m-%d"),
        "set": "1969-12-01",
        "source": "a fixture",
    }
    return {"credentials": [{**entry, **override}]}


def test_a_declared_date_is_exported_with_its_labels_and_read_as_known():
    text = ce.render_prom(ce.fixed_samples(declared(29, expires="1970-01-30")))
    assert (
        'lifekit_credential_expiry_timestamp_seconds{credential="setup-token",'
        'home="lifekit-hq/devclaw",slot=""} 2505600'
    ) in text
    assert (
        'lifekit_credential_expiry_known{credential="setup-token",'
        'home="lifekit-hq/devclaw",slot=""} 1'
    ) in text
    assert (
        'lifekit_credential_source_up{source="fixed-dates",home="declared"} 1' in text
    )


@pytest.mark.parametrize(
    "bad",
    [
        None,
        [],
        {},
        {"credentials": []},
        {"credentials": ["x"]},
        declared(29, expires="2027-13-40"),
        declared(29, expires="soon"),
        declared(29, expires=20270823),
        declared(29, set=None),
        declared(29, source=""),
        declared(29, home=""),
        declared(29, credential=None),
    ],
)
def test_an_unreadable_or_incomplete_declaration_is_unknown_never_a_date(bad):
    text = ce.render_prom(ce.fixed_samples(bad))
    assert (
        'lifekit_credential_source_up{source="fixed-dates",home="declared"} 0' in text
    )
    assert "expiry_timestamp_seconds{" not in text
    assert fires(UNKNOWN, ce.fixed_samples(bad), ">", 0) is True


def test_a_missing_or_broken_file_reads_as_no_declaration(tmp_path):
    assert ce.read_fixed(tmp_path / "absent.json") is None
    broken = tmp_path / "broken.json"
    broken.write_text("{" + SECRET)
    assert ce.read_fixed(broken) is None


@pytest.mark.parametrize(("days", "expect"), [(29, True), (31, False)])
def test_the_setup_token_rule_fires_29_days_out_and_not_31(
    tmp_path, monkeypatch, capsys, days, expect
):
    declared_file = tmp_path / "fixed.json"
    declared_file.write_text(json.dumps(declared(days)))
    code, prom, captured = run_main(
        tmp_path,
        monkeypatch,
        capsys,
        json.dumps(status(AT + 60 * DAY_S)),
        json.dumps(listing((1, AT + 60 * DAY_S, False))),
        "--fixed-dates",
        str(declared_file),
    )
    assert code == 0
    # The rule reads the exporter's own output, parsed back into series.
    samples = [
        (m[1], float(m[2]))
        for m in re.finditer(r"^(\w+\{.*\}) (\S+)$", prom, re.MULTILINE)
    ]
    (expr,) = alerts.queries(SETUP_TOKEN)
    code, output = alerts.promtool_expr_alerts(
        f"({expr}) < 30", [(n, f"{v}x10") for n, v in samples], "5m"
    )
    assert (code != 0) is expect, output
    assert SECRET not in prom + captured.out + captured.err


def test_the_setup_token_rule_is_a_thirty_day_warning_that_does_not_read_no_data_as_a_fire():
    assert alerts.threshold(SETUP_TOKEN) == ("lt", 30)
    assert SETUP_TOKEN["labels"]["severity"] == "warning"
    assert SETUP_TOKEN["noDataState"] == "OK"
    assert SETUP_TOKEN["for"] == "0s"


def test_the_seven_day_rule_leaves_the_setup_token_to_its_own_rule():
    samples = ce.fixed_samples(declared(3))
    assert fires(EXPIRING, samples, "<", 7) is False
    assert fires(SETUP_TOKEN, samples, "<", 30) is True
    assert fires(SETUP_TOKEN, host_samples(3), "<", 30) is False


def test_the_shipped_declaration_is_the_agents_setup_token_alone():
    # Intent: CLAUDE_OAUTH_TOKEN's date lives here and devclaw's entry is gone.
    # The date itself is test_alert_rules', held against the inventory row.
    declared_file = json.loads(FIXED.read_text())
    (entry,) = declared_file["credentials"]
    assert entry["credential"] == "setup-token"
    assert entry["home"] == "lifekit-stack/agents"
    assert "CLAUDE_OAUTH_TOKEN" in entry["source"]
    samples = ce.fixed_samples(declared_file)
    assert ce.SOURCE_UP in {n for n, _, _ in samples}
    assert [v for n, _, v in samples if n == ce.SOURCE_UP] == [1]
    assert not re.search(r"sk-ant|oat01|ghp_|github_pat_", FIXED.read_text())


def test_the_installer_puts_the_declaration_where_the_unit_reads_it(tmp_path):
    (exec_start,) = unit_model()["ExecStart"]
    args = shlex.split(exec_start)
    path = args[args.index("--fixed-dates") + 1]
    root, bindir = tmp_path / "root", tmp_path / "bin"
    bindir.mkdir()
    (bindir / "systemctl").write_text("#!/bin/sh\nexit 0\n")
    (bindir / "systemctl").chmod(0o755)
    proc = subprocess.run(
        ["bash", str(REPO / "scripts/host-gauge/install-host-gauges.sh")],
        env={
            **os.environ,
            "PATH": f"{bindir}:{os.environ['PATH']}",
            "INSTALL_ROOT": str(root),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    installed = root / path.lstrip("/")
    assert installed.read_bytes() == FIXED.read_bytes()
    assert installed.stat().st_mode & 0o777 == 0o644
    script = root / args[1].lstrip("/")
    exporter = REPO / "scripts/credential-expiry/credential_expiry.py"
    assert script.read_bytes() == exporter.read_bytes()
