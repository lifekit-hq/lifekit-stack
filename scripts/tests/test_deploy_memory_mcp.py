"""scripts/deploy.sh's memory-mcp step (MEMO-26): the chat apps' connector is declared
but not touched until its token is in the env file and its relay key is installed,
and a missing token or key never turns the deploy red.
"""

# ruff: noqa: F401, F811 - the shared fixtures are imported, then named as arguments
import json

from test_deploy_openclaw import env, full_deploy

PREFIX = "compose -p memory-mcp --env-file {env} -f {fake}/compose/memory-mcp/docker-compose.yml "
ENV_WITH_TOKEN = "LIFEKIT_TELEGRAM_CHAT=123\nMEMORY_MCP_TOKEN=t\n"


def calls(env, trace, fake):
    prefix = PREFIX.format(env=env["ENV_FILE"], fake=fake)
    return [line[len(prefix) :] for line in trace if line.startswith(prefix)]


def targets(tmp_path):
    return tmp_path / "repo/compose/observability/prometheus/memory-mcp-targets.json"


def stale_targets(tmp_path):
    targets(tmp_path).parent.mkdir(parents=True)
    targets(tmp_path).write_text("[]")


def test_memory_mcp_is_declared_but_not_touched_until_its_token_is_rendered(
    env,
    tmp_path,
):
    stale_targets(tmp_path)
    r, trace, fake = full_deploy(env, tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert calls(env, trace, fake) == ["config --format json"]
    assert "memory-mcp: MEMORY_MCP_TOKEN is not in" in r.stderr
    assert not targets(tmp_path).exists()


def test_memory_mcp_waits_for_its_relay_key_without_turning_the_deploy_red(
    env,
    tmp_path,
):
    stale_targets(tmp_path)
    r, trace, fake = full_deploy(
        {**env, "MCP_RELAY_RC": "1"}, tmp_path, env_text=ENV_WITH_TOKEN
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert calls(env, trace, fake) == ["config --format json"]
    assert "memory-mcp: its relay key is not installed" in r.stderr
    assert not targets(tmp_path).exists()


def test_memory_mcp_comes_up_and_is_scraped_once_token_and_relay_key_are_in(
    env,
    tmp_path,
):
    targets(tmp_path).parent.mkdir(parents=True)
    r, trace, fake = full_deploy(env, tmp_path, env_text=ENV_WITH_TOKEN)
    assert r.returncode == 0, r.stdout + r.stderr
    assert calls(env, trace, fake) == [
        "config --format json",
        "up -d --build --wait --wait-timeout 120",
    ]
    assert json.loads(targets(tmp_path).read_text()) == [
        {"targets": ["memory-mcp:8098"]}
    ]
