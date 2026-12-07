# Video Watch for AI

Lets an AI (Claude Code, or any MCP client) find, watch and control videos by itself.
The AI asks **once**; frames are then pushed to it automatically until the video ends.

## Two modes, one AI

**Control mode: the AI finds the video itself.** It uses its own Edge window, following the same approach as
LaptopExecutor: Edge started with `--remote-debugging-port` and its own profile, driven with Playwright.
`browser_open` → `browser_look` returns one screenshot with numbered yellow markers and a list of clickable
elements → `browser_click(index)`, `browser_type`, `browser_press`, `browser_scroll`, `browser_back`.
It takes one frame only when it needs to see the result.

**Watch mode: once the video plays, it streams.** `start_watch(source="browser")` waits for the video to
play, then streams the page with Edge's built-in screencast through the same pipeline: crop to the video,
skip unchanged frames, contact sheets at 5 fps, 30 fps archive, push feed. While watching, the AI can still
click and scroll, for example to move to the next Reel. A `NEW VIDEO` event follows.

The AI's Edge window uses port **9223** and the profile `%USERPROFILE%\.video-watch\edge-profile`, separate
from LaptopExecutor's Edge (9222). The first time a site needs a login, log in once in that window and it
remembers. The window must stay un-minimized while streaming, because Edge only paints visible windows.
It closes when the Claude session that started it ends.

Option two is the Chrome extension below: you share a tab from your own Chrome, with no automation.

```
Chrome tab ──(extension: every frame, cropped, deduplicated)──▶ local server (MCP + WebSocket)
                                                                 │  archive: up to 30 fps on disk
                                                                 │  live: 5 fps → 1 contact sheet / 3 s
                                                                 ▼
                                   push feed ws://127.0.0.1:8765/events ──▶ AI (subscribes once)
                                   MCP tools: start_watch, get_frames, snapshot, pause, seek, ...
```

## 1. Install the Python part (once)

Already done on this PC: a virtual environment at `%USERPROFILE%\.video-watch\venv` with
`mcp websockets playwright pillow numpy`. Playwright uses your installed Edge, so no browser download is needed.
To redo it elsewhere:

```powershell
python -m venv --without-pip $env:USERPROFILE\.video-watch\venv
python -m pip --python $env:USERPROFILE\.video-watch\venv\Scripts\python.exe install mcp websockets playwright pillow numpy
```

## 2. Load the Chrome extension (once)

1. Open `chrome://extensions`
2. Turn on **Developer mode** (top right)
3. **Load unpacked** → choose the `extension` folder
4. Pin the **Video Watch for AI** icon

## 3. Connect it to Claude Code (once)

This folder's `.mcp.json` registers the server for sessions opened in this folder.
To make it available in every project instead:

```powershell
claude mcp add video-watch --scope user -- %USERPROFILE%/.video-watch/venv/Scripts/python.exe "<full path to>/video-watch/server/server.py"
```

## 3b. Connect it to ChatGPT / Codex on this laptop (done)

The permanent copy lives in `%USERPROFILE%\.video-watch\app`. It is registered in `%USERPROFILE%\.codex\config.toml`
(backup: `config.toml.bak-video-watch`):

```toml
[mcp_servers.video-watch]
command = '%USERPROFILE%\.video-watch\venv\Scripts\python.exe'
args = ['%USERPROFILE%\.video-watch\app\server\server.py']
startup_timeout_sec = 30
tool_timeout_sec = 120
```

The ChatGPT desktop app (Codex) and the Codex CLI start the server themselves over stdio, so everything stays
on this laptop and nothing goes through a VPS or the internet. Quit and reopen the app once to load it.
ChatGPT can't subscribe to the push feed, so it calls `next_batch` in a loop. Each call returns the newest
contact sheet as soon as it is ready and skips stale ones.

Speed tips the AI is told about:
- `browser_click(..., look=True)` (also on `browser_type`, `browser_press` and `browser_scroll`) acts **and** returns
  the new screenshot in one call, which saves one round trip for every step.
- `browser_look(max_width=960)` is a smaller, faster screenshot when detail doesn't matter.
- If Claude Code and ChatGPT both run the server at once, the second copy still works fully in browser mode
  (it attaches to the same Edge window) but has no extension link or push feed.

## 3c. Normal ChatGPT (chatgpt.com, or the chat in the app): permanent ngrok address

Normal ChatGPT runs on OpenAI's servers, so it needs a public link: **ChatGPT → ngrok → this laptop**, no VPS.
The address is permanent (free ngrok static domain), so the connector URL is set up **once**.

- `video_watch_service.ps1` runs hidden: it starts the server (`server.py --http`, port 8791) and `bin\ngrok.exe`
  on your static domain, and restarts either one if it stops. It starts by itself at login
  (shortcut `Video Watch.lnk` in the Startup folder → `Video Watch.vbs`).
- `~/.video-watch/ngrok_token.txt`: line 1 = ngrok authtoken, line 2 = static domain. The token goes to ngrok
  through an environment variable, not the command line.
- `Start Video Watch for ChatGPT.cmd`: starts the service if it isn't running, shows the permanent URL and copies it.
  The window can be closed; Video Watch keeps running.
- `Stop Video Watch.cmd`: stops it (until the next login).
- Status: `~/.video-watch/service_status.txt`; log: `logs\service.log`, `logs\ngrok.log`.
- Backup: `Start (temporary Cloudflare URL).cmd` is the old quick tunnel, with a new address every start.

Connect once: ChatGPT → Settings → Apps / Connectors → Advanced → developer mode → create a connector
(name: Video Watch, URL: paste it, authentication: **No authentication**). After a server code change,
press "refresh" on the connector to see new tools; the URL stays the same.

- ngrok free shows a warning page to *web browsers* only. ChatGPT's server is not a browser, and
  MCP clients pass straight through (tested).
- **Security:** the URL ends in a 43-character secret (`~/.video-watch/http_token.txt`). Without it the server
  answers 404. Don't share the URL. To change the secret, delete that file and restart.
- **Measured speed through the tunnel** (final run, CPU idle):
  - `youtube_play("...")` (search + pick + playing): 3.7–5.9 s, of which about 2.2–3.5 s is YouTube's own search
  - look: 0.2–0.4 s
  - click, scroll or press, each including the new screenshot: 0.5–0.8 s
  - the first frame batch arrives about 3 s after watching starts
  - The tunnel alone adds 0.25–1.3 s per call. Heavy CPU use by other programs (e.g. a big Python job) slows Edge and YouTube a lot.
- **YouTube is pre-loaded** when the ChatGPT server starts, so the first search is quick.
- **Ads:** `youtube_play` doesn't wait them out. It reports "AD is playing" right away, and a background helper presses
  "Skip" as soon as YouTube shows it. Unskippable ads still play (5–15 s) before the video.
- **Model choice in ChatGPT:** use **Instant** for control and watching (pick it once in ChatGPT's model menu). Every
  screenshot reply starts with "⚡ INSTANT MODE: act now…", and every frame batch ends with "⚡ Glance… then call next_batch
  again", so the model keeps acting quickly. A tool can't change the model's thinking level; Thinking or Pro models take 5–30 s per step.
- **The tunnel can drop for a moment** (it reconnects by itself). A call made at that moment fails, and
  ChatGPT just needs to try again. For a steadier link, use a Cloudflare named tunnel (needs a Cloudflare account and a domain).
- **Ports:** 8791 for HTTP. Port 8770 is used by another program (probably LaptopExecutor) and is left alone.
- **Logs:** `%USERPROFILE%\.video-watch\logs\`.

## 4. Use it

1. Open a video (YouTube, a Reel, ...) and click the extension icon. The badge shows **ON**.
   (Click again to stop. Sound keeps playing normally.)
2. Ask Claude, for example: *"Watch this video and pause when the scene changes to the kitchen."*

Claude calls `start_watch`, subscribes once to `ws://127.0.0.1:8765/events`, and then receives
a line like this every few seconds, with no further requests:

```
BATCH #12 | video 0:33.0-0:36.0 | 13 frames (2 unchanged skipped) | SCENE CUT at 0:34.2 | audio -18 dB (SOUND CHANGE +9 dB) | image: ...\sheet_00012.jpg
```

Other events: `PAUSED`, `SEEKED`, `NEW VIDEO on page`, `QUIET` (nothing changed for 30 s), `VIDEO ENDED`.

## Tools

| Tool | What it does |
|---|---|
| `youtube_play(query, pick=1, watch=False)` | **one call:** search YouTube → first real video (skips ads, Shorts and Mixes) → playing, and skippable ads are skipped automatically. `watch=True` also starts streaming. A wrong video? Use `pick=2`. |
| `audio_test()` / `audio_test_answer()` | hearing test: a 5 s WAV clip (speech + music + doorbell) as real MCP audio, no transcript. |
| `audio_blind_test()` / `audio_blind_test_answer()` | blind hearing test: every call makes a new random clip (random sentence, music key or none, random sound effect at a random time) sent as an embedded WAV file. The answer is only revealed by the answer tool. |
| `audio_only_test` / `mixed_media_test` / `audio_format_test(format)` / `audio_small_test` | native-audio diagnostics: audio item with no text; text + PNG + WAV together; WAV / MP3 (needs `lameenc`, skipped otherwise) / raw PCM (`audio/L16`); a 100 ms 3 KB WAV. Each call logs item types, MIME types, sizes, sha256 and the serialized JSON in `logsudio_diag.log`. |
| `audio_test_native` / `audio_test_base64` / `audio_test_file` | audio delivery diagnostics: native MCP audio item; the speech part as Base64 text (~20k chars, 8 kHz 8-bit WAV, with sha256); a resource link + embedded blob + private download URL (`/files/<secret>/audio_test.wav`). Every call and download is logged with sizes and sha256 in `logsudio_diag.log`. |
| `browser_open(url)` | open a site in the AI's own Edge window |
| `browser_look()` | one screenshot with numbered clickable elements + "is a video playing?" |
| `browser_click(index / text / x,y)`, `browser_type`, `browser_press`, `browser_scroll`, `browser_back` | drive the page |
| `video_status` | browser/extension connection, where the video is, archive size |
| `start_watch(source="auto", fps=3, width=384, batch_seconds=3, change_threshold=3, archive_fps=30, ...)` | start automatic delivery (`browser` or `extension`); sends only what changed |
| `stop_watch` | stop it |
| `next_batch` | pull version of the feed, for clients that can't subscribe |
| `get_frames(start, end, count)` | exact archived frames between two video times (up to 30 fps) |
| `snapshot(width)` | full-resolution still of the current frame |
| `play`, `pause`, `seek(seconds)`, `seek_by(delta)`, `set_speed(rate)` | playback control |

## Capture optimizations

- Frames are read straight from the captured video track, so capture runs at full rate even though the capture page is hidden.
- Each frame is cropped to the `<video>` element, without letterbox bars or the rest of the page.
- **Change-driven (browser mode):** every frame gets a 64×36 colour fingerprint.
  - A frame counts as new only if it changed: either the whole picture changed, or a small part clearly moved (a mouth, an eye or a hand on a still background). Only 2 of about 2,300 spots need to change. This suits animation, which holds each drawing for 2–3 frames.
  - Candidate frames are checked at twice the requested fps (6/s for `fps=3`). If more changed than the budget allows, the **most different** ones are kept, and scene cuts are always kept.
  - A batch goes out **about 0.6 s after a scene cut**. Otherwise it goes out every `batch_seconds`, and only if something changed. While nothing moves, **nothing is sent**.
  - Defaults are tuned for reels and animation: 3 fps, 384 px. Raise `fps` for fast action. The archive skips only identical frames, and it is cleared when a new watch starts.
  - The Chrome-extension path still uses the older fixed 3-second batches.
- Each batch is one contact-sheet image, with frames numbered and time-stamped and a red border on scene cuts.
- If Edge stops sending frames (this can happen after page switches), a watchdog restarts the screencast after 2.5 s.
- Archive frames are dropped rather than queued when the link is busy, so the AI never falls behind on stale data.
- Loudness is measured per batch, and jumps of 6 dB or more are flagged, a cheap proxy for "the music changed".
- Old archive frames are deleted after `archive_seconds` (default 10 min).

## Limits

- The AI sees pictures plus loudness, not the sound itself. It can't hear words or music yet. Run `audio_test` to find out whether your chat can take raw audio clips.
  In browser mode there is no loudness either, because Edge's screencast carries no audio.
- The AI reacts a few seconds after something happens. The archive still pins the exact frame, so seeking back is precise.
- Each image uses context. With change-driven sending at 3 fps, calm scenes cost almost nothing, so expect roughly 20–40 minutes of continuous watching per conversation.
  Raise `batch_seconds`, lower `fps` or `width`, or raise `change_threshold` to go longer.
- DRM-protected players (Netflix and some others) show black frames to tab capture.
- Video inside an iframe is controlled correctly, but it isn't cropped (the whole tab is sent).

## Testing without Chrome extension

`test/harness.html` runs the real capture engine on a synthetic video, and `test/mcp_client_test.py`
spawns the server like Claude Code does and calls every tool:

```powershell
%USERPROFILE%\.video-watch\venv\Scripts\python.exe -m http.server 8766 --bind 127.0.0.1   # in this folder
%USERPROFILE%\.video-watch\venv\Scripts\python.exe test\mcp_client_test.py 20
# then open http://127.0.0.1:8766/test/harness.html
```
