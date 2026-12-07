// Runs in the page (and its iframes). Finds the main <video>, reports its state,
// and executes play/pause/seek/speed commands.
(() => {
  if (window.__videoWatchInit) return;
  window.__videoWatchInit = true;

  let video = null;
  let detach = null;

  function visibleArea(v) {
    const r = v.getBoundingClientRect();
    const w = Math.max(0, Math.min(r.right, innerWidth) - Math.max(r.left, 0));
    const h = Math.max(0, Math.min(r.bottom, innerHeight) - Math.max(r.top, 0));
    return w * h;
  }

  function pickVideo() {
    let best = null, bestScore = 0;
    for (const v of document.querySelectorAll('video')) {
      const area = visibleArea(v);
      if (area < 2000) continue;
      const score = area * (v.paused ? 1 : 4) * (v.readyState > 0 ? 1 : 0.1);
      if (score > bestScore) { best = v; bestScore = score; }
    }
    return best;
  }

  function send(msg) {
    try { chrome.runtime.sendMessage(msg).catch(() => {}); } catch (_) { /* extension reloaded */ }
  }

  function stateOf(v) {
    const r = v.getBoundingClientRect();
    return {
      currentTime: v.currentTime,
      duration: Number.isFinite(v.duration) ? v.duration : null,
      paused: v.paused,
      ended: v.ended,
      rate: v.playbackRate,
      rect: { x: r.left, y: r.top, w: r.width, h: r.height },
      vidW: v.videoWidth, vidH: v.videoHeight,
      vw: innerWidth, vh: innerHeight,
      objectFit: getComputedStyle(v).objectFit,
      title: document.title,
      url: location.href,
      wall: Date.now()
    };
  }

  function attach(v) {
    if (detach) detach();
    const evs = ['play', 'pause', 'seeked', 'ended'];
    const h = (e) => send({ type: 'vevent', event: e.type, media: v.currentTime, state: stateOf(v) });
    evs.forEach((e) => v.addEventListener(e, h));
    detach = () => evs.forEach((e) => v.removeEventListener(e, h));
  }

  function tick() {
    const v = pickVideo();
    if (!v) return;
    if (v !== video) {
      const first = video === null;
      video = v;
      attach(v);
      if (!first) send({ type: 'vevent', event: 'video_changed', media: v.currentTime, detail: v.currentSrc?.slice(0, 120) || '' });
    }
    send({ type: 'vstate', state: stateOf(video) });
  }
  setInterval(tick, 250);
  tick();

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (msg?.type !== 'control') return false;
    (async () => {
      const v = video && video.isConnected ? video : pickVideo();
      if (!v) throw new Error('no video on this page');
      video = v;
      const a = msg.args || {};
      switch (msg.cmd) {
        case 'play': await v.play(); break;
        case 'pause': v.pause(); break;
        case 'seek': v.currentTime = Math.max(0, Number(a.t) || 0); break;
        case 'seek_by': v.currentTime = Math.max(0, v.currentTime + (Number(a.delta) || 0)); break;
        case 'speed': v.playbackRate = Number(a.rate) || 1; break;
        case 'state': break;
        default: throw new Error('unknown command ' + msg.cmd);
      }
      if (msg.cmd === 'seek' || msg.cmd === 'seek_by') {
        await new Promise((res) => {
          const done = () => { v.removeEventListener('seeked', done); res(); };
          v.addEventListener('seeked', done);
          setTimeout(done, 1500);
        });
      }
      return { ok: true, result: { state: stateOf(v) } };
    })().then(sendResponse, (e) => sendResponse({ ok: false, error: String(e?.message || e) }));
    return true;
  });
})();
