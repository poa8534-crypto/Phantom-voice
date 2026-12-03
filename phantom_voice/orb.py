"""The orb: Phantom's own orb, in its own window (orb_window.py, run with the system Python that has GTK and WebKit)."""
import json
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import osdep

HERE = Path(__file__).parent
HIDE_AFTER = 2.5  # seconds back at "waiting" before the orb sinks away
PHASE = {"wait": "listening", "listen": "listening", "think": "thinking", "speak": "speaking"}

# How a sentence feels (the same rules as Phantom's voice/mood.ts): the orb's colour follows it.
MOODS = [
    ("sorry", r"\b(sorry|apolog\w*|unfortunately|couldn'?t|could not|failed|didn'?t work|doesn'?t work|can'?t|cannot)\b"),
    ("careful", r"\b(careful|warning|be sure|make sure|danger\w*|risky|destructive|only against|in scope|authori[sz]ed|do not|don'?t)\b"),
    ("upbeat", r"!|\b(great|nice|good news|found it|success\w*|solved|got it|there it is|well done|perfect|excellent|nice work)\b"),
    ("curious", r"\?\s*$"),
]


def mood_of(sentence: str) -> str:
    return next((m for m, rule in MOODS if re.search(rule, sentence, re.I)), "calm")


class NoOrb:
    done = False

    def show(self, state, caption=""): pass
    def take_esc(self): return False
    def pulse(self, level): pass
    def sources(self, urls): pass
    def mood(self, sentence): pass
    def hide(self): pass
    def quit(self): self.done = True

    def run(self, tick):
        while not self.done:
            tick()
            time.sleep(0.03)


class Orb(NoOrb):
    def __init__(self) -> None:
        self.esc = False  # Esc was pressed while the orb was showing
        self.proc = self._start()
        self.msg = {"state": "listening", "visible": False, "mood": "calm"}
        self.wait_since: float | None = None
        self.last_level = 0.0
        self.last_sent = 0.0
        self.dead = False
        self.restarted: list[float] = []

    def _start(self):
        # Linux: the system's Python, which has GTK. Windows: our own, which has Qt.
        host = [sys.executable, str(HERE / "orb_window_win.py")] if osdep.WINDOWS else ["/usr/bin/python3", str(HERE / "orb_window.py")]
        proc = subprocess.Popen(host, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1, **osdep.quiet())

        def read() -> None:
            for line in proc.stdout:
                try:
                    if json.loads(line).get("event") == "esc":
                        self.esc = True
                except ValueError:
                    pass

        threading.Thread(target=read, daemon=True).start()
        return proc

    def take_esc(self) -> bool:
        """True once per press of Esc."""
        pressed, self.esc = self.esc, False
        return pressed

    def _send(self, obj) -> None:
        try:
            self.proc.stdin.write(json.dumps(obj) + "\n")
            self.proc.stdin.flush()
        except (BrokenPipeError, ValueError, OSError):
            self.dead = True  # the window is gone; the assistant carries on without it

    def _push(self) -> None:
        self._send(self.msg)

    def show(self, state, caption="") -> None:
        self.wait_since = time.monotonic() if state == "wait" else None
        if state == "wait":
            return  # stays up a moment, then sinks away (see run)
        if state == "listen" and not caption:
            caption = ""
        self.msg = {**self.msg, "state": PHASE[state], "visible": True, "caption": caption[:140]}
        if state in ("listen", "think"):
            self.msg["mood"] = "calm" if state == "listen" else self.msg.get("mood", "calm")
        if state == "think":
            self.msg["sources"] = []
        self._push()

    def hide(self) -> None:
        """At once, no lingering: for "go away" and Esc (the 2.5 s of staying up is only for a conversation that ran out)."""
        self.wait_since = None
        self.msg = {**self.msg, "visible": False, "caption": "", "sources": []}
        self._push()

    def mood(self, mood: str) -> None:
        """The colour for a mood name ("upbeat"); anything else is taken as a sentence and judged by the word rules."""
        self.msg = {**self.msg, "mood": mood if mood in {m for m, _ in MOODS} | {"calm"} else mood_of(mood)}
        self._push()

    def sources(self, urls) -> None:
        self.msg = {**self.msg, "sources": list(urls)[:3]}
        self._push()

    def pulse(self, level) -> None:
        self.last_level = max(self.last_level * 0.5, min(1.0, level))

    def quit(self) -> None:
        self.done = True
        try:
            self.proc.stdin.close()
        except OSError:
            pass

    def _revive(self) -> None:
        """The window died (the display was not ready at login, WebKit crashed): start it again, a few times at most."""
        now = time.monotonic()
        self.restarted = [t for t in self.restarted if now - t < 600]
        if len(self.restarted) >= 3:
            return
        self.restarted.append(now)
        print(time.strftime("%H:%M:%S"), "the orb window stopped; starting it again", flush=True)
        self.proc = self._start()
        self.dead = False
        self._push()

    def run(self, tick) -> None:
        next_revive = 0.0
        while not self.done:
            tick()
            if self.dead or self.proc.poll() is not None:
                self.dead = True
                if time.monotonic() >= next_revive:
                    next_revive = time.monotonic() + 15
                    self._revive()
                time.sleep(0.02)
                continue
            now = time.monotonic()
            if self.msg.get("visible") and now - self.last_sent > 0.04:  # about 25 times a second, and only while it is on screen
                self.last_sent = now
                self._send({"level": round(self.last_level, 3)})
                self.last_level *= 0.8
            if self.wait_since and now - self.wait_since > HIDE_AFTER:
                self.wait_since = None
                self.msg = {**self.msg, "visible": False, "caption": "", "sources": []}
                self._push()
            time.sleep(0.02)
        self.quit()
