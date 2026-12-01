#!/usr/bin/env python3
"""Where does the time go between pressing the microphone button and being heard?

    python phantom_voice/bench/start_latency.py

Starts the worker as the app does and times each step, twice: a cold start (the worker is
launched and loads its models) and a warm start (the worker is already running). Speech before
the "listening" moment is lost, so that moment is the number that matters.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

WORKER = Path(__file__).resolve().parents[1] / "worker.py"
PYTHON = Path.home() / ".local/opt/phantom-voice/bin/python"


def main() -> int:
    p = subprocess.Popen([str(PYTHON), str(WORKER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)
    events: list[tuple[float, dict]] = []
    lock = threading.Lock()

    def reader() -> None:
        for line in p.stdout:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            with lock:
                events.append((time.monotonic(), e))

    threading.Thread(target=reader, daemon=True).start()

    def wait(name: str, after: float, timeout: float = 60.0) -> tuple[float, dict] | None:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            with lock:
                for t, e in events:
                    if e.get("event") == name and t >= after:
                        return t, e
            time.sleep(0.01)
        return None

    def send(o: dict) -> None:
        p.stdin.write(json.dumps(o) + "\n")
        p.stdin.flush()

    t0 = time.monotonic()
    ready = wait("ready", t0)
    if not ready:
        print("the worker never became ready")
        return 1
    print(f"cold: process start -> ready (models loaded and warmed up): {ready[0] - t0:5.2f} s   (worker says {ready[1].get('load_ms')} ms)")

    for label in ("first start (headset switches to call mode)", "second start (headset already in call mode)"):
        t = time.monotonic()
        send({"cmd": "start"})
        live = wait("listening", t, 30)
        if not live:
            print(f"{label}: the microphone never went live")
            break
        e = live[1]
        print(f"{label}:")
        print(f"   button press -> microphone live: {live[0] - t:5.2f} s")
        print(f"   inside the worker: pick microphone {e.get('pick_ms')} ms | headset profile switch {e.get('profile_switch_ms', 0)} ms | total setup {e.get('setup_ms')} ms | first audio {e.get('first_audio_ms')} ms")
        time.sleep(1.0)
        send({"cmd": "stop"})
        time.sleep(2.5)  # the headset goes back to music mode
    send({"cmd": "quit"})
    p.wait(timeout=15)
    return 0


if __name__ == "__main__":
    sys.exit(main())
