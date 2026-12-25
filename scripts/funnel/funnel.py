#!/usr/bin/env python3
"""The public Tailscale Funnel, applied whole from one declaration.

compose/edge/funnel.json declares every public (port, path) and the loopback
target behind it. Nothing else may be public. This module compares the node's
live serve config with it (`check`), shows what an apply would change (`plan`),
writes it (`apply`) and puts a saved config back (`restore`).

Why one whole write: the serve config is one JSON document per node, and every
`tailscale serve` / `tailscale funnel` CLI call rewrites all of it from flags.
A `tailscale serve --set-path` on a port that Funnel serves turns Funnel off for
that port (`serve` means tailnet-only), and sibling paths have been lost the
same way. `apply` instead reads the live config with its ETag, replaces only
the Funnel ports, and posts the result in one LocalAPI call with If-Match, the
same call the CLI makes. tailscaled swaps the config in one step: no path is
ever missing and Funnel is never off in between. Every tailnet-only port is
copied through unchanged.

Writing needs root: tailscaled refuses a serve config with a path handler from
anyone but root, or an operator who can sudo (ipn/localapi/serve.go,
authorizeServeConfigForGOOSAndUserContext). Reading needs no privilege, so the
deploy account runs `check`.

Output names ports, paths and loopback targets only, never the node's tailnet
name: deploy logs are readable by everyone who can read the repository.
"""

from __future__ import annotations

import argparse
import copy
import datetime
import http.client
import json
import os
import re
import socket
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DEFAULT_SOCKET = "/var/run/tailscale/tailscaled.sock"
# The Host header the tailscale CLI sends; tailscaled refuses other hosts.
LOCALAPI_HOST = "local-tailscaled.sock"
# Tailscale only opens Funnel on these ports.
FUNNEL_PORTS = {"443", "8443", "10000"}
TARGET = re.compile(r"http://(127\.0\.0\.1|localhost):[0-9]{1,5}(/[A-Za-z0-9._~/-]*)?")
PATH = re.compile(r"/[A-Za-z0-9._~/-]*")
NAME = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+")
APPLY_HINT = "sudo bash /srv/lifekit-stack/scripts/funnel/install-funnel.sh"


class DeclarationError(Exception):
    pass


class LocalAPIError(Exception):
    pass


class ETagMismatch(LocalAPIError):
    pass


def load_declaration(path: Path) -> dict[str, dict[str, str]]:
    """{port: {path: target}} from the declaration file, or DeclarationError."""
    try:
        doc = json.loads(path.read_text())
    except (OSError, ValueError) as e:
        raise DeclarationError(f"{path}: unreadable ({e})") from e
    funnel = doc.get("funnel") if isinstance(doc, dict) else None
    if not isinstance(funnel, dict):
        raise DeclarationError(
            f'{path}: needs a "funnel" object of port -> path -> target'
        )
    out: dict[str, dict[str, str]] = {}
    for port, paths in funnel.items():
        if port not in FUNNEL_PORTS:
            raise DeclarationError(
                f"{path}: port {port!r} - Funnel serves only {', '.join(sorted(FUNNEL_PORTS))}"
            )
        if not isinstance(paths, dict) or not paths:
            raise DeclarationError(f"{path}: port {port} needs at least one path")
        for p, target in paths.items():
            if not PATH.fullmatch(p):
                raise DeclarationError(f"{path}: :{port} path {p!r} must start with /")
            if not isinstance(target, str) or not TARGET.fullmatch(target):
                raise DeclarationError(
                    f"{path}: :{port}{p} target {target!r} must be http://127.0.0.1:<port>[/path]"
                )
        out[port] = dict(paths)
    return out


def _port(key: str) -> str:
    return key.rpartition(":")[2]


def public(cfg: dict) -> dict[str, dict[str, str]]:
    """{port: {path: target}} that Funnel serves in a live serve config.

    A Funnel port with no handler maps to {}; a handler that is not a proxy
    (text, a file) shows as "(not a proxy)".
    """
    out: dict[str, dict[str, str]] = {}
    web = cfg.get("Web") or {}
    for key, on in (cfg.get("AllowFunnel") or {}).items():
        if not on:
            continue
        handlers = (web.get(key) or {}).get("Handlers") or {}
        out.setdefault(_port(key), {}).update(
            {p: h.get("Proxy") or "(not a proxy)" for p, h in handlers.items()}
        )
    return out


def _handlers(web: dict, port: str) -> dict[str, str]:
    return {
        p: h.get("Proxy") or "(not a proxy)"
        for key, w in web.items()
        if _port(key) == port
        for p, h in ((w or {}).get("Handlers") or {}).items()
    }


def findings(cfg: dict, declared: dict[str, dict[str, str]]) -> list[str]:
    """One line per way the live Funnel differs from the declaration."""
    live = public(cfg)
    web = cfg.get("Web") or {}
    lines = []
    for port in sorted(set(live) | set(declared), key=int):
        want, have = declared.get(port, {}), live.get(port)
        if have is None:
            served = _handlers(web, port)
            state = "Funnel is off (tailnet only)" if served else "not served"
            lines.append(f"  tailscale funnel :{port}: declared public, but {state}")
            for p in sorted(want):
                if p not in served:
                    lines.append(
                        f"  tailscale funnel :{port}{p}: declared, but not served"
                    )
                elif served[p] != want[p]:
                    lines.append(
                        f"  tailscale funnel :{port}{p} -> {served[p]}: declared -> {want[p]}"
                    )
            continue
        if not have and not want:
            lines.append(f"  tailscale funnel :{port}: PUBLIC and not declared")
        for p in sorted(set(have) | set(want)):
            if p not in want:
                lines.append(
                    f"  tailscale funnel :{port}{p} -> {have[p]}: PUBLIC and not declared"
                )
            elif p not in have:
                lines.append(f"  tailscale funnel :{port}{p}: declared, but not served")
            elif have[p] != want[p]:
                lines.append(
                    f"  tailscale funnel :{port}{p} -> {have[p]}: PUBLIC, but declared -> {want[p]}"
                )
    return lines


def summary(cfg: dict) -> str:
    live = public(cfg)
    paths = [
        f":{port}{p}" for port in sorted(live, key=int) for p in sorted(live[port])
    ]
    return "  tailscale funnel: public paths " + (", ".join(paths) or "none")


def plan(cfg: dict, name: str, declared: dict[str, dict[str, str]]) -> dict:
    """The serve config with exactly the declared Funnel, everything else kept.

    A declared port gets its whole listener from the declaration: HTTPS, the
    declared handlers and no others (every handler on a Funnel port is public),
    and Funnel on. Funnel goes off on every other key; those ports stay served,
    tailnet-only. Keys this module does not know (Services, Foreground, ...)
    pass through as they are.
    """
    new = copy.deepcopy(cfg) if cfg else {}
    allow = {}
    for port, paths in declared.items():
        key = f"{name}:{port}"
        new.setdefault("TCP", {})[port] = {"HTTPS": True}
        new.setdefault("Web", {})[key] = {
            "Handlers": {p: {"Proxy": t} for p, t in sorted(paths.items())}
        }
        allow[key] = True
    if allow:
        new["AllowFunnel"] = allow
    else:
        new.pop("AllowFunnel", None)
    return new


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float):
        super().__init__(LOCALAPI_HOST, timeout=timeout)
        self._path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self._path)


class LocalAPI:
    """tailscaled's LocalAPI over its unix socket (what the tailscale CLI uses)."""

    def __init__(self, path: str = DEFAULT_SOCKET, timeout: float = 15.0):
        self.path, self.timeout = path, timeout

    def _call(self, method: str, url: str, body: bytes | None = None, headers=None):
        conn = _UnixConnection(self.path, self.timeout)
        try:
            conn.request(method, url, body=body, headers=headers or {})
            r = conn.getresponse()
            return r.status, r.getheader("Etag", ""), r.read()
        except OSError as e:
            raise LocalAPIError(f"tailscaled at {self.path}: {e}") from e
        finally:
            conn.close()

    def serve_config(self) -> tuple[dict, str]:
        status, etag, body = self._call("GET", "/localapi/v0/serve-config")
        if status != 200:
            raise LocalAPIError(
                f"reading the serve config: HTTP {status} {body[:200]!r}"
            )
        return json.loads(body or b"null") or {}, etag

    def set_serve_config(self, cfg: dict, etag: str) -> None:
        status, _, body = self._call(
            "POST",
            "/localapi/v0/serve-config",
            body=json.dumps(cfg).encode(),
            headers={"If-Match": etag, "Content-Type": "application/json"},
        )
        if status == 412:
            raise ETagMismatch("the serve config changed since it was read")
        if status != 200:
            raise LocalAPIError(
                f"writing the serve config: HTTP {status} {body[:200]!r}"
            )

    def dns_name(self) -> str:
        status, _, body = self._call("GET", "/localapi/v0/status?peers=false")
        if status != 200:
            raise LocalAPIError(f"reading the node status: HTTP {status}")
        name = (
            ((json.loads(body).get("Self") or {}).get("DNSName") or "")
            .rstrip(".")
            .lower()
        )
        if not NAME.fullmatch(name):
            raise LocalAPIError("the node has no tailnet name (logged out?)")
        return name


def _save(backup_dir: Path, cfg: dict) -> Path:
    backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(backup_dir, 0o700)
    stamp = datetime.datetime.now(datetime.UTC).strftime("%Y%m%dT%H%M%S%fZ")
    path = backup_dir / f"serve-config-{stamp}.json"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(cfg, f, indent=1, sort_keys=True)
        f.write("\n")
    return path


def _changes(before: dict, after: dict) -> list[str]:
    was, now = public(before), public(after)
    lines = []
    for port in sorted(set(was) | set(now), key=int):
        a, b = was.get(port, {}), now.get(port, {})
        for p in sorted(set(a) | set(b)):
            if p not in b:
                lines.append(f"  - :{port}{p} -> {a[p]} (no longer public)")
            elif p not in a:
                lines.append(f"  + :{port}{p} -> {b[p]}")
            elif a[p] != b[p]:
                lines.append(f"  ~ :{port}{p} -> {b[p]} (was {a[p]})")
    kept = sum(1 for k in (after.get("TCP") or {}) if k not in now)
    lines.append(f"  tailnet-only ports kept as they were: {kept}")
    return lines


def _shown(path: str) -> str:
    try:
        return str(Path(path).resolve().relative_to(REPO))
    except ValueError:
        return path


def cmd_check(api: LocalAPI, declared, args) -> int:
    cfg, _ = api.serve_config()
    lines = findings(cfg, declared)
    print("\n".join([*lines, summary(cfg)]))
    if lines:
        print(
            f"  tailscale funnel: differs from {_shown(args.declaration)}; apply it with: {APPLY_HINT}"
        )
        return 1
    print(f"  tailscale funnel: as declared in {_shown(args.declaration)}")
    return 0


def cmd_plan(api: LocalAPI, declared, _args) -> int:
    cfg, _ = api.serve_config()
    new = plan(cfg, api.dns_name(), declared)
    if new == cfg:
        print("funnel: live config is already as declared; an apply writes nothing")
        print(summary(cfg))
        return 0
    print("funnel: an apply would write the serve config once:")
    print("\n".join(_changes(cfg, new)))
    print(summary(new))
    return 0


def cmd_apply(api: LocalAPI, declared, args) -> int:
    for _ in range(3):
        cfg, etag = api.serve_config()
        new = plan(cfg, api.dns_name(), declared)
        if new == cfg:
            print("funnel: already as declared; nothing written")
            break
        saved = _save(Path(args.backup_dir), cfg)
        try:
            api.set_serve_config(new, etag)
        except ETagMismatch:
            print(
                "funnel: the serve config changed while applying; reading it again",
                file=sys.stderr,
            )
            continue
        print("funnel: wrote the serve config once:")
        print("\n".join(_changes(cfg, new)))
        print(f"funnel: previous config saved to {saved}")
        print(
            f"funnel: undo: sudo bash /srv/lifekit-stack/scripts/funnel/install-funnel.sh --restore {saved}"
        )
        break
    else:
        print(
            "funnel: the serve config kept changing; nothing applied", file=sys.stderr
        )
        return 1
    cfg, _ = api.serve_config()
    lines = findings(cfg, declared)
    print("\n".join([*lines, summary(cfg)]))
    return 1 if lines else 0


def cmd_restore(api: LocalAPI, _declared, args) -> int:
    try:
        saved = json.loads(Path(args.file).read_text())
    except (OSError, ValueError) as e:
        print(f"funnel: cannot read {args.file}: {e}", file=sys.stderr)
        return 1
    if not isinstance(saved, dict):
        print(f"funnel: {args.file} is not a serve config", file=sys.stderr)
        return 1
    for _ in range(3):
        cfg, etag = api.serve_config()
        try:
            api.set_serve_config(saved, etag)
        except ETagMismatch:
            continue
        print(f"funnel: restored the serve config from {args.file}:")
        print("\n".join(_changes(cfg, saved)))
        print(summary(api.serve_config()[0]))
        return 0
    print("funnel: the serve config kept changing; nothing restored", file=sys.stderr)
    return 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("command", choices=["check", "plan", "apply", "restore"])
    ap.add_argument("file", nargs="?", help="restore: the saved config to put back")
    ap.add_argument("--declaration", required=True)
    ap.add_argument(
        "--socket", default=os.environ.get("TAILSCALED_SOCKET", DEFAULT_SOCKET)
    )
    ap.add_argument("--backup-dir", default="/var/lib/lifekit/funnel")
    args = ap.parse_args(argv)
    if args.command == "restore" and not args.file:
        ap.error("restore needs the saved config file")
    declared = None
    if args.command != "restore":
        try:
            declared = load_declaration(Path(args.declaration))
        except DeclarationError as e:
            print(f"funnel: {e}; nothing applied", file=sys.stderr)
            return 2
    api = LocalAPI(args.socket)
    run = {
        "check": cmd_check,
        "plan": cmd_plan,
        "apply": cmd_apply,
        "restore": cmd_restore,
    }
    try:
        return run[args.command](api, declared, args)
    except (LocalAPIError, ValueError) as e:
        print(f"funnel: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
