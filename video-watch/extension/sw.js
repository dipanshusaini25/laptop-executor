// Service worker: starts/stops tab capture, relays video state and control commands
// between the page (content.js) and the offscreen capture document (offscreen.js).

const OFFSCREEN_URL = 'offscreen.html';
const frames = new Map(); // frameId -> { state, at }

async function getCapture() {
  const { capture } = await chrome.storage.session.get('capture');
  return capture || null;
}
async function setCapture(c) {
  if (c) await chrome.storage.session.set({ capture: c });
  else await chrome.storage.session.remove('capture');
}

async function ensureOffscreen() {
  const existing = await chrome.runtime.getContexts({ contextTypes: ['OFFSCREEN_DOCUMENT'] });
  if (existing.length) return;
  await chrome.offscreen.createDocument({
    url: OFFSCREEN_URL,
    reasons: ['USER_MEDIA', 'AUDIO_PLAYBACK'],
    justification: 'Capture the tab video/audio and stream frames to the local AI server.'
  });
}

async function closeOffscreen() {
  const existing = await chrome.runtime.getContexts({ contextTypes: ['OFFSCREEN_DOCUMENT'] });
  if (existing.length) await chrome.offscreen.closeDocument();
}

async function badge(text, color) {
  await chrome.action.setBadgeText({ text });
  if (color) await chrome.action.setBadgeBackgroundColor({ color });
}

async function start(tab) {
  try {
    // Make sure the page script exists in tabs that were open before the extension loaded.
    await chrome.scripting.executeScript({ target: { tabId: tab.id, allFrames: true }, files: ['content.js'] })
      .catch(() => {});
    await ensureOffscreen();
    const streamId = await chrome.tabCapture.getMediaStreamId({ targetTabId: tab.id });
    frames.clear();
    await setCapture({ tabId: tab.id });
    await chrome.runtime.sendMessage({
      target: 'offscreen', type: 'start', streamId, tabId: tab.id, title: tab.title, url: tab.url
    });
    await badge('ON', '#d93025');
  } catch (e) {
    console.error('start failed', e);
    await setCapture(null);
    await badge('ERR', '#5f6368');
    setTimeout(() => badge(''), 4000);
  }
}

async function stop() {
  try { await chrome.runtime.sendMessage({ target: 'offscreen', type: 'stop' }); } catch (_) {}
  await closeOffscreen().catch(() => {});
  await setCapture(null);
  frames.clear();
  await badge('');
}

chrome.action.onClicked.addListener(async (tab) => {
  const cap = await getCapture();
  if (cap) {
    await stop();
    if (cap.tabId === tab.id) return; // toggle off
  }
  await start(tab);
});

chrome.tabs.onRemoved.addListener(async (tabId) => {
  const cap = await getCapture();
  if (cap && cap.tabId === tabId) await stop();
});

// Pick the frame (top page or iframe) that holds the biggest, most recently reported video.
function bestFrame() {
  const now = Date.now();
  let best = null;
  for (const [frameId, f] of frames) {
    if (now - f.at > 3000) continue;
    const area = (f.state.rect?.w || 0) * (f.state.rect?.h || 0);
    const score = area + (f.state.paused ? 0 : 1e9); // prefer a playing video
    if (!best || score > best.score) best = { frameId, state: f.state, score };
  }
  return best;
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg?.target === 'offscreen') return false; // not for us

  // From content.js
  if (msg?.type === 'vstate' || msg?.type === 'vevent') {
    getCapture().then((cap) => {
      if (!cap || sender.tab?.id !== cap.tabId) return;
      if (msg.type === 'vstate') {
        frames.set(sender.frameId, { state: msg.state, at: Date.now() });
        const b = bestFrame();
        if (b && b.frameId === sender.frameId) {
          chrome.runtime.sendMessage({
            target: 'offscreen', type: 'vstate',
            state: { ...b.state, frameId: b.frameId, topFrame: b.frameId === 0 }
          }).catch(() => {});
        }
      } else {
        const b = bestFrame();
        if (!b || b.frameId === sender.frameId) {
          chrome.runtime.sendMessage({ target: 'offscreen', type: 'vevent', ...msg }).catch(() => {});
        }
      }
    });
    return false;
  }

  // From offscreen.js: run a playback command in the page.
  if (msg?.target === 'sw' && msg.type === 'control') {
    (async () => {
      const cap = await getCapture();
      if (!cap) throw new Error('not capturing');
      const b = bestFrame();
      if (!b) throw new Error('no video found on the page');
      return await chrome.tabs.sendMessage(cap.tabId, { type: 'control', cmd: msg.cmd, args: msg.args },
        { frameId: b.frameId });
    })().then((r) => sendResponse(r || { ok: false, error: 'no response from page' }),
              (e) => sendResponse({ ok: false, error: String(e?.message || e) }));
    return true;
  }

  if (msg?.target === 'sw' && msg.type === 'stopped') {
    // Capture ended from the offscreen side (e.g. tab capture track ended).
    stop();
    return false;
  }
  return false;
});
