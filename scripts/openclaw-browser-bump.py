#!/usr/bin/env python3
"""Pick the browser container's next Chromium image once it has been public 7 days.

Usage: openclaw-browser-bump.py [--compose PATH] [--min-age-days N] [--now ISO] [--write]

Reads the pinned `ghcr.io/browserless/chromium:vX.Y.Z@sha256:...` from the
OpenClaw compose file and picks the newest registry tag `vX.Y.Z` above it that
has been public for at least --min-age-days (7). It prints why each newer tag is
held on stderr. When a tag qualifies it prints `from=`, `tag=`, `digest=`,
`public-since=` and `release-url=` lines on stdout (the bump workflow appends
them to GITHUB_OUTPUT), and with --write it puts the tag and its index digest in
the image line. Read-only otherwise; exits 1 when the registry or GitHub cannot
be read and 2 when the compose file holds no single pin.

Why not Dependabot: its cooldown dates a Docker tag only on Docker Hub
(`tag_last_pushed`) and proposes the tag at once anywhere else ("No verified
registry publication date source for ghcr.io; skipping cooldown"). Browserless
publishes this image to ghcr.io only. The registry API carries no push time;
GitHub's packages API does, but reads only with a personal access token
(classic), not a workflow's or an app's token.

Public since: the later of two readings, and a tag missing either is held,
never proposed.
1. GitHub's publish time for the upstream release with the same tag
   (browserless/browserless). GitHub sets it, so it cannot be backdated, and a
   tag pushed without a published release has no date at all.
2. The newest build time (`created`) of the index's platform images. It ties
   the date to the digest being pinned: a tag pushed again with a fresh build
   waits again. The deploy's age check (openclaw-browser-image-age.sh) reads
   the same build time.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
COMPOSE = REPO / "compose/openclaw/docker-compose.yml"

IMAGE = "browserless/chromium"
SOURCE = "browserless/browserless"
REGISTRY = os.environ.get("BROWSER_BUMP_REGISTRY", "https://ghcr.io")
GITHUB_API = os.environ.get("BROWSER_BUMP_GITHUB_API", "https://api.github.com")

PIN = re.compile(
    r"(?P<lead>^[ \t]*image:[ \t]*ghcr\.io/browserless/chromium:)"
    r"(?P<tag>v\d+\.\d+\.\d+)@(?P<digest>sha256:[0-9a-f]{64})[ \t]*$",
    re.M,
)
TAG = re.compile(r"v(\d+)\.(\d+)\.(\d+)")
INDEX_TYPES = (
    "application/vnd.oci.image.index.v1+json,"
    " application/vnd.docker.distribution.manifest.list.v2+json"
)
MANIFEST_TYPES = (
    "application/vnd.oci.image.manifest.v1+json,"
    " application/vnd.docker.distribution.manifest.v2+json"
)
TIMEOUT_S = 30
MAX_PAGES = 20


class Unreadable(Exception):
    pass


def version(tag: str) -> tuple[int, int, int]:
    m = TAG.fullmatch(tag)
    assert m, tag
    return int(m[1]), int(m[2]), int(m[3])


def timestamp(text: str) -> dt.datetime:
    # Registries write nanoseconds; datetime holds microseconds.
    text = re.sub(r"(\.\d{6})\d+", r"\1", text.strip()).replace("Z", "+00:00")
    stamp = dt.datetime.fromisoformat(text)
    if stamp.tzinfo is None:
        raise ValueError(f"no time zone in {text!r}")
    return stamp.astimezone(dt.timezone.utc)


def iso(stamp: dt.datetime) -> str:
    return stamp.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def held_until(since: dt.datetime, wait: dt.timedelta) -> str:
    # Rounded up to the second: the tag is still held at the truncated time.
    until = since + wait
    if until.microsecond:
        until += dt.timedelta(seconds=1)
    return iso(until)


def get(url: str, headers: dict[str, str], token: str | None = None):
    request = urllib.request.Request(url, headers=headers)
    if token:
        # ghcr.io answers a blob read with a redirect to its storage host; the
        # token is ghcr.io's alone and stays off that second request.
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()
    except (urllib.error.URLError, TimeoutError) as e:
        raise Unreadable(f"{url}: {e}") from e


def get_ok(url: str, headers: dict[str, str], token: str | None = None):
    status, response_headers, body = get(url, headers, token)
    if status != 200:
        raise Unreadable(f"{url}: HTTP {status}")
    return response_headers, body


def next_page(headers, base: str) -> str | None:
    m = re.search(r'<([^>]+)>;\s*rel="next"', headers.get("Link") or "")
    return urllib.parse.urljoin(base, m[1]) if m else None


class Registry:
    def __init__(self) -> None:
        _, body = get_ok(
            f"{REGISTRY}/token?scope=repository:{IMAGE}:pull&service=ghcr.io", {}
        )
        self.token = json.loads(body)["token"]

    def tags(self) -> list[str]:
        url: str | None = f"{REGISTRY}/v2/{IMAGE}/tags/list?n=1000"
        found: list[str] = []
        for _ in range(MAX_PAGES):
            if url is None:
                return found
            headers, body = get_ok(url, {}, self.token)
            found += json.loads(body).get("tags") or []
            url = next_page(headers, url)
        raise Unreadable(f"more than {MAX_PAGES} pages of tags")

    def index(self, tag: str) -> tuple[str, dict]:
        headers, body = get_ok(
            f"{REGISTRY}/v2/{IMAGE}/manifests/{tag}",
            {"Accept": INDEX_TYPES},
            self.token,
        )
        digest = "sha256:" + hashlib.sha256(body).hexdigest()
        served = headers.get("Docker-Content-Digest")
        if served != digest:
            raise Unreadable(
                f"{tag}: index digest {served} does not match its body ({digest})"
            )
        index = json.loads(body)
        if "manifests" not in index:
            raise Unreadable(f"{tag} is a single-platform manifest, not an index")
        return digest, index

    def built(self, index: dict, tag: str) -> dt.datetime:
        stamps = []
        for entry in index["manifests"]:
            # Build attestations sit in the index as platform unknown/unknown.
            if (entry.get("platform") or {}).get("os") in (None, "unknown"):
                continue
            _, body = get_ok(
                f"{REGISTRY}/v2/{IMAGE}/manifests/{entry['digest']}",
                {"Accept": MANIFEST_TYPES},
                self.token,
            )
            config = json.loads(body)["config"]["digest"]
            _, body = get_ok(f"{REGISTRY}/v2/{IMAGE}/blobs/{config}", {}, self.token)
            stamps.append(timestamp(json.loads(body)["created"]))
        if not stamps:
            raise Unreadable(f"{tag}: the index names no platform image")
        return max(stamps)


def releases() -> dict[str, dict]:
    headers = {"Accept": "application/vnd.github+json"}
    token = os.environ.get("GITHUB_TOKEN")
    url: str | None = f"{GITHUB_API}/repos/{SOURCE}/releases?per_page=100"
    found: dict[str, dict] = {}
    for _ in range(MAX_PAGES):
        if url is None:
            return found
        response_headers, body = get_ok(url, headers, token)
        for release in json.loads(body):
            found[release["tag_name"]] = release
        url = next_page(response_headers, url)
    raise Unreadable(f"more than {MAX_PAGES} pages of releases")


def pick(pinned: str, now: dt.datetime, wait: dt.timedelta) -> dict | None:
    registry = Registry()
    newer = sorted(
        (
            t
            for t in registry.tags()
            if TAG.fullmatch(t) and version(t) > version(pinned)
        ),
        key=version,
        reverse=True,
    )
    if not newer:
        print(f"{pinned} is pinned and no newer vX.Y.Z tag exists", file=sys.stderr)
        return None
    published = releases()
    for tag in newer:
        release = published.get(tag)
        if release is None or release.get("draft") or release.get("prerelease"):
            print(
                f"{tag}: held, no published release in {SOURCE} dates it",
                file=sys.stderr,
            )
            continue
        released = timestamp(release["published_at"])
        if released > now - wait:
            print(
                f"{tag}: held until {held_until(released, wait)}"
                f" (released {iso(released)})",
                file=sys.stderr,
            )
            continue
        digest, index = registry.index(tag)
        built = registry.built(index, tag)
        since = max(released, built)
        if since > now - wait:
            print(
                f"{tag}: held until {held_until(since, wait)}"
                f" (released {iso(released)}, built {iso(built)})",
                file=sys.stderr,
            )
            continue
        print(
            f"{tag}: public since {iso(since)} (released {iso(released)},"
            f" built {iso(built)}); proposing it over {pinned}",
            file=sys.stderr,
        )
        return {
            "from": pinned,
            "tag": tag,
            "digest": digest,
            "public-since": iso(since),
            "release-url": release.get("html_url") or "",
        }
    print(f"{pinned} stays: no newer tag has been public long enough", file=sys.stderr)
    return None


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--compose", type=Path, default=COMPOSE)
    parser.add_argument("--min-age-days", type=int, default=7)
    parser.add_argument("--now", type=timestamp, default=None)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args(argv)

    text = args.compose.read_text()
    pins = list(PIN.finditer(text))
    if len(pins) != 1:
        print(
            f"{args.compose}: {len(pins)} browserless/chromium pins, expected 1",
            file=sys.stderr,
        )
        return 2
    pin = pins[0]
    now = args.now or dt.datetime.now(dt.timezone.utc)
    try:
        chosen = pick(pin["tag"], now, dt.timedelta(days=args.min_age_days))
    except (Unreadable, ValueError, KeyError, TypeError) as e:
        print(f"cannot read the browser image's tags or dates: {e}", file=sys.stderr)
        return 1
    if chosen is None:
        return 0
    for key, value in chosen.items():
        print(f"{key}={value}")
    if args.write:
        line = f"{pin['lead']}{chosen['tag']}@{chosen['digest']}"
        args.compose.write_text(text[: pin.start()] + line + text[pin.end() :])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
