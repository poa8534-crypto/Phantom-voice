"""Phantom Voice: say "Hey Jarvis", ask anything, hear the answer. Everything is local except the text of what you
asked, which goes to Claude (with web search) and nothing else."""
import argparse
import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

from .brain import Brain
from .text import Sentences, sources

HERE = Path(__file__).parent
MIN_SILENCE = 0.9      # seconds of quiet that end your turn
IDLE_AFTER = 9.0       # seconds with nobody speaking before it goes back to waiting for the wake phrase
COLORS = {"wait": "#2a2748", "listen": "#4aa8ff", "think": "#ffb454", "speak": "#9d8cff"}


class Worker:
    def __init__(self, events: "queue.Queue[dict]") -> None:
        env = os.environ.copy()
        self.proc = subprocess.Popen([sys.executable, str(HERE / "worker.py")], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, text=True, bufsize=1, env=env)
        threading.Thread(target=self._read, args=(events,), daemon=True).start()

    def _read(self, events) -> None:
        for line in self.proc.stdout:
            try:
                events.put(json.loads(line))
            except ValueError:
                pass
        events.put({"event": "worker_exit"})

    def send(self, **cmd) -> None:
        try:
            self.proc.stdin.write(json.dumps(cmd) + "\n")
            self.proc.stdin.flush()
        except (BrokenPipeError, ValueError):
            pass


class Assistant:
    def __init__(self, orb, brain: Brain, barge_in: bool) -> None:
        self.events: "queue.Queue[dict]" = queue.Queue()
        self.worker = Worker(self.events)
        self.orb, self.brain, self.barge_in = orb, brain, barge_in
        self.state = "wait"
        self.reply_id = 0
        self.heard_speech = False
        self.finish_at: float | None = None
        self.idle_at: float | None = None
        self.reply_done = True
        self.spoke_last: int | None = None
        self.ack_at: float | None = None
        self.ack_id = 0

    # -- helpers --
    def set(self, state: str, caption: str = "") -> None:
        self.state = state
        self.orb.show(state, caption)

    def log(self, *a) -> None:
        print(time.strftime("%H:%M:%S"), *a, flush=True)

    def to_wake(self) -> None:
        self.worker.send(cmd="rearm")
        self.finish_at = self.idle_at = None
        self.set("wait")

    # -- the conversation --
    def ask(self, question: str) -> None:
        self.brain.cancel()
        self.worker.send(cmd="stop_speaking")
        self.reply_id += 1
        rid = self.reply_id
        self.reply_done = False
        self.set("think", question)
        self.log("you:", question)
        self.ack_at = time.monotonic() + 1.2  # a person would say something rather than leave silence
        self.ack_id = rid

        def run() -> None:
            splitter, speed = Sentences(), 1.0
            def say(pieces):
                for s in pieces:
                    if rid == self.reply_id:
                        self.events.put({"event": "_say", "id": rid, "text": s})
            try:
                reply = self.brain.ask(question, lambda piece: say(splitter.feed(piece)))
                say(splitter.flush())
                self.events.put({"event": "_reply_done", "id": rid, "sources": sources(reply), "reply": reply})
            except Exception as e:  # noqa: BLE001
                self.events.put({"event": "_reply_failed", "id": rid, "message": str(e)})

        threading.Thread(target=run, daemon=True).start()

    def handle(self, ev: dict) -> None:
        kind = ev.get("event")
        if kind == "wake":
            self.log("wake")
            self.heard_speech, self.finish_at = False, None
            self.idle_at = time.monotonic() + IDLE_AFTER
            self.set("listen")
        elif kind == "vad":
            if ev.get("speaking"):
                self.heard_speech, self.finish_at, self.idle_at = True, None, None
                if self.state in ("wait",):
                    return
                if self.state == "listen":
                    self.orb.pulse(0.6)
            elif self.heard_speech and self.state in ("listen", "think", "speak"):
                self.finish_at = time.monotonic() + MIN_SILENCE
        elif kind == "level":
            self.orb.pulse(float(ev.get("level", 0)))
        elif kind == "speech_level":
            self.orb.pulse(float(ev.get("level", 0)))
        elif kind == "transcript":
            text = (ev.get("text") or "").strip()
            self.heard_speech = False
            if len(text) < 2:
                self.worker.send(cmd="discard")
                if self.state == "listen":
                    self.idle_at = time.monotonic() + IDLE_AFTER
                return
            self.ask(text)
        elif kind == "interrupted":
            self.log("interrupted")
            self.brain.cancel()
            self.reply_id += 1  # whatever it was still writing is dropped
            self.set("listen")
        elif kind == "speech_start":
            if ev.get("id") == self.reply_id:
                self.set("speak")
        elif kind == "speech_end":
            if ev.get("id") == self.reply_id and self.reply_done and not ev.get("interrupted"):
                self.after_reply()
        elif kind == "_say":
            if ev["id"] == self.reply_id:
                self.ack_at = None
                self.log("saying:", ev["text"])
                self.orb.mood(ev["text"])
                self.worker.send(cmd="speak", id=ev["id"], text=ev["text"], speed=1.0)
        elif kind == "_reply_done":
            if ev["id"] == self.reply_id:
                self.reply_done = True
                self.worker.send(cmd="speak_end", id=ev["id"])
                for s in ev["sources"]:
                    self.log("source:", s)
                self.orb.sources(ev["sources"])
                if not ev["reply"].strip():
                    self.after_reply()
        elif kind == "_reply_failed":
            if ev["id"] == self.reply_id:
                self.log("error:", ev["message"])
                self.reply_done = True
                self.worker.send(cmd="speak", id=ev["id"], text="Sorry, I could not get an answer.", speed=1.0)
                self.worker.send(cmd="speak_end", id=ev["id"])
        elif kind == "ready":
            self.log("ready; say the wake phrase:", ev.get("wake"))
            if self.barge_in:
                self.worker.send(cmd="barge_in", on=True, force=True)
            self.to_wake()
        elif kind == "error":
            self.log("worker:", ev.get("message"))
        elif kind == "mic_lost":
            self.log("the microphone was lost")
        elif kind == "worker_exit":
            self.log("the voice worker stopped")
            self.orb.quit()

    def after_reply(self) -> None:
        self.worker.send(cmd="discard")
        self.heard_speech, self.finish_at = False, None
        self.idle_at = time.monotonic() + IDLE_AFTER
        self.set("listen")

    def tick(self) -> None:
        now = time.monotonic()
        while True:
            try:
                self.handle(self.events.get_nowait())
            except queue.Empty:
                break
        if self.ack_at and now >= self.ack_at:
            self.ack_at = None
            if self.state == "think" and self.ack_id == self.reply_id:
                self.log("saying (while it works): Let me look that up.")
                self.worker.send(cmd="speak", id=self.reply_id, text="Let me look that up.", speed=1.05)
        if self.finish_at and now >= self.finish_at and self.heard_speech:
            self.finish_at = None
            self.worker.send(cmd="finish")
        if self.idle_at and now >= self.idle_at and self.state == "listen":
            self.log("nobody spoke; waiting for the wake phrase again")
            self.to_wake()

    def close(self) -> None:
        self.brain.cancel()
        self.worker.send(cmd="quit")


def main() -> int:
    ap = argparse.ArgumentParser(prog="phantom-voice", description=__doc__)
    ap.add_argument("--no-orb", action="store_true", help="no window, only the terminal")
    ap.add_argument("--barge-in", action="store_true", help="let you interrupt while it speaks (use a headset)")
    ap.add_argument("--selftest", action="store_true", help="check the voice chain without a microphone")
    args = ap.parse_args()
    if args.selftest:
        return subprocess.call([sys.executable, str(HERE / "worker.py"), "--selftest"])
    brain = Brain()
    if not brain.available():
        print("Claude Code (`claude`) is needed for answers: https://claude.com/claude-code", file=sys.stderr)
        return 1
    from .orb import Orb, NoOrb
    orb = NoOrb() if args.no_orb else Orb()
    assistant = Assistant(orb, brain, args.barge_in)
    try:
        orb.run(assistant.tick)
    except KeyboardInterrupt:
        pass
    finally:
        assistant.close()
    return 0
