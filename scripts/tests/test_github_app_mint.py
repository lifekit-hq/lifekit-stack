"""The box-side GitHub App minting step (issue 934): scripts/github-app/.

Intent: "a minting step writes a downscoped token file per consumer, refreshed
hourly" and "no new personal GitHub token is added anywhere". GitHub is a local
fake HTTP server; the RSA key is a real throwaway one and the JWT is checked
with openssl against its public half, so a wrong signature or claim fails here.
"""

from __future__ import annotations

import base64
import http.server
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from fakeserver import serve, stop

REPO = Path(__file__).resolve().parents[2]
DIR = REPO / "scripts/github-app"
MINT = DIR / "mint.py"
INSTALL = DIR / "install-github-app-mint.sh"

TWO_CONSUMERS = {
    "consumers": [
        {
            "name": "gateway",
            "repositories": ["lifekit-stack"],
            "permissions": {"contents": "read", "issues": "read"},
            "mode": "0440",
        },
        {
            "name": "reporter",
            "repositories": ["lifekit-stack", "memory"],
            "permissions": {"issues": "write"},
            "mode": "0400",
        },
    ]
}


@pytest.fixture(scope="module")
def keypair(tmp_path_factory):
    d = tmp_path_factory.mktemp("keys")
    key, pub = d / "app-key.pem", d / "app-pub.pem"
    subprocess.run(
        [
            "openssl",
            "genpkey",
            "-algorithm",
            "RSA",
            "-pkeyopt",
            "rsa_keygen_bits:2048",
            "-out",
            key,
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["openssl", "pkey", "-in", key, "-pubout", "-out", pub],
        check=True,
        capture_output=True,
    )
    return key, pub


class FakeGitHub:
    def __init__(self):
        self.requests = []  # (path, headers, body)
        self.refuse = set()  # repository tuples answered with 422
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append((self.path, dict(self.headers), body))
                if tuple(body["repositories"]) in outer.refuse:
                    self.send_response(422)
                    self.end_headers()
                    self.wfile.write(b'{"message": "Validation Failed"}')
                    return
                token = f"ghs_fake{len(outer.requests)}"
                self.send_response(201)
                self.end_headers()
                self.wfile.write(json.dumps({"token": token}).encode())

            def log_message(self, *args):
                pass

        self.server = serve(http.server.HTTPServer(("127.0.0.1", 0), Handler))
        self.url = f"http://127.0.0.1:{self.server.server_port}"


@pytest.fixture
def github():
    fake = FakeGitHub()
    yield fake
    stop(fake.server)


def state_dir(tmp_path, keypair, consumers=TWO_CONSUMERS):
    state = tmp_path / "state"
    state.mkdir()
    (state / "app.env").write_text(
        "GITHUB_APP_ID=4242\nGITHUB_APP_INSTALLATION_ID=777\n"
    )
    (state / "app-key.pem").write_bytes(keypair[0].read_bytes())
    cfg = tmp_path / "consumers.json"
    cfg.write_text(json.dumps(consumers))
    return state, cfg


def mint(state, cfg, github, env=None):
    return subprocess.run(
        [
            sys.executable,
            "-I",
            str(MINT),
            "--state",
            state,
            "--consumers",
            cfg,
            "--api-url",
            github.url,
        ],
        capture_output=True,
        text=True,
        env={**os.environ, **(env or {})},
        check=False,
    )


def b64url_decode(part):
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def test_each_consumer_gets_its_own_downscoped_token_file(tmp_path, keypair, github):
    state, cfg = state_dir(tmp_path, keypair)
    result = mint(state, cfg, github)
    assert result.returncode == 0, result.stderr

    paths = [p for p, _, _ in github.requests]
    assert paths == ["/app/installations/777/access_tokens"] * 2
    assert [b for _, _, b in github.requests] == [
        {
            "repositories": ["lifekit-stack"],
            "permissions": {"contents": "read", "issues": "read"},
        },
        {
            "repositories": ["lifekit-stack", "memory"],
            "permissions": {"issues": "write"},
        },
    ]
    gw = state / "tokens/gateway.token"
    rp = state / "tokens/reporter.token"
    assert gw.read_text() == "ghs_fake1\n"
    assert rp.read_text() == "ghs_fake2\n"
    assert stat.S_IMODE(gw.stat().st_mode) == 0o440
    assert stat.S_IMODE(rp.stat().st_mode) == 0o400
    assert "ghs_fake" not in result.stdout + result.stderr


def test_the_app_jwt_is_signed_by_the_key_and_short_lived(tmp_path, keypair, github):
    state, cfg = state_dir(tmp_path, keypair)
    assert mint(state, cfg, github).returncode == 0
    auth = github.requests[0][1]["Authorization"]
    assert auth.startswith("Bearer ")
    header, claims, sig = auth.removeprefix("Bearer ").split(".")
    assert json.loads(b64url_decode(header)) == {"alg": "RS256", "typ": "JWT"}
    c = json.loads(b64url_decode(claims))
    assert c["iss"] == "4242"
    # GitHub refuses an App JWT valid for more than 10 minutes.
    assert 0 < c["exp"] - c["iat"] <= 600
    sigfile = tmp_path / "sig.bin"
    sigfile.write_bytes(b64url_decode(sig))
    verified = subprocess.run(
        ["openssl", "dgst", "-sha256", "-verify", keypair[1], "-signature", sigfile],
        input=f"{header}.{claims}".encode(),
        capture_output=True,
        check=False,
    )
    assert verified.returncode == 0, verified.stderr


def test_the_only_credential_sent_is_the_app_jwt_never_a_personal_token(
    tmp_path, keypair, github
):
    state, cfg = state_dir(tmp_path, keypair)
    env = {
        "GITHUB_TOKEN": "ghp_personal",
        "GH_TOKEN": "ghp_personal",
        "HOME": str(tmp_path),
    }
    (tmp_path / ".config/gh").mkdir(parents=True)
    (tmp_path / ".config/gh/hosts.yml").write_text(
        "github.com:\n  oauth_token: ghp_personal\n"
    )
    assert mint(state, cfg, github, env).returncode == 0
    for _, headers, _ in github.requests:
        assert "ghp_personal" not in json.dumps(headers)
        assert headers["Authorization"].count(".") == 2  # a JWT, not a ghp_ token


def test_a_refused_consumer_keeps_its_old_file_and_the_other_still_refreshes(
    tmp_path, keypair, github
):
    state, cfg = state_dir(tmp_path, keypair)
    (state / "tokens").mkdir()
    (state / "tokens/gateway.token").write_text("ghs_previous\n")
    github.refuse.add(("lifekit-stack",))
    result = mint(state, cfg, github)
    assert result.returncode == 1
    assert (state / "tokens/gateway.token").read_text() == "ghs_previous\n"
    assert (state / "tokens/reporter.token").read_text().startswith("ghs_fake")
    assert "gateway: GitHub answered 422" in result.stderr


def test_a_missing_key_exits_78_and_writes_nothing(tmp_path, keypair, github):
    state, cfg = state_dir(tmp_path, keypair)
    (state / "app-key.pem").unlink()
    result = mint(state, cfg, github)
    assert result.returncode == 78
    assert github.requests == []
    assert not (state / "tokens").exists()


@pytest.mark.parametrize(
    "consumer",
    [
        {
            "name": "Bad Name",
            "repositories": ["r"],
            "permissions": {"contents": "read"},
        },
        {"name": "ok", "repositories": [], "permissions": {"contents": "read"}},
        {"name": "ok", "repositories": ["r"], "permissions": {"contents": "admin"}},
    ],
)
def test_a_malformed_consumer_is_refused_before_any_request(
    tmp_path, keypair, github, consumer
):
    state, cfg = state_dir(tmp_path, keypair, {"consumers": [consumer]})
    assert mint(state, cfg, github).returncode == 78
    assert github.requests == []


def test_the_shipped_consumers_file_is_valid_and_read_only():
    spec = importlib.util.spec_from_file_location("github_app_mint", MINT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    consumers = module.load_consumers(DIR / "consumers.json")
    assert consumers, "ship at least the gateway consumer"
    for c in consumers:
        assert set(c["permissions"].values()) == {"read"}, c["name"]


# --- installer and units ---------------------------------------------------------


def install(tmp_path, keypair, **env):
    root = tmp_path / "root"
    stub = tmp_path / "systemctl"
    stub.write_text(f'#!/bin/sh\necho "$@" >> {tmp_path}/systemctl.log\n')
    stub.chmod(0o755)
    full = {
        **os.environ,
        "INSTALL_ROOT": str(root),
        "SYSTEMCTL": str(stub),
        "GITHUB_APP_ID": "4242",
        "GITHUB_APP_INSTALLATION_ID": "777",
        "GITHUB_APP_KEY_FILE": str(keypair[0]),
    }
    full.update(env)
    full = {k: v for k, v in full.items() if v is not None}
    result = subprocess.run(
        ["bash", str(INSTALL)], env=full, capture_output=True, text=True, check=False
    )
    return result, root


def test_the_installer_places_key_ids_units_and_a_timer_faster_than_the_token_life(
    tmp_path, keypair
):
    result, root = install(tmp_path, keypair)
    assert result.returncode == 0, result.stderr
    secrets = root / "srv/lifekit-secrets/github-app"
    assert stat.S_IMODE((secrets / "app-key.pem").stat().st_mode) == 0o600
    assert stat.S_IMODE((secrets / "app.env").stat().st_mode) == 0o600
    # A consumer's group must be able to reach tokens/ by path.
    assert stat.S_IMODE(secrets.stat().st_mode) == 0o711
    assert stat.S_IMODE((secrets / "tokens").stat().st_mode) == 0o755
    assert (
        secrets / "app.env"
    ).read_text() == "GITHUB_APP_ID=4242\nGITHUB_APP_INSTALLATION_ID=777\n"
    assert (root / "usr/local/libexec/lifekit-github-app/mint.py").exists()
    timer = (root / "etc/systemd/system/lifekit-github-app-mint.timer").read_text()
    minutes = int(re.search(r"OnUnitActiveSec=(\d+)min", timer).group(1))
    # Three ticks inside the 60-minute token life: one failed run leaves a valid token.
    assert minutes <= 20
    log = (tmp_path / "systemctl.log").read_text()
    assert "enable --now lifekit-github-app-mint.timer" in log
    assert "start lifekit-github-app-mint.service" in log


def test_the_installer_refuses_a_bad_key_and_installs_nothing(tmp_path, keypair):
    bad = tmp_path / "not-a-key.pem"
    bad.write_text("not a key\n")
    result, root = install(tmp_path, keypair, GITHUB_APP_KEY_FILE=str(bad))
    assert result.returncode == 1
    assert not (root / "srv").exists()
    assert not (tmp_path / "systemctl.log").exists()


def test_the_installer_refuses_a_non_numeric_app_id(tmp_path, keypair):
    result, root = install(tmp_path, keypair, GITHUB_APP_ID="abc")
    assert result.returncode == 1
    assert not root.exists()


def test_the_render_keeps_the_app_key_out_of_every_env_file(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    sops = bindir / "sops"
    sops.write_text(
        "#!/bin/sh\nprintf '%s\\n' OPENCLAW_TZ=Etc/UTC PARKED_X=no GITHUB_APP_PRIVATE_KEY=LS0tLS1CRUdJTg==\n"
    )
    sops.chmod(0o755)
    agekey = tmp_path / "age.txt"
    agekey.write_text("unused\n")
    out = tmp_path / "secrets"
    result = subprocess.run(
        ["bash", str(REPO / "scripts/secrets/render-stack-env.sh")],
        env={
            **os.environ,
            "PATH": f"{bindir}:{os.environ['PATH']}",
            "LIFEKIT_SECRETS_DIR": str(out),
            "SOPS_AGE_KEY_FILE": str(agekey),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    rendered = [f.read_text() for f in (out / "env").iterdir()]
    assert "OPENCLAW_TZ=Etc/UTC\n" in rendered
    assert not [
        body
        for body in rendered
        if "GITHUB_APP_PRIVATE_KEY" in body or "PARKED_" in body
    ]


def test_the_installer_takes_the_key_from_the_master_file_with_the_operators_sops(
    tmp_path, keypair
):
    # sops is reachable only in the invoking user's ~/.local/bin, as under sudo.
    home = tmp_path / "operator"
    bindir = home / ".local/bin"
    bindir.mkdir(parents=True)
    encoded = base64.b64encode(keypair[0].read_bytes()).decode()
    sops = bindir / "sops"
    sops.write_text(
        f"#!/bin/sh\nprintf '%s\\n' OTHER=x GITHUB_APP_PRIVATE_KEY={encoded}\n"
    )
    sops.chmod(0o755)
    path = tmp_path / "path"
    path.mkdir()
    getent = path / "getent"
    getent.write_text(f"#!/bin/sh\necho 'operator:x:1000:1000::{home}:/bin/sh'\n")
    getent.chmod(0o755)
    agekey = home / ".config/sops/age/keys.txt"
    agekey.parent.mkdir(parents=True)
    agekey.write_text("unused\n")
    result, root = install(
        tmp_path,
        keypair,
        GITHUB_APP_KEY_FILE=None,
        SOPS=None,
        SOPS_AGE_KEY_FILE=None,
        SUDO_USER="operator",
        PATH=f"{path}:/usr/bin:/bin",
    )
    assert result.returncode == 0, result.stderr
    installed = root / "srv/lifekit-secrets/github-app/app-key.pem"
    assert installed.read_bytes() == keypair[0].read_bytes()
