#!/usr/bin/env python3
"""Screenshots of the orb in each state, for the README. Needs a display: DISPLAY=:0 python tests/shots.py"""
import subprocess, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from phantom_voice.orb import Orb

STEPS = [("listen", "Listening...", None), ("think", "What is the latest Rust version?", None),
         ("speak", "Rust 1.100 came out in November. Should I proceed?", ["https://blog.rust-lang.org/2026/11/12/Rust-1.100.0/"])]
o, n = Orb(), [0]
o.show("listen")
def shot(name):
    r = o.root; r.update_idletasks()
    geo = f"{r.winfo_width()}x{r.winfo_height()}+{r.winfo_rootx()}+{r.winfo_rooty()}"
    subprocess.run(["import", "-window", "root", "-crop", geo, "+repage", str(ROOT / "docs" / f"orb-{name}.png")], check=True)
def tick():
    n[0] += 1
    i, f = divmod(n[0], 30)
    if i >= len(STEPS): o.quit(); return
    state, cap, src = STEPS[i]
    if f == 1: o.show(state, cap); o.sources(src or [])
    if f in range(1, 29): o.pulse(0.35 if state != "think" else 0)
    if f == 25: shot(state)
o.run(tick)
