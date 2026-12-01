#!/usr/bin/env python3
"""Does the echo canceller start and stop cleanly, and leave the audio setup as it found it?

    python phantom_voice/bench/echo_test.py

It checks the devices (two appear, then both disappear), that your default speaker and microphone never change,
that the worker's own speech is routed through the canceller while it runs, and that stopping leaves nothing
behind. It does NOT measure how much echo is removed: that needs a real speaker and microphone in a room.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import worker  # noqa: E402


def defaults() -> str:
    out = subprocess.run(["wpctl", "status"], capture_output=True, text=True, timeout=5).stdout
    return "\n".join(l.strip() for l in out.splitlines() if "*" in l)


def names() -> set[str]:
    return {str(((n.get("info") or {}).get("props") or {}).get("node.name", "")) for n in worker._dump()}


def main() -> int:
    ok = True

    def check(label: str, good: bool) -> None:
        nonlocal ok
        ok = ok and good
        print(f"{'ok  ' if good else 'FAIL'} {label}")

    if not worker.EchoCanceller.available():
        print("skipped: PipeWire's WebRTC echo canceller is not installed")
        return 0
    before = defaults()
    ec = worker.ECHO
    check("it starts", ec.start(mic=worker.pick_source()[0] if worker.pick_source() else ""))
    check("both devices exist", {worker.EchoCanceller.SOURCE, worker.EchoCanceller.SINK} <= names())
    check("the default speaker and microphone did not change", defaults() == before)
    check("speech is routed through the canceller while it runs", worker.pick_sink(None) == worker.EchoCanceller.SINK)
    check("a second start does nothing harmful", ec.start(mic=""))
    ec.stop()
    check("stopping removes both devices", not ({worker.EchoCanceller.SOURCE, worker.EchoCanceller.SINK} & names()))
    check("speech goes back to the normal speaker", worker.pick_sink(None) is None)
    check("the default speaker and microphone are as they were", defaults() == before)
    print("RESULT:", "the echo canceller starts and stops cleanly (how much echo it removes is not measured here)" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
