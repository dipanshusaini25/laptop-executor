"""Frame pipeline for frames streamed from the controlled browser (CDP screencast).

crop to the <video> element (minus letterbox) -> 64x36 colour fingerprint -> skip unchanged
frames -> archive (up to 30 fps) + live frames packed into one contact sheet per batch.

Live frames are change-driven:
  * candidates are sampled at 2x the requested fps; a candidate is kept only if it differs enough
    from the last kept frame. The change score also notices small moving parts on a still
    background (a mouth or hand in an animation), not just whole-frame change.
  * a batch is sent early (~0.6 s after) on a scene cut, otherwise every batch_seconds, and only
    if something changed. If more frames changed than the fps budget allows, the most different
    ones are kept (scene cuts always).
Image work runs in a worker thread so the MCP/WebSocket event loop never stalls.
"""

from __future__ import annotations

import asyncio
import io
import time
from typing import Any, Awaitable, Callable

import numpy as np
from PIL import Image, ImageDraw, ImageFont

FP_SIZE = (64, 36)
CELL_CHANGED = 32   # colour change (0-255) of one fingerprint cell (~1/2300 of the picture) that means
                    # "this spot really moved"; camera noise / JPEG noise averages out far below this
CELL_POINTS = 1.5   # score per clearly changed cell: 2 cells (a mouth or eye changing) reach 3.0


def change_score(a: np.ndarray, b: np.ndarray) -> tuple[float, float]:
    """(score, mean). mean = average change of the whole picture (used for scene cuts);
    score = max(mean, points for each clearly changed spot) so small moving parts count."""
    d = np.abs(a - b).mean(axis=2)
    mean = float(d.mean())
    return max(mean, float((d > CELL_CHANGED).sum()) * CELL_POINTS), mean


def fmt_t(t: float | None) -> str:
    if t is None:
        return "?"
    t = max(0.0, float(t))
    m, s = divmod(t, 60)
    return f"{int(m)}:{s:04.1f}"


def crop_box(img_w: int, img_h: int, vs: dict | None) -> tuple[int, int, int, int]:
    """Map the video element's CSS rect onto the screenshot, removing letterbox bars."""
    full = (0, 0, img_w, img_h)
    if not vs or not vs.get("rect") or not vs.get("vw") or not vs.get("vh"):
        return full
    r = vs["rect"]
    x, y, w, h = r["x"], r["y"], r["w"], r["h"]
    if vs.get("vidW") and vs.get("vidH") and w > 0 and h > 0 and vs.get("objectFit") not in ("cover", "fill"):
        ar = vs["vidW"] / vs["vidH"]
        if w / h > ar:
            nw = h * ar
            x += (w - nw) / 2
            w = nw
        else:
            nh = w / ar
            y += (h - nh) / 2
            h = nh
    x0, y0 = max(0.0, x), max(0.0, y)
    x1, y1 = min(vs["vw"], x + w), min(vs["vh"], y + h)
    if x1 - x0 < 40 or y1 - y0 < 40:
        return full
    kx, ky = img_w / vs["vw"], img_h / vs["vh"]
    box = (int(x0 * kx), int(y0 * ky), int(x1 * kx), int(y1 * ky))
    return (max(0, box[0]), max(0, box[1]), min(img_w, box[2]), min(img_h, box[3]))


def fit(w: int, h: int, max_w: int) -> tuple[int, int]:
    nw = max(2, min(max_w, w))
    nh = max(2, round(nw * h / w))
    return nw & ~1, nh & ~1


def to_jpeg(img: Image.Image, quality: int) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality)
    return buf.getvalue()


class FramePipeline:
    def __init__(
        self,
        store_archive: Callable[[dict, bytes], Awaitable[None]],
        store_sheet: Callable[[dict, bytes], Awaitable[None]],
        on_empty_batch: Callable[[dict], Awaitable[None]],
        media_time: Callable[[], float | None],
        video_state: Callable[[], dict | None],
    ) -> None:
        self.store_archive = store_archive
        self.store_sheet = store_sheet
        self.on_empty_batch = on_empty_batch
        self.media_time = media_time
        self.video_state = video_state
        self.cfg: dict[str, Any] = {
            "archiveFps": 30.0, "archiveWidth": 640, "archiveDup": 0.25, "archiveQuality": 70,
            "liveFps": 3.0, "liveWidth": 384, "liveDup": 3.0, "batchSeconds": 3.0, "liveQuality": 75,
            "sceneThreshold": 28.0,
        }
        self.watching = False
        self.last_archive_at = -1e9
        self.last_live_at = -1e9
        self.last_archive_fp: np.ndarray | None = None
        self.last_live_fp: np.ndarray | None = None
        self.batch: list[dict] = []
        self.batch_dup = 0
        self.cut_at: float | None = None     # when a scene cut entered the current batch
        self.last_flush = time.monotonic()
        self.sheet_seq = 0
        self.stats = {"frames_in": 0, "archived": 0, "dup_skipped": 0, "dropped_busy": 0, "live": 0, "sheets": 0}
        self.queue: asyncio.Queue[tuple[bytes, float]] = asyncio.Queue(maxsize=2)
        self.worker: asyncio.Task | None = None
        self.batch_task: asyncio.Task | None = None

    # ---------------------------------------------------------------- lifecycle
    def start(self) -> None:
        if self.worker is None or self.worker.done():
            self.worker = asyncio.create_task(self._work())

    def stop(self) -> None:
        self.watch_stop()
        if self.worker:
            self.worker.cancel()
            self.worker = None

    def configure(self, cfg: dict | None) -> None:
        self.cfg.update({k: v for k, v in (cfg or {}).items() if v is not None})

    def watch_start(self, cfg: dict) -> None:
        self.configure(cfg)
        self.watching = True
        self.batch, self.batch_dup = [], 0
        self.last_live_fp, self.last_live_at = None, -1e9
        self.cut_at, self.last_flush = None, time.monotonic()
        if self.batch_task:
            self.batch_task.cancel()
        self.batch_task = asyncio.create_task(self._batch_loop())

    def watch_stop(self) -> None:
        self.watching = False
        if self.batch_task:
            self.batch_task.cancel()
            self.batch_task = None
        self.batch = []

    # ---------------------------------------------------------------- input
    def submit(self, jpeg: bytes) -> None:
        """Called for every screencast frame. Never blocks: when busy, the oldest frame is dropped."""
        self.stats["frames_in"] += 1
        now = time.monotonic()
        archive_due = now - self.last_archive_at >= 1 / self.cfg["archiveFps"] - 0.003
        live_due = self.watching and now - self.last_live_at >= 1 / self._sample_fps() - 0.003
        if not (archive_due or live_due):
            return
        if self.queue.full():
            try:
                self.queue.get_nowait()
                self.stats["dropped_busy"] += 1
            except asyncio.QueueEmpty:
                pass
        self.queue.put_nowait((jpeg, now))

    def _sample_fps(self) -> float:
        """Candidates are looked at twice as often as frames are sent, so the kept frames are the
        real changes (new drawings / poses), not whatever happened to be on screen at a fixed tick."""
        return min(10.0, max(2 * float(self.cfg["liveFps"]), 4.0))

    async def _work(self) -> None:
        while True:
            jpeg, at = await self.queue.get()
            try:
                vs = self.video_state()
                media = self.media_time()
                out = await asyncio.to_thread(self._process, jpeg, at, vs, media)
                for header, data in out:
                    await self.store_archive(header, data)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # one bad frame must not stop the stream
                import sys
                print("[video-watch] frame error:", repr(e), file=sys.stderr, flush=True)

    # ---------------------------------------------------------------- per frame (worker thread)
    def _process(self, jpeg: bytes, at: float, vs: dict | None, media: float | None) -> list[tuple[dict, bytes]]:
        img = Image.open(io.BytesIO(jpeg)).convert("RGB")
        box = crop_box(img.width, img.height, vs)
        crop = img.crop(box)
        fp = np.asarray(crop.resize(FP_SIZE, Image.BILINEAR), dtype=np.int16)
        out: list[tuple[dict, bytes]] = []

        if at - self.last_archive_at >= 1 / self.cfg["archiveFps"] - 0.003:
            self.last_archive_at = at
            if self.last_archive_fp is None:
                d, score = 255.0, 255.0
            else:
                score, d = change_score(fp, self.last_archive_fp)
            if d < self.cfg["archiveDup"] and score < CELL_POINTS:   # identical, not even one spot moved
                self.stats["dup_skipped"] += 1
            else:
                scene = self.last_archive_fp is not None and d >= self.cfg["sceneThreshold"]
                self.last_archive_fp = fp
                w, h = fit(crop.width, crop.height, int(self.cfg["archiveWidth"]))
                data = to_jpeg(crop.resize((w, h), Image.BILINEAR), int(self.cfg["archiveQuality"]))
                self.stats["archived"] += 1
                out.append(({"kind": "archive", "wall": time.time(), "media": media, "scene": scene,
                             "w": w, "h": h, "dup_skipped_total": self.stats["dup_skipped"]}, data))

        if self.watching and at - self.last_live_at >= 1 / self._sample_fps() - 0.003:
            self.last_live_at = at
            if self.last_live_fp is None:
                score, mean = 255.0, 0.0
            else:
                score, mean = change_score(fp, self.last_live_fp)
            if score < self.cfg["liveDup"]:
                self.batch_dup += 1
            else:
                scene = self.last_live_fp is not None and mean >= self.cfg["sceneThreshold"]
                self.last_live_fp = fp
                cap = int(self._sample_fps() * self.cfg["batchSeconds"]) + 4   # memory bound only
                if len(self.batch) < cap:
                    w, h = fit(crop.width, crop.height, int(self.cfg["liveWidth"]))
                    self.batch.append({"img": crop.resize((w, h), Image.BILINEAR), "media": media,
                                       "scene": scene, "score": score})
                    self.stats["live"] += 1
                    if scene and self.cut_at is None:
                        self.cut_at = at
        return out

    # ---------------------------------------------------------------- batches
    async def _batch_loop(self) -> None:
        while self.watching:
            await asyncio.sleep(0.1)
            now = time.monotonic()
            since = now - self.last_flush
            trigger = None
            if self.cut_at is not None and now - self.cut_at >= 0.6 and since >= 1.0:
                trigger = "cut"        # show the new shot quickly (0.6 s lets its first frames in)
            elif since >= self.cfg["batchSeconds"]:
                trigger = "timer"
            if trigger is None:
                continue
            try:
                await self._flush(trigger, since)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                import sys
                print("[video-watch] batch error:", repr(e), file=sys.stderr, flush=True)

    def _select(self, items: list[dict], allowed: int) -> list[dict]:
        """Keep at most `allowed` frames: every scene cut, then the biggest changes; time order kept."""
        if len(items) <= allowed:
            return items
        order = sorted(range(len(items)), key=lambda i: (not items[i]["scene"], -items[i]["score"]))
        keep = sorted(order[:allowed])
        return [items[i] for i in keep]

    async def _flush(self, trigger: str = "timer", since: float | None = None) -> None:
        items, self.batch = self.batch, []
        dup, self.batch_dup = self.batch_dup, 0
        self.cut_at, self.last_flush = None, time.monotonic()
        if items:
            allowed = max(2, round(self.cfg["liveFps"] * (since or self.cfg["batchSeconds"])))
            dropped = len(items) - allowed
            items = self._select(items, allowed)
            if dropped > 0:
                dup += dropped
        vs = self.video_state() or {}
        if not items:
            await self.on_empty_batch({"type": "batch_empty", "media": self.media_time(),
                                       "paused": bool(vs.get("paused")), "dup_skipped": dup})
            return
        self.sheet_seq += 1
        data, cols, rows, size = await asyncio.to_thread(self._compose, items)
        self.stats["sheets"] += 1
        await self.store_sheet({
            "kind": "sheet", "seq": self.sheet_seq,
            "frames": [{"media": it["media"], "scene": it["scene"]} for it in items],
            "media_from": items[0]["media"], "media_to": items[-1]["media"],
            "dup_skipped": dup, "audio": None, "paused": bool(vs.get("paused")), "trigger": trigger,
            "cols": cols, "rows": rows, "w": size[0], "h": size[1],
        }, data)

    def _compose(self, items: list[dict]) -> tuple[bytes, int, int, tuple[int, int]]:
        n = len(items)
        cols = n if n <= 4 else (int(np.ceil(np.sqrt(n))) if n <= 9 else 5)
        rows = int(np.ceil(n / cols))
        cw = max(it["img"].width for it in items)
        ch = max(it["img"].height for it in items)
        sheet = Image.new("RGB", (cols * cw, rows * ch), "black")
        draw = ImageDraw.Draw(sheet)
        font = ImageFont.load_default(size=max(11, round(ch / 11)))
        for i, it in enumerate(items):
            x, y = (i % cols) * cw, (i // cols) * ch
            sheet.paste(it["img"], (x, y))
            label = f"{i + 1}  {fmt_t(it['media'])}" + ("  CUT" if it["scene"] else "")
            l, t, r, b = draw.textbbox((x + 4, y + 3), label, font=font)
            draw.rectangle((x, y, r + 4, b + 3), fill=(0, 0, 0))
            draw.text((x + 4, y + 3), label, font=font, fill=(255, 82, 82) if it["scene"] else (255, 255, 255))
            if it["scene"]:
                draw.rectangle((x + 2, y + 2, x + cw - 3, y + ch - 3), outline=(255, 23, 68), width=4)
        return to_jpeg(sheet, int(self.cfg["liveQuality"])), cols, rows, sheet.size
