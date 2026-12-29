#!/usr/bin/env python3
"""Hear and see a video: what is said, and a still every few seconds.

    watch.py <instagram link | youtube link or id | saved video file>

An Instagram reel is downloaded direct (no sign-in, no PC) with the pinned
yt-dlp. A YouTube link is answered with its captions through the PC tunnel,
exactly as transcript.py does (YouTube refuses this host), and has no frames.
A saved video file, such as a Telegram video, is read where it lies and kept.

Speech is ffmpeg to whisper (media.py). Frames are one still every 5 s, at most
12, 512 px wide, written under WATCH_DIR so the agent's file tools can open
them; each run deletes frames older than a day. A download is deleted at once.
Videos over 15 minutes or 100 MB are refused.

stdout is the words, then the frame paths. A line starting "watch unavailable
- " is a normal answer (Instagram hides the reel from a server, the PC is off,
too long, too big): exit 0. Exit 1 is an unexpected failure (reason on
stderr), exit 2 a usage error.

Env: WATCH_DIR  where frames go (default Kit's workspace, watch/)
     plus media.py's and transcript.py's (YT_DLP, VIDEO_FFMPEG, VIDEO_WHISPER ...)
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

import media
import transcript

MAX_SECONDS = 15 * 60
MAX_BYTES = 100 * 1024 * 1024
FRAME_EVERY = 5
MAX_FRAMES = 12
FRAME_WIDTH = 512
FRAMES_KEPT_SECONDS = 24 * 3600
DEFAULT_WATCH_DIR = "/home/node/.openclaw/agents/kit/workspace/watch"
MEDIA_SUFFIXES = {
    ".mp4",
    ".mov",
    ".webm",
    ".mkv",
    ".m4v",
    ".avi",
    ".m4a",
    ".mp3",
    ".ogg",
    ".wav",
}
POST_KINDS = {"reel", "reels", "p", "tv"}
SHORTCODE = re.compile(r"[A-Za-z0-9_-]{6,}")

# What yt-dlp says when Instagram will not show a reel to a visitor with no
# sign-in: a login wall, a private or removed post, a rate limit.
HIDDEN = re.compile(
    r"login|log in|private|not available|rate-limit|unavailable|empty media"
    r"|no video formats|requested content is not",
    re.IGNORECASE,
)
HIDDEN_LINE = "watch unavailable - instagram does not show this reel to a server with no sign-in (private, removed or hidden)"
TOO_LONG_LINE = "watch unavailable - this video is over 15 minutes or 100 MB"
NO_FFMPEG_LINE = "watch unavailable - this file is not a video ffmpeg can read"


def instagram_link(arg: str) -> str | None:
    """The link when it names an Instagram reel or post, else None."""
    u = urlparse(arg if "//" in arg else "https://" + arg)
    host = (u.hostname or "").lower().removeprefix("www.").removeprefix("m.")
    if u.scheme not in ("http", "https") or host != "instagram.com":
        return None
    parts = [p for p in u.path.split("/") if p]
    if parts[:1] == ["share"]:
        parts = parts[1:]
    if len(parts) >= 2 and parts[0] in POST_KINDS and SHORTCODE.fullmatch(parts[1]):
        return f"https://www.instagram.com/{parts[0]}/{parts[1]}/"
    return None


def saved_video(arg: str) -> Path | None:
    """A regular file (never a link) with a media suffix, else None."""
    p = Path(arg).expanduser()
    try:
        st = p.lstat()
    except OSError:
        return None
    ok = stat.S_ISREG(st.st_mode) and p.suffix.lower() in MEDIA_SUFFIXES
    return p if ok else None


def probe_seconds(path: Path) -> float | None:
    ffprobe = os.environ.get("VIDEO_FFPROBE", "ffprobe")
    try:
        r = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration"]
            + ["-of", "default=nw=1:nk=1", str(path)],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        return float(r.stdout.strip())
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def prune(root: Path, now: float) -> None:
    """Delete frame folders older than a day."""
    if not root.is_dir():
        return
    for d in root.iterdir():
        if (
            d.is_dir()
            and not d.is_symlink()
            and now - d.stat().st_mtime > FRAMES_KEPT_SECONDS
        ):
            shutil.rmtree(d, ignore_errors=True)


def cut_frames(path: Path, out: Path) -> list[Path]:
    """One still every FRAME_EVERY seconds, at most MAX_FRAMES, FRAME_WIDTH wide."""
    ffmpeg = os.environ.get("VIDEO_FFMPEG", "ffmpeg")
    out.mkdir(parents=True, exist_ok=True)
    try:
        subprocess.run(
            [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
            + ["-i", str(path), "-an"]
            + ["-vf", f"fps=1/{FRAME_EVERY},scale={FRAME_WIDTH}:-2"]
            + ["-frames:v", str(MAX_FRAMES), "-q:v", "4", str(out / "frame-%02d.jpg")],
            capture_output=True,
            timeout=300,
            check=False,
        )
    except subprocess.TimeoutExpired:
        pass
    return sorted(out.glob("frame-*.jpg"))


def watch(path: Path, source: str, seconds: float | None, watch_dir: Path) -> int:
    """Print the words and the frames of a media file. Never deletes the file."""
    prune(watch_dir, time.time())
    out = watch_dir / uuid.uuid4().hex[:12]
    frames = cut_frames(path, out)
    if not frames:
        shutil.rmtree(out, ignore_errors=True)
        print(NO_FFMPEG_LINE)
        return 0
    with tempfile.TemporaryDirectory(prefix="watch-") as tmp:
        text, lang, err = media.speech(path, Path(tmp))
    if err:
        print(f"watch failed: {err}", file=sys.stderr)
        return 1
    length = f"{seconds:.0f} s" if seconds else "unknown"
    covered = len(frames) * FRAME_EVERY
    lines = [f"Source: {source}", f"Length: {length}"]
    if text:
        lines += [
            f"Language: {lang}",
            "",
            "Speech (whisper, can mishear names and numbers):",
            text,
        ]
    else:
        lines += ["", "Speech: none heard (music or silence)"]
    lines += [
        "",
        f"Frames (one every {FRAME_EVERY} s, deleted after a day), open them with read:",
    ]
    for i, f in enumerate(frames):
        lines.append(f"{i * FRAME_EVERY:>4} s  {f}")
    if seconds and seconds > covered:
        lines.append(f"The frames cover the first {covered} s of {length}.")
    print("\n".join(lines))
    return 0


def watch_instagram(url: str, watch_dir: Path) -> int:
    with tempfile.TemporaryDirectory(prefix="watch-dl-") as tmp:
        work = Path(tmp)
        got, info, err = media.download(url, work, MAX_SECONDS, None, video=True)
        if err:
            if media.yt_dlp_cmd() and HIDDEN.search(err):
                print(HIDDEN_LINE)
                return 0
            print(f"watch failed: {err}", file=sys.stderr)
            return 1
        if got is None:
            print(TOO_LONG_LINE)
            return 0
        if got.stat().st_size > MAX_BYTES:
            print(TOO_LONG_LINE)
            return 0
        seconds = info.get("duration") or probe_seconds(got)
        return watch(got, url, seconds, watch_dir)
    # the temporary folder, and with it the download, is gone here


def watch_file(path: Path, watch_dir: Path) -> int:
    if path.stat().st_size > MAX_BYTES:
        print(TOO_LONG_LINE)
        return 0
    seconds = probe_seconds(path)
    if seconds is not None and seconds > MAX_SECONDS:
        print(TOO_LONG_LINE)
        return 0
    return watch(path, path.name, seconds, watch_dir)


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[1] in ("-h", "--help"):
        print(
            __doc__.split("\n\n")[0]
            + "\nusage: watch.py <instagram link | youtube link or id | saved video file>",
            file=sys.stderr,
        )
        return 2
    arg = argv[1].strip()
    watch_dir = Path(os.environ.get("WATCH_DIR", DEFAULT_WATCH_DIR))
    os.umask(0o022)
    if transcript.video_id(arg) and not saved_video(arg):
        return transcript.main(["transcript.py", arg])
    link = instagram_link(arg)
    if link:
        return watch_instagram(link, watch_dir)
    path = saved_video(arg)
    if path:
        return watch_file(path, watch_dir)
    print(
        f"not an Instagram or YouTube video link or a saved video file: {arg}",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
