#!/usr/bin/env python3
"""README pictures of the real orb in each state, taken from inside the orb window (so nothing else on screen is captured).
DISPLAY=:0 python tests/shots.py"""
import subprocess, sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from phantom_voice.orb import Orb

STEPS = [("listen", "", "listening", None), ("think", "What is the latest Rust version?", "thinking", None),
         ("speak", "Rust 1.100 came out in November. Should I proceed?", "speaking", ["blog.rust-lang.org/2026/11/12/Rust-1.100.0"])]
o = Orb(); t0 = time.monotonic(); done = set()
def tick():
    t = time.monotonic() - t0 - 4
    step = int(t // 6) if t >= 0 else -1
    if step < 0: return
    if step >= len(STEPS): o.quit(); return
    state, cap, name, src = STEPS[step]
    if step not in done and (t % 6) < 0.1:
        o.show(state, cap)
        if src: o.sources(src)
    o.pulse(0 if state == "think" else 0.5)
    if (t % 6) > 4.5 and name not in done:
        done.add(name); o._send({"snapshot": str(ROOT / "docs" / f"raw-{name}.png")})
        done.add(step)
o.run(tick)
time.sleep(1)
tiles = []
for _, _, name, _ in STEPS:
    out = ROOT / "docs" / f"orb-{name}.png"
    subprocess.run(["magick", "-size", "340x430", "xc:#0b0b16", str(ROOT / "docs" / f"raw-{name}.png"), "-gravity", "South", "-composite", str(out)], check=True)
    (ROOT / "docs" / f"raw-{name}.png").unlink()
    tiles.append(str(out))
subprocess.run(["magick", *tiles, "+append", str(ROOT / "docs" / "orbs.png")], check=True)
for t in tiles: Path(t).unlink()
