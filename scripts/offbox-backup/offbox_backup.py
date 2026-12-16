#!/usr/bin/env python3
"""Nightly encrypted off-box backup to Cloudflare R2, and its monthly restore check.

Eight stores have no copy off this disk (docs/runbook.md "Off-box backup (R2)"):
the identity provider's nightly dumps, the backstage, basket and wger databases, the
nutrition-claw and life-state directories under the runtime-state dir, the
OpenClaw auth-profile secret key, and the OpenClaw runtime state. One run streams each
one through `age` to the captain's key (plus the on-box restore-check key when
it is configured) and `rclone rcat`s the ciphertext to R2 as one set:

  lifekit/daily/<UTC stamp>/    (Sunday's run goes to lifekit/weekly/)
    identity.sql.gz.age          newest dump the identity-backup timer wrote
    backstage.dump.age           pg_dump -Fc of compose project backstage's db
    basket.dump.age              pg_dump -Fc of compose project basket's db
    wger.dump.age                pg_dump -Fc of compose project wger's db
    nutrition-claw.tar.zst.age   the nutrition store's directory
    life-state.tar.zst.age       the life-state store's directory
    openclaw-secret-key.tar.age  tar of the secret-key directory
    openclaw-sqlite.tar.zst.age  consistent copies of the state's *.sqlite
    openclaw-state.tar.zst.age   the state dir minus caches, logs, archives
    MANIFEST.json                written last: a set without one is incomplete

Plaintext never lands on disk except the SQLite copies, taken with SQLite's
backup API, and what verify extracts to check it, both in a 0700 scratch
directory under the unit's private /tmp and removed before the run ends. The
secret key goes tar -> age through a pipe. No value read from the env file is
ever printed.

  backup    one set, then retention: newest 7 daily and 4 weekly complete
            sets are kept, older and incomplete ones are deleted. Any failed
            store deletes the set being written and exits 1, which fails the
            oneshot; the unit gauge alerts on it.
  verify    fetch the newest complete set, check every object against the
            manifest's sha256, decrypt it with the on-box key, and prove it
            restores: pg_restore --list on the backstage, basket and wger dumps, the
            dump-complete footer on the identity dump, the nutrition-claw and
            life-state files extracted and counted, a tar listing of the
            state that holds openclaw.json and agent workspace files, PRAGMA quick_check on every SQLite copy, and the secret key
            compared with the live one by hash only. The verdict goes to the owner through
            notify-relay (`good` or `act`); exit 1 only when it cannot be sent.
  estimate  produce every store without encrypting or uploading and print the
            compressed sizes and the retention's expected storage and cost.
  archive <label> <path>...
            put dead host data off-box before it is deleted: tar + zstd the
            paths, encrypt to the same recipients, upload to
            lifekit/retired/<UTC stamp>-<label>/ with a MANIFEST.json (sha256,
            file count, listing digest), then fetch it back, decrypt it with
            the on-box key and list the tar. Exit 0 only when that listing
            matches the files on disk; otherwise the set is deleted and the
            exit is 1. Retention never touches retired/.

Until the R2 values are in the env file, backup and verify print one
"not configured" line and exit 0: no partial upload, no alert. verify also
needs OFFBOX_BACKUP_AGE_IDENTITY. archive needs both too, but prints its
"not configured" line and exits 1: a missing backup must block the delete.

Env overrides, for tests and rehearsals:
  OFFBOX_BACKUP_STACK_ENV  the env file (default /srv/lifekit-secrets/stack.env)
  OFFBOX_BACKUP_REMOTE     an rclone path used instead of R2 (no R2 values needed)
  OFFBOX_BACKUP_IDENTITY_DIR, OFFBOX_BACKUP_NOW (UTC, %Y-%m-%dT%H-%M-%SZ)
  RCLONE, AGE, AGE_KEYGEN, DOCKER, ZSTD, TAR  binaries
"""

from __future__ import annotations

import argparse
import datetime as dt
import fnmatch
import functools
import gzip
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
from pathlib import Path

# The captain's age key: the first master recipient in .sops.yaml (a test
# holds the two together). Always a recipient; it is the off-box restore key.
CAPTAIN_RECIPIENT = "age146hmku2m4667lmx63ysge7szjlyc48a6x7r5zg8ur56wxlq4t3pqsyv390"
R2_KEYS = (
    "OFFBOX_BACKUP_R2_ENDPOINT",
    "OFFBOX_BACKUP_R2_BUCKET",
    "OFFBOX_BACKUP_R2_ACCESS_KEY_ID",
    "OFFBOX_BACKUP_R2_SECRET_ACCESS_KEY",
)
IDENTITY_KEY = "OFFBOX_BACKUP_AGE_IDENTITY"
SETTING_KEYS = (
    "OPENCLAW_CONFIG_DIR",
    "OPENCLAW_AUTH_PROFILE_SECRET_DIR",
    "LIFEKIT_STATE_DIR_HOST",
)
STACK_ENV = "/srv/lifekit-secrets/stack.env"
# The bucket is finance-sentry's, shared with the same key pair (captain's
# call, 2026-10-14). finance-sentry writes, lists and prunes only daily/ and
# weekly/ at the bucket root; this job only <bucket>/lifekit/. Every remote
# path goes through scoped(), and the prefix is checked before any call.
PREFIX = "lifekit"
PREFIX_RE = re.compile(r"[a-z0-9][a-z0-9-]*")
KEEP = {"daily": 7, "weekly": 4}
MAX_AGE = dt.timedelta(hours=48)
STAMP = "%Y-%m-%dT%H-%M-%SZ"
MANIFEST = "MANIFEST.json"
SET_RE = re.compile(r"\d{4}-\d\d-\d\dT\d\d-\d\d-\d\dZ")
# archive's sets: lifekit/retired/<stamp>-<label>/, never pruned
RETIRED = "retired"
LABEL_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
RETIRED_RE = re.compile(SET_RE.pattern + "-" + LABEL_RE.pattern)
CHUNK = 1 << 20
# R2 storage, USD per GB-month past the 10 GB-month free tier; egress is free.
R2_FREE_GB = 10
R2_USD_PER_GB = 0.015

RCLONE = os.environ.get("RCLONE", "rclone")
AGE = os.environ.get("AGE", "age")
AGE_KEYGEN = os.environ.get("AGE_KEYGEN", "age-keygen")
DOCKER = os.environ.get("DOCKER", "docker")
ZSTD = os.environ.get("ZSTD", "zstd")
TAR = os.environ.get("TAR", "tar")

# Left out of the state archive, measured on the reference box (2026-10-14:
# 14 GB on disk, 0.81 GB kept, 0.28 GB zstd-compressed). Everything here is a
# cache, a log, a download, a build output, or an archive of sessions already
# migrated into the SQLite stores. tar --exclude semantics: `*` crosses `/`,
# and a pattern without a leading `./` matches at any depth.
STATE_EXCLUDES = (
    "./browser/*/user-data/OptGuideOnDeviceModel",
    "./browser/*/user-data/OptGuideOnDeviceClassifierModel",
    "./browser/*/user-data/component_crx_cache",
    "./browser/*/user-data/extensions_crx_cache",
    "./browser/*/user-data/Singleton*",
    "*/Cache",
    "*/Code Cache",
    "*/GPUCache",
    "*/GPUPersistentCache",
    "*/DawnGraphiteCache",
    "*/DawnWebGPUCache",
    "*/GraphiteDawnCache",
    "./tools",
    "./npm",
    "./cache",
    "./tmp",
    "./logs",
    "./session-sqlite-migration-runs",
    "./agents/*/session-sqlite-import-archive",
    "./agents/*/tmp",
    "./agents/*/workspace/tmp-*",
    "./agents/*/agent/codex-home/logs_*",
    "./agents/*/agent/codex-home/cache",
    "./agents/*/agent/codex-home/tmp",
    "node_modules",
    "*/bin/Debug",
    "*/bin/Release",
    "*/obj/Debug",
    "*/obj/Release",
    "*.pre-startup-migration-*.bak",
)
# The live databases: copied with the backup API into their own archive, so
# the state tar never holds a torn page.
SQLITE_EXCLUDES = (
    "*.sqlite",
    "*.sqlite-wal",
    "*.sqlite-shm",
    "*.sqlite-journal",
)
RCLONE_NOT_FOUND = 3  # rclone: directory not found
TAR_OK = (0, 1)  # GNU tar: 1 = a file changed or vanished while it was read


class Failed(Exception):
    """A store or a check failed; the message names which, never a value."""


def log(msg: str) -> None:
    print(f"offbox-backup: {msg}", flush=True)


# ─── config ─────────────────────────────────────────────────────────────────


def read_env(path: str) -> dict[str, str]:
    """Only the keys this job uses; the rest of the file is never kept."""
    wanted = {*R2_KEYS, IDENTITY_KEY, *SETTING_KEYS}
    out: dict[str, str] = {}
    try:
        text = Path(path).read_text()
    except FileNotFoundError:
        return out
    for line in text.splitlines():
        key, sep, value = line.strip().partition("=")
        key = key.removeprefix("export ").strip()
        if not sep or key not in wanted:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        out[key] = value
    return out


class Config:
    def __init__(self, environ: dict[str, str] | None = None):
        environ = os.environ if environ is None else environ
        env = read_env(environ.get("OFFBOX_BACKUP_STACK_ENV", STACK_ENV))
        self.state_dir = Path(env.get("OPENCLAW_CONFIG_DIR") or "/srv/openclaw/config")
        self.secret_dir = Path(
            env.get("OPENCLAW_AUTH_PROFILE_SECRET_DIR") or "/srv/openclaw/secret-key"
        )
        self.lifekit_state_dir = Path(
            env.get("LIFEKIT_STATE_DIR_HOST") or "/var/lib/lifekit"
        )
        self.identity_dir = Path(
            environ.get("OFFBOX_BACKUP_IDENTITY_DIR", "/srv/openclaw/backups/identity")
        )
        self.identity = env.get(IDENTITY_KEY, "")
        self.now = (
            dt.datetime.strptime(environ["OFFBOX_BACKUP_NOW"], STAMP).replace(
                tzinfo=dt.timezone.utc
            )
            if environ.get("OFFBOX_BACKUP_NOW")
            else dt.datetime.now(dt.timezone.utc)
        )
        self.rclone_env = dict(os.environ)
        prefix = check_prefix(PREFIX)
        local = environ.get("OFFBOX_BACKUP_REMOTE", "")
        if local:
            self.missing: list[str] = []
            self.base = f"{local.rstrip('/')}/{prefix}"
            return
        self.missing = [k for k in R2_KEYS if not env.get(k)]
        if self.missing:
            return
        bucket = env["OFFBOX_BACKUP_R2_BUCKET"].strip("/")
        if not bucket or "/" in bucket:
            raise Failed("OFFBOX_BACKUP_R2_BUCKET is not a bucket name")
        self.base = f"offbox:{bucket}/{prefix}"
        # rclone's env-only remote: nothing written to a config file, and the
        # keys reach rclone's environment only, never its command line.
        self.rclone_env.update(
            {
                "RCLONE_CONFIG_OFFBOX_TYPE": "s3",
                "RCLONE_CONFIG_OFFBOX_PROVIDER": "Cloudflare",
                "RCLONE_CONFIG_OFFBOX_ENDPOINT": env["OFFBOX_BACKUP_R2_ENDPOINT"],
                "RCLONE_CONFIG_OFFBOX_ACCESS_KEY_ID": env[
                    "OFFBOX_BACKUP_R2_ACCESS_KEY_ID"
                ],
                "RCLONE_CONFIG_OFFBOX_SECRET_ACCESS_KEY": env[
                    "OFFBOX_BACKUP_R2_SECRET_ACCESS_KEY"
                ],
                "RCLONE_CONFIG_OFFBOX_REGION": "auto",
                "RCLONE_CONFIG_OFFBOX_ACL": "private",
                # a bucket-scoped token may not list or create buckets
                "RCLONE_CONFIG_OFFBOX_NO_CHECK_BUCKET": "true",
                "RCLONE_CONFIG_OFFBOX_CHUNK_SIZE": "16M",
            }
        )

    def recipients(self) -> list[str]:
        recips = [CAPTAIN_RECIPIENT]
        if self.identity:
            res = subprocess.run(
                [AGE_KEYGEN, "-y"],
                input=self.identity + "\n",
                capture_output=True,
                text=True,
                check=False,
            )
            pub = res.stdout.strip()
            if res.returncode != 0 or not pub.startswith("age1"):
                raise Failed(f"{IDENTITY_KEY} is not an age identity")
            if pub not in recips:
                recips.append(pub)
        return recips


# ─── rclone ─────────────────────────────────────────────────────────────────


def check_prefix(prefix: str) -> str:
    """One plain path segment, and not finance-sentry's daily/ or weekly/: an
    empty or nested prefix would put the list and the prune at the root of
    the shared bucket."""
    if not isinstance(prefix, str) or not PREFIX_RE.fullmatch(prefix) or prefix in KEEP:
        raise Failed(
            f"refusing to run: the bucket prefix {prefix!r} is not one segment"
        )
    return prefix


def scoped(cfg: Config, path: str) -> str:
    """The one gate every remote path passes: strictly under <base>/, no `..`
    and no empty segment, so no call can name the bucket root or a sibling."""
    check_prefix(cfg.base.rsplit("/", 1)[-1])
    rest = path.removeprefix(cfg.base + "/")
    parts = rest.rstrip("/").split("/")
    if rest == path or not rest or any(p in ("", ".", "..") for p in parts):
        raise Failed(f"refusing a remote path outside {PREFIX}/")
    return path


def set_path(cfg: Config, kind: str, name: str) -> str:
    if kind not in KEEP or not SET_RE.fullmatch(name):
        raise Failed(f"refusing set {kind}/{name}: not <daily|weekly>/<stamp>")
    return scoped(cfg, f"{cfg.base}/{kind}/{name}")


def retired_path(cfg: Config, name: str) -> str:
    if not RETIRED_RE.fullmatch(name):
        raise Failed(f"refusing set {RETIRED}/{name}: not {RETIRED}/<stamp>-<label>")
    return scoped(cfg, f"{cfg.base}/{RETIRED}/{name}")


def rclone(
    cfg: Config, *args: str, check: bool = True, missing_ok: bool = False
) -> str:
    """args end with the remote path; purge takes only a whole set's path."""
    scoped(cfg, args[-1])
    if args[0] == "purge":
        kind, _, name = args[-1].removeprefix(cfg.base + "/").partition("/")
        if kind == RETIRED:
            retired_path(cfg, name)
        else:
            set_path(cfg, kind, name)
    res = subprocess.run(
        [RCLONE, *args],
        env=cfg.rclone_env,
        capture_output=True,
        text=True,
        check=False,
    )
    if missing_ok and res.returncode == RCLONE_NOT_FOUND:
        return ""
    if check and res.returncode != 0:
        raise Failed(f"rclone {args[0]} failed: {res.stderr.strip()[-400:]}")
    return res.stdout


def list_sets(cfg: Config, kind: str) -> list[tuple[str, bool]]:
    """-> [(set name, complete)], oldest first."""
    out = rclone(cfg, "lsf", "--dirs-only", f"{cfg.base}/{kind}/", missing_ok=True)
    sets = []
    # only directories named like a set; anything else is not ours to prune
    for name in sorted(
        n.rstrip("/") for n in out.split() if SET_RE.fullmatch(n.rstrip("/"))
    ):
        files = rclone(cfg, "lsf", f"{set_path(cfg, kind, name)}/").split()
        sets.append((name, MANIFEST in files))
    return sets


# ─── pipelines ──────────────────────────────────────────────────────────────


class Tail:
    """Drains a stream on a thread so its writer never blocks on a full pipe,
    keeping only the last `keep` bytes for an error message."""

    def __init__(self, stream, keep: int = 400):
        self.buf = b""
        self.keep = keep
        self.thread = threading.Thread(target=self._drain, args=(stream,), daemon=True)
        self.thread.start()

    def _drain(self, stream) -> None:
        while chunk := stream.read(CHUNK):
            self.buf = (self.buf + chunk)[-self.keep :]

    def text(self) -> str:
        self.thread.join()
        return self.buf.decode(errors="replace").strip()


def spawn(cmds: list[list[str]], stdin) -> list[subprocess.Popen]:
    """Chain cmds stdout->stdin; the last one's stdout is a pipe."""
    procs: list[subprocess.Popen] = []
    for cmd in cmds:
        p = subprocess.Popen(
            cmd, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )
        p.err = Tail(p.stderr)
        if procs:
            procs[-1].stdout.close()  # only the next stage holds it now
        procs.append(p)
        stdin = p.stdout
    return procs


def finish(procs: list[subprocess.Popen], ok: dict[int, tuple[int, ...]]) -> None:
    """Wait for every stage; raise naming the first one that failed."""
    errors = []
    for i, p in enumerate(procs):
        err = p.err.text()
        rc = p.wait()
        if rc not in ok.get(i, (0,)):
            errors.append(f"{Path(p.args[0]).name} exit {rc}: {err}")
    if errors:
        raise Failed("; ".join(errors))


def pump(src, sink, digest) -> int:
    """Copy src to sink (a file object or None), hashing; -> bytes."""
    n = 0
    while chunk := src.read(CHUNK):
        digest.update(chunk)
        n += len(chunk)
        if sink is not None:
            sink.write(chunk)
    return n


def produce(source: dict) -> tuple[list[list[str]], object]:
    """A store's producer stages and the first stage's stdin."""
    kind = source["kind"]
    if kind == "file":
        return [], open(source["path"], "rb")
    if kind == "cmd":
        return [source["cmd"]], subprocess.DEVNULL
    if kind == "tar":
        tar = [
            TAR,
            "-c",
            "--warning=no-file-changed",
            "--warning=no-file-removed",
            *(f"--exclude={p}" for p in source.get("exclude", ())),
            "-C",
            str(source["dir"]),
            ".",
        ]
        if source.get("zstd"):
            return [tar, [ZSTD, "-q", "-T2", "-6"]], subprocess.DEVNULL
        return [tar], subprocess.DEVNULL
    if kind == "paths":
        # names relative to /, NUL-separated in a list file: no name is ever
        # read as an option, and the members carry the full host path
        tar = [
            TAR,
            "-c",
            "-C",
            "/",
            "--null",
            "--verbatim-files-from",
            "-T",
            str(source["list"]),
        ]
        return [tar, [ZSTD, "-q", "-T2", "-6"]], subprocess.DEVNULL
    raise ValueError(kind)


def kill(procs) -> None:
    for p in procs:
        if p.poll() is None:
            p.kill()
        p.wait()


def run_store(source: dict, tail: list[list[str]], sink) -> tuple[int, str]:
    """Run the producer stages + tail (age, or nothing) and copy the output to
    sink (None discards it), hashing as it goes. -> (bytes, sha256)."""
    stages, stdin = produce(source)
    stages = stages + tail
    digest = hashlib.sha256()
    if not stages:  # a plain file with nothing to pipe through
        with stdin:
            return pump(stdin, sink, digest), digest.hexdigest()
    procs = spawn(stages, stdin)
    if stdin is not subprocess.DEVNULL:
        stdin.close()
    try:
        n = pump(procs[-1].stdout, sink, digest)
    except BaseException:
        kill(procs)
        raise
    finally:
        procs[-1].stdout.close()
    finish(procs, {0: TAR_OK} if source["kind"] == "tar" else {})
    return n, digest.hexdigest()


# ─── the stores ─────────────────────────────────────────────────────────────

# Postgres stores dumped with pg_dump -Fc through docker exec:
# (store, compose project, compose service). Each is `<store>.dump.age`.
PG_STORES = (
    ("backstage", "backstage", "backstage-db"),
    ("basket", "basket", "db"),
    ("wger", "wger", "db"),
)


# Kit's data directories under <runtime-state dir>/state, each archived whole
# as `<store>.tar.zst.age`.
DIR_STORES = ("nutrition-claw", "life-state")


def file_names(d: Path) -> set[str]:
    """The regular files under d, relative to it; symlinks not counted."""
    return {
        p.relative_to(d).as_posix()
        for root, _, files in os.walk(d)
        for p in (Path(root) / f for f in files)
        if p.is_file() and not p.is_symlink()
    }


def find_container(project: str, service: str, running: bool = True) -> str:
    args = [DOCKER, "ps", "-q"] if running else [DOCKER, "ps", "-aq"]
    res = subprocess.run(
        [
            *args,
            "--filter",
            f"label=com.docker.compose.project={project}",
            "--filter",
            f"label=com.docker.compose.service={service}",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        raise Failed(f"docker ps failed: {res.stderr.strip()[-300:]}")
    ids = res.stdout.split()
    return ids[0] if ids else ""


def excluded(rel: str, patterns) -> bool:
    """tar --exclude matching for a path relative to the archive root."""
    path = "./" + rel
    cands = [path] + [path[i + 1 :] for i, c in enumerate(path) if c == "/"]
    return any(fnmatch.fnmatchcase(c, p) for p in patterns for c in cands)


def snapshot_sqlite(state_dir: Path, dest: Path) -> int:
    """Copy every *.sqlite outside the excluded trees with the backup API."""
    n = 0
    for root, dirs, files in os.walk(state_dir):
        rel_root = os.path.relpath(root, state_dir)
        rel_root = "" if rel_root == "." else rel_root + "/"
        dirs[:] = [d for d in dirs if not excluded(rel_root + d, STATE_EXCLUDES)]
        for f in files:
            rel = rel_root + f
            if not f.endswith(".sqlite") or excluded(rel, STATE_EXCLUDES):
                continue
            out = dest / rel
            out.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            src = sqlite3.connect(
                f"file:{state_dir / rel}?mode=ro", uri=True, timeout=30
            )
            try:
                dst = sqlite3.connect(out)
                try:
                    src.backup(dst)
                finally:
                    dst.close()
            except sqlite3.Error as exc:
                raise Failed(f"sqlite copy of {rel} failed: {exc}") from exc
            finally:
                src.close()
            n += 1
    return n


def stores(cfg: Config, scratch: Path) -> tuple[list[dict], list[dict]]:
    """-> (stores to write, stores skipped with the reason)."""
    out, skipped = [], []

    dumps = sorted(cfg.identity_dir.glob("identity-*.sql.gz"))
    if dumps:
        out.append(
            {
                "name": "identity.sql.gz.age",
                "store": "identity",
                "kind": "file",
                "path": dumps[-1],
                "source": dumps[-1].name,
            }
        )
    elif find_container("identity", "postgres", running=False):
        raise Failed(f"identity is deployed but {cfg.identity_dir} has no dump")
    else:
        skipped.append({"store": "identity", "reason": "not deployed"})

    for store, project, service in PG_STORES:
        ctr = find_container(project, service)
        if ctr:
            out.append(
                {
                    "name": f"{store}.dump.age",
                    "store": store,
                    "kind": "cmd",
                    "cmd": [
                        DOCKER,
                        "exec",
                        ctr,
                        "sh",
                        "-c",
                        'exec pg_dump -U "$POSTGRES_USER" -Fc "$POSTGRES_DB"',
                    ],
                    "source": f"pg_dump -Fc (compose project {project}, {service})",
                }
            )
        elif find_container(project, service, running=False):
            raise Failed(f"{service} exists but is not running; no dump taken")
        else:
            skipped.append({"store": store, "reason": "not deployed"})

    for store in DIR_STORES:
        d = cfg.lifekit_state_dir / "state" / store
        if not d.is_dir():
            raise Failed(f"{d} is missing")
        out.append(
            {
                "name": f"{store}.tar.zst.age",
                "store": store,
                "kind": "tar",
                "dir": d,
                "zstd": True,
                "source": str(d),
                "files": file_names(d),
            }
        )

    if not cfg.secret_dir.is_dir():
        raise Failed(f"{cfg.secret_dir} is missing")
    out.append(
        {
            "name": "openclaw-secret-key.tar.age",
            "store": "openclaw-secret-key",
            "kind": "tar",
            "dir": cfg.secret_dir,
            "source": str(cfg.secret_dir),
        }
    )

    if not (cfg.state_dir / "openclaw.json").is_file():
        raise Failed(f"{cfg.state_dir} has no openclaw.json")
    snap = scratch / "sqlite"
    snap.mkdir(mode=0o700)
    count = snapshot_sqlite(cfg.state_dir, snap)
    out.append(
        {
            "name": "openclaw-sqlite.tar.zst.age",
            "store": "openclaw-sqlite",
            "kind": "tar",
            "dir": snap,
            "zstd": True,
            "source": f"{count} SQLite databases under {cfg.state_dir}",
        }
    )
    out.append(
        {
            "name": "openclaw-state.tar.zst.age",
            "store": "openclaw-state",
            "kind": "tar",
            "dir": cfg.state_dir,
            "zstd": True,
            "exclude": STATE_EXCLUDES + SQLITE_EXCLUDES,
            "source": f"{cfg.state_dir} minus the documented exclusions",
        }
    )
    return out, skipped


def scratch_dir() -> Path:
    # The unit's PrivateTmp: on disk (tmp-scratch-policy.sh), private to it.
    return Path(tempfile.mkdtemp(prefix="offbox-"))


# ─── backup ─────────────────────────────────────────────────────────────────


def upload(cfg: Config, source: dict, recipients, path: str) -> dict:
    age = [AGE, "-e"] + [a for r in recipients for a in ("-r", r)]
    rc = subprocess.Popen(
        [RCLONE, "rcat", scoped(cfg, path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        env=cfg.rclone_env,
    )
    rc_err = Tail(rc.stderr)
    try:
        n, sha = run_store(source, [age], rc.stdin)
    except BaseException:
        kill([rc])  # before closing stdin, so no truncated object is committed
        try:
            rc.stdin.close()
        except OSError:
            pass
        raise
    rc.stdin.close()
    err = rc_err.text()
    if rc.wait() != 0:
        raise Failed(f"upload of {source['name']} failed: {err}")
    obj = {
        "name": source["name"],
        "store": source["store"],
        "source": source["source"],
        "bytes": n,
        "sha256": sha,
    }
    if "files" in source:
        # there before the tar and still there after it, so the archive holds
        # it; a count only, the manifest is not encrypted
        obj["files"] = len(source["files"] & file_names(source["dir"]))
    return obj


def put_manifest(cfg: Config, dest: str, manifest: dict) -> None:
    res = subprocess.run(
        [RCLONE, "rcat", scoped(cfg, f"{dest}/{MANIFEST}")],
        input=json.dumps(manifest, indent=2).encode(),
        capture_output=True,
        env=cfg.rclone_env,
        check=False,
    )
    if res.returncode != 0:
        raise Failed(f"manifest upload failed: {res.stderr.decode()[-300:]}")


def prune(cfg: Config) -> None:
    for kind, keep in KEEP.items():
        sets = list_sets(cfg, kind)
        complete = [name for name, ok in sets if ok]
        drop = [name for name, ok in sets if not ok] + complete[:-keep]
        for name in drop:
            rclone(cfg, "purge", set_path(cfg, kind, name))
            log(f"retired {kind}/{name}")


def backup(cfg: Config) -> int:
    if cfg.missing:
        log(f"not configured (missing {', '.join(cfg.missing)}); nothing uploaded")
        return 0
    recipients = cfg.recipients()
    if len(recipients) == 1:
        log(f"{IDENTITY_KEY} unset: encrypting to the captain key only")
    kind = "weekly" if cfg.now.weekday() == 6 else "daily"
    name = cfg.now.strftime(STAMP)
    dest = set_path(cfg, kind, name)
    scratch = scratch_dir()
    started = False
    try:
        todo, skipped = stores(cfg, scratch)
        objects = []
        started = True
        for source in todo:
            obj = upload(cfg, source, recipients, f"{dest}/{source['name']}")
            objects.append(obj)
            log(f"{kind}/{name}/{obj['name']}: {obj['bytes']} bytes")
        manifest = {
            "version": 1,
            "created": cfg.now.isoformat(),
            "recipients": recipients,
            "objects": objects,
            "skipped": skipped,
        }
        put_manifest(cfg, dest, manifest)
    except (Failed, OSError, subprocess.SubprocessError) as exc:
        print(f"offbox-backup: {kind}/{name} failed: {exc}", file=sys.stderr)
        if started:
            rclone(cfg, "purge", dest, check=False)
        return 1
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    total = sum(o["bytes"] for o in objects)
    log(f"{kind}/{name} complete: {len(objects)} objects, {total} bytes")
    for s in skipped:
        log(f"skipped {s['store']}: {s['reason']}")
    try:
        prune(cfg)
    except Failed as exc:
        print(f"offbox-backup: retention failed: {exc}", file=sys.stderr)
        return 1
    return 0


# ─── verify ─────────────────────────────────────────────────────────────────


def tree_digest(entries) -> str:
    """One sha256 over sorted (path, sha256 of content) of regular files."""
    h = hashlib.sha256()
    for rel, sha in sorted(entries):
        h.update(f"{rel}\0{sha}\n".encode())
    return h.hexdigest()


def live_secret_digest(d: Path) -> tuple[str, int]:
    entries = []
    for root, _, files in os.walk(d):
        for f in files:
            p = Path(root) / f
            if p.is_file() and not p.is_symlink():
                entries.append(
                    (
                        p.relative_to(d).as_posix(),
                        hashlib.sha256(p.read_bytes()).hexdigest(),
                    )
                )
    return tree_digest(entries), len(entries)


def archive_secret_digest(stream) -> tuple[str, int]:
    entries = []
    with tarfile.open(fileobj=stream, mode="r|") as tf:
        for m in tf:
            if m.isfile():
                data = tf.extractfile(m).read()
                entries.append(
                    (m.name.removeprefix("./"), hashlib.sha256(data).hexdigest())
                )
    return tree_digest(entries), len(entries)


class Decrypt:
    """rclone cat | (sha256 check) | age -d -i <on-box key via a pipe>.
    `.stdout` is the plaintext; close() checks the hash and every exit."""

    def __init__(self, cfg: Config, path: str, obj: dict):
        self.obj = obj
        self.cat = subprocess.Popen(
            [RCLONE, "cat", scoped(cfg, path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=cfg.rclone_env,
        )
        rfd, wfd = os.pipe()
        os.write(wfd, (cfg.identity + "\n").encode())  # far below a pipe's buffer
        os.close(wfd)
        self.age = subprocess.Popen(
            [AGE, "-d", "-i", f"/dev/fd/{rfd}"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            pass_fds=(rfd,),
        )
        os.close(rfd)
        self.stdout = self.age.stdout
        self.cat_err = Tail(self.cat.stderr)
        self.age_err = Tail(self.age.stderr)
        self.digest = hashlib.sha256()
        self.n = 0
        self.age_hung_up = False
        self.feeder = threading.Thread(target=self._feed, daemon=True)
        self.feeder.start()

    def _feed(self) -> None:
        try:
            self.n = pump(self.cat.stdout, self.age.stdin, self.digest)
        except BrokenPipeError:
            self.age_hung_up = True
            self.cat.kill()  # age stopped reading: rclone would block on a full pipe
        finally:
            try:
                self.age.stdin.close()
            except BrokenPipeError:
                pass

    def abort(self) -> None:
        kill([self.cat, self.age])
        self.feeder.join()

    def close(self) -> None:
        # drain whatever the consumer left so age and rclone can exit
        while self.stdout.read(CHUNK):
            pass
        self.feeder.join()
        cat_err = self.cat_err.text()
        age_err = self.age_err.text()
        name = self.obj["name"]
        if self.age_hung_up and self.age.wait() != 0:
            raise Failed(f"{name}: age could not decrypt it: {age_err}")
        if self.cat.wait() != 0:
            raise Failed(f"{name}: download failed: {cat_err}")
        if self.n != self.obj["bytes"] or self.digest.hexdigest() != self.obj["sha256"]:
            raise Failed(f"{name}: ciphertext does not match the manifest")
        if self.age.wait() != 0:
            raise Failed(f"{name}: age could not decrypt it: {age_err}")


def check_identity(cfg: Config, plain, scratch: Path) -> str | None:
    tail = b""
    with gzip.GzipFile(fileobj=plain) as gz:  # reading to the end checks the CRC
        while chunk := gz.read(CHUNK):
            tail = (tail + chunk)[-4096:]
    if b"PostgreSQL database cluster dump complete" in tail:
        return "gzip intact, pg_dumpall footer present"
    return None


def check_pg_dump(project: str, service: str):
    """A restore check for a `pg_dump -Fc` store: the archive's TOC must list."""

    def check(cfg: Config, plain, scratch: Path) -> str | None:
        image = "postgres:17-alpine"
        ctr = find_container(project, service)
        if ctr:
            res = subprocess.run(
                [DOCKER, "inspect", "--format", "{{.Config.Image}}", ctr],
                capture_output=True,
                text=True,
                check=False,
            )
            image = res.stdout.strip() or image
        # a throwaway container with no network: it only reads the archive's TOC
        res = subprocess.run(
            [DOCKER, "run", "--rm", "-i", "--network", "none", image]
            + ["pg_restore", "--list"],
            stdin=plain,
            capture_output=True,
            text=True,
            check=False,
        )
        toc = [ln for ln in res.stdout.splitlines() if ln and not ln.startswith(";")]
        if res.returncode == 0 and toc:
            return f"pg_restore --list: {len(toc)} entries"
        return None

    return check


def check_secret_key(cfg: Config, plain, scratch: Path) -> str | None:
    got, n = archive_secret_digest(plain)
    want, live_n = live_secret_digest(cfg.secret_dir)
    if got == want and n == live_n:
        return f"{n} files, same hash as the live key"
    return None


WORKSPACE_FILE = re.compile(r"\./agents/[^/]+/workspace/[^/]+")


def check_state(cfg: Config, plain, scratch: Path) -> str | None:
    procs = spawn([[ZSTD, "-dc"], [TAR, "-t"]], plain)
    members = procs[-1].stdout.read().decode(errors="replace").splitlines()
    finish(procs, {})
    if "./openclaw.json" not in members:
        return None
    # The live config and the agents' workspace files are what the mirror
    # carried before it was retired; a restore must still show them.
    workspace = [m for m in members if WORKSPACE_FILE.fullmatch(m)]
    if not workspace:
        return None
    return (
        f"{len(members)} archive members, openclaw.json and "
        f"{len(workspace)} agent workspace files present"
    )


def check_dir(want: int, cfg: Config, plain, scratch: Path) -> str | None:
    """Extract the archive and count the files the manifest says it holds."""
    out = scratch / "dir"
    out.mkdir(mode=0o700)
    try:
        procs = spawn([[ZSTD, "-dc"], [TAR, "-x", "-C", str(out)]], plain)
        procs[-1].stdout.read()
        finish(procs, {})
        n = len(file_names(out))
        if n >= want:
            return f"{n} files restored, {want} expected"
        return None
    finally:
        shutil.rmtree(out, ignore_errors=True)


def check_sqlite(cfg: Config, plain, scratch: Path) -> str | None:
    out = scratch / "sqlite"
    out.mkdir(mode=0o700)
    try:
        procs = spawn([[ZSTD, "-dc"], [TAR, "-x", "-C", str(out)]], plain)
        procs[-1].stdout.read()
        finish(procs, {})
        dbs = sorted(out.rglob("*.sqlite"))
        for db in dbs:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            try:
                if con.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    return None
            finally:
                con.close()
        return f"{len(dbs)} databases pass quick_check"
    finally:
        shutil.rmtree(out, ignore_errors=True)


CHECKS = {
    "identity": check_identity,
    **{store: check_pg_dump(project, service) for store, project, service in PG_STORES},
    "openclaw-secret-key": check_secret_key,
    "openclaw-state": check_state,
    "openclaw-sqlite": check_sqlite,
}


def check_object(cfg: Config, where: str, obj: dict, scratch: Path) -> str:
    store = obj["store"]
    if store in DIR_STORES:
        check = functools.partial(check_dir, obj["files"])
    else:
        check = CHECKS.get(store)
    if check is None:
        raise Failed(f"{obj['name']}: no restore check for store {obj['store']}")
    dec = Decrypt(cfg, f"{where}/{obj['name']}", obj)
    try:
        result = check(cfg, dec.stdout, scratch)
    except Exception as exc:
        dec.close()  # a download or decryption failure is the real reason
        raise Failed(
            f"{obj['name']}: the restore check could not read it "
            f"({type(exc).__name__}: {str(exc)[-200:]})"
        ) from exc
    except BaseException:
        dec.abort()
        raise
    dec.close()  # raises if the download, the hash or the decryption failed
    if result is None:
        raise Failed(f"{obj['name']}: the restored {obj['store']} does not check out")
    return result


def latest_set(cfg: Config) -> tuple[str, dt.datetime]:
    found = []
    for kind in KEEP:
        for name, ok in list_sets(cfg, kind):
            if ok:
                when = dt.datetime.strptime(name, STAMP).replace(tzinfo=dt.timezone.utc)
                found.append((when, f"{kind}/{name}"))
    if not found:
        raise Failed("no complete backup set in the bucket")
    when, name = max(found)
    return name, when


def verify(cfg: Config) -> tuple[int, dict | None]:
    """-> (exit code, envelope to send or None)."""
    if cfg.missing or not cfg.identity:
        missing = cfg.missing + ([] if cfg.identity else [IDENTITY_KEY])
        log(f"not configured (missing {', '.join(missing)}); nothing checked")
        return 0, None
    scratch = scratch_dir()
    lines, name = [], "?"
    try:
        name, when = latest_set(cfg)
        age = cfg.now - when
        if age > MAX_AGE:
            raise Failed(f"newest set {name} is {age.days}d {age.seconds // 3600}h old")
        where = set_path(cfg, *name.split("/"))
        manifest = json.loads(rclone(cfg, "cat", f"{where}/{MANIFEST}"))
        for obj in manifest["objects"]:
            lines.append(f"{obj['store']}: {check_object(cfg, where, obj, scratch)}")
        for s in manifest.get("skipped", []):
            lines.append(f"{s['store']}: skipped at backup ({s['reason']})")
    except (Failed, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        log(f"restore check of {name} FAILED: {exc}")
        return 0, {
            "level": "act",
            "source": "host",
            "subject": "offbox-backup",
            "headline": f"Off-box restore check failed: {exc}"[:780],
            "body": "The newest R2 backup set did not restore cleanly. "
            "Until it does, the box has no proven off-box copy.",
            "detail": "\n".join(lines),
            "action": "journalctl -u lifekit-offbox-backup -u lifekit-offbox-verify",
        }
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    for ln in lines:
        log(ln)
    log(f"restore check of {name} passed")
    return 0, {
        "level": "good",
        "source": "host",
        "subject": "offbox-backup",
        "headline": f"Off-box restore check passed ({name})",
        "detail": "\n".join(lines),
    }


# notify-relay is internal to the compose network: POST from inside its own
# container, as scripts/ledger-persona/drift-alert.py does.
POST_JS = (
    "let b='';"
    "process.stdin.on('data',d=>b+=d).on('end',async()=>{"
    "const r=await fetch('http://127.0.0.1:'+(process.env.NOTIFY_RELAY_PORT||8090)+'/notify',"
    "{method:'POST',headers:{'content-type':'application/json'},body:b});"
    "console.log(r.status+' '+await r.text());process.exit(r.ok?0:1)})"
)


def post(env: dict) -> None:
    cid = find_container("compose", "notify-relay")
    if not cid:
        raise Failed("no running notify-relay container in compose project compose")
    out = subprocess.run(
        [DOCKER, "exec", "-i", cid, "node", "-e", POST_JS],
        input=json.dumps(env),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if out.returncode != 0:
        raise Failed(
            f"notify-relay refused the envelope: {(out.stdout + out.stderr).strip()}"
        )


# ─── archive ────────────────────────────────────────────────────────────────


def archive_paths(paths: list[str]) -> list[Path]:
    """Absolute, existing, not a symlink (tar would store only the link while
    a delete of `link/` takes its target), not / and not nested in one
    another (tar would store a nested path twice)."""
    out: list[Path] = []
    for raw in paths:
        p = Path(os.path.abspath(raw))
        if p == Path("/"):
            raise Failed("refusing to archive /")
        if not os.path.lexists(p):
            raise Failed(f"{p} does not exist")
        if p.is_symlink():
            raise Failed(
                f"{p} is a symlink; name the real path ({os.path.realpath(p)})"
            )
        for q in out:
            if p == q or q in p.parents or p in q.parents:
                raise Failed(f"{p} and {q} overlap")
        out.append(p)
    return out


def listing_line(kind: str, size: int, name: str) -> str:
    """One entry of the listing both sides build: d(ir), f(ile, with its
    size), l(ink) or o(ther), and the path relative to /."""
    return f"{kind} {size if kind == 'f' else 0} {name}"


def listing_digest(lines) -> str:
    h = hashlib.sha256()
    for ln in sorted(lines):
        h.update(ln.encode("utf-8", "surrogateescape") + b"\n")
    return h.hexdigest()


def disk_listing(paths: list[Path]) -> tuple[list[str], int]:
    """-> (listing of every entry under paths, regular file count), as tar
    will see it: symlinks not followed, sockets left out (tar skips them)."""
    lines, files = [], 0

    def add(p: Path) -> None:
        nonlocal files
        st = p.lstat()
        mode = st.st_mode
        if stat.S_ISSOCK(mode):
            return
        if stat.S_ISDIR(mode):
            kind = "d"
        elif stat.S_ISREG(mode):
            kind = "f"
            files += 1
        elif stat.S_ISLNK(mode):
            kind = "l"
        else:
            kind = "o"
        lines.append(listing_line(kind, st.st_size, p.relative_to("/").as_posix()))

    def fail(exc: OSError) -> None:
        raise Failed(f"cannot read {exc.filename}: {exc.strerror}")

    for top in paths:
        add(top)
        if not top.is_dir():
            continue
        for root, dirs, names in os.walk(top, onerror=fail):
            for n in dirs + names:  # a symlink to a dir is in dirs, not walked
                add(Path(root) / n)
    return lines, files


def archive_listing(stream) -> tuple[list[str], int]:
    """The same listing, read from the tar's headers."""
    lines, files, sizes = [], 0, {}
    with tarfile.open(fileobj=stream, mode="r|") as tf:
        for m in tf:
            name = m.name.rstrip("/")
            if m.isdir():
                kind, size = "d", 0
            elif m.isreg():
                kind, size = "f", m.size
                sizes[name] = m.size
            elif m.islnk():  # a hard link to a file stored earlier
                kind, size = "f", sizes.get(m.linkname.rstrip("/"), -1)
            elif m.issym():
                kind, size = "l", 0
            else:
                kind, size = "o", 0
            files += kind == "f"
            lines.append(listing_line(kind, size, name))
        while stream.read(CHUNK):  # the end-of-archive padding
            pass
    return lines, files


def check_retired(cfg: Config, where: str, obj: dict) -> str:
    """Fetch, check the ciphertext, decrypt with the on-box key, list."""
    dec = Decrypt(cfg, f"{where}/{obj['name']}", obj)
    procs: list[subprocess.Popen] = []
    try:
        procs = spawn([[ZSTD, "-dc"]], dec.stdout)
        lines, files = archive_listing(procs[-1].stdout)
        finish(procs, {})
    except Exception as exc:
        kill(procs)  # zstd would block on a pipe nobody reads
        dec.close()  # a download or decryption failure is the real reason
        raise Failed(
            f"{obj['name']}: the tar could not be listed "
            f"({type(exc).__name__}: {str(exc)[-200:]})"
        ) from exc
    except BaseException:
        kill(procs)
        dec.abort()
        raise
    dec.close()  # raises if the download, the hash or the decryption failed
    got = (len(lines), files, listing_digest(lines))
    want = (obj["entries"], obj["files"], obj["listing_sha256"])
    if got != want:
        raise Failed(
            f"{obj['name']}: the listing does not match the manifest "
            f"({got[0]} entries and {got[1]} files in the archive, "
            f"{want[0]} and {want[1]} in the manifest"
            f"{'' if got[2] == want[2] else ', listing digest differs'})"
        )
    return f"{files} files, {len(lines)} entries, listing matches the manifest"


def archive(cfg: Config, label: str, raw_paths: list[str]) -> int:
    missing = cfg.missing + ([] if cfg.identity else [IDENTITY_KEY])
    if missing:
        print(
            f"offbox-backup: not configured (missing {', '.join(missing)}); "
            "nothing archived, so delete nothing",
            file=sys.stderr,
        )
        return 1
    if not LABEL_RE.fullmatch(label):
        raise Failed(f"label {label!r} is not [a-z0-9-], at most 64 characters")
    paths = archive_paths(raw_paths)
    recipients = cfg.recipients()
    name = f"{cfg.now.strftime(STAMP)}-{label}"
    dest = retired_path(cfg, name)
    obj_name = f"{label}.tar.zst.age"
    location = f"{PREFIX}/{RETIRED}/{name}/{obj_name}"  # no bucket: an env value
    scratch = scratch_dir()
    started = False
    try:
        lines, files = disk_listing(paths)
        names = scratch / "paths"
        names.write_bytes(
            b"".join(
                p.relative_to("/").as_posix().encode("utf-8", "surrogateescape") + b"\0"
                for p in paths
            )
        )
        source = {
            "name": obj_name,
            "store": RETIRED,
            "kind": "paths",
            "list": names,
            "source": " ".join(str(p) for p in paths),
        }
        started = True
        obj = upload(cfg, source, recipients, f"{dest}/{obj_name}")
        obj.update(
            entries=len(lines), files=files, listing_sha256=listing_digest(lines)
        )
        put_manifest(
            cfg,
            dest,
            {
                "version": 1,
                "created": cfg.now.isoformat(),
                "label": label,
                "paths": [str(p) for p in paths],
                "recipients": recipients,
                "objects": [obj],
            },
        )
        # check what the bucket holds, against the manifest the bucket holds
        (stored,) = json.loads(rclone(cfg, "cat", f"{dest}/{MANIFEST}"))["objects"]
        result = check_retired(cfg, dest, stored)
    except (Failed, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        print(f"offbox-backup: {RETIRED}/{name} failed: {exc}", file=sys.stderr)
        if started:
            rclone(cfg, "purge", dest, check=False)
            print(
                f"offbox-backup: removed {RETIRED}/{name}; do not delete the paths",
                file=sys.stderr,
            )
        return 1
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    log(f"{location}: {obj['bytes']} bytes, {result}")
    log(f"verified off-box: {location}")
    return 0


# ─── estimate ───────────────────────────────────────────────────────────────


def estimate(cfg: Config) -> int:
    scratch = scratch_dir()
    try:
        todo, skipped = stores(cfg, scratch)
        total = 0
        for source in todo:
            n, _ = run_store(source, [], None)
            total += n
            print(f"{source['store']:22} {n / 1e6:10.1f} MB  ({source['source']})")
        for s in skipped:
            print(f"{s['store']:22} skipped: {s['reason']}")
    except Failed as exc:
        print(f"offbox-backup: estimate failed: {exc}", file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    sets = sum(KEEP.values())
    stored = total * sets / 1e9
    cost = max(0.0, stored - R2_FREE_GB) * R2_USD_PER_GB
    print(f"{'one set':22} {total / 1e6:10.1f} MB")
    print(
        f"retention {sets} sets ({KEEP['daily']} daily + {KEEP['weekly']} weekly): "
        f"~{stored:.1f} GB stored, ~${cost:.2f}/month past the "
        f"{R2_FREE_GB} GB free tier (${stored * R2_USD_PER_GB:.2f} if none of it were free)"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = ap.add_subparsers(dest="command", required=True)
    for command in ("backup", "verify", "estimate"):
        sub.add_parser(command)
    arc = sub.add_parser("archive", help="put paths off-box and verify the listing")
    arc.add_argument("label", help="[a-z0-9-], names the set")
    arc.add_argument("paths", nargs="+")
    args = ap.parse_args(argv)
    os.umask(0o077)
    try:
        cfg = Config()
        if args.command == "archive":
            return archive(cfg, args.label, args.paths)
        if args.command == "backup":
            return backup(cfg)
        if args.command == "estimate":
            return estimate(cfg)
        rc, env = verify(cfg)
    except Failed as exc:
        print(f"offbox-backup: {exc}", file=sys.stderr)
        return 1
    if env is None:
        return rc
    try:
        post(env)
    except (Failed, OSError, subprocess.SubprocessError) as exc:
        print(f"offbox-backup: verdict not delivered: {exc}", file=sys.stderr)
        return 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
