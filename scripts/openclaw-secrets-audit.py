#!/usr/bin/env python3
"""Verdict for the deploy's secrets audit: `openclaw secrets audit --allow-exec --json` on stdin.

Prints one line per finding, marked `accepted` or `NOT ACCEPTED`, and exits 0
only when every finding is one of ACCEPTED below; scripts/deploy-openclaw.sh
turns exit 1 into fail_later. Exit 2: stdin holds no audit report.

The audit itself exits 0 on plaintext findings, so while the deploy only ran it
as a report a removed plaintext profile could come back unseen: anthropic:default
was removed from the agent stores on 2026-09-30, was back by 2026-10-22, and
two more copies (claude-cli:default, anthropic:cli-default) joined it by
2026-12-16 (docs/secrets-runbook.md "Gate"). ACCEPTED is that section's list of
what remains; a finding off it fails the deploy, so the list and the box cannot
drift apart again.

A finding is matched on its code, its file relative to OpenClaw's state dir and
either its exact jsonPath or, for an OAuth profile named after its account, its
provider: the account id is personal and stays out of this public repository.
The same account id is masked in the printed lines.

With --state-dir (OpenClaw's state dir on the host) it also reads every auth
store and the SQLite copies kept beside each, OpenClaw's own migration copies
included (`openclaw-agent.sqlite.<anything>`, `openclaw.sqlite.<anything>`).
A credential no live store holds any more is a finding, judged against
ACCEPTED like the audit's own:
- BACKUP_RESIDUE: a copy's row holds it, as a profile's `key` or `token` or as
  the `apiKey` the anthropic plugin caches with its model list;
- FREED_RESIDUE: a store's or copy's unused space holds it whole. SQLite does
  not clear the space a rewritten or deleted row leaves; VACUUM does.
The audit reads only the live stores' rows: the Claude token removed from the
Finance and Kit stores on 2026-12-21 stayed in 12 migration copies and in the
unused space of both live stores, which the nightly off-box set carried on
(docs/secrets-runbook.md "Purge"). A credential a live store still holds is not
a finding in its copies: they expose nothing that store does not. OAuth
`access` and `refresh` values are left out: they change on every refresh, so an
older copy differs from the live store without holding a removed sign-in.
Exit 2 also when a store or copy cannot be read, since nothing can be judged
then.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
from pathlib import Path
from urllib.parse import quote

STATE_DIR = "/home/node/.openclaw/"

# Each entry: what it matches, then why it stays (shown in the deploy log).
ACCEPTED = (
    {
        "code": "PLAINTEXT_FOUND",
        "file": "state/openclaw.sqlite",
        "jsonPath": "profiles.anthropic:setup-token.token",
        "why": "shared-store setup token; OpenClaw cannot point the shared store at a SecretRef yet (#815)",
    },
    {
        "code": "LEGACY_RESIDUE",
        "file": "state/openclaw.sqlite",
        "provider": "openai",
        "why": "Codex OAuth sign-in's legacy row; OAuth credentials are outside SecretRef migration",
    },
)

# An address in a profile id (openai:<email>); a field suffix after it is masked too.
ADDRESS = re.compile(r"[^\s:\"/]+@[^\s\"/]+")


def mask(text: str) -> str:
    return ADDRESS.sub("<account>", text)


def relative(path: str) -> str:
    return path[len(STATE_DIR) :] if path.startswith(STATE_DIR) else path


def accepted_by(finding: dict) -> dict | None:
    file = relative(str(finding.get("file", "")))
    for entry in ACCEPTED:
        if entry["code"] != finding.get("code") or entry["file"] != file:
            continue
        if "jsonPath" in entry and entry["jsonPath"] != finding.get("jsonPath"):
            continue
        if "provider" in entry and entry["provider"] != finding.get("provider"):
            continue
        return entry
    return None


def read_report(raw: str) -> dict | None:
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if isinstance(obj, dict) and isinstance(obj.get("findings"), list):
        return obj
    return None


# Where the auth stores sit, relative to the state dir, and their file name. A
# copy is any file beside a store named after it plus a suffix.
STORE_COPIES = (
    ("state", "openclaw.sqlite"),
    ("agents/*/agent", "openclaw-agent.sqlite"),
)
# SQLite's own side files of a store or a copy; they are read with their database.
SIDE_FILES = ("-wal", "-shm", "-journal")
# A profile's static credential. OAuth access/refresh are left out (docstring).
PROFILE_FIELDS = ("key", "token")
# The anthropic plugin caches its model list with the key it resolved for each
# provider ($.providers.<provider>.apiKey), so a store's cache holds a copy too.
CACHE_FIELDS = ("apiKey",)
# The tables those values live in: their pages, and the database's free pages,
# are what the unused-space scan reads.
CREDENTIAL_TABLES = ("auth_profile_store", "config_machine_state", "cache_entries")
# What a credential looks like: a sentinel such as a provider's placeholder
# name (letters and hyphens) is not one.
CREDENTIAL = re.compile(r"(?=.*[0-9])(?=.*[A-Za-z])[A-Za-z0-9._~+/=-]{16,}")
# A profile credential or a cached apiKey as OpenClaw writes it, in raw bytes.
# The profile form needs its type and provider first, as OpenClaw orders them:
# a bare "key" or "token" in these pages is mostly a plugin's state key or a
# paired device's token. A value cut short by a later write has no closing
# quote and is not matched: what is left of it is no longer a credential.
# Store._read checks every credential its rows hold against this pattern, so a
# change in how OpenClaw writes them stops the gate instead of hiding residue.
STORED_VALUE = re.compile(
    rb'"type":"(?:api_key|token)","provider":"[^"]{1,80}","(key|token)":"([A-Za-z0-9._~+/=-]{16,})"'
    rb'|"(apiKey)"\s*:\s*"([A-Za-z0-9._~+/=-]{16,})"'
)


def stored_values(data: bytes):
    """-> (field, value) for each credential STORED_VALUE finds in raw bytes."""
    for m in STORED_VALUE.finditer(data):
        field, value = (
            (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        )
        if CREDENTIAL.fullmatch(value.decode()):
            yield field.decode(), value


class Unreadable(Exception):
    pass


class Gone(Exception):
    """A copy removed between listing and reading, as OpenClaw does with its .seal files."""


def digest(value: bytes | str) -> str:
    return hashlib.sha256(
        value.encode() if isinstance(value, str) else value
    ).hexdigest()


def cache_values(node: object, path: str):
    if isinstance(node, dict):
        for name, value in node.items():
            if (
                name in CACHE_FIELDS
                and isinstance(value, str)
                and CREDENTIAL.fullmatch(value)
            ):
                yield f"{path}.{name}", value
            else:
                yield from cache_values(value, f"{path}.{name}")
    elif isinstance(node, list):
        for value in node:
            yield from cache_values(value, f"{path}[]")


class Store:
    """One auth store or copy: its credentials by place, and what its unused space holds."""

    def __init__(self, path: Path, live: bool):
        self.path = path
        self.held: dict[
            str, str
        ] = {}  # place (profiles.<id>.<field>, cache.<...>) -> sha256
        self.freed: list[
            tuple[str, int, str]
        ] = []  # (field, page, sha256) only in unused space
        if not live and not path.exists():
            raise Gone(path)
        if not os.access(path, os.R_OK):
            raise Unreadable(f"{path}: not readable")
        # A copy without its own -wal never changes: immutable reads it with no lock
        # and no -shm written beside it. A live store, or a copy with a -wal (a
        # hand-made copy of a database in use), needs a normal read-only open, which
        # replays the WAL; immutable would skip the newest pages.
        has_wal = path.with_name(path.name + "-wal").exists()
        uri = f"file:{quote(str(path))}?mode=ro"
        if not live and not has_wal:
            uri += "&immutable=1"
        try:
            db = sqlite3.connect(uri, uri=True, timeout=30)
            try:
                self.sqlite = self._read(db)
            finally:
                db.close()
        except (sqlite3.DatabaseError, OSError) as exc:
            if not live and not path.exists():
                raise Gone(path) from exc
            if not live and "not a database" in str(exc):
                self.sqlite = False
                return
            raise Unreadable(f"{path}: {exc}") from exc

    def _read(self, db: sqlite3.Connection) -> bool:
        tables = {
            r[0]
            for r in db.execute("select name from sqlite_master where type='table'")
        }
        texts: list[str] = []
        profile_rows: list[str] = []
        if "auth_profile_store" in tables:
            profile_rows += [
                r[0] for r in db.execute("select store_json from auth_profile_store")
            ]
        if "config_machine_state" in tables:
            for key, text in db.execute(
                "select state_key, value_json from config_machine_state"
            ):
                texts.append(text)
                if key == "authProfiles.store":
                    profile_rows.append(text)
        texts += profile_rows
        for text in profile_rows:
            try:
                profiles = json.loads(text).get("profiles") or {}
            except (json.JSONDecodeError, TypeError, AttributeError) as exc:
                raise Unreadable(f"{self.path}: an auth store row is not JSON") from exc
            for pid, profile in profiles.items():
                for field in PROFILE_FIELDS:
                    value = profile.get(field) if isinstance(profile, dict) else None
                    if isinstance(value, str) and CREDENTIAL.fullmatch(value):
                        self.held[f"profiles.{pid}.{field}"] = digest(value)
        if "cache_entries" in tables:
            for scope, key, text in db.execute(
                "select scope, key, value_json from cache_entries where value_json is not null"
            ):
                texts.append(text)
                try:
                    node = json.loads(text)
                except json.JSONDecodeError:
                    continue
                for place, value in cache_values(node, f"cache.{scope}.{key}"):
                    self.held[place] = digest(value)
        in_rows = {
            digest(value)
            for text in texts
            if isinstance(text, str)
            for _, value in stored_values(text.encode())
        }
        if not set(self.held.values()) <= in_rows:
            raise Unreadable(
                f"{self.path}: a credential is written in a form STORED_VALUE does not match,"
                " so its unused space cannot be judged"
            )
        self._scan_unused(db, tables, in_rows)
        return True

    def _scan_unused(
        self, db: sqlite3.Connection, tables: set[str], in_rows: set[str]
    ) -> None:
        """Values in the credential tables' pages or on free pages that no row of this file holds.

        SQLite reuses freed space without clearing it, so a removed profile's JSON stays
        in its old page until something overwrites it; deleting copies does not reach it.
        """
        page_size = db.execute("pragma page_size").fetchone()[0]
        pages: set[int] = set()
        for name in CREDENTIAL_TABLES:
            if name in tables:
                pages.update(
                    r[0]
                    for r in db.execute(
                        "select pageno from dbstat where name = ?", (name,)
                    )
                )
        with open(self.path, "rb") as fh:
            header = fh.read(100)
            trunk = int.from_bytes(header[32:36], "big")
            while trunk:
                pages.add(trunk)
                fh.seek((trunk - 1) * page_size)
                page = fh.read(page_size)
                count = int.from_bytes(page[4:8], "big")
                pages.update(
                    int.from_bytes(page[8 + 4 * i : 12 + 4 * i], "big")
                    for i in range(count)
                )
                trunk = int.from_bytes(page[:4], "big")
            seen: set[str] = set()
            for number in sorted(pages):
                fh.seek((number - 1) * page_size)
                for field, raw in stored_values(fh.read(page_size)):
                    value = digest(raw)
                    if value not in in_rows and value not in seen:
                        seen.add(value)
                        self.freed.append((field, number, value))


def store_findings(state_dir: Path) -> tuple[list[dict], int, int, list[str]]:
    """-> (findings, live stores read, copies read, copies that are no SQLite file).

    A credential counts as removed when no live store holds it: a copy of one a live
    store still holds exposes nothing that store does not.
    """
    if not state_dir.is_dir():
        raise Unreadable(f"{state_dir}: no such directory")
    lives: list[tuple[str, Store]] = []
    copies: list[tuple[str, Store]] = []
    skipped: list[str] = []
    for folder, live_name in STORE_COPIES:
        for live in sorted(state_dir.glob(f"{folder}/{live_name}")):
            lives.append(
                (live.relative_to(state_dir).as_posix(), Store(live, live=True))
            )
        for copy in sorted(state_dir.glob(f"{folder}/{live_name}.*")):
            if not copy.is_file() or copy.name.endswith(SIDE_FILES):
                continue
            rel = copy.relative_to(state_dir).as_posix()
            try:
                store = Store(copy, live=False)
            except Gone:
                continue
            if store.sqlite:
                copies.append((rel, store))
            else:
                skipped.append(rel)
    live_values = {value for _, store in lives for value in store.held.values()}
    findings: list[dict] = []
    for rel, store in copies:
        for place, value in sorted(store.held.items()):
            if value not in live_values:
                findings.append(
                    {"code": "BACKUP_RESIDUE", "file": rel, "jsonPath": place}
                )
    for rel, store in sorted(lives + copies, key=lambda pair: pair[0]):
        for field, page, value in store.freed:
            if value not in live_values:
                findings.append(
                    {
                        "code": "FREED_RESIDUE",
                        "file": rel,
                        "jsonPath": f"unused space.page {page}.{field}",
                    }
                )
    return findings, len(lives), len(copies), skipped


def judge(findings: list[dict]) -> int:
    rejected = 0
    for finding in findings:
        entry = accepted_by(finding)
        where = mask(
            f"{relative(str(finding.get('file', '')))}:{finding.get('jsonPath', '')}"
        )
        line = f"- [{finding.get('code')}] {where}"
        if entry:
            print(f"{line} accepted: {entry['why']}")
        else:
            rejected += 1
            print(f"{line} NOT ACCEPTED")
    return rejected


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--state-dir",
        type=Path,
        help="OpenClaw's state dir on the host: also judge the auth stores' copies",
    )
    args = parser.parse_args(argv)
    report = read_report(sys.stdin.read())
    if report is None:
        print("secrets audit: no audit report on stdin")
        return 2
    rejected = judge(report["findings"])
    print(
        f"secrets audit: {len(report['findings'])} finding(s), {rejected} not accepted"
        f" (status {report.get('status')})"
    )
    if args.state_dir is None:
        return 1 if rejected else 0
    try:
        residue, lives, copies, skipped = store_findings(args.state_dir)
    except Unreadable as exc:
        print(f"auth stores: not judged, {mask(str(exc))}")
        return 2
    for rel in skipped:
        print(f"- {rel}: no SQLite database, not read")
    residue_rejected = judge(residue)
    print(
        f"auth stores: {lives} live and {copies} copies read, {len(residue)} credential(s)"
        f" no live store holds, {residue_rejected} not accepted"
    )
    return 1 if rejected or residue_rejected else 0


if __name__ == "__main__":
    sys.exit(main())
