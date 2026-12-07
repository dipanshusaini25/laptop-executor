// Capture engine (no chrome.* APIs here, so it can be tested in any page).
//
// Optimizations:
//  - only works when the source actually produces a new frame (requestVideoFrameCallback)
//  - crops the tab image to the <video> element (minus letterbox bars)
//  - dedup: a 32x18 grayscale fingerprint per frame; unchanged frames are skipped
//  - two streams: a full archive (default 30 fps, 640 px) and a small live stream
//    (default 5 fps, 320 px) that is packed into ONE contact-sheet image per batch
//  - back-pressure: archive frames are dropped instead of queueing when the link is busy
//  - scene-cut and loudness-jump flags so the AI knows where to look closer

(function (global) {
  const FP_W = 32, FP_H = 18;

  function fmt(t) {
    if (t == null || !isFinite(t)) return '?';
    t = Math.max(0, t);
    const m = Math.floor(t / 60), s = t - m * 60;
    return `${m}:${s.toFixed(1).padStart(4, '0')}`;
  }

  class VideoWatchCapture {
    // track: a video MediaStreamTrack (preferred: frames are read straight from the track, so it
    //        keeps full speed even in a hidden/offscreen page where rendering callbacks stall).
    // source: fallback <video> element playing the stream.
    constructor({ track, source, analyser, getVState, sendBinary, sendText, canSend }) {
      this.track = track || null;
      this.videoEl = source || null;
      this.src = source || null; // current drawable (VideoFrame while inside the read loop)
      this.analyser = analyser || null;
      this.getVState = getVState || (() => null);
      this.sendBinary = sendBinary;
      this.sendText = sendText;
      this.canSend = canSend || (() => true);

      this.cfg = {
        archiveFps: 30, archiveWidth: 640, archiveDup: 0.25, // archive skips only (near-)identical frames archiveQuality: 0.7,
        liveFps: 5, liveWidth: 320, liveDup: 3.0, batchSeconds: 3, liveQuality: 0.75,
        sceneThreshold: 28
      };
      this.watching = false;
      this.running = false;

      this.fpCanvas = new OffscreenCanvas(FP_W, FP_H);
      this.fpCtx = this.fpCanvas.getContext('2d', { willReadFrequently: true });

      this.lastArchiveAt = -1e9; this.lastLiveAt = -1e9;
      this.lastArchiveFp = null; this.lastLiveFp = null;
      this.inflight = 0;
      this.stats = { archived: 0, dupSkipped: 0, dropped: 0, live: 0, liveDup: 0, sheets: 0 };
      this.batch = []; this.batchDup = 0; this.sheetSeq = 0;
      this.audioSum = 0; this.audioN = 0; this.prevBatchDb = null;
    }

    configure(cfg) { Object.assign(this.cfg, cfg || {}); }

    get mode() { return this.reader ? 'track-processor' : 'video-element'; }

    start() {
      if (this.running) return;
      this.running = true;
      this.audioTimer = setInterval(() => this.sampleAudio(), 100);
      if (this.track && typeof MediaStreamTrackProcessor === 'function') {
        this.reader = new MediaStreamTrackProcessor({ track: this.track }).readable.getReader();
        (async () => {
          while (this.running) {
            const { value: frame, done } = await this.reader.read();
            if (done) break;
            this.src = frame;
            try { this.onFrame(performance.now()); } catch (e) { console.warn('frame error', e); }
            finally { frame.close(); this.src = null; }
          }
        })().catch((e) => console.warn('reader stopped', e));
      } else {
        // Fallback: poll the <video> element (each draw copies whatever frame is current).
        this.src = this.videoEl;
        this.pollTimer = setInterval(() => {
          try { this.onFrame(performance.now()); } catch (e) { console.warn('frame error', e); }
        }, 1000 / 60);
      }
    }

    stop() {
      this.running = false;
      this.watching = false;
      clearInterval(this.audioTimer); clearInterval(this.batchTimer); clearInterval(this.pollTimer);
      this.reader?.cancel().catch(() => {});
      this.batch = [];
    }

    // Size of the current frame, for a VideoFrame or a <video> element.
    dims() {
      const s = this.src;
      if (!s) return { W: 0, H: 0 };
      if ('displayWidth' in s) return { W: s.displayWidth, H: s.displayHeight };
      return { W: s.videoWidth, H: s.videoHeight };
    }

    watchStart(cfg) {
      this.configure(cfg);
      this.watching = true;
      this.batch = []; this.batchDup = 0; this.lastLiveFp = null; this.lastLiveAt = -1e9;
      this.audioSum = 0; this.audioN = 0;
      clearInterval(this.batchTimer);
      this.batchTimer = setInterval(() => this.flushBatch(), this.cfg.batchSeconds * 1000);
    }

    watchStop() {
      this.watching = false;
      clearInterval(this.batchTimer);
      this.batch = [];
    }

    // ---- timing -------------------------------------------------------
    mediaTime() {
      const s = this.getVState();
      if (!s || s.currentTime == null) return null;
      if (s.paused || s.ended) return s.currentTime;
      return s.currentTime + ((Date.now() - (s.wall || Date.now())) / 1000) * (s.rate || 1);
    }

    // ---- geometry -----------------------------------------------------
    cropRect() {
      const { W, H } = this.dims();
      const full = { sx: 0, sy: 0, sw: W, sh: H };
      const s = this.getVState();
      if (!s || !s.topFrame || !s.rect || !s.vw || !s.vh || !W || !H) return full;
      let { x, y, w, h } = s.rect;
      if (s.vidW && s.vidH && w > 0 && h > 0 && !['cover', 'fill'].includes(s.objectFit)) {
        const ar = s.vidW / s.vidH;
        if (w / h > ar) { const nw = h * ar; x += (w - nw) / 2; w = nw; }
        else { const nh = w / ar; y += (h - nh) / 2; h = nh; }
      }
      const x0 = Math.max(0, x), y0 = Math.max(0, y);
      const x1 = Math.min(s.vw, x + w), y1 = Math.min(s.vh, y + h);
      if (x1 - x0 < 40 || y1 - y0 < 40) return full;
      const kx = W / s.vw, ky = H / s.vh;
      const sx = Math.round(x0 * kx), sy = Math.round(y0 * ky);
      return {
        sx, sy,
        sw: Math.max(1, Math.min(W - sx, Math.round((x1 - x0) * kx))),
        sh: Math.max(1, Math.min(H - sy, Math.round((y1 - y0) * ky)))
      };
    }

    // Colour fingerprint (RGB, not grayscale: two different colours can share one brightness).
    fingerprint(c) {
      this.fpCtx.drawImage(this.src, c.sx, c.sy, c.sw, c.sh, 0, 0, FP_W, FP_H);
      const d = this.fpCtx.getImageData(0, 0, FP_W, FP_H).data;
      const g = new Uint8Array(FP_W * FP_H * 3);
      for (let i = 0, j = 0; i < d.length; i += 4) { g[j++] = d[i]; g[j++] = d[i + 1]; g[j++] = d[i + 2]; }
      return g;
    }

    static diff(a, b) {
      if (!a || !b) return 255;
      let s = 0;
      for (let i = 0; i < a.length; i++) s += Math.abs(a[i] - b[i]);
      return s / a.length;
    }

    static fit(c, maxW) {
      const w = Math.max(2, Math.min(maxW, c.sw));
      const h = Math.max(2, Math.round((w * c.sh) / c.sw));
      return { w: w & ~1, h: h & ~1 };
    }

    // ---- per frame ----------------------------------------------------
    onFrame(now) {
      if (this.snapWaiter) this.takeSnapshot();
      if (!this.dims().W) return;
      const archiveDue = now - this.lastArchiveAt >= 1000 / this.cfg.archiveFps - 3;
      const liveDue = this.watching && now - this.lastLiveAt >= 1000 / this.cfg.liveFps - 3;
      if (!archiveDue && !liveDue) return;
      const crop = this.cropRect();
      const fp = this.fingerprint(crop);
      const media = this.mediaTime();
      if (archiveDue) { this.lastArchiveAt = now; this.archiveFrame(crop, fp, media); }
      if (liveDue) { this.lastLiveAt = now; this.liveFrame(crop, fp, media); }
    }

    archiveFrame(crop, fp, media) {
      const d = VideoWatchCapture.diff(fp, this.lastArchiveFp);
      if (d < this.cfg.archiveDup) { this.stats.dupSkipped++; return; }
      if (this.inflight > 4 || !this.canSend()) { this.stats.dropped++; return; }
      const scene = this.lastArchiveFp !== null && d >= this.cfg.sceneThreshold;
      this.lastArchiveFp = fp;
      const { w, h } = VideoWatchCapture.fit(crop, this.cfg.archiveWidth);
      const cv = new OffscreenCanvas(w, h);
      cv.getContext('2d').drawImage(this.src, crop.sx, crop.sy, crop.sw, crop.sh, 0, 0, w, h);
      this.inflight++;
      cv.convertToBlob({ type: 'image/jpeg', quality: this.cfg.archiveQuality })
        .then((blob) => {
          this.stats.archived++;
          return this.sendBinary({
            kind: 'archive', wall: Date.now() / 1000, media, scene, w, h,
            dup_skipped_total: this.stats.dupSkipped
          }, blob);
        })
        .catch((e) => console.warn('archive encode failed', e))
        .finally(() => { this.inflight--; });
    }

    liveFrame(crop, fp, media) {
      const d = VideoWatchCapture.diff(fp, this.lastLiveFp);
      if (d < this.cfg.liveDup) { this.batchDup++; this.stats.liveDup++; return; }
      const scene = this.lastLiveFp !== null && d >= this.cfg.sceneThreshold;
      this.lastLiveFp = fp;
      const maxFrames = Math.ceil(this.cfg.liveFps * this.cfg.batchSeconds) + 2;
      if (this.batch.length >= maxFrames) return;
      // Draw synchronously: a VideoFrame is closed as soon as this handler returns.
      const { w, h } = VideoWatchCapture.fit(crop, this.cfg.liveWidth);
      const cv = new OffscreenCanvas(w, h);
      cv.getContext('2d').drawImage(this.src, crop.sx, crop.sy, crop.sw, crop.sh, 0, 0, w, h);
      this.batch.push({ canvas: cv, media, scene, diff: d });
      this.stats.live++;
    }

    // ---- audio --------------------------------------------------------
    sampleAudio() {
      if (!this.analyser) return;
      const buf = new Float32Array(this.analyser.fftSize);
      this.analyser.getFloatTimeDomainData(buf);
      let s = 0;
      for (let i = 0; i < buf.length; i++) s += buf[i] * buf[i];
      const db = Math.max(-90, 20 * Math.log10(Math.sqrt(s / buf.length) + 1e-9));
      this.audioSum += db; this.audioN++;
    }

    takeAudioSummary() {
      if (!this.analyser || !this.audioN) return null;
      const avg = this.audioSum / this.audioN;
      const jump = this.prevBatchDb == null ? null : avg - this.prevBatchDb;
      this.prevBatchDb = avg; this.audioSum = 0; this.audioN = 0;
      return { avg_db: Math.round(avg * 10) / 10, jump_db: jump == null ? null : Math.round(jump * 10) / 10 };
    }

    // ---- batch -> one contact sheet ------------------------------------
    async flushBatch() {
      const ready = this.batch.splice(0);
      const dup = this.batchDup; this.batchDup = 0;
      const audio = this.takeAudioSummary();
      const vs = this.getVState();
      if (!ready.length) {
        this.sendText({ type: 'batch_empty', media: this.mediaTime(), paused: !!vs?.paused, dup_skipped: dup, audio });
        return;
      }
      const n = ready.length;
      const cols = n <= 4 ? n : n <= 9 ? Math.ceil(Math.sqrt(n)) : 5;
      const rows = Math.ceil(n / cols);
      const cw = Math.max(...ready.map((b) => b.canvas.width));
      const ch = Math.max(...ready.map((b) => b.canvas.height));
      const cv = new OffscreenCanvas(cols * cw, rows * ch);
      const ctx = cv.getContext('2d');
      ctx.fillStyle = '#000'; ctx.fillRect(0, 0, cv.width, cv.height);
      const fontPx = Math.max(11, Math.round(ch / 11));
      ctx.font = `bold ${fontPx}px sans-serif`; ctx.textBaseline = 'top';
      ready.forEach((b, i) => {
        const x = (i % cols) * cw, y = Math.floor(i / cols) * ch;
        ctx.drawImage(b.canvas, x, y);
        const label = `${i + 1}  ${fmt(b.media)}${b.scene ? '  CUT' : ''}`;
        const tw = ctx.measureText(label).width + 8;
        ctx.fillStyle = 'rgba(0,0,0,0.7)'; ctx.fillRect(x, y, tw, fontPx + 6);
        ctx.fillStyle = b.scene ? '#ff5252' : '#fff'; ctx.fillText(label, x + 4, y + 3);
        if (b.scene) { ctx.strokeStyle = '#ff1744'; ctx.lineWidth = 4; ctx.strokeRect(x + 2, y + 2, cw - 4, ch - 4); }
      });
      const blob = await cv.convertToBlob({ type: 'image/jpeg', quality: this.cfg.liveQuality });
      this.stats.sheets++;
      await this.sendBinary({
        kind: 'sheet', seq: ++this.sheetSeq,
        frames: ready.map((b) => ({ media: b.media, scene: b.scene })),
        media_from: ready[0].media, media_to: ready[n - 1].media,
        dup_skipped: dup, audio, paused: !!vs?.paused, cols, rows, w: cv.width, h: cv.height
      }, blob);
    }

    // Resolved on the next frame (the frame must be drawn while it is still open).
    snapshot(width) {
      if (this.mode === 'video-element' && this.src) {
        this.snapWaiter = { width, resolve: null };
        return new Promise((resolve, reject) => { this.snapWaiter.resolve = resolve; this.snapWaiter.reject = reject; this.takeSnapshot(); });
      }
      return new Promise((resolve, reject) => {
        this.snapWaiter = { width, resolve, reject };
        setTimeout(() => { if (this.snapWaiter?.resolve === resolve) { this.snapWaiter = null; reject(new Error('no new video frame within 3 s (is the tab visible and playing?)')); } }, 3000);
      });
    }

    takeSnapshot() {
      const wtr = this.snapWaiter; this.snapWaiter = null;
      if (!this.dims().W) { wtr.reject(new Error('no video frame available')); return; }
      const crop = this.cropRect();
      const { w, h } = VideoWatchCapture.fit(crop, wtr.width || 1280);
      const cv = new OffscreenCanvas(w, h);
      cv.getContext('2d').drawImage(this.src, crop.sx, crop.sy, crop.sw, crop.sh, 0, 0, w, h);
      const media = this.mediaTime();
      this.encodeSnapshot(cv, w, h, media).then(wtr.resolve, wtr.reject);
    }

    async encodeSnapshot(cv, w, h, media) {
      const blob = await cv.convertToBlob({ type: 'image/jpeg', quality: 0.9 });
      const bytes = new Uint8Array(await blob.arrayBuffer());
      let bin = '';
      for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
      return { jpeg_b64: btoa(bin), media, w, h };
    }
  }

  // Pack [4-byte header length][header JSON][JPEG bytes] for the WebSocket.
  async function packFrame(header, blob) {
    const hb = new TextEncoder().encode(JSON.stringify(header));
    const jb = new Uint8Array(await blob.arrayBuffer());
    const out = new Uint8Array(4 + hb.length + jb.length);
    new DataView(out.buffer).setUint32(0, hb.length);
    out.set(hb, 4); out.set(jb, 4 + hb.length);
    return out;
  }

  global.VideoWatchCapture = VideoWatchCapture;
  global.videoWatchPackFrame = packFrame;
})(self);
