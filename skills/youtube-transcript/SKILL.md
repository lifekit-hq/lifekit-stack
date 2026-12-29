---
name: youtube-transcript
description: Get the spoken text of a YouTube video (its captions) so you can summarize it or answer questions about it. Use when the user shares a YouTube link or id and wants to know what the video says or is about.
metadata: { "openclaw": { "requires": { "bins": ["python3"] } } }
---

# YouTube transcript

Fetches a video's captions as plain text. Free: no API key, no cookies, no paid service. YouTube refuses this server's IP, so the fetch goes out through the owner's PC (an allow-list relay and an SSH tunnel on the host). When the PC is off the tunnel is down and there is nothing to fetch, which is a normal answer, not a fault.

## Run

```
python3 /home/node/.openclaw/skills/youtube-transcript/transcript.py "<youtube url or 11-character video id>"
```

Run it as it is: no redirect, pipe or chained command, which the exec allowlist cannot read, so it would ask the owner first. A transcript runs to tens of thousands of characters, so the exec result may show only its beginning and end and name the full output file (`Full output: <path>`): read that file in parts with `read`. Read the first line of the output before anything else.

- **A transcript** starts with `Title:`, `Video:` and `Language:` lines, then the text. Human-written captions are used when they exist, otherwise the video's auto-generated captions in the language it is spoken in, or English when that track is missing (never YouTube's machine translations, which it refuses on this route). The `Language:` line says which language that is, so a non-English video comes back in its own language: tell the owner, and answer in their language. Read it in chunks and answer from it; for "what is it about" give the topic, the main points and the title. Say when the captions are auto-generated speech-to-text, since names and numbers in them can be wrong.
- **`transcript unavailable - the PC is off`** (exit 0): the tunnel to the PC is down. Tell the owner exactly that: it works again when the PC is on. Do not retry in a loop, do not try another route to YouTube (no cookies, no third-party transcript sites, no downloading audio), and do not guess what the video says from its title or link.
- **`transcript unavailable - this video has no captions`** (exit 0): the video has no caption track at all. Say so. There is no audio fallback on this server.
- **`transcript unavailable - youtube is blocking this route`** (exit 0): YouTube refused the request (rate limit or bot check) from the owner's connection. Tell the owner exactly that. Do not retry in a loop and do not try another route (no cookies, no third-party sites).
- **Exit 1** with `transcript failed: ...` on stderr (private or removed video, YouTube changed): report the line as it is. It is not proof the video has no captions; a later retry may work.
- **Exit 2**: the argument was not a YouTube URL or id.

Human-written captions are English by default (`en.*`). To prefer another language set `YT_TRANSCRIPT_LANGS` (a yt-dlp `--sub-langs` pattern, e.g. `uk.*`) in front of the command; that form asks the owner first, since the exec allowlist does not read a variable set before a command. Auto-generated captions are always the video's own language, whatever this is set to.

## Watching a video (an Instagram reel, a video file)

For an Instagram link, a video file the owner sent (use its saved path), or "what is in this video", run `watch.py` beside `transcript.py`, the same way (no redirect, pipe or chain):

```
python3 /home/node/.openclaw/skills/youtube-transcript/watch.py "<instagram link | youtube link | saved video path>"
```

It prints what is said (ffmpeg speech to whisper), then the paths of one still every 5 s (at most 12): open them with `read` and describe what you see. Say that you saw stills, not motion, and that whisper can mishear names and numbers. A line starting `watch unavailable - ` is a normal answer (a reel Instagram hides from a server or does not send in time, a private reel, over 15 minutes or 100 MB, the PC is off for YouTube): tell the owner exactly that; do not retry in a loop, ask for an Instagram sign-in, or guess what the video shows. A YouTube link gives captions only, no frames.

Give this exec call `awaitResults: true` and `timeoutSeconds: 3600`. Whisper on this server can take two or three times the video's length, so a run may take up to 54 minutes for a 15-minute video, and a shorter exec timeout kills it before it answers. When the exec returns a handle instead of the output, tell the owner in one line that you are watching it and will answer when it ends (its first `Progress:` line says within how many minutes at most), then end the turn. Its exit wakes you with the result: do not poll it, kill it (a no-output notice included) or start it again. `Progress:` lines only show that it is still going.

The completion that wakes you shows only the end of the output. Its last line, `Whole output: <path>`, names a file beside the stills that holds all of it: open that file with `read` and answer from it. Never open the exec's own log under `/tmp`: `read` cannot reach it, and a shell command on it asks the owner first. If whisper is still going at the limit, the output gives the speech heard so far with a line `The <limit> s time limit stopped the speech at <N> s of <length>.`: answer from that part, and tell the owner the speech after that second was not heard. The stills are there either way. The download is deleted however the run ends.
