#!/usr/bin/env python3
"""A stand-in for the microphone, for tests: plays a WAV file as raw 16 kHz mono audio, in real time,
then silence until it is stopped. The worker uses it when PHANTOM_VOICE_TEST_AUDIO names a file."""

import sys
import time
import wave

import numpy as np

CHUNK = 512  # 32 ms
with wave.open(sys.argv[1], "rb") as w:
    audio = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
out = sys.stdout.buffer
start = time.monotonic()
i = 0
while True:
    chunk = audio[i : i + CHUNK]
    if len(chunk) < CHUNK:
        chunk = np.concatenate([chunk, np.zeros(CHUNK - len(chunk), dtype=np.int16)])
    i += CHUNK
    try:
        out.write(chunk.tobytes())
        out.flush()
    except (BrokenPipeError, ValueError):
        break
    wait = start + i / 16000 - time.monotonic()
    if wait > 0:
        time.sleep(wait)
