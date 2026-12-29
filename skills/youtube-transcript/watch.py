#!/usr/bin/env python3
"""Hear and see a video: what is said, and a still every few seconds.

    watch.py <instagram link | youtube link or id | saved video file>

An Instagram reel is downloaded direct (no sign-in, no PC) with the pinned
yt-dlp. A YouTube link is answered with its captions through the PC tunnel,
exactly as transcript.py does (YouTube refuses this host), and has no frames.
A saved video file, such as a Telegram video, is read where it lies and kept.

Speech is ffmpeg to whisper (media.py). Frames are one still every 5 s, at most
12, 512 px wide, written under WATCH_DIR so the agent's file tools can open
them; each run deletes frames older than a day. Videos over 15 minutes or
100 MB are refused.

A reel or a file takes at most WATCH_SECONDS (3540 s) in all, a minute inside
the exec deadline the skill tells the agent to give it (3600 s), and once the
video's length is known, no longer than its speech needs: a minute to start,
then 3.8 times the length, so a 15-minute video gets 58 minutes. Every step gets
what is left of it, and when whisper is still going at the end it is stopped and
the speech it printed so far is kept, with the second it reached. While it runs,
a "Progress: " line every 5 minutes keeps OpenClaw's 15-minute no-output notice
from calling a long run stalled.

A download and its audio live in a work folder under the temp dir
(watch-work/<pid>-...), deleted when the run ends, by a SIGTERM or SIGHUP too;
a run killed outright leaves its folder, and the next run deletes the folder of
every run that is gone.

stdout is the words, then the frame paths, then a last line naming a file
beside the frames that holds all of it ("Whole output: <path>"): OpenClaw's
completion wake shows only the end of a long output, and the agent's read tool
cannot open the exec's own log outside its workspace. A line starting "watch
unavailable - " is a normal answer (Instagram hides the reel from a server or
does not send it in time, the PC is off, too long, too big): exit 0. Exit 1 is
an unexpected failure (reason on stderr), exit 2 a usage error.

Env: WATCH_DIR      where frames go (default Kit's workspace, watch/)
     WATCH_SECONDS  the time limit of a run (default 3540)
     plus media.py's and transcript.py's (YT_DLP, VIDEO_FFMPEG, VIDEO_WHISPER ...)
"""

from __future__ import annotations

import math
import os
import re
import shutil
import signal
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
# The exec deadline the skill tells the agent to pass (timeoutSeconds; OpenClaw's
# own default, 1800 s, is too short for a 15-minute video). The run ends a
# minute inside it, so its own stop, which keeps the speech heard so far, ends
# it rather than the exec's kill.
EXEC_SECONDS = 3600
TIME_LIMIT = EXEC_SECONDS - 60
# What whisper base needs for a video's speech: a minute to start, then up to
# 3.8 times the video's length, the most that still fits 15 minutes inside
# TIME_LIMIT. It ran at about 1.7 times on the gateway's busy CPU (LIS-692's
# proof turn), and at 3.5 over a 29-minute run in a gateway-image container
# while the box ran other builds (LIS-711, load average 26 to 73).
SPEECH_START_SECONDS = 60
SPEECH_FACTOR = 3.8
# Under OpenClaw's 15-minute no-output notice (EXEC_STALL_QUIET_MS), which an
# agent read as a hung run and killed (LIS-692).
PROGRESS_SECONDS = 300
DOWNLOAD_SECONDS = 240
FRAMES_SECONDS = 300
# Kept back from whisper for what follows it: reading its output and printing.
WRAP_UP_SECONDS = 5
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
SLOW_LINE = "watch unavailable - instagram did not send this reel in time"


class Clock:
    """The run's time limit: what each step may still take."""

    def __init__(self, seconds: float) -> None:
        self.start = time.monotonic()
        self.end = self.start + seconds

    @property
    def limit(self) -> float:
        """The whole run's time limit, counted from its start."""
        return self.end - self.start

    def fit(self, seconds: float) -> None:
        """End no later than the speech of a video this long needs."""
        need = SPEECH_START_SECONDS + SPEECH_FACTOR * seconds
        self.end = min(self.end, time.monotonic() + need)

    def left(self, cap: float, keep: float = 0) -> float:
        """At most cap seconds, and no more than is left after keeping keep
        seconds back; at least one, so a late step still runs and fails fast."""
        return max(1.0, min(cap, self.end - time.monotonic() - keep))


def time_limit() -> float:
    try:
        seconds = float(os.environ.get("WATCH_SECONDS", ""))
    except ValueError:
        return TIME_LIMIT
    return seconds if seconds > 0 else TIME_LIMIT


def stop(signum: int, _frame: object) -> None:
    # Python's default for these signals ends the process at once, which skips
    # the temporary folders' cleanup: the 70 MB download a killed run left
    # (LIS-692). An exit runs it, and subprocess.run kills the running step.
    raise SystemExit(128 + signum)


def gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    return False


def work_root() -> Path:
    """watch-work under the temp dir, 0700 and ours, holding one folder per run
    named after its pid; the folders of runs that are gone are deleted first.
    The plain temp dir when that folder is not ours."""
    tmp = Path(tempfile.gettempdir())
    root = tmp / "watch-work"
    try:
        root.mkdir(mode=0o700, exist_ok=True)
        st = root.lstat()
    except OSError:
        return tmp
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        return tmp
    for d in root.iterdir():
        pid = d.name.split("-", 1)[0]
        if pid.isdigit() and not d.is_symlink() and d.is_dir() and gone(int(pid)):
            shutil.rmtree(d, ignore_errors=True)
    return root


def work_dir() -> tempfile.TemporaryDirectory:
    return tempfile.TemporaryDirectory(prefix=f"{os.getpid()}-", dir=work_root())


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


def probe_seconds(path: Path, timeout: float = 60) -> float | None:
    ffprobe = os.environ.get("VIDEO_FFPROBE", "ffprobe")
    try:
        r = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration"]
            + ["-of", "default=nw=1:nk=1", str(path)],
            capture_output=True,
            text=True,
            timeout=timeout,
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


def cut_frames(path: Path, out: Path, timeout: float) -> list[Path]:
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
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        pass
    return sorted(out.glob("frame-*.jpg"))


def watch(
    path: Path, source: str, seconds: float | None, watch_dir: Path, clock: Clock
) -> int:
    """Print the words and the frames of a media file, and keep all of it in a
    file beside the frames. Never deletes the media file."""
    prune(watch_dir, time.time())
    out = watch_dir / uuid.uuid4().hex[:12]
    frames = cut_frames(path, out, clock.left(FRAMES_SECONDS))
    if not frames:
        shutil.rmtree(out, ignore_errors=True)
        print(NO_FFMPEG_LINE)
        return 0
    length = f"{seconds:.0f} s" if seconds else "unknown"
    of = f" of {length}" if seconds else ""
    if seconds:
        clock.fit(seconds)
    print(
        f"Progress: hearing the speech{of}; this run ends within "
        f"{math.ceil(clock.left(clock.limit) / 60)} min.",
        flush=True,
    )

    def heard(at: float) -> None:
        print(f"Progress: {at:.0f} s{of} heard so far.", flush=True)

    with work_dir() as tmp:
        text, lang, err, stopped_at = media.speech(
            path,
            Path(tmp),
            clock.left(clock.limit, keep=WRAP_UP_SECONDS),
            progress=heard,
            every=PROGRESS_SECONDS,
        )
    if err:
        print(f"watch failed: {err}", file=sys.stderr)
        return 1
    covered = len(frames) * FRAME_EVERY
    lines = [f"Source: {source}", f"Length: {length}"]
    if text:
        lines += [
            f"Language: {lang}",
            "",
            "Speech (whisper, can mishear names and numbers):",
            text,
        ]
        if stopped_at is not None:
            lines.append(
                f"The {clock.limit:.0f} s time limit stopped the speech at "
                f"{stopped_at:.0f} s{of}."
            )
    elif stopped_at is not None:
        lines += ["", f"Speech: none heard before the {clock.limit:.0f} s time limit"]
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
    whole = out / "watch.txt"
    whole.write_text("\n".join(lines) + "\n")
    lines.append(f"Whole output: {whole}")
    print("\n".join(lines))
    return 0


def watch_instagram(url: str, watch_dir: Path, clock: Clock) -> int:
    with work_dir() as tmp:
        work = Path(tmp)
        got, info, err = media.download(
            url,
            work,
            MAX_SECONDS,
            None,
            video=True,
            timeout=clock.left(DOWNLOAD_SECONDS),
        )
        if err == media.DOWNLOAD_TIMED_OUT:
            print(SLOW_LINE)
            return 0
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
        seconds = info.get("duration") or probe_seconds(got, clock.left(60))
        return watch(got, url, seconds, watch_dir, clock)
    # the temporary folder, and with it the download, is gone here


def watch_file(path: Path, watch_dir: Path, clock: Clock) -> int:
    if path.stat().st_size > MAX_BYTES:
        print(TOO_LONG_LINE)
        return 0
    seconds = probe_seconds(path, clock.left(60))
    if seconds is not None and seconds > MAX_SECONDS:
        print(TOO_LONG_LINE)
        return 0
    return watch(path, path.name, seconds, watch_dir, clock)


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
    clock = Clock(time_limit())
    os.umask(0o022)
    for signum in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, stop)
    if transcript.video_id(arg) and not saved_video(arg):
        return transcript.main(["transcript.py", arg])
    link = instagram_link(arg)
    if link:
        return watch_instagram(link, watch_dir, clock)
    path = saved_video(arg)
    if path:
        return watch_file(path, watch_dir, clock)
    print(
        f"not an Instagram or YouTube video link or a saved video file: {arg}",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
