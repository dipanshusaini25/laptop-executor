"""Video Watch MCP server.

One process, two jobs:
  1. MCP server over stdio  -> gives the AI tools (start_watch, get_frames, pause, seek, ...)
  2. WebSocket server on 127.0.0.1:8765
       /ext     <- the Chrome extension streams frames + video state here
       /events  -> pushes one text line per event (new batch, scene cut, ended...)
                   so an AI client can subscribe once and receive frames automatically.

Never print to stdout: stdout is the MCP channel. Logs go to stderr.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import struct
import sys
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import mcp.types as mtypes
from mcp.server.mcpserver import Audio, Context, Image, MCPServer
from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed

from browser_mode import BrowserController
from pipeline import FramePipeline
from listen import LISTENER

HOST = "127.0.0.1"
PORT = int(os.environ.get("VIDEO_WATCH_PORT", "8765"))
DATA = Path(os.environ.get("VIDEO_WATCH_DATA", Path.home() / ".video-watch" / "data"))
EVENTS_URL = f"ws://{HOST}:{PORT}/events"


def log(*a: Any) -> None:
    print("[video-watch]", *a, file=sys.stderr, flush=True)


def fmt_t(t: float | None) -> str:
    if t is None:
        return "?"
    t = max(0.0, float(t))
    m, s = divmod(t, 60)
    h, m = divmod(int(m), 60)
    return f"{h}:{m:02d}:{s:04.1f}" if h else f"{m}:{s:04.1f}"


@dataclass
class ArchivedFrame:
    seq: int
    wall: float
    media: float | None
    path: Path
    scene: bool


@dataclass
class Sheet:
    seq: int
    path: Path
    header: dict


@dataclass
class State:
    ext: ServerConnection | None = None
    ext_info: dict = field(default_factory=dict)
    video: dict = field(default_factory=dict)
    watch: dict | None = None
    archive: deque[ArchivedFrame] = field(default_factory=deque)
    archive_seconds: float = 600.0
    archive_seq: int = 0
    dup_skipped: int = 0
    sheets: deque[Sheet] = field(default_factory=lambda: deque(maxlen=200))
    sheet_cond: asyncio.Condition = field(default_factory=asyncio.Condition)
    last_returned_sheet: int = 0
    subscribers: set[ServerConnection] = field(default_factory=set)
    pending: dict[int, asyncio.Future] = field(default_factory=dict)
    next_id: int = 1
    quiet_since: float | None = None
    last_quiet_note: float = 0.0
    source: str | None = None  # 'extension' or 'browser' while watching
    browser: BrowserController | None = None
    pipeline: FramePipeline | None = None


S = State()


# ---------------------------------------------------------------- storage

def reset_data_dir() -> None:
    for sub in ("frames", "sheets", "snapshots"):
        d = DATA / sub
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True, exist_ok=True)
    (DATA / "events.jsonl").write_text("", encoding="utf-8")


def clear_archive() -> None:
    """A new watch starts a new recording: get_frames must never return frames of an earlier video."""
    while S.archive:
        try:
            S.archive.popleft().path.unlink(missing_ok=True)
        except OSError:
            pass


def prune_archive() -> None:
    if not S.archive:
        return
    newest = S.archive[-1].wall
    while S.archive and newest - S.archive[0].wall > S.archive_seconds:
        old = S.archive.popleft()
        try:
            old.path.unlink(missing_ok=True)
        except OSError:
            pass


# ---------------------------------------------------------------- events (push)

async def emit(kind: str, line: str, **data: Any) -> None:
    """Push one human-readable line to every /events subscriber and log it to events.jsonl."""
    rec = {"type": kind, "time": time.time(), "line": line, **data}
    try:
        with open(DATA / "events.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, default=str) + "\n")
    except OSError as e:
        log("events.jsonl write failed:", e)
    dead = []
    for ws in list(S.subscribers):
        try:
            await ws.send(line)
        except ConnectionClosed:
            dead.append(ws)
    for ws in dead:
        S.subscribers.discard(ws)


# ---------------------------------------------------------------- extension link

async def ext_command(cmd: str, args: dict | None = None, timeout: float = 8.0) -> dict:
    if S.ext is None:
        raise RuntimeError(
            "The Chrome extension is not connected. Open the video tab in Chrome and click the "
            "'Video Watch for AI' toolbar icon (badge shows ON)."
        )
    cid = S.next_id
    S.next_id += 1
    fut: asyncio.Future = asyncio.get_running_loop().create_future()
    S.pending[cid] = fut
    try:
        await S.ext.send(json.dumps({"type": "cmd", "id": cid, "cmd": cmd, "args": args or {}}))
        reply = await asyncio.wait_for(fut, timeout)
    finally:
        S.pending.pop(cid, None)
    if not reply.get("ok"):
        raise RuntimeError(reply.get("error") or f"{cmd} failed")
    return reply.get("result") or {}


async def store_archive(header: dict, jpeg: bytes) -> None:
    S.archive_seq += 1
    p = DATA / "frames" / f"f{S.archive_seq:07d}.jpg"
    p.write_bytes(jpeg)
    S.archive.append(
        ArchivedFrame(S.archive_seq, header.get("wall", time.time()), header.get("media"), p, bool(header.get("scene")))
    )
    S.dup_skipped = header.get("dup_skipped_total", S.dup_skipped)
    prune_archive()


async def store_sheet(header: dict, jpeg: bytes) -> None:
    seq = int(header.get("seq", 0))
    p = DATA / "sheets" / f"sheet_{S.source or 'x'}_{seq:05d}.jpg"
    p.write_bytes(jpeg)
    sheet = Sheet(seq, p, header)
    S.sheets.append(sheet)
    S.quiet_since = None
    async with S.sheet_cond:
        S.sheet_cond.notify_all()
    await emit("batch", describe_sheet(sheet, "push"), seq=seq, path=str(p), header=header)


async def handle_binary(msg: bytes) -> None:
    (hlen,) = struct.unpack(">I", msg[:4])
    header = json.loads(msg[4 : 4 + hlen].decode("utf-8"))
    jpeg = msg[4 + hlen :]
    kind = header.get("kind")
    if kind == "archive":
        await store_archive(header, jpeg)
    elif kind == "sheet":
        await store_sheet(header, jpeg)


# Short nudges sent with every screenshot / frame batch. The thinking level itself is picked by the
# user in ChatGPT (Instant); these keep the model from deliberating between quick control steps.
FAST_NOTE = "⚡ INSTANT MODE: act now - pick the element number and call the next tool. No long reasoning."
WATCH_NOTE = "⚡ Glance at the frames, react in one short line only if something matters, then call next_batch again right away."


def describe_sheet(sh: Sheet, audio_channel: str = "pull") -> str:
    h = sh.header
    frames = h.get("frames", [])
    parts = [
        f"BATCH #{sh.seq}",
        f"video {fmt_t(h.get('media_from'))}-{fmt_t(h.get('media_to'))}",
        f"{len(frames)} frames" + (f" ({h.get('dup_skipped', 0)} unchanged skipped)" if h.get("dup_skipped") else ""),
    ]
    heard = LISTENER.take(audio_channel)
    cuts = [fmt_t(f.get("media")) for f in frames if f.get("scene")]
    if cuts:
        parts.append("SCENE CUT at " + ", ".join(cuts))
    a = h.get("audio") or {}
    if a.get("avg_db") is not None:
        s = f"audio {a['avg_db']:.0f} dB"
        if a.get("jump_db") is not None and abs(a["jump_db"]) >= 6:
            s += f" (SOUND CHANGE {a['jump_db']:+.0f} dB)"
        parts.append(s)
    if h.get("paused"):
        parts.append("paused")
    if h.get("trigger"):
        parts.append({"cut": "sent early: scene cut", "full": "sent early: lots of change",
                      "timer": "changes since last batch"}.get(h["trigger"], h["trigger"]))
    parts.append(f"image: {sh.path}")
    _txt = " | ".join(parts)
    if heard:
        _txt += "\n" + "\n".join(f"  {fmt_t(a)}-{fmt_t(b)} {t}" if a != b else f"  {fmt_t(a)} {t}" for a, b, t in heard)
    elif LISTENER.status not in ("on", "off"):
        _txt += f"\n  (audio: {LISTENER.status})"
    return _txt


async def handle_text(raw: str) -> None:
    msg = json.loads(raw)
    t = msg.get("type")
    if t == "reply":
        fut = S.pending.get(msg.get("id"))
        if fut and not fut.done():
            fut.set_result(msg)
    elif t == "hello":
        S.ext_info = msg
        await emit("connected", f"EXTENSION CONNECTED | tab: {msg.get('title', '?')}", info=msg)
    elif t == "state":
        S.video = msg.get("state") or {}
    elif t == "batch_empty":
        await empty_batch(msg)
    elif t == "event":
        await video_event(msg.get("event"), msg)


async def empty_batch(msg: dict) -> None:
    now = time.time()
    if S.quiet_since is None:
        S.quiet_since = now
    if now - S.quiet_since >= 30 and now - S.last_quiet_note >= 30:
        S.last_quiet_note = now
        await emit(
            "quiet",
            f"QUIET | no visual change for {now - S.quiet_since:.0f}s | video at {fmt_t(msg.get('media'))}"
            + (" (paused)" if msg.get("paused") else ""),
        )


async def video_event(ev: str | None, msg: dict) -> None:
    at = fmt_t(msg.get("media"))
    line = {
        "ended": f"VIDEO ENDED at {at}",
        "pause": f"PAUSED at {at}",
        "play": f"PLAYING from {at}",
        "seeked": f"SEEKED to {at}",
        "looped": f"VIDEO LOOPED back to {at} (short videos replay; the AI may scroll to the next one)",
        "video_changed": f"NEW VIDEO on page ({msg.get('detail', '')})",
        "capture_stopped": "CAPTURE STOPPED (tab closed or capture ended)",
    }.get(ev or "", f"{str(ev).upper()} at {at}")
    await emit(ev or "event", line, detail=msg)


async def ext_handler(ws: ServerConnection) -> None:
    if S.ext is not None:
        try:
            await S.ext.close(4000, "replaced by a new capture")
        except Exception:
            pass
    S.ext = ws
    log("extension connected")
    try:
        if S.watch and S.source == "extension":  # resume a watch that was running before a reconnect
            await ws.send(json.dumps({"type": "cmd", "id": 0, "cmd": "watch_start", "args": S.watch}))
        async for msg in ws:
            try:
                if isinstance(msg, bytes):
                    await handle_binary(msg)
                else:
                    await handle_text(msg)
            except Exception as e:  # keep the link alive on one bad message
                log("bad message:", repr(e))
    except ConnectionClosed:
        pass
    finally:
        if S.ext is ws:
            S.ext = None
            for fut in S.pending.values():
                if not fut.done():
                    fut.set_result({"ok": False, "error": "extension disconnected"})
            await emit("disconnected", "EXTENSION DISCONNECTED")
        log("extension disconnected")


async def events_handler(ws: ServerConnection) -> None:
    S.subscribers.add(ws)
    try:
        await ws.send(
            f"SUBSCRIBED | extension {'connected' if S.ext else 'NOT connected'} | "
            f"watching {'yes' if S.watch else 'no'}"
        )
        await ws.wait_closed()
    finally:
        S.subscribers.discard(ws)


async def router(ws: ServerConnection) -> None:
    path = ws.request.path if ws.request else "/"
    origin = ws.request.headers.get("Origin", "") if ws.request else ""
    if path.startswith("/ext"):
        # Only our extension may stream in. Web pages send their own origin and are refused.
        test_ok = "--allow-test-page" in sys.argv and origin in ("null", f"http://{HOST}:8766")
        if not origin.startswith("chrome-extension://") and not test_ok:
            await ws.close(4003, "forbidden origin")
            return
        await ext_handler(ws)
    elif path.startswith("/events"):
        # Browsers always send Origin; refusing it keeps web pages from reading the feed.
        if origin:
            await ws.close(4003, "forbidden origin")
            return
        await events_handler(ws)
    else:
        await ws.close(4004, "unknown path")


# ---------------------------------------------------------------- MCP tools

INSTRUCTIONS = f"""Video Watch lets you find, watch and control videos.

Two sources of video:
 * browser   - your OWN Edge window that you drive yourself (no help from the user needed).
 * extension - a tab in the user's Chrome that they shared by clicking the extension icon.

CONTROL MODE (finding the video): browser_open(url) returns ONE screenshot with yellow numbered
markers + a list of clickable elements -> browser_click(index) / browser_type / browser_press /
browser_scroll / browser_back. Every action already returns the new screenshot: no separate look needed.

YOUTUBE: to play something on YouTube call youtube_play(query) - ONE call does search + pick + play
(add watch=True to also start streaming). Wrong video -> youtube_play(query, pick=2).

ACT FAST - controlling the page is simple and needs no long reasoning:
 * look at the screenshot, pick the element number, act. One short step per call.
 * open result pages directly by URL (YouTube: https://www.youtube.com/results?search_query=...)
   instead of clicking a search box and typing.
 * don't explain or plan between steps; only report to the user when the task is done or blocked.
The first time a site needs a login, ask the user to log in once in that Edge window (it remembers).

WATCH MODE (once a video is on screen): start_watch(source='browser') waits for the video to play,
then streams it. While watching you can still use browser_click/scroll (e.g. next Reel).

To watch continuously ("watch this and tell me when X"):
 1. call start_watch (defaults: 5 fps, small deduplicated frames, one contact-sheet image every 3 s)
 2. subscribe ONCE to the push feed {EVENTS_URL} (in Claude Code: the Monitor tool with a ws source).
    Every line is an event. BATCH lines carry the path of a contact-sheet JPEG (frames in time order,
    each labelled with its video timestamp; a red border marks a scene cut). Open the image to look.
    Clients without a push feed (e.g. ChatGPT/Codex) call next_batch in a loop instead: each call
    waits for and returns the newest contact sheet as an image.
 3. react: pause / seek / answer the user. If you fall behind, skip to the newest batch.
 4. VIDEO ENDED means stop; call stop_watch.
Every frame is also archived at up to 30 fps: use get_frames(start, end) for a precise look at any
moment and snapshot() for a full-resolution still of the current frame.
"""

mcp = MCPServer(name="video-watch", instructions=INSTRUCTIONS)


def video_summary() -> str:
    v = S.video
    live = None
    if S.source == "browser" and S.browser and S.browser.vstate:
        v = S.browser.vstate          # the stream's poller keeps this current (S.video is event-only)
        live = S.browser.media_time()
    if not v:
        return "no video state yet"
    status = "ended" if v.get("ended") else ("paused" if v.get("paused") else "playing")
    at = live if live is not None else v.get("currentTime")
    return (
        f"{status} at {fmt_t(at)} / {fmt_t(v.get('duration'))}, speed {v.get('rate', 1)}x, "
        f"title: {v.get('title', '?')}, url: {v.get('url', '?')}"
    )


@mcp.tool(structured_output=False)
async def video_status() -> str:
    """Connection status, current video position/state, watch settings and archive size."""
    br = S.browser
    browser_line = "not started (browser_open starts it)"
    if br and br.page is not None and not br.page.is_closed():
        browser_line = f"connected on port {br.port}: {await br.page.title()} | {br.page.url}"
        if S.source != "browser":
            S.video = await br.video_state() or S.video
    lines = [
        f"controlled browser: {browser_line}",
        f"extension: {'connected' if S.ext else 'not connected (optional: user clicks the toolbar icon on a Chrome tab)'}",
        f"streaming from: {S.source or 'nothing'}",
        f"video: {video_summary()}",
        f"watching: {json.dumps(S.watch) if S.watch else 'no'}",
        f"push feed: {EVENTS_URL} ({len(S.subscribers)} subscriber(s))",
        f"archive: {len(S.archive)} frames"
        + (f", video {fmt_t(S.archive[0].media)}-{fmt_t(S.archive[-1].media)}" if S.archive else "")
        + f", unchanged frames skipped so far: {S.dup_skipped}",
        f"batches received: {S.sheets[-1].seq if S.sheets else 0}",
        f"data folder: {DATA}",
    ]
    return "\n".join(lines)


def get_browser() -> BrowserController:
    if S.browser is None:
        S.browser = BrowserController(DATA, port=int(os.environ.get("VIDEO_WATCH_BROWSER_PORT", "9223")))
    return S.browser


async def browser_event(ev: str, msg: dict) -> None:
    if S.browser and S.browser.vstate:
        S.video = S.browser.vstate
    await video_event(ev, msg)


async def start_browser_stream(cfg: dict) -> None:
    br = get_browser()
    if S.pipeline:
        S.pipeline.stop()
    S.pipeline = FramePipeline(store_archive, store_sheet, empty_batch, br.media_time, lambda: br.vstate)
    S.pipeline.configure({"archiveFps": cfg["archiveFps"], "archiveWidth": cfg["archiveWidth"]})
    S.pipeline.start()
    S.pipeline.watch_start(cfg)
    await br.start_stream(S.pipeline.submit, browser_event)


async def stop_streams() -> None:
    await LISTENER.stop()
    if S.pipeline:
        S.pipeline.stop()
        S.pipeline = None
    if S.browser:
        await S.browser.stop_stream()
    if S.ext and S.source == "extension":
        try:
            await ext_command("watch_stop")
        except Exception:
            pass


@mcp.tool(structured_output=False)
async def start_watch(
    source: str = "auto",
    wait_for_play_seconds: float = 20.0,
    fps: float = 3.0,
    width: int = 384,
    batch_seconds: float = 3.0,
    change_threshold: float = 3.0,
    archive_fps: float = 30.0,
    listen: bool = True,
    language: str = "auto",
    archive_width: int = 640,
    archive_seconds: int = 600,
) -> str:
    """Start automatic frame delivery until the video ends or stop_watch is called.
    Sends only what CHANGED: unchanged frames (held animation drawings, static shots) are dropped and
    the most different frames are kept. A batch goes out early on a scene cut or when lots changed,
    otherwise at most every batch_seconds; nothing is sent while nothing changes.
    Defaults (3 fps, 384 px) suit reels and animation; raise fps for fast action.

    source: 'browser' (your own Edge window), 'extension' (the user's shared Chrome tab), or 'auto'
      (the extension if connected, otherwise the browser).
    wait_for_play_seconds: browser only - wait this long for the video to start playing before streaming.
    fps: at most this many frames per second are sent to you (1-10). width: frame width in px.
    change_threshold: how different a frame must be to count as new (also catches small moving parts
      such as a mouth or hand on a still background). Lower = more frames.
    archive_fps / archive_width: rate and size of the full on-disk recording used by get_frames.
    archive_seconds: how much recent video the archive keeps.
    """
    if source == "auto":
        source = "extension" if S.ext else "browser"
    if source not in ("browser", "extension"):
        raise ValueError("source must be 'browser', 'extension' or 'auto'")
    cfg = {
        "liveFps": max(0.5, min(float(fps), 10.0)),
        "liveWidth": max(160, min(int(width), 960)),
        "batchSeconds": max(1.0, min(float(batch_seconds), 30.0)),
        "liveDup": max(0.0, float(change_threshold)),
        "archiveFps": max(1.0, min(float(archive_fps), 60.0)),
        "archiveWidth": max(160, min(int(archive_width), 1920)),
    }
    S.archive_seconds = max(10, int(archive_seconds))
    await stop_streams()
    clear_archive()
    # next_batch must never hand out a batch from an earlier watch
    S.last_returned_sheet = S.sheets[-1].seq if S.sheets else S.last_returned_sheet
    note = ""
    if source == "extension":
        await ext_command("watch_start", cfg)
    else:
        br = get_browser()
        await br.ensure()
        vs = await br.wait_for_playing(max(0.0, min(float(wait_for_play_seconds), 120.0)))
        if listen:
            LISTENER.starter = asyncio.create_task(LISTENER.start(br.page, language))
        if vs is None:
            raise RuntimeError("No video is visible in the controlled browser. Use browser_look / browser_click "
                               "to open one first.")
        if vs["paused"] or vs["ended"]:
            note = " (video is not playing yet; frames will flow once it plays - call play() to start it)"
        S.video = vs
        await start_browser_stream(cfg)
    S.source, S.watch = source, cfg
    await emit("watch_started", f"WATCH STARTED from {source} | {cfg['liveFps']} fps, {cfg['liveWidth']}px, "
                                f"batch every {cfg['batchSeconds']}s{note}")
    return (
        f"Watching ({source}){note}. {video_summary()}\n"
        f"Subscribe once to the push feed: {EVENTS_URL}\n"
        f"(Claude Code: Monitor with ws url {EVENTS_URL}.) Each BATCH line names a contact-sheet image to open.\n"
        f"No push support? Call next_batch repeatedly."
    )


@mcp.tool(structured_output=False)
async def stop_watch() -> str:
    """Stop automatic frame delivery (the 30 fps archive keeps recording while the tab is captured)."""
    await stop_streams()
    S.watch, S.source = None, None
    await emit("watch_stopped", "WATCH STOPPED")
    return "Stopped live delivery."


@mcp.tool(structured_output=False)
async def next_batch(timeout_seconds: float = 20.0) -> list:
    """Pull alternative to the push feed: wait for the next contact sheet newer than the last one
    returned, and return it as an image. Skips straight to the newest if several are waiting."""
    deadline = time.monotonic() + max(1.0, min(timeout_seconds, 120.0))
    async with S.sheet_cond:
        while not (S.sheets and S.sheets[-1].seq > S.last_returned_sheet):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                heard = LISTENER.take("pull")
                audio = "\n" + "\n".join(f"  {fmt_t(a)}-{fmt_t(b)} {t}" for a,b,t in heard) if heard else f"\n  (audio: {LISTENER.status})"
                return [f"Nothing changed on screen for {timeout_seconds:.0f}s. {video_summary()}{audio}\n{WATCH_NOTE}"]
            try:
                await asyncio.wait_for(S.sheet_cond.wait(), remaining)
            except asyncio.TimeoutError:
                heard = LISTENER.take("pull")
                audio = "\n" + "\n".join(f"  {fmt_t(a)}-{fmt_t(b)} {t}" for a,b,t in heard) if heard else f"\n  (audio: {LISTENER.status})"
                return [f"Nothing changed on screen for {timeout_seconds:.0f}s. {video_summary()}{audio}\n{WATCH_NOTE}"]
    sh = S.sheets[-1]
    skipped = sh.seq - S.last_returned_sheet - 1
    S.last_returned_sheet = sh.seq
    note = f" ({skipped} older batch(es) skipped to catch up)" if skipped > 0 else ""
    return [describe_sheet(sh) + note + "\n" + WATCH_NOTE, Image(path=sh.path)]


@mcp.tool(structured_output=False)
async def get_frames(start: float, end: float, count: int = 6) -> list:
    """Return up to `count` archived frames (max 30) spread evenly between video times `start` and
    `end` in seconds. Use it to inspect a moment precisely, e.g. around a scene cut."""
    count = max(1, min(int(count), 30))
    if end < start:
        start, end = end, start
    pool = [f for f in S.archive if f.media is not None and start - 0.5 <= f.media <= end + 0.5]
    if not pool:
        span = f"{fmt_t(S.archive[0].media)}-{fmt_t(S.archive[-1].media)}" if S.archive else "empty"
        return [f"No archived frames between {fmt_t(start)} and {fmt_t(end)}. Archive covers: {span}."]
    targets = [start + (end - start) * i / max(1, count - 1) for i in range(count)] if count > 1 else [start]
    chosen: list[ArchivedFrame] = []
    for t in targets:
        best = min(pool, key=lambda f: abs(f.media - t))
        if best not in chosen:
            chosen.append(best)
    chosen.sort(key=lambda f: f.media)
    out: list = [f"{len(chosen)} frame(s) from {fmt_t(start)}-{fmt_t(end)} (unchanged frames are stored once):"]
    for f in chosen:
        out.append(f"video {fmt_t(f.media)} ({f.media:.2f}s)" + (" - scene cut" if f.scene else ""))
        out.append(Image(path=f.path))
    return out


@mcp.tool(structured_output=False)
async def snapshot(width: int = 1280) -> list:
    """Grab the current frame of the video at high resolution (for reading small text, faces, etc.)."""
    width = max(160, min(int(width), 3840))
    if use_browser():
        data, media = await get_browser().snapshot(width)
    else:
        r = await ext_command("snapshot", {"width": width})
        data, media = base64.b64decode(r["jpeg_b64"]), r.get("media")
    p = DATA / "snapshots" / f"snap_{int(time.time() * 1000)}.jpg"
    p.write_bytes(data)
    return [f"Snapshot at video {fmt_t(media)} ({p})", Image(data=data, format="jpeg")]


def use_browser() -> bool:
    """Which source do playback commands go to?"""
    if S.source:
        return S.source == "browser"
    if S.ext:
        return False
    return True


async def _control(cmd: str, args: dict | None = None) -> str:
    if use_browser():
        S.video = await get_browser().video_control(cmd, args) or S.video
    else:
        r = await ext_command(cmd, args)
        S.video = r.get("state") or S.video
    return f"OK: {cmd}. Now {video_summary()}"


@mcp.tool(structured_output=False)
async def play() -> str:
    """Resume playback."""
    return await _control("play")


@mcp.tool(structured_output=False)
async def pause() -> str:
    """Pause the video."""
    return await _control("pause")


@mcp.tool(structured_output=False)
async def seek(seconds: float) -> str:
    """Jump to an absolute video time in seconds."""
    return await _control("seek", {"t": float(seconds)})


@mcp.tool(structured_output=False)
async def seek_by(delta_seconds: float) -> str:
    """Jump relative to the current time, e.g. -5 to rewind five seconds."""
    return await _control("seek_by", {"delta": float(delta_seconds)})


@mcp.tool(structured_output=False)
async def set_speed(rate: float) -> str:
    """Set playback speed (0.25-4). Slowing down gives you more frames per second of video."""
    return await _control("speed", {"rate": max(0.0625, min(float(rate), 16.0))})


# ---------------------------------------------------------------- control mode (own browser)

@mcp.tool(structured_output=False)
async def browser_open(url: str, look: bool = True) -> list:
    """Open a URL in your own controlled Edge window and return the screenshot + numbered elements
    in the same call. Go straight to result pages, e.g. https://www.youtube.com/results?search_query=cats
    instead of typing into a search box."""
    r = await get_browser().open(url)
    return await _maybe_look(f"Opened: {r['title']} | {r['url']}", look)


@mcp.tool(structured_output=False)
async def browser_look(max_width: int = 1024) -> list:
    """See the controlled browser: ONE screenshot with yellow numbered markers on clickable elements,
    the element list, and whether a video is visible/playing. Use the numbers with browser_click."""
    text, jpeg = await get_browser().look(max_width=max(480, min(int(max_width), 1920)))
    return [FAST_NOTE + "\n" + text, Image(data=jpeg, format="jpeg")]


@mcp.tool(structured_output=False)
async def youtube_play(query: str, pick: int = 1, watch: bool = False, look: bool = True) -> list:
    """FASTEST way to play something on YouTube - ONE call: searches, opens result number `pick`
    (ads and Shorts skipped), skips a skippable ad, waits until it plays, and returns the top results
    plus a screenshot. Use this instead of browser_open/look/click for "play X on YouTube".
    watch=True also starts streaming the video to you (same as start_watch) in the same call.
    Wrong video? Call again with pick=2, 3, ... (same query is fast)."""
    br = get_browser()
    # a new video means a new watch: stop any stream still running (e.g. the client reconnected
    # without stop_watch) - a screencast left running while the page switches can stall playback
    await stop_streams()
    S.watch = None
    r = await br.youtube_play(query, pick=pick)
    lines = [f"YouTube '{query}': search {r['seconds_search']}s, total {r['seconds_total']}s"]
    for i, res in enumerate(r["results"], 1):
        mark = "▶" if res["id"] == r["picked"]["id"] else " "
        lines.append(f" {mark}{i}. {res['title']}" + (f" - {res['channel']}" if res["channel"] else ""))
    vs = r["video"]
    if r["ad"]:
        lines.append("An AD is playing first. It is skipped automatically as soon as YouTube allows; "
                     "don't wait for it - the video follows by itself.")
    elif vs and not vs["paused"]:
        lines.append(f"PLAYING: {r['picked']['title']} at {vs['currentTime']:.1f}s / {vs['duration'] or 0:.0f}s")
    else:
        lines.append(f"STARTING: {r['picked']['title']} (still buffering; it plays by itself in a moment)")
    lines.append(r["url"])
    if watch:
        lines.append(await start_watch(source="browser", wait_for_play_seconds=30 if r["ad"] else 8))
    return await _maybe_look("\n".join(lines), look)


async def _maybe_look(result: str, look: bool) -> list:
    """Act + see in ONE tool call (saves a full round trip per step)."""
    if not look:
        return [result]
    try:
        text, jpeg = await get_browser().look()
    except Exception as e:  # the action itself worked; don't turn a screenshot hiccup into a failure
        return [f"{result}\n(screenshot failed: {type(e).__name__}; call browser_look to see the page)"]
    return [FAST_NOTE + "\n" + result + "\n\n" + text, Image(data=jpeg, format="jpeg")]


@mcp.tool(structured_output=False)
async def browser_click(index: int | None = None, text: str | None = None,
                        x: float | None = None, y: float | None = None, look: bool = True) -> list:
    """Click in the controlled browser: by element `index` from the last browser_look (preferred),
    by visible `text`, or at pixel `x`,`y` of the last browser_look screenshot.
    Returns the new screenshot + element list in the same call (look=False to skip)."""
    return await _maybe_look(await get_browser().click(index=index, text=text, x=x, y=y), look)


@mcp.tool(structured_output=False)
async def browser_type(text: str, press_enter: bool = False, look: bool = True) -> list:
    """Type text into the focused field (click the field first). Returns the new screenshot too (look=False to skip)."""
    return await _maybe_look(await get_browser().type_text(text, press_enter=press_enter), look)


@mcp.tool(structured_output=False)
async def browser_press(key: str, look: bool = True) -> list:
    """Press a key, e.g. Enter, Escape, ArrowDown (next Reel/Short), Space, k. Returns the new screenshot (look=False to skip)."""
    return await _maybe_look(await get_browser().press(key), look)


@mcp.tool(structured_output=False)
async def browser_scroll(dy: int = 700, x: float | None = None, y: float | None = None, look: bool = True) -> list:
    """Scroll by dy pixels (negative = up). Optional x,y (last screenshot pixels) to scroll inside a panel.
    Returns the new screenshot too (look=False to skip)."""
    return await _maybe_look(await get_browser().scroll(dy, x, y), look)


@mcp.tool(structured_output=False)
async def browser_back() -> str:
    """Go back one page."""
    return await get_browser().back()


# ---------------------------------------------------------------- audio test

AUDIO_TEST = Path(__file__).parent / "assets" / "audio_test.wav"


def _audio_log(tool: str, ctx: Context | None, content: list) -> None:
    """Diagnostic log: what each audio tool really sent (logs/audio_diag.log)."""
    import hashlib
    parts = []
    for c in content:
        if isinstance(c, str) and c.endswith(")") and c.split("(")[0] in ("ResourceLink", "EmbeddedResource"):
            parts.append(c)
        elif isinstance(c, str):
            parts.append(f"text({len(c)} chars)")
        elif isinstance(c, Audio):
            raw = c.data if c.data is not None else Path(c.path).read_bytes()
            parts.append(f"audio(mime={c._mime_type}, {len(raw)} bytes, sha256={hashlib.sha256(raw).hexdigest()[:16]})")
        else:
            parts.append(type(c).__name__)
    rid = "?"
    try:
        rid = str(ctx.request_id) if ctx else "?"
    except Exception:
        pass
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {tool}  request={rid}  sent: {', '.join(parts)}"
    log(line)
    try:
        with open(Path.home() / ".video-watch" / "logs" / "audio_diag.log", "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def _small_wav() -> bytes:
    """The speech part of the test clip (0.6-2.5 s) as 8 kHz, 8-bit mono WAV, ~15 KB, small enough for text."""
    import io, wave
    import numpy as np
    with wave.open(str(AUDIO_TEST)) as w:
        sr = w.getframerate()
        a = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32)
    a = a[int(0.6 * sr): int(2.5 * sr)]
    a = a.reshape(-1, 2).mean(axis=1)                      # 16 kHz -> 8 kHz
    u8 = np.clip(a / 256 + 128, 0, 255).astype(np.uint8)   # 8-bit unsigned PCM
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(1); w.setframerate(8000); w.writeframes(u8.tobytes())
    return buf.getvalue()


def _public_base() -> str:
    f = Path.home() / ".video-watch" / "ngrok_token.txt"
    try:
        lines = [l.strip() for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]
        return "https://" + lines[1].removeprefix("https://").removeprefix("http://").rstrip("/")
    except (OSError, IndexError):
        return "http://127.0.0.1:8791"


@mcp.tool(structured_output=False)
async def audio_test(ctx: Context) -> list:
    """Hearing test: returns one ~5-second audio clip (WAV) with no transcript. Listen to it and say
    what you can hear: any speech (exact words), any music, and any sound effect. Then call
    audio_test_answer to check. Use this to find out whether this chat can hear raw audio."""
    out = ["Listen to this 5-second clip. Describe: (1) any speech, word for word; (2) any music; "
           "(3) any sound effect and when it happens. No transcript is given. If you only received "
           "text and no audio, say so plainly.",
           Audio(path=AUDIO_TEST, format="wav")]
    _audio_log("audio_test", ctx, out)
    return out


@mcp.tool(structured_output=False)
async def audio_test_native(ctx: Context) -> list:
    """Diagnostic 1 of 3: the test clip as a native MCP audio item ({"type":"audio","mimeType":"audio/wav"}).
    Report exactly which content items you received (text / audio / other) and their sizes."""
    out = ["DIAGNOSTIC 1 (native MCP audio). This response has 2 items: this text, then one audio item "
           f"(audio/wav, {AUDIO_TEST.stat().st_size} bytes). Report which items you actually received.",
           Audio(path=AUDIO_TEST, format="wav")]
    _audio_log("audio_test_native", ctx, out)
    return out


@mcp.tool(structured_output=False)
async def audio_test_base64(ctx: Context) -> str:
    """Diagnostic 2 of 3: the speech part of the test clip (~1.9 s, 8 kHz, 8-bit mono WAV) as plain
    Base64 TEXT between markers. Decode it yourself (e.g. with Python) to check the data arrives."""
    import base64, hashlib
    raw = _small_wav()
    b64 = base64.b64encode(raw).decode("ascii")
    text = (f"DIAGNOSTIC 2 (Base64 text). WAV, 8000 Hz, 8-bit unsigned, mono, {len(raw)} bytes, "
            f"sha256={hashlib.sha256(raw).hexdigest()}.\nBASE64_START\n{b64}\nBASE64_END")
    _audio_log("audio_test_base64", ctx, [text])
    return text


@mcp.tool(structured_output=False)
async def audio_test_file(ctx: Context) -> list:
    """Diagnostic 3 of 3: the test clip as a downloadable file: a resource link, an embedded blob
    resource, and a plain https URL. Report which of these you received and whether you can fetch the URL."""
    import base64
    url = f"{_public_base()}/files/{http_token()}/audio_test.wav"
    raw = AUDIO_TEST.read_bytes()
    out = [
        f"DIAGNOSTIC 3 (file). Items: this text, a resource_link, and an embedded resource (blob, audio/wav, "
        f"{len(raw)} bytes). Plain download URL (keep private): {url}",
        mtypes.ResourceLink(type="resource_link", name="audio_test.wav", uri=url, mime_type="audio/wav", size=len(raw)),
        mtypes.EmbeddedResource(type="resource", resource=mtypes.BlobResourceContents(
            uri="file:///audio_test.wav", mime_type="audio/wav", blob=base64.b64encode(raw).decode("ascii"))),
    ]
    _audio_log("audio_test_file", ctx, [out[0], "ResourceLink(audio/wav)", f"EmbeddedResource(audio/wav, {len(raw)} bytes)"])
    return out


@mcp.tool(structured_output=False)
async def audio_blind_test(ctx: Context) -> list:
    """BLIND hearing test. Every call makes a NEW random clip (~5-6 s, 16 kHz mono WAV): a random spoken
    sentence, music in a random key (or sometimes none), and one random sound effect at a random time.
    Nobody knows the answer in advance. The WAV comes as an embedded file. Analyse it, report what you
    found, and only THEN call audio_blind_test_answer."""
    import base64, hashlib
    import audio_blind
    raw, ans = await asyncio.to_thread(audio_blind.make_clip)
    out = [
        "BLIND TEST: a brand-new random clip, made just now. Using only this WAV file, report: "
        "(1) the exact spoken words; (2) is there music, and if so what key/tempo; (3) what sound effect "
        "and at what second. Do NOT call audio_blind_test_answer before you have answered.",
        mtypes.EmbeddedResource(type="resource", resource=mtypes.BlobResourceContents(
            uri="file:///audio_blind_test.wav", mime_type="audio/wav", blob=base64.b64encode(raw).decode("ascii"))),
    ]
    _audio_log("audio_blind_test", ctx, [out[0], f"EmbeddedResource(audio/wav, {len(raw)} bytes, sha256={hashlib.sha256(raw).hexdigest()[:16]})"])
    return out


@mcp.tool(structured_output=False)
async def audio_blind_test_answer() -> str:
    """Answer key for the LAST audio_blind_test clip. Call only after you have reported your analysis."""
    import audio_blind
    a = audio_blind.read_answer()
    if not a:
        return "No blind test has been run yet. Call audio_blind_test first."
    return ("Answer for the clip made " + a["made"] + ":\n"
            f"- speech ({a['speech_seconds'][0]}-{a['speech_seconds'][1]} s): \"{a['speech']}\"\n"
            f"- music: {a['music']}\n"
            f"- sound effect: {a['effect']} at {a['effect_at_seconds']} s\n"
            f"- duration: {a['duration_seconds']} s\n"
            "Score each part honestly: exact words, music yes/no, effect type, effect time.")


# ---- native-audio diagnostics: these return real MCP audio items built by hand, and log the exact
# ---- serialized response, so we can see what leaves the server for each variant.

def _wav_bytes(pcm16: bytes, sr: int = 16000) -> bytes:
    import io, wave
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr); w.writeframes(pcm16)
    return buf.getvalue()


def _test_pcm16() -> bytes:
    import wave
    with wave.open(str(AUDIO_TEST)) as w:
        return w.readframes(w.getnframes())


def _audio_item(raw: bytes, mime: str) -> "mtypes.AudioContent":
    import base64
    return mtypes.AudioContent(type="audio", data=base64.b64encode(raw).decode("ascii"), mime_type=mime)


def _log_structure(tool: str, ctx: Context | None, items: list) -> None:
    """Log each outgoing item (type, MIME, payload size, sha256) and the serialized JSON with data shortened."""
    import base64, hashlib
    rows, shape = [], []
    for it in items:
        d = it.model_dump(by_alias=True, exclude_none=True, mode="json")
        if "data" in d:
            raw = base64.b64decode(d["data"])
            rows.append(f"{d['type']}({d.get('mimeType')}, {len(raw)} bytes, base64 {len(d['data'])} chars, sha256={hashlib.sha256(raw).hexdigest()[:16]})")
            d["data"] = d["data"][:24] + f"...<{len(d['data'])} chars>"
        else:
            rows.append(f"{d['type']}({len(d.get('text', ''))} chars)")
        shape.append(d)
    rid = "?"
    try:
        rid = str(ctx.request_id) if ctx else "?"
    except Exception:
        pass
    line = (f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {tool}  request={rid}  sent: {', '.join(rows)}\n"
            f"    serialized content: {json.dumps(shape, ensure_ascii=False)}")
    log(line)
    try:
        with open(Path.home() / ".video-watch" / "logs" / "audio_diag.log", "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


@mcp.tool(structured_output=False)
async def audio_only_test(ctx: Context) -> list:
    """Native-audio diagnostic A: the response is ONE native MCP audio item (audio/wav, the 5 s test clip)
    with NO text at all. Report exactly what you received (item types, MIME types, sizes), or 'nothing'."""
    items = [_audio_item(AUDIO_TEST.read_bytes(), "audio/wav")]
    _log_structure("audio_only_test", ctx, items)
    return items


@mcp.tool(structured_output=False)
async def mixed_media_test(ctx: Context) -> list:
    """Native-audio diagnostic B: text + a PNG image + native WAV audio in ONE response. Report which of
    the three items you received, with their types, MIME types and sizes."""
    import io
    from PIL import Image as PILImage, ImageDraw
    img = PILImage.new("RGB", (320, 120), (30, 90, 160))
    dr = ImageDraw.Draw(img)
    dr.text((20, 30), "MIXED MEDIA TEST", fill=(255, 255, 255))
    dr.text((20, 60), "item 2 of 3: PNG image", fill=(255, 230, 120))
    buf = io.BytesIO(); img.save(buf, "PNG")
    import base64
    items = [
        mtypes.TextContent(type="text", text="MIXED MEDIA TEST: 3 items - (1) this text, (2) a PNG image saying "
                           "'MIXED MEDIA TEST', (3) a native audio/wav item, 5 s. Report which items arrived."),
        mtypes.ImageContent(type="image", data=base64.b64encode(buf.getvalue()).decode("ascii"), mime_type="image/png"),
        _audio_item(AUDIO_TEST.read_bytes(), "audio/wav"),
    ]
    _log_structure("mixed_media_test", ctx, items)
    return items


@mcp.tool(structured_output=False)
async def audio_format_test(ctx: Context, format: str = "all") -> list:
    """Native-audio diagnostic C: the test clip as native MCP audio in a chosen format.
    format = "wav" (audio/wav), "mp3" (audio/mpeg), "pcm" (raw 16-bit little-endian, audio/L16;rate=16000;channels=1),
    or "all" (one text label + one audio item per format). Report which audio items you received."""
    fmt = format.lower().strip()
    wanted = ["wav", "mp3", "pcm"] if fmt == "all" else [fmt]
    pcm = _test_pcm16()
    items: list = [mtypes.TextContent(type="text", text=f"AUDIO FORMAT TEST: formats {wanted}. Each audio item follows its label.")]
    for f in wanted:
        if f == "wav":
            items += [mtypes.TextContent(type="text", text="label: WAV (audio/wav)"), _audio_item(_wav_bytes(pcm), "audio/wav")]
        elif f == "pcm":
            items += [mtypes.TextContent(type="text", text="label: PCM (audio/L16;rate=16000;channels=1)"),
                      _audio_item(pcm, "audio/L16;rate=16000;channels=1")]
        elif f == "mp3":
            try:
                import lameenc
                e = lameenc.Encoder(); e.set_bit_rate(64); e.set_in_sample_rate(16000); e.set_channels(1); e.set_quality(2)
                mp3 = bytes(e.encode(pcm) + e.flush())
                items += [mtypes.TextContent(type="text", text="label: MP3 (audio/mpeg)"), _audio_item(mp3, "audio/mpeg")]
            except ImportError:
                items.append(mtypes.TextContent(type="text", text="label: MP3 - SKIPPED: no MP3 encoder installed on this laptop (needs the 'lameenc' package)."))
        else:
            items.append(mtypes.TextContent(type="text", text=f"unknown format {f!r}; use wav, mp3, pcm or all"))
    _log_structure(f"audio_format_test[{fmt}]", ctx, items)
    return items


@mcp.tool(structured_output=False)
async def audio_small_test(ctx: Context) -> list:
    """Native-audio diagnostic D: a tiny 100 ms native WAV (1 kHz tone, 16 kHz mono, ~3 KB), to rule out
    payload size as the reason audio is dropped. Report whether the audio item arrived and its size."""
    import numpy as np
    t = np.arange(1600) / 16000
    tone = (np.sin(2 * np.pi * 1000 * t) * 0.5 * 32767 * np.minimum(1, np.minimum(t, 0.1 - t) * 200)).astype(np.int16)
    items = [mtypes.TextContent(type="text", text="AUDIO SMALL TEST: one 100 ms native audio/wav item (1 kHz tone) follows."),
             _audio_item(_wav_bytes(tone.tobytes()), "audio/wav")]
    _log_structure("audio_small_test", ctx, items)
    return items


@mcp.custom_route("/files/{secret}/{name}", methods=["GET"])
async def serve_file(request):
    """Download route for audio_test_file. Needs the same secret as the MCP URL."""
    import hmac
    from starlette.responses import FileResponse, PlainTextResponse
    ok = hmac.compare_digest(request.path_params["secret"], http_token())
    name = request.path_params["name"]
    ua = request.headers.get("user-agent", "?")[:80]
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')}  download {name}  allowed={ok}  user-agent={ua}"
    log(line)
    try:
        with open(Path.home() / ".video-watch" / "logs" / "audio_diag.log", "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass
    if not ok or name != "audio_test.wav":
        return PlainTextResponse("not found", status_code=404)
    return FileResponse(AUDIO_TEST, media_type="audio/wav", filename="audio_test.wav")


@mcp.tool(structured_output=False)
async def audio_test_answer() -> str:
    """Answer key for audio_test. Call only AFTER you have described the clip."""
    return ("Answer: speech 0.7-2.4 s says 'The secret word is pineapple.' (Windows text-to-speech voice); "
            "music throughout: soft piano-like arpeggios, C - A minor - F - G chords; "
            "sound effect at ~2.9 s: a two-tone doorbell 'ding-dong'. "
            "If you named the secret word without guessing, you can hear raw audio.")



# ---------------------------------------------------------------- any app window + Blender

def _print_window(h, w: int, ht: int):
    """Capture a window's own pixels even when other windows cover it (PrintWindow, PW_RENDERFULLCONTENT)."""
    import ctypes
    from PIL import Image as PILImage
    u32, g32 = ctypes.windll.user32, ctypes.windll.gdi32
    if w <= 0 or ht <= 0:
        return None
    hdc = u32.GetWindowDC(h); mdc = g32.CreateCompatibleDC(hdc); bmp = g32.CreateCompatibleBitmap(hdc, w, ht)
    try:
        g32.SelectObject(mdc, bmp)
        if not u32.PrintWindow(h, mdc, 2):
            return None
        class BMI(ctypes.Structure):
            _fields_ = [("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32), ("biHeight", ctypes.c_int32),
                        ("biPlanes", ctypes.c_uint16), ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
                        ("biSizeImage", ctypes.c_uint32), ("a", ctypes.c_int32), ("b", ctypes.c_int32), ("c", ctypes.c_uint32), ("d", ctypes.c_uint32)]
        bi = BMI(ctypes.sizeof(BMI), w, -ht, 1, 32, 0, 0, 0, 0, 0, 0)
        buf = ctypes.create_string_buffer(w * ht * 4)
        g32.GetDIBits(mdc, bmp, 0, ht, buf, ctypes.byref(bi), 0)
        img = PILImage.frombuffer("RGBA", (w, ht), buf.raw, "raw", "BGRA", 0, 1).convert("RGB")
        return None if img.getextrema() == ((0, 0), (0, 0), (0, 0)) else img   # all black = capture not supported
    finally:
        g32.DeleteObject(bmp); g32.DeleteDC(mdc); u32.ReleaseDC(h, hdc)


def _grab_window(title: str, max_width: int):
    """Screenshot of a visible desktop window whose title contains `title` (e.g. 'Blender')."""
    import ctypes, ctypes.wintypes as wt, io
    from PIL import ImageGrab
    u32 = ctypes.windll.user32
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass
    found = []
    @ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
    def cb(h, _):
        n = ctypes.create_unicode_buffer(512); u32.GetWindowTextW(h, n, 512)
        if title.lower() in n.value.lower() and u32.IsWindowVisible(h) and not u32.IsIconic(h):
            found.append((h, n.value))
        return True
    u32.EnumWindows(cb, 0)
    if not found:
        return None, f"No visible window with '{title}' in its title (is it minimized?)."
    h, name = found[0]
    r = wt.RECT(); u32.GetWindowRect(h, ctypes.byref(r))
    img = _print_window(h, r.right - r.left, r.bottom - r.top)
    if img is None:
        img = ImageGrab.grab(bbox=(r.left, r.top, r.right, r.bottom), all_screens=True).convert("RGB")
    if img.width > max_width:
        img = img.resize((max_width, round(img.height * max_width / img.width)))
    buf = io.BytesIO(); img.save(buf, "JPEG", quality=70)
    return buf.getvalue(), f"{FAST_NOTE}\nWindow '{name}' ({r.right - r.left}x{r.bottom - r.top}). Captured even if covered; only minimized windows can't be seen."


@mcp.tool(structured_output=False)
async def window_look(title: str = "Blender", max_width: int = 1280) -> list:
    """Screenshot of any open app window on this laptop by (part of) its title, e.g. 'Blender'. Fast (~0.1-0.3 s).
    Use after every Blender action to see the result."""
    data, text = await asyncio.to_thread(_grab_window, title, max_width)
    return [text] if data is None else [text, Image(data=data, format="jpeg")]


async def _blender(cmd: dict, timeout: float = 60.0) -> dict:
    """Talk to the Blender MCP add-on's socket (Blender > N sidebar > BlenderMCP > Connect, port 9876)."""
    try:
        r, w = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", int(os.environ.get("BLENDER_PORT", "9876"))), 3)
    except Exception:
        return {"status": "error", "message": "Blender is not connected. In Blender press N > BlenderMCP tab > 'Connect to MCP server'."}
    w.write(json.dumps(cmd).encode()); await w.drain()
    buf = b""
    try:
        while True:
            chunk = await asyncio.wait_for(r.read(65536), timeout)
            if not chunk:
                break
            buf += chunk
            try:
                return json.loads(buf)
            except ValueError:
                continue
    finally:
        w.close()
    return json.loads(buf) if buf else {"status": "error", "message": "no reply from Blender"}


@mcp.tool(structured_output=False)
async def blender_scene() -> str:
    """Blender: list the current scene (objects, types, locations, materials)."""
    return json.dumps(await _blender({"type": "get_scene_info", "params": {}}), indent=1)[:20000]


@mcp.tool(structured_output=False)
async def blender_run(code: str, look: bool = True) -> list:
    """Blender: run Python (bpy) code inside Blender, e.g. "import bpy; bpy.ops.mesh.primitive_cube_add(location=(0,0,1))".
    Returns Blender's output and (look=True) a screenshot of the Blender window."""
    res = await _blender({"type": "execute_code", "params": {"code": code}})
    out = [json.dumps(res)[:8000]]
    if look:
        data, text = await asyncio.to_thread(_grab_window, "Blender", 1280)
        if data:
            out += [Image(data=data, format="jpeg")]
    return out


def _blender_command_list() -> list[str]:
    import re
    f = Path(os.environ.get("APPDATA", "")) / "Blender Foundation" / "Blender" / "5.2" / "scripts" / "addons" / "blender_mcp.py"
    try:
        return sorted(set(re.findall(r'"([a-z0-9_]+)":\s*self\.[a-z0-9_]+', f.read_text(encoding="utf-8"))))
    except OSError:
        return []


@mcp.tool(structured_output=False)
async def blender_commands() -> str:
    """Blender: list EVERY command the Blender MCP add-on supports (scene/object info, viewport screenshot,
    Poly Haven, Sketchfab, Hyper3D, ...). Call any of them with blender_command(command, params)."""
    cmds = _blender_command_list()
    return f"{len(cmds)} Blender add-on commands:\n" + "\n".join(cmds) if cmds else "Blender add-on file not found."


@mcp.tool(structured_output=False)
async def blender_command(command: str, params: dict | None = None, look: bool = False) -> list:
    """Blender: run ANY Blender MCP add-on command by name with its params, e.g.
    blender_command("get_object_info", {"name": "Cube"}). See blender_commands for the full list."""
    res = await _blender({"type": command, "params": params or {}}, timeout=180)
    out = [json.dumps(res)[:15000]]
    if look:
        data, _ = await asyncio.to_thread(_grab_window, "Blender", 1280)
        if data:
            out.append(Image(data=data, format="jpeg"))
    return out


_BL_OUT = Path.home() / ".video-watch" / "blender_out"

PREVIEW_CODE = """
import bpy, os, json
sc = bpy.context.scene
out = {out!r}; os.makedirs(out, exist_ok=True)
for f in os.listdir(out):
    if f.startswith('pv_'): os.remove(os.path.join(out, f))
fs, fe, n = sc.frame_start, sc.frame_end, max(1, {n})
frames = sorted(set(round(fs + i * (fe - fs) / max(1, n - 1)) for i in range(n))) if n > 1 else [sc.frame_current]
r = sc.render; old = (r.resolution_percentage, r.filepath, r.image_settings.file_format)
r.resolution_percentage = {pct}; r.image_settings.file_format = 'PNG'
win = bpy.context.window_manager.windows[0]
area = next((a for a in win.screen.areas if a.type == 'VIEW_3D'), None)
cur = sc.frame_current; files = []
try:
    for fr in frames:
        sc.frame_set(fr); r.filepath = os.path.join(out, 'pv_%05d.png' % fr)
        if {engine!r} == 'viewport' and area:
            with bpy.context.temp_override(window=win, area=area, region=next(x for x in area.regions if x.type == 'WINDOW')):
                bpy.ops.render.opengl(write_still=True)
        else:
            bpy.ops.render.render(write_still=True)
        files.append([fr, r.filepath])
finally:
    sc.frame_set(cur); r.resolution_percentage, r.filepath, r.image_settings.file_format = old
snd = []
if sc.sequence_editor:
    for s in getattr(sc.sequence_editor, 'strips_all', None) or getattr(sc.sequence_editor, 'sequences_all', []):
        if s.type == 'SOUND': snd.append([s.name, s.frame_final_start, s.frame_final_end, os.path.basename(s.sound.filepath)])
print(json.dumps(dict(files=files, fps=sc.render.fps / sc.render.fps_base, start=fs, end=fe, engine=r.engine,
                      sounds=snd, markers=[[m.name, m.frame] for m in sc.timeline_markers])))
"""


def _contact_sheet(items: list, cols: int = 4, w: int = 320) -> bytes:
    import io
    from PIL import Image as PILImage, ImageDraw
    tiles = []
    for label, fp in items:
        im = PILImage.open(fp).convert("RGB")
        im = im.resize((w, max(1, round(im.height * w / im.width))))
        ImageDraw.Draw(im).rectangle([0, 0, 120, 18], fill=(0, 0, 0)); ImageDraw.Draw(im).text((4, 3), label, fill=(255, 255, 0))
        tiles.append(im)
    h = max(t.height for t in tiles); cols = min(cols, len(tiles)); rows = -(-len(tiles) // cols)
    sheet = PILImage.new("RGB", (cols * w, rows * h), (20, 20, 20))
    for i, t in enumerate(tiles):
        sheet.paste(t, ((i % cols) * w, (i // cols) * h))
    b = io.BytesIO(); sheet.save(b, "JPEG", quality=75)
    return b.getvalue()


@mcp.tool(structured_output=False)
async def blender_preview(frames: int = 8, engine: str = "viewport", resolution_percent: int = 50) -> list:
    """Blender: see the ANIMATION. Renders `frames` frames spread over the timeline and returns ONE contact sheet
    (frame numbers on each tile), plus fps, sound strips and markers so you can check audio sync.
    engine="viewport" is fast (seconds); engine="render" uses the scene's real engine (Eevee/Cycles, slower).
    frames=1 renders just the current frame. Works even if Blender is behind other windows."""
    import re
    code = PREVIEW_CODE.format(out=str(_BL_OUT), n=max(1, min(int(frames), 24)), pct=max(5, min(int(resolution_percent), 100)),
                               engine="viewport" if engine == "viewport" else "render")
    t0 = time.time()
    res = await _blender({"type": "execute_code", "params": {"code": code}}, timeout=900)
    txt = json.dumps(res)
    info = None
    try:
        printed = (res.get("result") or {}).get("result", "")
        info = json.loads(printed.strip().splitlines()[-1])
    except Exception:
        pass
    if not info or not info.get("files"):
        return ["Preview failed: " + txt[:3000]]
    sheet = await asyncio.to_thread(_contact_sheet, [(f"frame {fr}", fp) for fr, fp in info["files"]])
    fps = info["fps"]
    lines = [f"{FAST_NOTE}\nBlender preview: {len(info['files'])} frame(s) of {info['start']}-{info['end']} at {fps:g} fps "
             f"({engine}, {time.time() - t0:.1f}s). Time of frame F = (F - {info['start']}) / {fps:g} s."]
    for name, a, b, fn in info.get("sounds", []):
        lines.append(f"sound '{name}' ({fn}): frames {a}-{b} = {(a - info['start']) / fps:.2f}-{(b - info['start']) / fps:.2f} s")
    for name, fr in info.get("markers", []):
        lines.append(f"marker '{name}' at frame {fr} = {(fr - info['start']) / fps:.2f} s")
    return ["\n".join(lines), Image(data=sheet, format="jpeg")]


@mcp.tool(structured_output=False)
async def show_image(path: str, max_width: int = 1280) -> list:
    """Return any image file on this laptop (e.g. a Blender render or export path) as a picture."""
    from PIL import Image as PILImage
    import io
    p = Path(path)
    if not p.is_file():
        return [f"Not found: {path}"]
    im = PILImage.open(p).convert("RGB")
    if im.width > max_width:
        im = im.resize((max_width, round(im.height * max_width / im.width)))
    b = io.BytesIO(); im.save(b, "JPEG", quality=80)
    return [f"{p.name} ({im.width}x{im.height})", Image(data=b.getvalue(), format="jpeg")]


# ---- Rust Blender MCP (247 tools): Video Watch runs it over stdio and forwards its tools to ChatGPT

RB_EXE = os.environ.get("RUST_BLENDER_MCP", str(Path.home() / ".video-watch" / "RustBlenderMCP" / "blender-mcp.exe"))
_rb_q: "asyncio.Queue | None" = None


async def _rb_worker(q: "asyncio.Queue") -> None:
    """Owns one stdio session to the Rust server; serves (method, args, future) requests from the queue."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    params = StdioServerParameters(command=RB_EXE, args=[], cwd=str(Path(RB_EXE).parent))
    while True:
        try:
            async with stdio_client(params) as (r, w):
                async with ClientSession(r, w) as s:
                    await s.initialize()
                    log("Rust Blender MCP started")
                    while True:
                        method, args, fut = await q.get()
                        try:
                            if method == "list":
                                res = await s.list_tools()
                            else:
                                res = await s.call_tool(args[0], args[1])
                            fut.set_result(res)
                        except Exception as e:
                            fut.set_exception(e)
                            raise
        except Exception as e:
            log("Rust Blender MCP stopped:", e)
            await asyncio.sleep(2)


async def _rb(method: str, *args):
    global _rb_q
    if _rb_q is None:
        if not Path(RB_EXE).exists():
            raise RuntimeError(f"Rust Blender MCP not found at {RB_EXE}")
        _rb_q = asyncio.Queue()
        asyncio.get_running_loop().create_task(_rb_worker(_rb_q))
    fut = asyncio.get_running_loop().create_future()
    await _rb_q.put((method, args, fut))
    return await asyncio.wait_for(fut, 300)


@mcp.tool(structured_output=False)
async def rb_tools(search: str = "") -> str:
    """Rust Blender MCP: list its currently visible tools (name + short description). It starts 'lazy' with a few
    core tools; use its own category/enable tool (call it via rb_call) to unlock more. Optional `search` filter."""
    res = await _rb("list")
    rows = [f"{t.name}: {(t.description or '').splitlines()[0][:140] if t.description else ''}" for t in res.tools
            if search.lower() in (t.name + " " + (t.description or "")).lower()]
    return f"{len(rows)} tools visible:\n" + "\n".join(rows)


@mcp.tool(structured_output=False)
async def rb_tool_schema(name: str) -> str:
    """Rust Blender MCP: the full description and input schema of one tool, before calling it."""
    for t in (await _rb("list")).tools:
        if t.name == name:
            return json.dumps({"name": t.name, "description": t.description, "inputSchema": t.input_schema}, indent=1)[:12000]
    return f"No visible tool named {name!r}. Use rb_tools, or enable its category first."


@mcp.tool(structured_output=False)
async def rb_call(name: str, arguments: dict | None = None, look: bool = False) -> list:
    """Rust Blender MCP: call any of its tools by name with arguments (see rb_tools / rb_tool_schema).
    look=True also returns a screenshot of the Blender window."""
    res = await _rb("call", name, arguments or {})
    out: list = []
    for c in res.content:
        if c.type == "text":
            out.append(c.text[:15000])
            import re
            for fp in dict.fromkeys(re.findall(r'[A-Za-z]:[\\/][^"\n<>|*?]+?\.(?:png|jpe?g|webp)', c.text, re.I)):
                fp = fp.replace("\\\\", "\\")
                if Path(fp).is_file() and len([o for o in out if isinstance(o, Image)]) < 4:
                    try:
                        from PIL import Image as PILImage
                        import io
                        im = PILImage.open(fp).convert("RGB")
                        if im.width > 1280:
                            im = im.resize((1280, round(im.height * 1280 / im.width)))
                        b = io.BytesIO(); im.save(b, "JPEG", quality=75)
                        out.append(Image(data=b.getvalue(), format="jpeg"))
                    except Exception as e:
                        log("could not attach", fp, e)
        elif c.type == "image":
            out.append(Image(data=__import__("base64").b64decode(c.data), format=c.mime_type.split("/")[-1]))
    if res.is_error:
        out.insert(0, "ERROR from Rust Blender MCP:")
    if look:
        data, _ = await asyncio.to_thread(_grab_window, "Blender", 1280)
        if data:
            out.append(Image(data=data, format="jpeg"))
    return out or ["(no output)"]

# ---------------------------------------------------------------- main

def http_token() -> str:
    """Long random secret, created once, kept in ~/.video-watch/http_token.txt."""
    import secrets
    f = Path.home() / ".video-watch" / "http_token.txt"
    if not f.exists() or len(f.read_text().strip()) < 32:
        f.write_text(secrets.token_urlsafe(32), encoding="utf-8")
    return f.read_text(encoding="utf-8").strip()


async def main() -> None:
    global DATA
    try:
        ws_server = await serve(router, HOST, PORT, max_size=None, ping_interval=20)
    except OSError as e:
        # Another app (e.g. Claude Code and ChatGPT both open) already runs a copy. Keep working:
        # browser mode + pull (next_batch) need no port. Use a separate data folder so the two
        # copies don't delete each other's frames.
        log(f"port {PORT} busy ({e}); running without the extension link / push feed")
        ws_server = None
        DATA = DATA.parent / f"data-{os.getpid()}"
    reset_data_dir()
    if ws_server:
        log(f"listening on ws://{HOST}:{PORT} (/ext for the extension, /events for the push feed); data in {DATA}")
    try:
        if "--no-mcp" in sys.argv:  # bridge only, for testing without an MCP client
            await asyncio.Future()
        elif "--http" in sys.argv:  # for normal ChatGPT through a tunnel (see start_chatgpt.ps1)
            from mcp.server.transport_security import TransportSecuritySettings
            port = int(os.environ.get("VIDEO_WATCH_HTTP_PORT", "8791"))
            path = f"/mcp/{http_token()}"
            log(f"MCP over HTTP on http://127.0.0.1:{port}{path}  (the secret in the path is the password)")
            if "--no-prewarm" not in sys.argv:
                asyncio.get_running_loop().call_later(1.0, lambda: asyncio.ensure_future(get_browser().prewarm_youtube()))
            await mcp.run_streamable_http_async(
                host="127.0.0.1", port=port, streamable_http_path=path,
                json_response=os.environ.get("VIDEO_WATCH_SSE") != "1",  # plain JSON replies: no stream buffering in the tunnel
                # the tunnel sends a public Host header; the secret path is what protects it
                transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))
        else:
            await mcp.run_stdio_async()
    finally:
        if ws_server:
            ws_server.close()
        if S.browser:
            await S.browser.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
