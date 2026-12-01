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
STUCK_AFTER = float(os.environ.get("PHANTOM_VOICE_STUCK_AFTER", 60))     # seconds thinking or speaking with no sign of progress: give up and go back to waiting
LOG_LIMIT = 1_000_000  # bytes; the log is rotated when it grows past this
ACK_AFTER = 2.5        # seconds of silence after a question before it says it is working on it
ACKS = ["Let me look that up.", "One moment.", "Let me check.", "Give me a second."]
RECHECK_EVERY = 10.0   # seconds between looks for a (better) microphone while waiting for the wake phrase
STATE_DIR = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "phantom-voice"
# Phantom's own voice worker: while it runs, Phantom answers "Hey Jarvis" and this one stays quiet.
PHANTOM_WORKER = "/ctfdeck/voice/worker.py"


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
        self.paused = False
        self.speaking = False        # a sentence of the current reply was sent and has not finished playing
        self.progress_at = time.monotonic()
        self.next_check = 0.0
        self.restarts: list[float] = []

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
        self.ack_at = time.monotonic() + ACK_AFTER  # a person would say something rather than leave a long silence
        self.progress_at = time.monotonic()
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
            self.progress_at = time.monotonic()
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
                self.progress_at = time.monotonic()
                self.set("speak")
        elif kind == "speech_end":
            if ev.get("id") == self.reply_id:
                self.speaking = False
                self.progress_at = time.monotonic()
                if self.reply_done and not ev.get("interrupted"):
                    self.after_reply()
        elif kind == "_say":
            if ev["id"] == self.reply_id:
                self.ack_at = None
                self.speaking = True
                self.progress_at = time.monotonic()
                self.log("saying:", ev["text"])
                self.orb.mood(ev["text"])
                self.worker.send(cmd="speak", id=ev["id"], text=ev["text"], speed=1.0)
        elif kind == "_reply_done":
            if ev["id"] == self.reply_id:
                self.reply_done = True
                self.ack_at = None
                self.worker.send(cmd="speak_end", id=ev["id"])
                for s in ev["sources"]:
                    self.log("source:", s)
                self.orb.sources(ev["sources"])
                if not self.speaking:  # nothing left to play (say, the reply was only code): no speech_end will come
                    self.after_reply()
        elif kind == "_reply_failed":
            if ev["id"] == self.reply_id:
                self.log("error:", ev["message"])
                self.reply_done = True
                self.ack_at = None
                self.speaking = True
                self.worker.send(cmd="speak", id=ev["id"], text="Sorry, I could not get an answer.", speed=1.0)
                self.worker.send(cmd="speak_end", id=ev["id"])
        elif kind == "ready":
            self.log("ready; say the wake phrase:", ev.get("wake"))
            if self.barge_in:
                self.worker.send(cmd="barge_in", on=True, force=True)
            if self.phantom_running():
                self.paused = True
                self.log("Phantom's voice is on: staying quiet until it stops")
                self.set("wait")
            else:
                self.to_wake()
        elif kind == "error":
            self.log("worker:", ev.get("message"))
        elif kind == "mic_lost":
            self.log("the microphone was lost")
        elif kind == "source_changed":
            self.log("switching microphone to", ev.get("name"))
        elif kind == "worker_exit":
            # Started with the computer, so nobody is watching: start it again, but not in a tight loop.
            now = time.monotonic()
            self.restarts = [t for t in self.restarts if now - t < 600] + [now]
            if len(self.restarts) > 5:
                self.log("the voice worker keeps stopping; giving up (see the log above)")
                self.orb.quit()
                return
            self.log("the voice worker stopped; starting it again")
            self.brain.cancel()
            self.reply_id += 1
            self.set("wait")
            time.sleep(2)
            self.worker = Worker(self.events)

    def after_reply(self) -> None:
        self.worker.send(cmd="discard")
        self.heard_speech, self.finish_at = False, None
        self.idle_at = time.monotonic() + IDLE_AFTER
        self.set("listen")

    @staticmethod
    def phantom_running() -> bool:
        """A Python process running Phantom's voice worker (not, say, an editor with the file open)."""
        for proc in Path("/proc").iterdir():
            if not proc.name.isdigit():
                continue
            try:
                argv = (proc / "cmdline").read_bytes().split(b"\0")
            except OSError:
                continue
            if len(argv) > 1 and "python" in Path(argv[0].decode(errors="replace")).name \
                    and argv[1].decode(errors="replace").endswith(PHANTOM_WORKER):
                return True
        return False

    def tick(self) -> None:
        now = time.monotonic()
        if now >= self.next_check and self.state == "wait":
            self.next_check = now + RECHECK_EVERY / 3
            busy = self.phantom_running()
            if busy and not self.paused:
                self.paused = True
                self.log("Phantom's voice is on: staying quiet until it stops")
                self.worker.send(cmd="disarm")
            elif not busy and self.paused:
                self.paused = False
                self.log("Phantom's voice is off: listening for the wake phrase again")
                self.to_wake()
            elif not busy and now >= getattr(self, "next_recheck", 0.0):
                self.next_recheck = now + RECHECK_EVERY
                self.worker.send(cmd="recheck")
        while True:
            try:
                self.handle(self.events.get_nowait())
            except queue.Empty:
                break
        if self.ack_at and now >= self.ack_at:
            self.ack_at = None
            if self.state == "think" and self.ack_id == self.reply_id:
                self.acks = getattr(self, "acks", 0) + 1
                ack = ACKS[self.acks % len(ACKS)]
                self.log("saying (while it works):", ack)
                self.speaking = True
                self.worker.send(cmd="speak", id=self.reply_id, text=ack, speed=1.05)
        if self.state in ("think", "speak") and now - self.progress_at > STUCK_AFTER:
            # A hung answer or a reply that never played: never stay in a conversation, listening, unattended.
            self.log(f"no progress for {STUCK_AFTER:.0f} s; back to waiting for the wake phrase")
            self.brain.cancel()
            self.reply_id += 1
            self.worker.send(cmd="stop_speaking")
            self.to_wake()
        if now >= getattr(self, "next_rotate", 0.0):
            self.next_rotate = now + 60
            rotate_log()
        if self.finish_at and now >= self.finish_at and self.heard_speech:
            self.finish_at = None
            self.worker.send(cmd="finish")
        if self.idle_at and now >= self.idle_at and self.state == "listen":
            self.log("nobody spoke; waiting for the wake phrase again")
            self.to_wake()

    def close(self) -> None:
        self.brain.cancel()
        self.worker.send(cmd="quit")


def single_instance() -> bool:
    """Only one copy listens: started with the computer and again from the menu must not answer twice."""
    import fcntl
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    global _LOCK
    _LOCK = open(STATE_DIR / "lock", "w")
    try:
        fcntl.flock(_LOCK, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


LOG = STATE_DIR / "phantom-voice.log"
_logging = False


def log_to_file_if_unattended() -> None:
    """Started with the computer there is no terminal: keep a log (the last two megabytes), readable only by you,
    since it holds what you asked."""
    global _logging
    _logging = True
    os.umask(0o077)
    STATE_DIR.chmod(0o700)
    rotate_log(force_open=True)


def rotate_log(force_open: bool = False) -> None:
    if not _logging:
        return
    big = LOG.exists() and LOG.stat().st_size > LOG_LIMIT
    if not (big or force_open):
        return
    if big:
        LOG.replace(LOG.with_suffix(".log.1"))
    f = open(LOG, "a", buffering=1)
    LOG.chmod(0o600)
    os.dup2(f.fileno(), 1)  # the worker and the orb write here too: they share this file
    os.dup2(f.fileno(), 2)
    sys.stdout = sys.stderr = f


def main() -> int:
    ap = argparse.ArgumentParser(prog="phantom-voice", description=__doc__)
    ap.add_argument("--no-orb", action="store_true", help="no window, only the terminal")
    ap.add_argument("--barge-in", action="store_true", help="let you interrupt while it speaks (use a headset)")
    ap.add_argument("--log", action="store_true", help="write to ~/.local/state/phantom-voice/phantom-voice.log (used when started with the computer)")
    ap.add_argument("--selftest", action="store_true", help="check the voice chain without a microphone")
    args = ap.parse_args()
    if args.selftest:
        return subprocess.call([sys.executable, str(HERE / "worker.py"), "--selftest"])
    if not single_instance():
        print("Phantom Voice is already running.", file=sys.stderr)
        return 0
    if args.log:
        log_to_file_if_unattended()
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
