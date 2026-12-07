"""Blind hearing test: a fresh random clip on every call, so the answer can't be known in advance.

Clip (16 kHz mono WAV, ~5-6 s): soft music in a random key/tempo throughout, a random spoken sentence
(Windows text-to-speech) and one random sound effect at a random time. The answer is kept in memory
and in ~/.video-watch/blind_answer.json until audio_blind_test_answer is called.
"""
from __future__ import annotations

import io
import json
import random
import subprocess
import tempfile
import time
import wave
from pathlib import Path

import numpy as np

SR = 16000
ANSWER_FILE = Path.home() / ".video-watch" / "blind_answer.json"

COLORS = ["red", "green", "yellow", "purple", "orange", "silver", "golden", "brown"]
ANIMALS = ["tiger", "rabbit", "camel", "parrot", "monkey", "turtle", "dolphin", "elephant"]
THINGS = ["boxes", "apples", "pencils", "candles", "buckets", "kites", "spoons", "drums"]
NUMBERS = ["two", "three", "four", "five", "six", "seven", "eight", "nine"]
PLACES = ["kitchen", "garden", "station", "library", "market", "rooftop", "village", "harbor"]


def _sentence(rng: random.Random) -> str:
    return (f"The {rng.choice(COLORS)} {rng.choice(ANIMALS)} carried {rng.choice(NUMBERS)} "
            f"{rng.choice(THINGS)} to the {rng.choice(PLACES)}.")


def _tts(text: str) -> np.ndarray:
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "s.wav"
        ps = ("Add-Type -AssemblyName System.Speech; "
              "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
              "$f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, "
              "[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono); "
              f"$s.SetOutputToWaveFile('{out}', $f); $s.Speak('{text}'); $s.Dispose()")
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True, timeout=30,
                       capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        with wave.open(str(out)) as w:
            sp = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768
    nz = np.where(np.abs(sp) > 0.02)[0]
    return sp[max(0, nz[0] - 800): nz[-1] + 1600] if len(nz) else sp


def _tone(n, f, start, dur, vol, decay, harmonics=((1, 1.0),)):
    out = np.zeros(n)
    i0 = int(start * SR)
    m = min(int(dur * SR), n - i0)
    if m <= 0:
        return out
    tt = np.arange(m) / SR
    env = np.exp(-decay * tt) * np.minimum(1, tt * 200)
    out[i0:i0 + m] = vol * env * sum(a * np.sin(2 * np.pi * f * k * tt) for k, a in harmonics)
    return out


def _effect(kind: str, n: int, at: float, rng: random.Random) -> np.ndarray:
    if kind == "doorbell ding-dong":
        bell = ((1, 1.0), (2.76, 0.5), (5.4, 0.25))
        return _tone(n, 659.3, at, 1.6, 0.45, 2.2, bell) + _tone(n, 523.3, at + 0.55, 1.6, 0.45, 2.2, bell)
    if kind == "three short beeps":
        return sum(_tone(n, 1000, at + i * 0.25, 0.12, 0.35, 0.0) for i in range(3))
    if kind == "dog-bark-like noise bursts":
        out = np.zeros(n)
        for i in range(2):
            i0 = int((at + i * 0.35) * SR); m = min(int(0.15 * SR), n - i0)
            if m > 0:
                tt = np.arange(m) / SR
                noise = np.convolve(rng.standard_normal(m), np.ones(6) / 6, "same")
                out[i0:i0 + m] = 0.6 * noise * np.exp(-18 * tt) * (1 + np.sin(2 * np.pi * 420 * tt))
        return out
    if kind == "rising whistle":
        out = np.zeros(n)
        i0 = int(at * SR); m = min(int(0.8 * SR), n - i0)
        tt = np.arange(m) / SR
        freq = 900 + 1400 * tt / 0.8
        out[i0:i0 + m] = 0.35 * np.sin(2 * np.pi * np.cumsum(freq) / SR) * np.minimum(1, tt * 40) * np.minimum(1, (0.8 - tt) * 40)
        return out
    # hand clap: short white-noise hits
    out = np.zeros(n)
    for i in range(3):
        i0 = int((at + i * 0.3) * SR); m = min(int(0.06 * SR), n - i0)
        if m > 0:
            out[i0:i0 + m] = 0.7 * rng.standard_normal(m) * np.exp(-60 * np.arange(m) / SR)
    return out


EFFECTS = ["doorbell ding-dong", "three short beeps", "dog-bark-like noise bursts", "rising whistle", "three hand claps"]
KEYS = {"C major": (261.6, [0, 4, 7]), "D major": (293.7, [0, 4, 7]), "A minor": (220.0, [0, 3, 7]),
        "E minor": (164.8, [0, 3, 7]), "G major": (196.0, [0, 4, 7]), "F major": (174.6, [0, 4, 7])}


def make_clip() -> tuple[bytes, dict]:
    rng = random.Random()
    text = _sentence(rng)
    sp = _tts(text)
    key = rng.choice(list(KEYS))
    root, steps = KEYS[key]
    beat = rng.choice([0.2, 0.25, 0.33])
    has_music = rng.random() < 0.8
    effect = rng.choice(EFFECTS)

    speech_at = round(rng.uniform(0.3, 1.0), 2)
    speech_end = speech_at + len(sp) / SR
    effect_at = round(speech_end + rng.uniform(0.3, 0.8), 2)
    total = effect_at + 2.0
    n = int(total * SR)
    music = np.zeros(n)
    if has_music:
        for b in range(int(total / beat)):
            f = root * 2 ** (steps[b % 3] / 12) * (2 if b % 4 == 3 else 1)
            music += _tone(n, f, b * beat, 1.0, 0.09, 3.0, ((1, 1.0), (2, 0.4), (3, 0.15)))
    mix = music.copy()
    s0 = int(speech_at * SR)
    mix[s0:s0 + len(sp)] += sp[: n - s0] * 0.9
    mix += _effect(effect if effect != "three hand claps" else "clap", n, effect_at, rng)
    mix = (mix / max(1e-9, np.abs(mix).max()) * 0.9 * 32767).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR); w.writeframes(mix.tobytes())
    answer = {
        "made": time.strftime("%Y-%m-%d %H:%M:%S"),
        "speech": text, "speech_seconds": [round(speech_at, 2), round(speech_end, 2)],
        "music": f"soft piano-like arpeggio in {key}, one note every {beat} s" if has_music else "NO music in this clip",
        "effect": effect, "effect_at_seconds": effect_at,
        "duration_seconds": round(total, 2),
    }
    ANSWER_FILE.write_text(json.dumps(answer, indent=1), encoding="utf-8")
    return buf.getvalue(), answer


def read_answer() -> dict | None:
    try:
        return json.loads(ANSWER_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
