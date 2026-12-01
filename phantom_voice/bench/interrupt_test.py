#!/usr/bin/env python3
"""Can you interrupt it? Scripted, with no microphone and no sound.

The "microphone" is a WAV file; what the worker says goes nowhere (PHANTOM_VOICE_TEST_NOPLAY).
Case 1: while it reads a long reply, someone says "wait, stop" -> it must stop within 0.5 s of the first word,
        and report what it had actually said.
Case 2: a cough-length burst of noise -> it must NOT stop, and must finish the reply.

    python phantom_voice/bench/interrupt_test.py
"""

from __future__ import annotations

import json
import os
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
REPLY = [
    "The file is a PNG, so the first thing to check is whether anything is hidden inside it.",
    "Run binwalk on it and look at the list of signatures it finds.",
    "Then read what is inside.",
]
SPEAK_AT = 1.0  # seconds after the microphone starts
CUT_AT = 4.0  # where the interrupting speech (or the cough) begins in the "microphone"


def make_audio(kind: str, path: Path) -> None:
    from kokoro_onnx import Kokoro

    audio = np.zeros(int(22 * RATE), dtype=np.float32)
    audio += (np.random.default_rng(2).standard_normal(len(audio)) * 0.0004).astype(np.float32)
    if kind == "speech":
        k = Kokoro(str(worker.DATA / "kokoro" / "kokoro-v1.0.onnx"), str(worker.DATA / "kokoro" / "voices-v1.0.bin"))
        s, r = k.create("Wait, stop, I have a question.", voice="am_michael", speed=1.0, lang="en-us")
        x = np.interp(np.linspace(0, len(s), int(len(s) * RATE / r), endpoint=False), np.arange(len(s)), s).astype(np.float32)
        x *= 10 ** (-30 / 20) / float(np.sqrt(np.mean(x**2)))
    else:  # a cough: 150 ms of shaped noise
        n = int(0.15 * RATE)
        x = (np.random.default_rng(5).standard_normal(n) * np.hanning(n) * 0.25).astype(np.float32)
    audio[int(CUT_AT * RATE) : int(CUT_AT * RATE) + len(x)] += x
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes((np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes())


def run(kind: str) -> dict:
    wav = Path("/tmp") / f"phantom-voice-interrupt-{kind}.wav"
    make_audio(kind, wav)
    env = dict(os.environ, PHANTOM_VOICE_TEST_AUDIO=str(wav), PHANTOM_VOICE_TEST_NOPLAY="1", PHANTOM_VOICE_CHIME="0")
    p = subprocess.Popen([sys.executable, worker.__file__], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1, env=env)
    events: list[tuple[float, dict]] = []
    t0 = [0.0]

    def send(o: dict) -> None:
        p.stdin.write(json.dumps(o) + "\n")
        p.stdin.flush()

    def read() -> None:
        for line in p.stdout:
            if not line.startswith("{"):
                continue
            e = json.loads(line)
            events.append((time.monotonic() - t0[0], e))
            if e.get("event") == "vad" and e.get("speaking") is False:
                send({"cmd": "finish"})  # what the interface does after a moment of silence

    threading.Thread(target=read, daemon=True).start()

    start = time.monotonic()
    while time.monotonic() - start < 60 and not any(e.get("event") == "ready" for _, e in events):
        time.sleep(0.1)
    t0[0] = time.monotonic()
    send({"cmd": "start"})
    time.sleep(SPEAK_AT)
    for sentence in REPLY:
        send({"cmd": "speak", "id": 1, "text": sentence})
    send({"cmd": "speak_end", "id": 1})
    time.sleep(22.0 - SPEAK_AT)
    send({"cmd": "quit"})
    p.wait(timeout=20)
    return {"events": events, "text": " ".join(REPLY)}


def main() -> int:
    ok = True

    def check(name: str, good: bool, detail: str = "") -> None:
        nonlocal ok
        ok = ok and good
        print(f"{'ok  ' if good else 'FAIL'} {name} {detail}")

    r = run("speech")
    ev = r["events"]
    cut = [(t, e) for t, e in ev if e.get("event") == "interrupted"]
    check("overlapping speech interrupts it", len(cut) == 1)
    if cut:
        t, e = cut[0]
        check("it stops within 0.5 s of the first word", 0 < t - CUT_AT < 0.5, f"({(t - CUT_AT) * 1000:.0f} ms after the speech began)")
        said = e.get("spoken_text", "")
        check("it reports what it had actually said", bool(said) and r["text"].startswith(said[:20]) and len(said) < len(r["text"]), f"({said[:70]!r}...)")
        ends = [e2 for _, e2 in ev if e2.get("event") == "speech_end"]
        check("the reply is reported as cut off", any(x.get("interrupted") for x in ends))
        names = [e2.get("event") for _, e2 in ev]
        check("'interrupted' is announced before the speech ends", names.index("interrupted") < len(names) - 1 and all(not (e2.get("event") == "speech_end" and t2 < t) for t2, e2 in ev if e2.get("id") == 1))
        heard = " ".join(e2.get("text", "") for t2, e2 in ev if e2.get("event") == "transcript" and t2 >= t).lower()
        check("what you said while cutting in is heard whole (the start is not lost)", "wait" in heard and "question" in heard, f"({heard!r})")
        stuck = [e2 for t2, e2 in ev if e2.get("event") == "vad" and e2.get("speaking") is False and t2 >= t]
        check("the end of your speech is reported (the orb does not stay on 'listening')", bool(stuck))
        check("it then hears you (speech detected)", any(e2.get("event") == "vad" and e2.get("speaking") and t2 >= t - 0.05 for t2, e2 in ev))

    r = run("cough")
    ev = r["events"]
    check("a cough does not interrupt it", not any(e.get("event") == "interrupted" for _, e in ev))
    ends = [e for _, e in ev if e.get("event") == "speech_end"]
    check("it finishes the whole reply", len(ends) == 1 and not ends[0].get("interrupted"), f"({len(ends)} reply end(s))")
    print("RESULT:", "interruption works" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
