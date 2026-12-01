#!/usr/bin/env python3
"""How does the wake model score the different ways of calling it, and what does it wrongly answer to?

    python phantom_voice/bench/wake_variants.py

Generated voices (no microphone, no sound). Each phrase is put in quiet room noise at two loudness levels
(-20 dBFS, and -33 dBFS like a Bluetooth headset) and the highest model score over the clip is reported;
'fires' applies the same rule as the app. Generated voices are not yours: use this to compare settings, then
confirm by speaking.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import worker  # noqa: E402

RATE = 16000
CALLS = ["Hey Jarvis", "Hey, Jarvis!", "Jarvis", "Jarvis?", "Okay Jarvis", "Hi Jarvis", "Hey!", "Hey", "Yo Jarvis", "Hey Jarvis, check the strings"]
NOT_CALLS = ["Hey, can you pass the salt", "That is a service on the server", "Harvey is on the phone", "Let us look at the binary", "Hey there, how are you", "The file is a PNG image", "Javis and Darvis went out"]
VOICES = ["af_bella", "am_michael", "bf_emma", "am_adam"]


def speak(k, text: str, voice: str, db: float, rng) -> np.ndarray:
    s, r = k.create(text, voice=voice, speed=1.0, lang="en-us")
    x = np.interp(np.linspace(0, len(s), int(len(s) * RATE / r), endpoint=False), np.arange(len(s)), s).astype(np.float32)
    x *= 10 ** (db / 20) / float(np.sqrt(np.mean(x**2)))
    pad = np.zeros(int(1.0 * RATE), dtype=np.float32)
    clip = np.concatenate([pad, x, pad, pad])
    return clip + (rng.standard_normal(len(clip)) * 10 ** ((db - 28) / 20)).astype(np.float32)


def peak(w, audio: np.ndarray) -> tuple[float, bool]:
    w.reset()
    best, fired = 0.0, False
    for i in range(0, len(audio) - 511, 512):
        # the same two readings as the app: the best chunk score, and whether the rule fired
        if w.feed(audio[i : i + 512]) is not None:
            fired = True
    best = w._peak
    return best, fired


def main() -> None:
    from kokoro_onnx import Kokoro

    k = Kokoro(str(worker.DATA / "kokoro" / "kokoro-v1.0.onnx"), str(worker.DATA / "kokoro" / "voices-v1.0.bin"))
    w = worker.WakeWord()
    rng = np.random.default_rng(1)
    print(f"threshold {w.THRESHOLD}, hits {w.HITS}, fire-now {w.FIRE_NOW}\n")
    print(f"{'phrase':34} " + "  ".join(f"{d:>14}" for d in ("-20 dBFS", "-33 dBFS")))
    for title, phrases in (("CALLS (should fire)", CALLS), ("NOT CALLS (must not fire)", NOT_CALLS)):
        print(f"\n{title}")
        for text in phrases:
            cells = []
            for db in (-20.0, -33.0):
                fires, top = 0, 0.0
                for v in VOICES:
                    w._peak = 0.0
                    p, fired = peak(w, speak(k, text, v, db, rng))
                    fires += fired
                    top = max(top, p)
                cells.append(f"{fires}/{len(VOICES)} (best {top:.2f})")
            print(f"{text:34} " + "  ".join(f"{c:>14}" for c in cells))


if __name__ == "__main__":
    main()
