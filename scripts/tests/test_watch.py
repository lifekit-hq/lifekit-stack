"""watch.py of the youtube-transcript skill (skills/youtube-transcript/watch.py):
Kit hears and sees a video.

Intent (LIS-683, the owner's words: "i sent an instagram video to my kit agent
... it's unable to see the video"): an Instagram reel link or a saved Telegram
video file gives Kit the words said and a still every 5 s (at most 12, 512 px
wide) written where its file tools can open them; the download is deleted at
once and frames after a day; a reel Instagram hides, a PC that is off and an
over-long video are plain answers, not failures.

Intent (LIS-692's proof turn, intake event ev-63c8c3618a26; LIS-699; LIS-701):
a reel ran 15+ minutes with no output and no exit, because whisper took about
2.7 times the reel's length and nothing bounded the run as a whole, and the
killed run left its 70 MB download behind. A run now ends within its time limit
with the speech heard so far and the stills, or a watch-unavailable line, and
its download goes on any exit.

Intent (LIS-711, from LIS-692's proof turn after that fix): Kit's exec returned
a handle and Kit ended its turn, as OpenClaw tells it to; the exit woke Kit with
only the last 2000 characters of the output, its read tool refused the exec's
log outside the workspace, and its shell read of that log waited 30 minutes for
an approval, so no reply carried the transcript in time; and the 300 s limit
stopped the speech at 139 s of a 300 s reel. A run's last line now names a file
beside the frames holding the whole output, the limit gives a video up to 15
minutes 3.5 times its length, and a long run says how far it has heard while it
runs.

yt-dlp, ffmpeg, ffprobe and whisper are stubs that log their argv, so nothing
here touches the network or needs the models; one test runs the real ffmpeg
where it is installed to prove the frame count and width.
"""

from __future__ import annotations

import json
import os
import select
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SKILL = REPO / "skills/youtube-transcript"
sys.path.insert(0, str(SKILL))
import watch  # noqa: E402

REEL = "https://www.instagram.com/reel/DPxyz12abCD/?igsh=MWZ4eHh4"
CLEAN_REEL = "https://www.instagram.com/reel/DPxyz12abCD/"
YT = "https://www.youtube.com/watch?v=bQPU6UJ4iCw"

YT_DLP = r"""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
argv = sys.argv[1:]
open(os.environ["STUB_LOG"], "a").write(json.dumps(["yt-dlp"] + argv) + "\n")
work = Path(argv[argv.index("-o") + 1]).parent
open(os.environ["STUB_WORKDIR"], "w").write(str(work))
mode = os.environ.get("STUB_MODE", "ok")
if mode == "hidden":
    sys.stderr.write("ERROR: [Instagram] DPxyz12abCD: Requested content is not available, rate-limit reached or login required. Use --cookies\n")
    sys.exit(1)
if mode == "boom":
    sys.stderr.write("ERROR: [Instagram] DPxyz12abCD: Unable to download webpage: HTTP Error 500: Internal Server Error\n")
    sys.exit(1)
if mode == "toolong":
    sys.stdout.write("[download] DPxyz12abCD does not pass filter (duration<=?900), skipping ..\n")
    sys.exit(0)
if mode == "slow":
    import time
    time.sleep(120)
(work / "DPxyz12abCD.info.json").write_text(json.dumps({"id": "DPxyz12abCD", "duration": float(os.environ.get("STUB_SECONDS", "57"))}))
(work / "DPxyz12abCD.mp4").write_bytes(b"video")
"""

FFMPEG = r"""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
argv = sys.argv[1:]
open(os.environ["STUB_LOG"], "a").write(json.dumps(["ffmpeg"] + argv) + "\n")
if "-vf" in argv:
    out = Path(argv[-1])
    for i in range(1, int(os.environ.get("STUB_FRAMES", "6")) + 1):
        Path(str(out) % i if "%" in str(out) else out).write_bytes(b"jpg")
else:
    Path(argv[-1]).write_bytes(b"RIFF")
"""

FFPROBE = r"""#!/usr/bin/env python3
import os
print(os.environ.get("STUB_SECONDS", "57"))
"""

# STUB_WHISPER=slow prints the language and two segments as whisper does while
# it decodes, then outlasts any time limit; mute-slow prints only the language.
WHISPER = r"""#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
argv = sys.argv[1:]
open(os.environ["STUB_LOG"], "a").write(json.dumps(["whisper"] + argv) + "\n")
wav = Path(argv[-1])
out = Path(argv[argv.index("--output_dir") + 1])
mode = os.environ.get("STUB_WHISPER", "ok")
if mode != "ok":
    print("Detecting language using up to the first 30 seconds. Use `--language` to specify the language")
    print("Detected language: English")
    if mode == "slow":
        print("[00:00.000 --> 00:04.640]  so this is how I cut my morning routine in half")
        print("[00:04.640 --> 00:09.120]  first, I lay out everything the night before")
    Path(os.environ["STUB_WHISPER_PID"]).write_text(str(os.getpid()))
    time.sleep(120)
(out / f"{wav.stem}.txt").write_text(os.environ.get("STUB_SPEECH", "so this is how I cut my morning routine in half") + "\n")
print("Detected language: English")
"""


@pytest.fixture
def box(tmp_path):
    for name, body in (
        ("yt-dlp", YT_DLP),
        ("ffmpeg", FFMPEG),
        ("ffprobe", FFPROBE),
        ("whisper", WHISPER),
    ):
        p = tmp_path / name
        p.write_text(body)
        p.chmod(0o755)
    log = tmp_path / "calls.log"
    tmp = tmp_path / "tmp"
    tmp.mkdir()

    class Box:
        frames_dir = tmp_path / "watch"
        calls_log = log
        workdir_file = tmp_path / "workdir"
        work_root = tmp / "watch-work"
        whisper_pid_file = tmp_path / "whisper.pid"

        def env(self, **env):
            return {
                **os.environ,
                "TMPDIR": str(tmp),
                "YT_DLP": str(tmp_path / "yt-dlp"),
                "VIDEO_FFMPEG": str(tmp_path / "ffmpeg"),
                "VIDEO_FFPROBE": str(tmp_path / "ffprobe"),
                "VIDEO_WHISPER": str(tmp_path / "whisper"),
                "WATCH_DIR": str(self.frames_dir),
                "STUB_LOG": str(log),
                "STUB_WORKDIR": str(self.workdir_file),
                "STUB_WHISPER_PID": str(self.whisper_pid_file),
                **env,
            }

        def run(self, arg, **env):
            return subprocess.run(
                [sys.executable, str(SKILL / "watch.py"), arg],
                capture_output=True,
                text=True,
                timeout=60,
                env=self.env(**env),
            )

        def start(self, arg, **env):
            """watch.py in its own process group, once whisper is running."""
            p = subprocess.Popen(
                [sys.executable, str(SKILL / "watch.py"), arg],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=self.env(**env),
                start_new_session=True,
            )
            end = time.monotonic() + 30
            while not self.whisper_pid_file.exists():
                assert p.poll() is None and time.monotonic() < end
                time.sleep(0.05)
            return p, int(self.whisper_pid_file.read_text())

        def calls(self, tool):
            rows = (
                [json.loads(x) for x in log.read_text().splitlines()]
                if log.exists()
                else []
            )
            return [r[1:] for r in rows if r[0] == tool]

    return Box()


def closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_a_reel_gives_the_words_and_frames_and_the_download_is_gone(box):
    r = box.run(REEL, STUB_FRAMES="6")
    assert r.returncode == 0, r.stderr
    assert f"Source: {CLEAN_REEL}" in r.stdout
    assert "so this is how I cut my morning routine in half" in r.stdout
    assert "Language: English" in r.stdout
    frames = sorted(box.frames_dir.glob("*/frame-*.jpg"))
    assert [f.name for f in frames] == [f"frame-0{i}.jpg" for i in range(1, 7)]
    assert all(str(f) in r.stdout for f in frames)
    assert "  25 s  " in r.stdout  # the sixth still is 25 s in
    assert not Path(box.workdir_file.read_text()).exists()


def test_the_last_line_names_a_file_beside_the_frames_with_the_whole_output(box):
    r = box.run(REEL, STUB_FRAMES="6")
    assert r.returncode == 0, r.stderr
    *body, last = r.stdout.rstrip("\n").splitlines()
    assert last.startswith("Whole output: ")
    whole = Path(last.removeprefix("Whole output: "))
    assert whole.parent.parent == box.frames_dir
    frames = sorted(whole.parent.glob("frame-*.jpg"))
    assert len(frames) == 6
    kept = whole.read_text()
    assert "so this is how I cut my morning routine in half" in kept
    assert all(str(f) in kept for f in frames)
    assert kept.splitlines() == [ln for ln in body if not ln.startswith("Progress: ")]


@pytest.mark.parametrize(
    "seconds,minutes",
    [
        ("57", 5),  # 60 s to start + 3.5 x 57 s = 259.5 s
        ("900", 54),  # the 15-minute cap: 60 s + 3.5 x 900 s = 3210 s
    ],
)
def test_a_progress_line_with_the_run_s_limit_is_out_while_whisper_runs(
    box, seconds, minutes
):
    # OpenClaw calls an exec with no output for 15 minutes stalled, so the line
    # must leave while the run goes on, not with the rest at its end; the limit
    # it names is the speech's need for a video this long.
    p = subprocess.Popen(
        [sys.executable, str(SKILL / "watch.py"), REEL],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        env=box.env(STUB_WHISPER="slow", STUB_SECONDS=seconds),
        start_new_session=True,
    )
    try:
        ready, _, _ = select.select([p.stdout], [], [], 30)
        assert ready, "no output while whisper runs"
        assert p.stdout.readline() == (
            f"Progress: hearing the speech of {seconds} s; "
            f"this run ends within {minutes} min.\n"
        )
        assert p.poll() is None
    finally:
        os.killpg(p.pid, signal.SIGKILL)
        p.wait(timeout=10)


def test_a_reel_is_fetched_direct_with_the_caps_and_without_a_shell(box):
    box.run(REEL)
    (argv,) = box.calls("yt-dlp")
    assert "--proxy" not in argv
    assert argv[argv.index("--format") + 1] == "b[height<=720]/b"
    assert argv[argv.index("--max-filesize") + 1] == "100M"
    assert argv[argv.index("--match-filter") + 1] == "duration<=?900"
    assert argv[-2:] == [
        "--",
        CLEAN_REEL,
    ]  # the share code is dropped, and the link is one argument


def test_the_stills_are_every_5_s_at_most_12_and_512_wide(box):
    box.run(REEL)
    still = next(a for a in box.calls("ffmpeg") if "-vf" in a)
    assert still[still.index("-vf") + 1] == "fps=1/5,scale=512:-2"
    assert still[still.index("-frames:v") + 1] == "12"


def test_speech_goes_to_whisper_base(box):
    box.run(REEL)
    (argv,) = box.calls("whisper")
    assert argv[argv.index("--model") + 1] == "base"


def test_a_long_reel_says_how_much_the_frames_cover(box):
    r = box.run(REEL, STUB_FRAMES="12", STUB_SECONDS="90")
    assert "The frames cover the first 60 s of 90 s." in r.stdout


def test_a_reel_with_no_speech_still_gives_frames(box):
    r = box.run(REEL, STUB_SPEECH="")
    assert r.returncode == 0
    assert "Speech: none heard" in r.stdout and "frame-01.jpg" in r.stdout


def test_a_reel_instagram_hides_is_a_plain_answer_not_a_failure(box):
    r = box.run(REEL, STUB_MODE="hidden")
    assert r.returncode == 0 and r.stderr == ""
    assert r.stdout.startswith("watch unavailable - instagram does not show this reel")
    assert not box.frames_dir.exists() or not any(box.frames_dir.iterdir())


def test_an_unexpected_fetch_error_fails_with_its_reason(box):
    r = box.run(REEL, STUB_MODE="boom")
    assert r.returncode == 1 and r.stdout == ""
    assert (
        "watch failed: ERROR: [Instagram] DPxyz12abCD: Unable to download webpage"
        in r.stderr
    )


def gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def timed(run):
    start = time.monotonic()
    r = run()
    return r, time.monotonic() - start


def test_whisper_still_going_at_the_time_limit_gives_what_it_heard_and_the_stills(
    box,
):
    r, took = timed(lambda: box.run(REEL, WATCH_SECONDS="10", STUB_WHISPER="slow"))
    assert r.returncode == 0, r.stderr
    assert took < 15
    assert (
        "so this is how I cut my morning routine in half first, "
        "I lay out everything the night before"
    ) in r.stdout
    assert "Language: English" in r.stdout
    assert "The 10 s time limit stopped the speech at 9 s of 57 s." in r.stdout
    assert "frame-06.jpg" in r.stdout
    assert gone(int(box.whisper_pid_file.read_text()))
    assert list(box.work_root.iterdir()) == []


def test_whisper_that_heard_nothing_by_the_time_limit_still_gives_the_stills(box):
    r, took = timed(lambda: box.run(REEL, WATCH_SECONDS="10", STUB_WHISPER="mute-slow"))
    assert r.returncode == 0, r.stderr
    assert took < 15
    assert "Speech: none heard before the 10 s time limit" in r.stdout
    assert "frame-06.jpg" in r.stdout


def test_a_reel_instagram_is_slow_to_send_is_a_plain_answer_in_time(box):
    r, took = timed(lambda: box.run(REEL, WATCH_SECONDS="5", STUB_MODE="slow"))
    assert r.returncode == 0 and r.stderr == ""
    assert took < 10
    assert r.stdout.strip() == watch.SLOW_LINE
    assert list(box.work_root.iterdir()) == []


def test_a_terminated_run_deletes_its_download_and_stops_whisper(box):
    p, whisper = box.start(REEL, STUB_WHISPER="slow")
    p.send_signal(signal.SIGTERM)
    assert p.wait(timeout=10) == 128 + signal.SIGTERM
    assert not Path(box.workdir_file.read_text()).exists()
    assert list(box.work_root.iterdir()) == []
    assert gone(whisper)


def test_the_next_run_deletes_what_a_run_killed_outright_left(box):
    p, _ = box.start(REEL, STUB_WHISPER="slow")
    os.killpg(p.pid, signal.SIGKILL)
    p.wait(timeout=10)
    left = Path(box.workdir_file.read_text())
    assert (left / "DPxyz12abCD.mp4").exists()
    box.whisper_pid_file.unlink()
    r = box.run(REEL)
    assert r.returncode == 0, r.stderr
    assert not left.exists()
    assert list(box.work_root.iterdir()) == []


def test_the_work_folder_of_a_run_still_going_is_kept(box):
    p, _ = box.start(REEL, STUB_WHISPER="slow")
    try:
        running = Path(box.workdir_file.read_text())
        box.whisper_pid_file.unlink()
        assert box.run(REEL).returncode == 0
        assert (running / "DPxyz12abCD.mp4").exists()
    finally:
        os.killpg(p.pid, signal.SIGKILL)
        p.wait(timeout=10)


def test_a_video_over_15_minutes_is_refused_without_a_download(box):
    r = box.run(REEL, STUB_MODE="toolong")
    assert r.returncode == 0
    assert r.stdout.strip() == watch.TOO_LONG_LINE
    assert box.calls("ffmpeg") == []


def test_a_youtube_link_goes_through_the_pc_and_says_when_it_is_off(box):
    r = box.run(YT, YT_TRANSCRIPT_PROXY=f"socks5h://127.0.0.1:{closed_port()}")
    assert r.returncode == 0
    assert r.stdout.strip() == "transcript unavailable - the PC is off"
    assert box.calls("ffmpeg") == [] and box.calls("yt-dlp") == []


def test_a_saved_video_file_is_read_in_place_and_kept(box, tmp_path):
    clip = tmp_path / "file_42-uuid.mp4"
    clip.write_bytes(b"some video")
    r = box.run(str(clip))
    assert r.returncode == 0, r.stderr
    assert "Source: file_42-uuid.mp4" in r.stdout
    assert "so this is how I cut my morning routine in half" in r.stdout
    assert clip.read_bytes() == b"some video"
    assert box.calls("yt-dlp") == []


def test_a_saved_file_over_100_mb_or_15_minutes_is_refused(box, tmp_path):
    big = tmp_path / "big.mp4"
    with big.open("wb") as f:
        f.truncate(100 * 1024 * 1024 + 1)
    assert box.run(str(big)).stdout.strip() == watch.TOO_LONG_LINE
    small = tmp_path / "small.mp4"
    small.write_bytes(b"v")
    r = box.run(str(small), STUB_SECONDS="901")
    assert r.stdout.strip() == watch.TOO_LONG_LINE and box.calls("ffmpeg") == []


@pytest.mark.parametrize(
    "arg",
    [
        "https://www.instagram.com/some_account/",
        "https://example.com/video.mp4",
        "hello",
        "/etc/passwd",
        "../missing.mp4",
    ],
)
def test_anything_else_is_a_usage_error_and_runs_nothing(box, arg):
    r = box.run(arg)
    assert r.returncode == 2 and r.stdout == ""
    assert box.calls("yt-dlp") == [] and box.calls("ffmpeg") == []


def test_a_link_to_a_video_file_is_not_followed(box, tmp_path):
    real = tmp_path / "real.mp4"
    real.write_bytes(b"v")
    (tmp_path / "link.mp4").symlink_to(real)
    r = box.run(str(tmp_path / "link.mp4"))
    assert r.returncode == 2 and box.calls("ffmpeg") == []


def test_frames_older_than_a_day_go_at_the_next_run_and_newer_stay(box):
    old, new = box.frames_dir / "old", box.frames_dir / "new"
    for d, age in ((old, 25 * 3600), (new, 3600)):
        d.mkdir(parents=True)
        (d / "frame-01.jpg").write_bytes(b"jpg")
        t = time.time() - age
        os.utime(d, (t, t))
    box.run(REEL)
    assert not old.exists() and new.exists()


@pytest.mark.parametrize(
    "arg,link",
    [
        (REEL, CLEAN_REEL),
        (
            "https://instagram.com/reels/DPxyz12abCD",
            "https://www.instagram.com/reels/DPxyz12abCD/",
        ),
        (
            "http://m.instagram.com/p/DPxyz12abCD/",
            "https://www.instagram.com/p/DPxyz12abCD/",
        ),
        (
            "https://www.instagram.com/share/reel/BAbcdEFgh/",
            "https://www.instagram.com/reel/BAbcdEFgh/",
        ),
        (
            "https://www.instagram.com/tv/DPxyz12abCD/",
            "https://www.instagram.com/tv/DPxyz12abCD/",
        ),
    ],
)
def test_instagram_link_forms(arg, link):
    assert watch.instagram_link(arg) == link


@pytest.mark.parametrize(
    "arg",
    [
        "https://www.instagram.com/some_account/",
        "https://www.instagram.com/reel/",
        "https://instagram.com.evil.com/reel/DPxyz12abCD/",
        "ftp://www.instagram.com/reel/DPxyz12abCD/",
        "https://www.youtube.com/watch?v=bQPU6UJ4iCw",
    ],
)
def test_not_an_instagram_video_link(arg):
    assert watch.instagram_link(arg) is None


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs the real ffmpeg")
def test_real_ffmpeg_cuts_12_stills_512_wide_from_a_90_s_video(box, tmp_path):
    clip = tmp_path / "clip.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=720x1280:rate=2",
        ]
        + ["-t", "90", "-pix_fmt", "yuv420p", str(clip)],
        check=True,
    )
    r = box.run(
        str(clip),
        VIDEO_FFMPEG="ffmpeg",
        VIDEO_FFPROBE="ffprobe",
        STUB_SECONDS="",
    )
    assert r.returncode == 0, r.stderr
    frames = sorted(box.frames_dir.glob("*/frame-*.jpg"))
    assert len(frames) == 12
    size = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=width,height",
            "-of",
            "csv=p=0",
            str(frames[0]),
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert size == "512,910"
    assert "The frames cover the first 60 s of 90 s." in r.stdout
