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

import re

from . import osdep, tasks
from .screen import Action as ScreenAction, Screen, forget as forget_picture
from . import commands
from .brain import Brain
from .desktop import MAX_ACTIONS, Desktop, check as check_action
from .orb import mood_of
from .text import Sentences, action_lines, clamp_speed, finish_head_speed, head_actions, head_speed, sources

HERE = Path(__file__).parent
MIN_SILENCE = 0.9      # seconds of quiet that end your turn
IDLE_AFTER = 9.0       # seconds with nobody speaking before it goes back to waiting for the wake phrase
STUCK_AFTER = float(os.environ.get("PHANTOM_VOICE_STUCK_AFTER", 60))     # seconds thinking or speaking with no sign of progress: give up and go back to waiting
LOG_LIMIT = 1_000_000  # bytes; the log is rotated when it grows past this
ACKS = ["Let me look that up.", "One sec, checking.", "Let me check.", "Looking it up."]  # only while it really searches
# How a sentence feels changes how it is said: a little quicker and higher when bright, slower and lower when sorry.
# The mood comes from the model's tag on each sentence ("[upbeat] ..."); the word rules in orb.py are only the
# fallback for a reply without tags. The worker also gives each mood its own melody (see prosody.py).
# Wide on purpose: the moods must be plainly different by ear. The pitch is applied inside the voice model
# (worker.py), so a big shift keeps her timbre and formants. Tune by ear with bench/expressive_bench.py.
MOOD_SPEED = {"calm": 1.0, "upbeat": 1.10, "careful": 0.92, "sorry": 0.87, "curious": 1.0}
MOOD_PITCH = {"calm": 1.0, "upbeat": 1.20, "careful": 0.90, "sorry": 0.82, "curious": 1.08}
# The classic voice (the one before the mood tags): its own mood values, the mood guessed from the words, her own
# style and the melody added afterwards (worker.py). Kept so the two can be compared; "use the old voice".
CLASSIC_MOOD_SPEED = {"calm": 1.0, "upbeat": 1.06, "careful": 0.95, "sorry": 0.93, "curious": 1.0}
CLASSIC_MOOD_PITCH = {"calm": 1.0, "upbeat": 1.04, "careful": 0.98, "sorry": 0.97, "curious": 1.02}
VOICES = ("expressive", "classic")
SPEED_MIN, SPEED_MAX, SPEED_STEP = 0.7, 1.6, 0.15
# seconds between looks for a (better) microphone while waiting for the wake phrase. Through PortAudio a look starts a
# Python process, so it is done far less often.
RECHECK_EVERY = 60.0 if osdep.PORTAUDIO else 10.0
STATE_DIR = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "phantom-voice"
# Phantom's own voice worker: while it runs, Phantom answers "Hey Jarvis" and this one stays quiet.
PHANTOM_WORKER = "/ctfdeck/voice/worker.py"


# A pace change only when the WHOLE utterance is a command to the assistant, or a complaint about its pace.
# Questions and sentences that merely mention speed ("how can I read faster?") go to the model.
# The cases both apps must agree on are in tests/speed_cases.json (Phantom keeps a copy).
_VERB = r"(?:talk|speak|go|read|say it)"
_FAST = r"(?:faster|quicker|more quickly)"
_SLOW = r"(?:slower|more slowly|slowly)"
_COMMANDS = [
    (re.compile(rf"(?:{_VERB} )?{_FAST}|speed (?:it )?up|hurry(?: up)?|pick up the pace"), "faster"),
    (re.compile(rf"(?:{_VERB} )?{_SLOW}|slow (?:it )?down"), "slower"),
    (re.compile(r"(?:(?:go )?back to )?(?:your )?(?:normal|regular|usual|default) (?:speed|pace)|(?:talk|speak) normally"), "normal"),
]
# "You talk too fast", "don't talk so fast", "why are you talking so fast": the opposite of what is said.
_COMPLAINT = re.compile(r"(?:you|you're|you are|why are you|don't|do not|stop) (?:talk|speak|read)(?:ing|s)? "
                        r"(?:too|so) (fast|quick|quickly|slow|slowly)")
_LEAD = re.compile(r"^(?:okay|ok|alright|hey|so|um|uh|phantom|jarvis|please|can you|could you|would you|will you) ")
_TAIL = re.compile(r" (?:please|now|for me|thanks|thank you)$")
_SOFT = re.compile(r"\b(?:a little bit|a little|a bit|slightly|much|way|a lot|really|more|just|even)\b(?! (?:quickly|slowly))")


def sentence_mood(tagged: str | None, text: str) -> str:
    """The mood a sentence is said in: the model's tag when it gave one (only known moods count), else the word
    rules. Never anything outside MOOD_SPEED, whatever a tag said."""
    return tagged if tagged in MOOD_SPEED else mood_of(text)


def _command_words(text: str) -> str | None:
    """The utterance in plain lowercase words without polite openings and endings, or None when too long."""
    t = re.sub(r"[^a-z' ]+", " ", text.lower().replace("\u2019", "'"))
    t = re.sub(r"\s+", " ", t).strip()
    if not t or len(t) > 60:
        return None
    for _ in range(3):
        t = _TAIL.sub("", _LEAD.sub("", t))
    return t


def pace_intent(text: str) -> str | None:
    """'faster', 'slower' or 'normal' when the utterance is a pace command, else None."""
    t = _command_words(text)
    if t is None:
        return None
    if (m := _COMPLAINT.fullmatch(t)):
        return "slower" if m.group(1).startswith(("fast", "quick")) else "faster"
    t = re.sub(r"\s+", " ", _SOFT.sub(" ", t)).strip()
    for pattern, intent in _COMMANDS:
        if pattern.fullmatch(t):
            return intent
    return None


# A voice change, the same way: only when the WHOLE utterance asks for it ("use the old voice", "new voice").
# A question about a voice ("is the old voice better?") goes to the model. Cases: tests/voice_cases.json.
_OLD = r"(?:old|older|original|classic|previous|first|earlier)"
_NEW = r"(?:new|newer|expressive|lively|livelier)"
_TO = (r"(?:(?:i want|i'd like|let's|lets|let me hear|give me|bring back|try|use|switch|change|go|swap|put on|turn on)"
       r"(?: back)?(?: to)? |back to )?(?:the |your |my |that )?")
_AGAIN = r"(?: again| back| instead| on| for now)?"
_VOICE_COMMANDS = [
    (re.compile(rf"{_TO}{_OLD} voice{_AGAIN}"), "classic"),
    (re.compile(rf"{_TO}{_NEW} voice{_AGAIN}"), "expressive"),
    (re.compile(r"(?:switch|swap|change) (?:your )?voices?|(?:use |try |switch to |go to )?(?:the |your )?other voice"), "toggle"),
]


def voice_intent(text: str) -> str | None:
    """'classic', 'expressive' or 'toggle' when the utterance is a voice-change command, else None."""
    t = _command_words(text)
    if t is None:
        return None
    for pattern, intent in _VOICE_COMMANDS:
        if pattern.fullmatch(t):
            return intent
    return None


def mood_tone(voice: str, mood: str) -> tuple[float, float]:
    """(pace factor, pitch) for a mood in that voice."""
    if voice == "classic":
        return CLASSIC_MOOD_SPEED[mood], CLASSIC_MOOD_PITCH[mood]
    return MOOD_SPEED[mood], MOOD_PITCH[mood]


def speed_command(text: str, current: float) -> float | None:
    """A spoken request to change the pace ("talk faster", "slow down", "normal speed"): the new pace, else None.
    Handled here at once; anything less plain goes to the model, which can answer with a SPEED line."""
    intent = pace_intent(text)
    if intent is None:
        return None
    if intent == "normal":
        return 1.0
    a_bit = re.search(r"\b(a (little )?bit|slightly|a little)\b", text, re.I)
    much = re.search(r"\b(much|way|a lot|really)\b", text, re.I)
    step = SPEED_STEP * (0.5 if a_bit else 2 if much else 1)
    new = current + step if intent == "faster" else current - step
    return round(max(SPEED_MIN, min(SPEED_MAX, new)), 2)


def load_settings() -> dict:
    """Saved settings, checked: started with the computer, a bad file must never stop it starting."""
    try:
        data = json.loads((STATE_DIR / "settings.json").read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    speed = data.get("speed")
    if isinstance(speed, bool) or not isinstance(speed, (int, float)) or speed != speed:
        data.pop("speed", None)
    else:
        data["speed"] = round(clamp_speed(float(speed)), 2)
    if data.get("voice") not in VOICES:
        data.pop("voice", None)
    return data


def save_settings(settings: dict) -> None:
    """Written whole or not at all (a temporary file, then renamed); a failed save is logged, never fatal."""
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = STATE_DIR / "settings.json.tmp"
        tmp.write_text(json.dumps(settings))
        os.replace(tmp, STATE_DIR / "settings.json")
    except OSError as e:
        print(time.strftime("%H:%M:%S"), "could not save settings:", e, flush=True)


class Worker:
    def __init__(self, events: "queue.Queue[dict]") -> None:
        env = os.environ.copy()
        self.proc = subprocess.Popen([sys.executable, str(HERE / "worker.py")], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                                     bufsize=1, env=env, **osdep.quiet())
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
    memory = None  # commands.Memory, set in __init__
    force_look: str | None = None  # the model asked to see the screen
    force_computer = False  # the model asked to operate the screen (click, type, scroll ...)
    last_question = ""
    after: str | None = None
    after_at = 0.0
    looking = None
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
        self.paused = False
        settings = load_settings()
        self.speed = float(settings.get("speed", 1.0))
        self.brain.speed = self.speed
        self.voice = self.brain.voice = settings.get("voice", "expressive")
        self.said_in_reply = False  # this reply already said something, so no "let me check" now
        self.speaking = False        # a sentence of the current reply was sent and has not finished playing
        self.progress_at = time.monotonic()
        self.next_check = 0.0
        self.restarts: list[float] = []
        if osdep.WINDOWS:
            from .desktop_win import WindowsDesktop
            self.desktop = WindowsDesktop(log=self.log)
        else:
            self.desktop = Desktop(log=self.log)  # open apps, volume, ... (desktop.py)
        self.memory = self.brain.memory = commands.Memory()  # notes kept between sessions (commands.py)
        self.after: str | None = None  # "dismiss" / "quit": done when the goodbye has been said
        self.after_at = 0.0
        self.force_look: str | None = None  # the model asked to see the screen ("ACTION: look chrome")
        self.last_question = ""
        self.screen = Screen()  # which windows are open, and a yellow frame round the one you mean (screen.py)
        self.acted: tuple[int | None, int] = (None, 0)  # (reply, how many ACTION lines it started with)

    # -- helpers --
    def set(self, state: str, caption: str = "") -> None:
        self.state = state
        self.orb.show(state, caption)

    def log(self, *a) -> None:
        print(time.strftime("%H:%M:%S"), *a, flush=True)

    def dismiss(self) -> None:
        """Esc: stop whatever she is saying or doing and go back to waiting for the wake phrase."""
        self.log("closed with Esc")
        self.after = None
        self.brain.cancel()
        self.reply_id += 1
        self.worker.send(cmd="stop_speaking")
        self.to_wake(instant=True)

    def to_wake(self, instant: bool = False) -> None:
        self.worker.send(cmd="rearm")
        self.finish_at = self.idle_at = None
        self.set("wait")
        if instant:
            self.orb.hide()  # sent to the window now: it fades in a third of a second, not 2.5 s later

    # -- the conversation --
    def set_speed(self, speed: float) -> None:
        self.speed = self.brain.speed = speed
        save_settings({**load_settings(), "speed": speed})
        self.log(f"speed: {speed:.2f}")

    def set_voice(self, voice: str) -> None:
        self.voice = self.brain.voice = voice
        save_settings({**load_settings(), "voice": voice})
        self.log("voice:", voice)

    def speak(self, rid: int, text: str, mood: str | None, speed: float | None = None, pitch: float | None = None) -> None:
        """One sentence in the current voice; speed and pitch from the mood unless given."""
        if mood is not None:
            pace, tone = mood_tone(self.voice, mood)
            speed = round(self.speed * pace, 3) if speed is None else speed
            pitch = tone if pitch is None else pitch
        self.worker.send(cmd="speak", id=rid, text=text, speed=self.speed if speed is None else speed,
                         pitch=1.0 if pitch is None else pitch, style=self.voice,
                         **({"mood": mood} if mood is not None and self.voice != "classic" else {}))

    def answer_at_once(self, question: str, change, mood: str = "upbeat") -> None:
        """A command the app handles itself (pace, voice): what was going on stops, `change()` is applied and
        returns the line to say, which is spoken and closed at once (speak_end), so the player is not held open and
        listening resumes as soon as it finishes; in "think" the watchdog covers it if the speech never starts."""
        self.brain.cancel()
        self.worker.send(cmd="stop_speaking")
        self.reply_id += 1
        self.log("you:", question)
        self.speaking = False
        line = change()
        if isinstance(line, tuple):  # (line, mood): how this one is said
            line, mood = line
        self.reply_done, self.speaking, self.said_in_reply = True, True, True
        self.set("think", question)
        self.progress_at = time.monotonic()
        self.log("saying:", line)
        if self.voice == "classic":
            self.speak(self.reply_id, line, None, self.speed, 1.02)  # as the classic voice always said it
        else:
            self.speak(self.reply_id, line, mood, self.speed)
        self.worker.send(cmd="speak_end", id=self.reply_id)

    def run_task(self, question: str, intent: str) -> None:
        """Start a fixed, owner-defined background task (tasks.py): say a short line, run it off the turn, and speak
        the result at the end. The task's own output and a 20 s heartbeat keep the watchdog from giving up while it
        works. This never runs an arbitrary command: the words only chose which known task."""
        self.brain.cancel()
        self.worker.send(cmd="stop_speaking")
        self.reply_id += 1
        rid = self.reply_id
        self.reply_done = False
        self.speaking = False
        self.set("think", question)
        self.log("you:", question)
        self.log("task:", intent)
        self.progress_at = time.monotonic()
        self.said_in_reply = False
        # The start line first: it sets said_in_reply, so the heartbeats below bump the watchdog without re-acking.
        self.events.put({"event": "_say", "id": rid, "text": tasks.START[intent], "mood": "upbeat"})

        def work() -> None:
            done = threading.Event()

            def heartbeat() -> None:
                while not done.wait(20):  # a quiet stretch (a local model thinking) is still progress
                    self.events.put({"event": "_searching", "id": rid})

            threading.Thread(target=heartbeat, daemon=True).start()
            try:
                def on_line(line: str) -> None:
                    if line.strip():
                        self.log("  task:", line)
                    self.events.put({"event": "_searching", "id": rid})
                ok, spoken = tasks.run(intent, on_line=on_line)
            finally:
                done.set()
            if rid != self.reply_id:  # interrupted or a newer turn started: say nothing
                return
            self.events.put({"event": "_say", "id": rid, "text": spoken, "mood": "upbeat" if ok else "sorry"})
            self.events.put({"event": "_reply_done", "id": rid, "sources": [], "reply": spoken})

        threading.Thread(target=work, daemon=True).start()

    def read_report(self, question: str) -> None:
        """Read the latest benchmark report aloud, sentence by sentence, and put it in the assistant's focus so the
        next questions ('which category was weakest?') are answered about it. If none exists yet, offer to make one."""
        report = tasks.latest_report()
        if report is None:
            self.answer_at_once(
                question,
                lambda: ("I don't have a report yet. Say 'generate the report' and I'll have Inkling write one.",
                         "careful"))
            return
        body = tasks.report_for_speech(report.read_text())
        self.brain.set_context("CTF benchmark report", body)  # questions after this are about the report
        self.brain.cancel()
        self.worker.send(cmd="stop_speaking")
        self.reply_id += 1
        rid = self.reply_id
        self.reply_done = False
        self.speaking = False
        self.set("think", question)
        self.log("you:", question)
        self.log("reading report:", str(report))
        self.progress_at = time.monotonic()
        self.said_in_reply = False

        def work() -> None:
            splitter = Sentences()
            pieces = ["Here's the latest benchmark report."]
            pieces += splitter.feed(body + " ")
            pieces += splitter.flush()
            pieces.append("That's the report. Ask me anything about it.")
            for s in pieces:
                if rid != self.reply_id:  # interrupted or a newer turn: stop reading
                    return
                if s.strip():
                    self.events.put({"event": "_say", "id": rid, "text": s, "mood": None})
            if rid == self.reply_id:
                self.events.put({"event": "_reply_done", "id": rid, "sources": [], "reply": body})

        threading.Thread(target=work, daemon=True).start()

    def leave(self, question: str, kind: str) -> None:
        """"Go away" (hide and wait for the wake phrase) or "turn yourself off" (exit): a few words, then it is done."""
        import random
        if kind == "dismiss":
            # At once: no goodbye to wait for. What she was saying or doing stops, the orb goes, and she waits for the wake phrase.
            self.log("you:", question)
            self.log("dismissed by voice")
            self.brain.cancel()
            self.reply_id += 1
            self.worker.send(cmd="stop_speaking")
            self.to_wake(instant=True)
            return
        line = random.choice(commands.BYE_QUIT)
        self.after, self.after_at = kind, time.monotonic() + 8.0  # the timer is only a fallback if speech never ends
        self.answer_at_once(question, lambda: (line, "calm"))

    def remember(self, question: str, cmd: tuple[str, str]) -> None:
        kind, arg = cmd
        say = (self.memory.add(arg) if kind == "remember" else self.memory.forget(arg) if kind == "forget"
               else self.memory.clear() if kind == "forget_all" else self.memory.restore() if kind == "restore"
               else self.memory.recall())
        self.answer_at_once(question, lambda: (say, "upbeat" if kind == "remember" else "calm"))

    def ask(self, question: str) -> None:
        forced = self.force_look is not None or self.force_computer
        if not forced:
            self.last_question = question
        if not forced and (kind := commands.self_command(question)) is not None:
            self.leave(question, kind)
            return
        if not forced and (mem := commands.memory_command(question, bool(self.memory and self.memory.can_restore()))) is not None:
            self.remember(question, mem)
            return
        if self.memory is not None and not forced:
            self.memory.last_forgotten = []  # any other turn closes the "bring that back" window
        new = speed_command(question, self.speed)
        if new is not None:
            # Done here, at once: no need to ask the model to talk faster.
            def change() -> str:
                old = self.speed
                self.set_speed(new)
                if new in (SPEED_MIN, SPEED_MAX) and new != 1.0:
                    return "That's as fast as I go!" if new == SPEED_MAX else "That's as slow as I go."
                return ("Okay, back to my normal pace." if new == 1.0 else
                        "Sure, I'll talk faster. How's this?" if new > old else
                        "Sure, I'll slow down. How's this?")
            self.answer_at_once(question, change)
            return
        if (want := voice_intent(question)) is not None:
            # "Use the old voice": switched at once, and said in the voice just chosen.
            def change() -> str:
                voice = want if want != "toggle" else ("classic" if self.voice == "expressive" else "expressive")
                already = voice == self.voice
                self.set_voice(voice)
                if voice == "classic":
                    return "This is already my old voice." if already else "Okay, this is my old voice."
                return "This is already my new voice!" if already else "Okay, this is my new voice!"
            self.answer_at_once(question, change)
            return
        operate, self.force_computer = self.force_computer, False  # this turn goes to the screen controller (clicks, typing)
        look = None  # (what to look at): the picture itself is taken in the answer thread, not here (it raises windows, waits)
        sact = None if operate else self.screen.parse(question)
        if self.force_look is not None:  # the model asked for a picture: take it, then answer with it
            sact, self.force_look = ScreenAction("look", self.screen.known_or(self.force_look)), None
        if osdep.WINDOWS and (sact is not None or operate):
            self.force_look = None
            self.answer_at_once(question, lambda: ("I can't see or work your screen on Windows yet.", "sorry"))
            return
        if sact is not None and sact.kind == "look":
            # "What's in my terminal?", "what am I looking at?": take a picture, then answer it like any question.
            look, sact = sact.what, None
        if sact is not None:
            # "Can you see my screen?", "can you see my chrome?": she looks at the window list, flashes a yellow frame
            # round the window and asks "this one?"; "yes" / "no" are answered here while she waits.
            def see():
                ok, line = self.screen.do(sact)
                return line, "upbeat" if ok else "sorry"
            self.answer_at_once(question, see)
            return
        self.screen.queue = []  # anything else you say ends "is this the one?"
        if (act := self.desktop.parse(question)) is not None:
            # "Open firefox", "volume up": done here, at once, and said in a few words (honestly when it failed).
            def change():
                ok, line = self.desktop.do(act)
                return line, "upbeat" if ok else "sorry"
            self.answer_at_once(question, change)
            return
        if not osdep.WINDOWS and (intent := tasks.match(question)) is not None:  # the tasks live on the Linux PC
            if intent == "read_report":
                self.read_report(question)  # read the existing report aloud and keep talking about it
            else:
                self.run_task(question, intent)  # "run the benchmark", "generate the report": run off the turn
            return
        self.brain.cancel()
        self.worker.send(cmd="stop_speaking")
        self.reply_id += 1
        rid = self.reply_id
        self.reply_done = False
        self.speaking = False  # an older reply cut off mid-sentence never reports its end for this one
        self.set("think", question)
        self.log("you:", question)
        self.progress_at = time.monotonic()
        self.said_in_reply = False

        def run() -> None:
            splitter, raw = Sentences(), [""]
            pace_decided = [False]  # a SPEED tag counts only at the very start, before any search
            acts_decided = [look is not None or operate]  # ACTION lines too: only at the very start, before any search (none with a picture)
            def act(final: bool = False) -> None:
                decided, found = head_actions(raw[0], final)
                if decided or final:
                    acts_decided[0] = True
                    if found:
                        self.events.put({"event": "_actions", "id": rid, "actions": found})
            def say(pieces):
                for mood, s in pieces:
                    if rid == self.reply_id:
                        self.events.put({"event": "_say", "id": rid, "text": s, "mood": mood})
            def on_text(piece: str) -> None:
                raw[0] += piece
                # A "SPEED: 1.3" tag (the model was asked to change pace in other words): applied before speaking.
                if not pace_decided[0]:
                    pace_decided[0], pace = head_speed(raw[0])
                    if pace is not None:
                        self.events.put({"event": "_speed", "id": rid, "speed": pace})
                if not acts_decided[0]:
                    if self.brain.final_only:  # the reply was not streamed: maybe after a search, so no actions
                        acts_decided[0] = True
                    else:
                        act()
                say(splitter.feed_tagged(piece))
            def on_search() -> None:
                pace_decided[0] = True  # after a search, a SPEED line could have come from a web page
                if not acts_decided[0]:  # the finished ACTION lines written before the search still count
                    _, found = head_actions(raw[0])
                    acts_decided[0] = True
                    if found:
                        self.events.put({"event": "_actions", "id": rid, "actions": found})
                self.events.put({"event": "_searching", "id": rid})
            shot = None
            try:
                if look is not None:
                    path, err, of = self.screen.picture(look)
                    if path is None:
                        say([("sorry", err)])
                        self.events.put({"event": "_reply_done", "id": rid, "sources": [], "reply": err})
                        return
                    shot = (path, of)
                reply = (self.brain.ask(question, on_text, on_search, computer=operate) if shot is None
                         else self.brain.ask(question, on_text, on_search, image=str(shot[0]), image_of=shot[1]))
                if shot is not None and (m := re.search(r"^[ \t>*_`-]*SEEN\s*:(.*)$", reply, re.M | re.I)):
                    self.screen.saw(m.group(1))  # so that "highlight the window you're seeing" frames THAT window
                if not pace_decided[0] and (pace := finish_head_speed(raw[0])) is not None:
                    self.events.put({"event": "_speed", "id": rid, "speed": pace})
                if not acts_decided[0]:
                    act(final=True)
                say(splitter.flush_tagged())
                self.events.put({"event": "_reply_done", "id": rid, "sources": sources(reply), "reply": reply})
            except Exception as e:  # noqa: BLE001
                self.events.put({"event": "_reply_failed", "id": rid, "message": str(e)})
            finally:
                if shot is not None:
                    forget_picture(shot[0])  # the picture is deleted as soon as the answer is done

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
        elif kind == "_speed":
            if ev["id"] == self.reply_id:
                self.set_speed(ev["speed"])
        elif kind == "_actions":
            if ev["id"] == self.reply_id:  # a cancelled or interrupted reply never acts
                self.run_actions(ev["id"], ev["actions"])
        elif kind == "_searching":
            if ev["id"] == self.reply_id:
                self.progress_at = time.monotonic()  # a tool call is progress too (computer use can take a while)
            if ev["id"] == self.reply_id and not self.said_in_reply and self.state == "think":
                self.acks = getattr(self, "acks", 0) + 1
                ack = ACKS[self.acks % len(ACKS)]
                self.log("saying (while it works):", ack)
                self.said_in_reply = self.speaking = True
                self.speak(self.reply_id, ack, "calm", self.speed, 1.0)
        elif kind == "_say":
            if ev["id"] == self.reply_id:
                self.said_in_reply = True
                self.speaking = True
                self.progress_at = time.monotonic()
                self.log("saying:", ev["text"])
                # The classic voice guesses the mood from the words, as it always did.
                mood = sentence_mood(ev.get("mood") if self.voice != "classic" else None, ev["text"])
                self.orb.mood(mood)
                self.speak(ev["id"], ev["text"], mood)
        elif kind == "_reply_done":
            want = getattr(self, "looking", None)
            if want and want[0] == ev["id"] == self.reply_id:
                self.looking = None
                if want[1] is None:
                    self.log("handing the question to the screen controller")
                    self.force_computer = True
                else:
                    self.log("she asked to look at the screen:", want[1] or "screen")
                    self.force_look = want[1] or "screen"
                self.ask(self.last_question)
                return
            if ev["id"] == self.reply_id:
                self.reply_done = True
                acted = self.acted[1] if self.acted[0] == ev["id"] else 0
                if (n := action_lines(ev.get("reply", ""))) > acted:
                    self.log(f"ignored {n - acted} ACTION line(s) not at the start of the reply")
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
                self.speaking = True
                if self.voice == "classic":
                    self.speak(ev["id"], "Sorry, I couldn't get an answer.", None, self.speed * 0.95, 0.97)
                else:
                    self.speak(ev["id"], "Sorry, I couldn't get an answer.", "sorry")
                self.worker.send(cmd="speak_end", id=ev["id"])
        elif kind == "ready":
            self.log("ready; say the wake phrase:", ev.get("wake"))
            if self.barge_in:
                self.worker.send(cmd="barge_in", on=True, force=True)
            if self.phantom_running():
                self.paused = True
                self.log("Phantom's voice is on: staying quiet until it stops")
                self.worker.send(cmd="disarm")  # the microphone is not hers now: close it, and the guard frees the models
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

    def run_actions(self, rid: int, found: list[tuple[str, str]]) -> None:
        """ACTION lines from the start of Claude's reply: checked against the list, at most MAX_ACTIONS, each done
        by the same code as a spoken command. What failed is said (Claude already said what it was doing)."""
        self.acted = (rid, len(found))
        for i, (verb, arg) in enumerate(found):
            if i >= MAX_ACTIONS:
                self.log("action dropped (more than", MAX_ACTIONS, "in one reply):", verb, arg)
                continue
            a = check_action(verb, arg)
            if a is not None and osdep.WINDOWS and a.verb in ("computer", "look"):
                a = None
            if a is None:
                self.log("action refused (not allowed):", verb, arg)
                continue
            if a.verb == "computer":
                self.looking = (rid, None)  # done when this reply ends: the same question goes to the screen controller
                continue
            if a.verb == "look":
                self.looking = (rid, a.arg)  # done when this reply ends: a picture, then the question again
                continue
            ok, line = self.desktop.do(a)
            if not ok:
                self.said_in_reply = self.speaking = True
                self.log("saying:", line)
                self.speak(rid, line, "sorry" if self.voice != "classic" else None)

    def finish_leaving(self) -> bool:
        kind, self.after = self.after, None
        if kind == "quit":
            self.log("turned off by voice")
            self.orb.quit()
        elif kind == "dismiss":
            self.log("dismissed by voice")
            self.to_wake(instant=True)
        return kind is not None

    def after_reply(self) -> None:
        self.worker.send(cmd="discard")
        if self.finish_leaving():
            return
        self.heard_speech, self.finish_at = False, None
        self.idle_at = time.monotonic() + IDLE_AFTER
        self.set("listen")

    @staticmethod
    def phantom_running() -> bool:
        """A Python process running Phantom's voice worker (not, say, an editor with the file open)."""
        if osdep.WINDOWS:
            return False  # Phantom itself does not run on Windows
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
        if self.after and now >= self.after_at:
            self.finish_leaving()
        if self.state != "wait" and self.orb.take_esc():
            self.dismiss()
        while True:
            try:
                self.handle(self.events.get_nowait())
            except queue.Empty:
                break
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
    if osdep.WINDOWS:
        return osdep.hold_port()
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
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    STATE_DIR.chmod(0o700)
    rotate_log(force_open=True)


def rotate_log(force_open: bool = False) -> None:
    if not _logging:
        return
    big = LOG.exists() and LOG.stat().st_size > LOG_LIMIT
    if not (big or force_open):
        return
    if big:
        try:
            LOG.replace(LOG.with_suffix(".log.1"))
        except OSError:  # Windows will not rename a file another program of ours still has open
            if not force_open:
                return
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
