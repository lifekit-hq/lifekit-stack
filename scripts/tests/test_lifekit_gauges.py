"""The one host gauge collector, scripts/host-gauge/lifekit-gauges.sh (issue 839), run
whole against fakes: every section writes its own file, a failing section keeps its
file while the others still write, the hourly quota-share skip, and the units and
installer around it. Each section's own behaviour is in test_host_group_gauge.py,
test_unit_gauge.py, test_release_gauge.py, test_quota_gauge.py,
test_owner_capture_gauges.py and test_leftover_gauge.py."""

from __future__ import annotations

import configparser
import json
import os
import stat
import subprocess
import time
from pathlib import Path

import pytest
from test_app_door_gauge import FAKE_AXI

REPO = Path(__file__).resolve().parents[2]
GAUGE_DIR = REPO / "scripts/host-gauge"
SCRIPT = GAUGE_DIR / "lifekit-gauges.sh"
INSTALLER = GAUGE_DIR / "install-host-gauges.sh"

FILES = {
    "app-door": "lifekit_app_door.prom",
    "host-group": "host_group.prom",
    "leftovers": "host_leftover.prom",
    "tmp": "tmp_usage.prom",
    "unit": "host_unit.prom",
    "installed": "lifekit_installed.prom",
    "quota": "claude_quota.prom",
    "quota-share": "claude_quota_share.prom",
    "release": "weekly_release.prom",
    "unrouted": "lifekit_unrouted.prom",
    "intake-spool": "lifekit_intake_spool.prom",
    "openclaw-audit": "lifekit_openclaw_audit.prom",
}
RETIRED = (
    "host-group-gauge",
    "tmp-usage-gauge",
    "unit-gauge",
    "lifekit-release-gauge",
    "claude-quota-gauge",
    "claude-quota-share-gauge",
)

# Nothing installed: list-unit-files matches nothing, every unit is not-found.
FAKE_SYSTEMCTL = """#!/usr/bin/env bash
case "$1" in
  list-unit-files) exit 1 ;;
  show) echo LoadState=not-found ;;
esac
"""
# No login session at all.
FAKE_LOGINCTL = """#!/usr/bin/env bash
exit 0
"""
# No completed Weekly Release run anywhere: every repo reads 0.
FAKE_GH = """#!/usr/bin/env bash
exit 0
"""
# One gateway, whose spool.mjs count answers as the production gateway's did
# with nothing waiting.
# The OpenClaw CLI answers its two audits from AUDIT_SECURITY and AUDIT_SECRETS.
FAKE_DOCKER = """#!/usr/bin/env bash
case "$1" in
  ps) echo 09e4c10841ca ;;
  exec)
    if [[ " $* " == *" /opt/lifekit-secrets/sops-resolver.py "* ]]; then
      cat > /dev/null
      echo '{"values":{"claude-oauth-token":"fake-setup-token"}}'
    else
      case "$*" in
        *"security audit"*) cat "$AUDIT_SECURITY" ;;
        *"secrets audit"*) cat "$AUDIT_SECRETS" ;;
        *) echo '{"schema":"intake-spool-count.v1","pending":0,"oldest_epoch":null}' ;;
      esac
    fi ;;
esac
"""
# The live gateway's reports of 2026-12-22 once the platform patch's suppressions
# applied: nothing critical is active, six findings sit under suppressedFindings.
SECURITY_CLEAN = {
    "summary": {"critical": 0, "warn": 2, "info": 3},
    "findings": [
        {"checkId": "tools.exec.agent_skill_mcp_boundary_drift", "severity": "warn"}
    ],
    "suppressedFindings": [
        {"checkId": "gateway.trusted_proxy_auth", "severity": "critical"},
        {"checkId": "plugins.code_safety", "severity": "critical"},
        {
            "checkId": "tools.exec.fs_tools_disabled_but_exec_enabled",
            "severity": "warn",
        },
    ],
}
SECRETS_ACCEPTED = {
    "status": "findings",
    "findings": [
        {
            "code": "PLAINTEXT_FOUND",
            "file": "/home/node/.openclaw/state/openclaw.sqlite",
            "jsonPath": "profiles.anthropic:setup-token.token",
        }
    ],
}
# quota-axi reads its answer from QUOTA_JSON; QUOTA_FAIL makes it fail. It
# marks its call in CALLS, beside the door reads of test_app_door_gauge's stand-in.
FAKE_QUOTA_AXI = """#!/usr/bin/env bash
echo quota-axi >> "$CALLS"
[[ -n "${QUOTA_FAIL:-}" ]] && { echo "quota-axi: no credentials" >&2; exit 1; }
cat "$QUOTA_JSON"
"""
# quota_share.py: counts its calls in SHARE_CALLS.
FAKE_SHARE = """import json, os, sys
with open(os.environ["SHARE_CALLS"], "a") as f:
    f.write("call\\n")
print(json.dumps({"consumers": [{"name": "crew", "imputedUsedPct": 12.5}]}))
"""
QUOTA = {
    "providers": [
        {
            "provider": "claude",
            "windows": [
                {
                    "id": "seven_day",
                    "percentRemaining": 40,
                    "pace": {"burnMultiple": 1.1, "reservePercentPoints": -3},
                    "resetsAt": "2026-12-14T00:00:00+00:00",
                }
            ],
        }
    ]
}


@pytest.fixture
def box(tmp_path):
    bindir, out, home = tmp_path / "bin", tmp_path / "out", tmp_path / "home"
    for d in (bindir, out, home, tmp_path / "cgroup", tmp_path / "installed"):
        d.mkdir()
    for name, body in (
        ("systemctl", FAKE_SYSTEMCTL),
        ("loginctl", FAKE_LOGINCTL),
        ("gh", FAKE_GH),
        ("docker", FAKE_DOCKER),
        ("quota-axi", FAKE_QUOTA_AXI),
        ("infinitary-axi", FAKE_AXI),
    ):
        (bindir / name).write_text(body)
        (bindir / name).chmod(0o755)
    (tmp_path / "quota_share.py").write_text(FAKE_SHARE)
    (tmp_path / "quota.json").write_text(json.dumps(QUOTA))
    (tmp_path / "vmstat").write_text("pswpin 7\n")
    (tmp_path / "axi-mode").write_text("on")
    (tmp_path / "security.json").write_text(json.dumps(SECURITY_CLEAN))
    (tmp_path / "secrets.json").write_text(json.dumps(SECRETS_ACCEPTED))

    stack = tmp_path / "stack"
    (stack / "scripts/release-gauge").mkdir(parents=True)
    (stack / "scripts/release-gauge/components.txt").write_text("a scripts/a\n")
    git = ["git", "-C", str(stack), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "init", "-q", "-b", "main"], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "manifest"], check=True)
    subprocess.run([*git, "update-ref", "refs/remotes/origin/main", "HEAD"], check=True)

    env = {
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "HOME": str(home),
        "SYSTEMCTL": str(bindir / "systemctl"),
        "LOGINCTL": str(bindir / "loginctl"),
        "CGROUP_ROOT": str(tmp_path / "cgroup"),
        "VMSTAT_FILE": str(tmp_path / "vmstat"),
        "RELEASE_STACK_REPO": str(stack),
        "LIFEKIT_INSTALLED_DIR": str(tmp_path / "installed"),
        "RELEASE_REPOS": "lifekit-hq/a lifekit-hq/b",
        "QUOTA_JSON": str(tmp_path / "quota.json"),
        "QUOTA_SHARE": str(tmp_path / "quota_share.py"),
        "SHARE_CALLS": str(tmp_path / "share_calls"),
        "UNROUTED_STATE": str(tmp_path / "unrouted"),
        "AUDIT_SECURITY": str(tmp_path / "security.json"),
        "AUDIT_SECRETS": str(tmp_path / "secrets.json"),
        "OPENCLAW_AUDIT_GAUGE": str(REPO / "scripts/openclaw-audit-gauge.py"),
        "INFINITARY_AXI": str(bindir / "infinitary-axi"),
        "AXI_MODE": str(tmp_path / "axi-mode"),
        "CALLS": str(tmp_path / "calls"),
    }

    def run(*args, expect=0, **extra):
        proc = subprocess.run(
            ["bash", str(SCRIPT), *args, str(out)],
            env={**env, **extra},
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == expect, proc.stderr
        return proc

    def share_calls():
        calls = tmp_path / "share_calls"
        return len(calls.read_text().splitlines()) if calls.exists() else 0

    run.calls = tmp_path / "calls"
    return run, out, share_calls


def series(path: Path) -> list[str]:
    return [ln for ln in path.read_text().splitlines() if ln and not ln.startswith("#")]


def test_a_full_run_writes_every_kept_file_and_nothing_else(box):
    run, out, _ = box
    run()
    assert sorted(p.name for p in out.iterdir()) == sorted(FILES.values())
    for name in FILES.values():
        assert stat.S_IMODE((out / name).stat().st_mode) == 0o644, name
    assert 'host_group_memory_bytes{group="operator"} 0' in series(
        out / "host_group.prom"
    )
    assert "host_vmstat_pswpin_pages_total 7" in series(out / "host_group.prom")
    # No cron.service on the fixture box and no login: one place, nothing left.
    assert series(out / "host_leftover.prom") == [
        'host_leftover_processes{place="closed-login"} 0'
    ]
    assert [ln.split()[0] for ln in series(out / "tmp_usage.prom")] == [
        "tmp_filesystem_size_bytes",
        "tmp_filesystem_avail_bytes",
    ]
    assert [ln.split()[0] for ln in series(out / "lifekit_app_door.prom")] == [
        "lifekit_app_door_answer_seconds"
    ]
    assert series(out / "host_unit.prom") == []
    assert series(out / "lifekit_installed.prom") == [
        'lifekit_component_behind{component="a"} -1'
    ]
    assert 'claude_quota_percent_remaining{window="seven_day"} 40' in series(
        out / "claude_quota.prom"
    )
    assert series(out / "claude_quota_share.prom") == [
        'claude_quota_share_percent{consumer="crew"} 12.5'
    ]
    assert series(out / "weekly_release.prom") == [
        'weekly_release_blocked{repo="lifekit-hq/a",pr_url="",run_url=""} 0',
        'weekly_release_blocked{repo="lifekit-hq/b",pr_url="",run_url=""} 0',
    ]
    # No unrouted check installed and nothing in the spool: both files, no series.
    assert series(out / "lifekit_unrouted.prom") == []
    assert series(out / "lifekit_intake_spool.prom") == []
    assert [
        ln for ln in series(out / "lifekit_openclaw_audit.prom") if "last_run" not in ln
    ] == [
        "lifekit_openclaw_audit_critical_count 0",
        "lifekit_openclaw_audit_suppressed_critical_count 2",
        "lifekit_openclaw_audit_secrets_unaccepted_count 0",
        "lifekit_openclaw_audit_secrets_accepted_count 1",
    ]


def test_the_dropped_series_are_not_written(box):
    # Issue 839: unread series go; behind_since_seconds stays (installed-behind.sh
    # reads it).
    run, out, _ = box
    run()
    text = "".join((out / name).read_text() for name in FILES.values())
    assert "host_group_memory_swap_bytes" not in text
    assert "# TYPE lifekit_component_behind_since_seconds gauge" in text


def test_a_failing_section_keeps_its_file_and_the_others_still_write(box):
    run, out, _ = box
    run()
    before = (out / "claude_quota.prom").read_text()
    old = 1_700_000_000
    for name in FILES.values():
        os.utime(out / name, (old, old))
    proc = run(expect=1, QUOTA_FAIL="1", GAUGES_SHARE_EVERY_SECONDS="0")
    assert "no credentials" in proc.stderr
    assert "lifekit-gauges: section failed: quota (exit 1)" in proc.stderr
    # quota-share reads the same quota-axi reading, so it fails with it (SCR-225).
    assert "lifekit-gauges: section failed: quota-share (exit 1)" in proc.stderr
    assert "section failed: unit" not in proc.stderr
    assert (out / "claude_quota.prom").read_text() == before
    assert (out / "claude_quota.prom").stat().st_mtime == old
    for section, name in FILES.items():
        if section not in ("quota", "quota-share"):
            assert (out / name).stat().st_mtime > old, name
    assert sorted(p.name for p in out.iterdir()) == sorted(
        FILES.values()
    )  # no temp left


def test_every_failing_section_is_named(box):
    run, out, _ = box
    proc = run(
        "--only",
        "installed,quota,tmp",
        expect=1,
        QUOTA_FAIL="1",
        RELEASE_STACK_REPO=str(out / "missing"),
    )
    failed = [ln for ln in proc.stderr.splitlines() if "section failed" in ln]
    assert failed == [
        "lifekit-gauges: section failed: installed (exit 1)",
        "lifekit-gauges: section failed: quota (exit 1)",
    ]
    assert sorted(p.name for p in out.iterdir()) == ["tmp_usage.prom"]


def test_the_door_is_read_before_the_hourly_quota_read(box):
    # The quota read can take two minutes; ahead of the door read it would stretch
    # the gap between door reads past the five minutes app-door-unanswered's
    # "for" allows (test_alert_rules.py).
    run, _, _ = box
    run()
    assert run.calls.read_text().splitlines() == [
        "receipts --after 2147483647 --json",
        "quota-axi",
    ]


def test_quota_share_runs_hourly_on_a_full_run_but_always_with_only(box):
    run, out, share_calls = box
    run()
    assert share_calls() == 1
    run()  # the share file is minutes old: skipped
    assert share_calls() == 1
    run(GAUGES_SHARE_EVERY_SECONDS="0")
    assert share_calls() == 2
    run("--only", "quota-share")  # by hand: no skip
    assert share_calls() == 3
    run("--only", "unit,tmp")  # not named: not run
    assert share_calls() == 3


def test_the_quota_is_read_hourly_on_a_full_run_and_shared_with_the_share(box):
    # Issue SCR-225: one inference read an hour, shared by both quota sections. A
    # fresh quota file skips the read; the share still runs when its own file is due.
    run, out, share_calls = box
    run()
    fresh = time.time() - 600
    os.utime(out / "claude_quota.prom", (fresh, fresh))
    run()
    assert (out / "claude_quota.prom").stat().st_mtime == pytest.approx(fresh, abs=1)
    stale = time.time() - 4000
    os.utime(out / "claude_quota.prom", (stale, stale))
    run()
    assert (out / "claude_quota.prom").stat().st_mtime > stale + 3000
    assert share_calls() == 1


def test_a_failed_share_run_retries_on_the_next_pass(box):
    run, out, share_calls = box
    run(expect=1, QUOTA_SHARE=str(out / "missing.py"))
    assert not (out / "claude_quota_share.prom").exists()
    run()  # no file yet: due again
    assert share_calls() == 1


def test_the_daily_disk_section_runs_only_when_named_and_keeps_its_file_on_failure(
    box, tmp_path
):
    # Intent (the budget-alerts task): the disk-by-owner gauge reads the whole disk,
    # so it has its own daily timer and a full 5-minute run never starts it.
    run, out, _ = box
    stub = tmp_path / "disk-stub.py"
    stub.write_text("print('disk_owner_bytes{owner=\"tmp\"} 7')\n")
    run(DISK_OWNER_GAUGE=str(stub))
    assert not (out / "disk_owner.prom").exists()
    run("--only", "disk-owner", DISK_OWNER_GAUGE=str(stub))
    assert series(out / "disk_owner.prom") == ['disk_owner_bytes{owner="tmp"} 7']
    stub.write_text("raise SystemExit(1)\n")
    proc = run("--only", "disk-owner", expect=1, DISK_OWNER_GAUGE=str(stub))
    assert "section failed: disk-owner" in proc.stderr
    assert series(out / "disk_owner.prom") == ['disk_owner_bytes{owner="tmp"} 7']


def test_only_runs_just_the_sections_named(box):
    run, out, _ = box
    run("--only", "tmp,host-group")
    assert sorted(p.name for p in out.iterdir()) == [
        "host_group.prom",
        "tmp_usage.prom",
    ]


@pytest.mark.parametrize("only", ["swap", "tmp,quota-gauge", ""])
def test_an_unknown_section_writes_nothing_and_exits_2(box, only):
    run, out, _ = box
    proc = run("--only", only, expect=2)
    assert "lifekit-gauges:" in proc.stderr
    assert list(out.iterdir()) == []


FAKE_SYSTEMCTL_LOGGED = """#!/usr/bin/env bash
echo "$*" >> "$SYSTEMCTL_LOG"
"""


def _unit(path: Path):
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.optionxform = str
    parser.read_string(path.read_text())
    return parser


def test_the_installer_installs_the_collector_and_retires_the_six_old_gauges(tmp_path):
    root, bindir, log = tmp_path / "root", tmp_path / "bin", tmp_path / "systemctl.log"
    units, bins = root / "etc/systemd/system", root / "usr/local/bin"
    units.mkdir(parents=True)
    bins.mkdir(parents=True)
    bindir.mkdir()
    (bindir / "systemctl").write_text(FAKE_SYSTEMCTL_LOGGED)
    (bindir / "systemctl").chmod(0o755)

    def leftovers(name):
        return (units / f"{name}.timer", units / f"{name}.service", bins / f"{name}.sh")

    for name in RETIRED:
        for leftover in leftovers(name):
            leftover.write_text("old\n")
    env = {
        **os.environ,
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "INSTALL_ROOT": str(root),
        "ADMIN_USER": "alice",
        "SYSTEMCTL_LOG": str(log),
    }

    for _ in range(2):
        log.write_text("")
        proc = subprocess.run(
            ["bash", str(INSTALLER)],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        calls = [ln.split() for ln in log.read_text().splitlines()]

        for name in RETIRED:
            assert ["disable", "--now", f"{name}.timer"] in calls, name
            for leftover in leftovers(name):
                assert not leftover.exists(), leftover

        service = _unit(units / "lifekit-gauges.service")["Service"]
        assert service["User"] == "alice"
        # Sandboxed: writes only the textfile directory and quota-axi's cache.
        assert service["ProtectSystem"] == "strict"
        assert service["PrivateTmp"] == "yes"
        assert service["NoNewPrivileges"] == "yes"
        assert service["ReadWritePaths"].split() == [
            "/var/lib/node_exporter/textfile",
            "/home/alice/.cache/quota-axi",
        ]
        # The granted directory exists, so the unit's namespace setup can bind it.
        assert (root / "home/alice/.cache/quota-axi").is_dir()
        assert service["ExecStart"].split() == [
            "/usr/local/bin/lifekit-gauges.sh",
            "/var/lib/node_exporter/textfile",
        ]
        assert _unit(units / "lifekit-gauges.timer").has_section("Timer")
        assert not [
            u.name
            for u in units.glob("*.service")
            if "__ADMIN_USER__" in u.read_text() or "__ADMIN_HOME__" in u.read_text()
        ]

        collector = bins / "lifekit-gauges.sh"
        assert collector.stat().st_mode & stat.S_IXUSR
        assert collector.read_bytes() == SCRIPT.read_bytes()

        # The daily disk gauge: root, read-only everywhere but the textfile
        # directory, idle I/O priority, and a root-owned copy of what it runs.
        disk = _unit(units / "lifekit-disk-owner.service")["Service"]
        assert disk["User"] == "root"
        assert disk["IOSchedulingClass"] == "idle"
        assert disk["ProtectSystem"] == "strict"
        assert disk["ReadWritePaths"] == "/var/lib/node_exporter/textfile"
        assert disk["ExecStart"].split() == [
            "/usr/local/bin/lifekit-gauges.sh",
            "--only",
            "disk-owner",
            "/var/lib/node_exporter/textfile",
        ]
        assert (
            _unit(units / "lifekit-disk-owner.timer")["Timer"]["Persistent"] == "true"
        )
        lib = root / "usr/local/lib/lifekit"
        for name in (
            "disk-by-owner.py",
            "deployed_projects.py",
            "deployed-projects.json",
        ):
            assert (lib / name).is_file(), name

        enable = next(c for c in calls if c[:2] == ["enable", "--now"])
        assert "lifekit-gauges.timer" in enable[2:]
        assert "lifekit-disk-owner.timer" in enable[2:]
        assert not any(f"{name}.timer" in enable for name in RETIRED)
