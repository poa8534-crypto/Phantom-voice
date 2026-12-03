#!/usr/bin/env python3
"""Measure the speech chain on this computer, and optionally Claude's answer time.

    python tools/benchmark.py              # local models only; nothing leaves the computer
    python tools/benchmark.py --claude     # also asks Claude five fixed questions (uses your Claude Code account)

Run it with the Python that Phantom Voice is installed in. The speech-to-text input is speech made by the voice
model itself: clean and noise free, so its accuracy is a best case, not what a room and a real voice give.
"""
import argparse
import json
import os
import platform
import re
import statistics
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "phantom_voice"), str(ROOT)]

import worker  # noqa: E402

SENTENCES = [
    "What is the weather going to be like today?",
    "Explain how a buffer overflow works in two sentences.",
    "Open the file manager and show me my downloads folder.",
    "How many days are left until the end of the year?",
    "Tell me the difference between symmetric and asymmetric encryption.",
]
QUESTIONS = ["What is two plus two?", "Why is the sky blue?", "What does the HTTP status 404 mean?",
             "Give me one tip for staying focused.", "What is the latest stable version of the Linux kernel?"]


def rss_mb() -> float:
    try:
        return int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 1e6
    except OSError:
        return float("nan")


def timed(fn):
    start = time.perf_counter()
    out = fn()
    return out, time.perf_counter() - start


def speech_16k(engine, text: str):
    pcm, seconds = timed(lambda: np.concatenate(list(engine.synth(text))).astype(np.float32))
    n = int(len(pcm) * worker.RATE / engine.rate)
    audio = np.interp(np.linspace(0, len(pcm), n, endpoint=False), np.arange(len(pcm)), pcm).astype(np.float32)
    return audio, seconds, len(pcm) / engine.rate


def word_errors(said: str, heard: str) -> tuple[int, int]:
    a, b = (re.sub(r"[^a-z0-9 ]", "", s.lower().replace("-", " ")).split() for s in (said, heard))
    row = list(range(len(b) + 1))
    for i, w in enumerate(a, 1):
        prev, row[0] = row[0], i
        for j, h in enumerate(b, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (w != h))
    return row[-1], len(a)


def local() -> dict:
    out: dict = {"memory_mb": {"python and numpy": rss_mb()}, "load_s": {}}

    def load(name, fn):
        obj, seconds = timed(fn)
        out["load_s"][name] = seconds
        out["memory_mb"]["after " + name] = rss_mb()
        return obj

    vad = load("voice activity (Silero)", worker.StreamVAD)
    wake = load("wake word (openWakeWord)", worker.WakeWord)

    def recogniser():
        r = worker.Recogniser()
        r.model  # noqa: B018 - loads it
        return r

    rec = load("speech to text (Whisper)", recogniser)
    kokoro = load("voice (Kokoro)", worker.KokoroEngine)
    piper = load("fallback voice (Piper)", worker.PiperEngine)

    noise = np.random.default_rng(0).normal(0, 0.01, worker.RATE * 20).astype(np.float32)
    frames = [noise[i:i + worker.FRAME] for i in range(0, len(noise) - worker.FRAME + 1, worker.FRAME)]
    _, seconds = timed(lambda: [vad.prob(f) for f in frames])
    out["vad_ms_per_32ms_frame"] = 1000 * seconds / len(frames)
    _, seconds = timed(lambda: [wake.feed(f) for f in frames])
    out["wake_ms_per_second_of_audio"] = 1000 * seconds / (len(noise) / worker.RATE)

    for engine in (kokoro, piper):  # the first run of a fresh voice is slow: not counted
        list(engine.synth("Ready."))
    rec.transcribe(np.zeros(worker.RATE, dtype=np.float32))
    voices = {}
    for engine in (kokoro, piper):
        runs = [speech_16k(engine, s) for s in SENTENCES for _ in range(3)]
        voices[engine.name] = {"median_s": statistics.median(r[1] for r in runs),
                               "times_real_time": sum(r[2] for r in runs) / sum(r[1] for r in runs)}
    out["text_to_speech"] = voices

    times, lengths, errors, words = [], [], 0, 0
    for sentence in SENTENCES:
        audio = speech_16k(kokoro, sentence)[0]
        for _ in range(3):
            heard, seconds = timed(lambda: rec.transcribe(audio))
            times.append(seconds)
            lengths.append(len(audio) / worker.RATE)
        e, n = word_errors(sentence, heard)
        errors, words = errors + e, words + n
    out["speech_to_text"] = {"median_s": statistics.median(times), "median_audio_s": statistics.median(lengths),
                             "times_real_time": sum(lengths) / sum(times), "word_errors": errors, "words": words}
    return out


def claude() -> dict:
    from phantom_voice.brain import Brain

    class Timed(Brain):
        model = ""

        def on_event(self, event: dict) -> None:
            if event.get("type") == "system" and event.get("model"):
                Timed.model = event["model"]

    rows = []
    for question in QUESTIONS:
        brain = Timed(computer=False)  # each question on its own, no earlier turns
        seen: dict = {}
        text = []
        start = time.perf_counter()

        def on_text(piece: str) -> None:
            seen.setdefault("first_text", time.perf_counter() - start)
            text.append(piece)
            if re.search(r"[.!?](\s|$)", "".join(text)):
                seen.setdefault("first_sentence", time.perf_counter() - start)

        searched = []
        brain.ask(question, on_text, lambda: searched.append(True))
        rows.append({"question": question, "searched": bool(searched), "total_s": time.perf_counter() - start, **seen})
    return {"model": Timed.model, "answers": rows}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--claude", action="store_true")
    args = ap.parse_args()
    result = {"python": platform.python_version(), "threads": {"stt": worker.STT_THREADS, "tts": worker.TTS_THREADS},
              "local": local()}
    if args.claude:
        result["claude"] = claude()
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
