"""Browser audio capture and bounded asynchronous Whisper transcription."""
from __future__ import annotations

import asyncio
import os
import base64
import sys
import threading
import time
import numpy as np

SR = 16000
CAPTURE_JS = """() => {
  const v = [...document.querySelectorAll('video')].find(x => !x.paused && x.readyState > 2) || document.querySelector('video');
  if (!v) return 'no video';
  const old = window.__vw;
  if (old && old.version === 2 && old.v === v && old.ctx.state !== 'closed') {
    old.active = true; old.ctx.resume().catch(()=>{}); return 'already';
  }
  if (old) { old.active = false; try { old.ctx.close(); } catch(e) {} }
  if (v.muted) v.muted = false;
  const ctx = new AudioContext({sampleRate: 16000});
  let src;
  const ms = v.captureStream && v.captureStream();
  if (ms && ms.getAudioTracks().length) src = ctx.createMediaStreamSource(ms);
  else { src = ctx.createMediaElementSource(v); src.connect(ctx.destination); }
  const proc = ctx.createScriptProcessor(4096, 1, 1);
  const st = {version:2, v, ctx, src, proc, chunks: [], active: true, last: null};
  proc.onaudioprocess = e => {
    if (!st.active || v.paused || v.ended || v.seeking) return;
    const f = e.inputBuffer.getChannelData(0), i = new Int16Array(f.length);
    for (let k = 0; k < f.length; k++) i[k] = Math.max(-1, Math.min(1, f[k])) * 32767;
    const rate = v.playbackRate || 1, t = Math.max(0, v.currentTime - f.length / ctx.sampleRate * rate);
    if (st.last !== null && Math.abs(t-st.last) > 1.5) st.chunks = [];
    st.last = t + f.length / ctx.sampleRate * rate;
    st.chunks.push({i,t,rate});
    while (st.chunks.length > Math.ceil(ctx.sampleRate * 12 / 4096)) st.chunks.shift();
  };
  const mute = ctx.createGain(); mute.gain.value = 0;
  src.connect(proc); proc.connect(mute); mute.connect(ctx.destination);
  ctx.resume().catch(()=>{}); window.__vw = st; return 'started ' + ctx.state;
}"""
RESET_JS = """() => { const s=window.__vw; if(s){s.active=false;s.chunks=[];s.last=null;} }"""
TAKE_JS = """() => { const st = window.__vw; if (!st || !st.chunks.length) return null;
  const chunks=st.chunks; st.chunks=[]; const t=chunks[0].t, rate=chunks[0].rate;
  const n=chunks.reduce((a,c)=>a+c.i.length,0), all=new Int16Array(n); let o=0;
  for (const c of chunks) { all.set(c.i,o); o+=c.i.length; }
  let s='';const b=new Uint8Array(all.buffer);
  for(let k=0;k<b.length;k+=0x8000)s+=String.fromCharCode.apply(null,b.subarray(k,k+0x8000));
  return {t,rate,sr:st.ctx.sampleRate,b64:btoa(s)}; }"""

def log(*a):
    print("[listen]", *a, file=sys.stderr, flush=True)

class Listener:
    def __init__(self):
        self.model = None
        self.model_task = None
        self.lock = threading.Lock()
        self.events = {"push": [], "pull": []}
        self.task = self.worker = self.starter = None
        self.page = None
        self.status = "off"
        self.language = None
        self.queue = None
        self.prompt = ""
        self.generation = 0

    def _load(self):
        from faster_whisper import WhisperModel
        self.model = WhisperModel(os.environ.get("VIDEO_WATCH_WHISPER_MODEL", "tiny"), device="cpu", compute_type="int8", cpu_threads=2)
        log("Whisper model ready")

    def _transcribe(self, pcm, t0, rate, language, prompt):
        a = pcm.astype(np.float32) / 32768
        db = 20 * np.log10(np.sqrt(np.mean(a ** 2)) + 1e-9)
        with self.lock:
            segs, _ = self.model.transcribe(a, language=language, beam_size=1, vad_filter=True,
                vad_parameters={"min_silence_duration_ms": 300}, initial_prompt=prompt or None,
                condition_on_previous_text=False)
            out = [(t0+s.start*rate, t0+s.end*rate, 'SPEECH: "'+s.text.strip()+'"')
                   for s in segs if s.text.strip()]
        if not out:
            out.append((t0, t0+len(a)/SR*rate, f"no speech detected (RMS {db:.0f} dBFS)"))
        w=SR//4
        if len(a)>=2*w:
            e=20*np.log10(np.sqrt((a[:len(a)//w*w].reshape(-1,w)**2).mean(1))+1e-9)
            for i in np.where((e>np.median(e)+12)&(e>-35))[0][:2]:
                out.append((t0+i*.25*rate,t0+i*.25*rate,f"sudden loud sound ({e[i]:.0f} dBFS)"))
        return out

    async def start(self,page,language=None):
        # The caller stops previous watches before creating this starter task.
        self.generation += 1
        gen=self.generation
        self.page=page
        self.language=None if language in (None,"","auto") else language
        self.queue=asyncio.Queue(maxsize=8)
        self.events={"push":[],"pull":[]}
        self.prompt=""
        self.status="loading Whisper "+os.environ.get("VIDEO_WATCH_WHISPER_MODEL", "tiny")
        try:
            await asyncio.wait_for(page.evaluate(RESET_JS),3)
            r=await asyncio.wait_for(page.evaluate(CAPTURE_JS),3)
            log("start:",r)
            self.task=asyncio.create_task(self._capture(page,gen,self.queue))
            if self.model is None:
                if self.model_task is None or self.model_task.done():
                    self.model_task=asyncio.create_task(asyncio.to_thread(self._load))
                await asyncio.shield(self.model_task)
            if gen!=self.generation: return
            self.status="waiting for audio"
            self.worker=asyncio.create_task(self._work(gen,self.queue,self.language))
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self.status=f"audio startup failed: {type(e).__name__}"
            log("start failed:",repr(e))

    async def stop(self):
        self.generation+=1
        current=asyncio.current_task()
        tasks=[t for t in (self.starter,self.task,self.worker) if t and t is not current]
        for t in tasks: t.cancel()
        if tasks: await asyncio.gather(*tasks,return_exceptions=True)
        self.starter=self.task=self.worker=None
        if self.page:
            try: await asyncio.wait_for(self.page.evaluate(RESET_JS),2)
            except Exception: pass
        self.page=None
        self.events={"push":[],"pull":[]}
        self.status="off"
        self.queue=None

    async def _capture(self,page,gen,q):
        buf=np.zeros(0,np.int16); t0=None; rate=1.0
        while gen==self.generation:
            await asyncio.sleep(.7)
            try:
                await asyncio.wait_for(page.evaluate(CAPTURE_JS),3)
                d=await asyncio.wait_for(page.evaluate(TAKE_JS),3)
                if not d: continue
                pcm=np.frombuffer(base64.b64decode(d["b64"]),dtype="<i2")
                sr=int(d.get("sr",SR)); new_rate=float(d.get("rate",1)); t=float(d["t"])
                if sr!=SR and len(pcm):
                    pcm=np.interp(np.arange(round(len(pcm)*SR/sr))*sr/SR,np.arange(len(pcm)),pcm).astype(np.int16)
                if t0 is None or abs(t-(t0+len(buf)/SR*rate))>1.5 or new_rate!=rate:
                    buf=np.zeros(0,np.int16);t0=t;rate=new_rate
                buf=np.concatenate((buf,pcm))
                while len(buf)>=3*SR:
                    chunk,buf=buf[:3*SR].copy(),buf[3*SR:]
                    if q.full():
                        q.get_nowait();log("audio backlog full; dropped oldest chunk")
                    q.put_nowait((chunk,t0,rate))
                    log("queued",len(chunk),"samples, peak",int(np.abs(chunk.astype(np.int32)).max()),"at",round(t0,2),"queue",q.qsize())
                    t0+=3*rate
            except asyncio.CancelledError: raise
            except Exception as e:
                self.status=f"audio capture error: {type(e).__name__}"
                log("capture failed:",repr(e))

    async def _work(self,gen,q,language):
        while gen==self.generation:
            pcm,t0,rate=await q.get()
            self.status="transcribing"
            started=time.monotonic()
            try:
                out=await asyncio.to_thread(self._transcribe,pcm,t0,rate,language,self.prompt)
                if gen!=self.generation: return
                for channel in self.events:
                    self.events[channel]=(self.events[channel]+out)[-120:]
                speech=[e[2] for e in out if e[2].startswith("SPEECH:")]
                if speech: self.prompt=" ".join(speech)[-200:]
                log("transcribed",round(t0,2),"in",round(time.monotonic()-started,2),"s; speech segments",len(speech))
                self.status="on"
            except asyncio.CancelledError: raise
            except Exception as e:
                self.status=f"Whisper error: {type(e).__name__}"
                log("whisper failed:",repr(e))

    def take(self,channel="pull"):
        ev=self.events[channel]
        self.events[channel]=[]
        return ev

LISTENER=Listener()
