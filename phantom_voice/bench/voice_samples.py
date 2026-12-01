#!/usr/bin/env python3
"""Listening test: the same sentences in several voices, played through your headset.

    ~/.local/opt/phantom-voice/bin/python phantom_voice/bench/voice_samples.py

Each voice announces its letter, then reads the same three sentences, so you can pick by ear.
It also prints how long each voice took to make, against how long it lasts (real-time factor:
below 1.0 means faster than speech, which is what a conversation needs).
Samples are saved under ~/.local/share/phantom-voice/samples/ so they can be played again.
"""

from __future__ import annotations

import subprocess
import sys
import time
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import worker  # noqa: E402  (pick_sink, DATA)

DATA = worker.DATA
SENTENCES = (
    "The file is a PNG, so look for hidden data inside it.",
    "Run binwalk, then check the strings output for a flag.",
    "Port 8080 is open, and the server header says Apache 2.4.",
)


def piper_voice(name: str):
    from piper import PiperVoice

    voice = PiperVoice.load(str(DATA / "piper" / f"{name}.onnx"))

    def say(text: str) -> tuple[np.ndarray, int]:
        chunks = list(voice.synthesize(text))
        return np.concatenate([c.audio_float_array for c in chunks]).astype(np.float32), int(voice.config.sample_rate)

    return say


def kokoro_voice(name: str):
    from kokoro_onnx import Kokoro

    model = Kokoro(str(DATA / "kokoro" / "kokoro-v1.0.onnx"), str(DATA / "kokoro" / "voices-v1.0.bin"))

    def say(text: str) -> tuple[np.ndarray, int]:
        samples, rate = model.create(text, voice=name, speed=1.0, lang="en-us")
        return np.asarray(samples, dtype=np.float32), int(rate)

    return say


CANDIDATES = (
    ("A", "Piper lessac-medium (the voice in use now)", lambda: piper_voice("en_US-lessac-medium")),
    ("B", "Piper ryan-high", lambda: piper_voice("en_US-ryan-high")),
    ("C", "Kokoro af_heart (female)", lambda: kokoro_voice("af_heart")),
    ("D", "Kokoro af_bella (female)", lambda: kokoro_voice("af_bella")),
    ("E", "Kokoro am_michael (male)", lambda: kokoro_voice("am_michael")),
)


def play(samples: np.ndarray, rate: int, sink: str | None) -> None:
    pcm = (np.clip(samples, -1, 1) * 32767).astype(np.int16).tobytes()
    cmd = ["pw-play", "--raw", *(["--target", sink] if sink else []), "--rate", str(rate), "--channels", "1", "--format", "s16", "-"]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
    p.stdin.write(pcm)
    p.stdin.close()
    p.wait(timeout=60)


def save(name: str, samples: np.ndarray, rate: int) -> None:
    folder = DATA / "samples"
    folder.mkdir(parents=True, exist_ok=True)
    with wave.open(str(folder / f"{name}.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.clip(samples, -1, 1) * 32767).astype(np.int16).tobytes())


def main() -> int:
    only = {a.upper() for a in sys.argv[1:]}
    sink = worker.pick_sink("B0:38:E2:68:87:2A")  # the headset, when it is connected
    print("output:", sink or "the default speaker")
    rows = []
    for letter, label, build in CANDIDATES:
        if only and letter not in only:
            continue
        try:
            say = build()
            say("Warm up.")  # the first call pays for loading
        except Exception as e:  # noqa: BLE001
            print(f"{letter}  {label}: not available ({e})")
            continue
        made, spoken = 0.0, 0.0
        parts, rate = [], 24000
        for text in (f"Voice {letter}.", *SENTENCES):
            t = time.monotonic()
            samples, rate = say(text)
            made += time.monotonic() - t
            spoken += len(samples) / rate
            parts += [samples, np.zeros(int(rate * 0.35), dtype=np.float32)]
        whole = np.concatenate(parts)
        save(f"{letter}-{label.split()[0].lower()}", whole, rate)
        rows.append((letter, label, made / spoken, spoken))
        print(f"\n>>> Voice {letter}: {label}", flush=True)
        play(whole, rate, sink)
        time.sleep(0.6)
    print("\nreal-time factor (lower is faster; must stay under 1.0):")
    for letter, label, rtf, spoken in rows:
        print(f"  {letter}  {rtf:5.2f}   {spoken:4.1f} s of speech   {label}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
