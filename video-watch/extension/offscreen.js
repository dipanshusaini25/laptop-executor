// Offscreen document: owns the tab MediaStream, the capture engine and the WebSocket to the
// local server. Lives as long as the capture runs (service workers can't hold a MediaStream).

const SERVER_URL = 'ws://127.0.0.1:8765/ext';

let ws = null, stream = null, cap = null, audioCtx = null, videoEl = null;
let vstate = null, tabInfo = null, stopping = false, reconnectTimer = null, stateTimer = null;

function wsSend(obj) {
  if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(obj));
}

async function sendBinary(header, blob) {
  if (!ws || ws.readyState !== WebSocket.OPEN) return;
  ws.send(await videoWatchPackFrame(header, blob));
}

function canSend() {
  return ws && ws.readyState === WebSocket.OPEN && ws.bufferedAmount < 8 * 1024 * 1024;
}

function connect() {
  clearTimeout(reconnectTimer);
  if (stopping) return;
  ws = new WebSocket(SERVER_URL);
  ws.binaryType = 'arraybuffer';
  ws.onopen = () => wsSend({ type: 'hello', ...tabInfo, stats: cap?.stats });
  ws.onmessage = (ev) => {
    if (typeof ev.data !== 'string') return;
    let msg; try { msg = JSON.parse(ev.data); } catch (_) { return; }
    if (msg.type === 'cmd') handleCmd(msg);
  };
  ws.onclose = () => { if (!stopping) reconnectTimer = setTimeout(connect, 2000); };
  ws.onerror = () => {};
}

async function handleCmd({ id, cmd, args }) {
  const reply = (ok, result, error) => wsSend({ type: 'reply', id, ok, result, error });
  try {
    switch (cmd) {
      case 'watch_start':
        cap.configure({ archiveFps: args.archiveFps, archiveWidth: args.archiveWidth });
        cap.watchStart(args);
        return reply(true, { stats: cap.stats });
      case 'watch_stop':
        cap.watchStop();
        return reply(true, { stats: cap.stats });
      case 'snapshot':
        return reply(true, await cap.snapshot(args?.width));
      case 'stats':
        return reply(true, { stats: cap.stats, vstate });
      default: {
        const r = await chrome.runtime.sendMessage({ target: 'sw', type: 'control', cmd, args });
        if (r?.result?.state) vstate = { ...vstate, ...r.result.state };
        return reply(!!r?.ok, r?.result, r?.error);
      }
    }
  } catch (e) {
    reply(false, null, String(e?.message || e));
  }
}

async function start({ streamId, tabId, title, url }) {
  stopping = false;
  tabInfo = { tabId, title, url };
  stream = await navigator.mediaDevices.getUserMedia({
    audio: { mandatory: { chromeMediaSource: 'tab', chromeMediaSourceId: streamId } },
    video: {
      mandatory: {
        chromeMediaSource: 'tab', chromeMediaSourceId: streamId,
        maxFrameRate: 30, maxWidth: 1920, maxHeight: 1080
      }
    }
  });

  // Capturing a tab mutes it for the user, so play the audio back, and measure loudness.
  let analyser = null;
  if (stream.getAudioTracks().length) {
    audioCtx = new AudioContext();
    const src = audioCtx.createMediaStreamSource(stream);
    src.connect(audioCtx.destination);
    analyser = audioCtx.createAnalyser();
    analyser.fftSize = 2048;
    src.connect(analyser);
  }

  videoEl = document.createElement('video');
  videoEl.muted = true;
  videoEl.srcObject = stream;
  await videoEl.play();

  stream.getVideoTracks()[0].addEventListener('ended', () => {
    stopAll();
    chrome.runtime.sendMessage({ target: 'sw', type: 'stopped' }).catch(() => {});
  });

  cap = new VideoWatchCapture({
    track: stream.getVideoTracks()[0], source: videoEl, analyser, getVState: () => vstate, sendBinary, sendText: wsSend, canSend
  });
  cap.start();
  stateTimer = setInterval(() => {
    if (vstate) wsSend({ type: 'state', state: { ...vstate, mediaNow: cap.mediaTime() } });
  }, 500);
  connect();
}

function stopAll() {
  if (stopping) return;
  stopping = true;
  wsSend({ type: 'event', event: 'capture_stopped' });
  clearInterval(stateTimer); clearTimeout(reconnectTimer);
  cap?.stop();
  stream?.getTracks().forEach((t) => t.stop());
  audioCtx?.close().catch(() => {});
  setTimeout(() => ws?.close(), 100);
  cap = null; stream = null; audioCtx = null; vstate = null;
}

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (msg?.target !== 'offscreen') return false;
  switch (msg.type) {
    case 'start':
      start(msg).then(() => sendResponse({ ok: true }), (e) => sendResponse({ ok: false, error: String(e) }));
      return true;
    case 'stop':
      stopAll();
      sendResponse({ ok: true });
      return false;
    case 'vstate':
      vstate = msg.state;
      return false;
    case 'vevent':
      if (msg.state) vstate = { ...vstate, ...msg.state };
      wsSend({ type: 'event', event: msg.event, media: msg.media, detail: msg.detail || '' });
      return false;
  }
  return false;
});
