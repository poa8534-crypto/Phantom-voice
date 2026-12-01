#!/usr/bin/env python3
"""Does the worker hear 'Hey Jarvis' again after going back to waiting?

No microphone: the calls are synthetic voices in a WAV file that the worker reads instead.
The driver behaves like the app: after each wake it waits 8 s (the quiet follow-up window),
sends `rearm`, and the next call comes 2 s later.

    python phantom_voice/bench/rearm_test.py
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import worker  # noqa: E402

RATE = 16000
OUT = Path("/tmp") / "phantom-voice-rearm-test.wav"


def synth(text: str, voice: str) -> np.ndarray:
    from kokoro_onnx import Kokoro

    k = Kokoro(str(worker.DATA / "kokoro" / "kokoro-v1.0.onnx"), str(worker.DATA / "kokoro" / "voices-v1.0.bin"))
    s, r = k.create(text, voice=voice, speed=1.0, lang="en-us")
    x = np.interp(np.linspace(0, len(s), int(len(s) * RATE / r), endpoint=False), np.arange(len(s)), s).astype(np.float32)
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(len(x), 1 / RATE)
    X[f > 3400] = 0  # a headset's narrow band
    x = np.fft.irfft(X, len(x)).astype(np.float32)
    return x * (10 ** (-33 / 20) / float(np.sqrt(np.mean(x**2))))  # quiet, like the headset: about -33 dBFS


def main() -> int:
    calls = [(3.0, "Hey Jarvis.", "af_bella"), (15.0, "Hey Jarvis.", "am_michael"), (30.0, "Hey Jarvis, where do I start?", "af_heart")]
    total = 42.0
    audio = np.zeros(int(total * RATE), dtype=np.float32)
    rng = np.random.default_rng(1)
    audio += (rng.standard_normal(len(audio)) * 0.0004).astype(np.float32)  # a little room noise
    for at, text, voice in calls:
        x = synth(text, voice)
        audio[int(at * RATE) : int(at * RATE) + len(x)] += x
    with wave.open(str(OUT), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes((np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes())

    env = dict(os.environ, PHANTOM_VOICE_TEST_AUDIO=str(OUT), PHANTOM_VOICE_WAKE_DEBUG="1", PHANTOM_VOICE_CHIME="0")
    p = subprocess.Popen([sys.executable, str(Path(worker.__file__)), ], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1, env=env)
    events: list[tuple[float, dict]] = []
    trace: list[tuple[float, str]] = []

    def send(c: str) -> None:
        p.stdin.write(json.dumps({"cmd": c}) + "\n")
        p.stdin.flush()

    t0 = [0.0]

    def out() -> None:
        for line in p.stdout:
            if not line.startswith("{"):
                continue
            e = json.loads(line)
            events.append((time.monotonic() - t0[0], e))
            if e.get("event") == "wake":
                # The app: a session that begins with the phrase ends after 8 quiet seconds, then it waits again.
                threading.Timer(8.0, lambda: send("rearm")).start()

    threading.Thread(target=out, daemon=True).start()
    threading.Thread(target=lambda: [trace.append((time.monotonic() - t0[0], l.strip())) for l in p.stderr], daemon=True).start()
    start = time.monotonic()
    while time.monotonic() - start < 60 and not any(e.get("event") == "ready" for _, e in events):
        time.sleep(0.1)
    t0[0] = time.monotonic()
    send("arm")
    time.sleep(total + 2)
    send("quit")
    p.wait(timeout=20)

    heard = [(round(t, 1), e.get("score")) for t, e in events if e.get("event") == "wake"]
    modes = [(round(t, 1), e.get("mode")) for t, e in events if e.get("event") == "mode"]
    print("calls were made at:", [c[0] for c in calls], "seconds")
    print("wakes heard at:    ", heard)
    print("mode changes:      ", modes)
    for at, _, _ in calls:
        rows = [(t, re.search(r"best score ([0-9.]+)", l)) for t, l in trace if "[wake]" in l and at - 0.5 <= t <= at + 2.5]
        best = max([float(m.group(1)) for _, m in rows if m] or [0.0])
        print(f"   call at {at:4.0f} s: best wake score in that window = {best:.2f}")
    ok = len(heard) == len(calls)
    print("RESULT:", "every call was heard" if ok else f"only {len(heard)} of {len(calls)} calls were heard")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
