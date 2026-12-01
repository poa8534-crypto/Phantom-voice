#!/usr/bin/env python3
"""Play the listening sounds, one after another, through the headset.

    python phantom_voice/bench/play_chimes.py          # all five, each announced by number
    python phantom_voice/bench/play_chimes.py 3        # only number 3
    python phantom_voice/bench/play_chimes.py 2 4 2    # any order, repeats allowed
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import chimes  # noqa: E402
import worker  # noqa: E402

NAMES = list(chimes.STYLES)


def play(samples: np.ndarray, rate: int, sink: str | None) -> None:
    p = subprocess.Popen(["pw-play", "--raw", *(["--target", sink] if sink else []), "--rate", str(rate), "--channels", "1", "--format", "s16", "-"], stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
    p.stdin.write((np.clip(samples, -1, 1) * 32767).astype(np.int16).tobytes())
    p.stdin.close()
    p.wait(timeout=30)


def main() -> None:
    picks = [int(a) for a in sys.argv[1:] if a.isdigit()] or list(range(1, len(NAMES) + 1))
    sink = worker.pick_sink("B0:38:E2:68:87:2A")
    engine = worker.load_engine() if len(sys.argv) == 1 else None
    print("playing through:", sink or "the default speaker", flush=True)
    for n in picks:
        key = NAMES[n - 1]
        label = chimes.STYLES[key][0]
        print(f"  {n}  {label}", flush=True)
        if engine is not None:
            spoken = np.concatenate(list(engine.synth(f"Number {n}."))).astype(np.float32)
            play(spoken, engine.rate, sink)
            time.sleep(0.35)
        play(chimes.render(key), chimes.RATE, sink)
        time.sleep(1.1)


if __name__ == "__main__":
    main()
