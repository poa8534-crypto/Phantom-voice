#!/usr/bin/env python3
"""How lively is she? Each mood's sentences are made with the real voice, saved as WAV files (nothing is played),
and the pitch spread of each is measured: the standard deviation of the voiced pitch, in semitones.

    ~/.local/opt/phantom-voice/bin/python phantom_voice/bench/expressive_bench.py /tmp/voice-samples

Used to choose the donor voices and spreads in prosody.py. Flat speech is about 2.4 semitones here.
"""
from __future__ import annotations

import sys
import time
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import worker  # noqa: E402
from phantom_voice.app import MOOD_PITCH, MOOD_SPEED  # noqa: E402

SENTENCES = [
    ("calm", "The meeting is at three, and it should take about an hour."),
    ("upbeat", "Oh, that's great news, your build finally passed!"),
    ("curious", "Do you want me to check the weather for tomorrow too?"),
    ("careful", "Be careful with that command, it deletes everything in the folder."),
    ("sorry", "Sorry, I couldn't find anything about that game."),
    ("upbeat", "Rust one point one hundred is out, and it's a big one!"),
    ("calm", "It mostly speeds up compile times and tidies the error messages."),
]
FMIN, FMAX = 100.0, 450.0


def f0_track(x: np.ndarray, rate: int, frame: float = 0.04, hop: float = 0.01) -> np.ndarray:
    n, h = int(frame * rate), int(hop * rate)
    lo, hi = int(rate / FMAX), int(rate / FMIN)
    rms_all = np.sqrt(np.mean(x ** 2)) + 1e-9
    out = []
    win = np.hanning(n)
    for s in range(0, len(x) - n, h):
        f = x[s:s + n]
        if np.sqrt(np.mean(f ** 2)) < 0.25 * rms_all:
            out.append(0.0); continue
        f = (f - f.mean()) * win
        spec = np.fft.rfft(f, 2 * n)
        ac = np.fft.irfft(spec * np.conj(spec))[:n]
        if ac[0] <= 0:
            out.append(0.0); continue
        ac = ac / ac[0]
        lag = lo + int(np.argmax(ac[lo:hi]))
        if ac[lag] < 0.5:
            out.append(0.0); continue
        # parabolic refinement
        if 1 <= lag < len(ac) - 1:
            a, b, c = ac[lag - 1], ac[lag], ac[lag + 1]
            d = 0.5 * (a - c) / (a - 2 * b + c + 1e-12)
        else:
            d = 0.0
        out.append(rate / (lag + d))
    return np.array(out)


def stats(x: np.ndarray, rate: int):
    f = f0_track(np.asarray(x, dtype=np.float64), rate)
    v = f[f > 0]
    if len(v) < 5:
        return float("nan"), float("nan"), 0.0
    st = 12 * np.log2(v / np.median(v))
    return float(np.std(st)), float(np.median(v)), len(v) / len(f)


def save(path: Path, x: np.ndarray, rate: int) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype(np.int16).tobytes())


def main() -> int:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "voice-samples")
    out.mkdir(parents=True, exist_ok=True)
    eng = worker.KokoroEngine()
    print("pitch inside the model:", eng.pitch_inside)
    list(eng.synth("Warm up."))
    parts, spreads, made, spoken = [], [], 0.0, 0.0
    for i, (mood, text) in enumerate(SENTENCES, 1):
        t = time.monotonic()
        x = np.concatenate(list(eng.synth(text, MOOD_SPEED[mood], MOOD_PITCH[mood], mood)))
        made += time.monotonic() - t
        spoken += len(x) / eng.rate
        sd, med, _ = stats(x, eng.rate)
        spreads.append(sd)
        save(out / f"{i}-{mood}.wav", x, eng.rate)
        parts += [x, np.zeros(int(0.35 * eng.rate), np.float32)]
        print(f"{mood:8s} spread {sd:4.2f} st  median {med:5.1f} Hz  {text}")
    save(out / "all.wav", np.concatenate(parts), eng.rate)
    print(f"mean spread {np.nanmean(spreads):.2f} st; real-time factor {made / spoken:.2f}; files in {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
