"""Controlled browser: the AI drives its own Edge window (approach taken from LaptopExecutor:
Edge started with --remote-debugging-port and a dedicated profile, driven with Playwright over CDP).

Two ways of seeing:
  * look()          one screenshot on demand, with numbered clickable elements (control mode)
  * start_stream()  CDP screencast of the page, fed into FramePipeline (watch mode)
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Awaitable, Callable

from PIL import Image, ImageDraw, ImageFont
from playwright.async_api import Browser, BrowserContext, CDPSession, Page, Playwright, async_playwright

EDGE_PATHS = [
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
]
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def log(*a: Any) -> None:
    print("[video-watch]", *a, file=sys.stderr, flush=True)


# Main <video> on the page: biggest visible one, playing preferred (same rule as content.js).
VIDEO_STATE_JS = r"""() => {
  let best = null, bestScore = 0;
  for (const v of document.querySelectorAll('video')) {
    const r = v.getBoundingClientRect();
    const w = Math.max(0, Math.min(r.right, innerWidth) - Math.max(r.left, 0));
    const h = Math.max(0, Math.min(r.bottom, innerHeight) - Math.max(r.top, 0));
    const area = w * h;
    if (area < 2000) continue;
    const score = area * (v.paused ? 1 : 4) * (v.readyState > 0 ? 1 : 0.1);
    if (score > bestScore) { best = v; bestScore = score; }
  }
  if (!best) return null;
  window.__vwVideo = best;
  const r = best.getBoundingClientRect();
  return {
    currentTime: best.currentTime, duration: Number.isFinite(best.duration) ? best.duration : null,
    paused: best.paused, ended: best.ended, rate: best.playbackRate, muted: best.muted,
    src: (best.currentSrc || '').slice(0, 200),
    rect: {x: r.left, y: r.top, w: r.width, h: r.height},
    vidW: best.videoWidth, vidH: best.videoHeight, vw: innerWidth, vh: innerHeight,
    objectFit: getComputedStyle(best).objectFit, title: document.title, url: location.href,
    topFrame: true, wall: Date.now()
  };
}"""

VIDEO_CONTROL_JS = r"""async ([cmd, a]) => {
  const v = (window.__vwVideo && window.__vwVideo.isConnected) ? window.__vwVideo
          : [...document.querySelectorAll('video')].sort((x, y) => {
              const rx = x.getBoundingClientRect(), ry = y.getBoundingClientRect();
              return ry.width * ry.height - rx.width * rx.height; })[0];
  if (!v) throw new Error('no video on this page');
  if (cmd === 'play') await v.play();
  else if (cmd === 'pause') v.pause();
  else if (cmd === 'seek' || cmd === 'seek_by') {
    v.currentTime = Math.max(0, cmd === 'seek' ? Number(a.t) : v.currentTime + Number(a.delta));
    await new Promise(res => { const d = () => { v.removeEventListener('seeked', d); res(); };
                               v.addEventListener('seeked', d); setTimeout(d, 1500); });
  } else if (cmd === 'speed') v.playbackRate = Number(a.rate) || 1;
  else if (cmd === 'mute') v.muted = !!a.muted;
  return true;
}"""

# Clickable elements in the viewport (selector set from LaptopExecutor's browser_elements, plus
# the div-buttons that video sites use). Labels only, never form values.
ELEMENTS_JS = r"""(limit) => {
  const sel = 'a[href],button,input:not([type="hidden"]),textarea,select,summary,video,' +
              '[role="button"],[role="link"],[role="tab"],[role="menuitem"],[role="checkbox"],' +
              '[contenteditable="true"],[tabindex="0"],[onclick]';
  const seen = new Set(), out = [];
  for (const el of document.querySelectorAll(sel)) {
    const r = el.getBoundingClientRect(), st = getComputedStyle(el);
    if (r.width < 6 || r.height < 6 || st.visibility !== 'visible' || st.display === 'none' || st.opacity === '0') continue;
    if (r.bottom <= 0 || r.right <= 0 || r.top >= innerHeight || r.left >= innerWidth) continue;
    if (el.closest('[hidden],[inert],[aria-hidden="true"]')) continue;
    const x = Math.round((Math.max(0, r.left) + Math.min(r.right, innerWidth)) / 2);
    const y = Math.round((Math.max(0, r.top) + Math.min(r.bottom, innerHeight)) / 2);
    const top = document.elementFromPoint(x, y);
    if (top && top !== el && !el.contains(top) && !top.contains(el)) continue; // covered by something else
    const key = x + ',' + y;
    if (seen.has(key)) continue; seen.add(key);
    let text = (el.getAttribute('aria-label') || el.innerText || el.getAttribute('title') ||
                el.getAttribute('placeholder') || el.getAttribute('alt') || '').trim().replace(/\s+/g, ' ');
    if (!text) { const img = el.querySelector('img[alt],svg[aria-label],[aria-label]');
                 text = img ? (img.getAttribute('alt') || img.getAttribute('aria-label') || '') : ''; }
    const item = {i: out.length, tag: el.tagName.toLowerCase(), x, y, w: Math.round(r.width), h: Math.round(r.height)};
    if (text) item.text = text.slice(0, 80);
    const role = el.getAttribute('role'); if (role) item.role = role;
    const type = el.getAttribute('type'); if (type) item.type = type;
    if (el.href && el.href.length <= 200) item.href = el.href;
    out.push(item);
    if (out.length >= limit) break;
  }
  return {elements: out, vw: innerWidth, vh: innerHeight, scrollY: Math.round(scrollY),
          scrollH: document.documentElement.scrollHeight, url: location.href, title: document.title};
}"""


# Video results on a YouTube search page, in page order, without ads, Shorts and duplicates.
YT_RESULTS_JS = r"""() => {
  const AD = 'ytd-ad-slot-renderer, ytd-promoted-video-renderer, ytd-in-feed-ad-layout-renderer, ' +
             'ytd-promoted-sparkles-web-renderer, ytd-reel-shelf-renderer, ytd-rich-shelf-renderer, ' +
             'ytm-shorts-lockup-view-model, grid-shelf-view-model, [is-shorts], ' +
             'ytd-miniplayer, ytd-playlist-panel-renderer';           // the old video / playlist, not results
  const out = [], seen = new Set();
  const root = document.querySelector('ytd-search, #page-manager') || document;
  for (const a of root.querySelectorAll('a[href*="/watch?v="]')) {
    const href = a.getAttribute('href') || '';
    const m = href.match(/[?&]v=([\w-]{11})/);
    if (!m || seen.has(m[1]) || href.includes('/shorts/') || a.closest(AD)) continue;
    const r = a.getBoundingClientRect();
    if (r.width < 20 || r.height < 8) continue;               // hidden template / old page
    const box = a.closest('ytd-video-renderer, yt-lockup-view-model, ytd-rich-item-renderer') || a.parentElement;
    if (box && /\bSponsored\b/.test(box.innerText || '')) continue;
    const tEl = box && box.querySelector('#video-title, h3 a, h3, a[title]');
    let title = (tEl && (tEl.getAttribute('title') || tEl.textContent)) || a.getAttribute('title') || '';
    title = title.trim().replace(/\s+/g, ' ');
    if (!title || /^[\d:\s]+(Now playing)?$/i.test(title)) continue;    // thumbnail overlay text, not a title
    if (!title || /^Mix\s*[•·]/.test(title)) continue;       // YouTube "Mix" playlists
    const ch = box && box.querySelector('ytd-channel-name #text, .ytd-channel-name a, [class*="metadata"] a');
    seen.add(m[1]);
    out.push({id: m[1], title: title.slice(0, 110), channel: ch ? ch.textContent.trim().slice(0, 40) : ''});
    if (out.length >= 10) break;
  }
  return out;
}"""

# Player status on a watch page; clicks "Skip" when YouTube offers it.
YT_PLAYER_JS = r"""() => {
  const p = document.querySelector('#movie_player');
  const v = p && p.querySelector('video');
  const ad = !!(p && (p.classList.contains('ad-showing') || p.classList.contains('ad-interrupting')));
  if (ad) {
    const skip = document.querySelector('.ytp-skip-ad-button, .ytp-ad-skip-button, .ytp-ad-skip-button-modern, button[id^="skip-button"]');
    if (skip) skip.click();
  }
  const id = (location.href.match(/[?&]v=([\w-]{11})/) || [])[1] || '';
  return {onVideo: id, ad, playing: !!(v && !v.paused && v.currentTime > 0 && v.readyState >= 2)};
}"""


class _PollStop(Exception):
    pass


class BrowserController:
    def __init__(self, data_dir: Path, port: int = 9223) -> None:
        self.data_dir = data_dir
        self.port = port
        self.profile_dir = data_dir.parent / "edge-profile"
        self.pw: Playwright | None = None
        self.browser: Browser | None = None
        self.context: BrowserContext | None = None
        self.page: Page | None = None
        self.proc: subprocess.Popen | None = None
        self.last_elements: list[dict] = []
        self.last_look_scale = 1.0  # screenshot px per CSS px
        self._shot_session: CDPSession | None = None
        self._ad_task: asyncio.Task | None = None
        self._stream_size = (1280, 720)
        self.last_frame_at = 0.0
        self._shot_page: Page | None = None
        # streaming
        self.stream_session: CDPSession | None = None
        self.stream_page: Page | None = None
        self.poll_task: asyncio.Task | None = None
        self.vstate: dict | None = None
        self.on_event: Callable[[str, dict], Awaitable[None]] | None = None
        self.on_frame: Callable[[bytes], None] | None = None
        self.stream_frames = 0

    # ---------------------------------------------------------------- connection
    def _cdp_alive(self, port: int) -> bool:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1) as r:
                return r.status == 200
        except Exception:
            return False

    def _replace_frozen_tabs(self, port: int) -> None:
        from websockets.sync.client import connect as ws_connect
        base = f"http://127.0.0.1:{port}"
        req = urllib.request.Request(f"{base}/json/new?about:blank", method="PUT")
        urllib.request.urlopen(req, timeout=3).read()
        for t in json.load(urllib.request.urlopen(f"{base}/json/list", timeout=3)):
            if t.get("type") != "page" or t.get("url") == "about:blank":
                continue
            try:
                with ws_connect(t["webSocketDebuggerUrl"], open_timeout=2, max_size=None) as ws:
                    ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate", "params": {"expression": "1"}}))
                    ws.recv(timeout=2)
                continue  # responsive: keep it
            except Exception:
                pass
            log(f"closing frozen tab {t.get('url')}")
            try:
                urllib.request.urlopen(f"{base}/json/close/{t['id']}", timeout=3).read()
            except Exception:
                pass

    def _launch(self) -> None:
        exe = next((p for p in EDGE_PATHS if p.exists()), None)
        if exe is None:
            raise RuntimeError("Microsoft Edge / Chrome not found")
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self.proc = subprocess.Popen(
            [str(exe), f"--remote-debugging-port={self.port}", f"--user-data-dir={self.profile_dir}",
             "--no-first-run", "--no-default-browser-check", "--start-maximized",
             "--autoplay-policy=no-user-gesture-required", "about:blank"],
            creationflags=CREATE_NO_WINDOW, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        log(f"launched {exe.name} pid {self.proc.pid} on port {self.port}, profile {self.profile_dir}")

    async def ensure(self, attach_port: int | None = None) -> Page:
        if self.page is not None and not self.page.is_closed() and self.browser and self.browser.is_connected():
            return self.page
        port = attach_port or self.port
        if not self._cdp_alive(port):
            if attach_port:
                raise RuntimeError(f"No browser is listening on port {attach_port}")
            self._launch()
            for _ in range(60):
                if self._cdp_alive(port):
                    break
                await asyncio.sleep(0.25)
            else:
                raise RuntimeError("The controlled browser did not start within 15 s")
        if self.pw is None:
            self.pw = await async_playwright().start()
        try:
            self.browser = await self.pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=6000)
        except Exception as e:
            # A frozen tab (e.g. left by a killed earlier session) blocks attaching. Close the tabs
            # that don't answer, open a fresh one, and try again.
            log(f"attach failed ({type(e).__name__}); replacing unresponsive tabs")
            await asyncio.to_thread(self._replace_frozen_tabs, port)
            self.browser = await self.pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=15000)
        self.port = port
        self.context = self.browser.contexts[0] if self.browser.contexts else await self.browser.new_context()
        pages = [p for p in self.context.pages if not p.is_closed()]
        real = [p for p in pages if not p.url.startswith(("about:", "edge://", "chrome://"))]
        self.page = (real or pages or [await self.context.new_page()])[-1]
        await self.page.bring_to_front()
        return self.page

    async def close(self) -> None:
        await self.stop_stream()
        try:
            if self.pw:
                await self.pw.stop()
        except Exception:
            pass
        self.pw = self.browser = self.context = self.page = None
        self._shot_session = self._shot_page = None

    # ---------------------------------------------------------------- control mode
    async def open(self, url: str) -> dict:
        page = await self.ensure()
        url = url.strip()
        if not url.startswith(("http://", "https://", "about:", "file:")):
            url = "https://" + url
        # Don't wait for the whole site: return once the page has started showing (max ~3 s).
        # Slow sites keep loading; the next look shows the newer state.
        t0 = time.monotonic()
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=3000)
        except Exception as e:
            if "Timeout" not in type(e).__name__ and "Timeout" not in str(e):
                raise
        await self._wait_for_content(page, deadline=t0 + 4.0)
        return {"url": page.url, "title": await page.title()}

    async def _wait_for_content(self, page: Page, deadline: float) -> None:
        """Return as soon as the page has drawn real content (visible links/buttons stop changing),
        not after a fixed delay. Pages built by JavaScript (YouTube, Instagram) are blank at
        DOMContentLoaded; static pages pass the first check immediately."""
        js = """() => { let n = 0; for (const e of document.querySelectorAll('a[href],button,input,[role=button]')) {
                 const r = e.getBoundingClientRect();
                 if (r.width > 4 && r.height > 4 && r.bottom > 0 && r.top < innerHeight) n++; }
               return [n, document.readyState]; }"""
        last, since = -1, time.monotonic()
        while time.monotonic() < deadline:
            try:
                n, state = await page.evaluate(js)
            except Exception:
                n, state = 0, "loading"  # navigating
            now = time.monotonic()
            if n != last:
                last, since = n, now
            # a page shell (header only) is "stable" too, so few elements must stay unchanged longer
            need = 0.45 if n >= 12 else 1.0
            if n >= 3 and state != "loading" and now - since >= need:
                return
            await asyncio.sleep(0.15)

    async def _capture(self, page: Page) -> dict:
        """Viewport JPEG through one reused DevTools session (opening one per shot costs ~0.1-0.2 s)."""
        for attempt in (0, 1):
            try:
                if self._shot_session is None or self._shot_page is not page:
                    self._shot_session, self._shot_page = await self.context.new_cdp_session(page), page
                return await asyncio.wait_for(self._shot_session.send("Page.captureScreenshot", {
                    "format": "jpeg", "quality": 75, "captureBeyondViewport": False}), timeout=5)
            except Exception:
                self._shot_session = None  # stale after the page switched renderer; make a new one
                await asyncio.sleep(0.15)
        # last resort: Playwright's own screenshot (slower, but follows page switches by itself)
        data = await page.screenshot(type="jpeg", quality=75, timeout=8000)
        return {"data": base64.b64encode(data).decode()}

    async def look(self, max_width: int = 1024, mark: bool = True, limit: int = 60) -> tuple[str, bytes]:
        """Screenshot of the viewport with numbered markers on clickable elements."""
        page = await self.ensure()
        # element list, screenshot and video state at the same time; if the page is mid-navigation
        # (redirects, single-page apps) the script context disappears, so wait a moment and retry
        for attempt in range(4):
            try:
                info, shot, vs = await asyncio.gather(
                    page.evaluate(ELEMENTS_JS, limit), self._capture(page), self.video_state())
                break
            except Exception as e:
                if attempt == 3 or not any(k in str(e) for k in ("context was destroyed", "navigation", "Target closed")):
                    raise
                try:
                    await page.wait_for_load_state("domcontentloaded", timeout=2000)
                except Exception:
                    await asyncio.sleep(0.3)
        self.last_elements = info["elements"]
        img = Image.open(io.BytesIO(base64.b64decode(shot["data"]))).convert("RGB")
        if img.width > max_width:
            img = img.resize((max_width, round(img.height * max_width / img.width)), Image.BILINEAR)
        scale = img.width / max(1, info["vw"])
        self.last_look_scale = scale
        if mark and self.last_elements:
            draw = ImageDraw.Draw(img)
            font = ImageFont.load_default(size=13)
            for el in self.last_elements:
                label = str(el["i"])
                l, t, r, b = draw.textbbox((0, 0), label, font=font)
                bw, bh = r - l + 6, b - t + 4
                # top-left corner of the element so the label text underneath stays readable;
                # tiny elements (icons) get the marker centred on them
                if el["w"] * scale > bw * 2.5 and el["h"] * scale > bh * 1.6:
                    x0 = (el["x"] - el["w"] / 2) * scale + 1
                    y0 = (el["y"] - el["h"] / 2) * scale + 1
                else:
                    x0, y0 = el["x"] * scale - bw / 2, el["y"] * scale - bh / 2
                x0, y0 = max(0, x0), max(0, y0)
                draw.rectangle((x0, y0, x0 + bw, y0 + bh), fill=(255, 214, 0), outline=(0, 0, 0))
                draw.text((x0 + 3 - l, y0 + 2 - t), label, font=font, fill=(0, 0, 0))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=68, optimize=True)
        lines = [f"{info['title']} | {info['url']}",
                 f"viewport {info['vw']}x{info['vh']} CSS px, screenshot {img.width}x{img.height} px, "
                 f"scrolled {info['scrollY']}/{info['scrollH']}"]
        if vs:
            lines.append(f"VIDEO: {'ended' if vs['ended'] else 'paused' if vs['paused'] else 'PLAYING'} at "
                         f"{vs['currentTime']:.1f}s / {vs['duration'] or 0:.1f}s, size {round(vs['rect']['w'])}x"
                         f"{round(vs['rect']['h'])} -> start_watch(source='browser') to stream it")
        else:
            lines.append("VIDEO: none visible")
        lines.append("Clickable (yellow number on the image = index for browser_click):")
        for el in self.last_elements:
            desc = el.get("text") or el.get("href") or ""
            extra = f" [{el['role']}]" if el.get("role") else ""
            lines.append(f"  {el['i']}: {el['tag']}{extra} {json.dumps(desc)[:90]}")
        return "\n".join(lines), buf.getvalue()

    async def _settle(self, page: Page) -> None:
        """Short pause for the page to react; longer only if the action started a page load."""
        await page.wait_for_timeout(300)
        try:
            if await page.evaluate("document.readyState") != "complete":
                await page.wait_for_load_state("domcontentloaded", timeout=5000)
                await page.wait_for_timeout(300)
        except Exception:
            pass  # navigation in progress / context replaced; the next look will show the result

    async def click(self, index: int | None = None, text: str | None = None,
                    x: float | None = None, y: float | None = None) -> str:
        page = await self.ensure()
        if index is not None:
            el = next((e for e in self.last_elements if e["i"] == index), None)
            if el is None:
                raise ValueError(f"No element {index} in the last browser_look; look again")
            await page.mouse.click(el["x"], el["y"])
            what = f"element {index} ({el.get('text') or el['tag']})"
        elif text:
            exact = page.get_by_text(text, exact=True)
            loc = exact if await exact.count() else page.get_by_text(text, exact=False)
            await loc.first.click(timeout=5000)
            what = f"text {text!r}"
        elif x is not None and y is not None:
            cx, cy = x / self.last_look_scale, y / self.last_look_scale
            await page.mouse.click(cx, cy)
            what = f"point ({x:.0f},{y:.0f}) on the last screenshot"
        else:
            raise ValueError("Give index, text, or x and y")
        await self._settle(page)
        return f"Clicked {what}. Now: {await page.title()} | {page.url}"

    async def type_text(self, text: str, press_enter: bool = False) -> str:
        page = await self.ensure()
        await page.keyboard.type(text, delay=25)
        if press_enter:
            await page.keyboard.press("Enter")
            await self._settle(page)
        return f"Typed {len(text)} characters" + (" and pressed Enter" if press_enter else "")

    async def press(self, key: str) -> str:
        page = await self.ensure()
        await page.keyboard.press(key)
        await self._settle(page)
        return f"Pressed {key}"

    async def scroll(self, dy: int = 700, x: float | None = None, y: float | None = None) -> str:
        page = await self.ensure()
        if x is not None and y is not None:
            await page.mouse.move(x / self.last_look_scale, y / self.last_look_scale)
        await page.mouse.wheel(0, dy)
        await page.wait_for_timeout(300)
        return f"Scrolled {dy}px"

    async def back(self) -> str:
        page = await self.ensure()
        await page.go_back(wait_until="domcontentloaded", timeout=20000)
        return f"Back to {await page.title()} | {page.url}"

    # ---------------------------------------------------------------- video
    async def video_state(self) -> dict | None:
        page = await self.ensure()
        try:
            return await page.evaluate(VIDEO_STATE_JS)
        except Exception:
            return None

    async def video_control(self, cmd: str, args: dict | None = None) -> dict | None:
        page = await self.ensure()
        await page.evaluate(VIDEO_CONTROL_JS, [cmd, args or {}])
        self.vstate = await self.video_state()
        return self.vstate

    # ---------------------------------------------------------------- YouTube shortcut
    async def _yt_navigate(self, page: Page, url: str) -> None:
        """Inside an already-loaded YouTube, follow a link the way YouTube's own app does (only the new
        data is fetched, no 1.3 MB page reload). Otherwise load the page normally."""
        # From a watch page, YouTube's in-app search moves the current video into its miniplayer and
        # keeps playing it (frames would show the old video), so leave watch pages with a real load.
        leaving_watch = "/watch" in page.url and "/watch" not in url
        try:
            in_app = (not leaving_watch and "youtube.com" in page.url
                      and await asyncio.wait_for(page.evaluate("() => !!document.querySelector('ytd-app')"), 0.8))
        except Exception:
            in_app = False
        if in_app:
            await page.evaluate("""u => { const a = document.createElement('a'); a.href = u;
                a.className = 'yt-simple-endpoint'; document.querySelector('ytd-app').appendChild(a);
                a.click(); a.remove(); }""", url)
        else:
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=15000)
            except Exception as e:
                if "Timeout" not in str(e):
                    raise

    async def _yt_results(self, page: Page) -> list[dict]:
        try:
            return await asyncio.wait_for(page.evaluate(YT_RESULTS_JS), 0.8)
        except Exception:
            return []  # page is navigating

    async def prewarm_youtube(self) -> None:
        """Open YouTube in the AI's window at startup so the first search is an in-app search
        (no cold 1.3 MB page load) - saves 1-2 s on the first youtube_play."""
        try:
            page = await self.ensure()
            if "youtube.com" not in page.url:
                await page.goto("https://www.youtube.com/", wait_until="domcontentloaded", timeout=20000)
            log("YouTube pre-loaded")
        except Exception as e:
            log(f"YouTube pre-load skipped: {e!r}")

    def _start_ad_skipper(self, page: Page) -> None:
        """Background helper: presses YouTube's "Skip" button whenever it appears (ads can come
        at the start or in the middle). Cheap: one tiny script every 0.5 s while on YouTube."""
        if self._ad_task and not self._ad_task.done():
            return

        async def run() -> None:
            while self.page is page and not page.is_closed():
                try:
                    if "youtube.com/watch" in page.url:
                        await asyncio.wait_for(page.evaluate(YT_PLAYER_JS), 1.0)
                except Exception:
                    pass
                await asyncio.sleep(0.5)
        self._ad_task = asyncio.create_task(run())

    async def youtube_play(self, query: str, pick: int = 1, wait_seconds: float = 3.0) -> dict:
        """Search YouTube, open result number `pick` (ads and Shorts skipped), skip a skippable ad,
        and wait until the video plays. One call instead of open -> look -> click -> look."""
        from urllib.parse import quote_plus
        page = await self.ensure()
        t0 = time.monotonic()
        before = {r["id"] for r in await self._yt_results(page)} if "youtube.com" in page.url else set()
        await self._yt_navigate(page, f"https://www.youtube.com/results?search_query={quote_plus(query)}")
        results: list[dict] = []
        while time.monotonic() - t0 < 15:
            results = await self._yt_results(page)
            if results and "/results" in page.url and {r["id"] for r in results} != before:
                break
            await asyncio.sleep(0.1)
        if not results:
            raise RuntimeError("YouTube returned no video results (maybe a consent or sign-in page; "
                               "use browser_look to see it)")
        t_search = time.monotonic() - t0
        choice = results[max(1, min(int(pick), len(results))) - 1]
        await self._yt_navigate(page, f"https://www.youtube.com/watch?v={choice['id']}")
        self._start_ad_skipper(page)
        # Return as soon as the player is going - the video itself or an ad (the ad skipper keeps
        # pressing "Skip"); don't sit out ads or buffering here.
        ad = False
        landed = None
        last_kick = 0.0
        deadline = time.monotonic() + max(1.0, float(wait_seconds))
        while time.monotonic() < deadline:
            try:
                # capped: while the page switches, a script call can otherwise hang for seconds
                st = await asyncio.wait_for(page.evaluate(YT_PLAYER_JS), 0.6)  # also clicks "Skip"
            except Exception:
                await asyncio.sleep(0.05)
                continue
            ad = st["ad"]
            if st["onVideo"] == choice["id"]:
                if ad or st["playing"]:
                    break
                now = time.monotonic()
                landed = landed or now
                # After switching videos inside YouTube the browser's autoplay rule sometimes holds
                # the video: press play ourselves if it hasn't started within 0.5 s.
                if now - landed > 0.5 and now - last_kick > 1.0:
                    last_kick = now
                    try:
                        await asyncio.wait_for(page.evaluate(
                            "() => { const v = document.querySelector('#movie_player video'); if (v && v.paused) v.play().catch(() => {}); }"), 0.6)
                    except Exception:
                        pass
            await asyncio.sleep(0.1)
        vs = await self.video_state()
        return {"query": query, "results": results[:8], "picked": choice, "ad": ad,
                "seconds_search": round(t_search, 2), "seconds_total": round(time.monotonic() - t0, 2),
                "url": page.url, "video": vs}

    async def wait_for_playing(self, timeout: float) -> dict | None:
        deadline = time.monotonic() + timeout
        while True:
            vs = await self.video_state()
            if vs and not vs["paused"] and not vs["ended"]:
                return vs
            if time.monotonic() >= deadline:
                return vs
            await asyncio.sleep(0.5)

    async def snapshot(self, width: int) -> tuple[bytes, float | None]:
        """High-resolution still of just the video area."""
        page = await self.ensure()
        vs = await self.video_state()
        params: dict[str, Any] = {"format": "jpeg", "quality": 90, "captureBeyondViewport": False}
        if vs:
            r = vs["rect"]
            x0, y0 = max(0, r["x"]), max(0, r["y"])
            w, h = min(vs["vw"], r["x"] + r["w"]) - x0, min(vs["vh"], r["y"] + r["h"]) - y0
            if w > 20 and h > 20:
                params["clip"] = {"x": x0, "y": y0, "width": w, "height": h, "scale": max(0.1, min(4.0, width / w))}
        session = await self.context.new_cdp_session(page)
        try:
            shot = await session.send("Page.captureScreenshot", params)
        finally:
            await session.detach()
        return base64.b64decode(shot["data"]), (vs or {}).get("currentTime")

    # ---------------------------------------------------------------- watch mode (screencast)
    def media_time(self) -> float | None:
        s = self.vstate
        if not s or s.get("currentTime") is None:
            return None
        if s["paused"] or s["ended"]:
            return s["currentTime"]
        return s["currentTime"] + (time.time() * 1000 - s["wall"]) / 1000 * (s.get("rate") or 1)

    async def start_stream(self, on_frame: Callable[[bytes], None],
                           on_event: Callable[[str, dict], Awaitable[None]],
                           max_w: int = 1280, max_h: int = 720) -> None:
        await self.stop_stream()
        page = await self.ensure()
        await page.bring_to_front()
        self.on_frame, self.on_event = on_frame, on_event
        self.vstate = await self.video_state()
        self.stream_page, self.stream_frames = page, 0
        self._stream_size = (max_w, max_h)
        await self._open_screencast(page)
        self.poll_task = asyncio.create_task(self._poll_video())

    async def _open_screencast(self, page: Page) -> None:
        """(Re)start Edge's screencast on a fresh DevTools session."""
        old, self.stream_session = self.stream_session, None
        if old:
            try:
                await asyncio.wait_for(old.send("Page.stopScreencast"), 1)
                await asyncio.wait_for(old.detach(), 1)
            except Exception:
                pass
        session = await self.context.new_cdp_session(page)
        self.stream_session = session
        self.last_frame_at = time.monotonic()

        def handle(params: dict) -> None:
            asyncio.ensure_future(self._ack(session, params["sessionId"]))
            if session is not self.stream_session:
                return  # late frame from a replaced session
            self.stream_frames += 1
            self.last_frame_at = time.monotonic()
            if self.on_frame:
                self.on_frame(base64.b64decode(params["data"]))

        session.on("Page.screencastFrame", handle)
        max_w, max_h = self._stream_size
        await session.send("Page.startScreencast", {
            "format": "jpeg", "quality": 80, "maxWidth": max_w, "maxHeight": max_h, "everyNthFrame": 1})

    @staticmethod
    async def _ack(session: CDPSession, sid: int) -> None:
        try:
            await asyncio.wait_for(session.send("Page.screencastFrameAck", {"sessionId": sid}), 2)
        except Exception:
            pass

    async def stop_stream(self) -> None:
        if self.poll_task:
            self.poll_task.cancel()
            self.poll_task = None
        if self.stream_session:
            session, self.stream_session = self.stream_session, None
            try:
                await asyncio.wait_for(session.send("Page.stopScreencast"), 1)
                await asyncio.wait_for(session.detach(), 1)
            except Exception:
                pass

    async def _poll_video(self) -> None:
        """Poll the page's main video 4x a second; turn changes into events like the extension sends.
        Must never die: it also runs the screencast watchdog."""
        prev: dict | None = self.vstate
        while True:
            try:
                prev = await self._poll_once(prev)
            except asyncio.CancelledError:
                raise
            except _PollStop:
                return
            except Exception as e:
                log(f"video poll error (continuing): {e!r}")
                await asyncio.sleep(0.5)

    async def _poll_once(self, prev: dict | None) -> dict | None:
        if True:
            await asyncio.sleep(0.25)
            page = self.stream_page
            if page is None or page.is_closed():
                await self.on_event("capture_stopped", {})
                raise _PollStop
            try:
                vs = await asyncio.wait_for(page.evaluate(VIDEO_STATE_JS), 1.0)  # never hang the poller
                self._poll_fails = 0
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._poll_fails = getattr(self, "_poll_fails", 0) + 1
                if self._poll_fails in (8, 40, 200):
                    log(f"video poll failing for {self._poll_fails} tries: {e!r}")
                return prev  # page navigating
            # watchdog: Edge stops sending screencast frames for good if one acknowledgement is lost
            # or the page swapped renderer; restart it when a playing video produced no frame for 2.5 s
            if vs and not vs["paused"] and time.monotonic() - self.last_frame_at > 2.5:
                try:
                    await self._open_screencast(page)
                    log("screencast restarted (no frames for 2.5 s)")
                except Exception as e:
                    log(f"screencast restart failed: {e!r}")
            expected = self.media_time()
            self.vstate = vs
            if vs is None:
                if prev is not None:
                    await self.on_event("video_changed", {"detail": "no video visible"})
                return vs
            if prev is None or vs["src"] != prev.get("src"):
                await self.on_event("video_changed", {"media": vs["currentTime"], "detail": vs["src"][:80]})
            elif vs["ended"] and not prev.get("ended"):
                await self.on_event("ended", {"media": vs["currentTime"]})
            elif vs["paused"] and not prev.get("paused"):
                await self.on_event("pause", {"media": vs["currentTime"]})
            elif not vs["paused"] and prev.get("paused"):
                await self.on_event("play", {"media": vs["currentTime"]})
            elif expected is not None and abs(vs["currentTime"] - expected) > 1.5 and not vs["paused"]:
                # big jump while playing = seek or loop (short videos restart at 0)
                ev = "looped" if vs["currentTime"] < 1.0 and (prev.get("duration") or 0) > 0 else "seeked"
                await self.on_event(ev, {"media": vs["currentTime"]})
            return vs
