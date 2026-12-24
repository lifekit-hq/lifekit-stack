"""memory-mcp's read side: search and read of the vault's knowledge pages.

Everything here reads; nothing writes. The vault is mounted read-only, and the
readable set is a fixed list of knowledge pages (an allowlist, not a denylist):
the root pages and the four knowledge folders. Agents' daily notes, archive,
audits, sources, the inbox page, bin and .git are never reachable, whatever
path a caller sends.
"""

from __future__ import annotations

import os
from pathlib import Path

ROOT_PAGES = ("CORE.md", "index.md", "log.md", "README.md")
FOLDERS = ("domains", "concepts", "system", "projects")
# The vault's own page cap is 24 KiB; this leaves room for a longer log.md and
# keeps one reply small enough for a chat app's side panel.
MAX_READ = 60_000
MAX_HITS = 20
SNIPPET = 200
MAX_QUERY = 200


def vault_root() -> Path:
    return Path(os.environ.get("MEMORY_VAULT") or "/vault").resolve()


def readable(root: Path, rel: Path) -> bool:
    """True when `rel` names a knowledge page that is a real file inside the vault."""
    if rel.suffix != ".md" or rel.is_absolute() or ".." in rel.parts:
        return False
    if len(rel.parts) == 1:
        if rel.name not in ROOT_PAGES:
            return False
    elif rel.parts[0] not in FOLDERS:
        return False
    if any(part.startswith(".") for part in rel.parts):
        return False
    target = root / rel
    # resolve() follows links: a link out of the vault, or into a closed
    # folder, must not read.
    try:
        real = target.resolve(strict=True)
        inside = real.relative_to(root)
    except (OSError, ValueError):
        return False
    return real.is_file() and (
        len(inside.parts) == 1
        and inside.name in ROOT_PAGES
        or inside.parts[0] in FOLDERS
    )


def pages(root: Path) -> list[Path]:
    """Every readable page, relative to the vault, sorted."""
    found = [Path(n) for n in ROOT_PAGES]
    for folder in FOLDERS:
        base = root / folder
        if base.is_dir():
            found += [p.relative_to(root) for p in base.rglob("*.md")]
    return sorted(p for p in found if readable(root, p))


def read_page(path: str) -> str:
    root = vault_root()
    rel = Path(path.strip())
    if not path.strip() or not readable(root, rel):
        raise LookupError("no such page; use a path from vault_search or index.md")
    text = (root / rel).read_text(encoding="utf-8", errors="replace")
    if len(text) > MAX_READ:
        text = text[:MAX_READ] + "\n[truncated]\n"
    return text


def search(query: str, limit: int = 10) -> list[dict[str, object]]:
    """Pages holding every word of the query, best first: a path hit counts more
    than a body hit, then the number of body matches. One snippet per page."""
    words = query.lower().split()
    if not words or len(words) > 8 or len(query) > MAX_QUERY:
        raise ValueError(f"give one to eight words, at most {MAX_QUERY} characters")
    limit = max(1, min(limit, MAX_HITS))
    root = vault_root()
    hits = []
    for rel in pages(root):
        text = (root / rel).read_text(encoding="utf-8", errors="replace")
        low = text.lower()
        if not all(w in low or w in str(rel).lower() for w in words):
            continue
        score = sum(low.count(w) for w in words) + 25 * sum(
            w in str(rel).lower() for w in words
        )
        line_no, snippet = 1, ""
        for i, line in enumerate(text.splitlines(), 1):
            if any(w in line.lower() for w in words):
                line_no, snippet = i, " ".join(line.split())[:SNIPPET]
                break
        hits.append(
            {"path": str(rel), "line": line_no, "snippet": snippet, "score": score}
        )
    hits.sort(key=lambda h: (-int(h["score"]), str(h["path"])))
    return [{k: v for k, v in h.items() if k != "score"} for h in hits[:limit]]
