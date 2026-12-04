#!/usr/bin/env python3
"""Phantom Voice worker: microphone in, speech-to-text, text-to-speech, speaker out.

Everything runs on this computer. Nothing is sent anywhere.

    microphone -> voice activity detection (Silero) -> speech-to-text (faster-whisper)
    text -> text-to-speech (Piper) -> speaker

The desktop app starts this process and talks to it with one JSON object per line.
It decides nothing about the conversation: whether a turn is over, whether to
interrupt, what to say. The interface owns that (ui/src/voice/turns.ts). This
process only hears, writes down and speaks, and reports levels so the orb can move.

Commands, on stdin:
    {"cmd": "warm"}                   (handled by the desktop app: just launches this process)
    {"cmd": "arm"} / {"cmd": "rearm"}  listen for the wake phrase only; nothing is recorded or transcribed until it is heard
    {"cmd": "disarm"}                 close the microphone
    {"cmd": "start"}                  open the microphone and start a conversation
    {"cmd": "stop"}                   close the microphone
    {"cmd": "finish"}                 the turn is over: transcribe what was recorded
    {"cmd": "discard"}                it was noise: throw the recording away
    {"cmd": "speak", "text": "...", "id": 7, "speed": 1.0, "pitch": 1.0, "mood": "calm", "style": "expressive"}
                                      one sentence of reply 7 (pace 0.7 to 1.6, pitch 0.9 to 1.1, mood optional: calm,
                                      upbeat, careful, sorry, curious); all sentences of a reply share one player; each
                                      sentence gets a natural pitch contour. style "expressive" (the default): with Kokoro
                                      its mood's melody (prosody.py); "classic": the earlier voice, her own style and the
                                      contour added afterwards
    {"cmd": "speak_end", "id": 7}             the last sentence of reply 7 has been sent
    {"cmd": "stop_speaking"}
    {"cmd": "barge_in", "on": true}   allow interrupting while it speaks (use headphones)
    {"cmd": "echo_cancel", "on": true} room speakers: run the echo canceller at the next listen (see EchoCanceller)
    {"cmd": "quit"}

Events, on stdout:
    {"event": "ready", "stt": "small.en", "voice": "en_US-lessac-medium"}
    {"event": "source", "name": "alsa_input...", "description": "Built-in Audio Analog Stereo"}
    {"event": "listening", "mode": "wake"|"talk", ...timings}   the microphone is live
    {"event": "wake", "phrase": "hey jarvis", "score": 0.98}     the wake phrase was heard; a conversation begins
    {"event": "mode", "mode": "wake"|"talk"}                    what is being listened for changed
    {"event": "mic_lost"}                                       the microphone could not be recovered
    {"event": "vad", "speaking": true}
    {"event": "level", "level": 0.42}                  microphone, 0 to 1, about 30 times a second
    {"event": "transcript", "text": "...", "final": true, "ms": 640}
    {"event": "speech_start", "id": 7}
    {"event": "speech_level", "level": 0.3}            what is being played, 0 to 1
    {"event": "speech_end", "id": 7, "interrupted": false}
    {"event": "interrupted", "id": 7, "spoken_text": "..."}   you cut in: what had actually been said of reply 7
    {"event": "error", "message": "..."}

Run `worker.py --selftest` to check the whole chain without a microphone.
"""

from __future__ import annotations

import argparse
import json
import math
import atexit
import os
import queue
import re
import signal
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path

import numpy as np

import osdep  # run as a script, so this folder is on the path (as for chimes)

WINAUDIO = [sys.executable, str(Path(__file__).with_name("winaudio.py"))]
# The helper programs that read nothing are given no standard input. On Windows, a program that inherits the worker's,
# while the worker is waiting to read its next command from it, can hang as it starts: no sound ever arrives.

DATA = Path(os.environ.get("PHANTOM_VOICE_DIR", Path.home() / ".local/share/phantom-voice"))
if "PHANTOM_VOICE_DIR" not in os.environ and not DATA.exists() and (Path.home() / ".local/share/ctfdeck/voice").exists():
    DATA = Path.home() / ".local/share/ctfdeck/voice"  # models from the earlier install are reused, not downloaded again
STT_MODEL = os.environ.get("PHANTOM_VOICE_STT_MODEL", "small.en")
# Threads: onnxruntime's default is one per core and the threads spin-wait, so a burst of speech synthesis starves the
# microphone, the player and the orb ("glitches"). A few threads, not spinning, is nearly as fast and leaves the rest free.
TTS_THREADS = int(os.environ.get("PHANTOM_VOICE_TTS_THREADS", "4"))
STT_THREADS = int(os.environ.get("PHANTOM_VOICE_STT_THREADS", "4"))


def ort_options(threads: int):
    import onnxruntime as ort

    opts = ort.SessionOptions()
    opts.intra_op_num_threads = max(1, threads)
    opts.inter_op_num_threads = 1
    opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
    opts.log_severity_level = 4
    opts.enable_cpu_mem_arena = False  # hand memory back after each run instead of keeping a big pool
    return opts


def stock_kokoro(model: str, voices: str):
    """The unpatched Kokoro, built with the same thread caps as the patched one (library defaults would use every core)."""
    import onnxruntime as ort
    from kokoro_onnx import Kokoro

    return Kokoro.from_session(ort.InferenceSession(model, sess_options=ort_options(TTS_THREADS),
                                                    providers=["CPUExecutionProvider"]), voices)


def warm_up(rec, speaker) -> None:
    """She was just woken: have both models ready by the time you finish your sentence."""
    try:
        if not rec.loaded:
            rec.transcribe(np.zeros(RATE, dtype=np.float32))  # loads it AND pays the slow first run now
        if speaker is not None and not speaker.loaded:
            for _ in speaker.engine.synth("Ready."):  # the first run of a fresh voice is slow: pay for it now
                pass
    except Exception as e:  # noqa: BLE001 - the lazy getters load again when needed
        print(f"warm-up failed: {e}", file=sys.stderr, flush=True)


def memory_guard(listener, rec, speaker) -> None:
    """While she only waits for the wake phrase (nobody talking), let the two big models go: about 1.8 GB back to the
    system. Waking her loads them again in under a second, while you are still saying the sentence."""
    if IDLE_UNLOAD_S <= 0:
        return
    while True:
        time.sleep(5)
        try:
            idle = time.monotonic() - _ACTIVE[0]
            if (idle > IDLE_UNLOAD_S and (listener.mode == "wake" or listener.proc is None) and (rec.loaded or (speaker is not None and speaker.loaded))
                    and not (speaker is not None and speaker.busy())):
                if (listener.mode != "wake" and listener.proc is not None) or time.monotonic() - _ACTIVE[0] <= IDLE_UNLOAD_S:
                    continue  # woken between the check and now: keep what the warm-up is loading
                rec.unload()
                if speaker is not None:
                    speaker.unload()
                import gc

                gc.collect()
                trim_memory()
                print(time.strftime("%H:%M:%S") + f" idle {idle:.0f} s: speech models unloaded to free memory", file=sys.stderr, flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"memory guard: {e}", file=sys.stderr, flush=True)


IDLE_UNLOAD_S = float(os.environ.get("PHANTOM_VOICE_IDLE_UNLOAD", "120"))  # 0 = never unload
_ACTIVE = [time.monotonic()]


def touch() -> None:
    """Something is being said or heard: the speech models stay loaded."""
    _ACTIVE[0] = time.monotonic()


def trim_memory() -> None:
    """After the big models are loaded the temporary copies are freed, but glibc keeps the pages: give them back."""
    try:
        import ctypes

        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:  # noqa: BLE001 - only an optimisation
        pass
VOICE = os.environ.get("PHANTOM_VOICE_VOICE", "en_US-lessac-medium")  # the Piper voice, used as the fallback
TTS_ENGINE = os.environ.get("PHANTOM_VOICE_TTS", "kokoro")  # "kokoro" or "piper"
KOKORO_VOICE = os.environ.get("PHANTOM_VOICE_KOKORO_VOICE", "af_bella")
CHIME = os.environ.get("PHANTOM_VOICE_CHIME", "1") != "0"  # a soft tone when the microphone goes live
CHIME_SOUND = os.environ.get("PHANTOM_VOICE_CHIME_SOUND", "marimba")  # marimba, bell, drop, pluck or breath (see chimes.py)

RATE = 16_000
FRAME = 512  # 32 ms: what the voice activity model takes
PRE_ROLL = 10  # frames kept from before speech started, so the first word is not clipped
START_FRAMES = 2  # consecutive speech frames before "speaking"
STOP_FRAMES = 8  # consecutive quiet frames before "not speaking" (256 ms): a pause inside a sentence is not the end
ON, OFF = 0.5, 0.35  # speech probability thresholds, with a gap so it does not flutter
MAX_RECORDING_S = 60  # a stuck microphone cannot fill memory forever; the interface ends turns long before this
ECHO_COOLDOWN_S = 0.35  # ignore the room's echo for a moment after speaking
INTERRUPT_FRAMES = 7  # 0.22 s of clear speech while it talks: you meant to cut in (the volume dips at the first frame)
CALM_FRAMES = 4  # 0.13 s of quiet: it was only a cough or a click, the voice comes back up

# Words the recogniser should expect. Tool names are rare words it would otherwise mangle.
PROMPT = (
    "Capture the flag. binwalk, nmap, strings, exiftool, steghide, gdb, ltrace, ffuf, sqlmap, "
    "hashid, john, openssl, base64, hex, XOR, RSA, PNG, ELF, pcap, SQL injection, flag."
)
# What Whisper tends to invent from silence or breath.
# "okay" and "thanks" are real answers, so they are not in this list.
HALLUCINATIONS = {"you", "thank you", "thanks for watching"}

_START = time.monotonic()  # for the start-up timings
_out_lock = threading.Lock()

# Headsets switched to call mode, so they can always be put back, whatever ends the worker.
_RESTORE: dict[str, str] = {}


def emit(**event) -> None:
    with _out_lock:
        try:
            sys.stdout.write(json.dumps(event, separators=(",", ":")) + "\n")
            sys.stdout.flush()
        except (BrokenPipeError, ValueError):
            # The app that started this process is gone: give the headset back, then stop.
            restore_headsets()
            ECHO.stop()
            os._exit(0)


def level_of(samples: np.ndarray) -> float:
    """Loudness from 0 to 1, on a decibel scale so quiet speech still moves the orb."""
    if samples.size == 0:
        return 0.0
    rms = float(np.sqrt(np.mean(np.square(samples.astype(np.float32)))))
    db = 20.0 * math.log10(rms + 1e-6)
    return float(min(1.0, max(0.0, (db + 60.0) / 45.0)))


# ---------------------------------------------------------------- voice activity


class StreamVAD:
    """Silero voice activity detection on a live stream, one 32 ms frame at a time."""

    def __init__(self) -> None:
        import onnxruntime as ort
        import faster_whisper

        path = Path(faster_whisper.__file__).parent / "assets" / "silero_vad_v6.onnx"
        opts = ort.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1
        opts.log_severity_level = 4
        self.session = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"], sess_options=opts)
        self.reset()

    def reset(self) -> None:
        self.h = np.zeros((1, 1, 128), dtype=np.float32)
        self.c = np.zeros((1, 1, 128), dtype=np.float32)
        self.context = np.zeros((1, 64), dtype=np.float32)

    def prob(self, frame: np.ndarray) -> float:
        x = np.concatenate([self.context, frame.reshape(1, -1)], axis=1).astype(np.float32)
        out, self.h, self.c = self.session.run(None, {"input": x, "h": self.h, "c": self.c})
        self.context = x[:, -64:]
        return float(out.reshape(-1)[0])


class Gate:
    """Turns frame-by-frame probabilities into steady 'started speaking' and 'stopped' decisions."""

    def __init__(self) -> None:
        self.speaking = False
        self.run = 0

    def update(self, p: float) -> bool | None:
        """True when speech starts, False when it stops, None when nothing changed."""
        if not self.speaking:
            self.run = self.run + 1 if p >= ON else 0
            if self.run >= START_FRAMES:
                self.speaking, self.run = True, 0
                return True
        else:
            self.run = self.run + 1 if p < OFF else 0
            if self.run >= STOP_FRAMES:
                self.speaking, self.run = False, 0
                return False
        return None


# ----------------------------------------------------------------- speech to text


class Recogniser:
    """Speech to text. The model (about 1 GB) is loaded when first needed and can be let go while she only waits for
    the wake phrase (see memory_guard); loading takes under a second."""

    def __init__(self) -> None:
        self._model = None
        self._lock = threading.Lock()
        self.model  # load now: a broken model should fail at start, not at the first question

    @property
    def model(self):
        with self._lock:
            if self._model is None:
                from faster_whisper import WhisperModel

                self._model = WhisperModel(
                    STT_MODEL,
                    device="cpu",
                    compute_type="int8",
                    cpu_threads=max(1, STT_THREADS),
                    download_root=str(DATA / "whisper"),
                    local_files_only=True,
                )
            return self._model

    @property
    def loaded(self) -> bool:
        return self._model is not None

    def unload(self) -> None:
        with self._lock:
            self._model = None

    def transcribe(self, audio: np.ndarray) -> str:
        touch()
        if audio.size < RATE * 0.3:
            return ""
        segments, _ = self.model.transcribe(
            audio,
            language="en",
            beam_size=1,
            temperature=0.0,
            condition_on_previous_text=False,
            vad_filter=False,
            initial_prompt=PROMPT,
            no_speech_threshold=0.6,
        )
        text = WAKE_PREFIX.sub("", " ".join(s.text.strip() for s in segments).strip()).strip()
        # A short clip of nothing often comes back as "you" or "thank you".
        if audio.size < RATE * 1.5 and re.sub(r"[^\w ]", "", text).strip().lower() in HALLUCINATIONS:
            return ""
        return text


# ------------------------------------------------------------------ text to speech


class PiperEngine:
    """Piper: very fast and light, a plainer voice. The fallback."""

    name = "piper"

    def __init__(self) -> None:
        from piper import PiperVoice

        self.voice = PiperVoice.load(str(DATA / "piper" / f"{VOICE}.onnx"))
        self.rate = int(self.voice.config.sample_rate)
        self.label = VOICE

    def synth(self, text: str, speed: float = 1.0, pitch: float = 1.0, mood: str | None = None, style: str = "expressive"):
        # The same melody and pace as the main voice: made a little slower, then read back along the contour.
        from piper import SynthesisConfig

        curve = contour(text, pitch)
        pace = max(0.5, min(2.0, speed / float(curve.mean())))
        pieces = [np.asarray(c.audio_float_array, dtype=np.float32)
                  for c in self.voice.synthesize(text, syn_config=SynthesisConfig(length_scale=1.0 / pace))]
        if pieces:
            yield intone(np.concatenate(pieces), curve)


class KokoroEngine:
    """Kokoro-82M: a more natural voice, still several times faster than real time on this CPU."""

    name = "kokoro"
    rate = 24_000

    def __init__(self) -> None:
        from kokoro_onnx import Kokoro

        import prosody

        model, voices = DATA / "kokoro" / "kokoro-v1.0.onnx", DATA / "kokoro" / "voices-v1.0.bin"
        self.paths = (str(model), str(voices))
        self.stock: Kokoro | None = None  # the unpatched model, for the classic voice: made when first needed
        self.pitch_inside = False
        self.feeds: dict[str, np.ndarray] = {}
        self.lock = threading.Lock()
        try:
            # Pitch moved inside the model (its own pitch curve), so the formants and the pace stay hers.
            self.model = self._patched(model, voices, prosody)
            self.pitch_inside = True
        except Exception as e:  # noqa: BLE001 - any surprise: the stock model, pitch shaped afterwards as before
            emit(event="error", message=f"pitch inside the voice model is not available ({e}); shaping it afterwards")
            self.model = self.stock = stock_kokoro(str(model), str(voices))
        # Her timbre stays; the melody of each mood leans toward a livelier stock voice.
        self.styles = prosody.mood_voices(self.model.voices, KOKORO_VOICE)
        self.prosody = prosody
        self.label = KOKORO_VOICE

    def _patched(self, model: Path, voices: Path, prosody):
        import onnxruntime as rt
        from kokoro_onnx import Kokoro
        from kokoro_onnx.tokenizer import Tokenizer

        sess = rt.InferenceSession(prosody.patch_model(model.read_bytes()), providers=["CPUExecutionProvider"], sess_options=ort_options(TTS_THREADS))
        names = {i.name for i in sess.get_inputs()}
        if not {"tokens", "style", "speed", "pitch_range", "pitch_curve"} <= names:
            raise ValueError(f"unexpected inputs {sorted(names)}")
        engine = self

        class Session:  # kokoro-onnx feeds tokens, style and speed; the pitch inputs are added on the way in
            def get_inputs(self):
                return sess.get_inputs()

            def run(self, outputs, inputs):
                return sess.run(outputs, {**inputs, **engine.feeds})

        k = Kokoro.__new__(Kokoro)  # the session is ours; the rest as Kokoro sets it up (kokoro-onnx 0.4.7)
        k.sess, k.voices, k.tokenizer = Session(), np.load(str(voices)), Tokenizer(None)
        return k

    def synth(self, text: str, speed: float = 1.0, pitch: float = 1.0, mood: str | None = None, style: str = "expressive"):
        if style == "classic":
            yield from self.synth_classic(text, speed, pitch)
            return
        mood = self.prosody.mood_name(mood)
        style = self.styles[mood]
        if self.pitch_inside:
            # The mood's pitch level (upbeat high, sorry low) is applied inside the model, multiplying its own
            # predicted pitch. It is NOT squeezed into the narrow band `contour` keeps to for the resample path:
            # the model holds her formants and pace, so a wide mood shift still sounds like her, not a chipmunk.
            curve = contour(text, 1.0) * pitch
            with self.lock:
                self.feeds = {"pitch_range": np.array([self.prosody.MOOD_RANGE[mood]], dtype=np.float32),
                              "pitch_curve": curve.reshape(1, -1).astype(np.float32)}
                samples, rate = self.model.create(text, voice=style, speed=max(0.5, min(2.0, speed)), lang="en-us")
            self.rate = int(rate)
            yield np.asarray(samples, dtype=np.float32)
            return
        # The stock model: the sentence is made a little slower and then read back at a varying rate, which moves
        # the pitch along the contour and gives back the pace. Here the shift stays clipped (formants would move).
        curve = contour(text, pitch)
        mean = float(curve.mean())
        samples, rate = self.model.create(text, voice=style, speed=max(0.5, min(2.0, speed / mean)), lang="en-us")
        self.rate = int(rate)
        yield intone(np.asarray(samples, dtype=np.float32), curve)

    def synth_classic(self, text: str, speed: float = 1.0, pitch: float = 1.0):
        """The earlier voice, exactly: the stock model, her own style, and the melody added afterwards: the sentence
        is made a little slower and then read back at a varying rate, which moves the pitch along the contour and
        gives back the pace. (The patched model is not used: even at neutral settings its output is not identical.)"""
        from kokoro_onnx import Kokoro

        with self.lock:
            if self.stock is None:
                self.stock = stock_kokoro(*self.paths)
        curve = contour(text, pitch)
        mean = float(curve.mean())
        samples, rate = self.stock.create(text, voice=KOKORO_VOICE, speed=max(0.5, min(2.0, speed / mean)), lang="en-us")
        self.rate = int(rate)
        yield intone(np.asarray(samples, dtype=np.float32), curve)


def contour(text: str, pitch: float = 1.0, points: int = 64) -> np.ndarray:
    """How the pitch moves through a sentence, as factors around `pitch`: a statement rises a little and settles,
    a question lifts at the end, an exclamation is brighter and falls."""
    t = np.linspace(0.0, 1.0, points)
    end = text.rstrip()[-1:] if text.strip() else "."
    if end == "?":
        shape = 0.02 * np.sin(np.pi * t) - 0.015 + 0.10 * np.clip((t - 0.72) / 0.28, 0, 1) ** 2
    elif end == "!":
        shape = 0.045 + 0.045 * np.sin(np.pi * np.clip(t * 1.25, 0, 1)) - 0.07 * np.clip((t - 0.7) / 0.3, 0, 1)
    else:
        shape = 0.04 * np.sin(np.pi * np.clip(t * 1.15, 0, 1)) - 0.05 * np.clip((t - 0.75) / 0.25, 0, 1)
    return np.clip(pitch * (1.0 + shape), 0.85, 1.18)


def intone(samples: np.ndarray, curve: np.ndarray) -> np.ndarray:
    """Read `samples` back at the rate given by `curve` over its length (above 1: higher and quicker)."""
    if len(samples) < 2 or np.allclose(curve, 1.0):
        return samples
    n_out = int(len(samples) / float(curve.mean()))
    rate = np.interp(np.linspace(0, 1, n_out), np.linspace(0, 1, len(curve)), curve)
    pos = np.concatenate([[0.0], np.cumsum(rate[:-1])])
    pos *= (len(samples) - 1) / max(pos[-1], 1e-9)
    return np.interp(pos, np.arange(len(samples)), samples).astype(np.float32)


def load_engine():
    """The configured voice, or Piper if it cannot be loaded, so a missing model never means silence."""
    order = [TTS_ENGINE] + (["piper"] if TTS_ENGINE != "piper" else [])
    last: Exception | None = None
    for name in order:
        try:
            return KokoroEngine() if name == "kokoro" else PiperEngine()
        except Exception as e:  # noqa: BLE001
            last = e
            emit(event="error", message=f"voice '{name}' could not be loaded ({e}); trying the next one")
    raise RuntimeError(f"no voice could be loaded: {last}")


class Speaker:
    """Speaks a reply sentence by sentence through ONE player, and can be interrupted at any moment.

    Sentences of one reply share an id and one player process. Two threads work together: one MAKES the next
    sentence while the other PLAYS the current one, so there is no gap between sentences. The worker keeps
    track of how much of the reply has actually been said, so that when you cut in it can report exactly that
    (the assistant should know what you heard, not what it meant to say).

    "Stopped" is one rule: every reply id at or below `floor` has been stopped and never plays again.
    """

    DUCK = 0.3  # how quiet it goes the moment it hears you start to talk
    HOLD = 8.0  # seconds a player waits for the next sentence of an unfinished reply before it is closed

    def __init__(self) -> None:
        self._engine = load_engine()
        self._engine_lock = threading.Lock()
        self.rate = int(self._engine.rate)
        self.engine_name, self.engine_label = self._engine.name, self._engine.label
        self.queue: queue.Queue[tuple[int, str, float, float, str | None, str] | None] = queue.Queue()  # waiting to be made
        self.ready: queue.Queue[tuple[int, str, list]] = queue.Queue(maxsize=2)  # made, waiting to be played
        self.lock = threading.RLock()
        self.making = False
        self.playing = False
        self.audible_until = 0.0  # sound is still coming out of the headset until about this time
        self.ended_at = 0.0
        self.player: subprocess.Popen | None = None
        self.closing: subprocess.Popen | None = None  # a player that is draining; stop() can still reach it
        self.player_id = 0
        self.finished: set[int] = set()  # replies whose last sentence has been handed over
        self.latest = 0  # the newest speech id seen
        self.floor = 0  # ids at or below this were stopped and never play
        self.address: str | None = None  # the headset to speak through, when that is what is listening
        self.gain = 1.0  # volume now; moves towards `target_gain` so ducking is smooth, not a click
        self.target_gain = 1.0
        self.done: list[str] = []  # sentences of the current reply that were fully played
        self.current = ""  # the sentence being played now
        self.current_started = 0.0
        self.current_seconds = 0.0
        self.last_item = 0.0
        self.pan_right = False  # her voice goes to the right ear only while something else is playing (see focus.py)
        self.focus = None
        if not osdep.PORTAUDIO and os.environ.get("PHANTOM_VOICE_FOCUS", "1") != "0" and not os.environ.get("PHANTOM_VOICE_TEST_NOPLAY"):
            try:
                import focus

                self.focus = focus.Focus(DATA)
                atexit.register(self.focus.restore)
            except Exception:  # noqa: BLE001 - without it she simply talks as before
                self.focus = None
        threading.Thread(target=self._make_loop, name="speaker-make", daemon=True).start()
        threading.Thread(target=self._run, name="speaker", daemon=True).start()

    # --- what the owner of this object calls -----------------------------------------------------

    def say(self, speech_id: int, text: str, speed: float = 1.0, pitch: float = 1.0, mood: str | None = None,
            style: str = "expressive") -> None:
        touch()
        with self.lock:
            # A sentence of a reply that was already stopped must not start talking again.
            if speech_id <= self.floor:
                return
            self.latest = max(self.latest, speech_id)
            self.queue.put((speech_id, text, min(1.6, max(0.7, speed)), min(1.1, max(0.9, pitch)), mood,
                            "classic" if style == "classic" else "expressive"))

    def end(self, speech_id: int) -> None:
        """The last sentence of this reply has been handed over; the player may close when it has played it."""
        with self.lock:
            if speech_id > self.floor:
                self.finished.add(speech_id)

    def duck(self, on: bool) -> None:
        """Lower the voice (you started to speak) or bring it back (it was only a cough)."""
        self.target_gain = self.DUCK if on else 1.0

    def spoken_text(self) -> str:
        """What has actually been said of the current reply: the finished sentences, and as much of the
        sentence in progress as the time played allows (by words, in proportion; about 0.2 s of what was written
        to the player is still in its buffer, not yet heard)."""
        parts = list(self.done)
        if self.current and self.current_seconds > 0:
            frac = min(1.0, max(0.0, (time.monotonic() - self.current_started - 0.2) / self.current_seconds))
            words = self.current.split()
            parts.append(" ".join(words[: int(len(words) * frac)]))
        return " ".join(p for p in parts if p).strip()

    def interrupt(self) -> dict:
        """Stop talking now. Reports what was said and which reply it was (BEFORE anything else is announced,
        so the interface hears 'interrupted' ahead of the speech ending)."""
        # The newest reply: the player may still hold an older id, or none yet (spoken over before it began).
        info = {"id": max(self.player_id, self.latest), "spoken_text": self.spoken_text()}
        emit(event="interrupted", **info)
        self.stop()
        return info

    def stop(self) -> None:
        with self.lock:
            self.floor = max(self.floor, self.latest)
            for p in (self.player, self.closing):
                if p is not None and p.poll() is None:
                    p.kill()
            for q in (self.queue, self.ready):
                try:
                    while True:
                        q.get_nowait()
                except queue.Empty:
                    pass
            self.finished = {i for i in self.finished if i > self.floor}

    def in_reply(self) -> bool:
        """A reply is under way (even if it is silent just now, waiting for its next sentence)."""
        with self.lock:
            return self.latest > self.floor and (self.player is not None or not self.queue.empty() or self.making)

    @property
    def engine(self):
        """The voice. About 800 MB, so it can be let go while she waits for the wake phrase and is rebuilt (under a second)."""
        with self._engine_lock:
            if self._engine is None:
                self._engine = load_engine()
                self.rate = int(self._engine.rate)  # a reload may have fallen back to Piper: another sample rate
                self.engine_name, self.engine_label = self._engine.name, self._engine.label
            return self._engine

    @property
    def loaded(self) -> bool:
        return self._engine is not None

    def unload(self) -> None:
        with self._engine_lock:
            self._engine = None

    def busy(self) -> bool:
        """Sound is being made or is coming out now. Silent gaps inside a reply are not busy."""
        if self.latest <= self.floor:
            return False  # stopped: do not treat the last moments of its own voice as still speaking
        return self.making or self.playing or not self.queue.empty() or not self.ready.empty() or time.monotonic() < self.audible_until

    def chime(self) -> None:
        """A short, low, soft sound: the microphone is live, you can speak."""
        if os.environ.get("PHANTOM_VOICE_TEST_NOPLAY"):
            return  # tests never make a sound
        import chimes

        target = pick_sink(self.address)
        self.ended_at = time.monotonic() + 0.9  # while the chime plays, and a moment after, the room echo is not you
        try:
            tone = chimes.render(CHIME_SOUND)
            p = subprocess.Popen(play_command(chimes.RATE, target), stdin=subprocess.PIPE, stderr=subprocess.DEVNULL, **osdep.quiet())
            p.stdin.write((tone * 32767).astype(np.int16).tobytes())
            p.stdin.close()
            p.wait(timeout=5)
        except Exception:  # noqa: BLE001 - a missing chime is not worth an error
            pass

    # --- the speaker's own threads ---------------------------------------------------------------

    def _make_loop(self) -> None:
        """Make the sentences ahead of time, so the next one is ready the moment the last ends."""
        while True:
            item = self.queue.get()
            if item is None:
                return
            sid, text, speed, pitch, mood, style = item
            if sid <= self.floor:
                continue
            self.making = True
            try:
                chunks: list | None = []
                for chunk in self.engine.synth(text, speed, pitch, mood, style):
                    if sid <= self.floor:
                        chunks = None
                        break
                    chunks.append(np.clip(chunk, -1.0, 1.0))
                while chunks is not None and sid > self.floor:
                    try:
                        self.ready.put((sid, text, chunks), timeout=0.2)
                        break
                    except queue.Full:
                        continue
            except Exception as e:  # noqa: BLE001 - a failed sentence must not end the worker
                emit(event="error", message=f"speech failed: {e}")
            finally:
                self.making = False

    def _open(self, speech_id: int) -> None:
        target = pick_sink(self.address)  # looked up each time: a headset's nodes are rebuilt when it changes mode
        if os.environ.get("PHANTOM_VOICE_TEST_NOPLAY"):
            cmd = [sys.executable, "-c", "import sys; sys.stdin.buffer.read()"] if osdep.WINDOWS else ["cat"]  # tests: the sound goes nowhere
            out = subprocess.DEVNULL
        else:
            self.pan_right = False
            if self.focus is not None:
                try:
                    self.pan_right = bool(self.focus.acquire(target))  # others step back; True: she takes the right ear
                except Exception:  # noqa: BLE001
                    self.pan_right = False
            cmd = play_command(self.rate, target, "60ms", channels=2 if self.pan_right else 1)
            out = None
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=out, stderr=subprocess.DEVNULL, **osdep.quiet())
        with self.lock:
            self.player = proc
            self.player_id = speech_id
        self.done, self.current = [], ""
        self.gain = 1.0 if self.target_gain >= 1.0 else self.gain  # a voice that is ducked stays ducked
        emit(event="speech_start", id=speech_id)

    def _close(self, interrupted: bool = False) -> None:
        with self.lock:
            player, self.player = self.player, None
            self.closing = player
        speech_id = self.player_id
        if player is not None:
            try:
                player.stdin.close()
            except Exception:  # noqa: BLE001
                pass
            if interrupted and player.poll() is None:
                player.kill()
            try:
                player.wait(timeout=10)
            except Exception:  # noqa: BLE001
                player.kill()
                try:
                    player.wait(timeout=2)  # reap it: no zombie
                except Exception:  # noqa: BLE001
                    pass
        with self.lock:
            self.closing = None
            self.finished.discard(speech_id)
        self.ended_at = time.monotonic()
        if self.focus is not None:
            self.focus.release()  # a moment later the others come back (not at once: the next reply may follow)
        emit(event="speech_level", level=0.0)
        emit(event="speech_end", id=speech_id, interrupted=interrupted)

    def _run(self) -> None:
        while True:
            try:
                item = self.ready.get(timeout=0.3)
            except queue.Empty:
                # Nothing to play just now. Close the player when its reply is over, was stopped, or has stalled.
                if self.player is not None and not self.making and self.queue.empty():
                    if self.player_id <= self.floor:
                        self._close(interrupted=True)
                    elif self.player_id in self.finished or time.monotonic() - self.last_item > self.HOLD:
                        self._close()
                continue
            sid, text, chunks = item
            if sid <= self.floor:
                continue
            if self.player is not None and self.player_id != sid:
                self._close(interrupted=self.player_id <= self.floor)  # a new reply: the old player is finished
            self.playing = True
            try:
                if self.player is None:
                    self._open(sid)
                self._play(sid, text, chunks)
            except Exception as e:  # noqa: BLE001 - a failed sentence must not end the worker
                emit(event="error", message=f"speech failed: {e}")
                self._close(interrupted=True)
            finally:
                self.last_item = time.monotonic()
                self.playing = False
            if self.player is not None:
                if self.player_id <= self.floor:
                    self._close(interrupted=True)
                elif self.player_id in self.finished and self.queue.empty() and self.ready.empty() and not self.making:
                    self._close()

    def _play(self, sid: int, text: str, chunks: list) -> None:
        """Write one made sentence to the player in real time."""
        player = self.player
        step = max(1, self.rate // 40)  # 25 ms
        self.current = text
        for pcm_f in chunks:
            total = len(pcm_f)
            self.current_seconds = total / self.rate
            self.current_started = started = time.monotonic()
            played = 0
            for i in range(0, total, step):
                if sid <= self.floor:
                    return
                # Ease the volume towards where it should be: lowering the voice should not click.
                self.gain += (self.target_gain - self.gain) * 0.35
                piece = (pcm_f[i : i + step] * self.gain * 32767).astype(np.int16)
                try:
                    if self.pan_right:
                        stereo = np.zeros((len(piece), 2), dtype=np.int16)
                        stereo[:, 1] = piece  # right ear only
                        player.stdin.write(stereo.tobytes())
                    else:
                        player.stdin.write(piece.tobytes())
                    player.stdin.flush()
                except (BrokenPipeError, ValueError, OSError):
                    with self.lock:
                        self.floor = max(self.floor, sid)  # the player is gone: the rest of this reply cannot play
                    return
                self.audible_until = time.monotonic() + 0.35
                if (played // step) % 2 == 0:  # about 20 a second is plenty for the orb
                    emit(event="speech_level", level=round(level_of(piece / 32768.0), 3))
                played += len(piece)
                # Keep to real time, so the orb moves when the sound does, and an interruption cuts the sound.
                wait = started + played / self.rate - time.monotonic() - 0.06
                if wait > 0:
                    time.sleep(wait)
        if sid > self.floor:
            self.done.append(text)
            self.current = ""


class EchoCanceller:
    """For room speakers: PipeWire's WebRTC echo canceller, run as its own small process.

    While it runs there are two extra devices: a microphone with its own echo taken out, and a speaker that
    gives the canceller the reference it needs. Nothing is written to the system configuration, the default
    devices never change, and when this process is stopped (or the worker dies) the devices are gone.
    """

    SOURCE = "phantom-voice-ec-source"
    SINK = "phantom-voice-ec-sink"

    def __init__(self) -> None:
        self.proc: subprocess.Popen | None = None
        self.conf: Path | None = None

    @property
    def active(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    @staticmethod
    def available() -> bool:
        return not osdep.PORTAUDIO and shutil.which("pipewire") is not None and any(Path(p).exists() for p in (
            "/usr/lib/x86_64-linux-gnu/spa-0.2/aec/libspa-aec-webrtc.so", "/usr/lib/spa-0.2/aec/libspa-aec-webrtc.so", "/usr/lib64/spa-0.2/aec/libspa-aec-webrtc.so"))

    def start(self, mic: str, speaker: str | None = None) -> bool:
        """Start it for this microphone (and speaker; None means the default one). True when the devices exist."""
        if self.active:
            return True
        if not self.available():
            return False
        target = lambda name: f' target.object = "{name}"' if name else ""  # noqa: E731
        conf = f"""context.properties = {{ log.level = 1 }}
context.spa-libs = {{ audio.convert.* = audioconvert/libspa-audioconvert, support.* = support/libspa-support }}
context.modules = [
  {{ name = libpipewire-module-rt args = {{ nice.level = -11 }} flags = [ ifexists nofail ] }}
  {{ name = libpipewire-module-protocol-native }}
  {{ name = libpipewire-module-client-node }}
  {{ name = libpipewire-module-adapter }}
  {{ name = libpipewire-module-echo-cancel
    args = {{
      library.name = aec/libspa-aec-webrtc
      monitor.mode = false
      capture.props = {{ node.name = "phantom-voice-ec-capture" node.passive = true{target(mic)} }}
      source.props = {{ node.name = "{self.SOURCE}" node.description = "Phantom Voice echo-cancelled microphone" priority.session = 0 priority.driver = 0 }}
      sink.props = {{ node.name = "{self.SINK}" node.description = "Phantom Voice echo-cancelled speaker" priority.session = 0 priority.driver = 0 }}
      playback.props = {{ node.name = "phantom-voice-ec-playback" node.passive = true{target(speaker)} }}
    }}
  }}
]
"""
        DATA.mkdir(parents=True, exist_ok=True)
        self.conf = DATA / "echo-cancel.conf"
        self.conf.write_text(conf)

        def die_with_the_worker() -> None:  # the canceller must not outlive the worker
            try:
                import ctypes

                ctypes.CDLL("libc.so.6").prctl(1, 15)  # PR_SET_PDEATHSIG, SIGTERM
            except Exception:  # noqa: BLE001
                pass

        self.proc = subprocess.Popen(["pipewire", "-c", str(self.conf)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, preexec_fn=die_with_the_worker)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                break
            names = {str(((n.get("info") or {}).get("props") or {}).get("node.name", "")) for n in _dump()}
            if {self.SOURCE, self.SINK} <= names:
                return True
            time.sleep(0.2)
        self.stop()
        return False

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except Exception:  # noqa: BLE001
                self.proc.kill()
                self.proc.wait()
        self.proc = None


ECHO = EchoCanceller()


# ------------------------------------------------------------------- microphone


def rank_source(name: str) -> int:
    """Lower is better. A headset you are wearing beats a jack with nothing plugged into it."""
    if name.startswith("headset:"):
        return 1
    if name.startswith("bluez_input"):
        return 0
    if ".usb-" in name or name.startswith("alsa_input.usb"):
        return 1
    return 2


def pick_source() -> tuple[str, str] | None:
    """The microphone to use, as (node name, description): a headset first, else the first real input."""
    if osdep.PORTAUDIO:
        return portaudio_source()
    try:
        nodes = json.loads(subprocess.run(["pw-dump"], capture_output=True, text=True, timeout=5).stdout)
    except Exception:  # noqa: BLE001
        return None
    found = []
    for n in nodes:
        props = (n.get("info") or {}).get("props") or {}
        name = str(props.get("node.name", ""))
        if props.get("media.class") == "Audio/Source" and not name.endswith(".monitor"):
            found.append((rank_source(name), name, str(props.get("node.description", name))))
    found.sort()
    return (found[0][1], found[0][2]) if found else None


def portaudio_source() -> tuple[str, str] | None:
    """The system's default microphone (chosen in the system's own sound settings). "headset:" marks a headset worn
    with its own earphones, the one case where she can be interrupted."""
    import winaudio

    try:
        found = json.loads(subprocess.run([*WINAUDIO, "list"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20, **osdep.quiet()).stdout)
    except Exception:  # noqa: BLE001
        return None
    if not found.get("mic"):
        return None
    return ("headset:" if winaudio.is_headset(found) else "default:") + found["mic"], found["mic"]


def play_command(rate: int, target: str | None = None, latency: str | None = None, channels: int = 1) -> list[str]:
    """A program that plays raw 16-bit sound given on its standard input: mono, or two channels with PipeWire."""
    if osdep.PORTAUDIO:
        return [*WINAUDIO, "play", str(rate)]
    return ["pw-play", "--raw", *(["--target", target] if target else []), "--rate", str(rate), "--channels", str(channels),
            "--format", "s16", *(["--latency", latency] if latency else []), "-"]


def record_command(source: str, latency: str | None = None) -> list[str]:
    if osdep.PORTAUDIO:
        return [*WINAUDIO, "record", str(RATE)]
    return ["pw-record", "--target", source, "--rate", str(RATE), "--channels", "1", "--format", "s16",
            *(["--latency", latency] if latency else []), "-"]


def _dump() -> list:
    if osdep.PORTAUDIO:
        return []  # no PipeWire: nothing to switch, and the speaker is the system's default
    try:
        return json.loads(subprocess.run(["pw-dump"], capture_output=True, text=True, timeout=5).stdout)
    except Exception:  # noqa: BLE001
        return []


def bt_address(name: str) -> str | None:
    """The Bluetooth address inside a node name such as bluez_input.B0:38:E2:68:87:2A."""
    m = re.search(r"(?:[0-9A-Fa-f]{2}[:_]){5}[0-9A-Fa-f]{2}", name)
    return m.group(0).replace("_", ":").upper() if m else None


def bt_device(address: str) -> tuple[int, str, dict[str, int]] | None:
    """(device id, active profile, {profile name: index}) of a Bluetooth headset."""
    for n in _dump():
        info = n.get("info") or {}
        props = info.get("props") or {}
        if str(n.get("type", "")).endswith("Device") and str(props.get("api.bluez5.address", "")).upper() == address:
            params = info.get("params") or {}
            profiles = {x["name"]: x["index"] for x in params.get("EnumProfile", []) if isinstance(x, dict) and x.get("available") != "no"}
            active = next((x.get("name") for x in params.get("Profile", []) if isinstance(x, dict)), "")
            return int(n["id"]), str(active), profiles
    return None


def bt_switch(address: str, wanted: tuple[str, ...]) -> tuple[str | None, bool]:
    """Switch a headset to the first available profile in `wanted`. Returns (the one now active, whether it changed)."""
    dev = bt_device(address)
    if not dev:
        return None, False
    dev_id, active, profiles = dev
    for name in wanted:
        if name in profiles:
            if active == name:
                return name, False
            subprocess.run(["wpctl", "set-profile", str(dev_id), str(profiles[name])], capture_output=True, timeout=5)
            return name, True
    return None, False


def bt_set_profile(address: str, wanted: tuple[str, ...]) -> str | None:
    """Like bt_switch, for callers that only need the name."""
    return bt_switch(address, wanted)[0]


def pick_sink(address: str | None) -> str | None:
    """The speaker that goes with the microphone: the same headset, if that is what is listening."""
    if ECHO.active:
        return EchoCanceller.SINK  # room speakers: through the canceller, so it has the reference signal
    if not address:
        return None
    for n in _dump():
        props = (n.get("info") or {}).get("props") or {}
        name = str(props.get("node.name", ""))
        if props.get("media.class") == "Audio/Sink" and bt_address(name) == address:
            return name
    return None


def read_audio(proc: subprocess.Popen, n: int, timeout: float = 2.0) -> bytes:
    """Read exactly n bytes from a recorder, or fewer if it ends or stops delivering for `timeout` seconds.

    A plain read has no time limit: a headset whose stream stalls would leave the listener waiting forever.
    """
    if osdep.PORTAUDIO:
        return _read_queued(proc, n, timeout)
    import select

    got = b""
    fd = proc.stdout.fileno()
    while len(got) < n:
        ready, _, _ = select.select([fd], [], [], timeout)
        if not ready:
            return got  # nothing for `timeout` seconds
        chunk = os.read(fd, n - len(got))
        if not chunk:
            return got  # the recorder ended
        got += chunk
    return got


def _read_queued(proc: subprocess.Popen, n: int, timeout: float) -> bytes:
    """The same, with a thread doing the reading: for systems where select() cannot watch a pipe."""
    chunks = getattr(proc, "_chunks", None)
    if chunks is None:
        chunks = proc._chunks = queue.Queue(maxsize=200)
        proc._left = b""

        def pump(fd: int) -> None:
            while True:
                try:
                    chunk = os.read(fd, 4096)
                except OSError:
                    chunk = b""
                while True:
                    try:
                        chunks.put(chunk, timeout=0.5)
                        break
                    except queue.Full:
                        if proc.poll() is not None:
                            return
                if not chunk:
                    return

        threading.Thread(target=pump, args=(proc.stdout.fileno(),), daemon=True).start()
    got = proc._left
    while len(got) < n:
        try:
            chunk = chunks.get(timeout=timeout)
        except queue.Empty:
            break
        if not chunk:
            chunks.put(b"")  # stays ended
            break
        got += chunk
    got, proc._left = got[:n], got[n:]
    return got


def restore_headsets() -> None:
    """Put every headset this process switched to call mode back where it was."""
    while _RESTORE:
        address, profile = _RESTORE.popitem()
        try:
            bt_set_profile(address, (profile,))
        except Exception:  # noqa: BLE001 - nothing more can be done at exit
            pass


class Utterance:
    """The audio of the turn being recorded.

    Until speech starts only the last few frames are kept (the pre-roll, so the first word is not
    clipped). Once speech has started everything is kept, through pauses, until the turn is taken.
    A second "speech started" in the same turn, after a pause, must NOT start over.
    """

    def __init__(self) -> None:
        self.pre: deque[np.ndarray] = deque(maxlen=PRE_ROLL)
        self.frames: list[np.ndarray] = []
        self.recording = False

    def push(self, frame: np.ndarray, started: bool) -> None:
        if self.recording:
            self.frames.append(frame)
            return
        self.pre.append(frame)
        if started:
            self.recording = True
            self.frames = list(self.pre)
            self.pre.clear()

    def take(self) -> np.ndarray:
        frames = self.frames
        self.frames, self.recording = [], False
        self.pre.clear()
        return np.concatenate(frames) if frames else np.zeros(0, dtype=np.float32)

    @property
    def seconds(self) -> float:
        return len(self.frames) * FRAME / RATE


class WakeWord:
    """The wake phrase, heard by a tiny model that runs on the live stream and nothing else.

    openWakeWord's "hey jarvis" (Apache-2.0 code; the model is licensed for non-commercial use).
    While only this runs, nothing is recorded, kept or transcribed: audio goes through the model
    and is dropped. "Hey Siri" is Apple's phrase and there is no open model for it.
    """

    phrase = "hey jarvis"
    CHUNK = 1280  # 80 ms at 16 kHz: what the model takes at a time
    THRESHOLD = float(os.environ.get("PHANTOM_VOICE_WAKE_THRESHOLD", "0.55"))
    HITS = 2  # chunks in a row above the threshold: one blip is not a call...
    FIRE_NOW = 0.65  # ...unless it is a clear one: a quick "hey jarvis", or just "jarvis", can peak for a single chunk

    def __init__(self) -> None:
        import warnings

        warnings.filterwarnings("ignore")  # onnxruntime warns that there is no GPU provider
        import openwakeword
        from openwakeword.model import Model

        self.path = Path(openwakeword.__file__).parent / "resources" / "models" / "hey_jarvis_v0.1.onnx"
        # Your own "hey jarvis" (wake_verifier.py, trained on your recordings) may also wake her: for accents the stock
        # model scores low. Absent or broken: only the stock model, as before.
        try:
            from wake_verifier import Verifier
        except ImportError:
            try:
                from phantom_voice.wake_verifier import Verifier
            except ImportError:
                Verifier = None  # noqa: N806
        self.verifier = Verifier.load() if Verifier is not None else None
        self.model = self._make()
        self._spare = None  # a fresh model, built ahead of time in the background (loading takes about 150 ms)
        self._spare_lock = threading.Lock()
        self._prepare()
        self.buf = np.zeros(0, dtype=np.int16)
        self.hits = 0
        self.vhits = 0  # chunks in a row your own verifier accepted
        self.since = 0  # chunks fed since the last reset (the verifier is not trusted while the model warms up)
        self.verifier_warmup = 10
        self.debug = os.environ.get("PHANTOM_VOICE_WAKE_DEBUG") == "1"
        self._peak, self._sumsq, self._n, self._t = 0.0, 0.0, 0, time.monotonic()

    def _make(self):
        from openwakeword.model import Model

        return Model(wakeword_model_paths=[str(self.path)])

    def _prepare(self) -> None:
        """Build the next fresh model in the background, so that a reset never loads one on the microphone thread."""

        def build() -> None:
            try:
                fresh = self._make()
                with self._spare_lock:
                    self._spare = fresh
            except Exception:  # noqa: BLE001 - reset() falls back to building one itself
                pass

        threading.Thread(target=build, name="wake-spare", daemon=True).start()

    def flush(self) -> None:
        """Drop audio waiting to be analysed. Cheap."""
        self.buf = np.zeros(0, dtype=np.int16)
        self.hits = 0
        self.vhits = 0

    def reset(self) -> None:
        """Forget everything heard so far, ready for a new call.

        The library's own reset() clears only its prediction buffer, not the audio, spectrogram and embedding
        buffers that hold the last phrase. While a conversation runs the model is not fed, so that phrase stays in
        its memory, and the moment listening resumes it fires on its own echo. A fresh model has no memory.
        """
        self.flush()
        self.since = 0
        with self._spare_lock:
            fresh, self._spare = self._spare, None
        self.model = fresh if fresh is not None else self._make()  # the spare is normally ready: no stall
        self._prepare()

    def feed(self, frame: np.ndarray) -> float | None:
        """Hand over audio. Returns the score when the phrase was just heard."""
        self.buf = np.concatenate([self.buf, (np.clip(frame, -1.0, 1.0) * 32767).astype(np.int16)])
        if self.debug:
            self._sumsq += float(np.sum(np.square(frame)))
            self._n += len(frame)
        found = None
        while len(self.buf) >= self.CHUNK:
            chunk, self.buf = self.buf[: self.CHUNK], self.buf[self.CHUNK :]
            score = max(self.model.predict(chunk).values())
            self.since += 1
            accepted = score >= self.THRESHOLD
            if self.verifier is not None and self.since > self.verifier_warmup:
                # Your own "hey jarvis": a chunk counts when the stock model OR the verifier accepts it, and HITS such
                # chunks in a row fire (so neither detector resets the other's run). Not while the model's memory is
                # still empty after a reset.
                try:
                    accepted = accepted or self.verifier.prob(self.model) >= self.verifier.threshold
                except Exception:  # noqa: BLE001 - never let it stop the listening
                    pass
            self._peak = max(self._peak, score)
            self.hits = self.hits + 1 if accepted else 0
            if self.hits >= self.HITS or score >= self.FIRE_NOW:
                found, self.hits = float(max(score, self.THRESHOLD if accepted else 0.0)), 0
        if self.debug and time.monotonic() - self._t >= 1.0:
            rms = (self._sumsq / max(1, self._n)) ** 0.5
            print(f"[wake] best score {self._peak:.2f} (needs {self.THRESHOLD}) | mic {20 * np.log10(max(rms, 1e-6)):.0f} dBFS", file=sys.stderr, flush=True)
            self._peak, self._sumsq, self._n, self._t = 0.0, 0.0, 0, time.monotonic()
        return found


# A leading wake phrase is not part of the question.
WAKE_PREFIX = re.compile(r"^\s*(?:hey|hi|ok|okay)?[\s,.!?]*jarvis[\s,.!?:;-]*", re.IGNORECASE)


class Listener:
    """Reads the microphone, finds speech, and keeps the recording of the current turn."""

    def __init__(self, vad: StreamVAD, recogniser: Recogniser, speaker: Speaker | None, wake: WakeWord | None = None) -> None:
        self.vad, self.rec, self.speaker, self.wake = vad, recogniser, speaker, wake
        self.mode = "talk"  # "wake": only the wake phrase is listened for; "talk": a conversation
        self.proc: subprocess.Popen | None = None
        self.thread: threading.Thread | None = None
        self.stop_flag = threading.Event()
        self.reset_gate = threading.Event()
        self.barge_in = True  # a person can be interrupted ...
        self.barge_force = False  # ... on a headset (or when the owner insisted); on room speakers it would hear itself
        self.headset = False  # the microphone in use is a headset's
        self.echo_wanted = False  # the owner is on room speakers and wants the echo taken out
        self.source: str | None = None
        self.skip_frames = 0  # frames to drop at the start (the pop after a headset changes mode)
        self.address: str | None = None  # the Bluetooth headset in use, if that is the microphone
        self.lock = threading.Lock()
        self.utt = Utterance()

    def recheck(self) -> None:
        """While waiting for the wake phrase: open the microphone if there was none (at login PipeWire or the headset
        may not be ready yet), or move to a better one that has appeared (a headset connected later)."""
        if os.environ.get("PHANTOM_VOICE_TEST_AUDIO") or self.wake is None:
            return
        alive = bool(self.thread and self.thread.is_alive())
        if alive and self.mode != "wake":
            return  # never in the middle of a conversation
        picked = pick_source()
        if not picked:
            return
        if not alive:
            self.start("wake")
        elif picked[0] != self.source and rank_source(picked[0]) < rank_source(self.source or ""):
            emit(event="source_changed", name=picked[0])
            self.stop()
            if self.thread and self.thread.is_alive():
                self.thread.join(timeout=4)
            if not (self.thread and self.thread.is_alive()):  # else the next look starts it
                self.start("wake")

    def start(self, mode: str = "talk") -> None:
        if mode == "wake" and self.wake is None:
            emit(event="error", message="the wake word engine is not installed")  # never fall into talk mode by accident
            return
        if self.thread and self.thread.is_alive():
            # The microphone is already open: only change what is listened for. No restart, no delay.
            self.set_mode(mode)
            return
        self.mode = mode
        t0 = time.monotonic()
        timing: dict[str, int] = {}
        # Look again each time: a headset may have connected since the last time.
        picked = ("test-file", "test audio") if os.environ.get("PHANTOM_VOICE_TEST_AUDIO") else pick_source()
        timing["pick_ms"] = int((time.monotonic() - t0) * 1000)
        if not picked:
            emit(event="error", message="no microphone found")
            return
        self.source = picked[0]
        self.headset = rank_source(picked[0]) <= 1  # a Bluetooth or USB headset: its voice cannot reach the microphone
        if not self.headset and self.echo_wanted and not os.environ.get("PHANTOM_VOICE_TEST_AUDIO"):
            # Room speakers: take its own voice out of the microphone, so you can talk over it.
            if ECHO.start(picked[0]):
                self.source = EchoCanceller.SOURCE
                picked = (self.source, "echo-cancelled " + picked[1])
            else:
                emit(event="error", message="echo cancellation could not start; interruption stays off on speakers")
        label = picked[1]
        address = bt_address(picked[0]) if picked[0].startswith("bluez_input") else None
        self.address = address
        if address:
            # A Bluetooth headset has no microphone in music mode. Switch to call mode while listening.
            dev = bt_device(address)
            if dev and dev[1] and not dev[1].startswith("headset"):
                _RESTORE[address] = dev[1]
            t1 = time.monotonic()
            now, changed = bt_switch(address, ("headset-head-unit", "headset-head-unit-cvsd"))
            timing["profile_switch_ms"] = int((time.monotonic() - t1) * 1000)
            if now:
                # Measured: audio flows about 0.2 s after the switch, at a steady pace. It starts with a loud pop,
                # so the first 0.3 s are dropped. When the headset was already in call mode nothing is dropped.
                self.skip_frames = 10 if changed else 0
                label = f"{label} (call mode)"
            if self.speaker is not None:
                self.speaker.address = address
        elif self.speaker is not None:
            self.speaker.address = None
        emit(event="source", name=self.source, description=label)
        self.stop_flag.clear()
        self.reset_gate.set()
        with self.lock:
            self.utt = Utterance()
        proc = self._open_stream()
        timing["setup_ms"] = int((time.monotonic() - t0) * 1000)
        self.thread = threading.Thread(target=self._run, args=(proc, t0, timing), name="listener", daemon=True)
        self.thread.start()

    def can_cut_in(self) -> bool:
        """Listening while it speaks is only safe when its voice cannot reach the microphone: a headset (or an
        owner who insisted, or the file-as-microphone test mode). On room speakers it would interrupt itself."""
        return bool(self.barge_force or self.headset or ECHO.active or os.environ.get("PHANTOM_VOICE_TEST_AUDIO"))

    def _open_stream(self) -> subprocess.Popen:
        test_audio = os.environ.get("PHANTOM_VOICE_TEST_AUDIO")  # tests only: a WAV file in place of the microphone
        if test_audio:
            proc = subprocess.Popen([sys.executable, str(Path(__file__).parent / "bench" / "feed_wav.py"), test_audio], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **osdep.quiet())
            self.proc = proc
            return proc
        proc = subprocess.Popen(record_command(self.source, "32ms"), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **osdep.quiet())
        self.proc = proc
        return proc

    def _reopen(self, old: subprocess.Popen) -> subprocess.Popen:
        """The microphone went quiet: bring it back. A headset may have been switched to music mode by something else."""
        if old.poll() is None:
            old.kill()
        time.sleep(0.4)
        if self.address:
            _, changed = bt_switch(self.address, ("headset-head-unit", "headset-head-unit-cvsd"))
            time.sleep(0.5 if changed else 0.1)
            self.skip_frames = 10 if changed else 0
        return self._open_stream()

    def set_mode(self, mode: str) -> None:
        """Switch between waiting for the wake phrase and a conversation, with the microphone left open."""
        if mode == "wake" and self.wake is None:
            emit(event="error", message="the wake word engine is not installed")
            return
        with self.lock:
            self.utt.take()
        self.mode = mode
        self.reset_gate.set()  # the listener thread resets the detectors; they are only used there
        emit(event="mode", mode=mode)

    def stop(self) -> None:
        self.stop_flag.set()
        proc = self.proc
        if proc and proc.poll() is None:
            proc.kill()
        thread = self.thread
        if thread and thread is not threading.current_thread():
            thread.join(timeout=1.5)  # so a quick stop then start does not find the old reader still alive
        restore_headsets()  # give the headset back to music mode

    def finish(self, turn: int = 0) -> None:
        with self.lock:
            audio = self.utt.take()
        threading.Thread(target=self._transcribe, args=(audio, turn), daemon=True).start()

    def discard(self) -> None:
        with self.lock:
            self.utt.take()
        self.reset_gate.set()  # whatever was heard while the app was busy is not a new turn

    def _transcribe(self, audio: np.ndarray, turn: int) -> None:
        started = time.monotonic()
        try:
            text = self.rec.transcribe(audio)
        except Exception as e:  # noqa: BLE001
            emit(event="error", message=f"transcription failed: {e}")
            text = ""
        emit(event="transcript", text=text, final=True, turn=turn, ms=int((time.monotonic() - started) * 1000))

    def _run(self, proc: subprocess.Popen, t0: float = 0.0, timing: dict | None = None) -> None:
        self.vad.reset()
        gate = Gate()
        count = 0
        want = FRAME * 2
        wake_dirty = False
        onset = quiet = 0
        try:
            stalls = 0
            recoveries = 0
            while not self.stop_flag.is_set():
                raw = read_audio(proc, want)
                if len(raw) < want:
                    if self.stop_flag.is_set():
                        break
                    stalls += 1
                    gone = proc.poll() is not None
                    if gone or stalls >= 2:
                        # Nothing for a few seconds, or the recorder died: the headset's link stalled, or something
                        # switched it back to music mode. Try to bring it back before giving up.
                        if recoveries < 3:
                            recoveries += 1
                            print(time.strftime("%H:%M:%S") + f" microphone stopped; reopening ({recoveries}/3)", file=sys.stderr, flush=True)
                            proc = self._reopen(proc)
                            stalls = 0
                            continue
                        emit(event="error", message="the microphone stopped delivering audio")
                        break
                    continue
                stalls = 0
                if count > 60:
                    recoveries = 0  # steady audio again: a later loss is a new one
                if self.skip_frames > 0:
                    self.skip_frames -= 1
                    continue
                if count == 0:
                    # The microphone is live: from here on, what you say is heard.
                    info = dict(timing or {})
                    info["first_audio_ms"] = int((time.monotonic() - t0) * 1000) if t0 else 0
                    emit(event="listening", mode=self.mode, **info)
                    if self.speaker is not None and CHIME and self.mode == "talk":
                        threading.Thread(target=self.speaker.chime, daemon=True).start()
                if self.reset_gate.is_set():
                    self.reset_gate.clear()
                    gate = Gate()
                    self.vad.reset()
                    if self.wake is not None:
                        self.wake.reset()
                frame = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                count += 1
                if count % 2 == 0 and self.mode == "talk":  # about 15 a second is plenty for the orb
                    emit(event="level", level=round(level_of(frame), 3))

                playing = self.speaker is not None and self.speaker.busy()
                full_duplex = self.barge_in and self.can_cut_in()
                # With barge-in there is no echo cooldown: the first words of a question asked right after it
                # stops must not be lost. (Half duplex still waits, because a room speaker would be heard as you.)
                cooling = (not full_duplex) and self.speaker is not None and time.monotonic() - self.speaker.ended_at < ECHO_COOLDOWN_S
                speaking_now = playing or cooling
                if speaking_now and self.mode == "talk":
                    if not full_duplex:
                        # Half duplex: it does not listen to itself (a room speaker would be heard as you).
                        if gate.speaking:
                            emit(event="vad", speaking=False)  # never drop a speaking gate without saying so
                        gate = Gate()
                        onset = quiet = 0
                        with self.lock:
                            self.utt.pre.clear()
                        continue
                    if playing:
                        # Full duplex: it keeps listening while it talks, like a person does.
                        p = self.vad.prob(frame)
                        loud = p >= 0.8  # clear speech, not the room
                        if loud:
                            onset += 1
                            quiet = 0
                            if onset == 1:
                                self.speaker.duck(True)  # lower the voice at once
                        else:
                            quiet += 1
                            if onset and quiet >= CALM_FRAMES:
                                onset = 0
                                self.speaker.duck(False)  # a cough: carry on as before
                        cut_in = onset >= INTERRUPT_FRAMES
                        with self.lock:
                            self.utt.push(frame, cut_in)  # the moment it started is kept as the start of what you say
                        if cut_in:
                            info = self.speaker.interrupt()  # announces 'interrupted' itself, ahead of the speech ending
                            print(time.strftime("%H:%M:%S") + f" interrupted after: {info['spoken_text'][-60:]!r}", file=sys.stderr, flush=True)
                            gate = Gate()
                            gate.speaking = True  # speech is under way; its end will be reported as usual
                            emit(event="vad", speaking=True)
                            onset = quiet = 0
                        continue
                    # just after it stopped, with barge-in off: the echo of its own voice may still be in the room
                    if gate.speaking:
                        emit(event="vad", speaking=False)
                    gate = Gate()
                    continue

                if self.mode == "wake" and self.wake is not None:
                    # Armed: only the wake phrase is listened for. Nothing is recorded or transcribed.
                    with self.lock:
                        self.utt.pre.append(frame)  # a moment of history, so the first words after the phrase are not clipped
                    if speaking_now:
                        wake_dirty = True  # its own voice went past; start the detector afresh once that is over
                        self.wake.flush()
                        continue
                    if wake_dirty:
                        self.wake.reset()
                        wake_dirty = False
                    score = self.wake.feed(frame)
                    if score is not None:
                        with self.lock:
                            self.utt.frames, self.utt.recording = [], False
                            keep = list(self.utt.pre)[-3:]  # not the tail of the phrase itself
                            self.utt.pre.clear()
                            self.utt.pre.extend(keep)
                        self.mode = "talk"
                        gate = Gate()
                        self.vad.reset()
                        touch()
                        threading.Thread(target=warm_up, args=(self.rec, self.speaker), name="warm", daemon=True).start()
                        emit(event="wake", phrase=self.wake.phrase, score=round(score, 2))
                        print(time.strftime("%H:%M:%S") + f" wake heard (score {score:.2f})", file=sys.stderr, flush=True)
                        if self.speaker is not None and CHIME:
                            threading.Thread(target=self.speaker.chime, daemon=True).start()
                    continue

                p = self.vad.prob(frame)
                change = gate.update(p)
                if change is True and full_duplex and self.speaker is not None and self.speaker.in_reply():
                    # You started to talk in a silent gap of its reply (it was waiting for its next sentence):
                    # a person would stop, so it does too.
                    info = self.speaker.interrupt()
                    print(time.strftime("%H:%M:%S") + f" interrupted in a pause after: {info['spoken_text'][-60:]!r}", file=sys.stderr, flush=True)
                with self.lock:
                    self.utt.push(frame, change is True)
                    too_long = self.utt.recording and self.utt.seconds > MAX_RECORDING_S
                    if too_long:
                        self.utt.take()
                if change is True:
                    emit(event="vad", speaking=True)
                elif change is False:
                    emit(event="vad", speaking=False)
                if too_long:
                    emit(event="error", message="that was too long to keep; it was dropped")
        except Exception as e:  # noqa: BLE001 - the interface must hear about a dead microphone
            emit(event="error", message=f"the microphone failed: {e}")
        finally:
            if proc.poll() is None:
                proc.kill()
            if not self.stop_flag.is_set():
                # Not asked to stop and recovery did not work: the headset left, or the recorder died.
                print(time.strftime("%H:%M:%S") + " microphone lost", file=sys.stderr, flush=True)
                restore_headsets()
                emit(event="mic_lost")


# ------------------------------------------------------------------------ main


def serve() -> None:
    try:
        vad = StreamVAD()
        rec = Recogniser()
        speaker = Speaker()
    except Exception as e:  # noqa: BLE001
        emit(event="error", message=f"could not load the speech models: {e}")
        sys.exit(2)
    wake: WakeWord | None
    try:
        wake = WakeWord()
    except Exception as e:  # noqa: BLE001 - voice still works without the wake phrase
        wake = None
        emit(event="error", message=f"the wake word engine could not be loaded ({e}); the microphone button still works")
    listener = Listener(vad, rec, speaker, wake)
    # The first run of each model is slow. Pay for it now, before "ready", not during the first question.
    try:
        rec.transcribe(np.zeros(RATE, dtype=np.float32))
        for _ in speaker.engine.synth("Ready."):
            pass
    except Exception as e:  # noqa: BLE001
        emit(event="error", message=f"warm-up failed: {e}")
    import gc as _gc
    _gc.collect()
    trim_memory()  # the temporary copies made while loading the models are freed: give the pages back
    atexit.register(restore_headsets)
    threading.Thread(target=memory_guard, args=(listener, rec, speaker), name="memory-guard", daemon=True).start()
    for sig in filter(None, (signal.SIGTERM, signal.SIGINT, getattr(signal, "SIGHUP", None))):  # no SIGHUP on Windows
        signal.signal(sig, lambda *_: sys.exit(0))
    emit(event="ready", stt=STT_MODEL, voice=f"{speaker.engine_name}:{speaker.engine_label}", wake=wake.phrase if wake else None, load_ms=int((time.monotonic() - _START) * 1000))

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
            cmd = msg.get("cmd")
            if cmd == "start":
                listener.start("talk")
            elif cmd in ("arm", "rearm"):
                listener.start("wake")
            elif cmd == "recheck":
                listener.recheck()
            elif cmd == "disarm":
                listener.stop()
            elif cmd == "stop":
                listener.stop()
            elif cmd == "finish":
                listener.finish(int(msg.get("turn", 0)))
            elif cmd == "discard":
                listener.discard()
            elif cmd == "speak":
                text = str(msg.get("text", "")).strip()
                if text:
                    mood = msg.get("mood")
                    speaker.say(int(msg.get("id", 0)), text[:1500], float(msg.get("speed", 1.0)), float(msg.get("pitch", 1.0)),
                                mood if isinstance(mood, str) else None, str(msg.get("style", "expressive")))
            elif cmd == "speak_end":
                speaker.end(int(msg.get("id", 0)))
            elif cmd == "stop_speaking":
                speaker.stop()
            elif cmd == "echo_cancel":
                listener.echo_wanted = bool(msg.get("on"))
                if not listener.echo_wanted:
                    ECHO.stop()
            elif cmd == "barge_in":
                listener.barge_in = bool(msg.get("on"))
                listener.barge_force = bool(msg.get("force", False))
            elif cmd == "quit":
                break
        except Exception as e:  # noqa: BLE001 - one bad command must not kill the worker
            emit(event="error", message=f"bad command: {e}")
    listener.stop()
    speaker.stop()
    ECHO.stop()


def selftest() -> int:
    """Say a sentence, hear it back through the voice detector and the recogniser."""
    ok = True

    def check(name: str, good: bool, detail: str = "") -> None:
        nonlocal ok
        ok = ok and good
        print(f"{'ok  ' if good else 'FAIL'} {name} {detail}")

    t = time.monotonic()
    vad, rec, speaker = StreamVAD(), Recogniser(), Speaker()
    check("models load", True, f"({time.monotonic() - t:.1f}s)")

    phrase = "Run binwalk on the image and look for a hidden zip archive."
    t = time.monotonic()
    chunks = list(speaker.engine.synth(phrase))
    pcm = np.concatenate(chunks).astype(np.float32)
    check("text to speech", pcm.size > speaker.rate, f"({speaker.engine.name} {speaker.engine.label}: {pcm.size / speaker.rate:.1f}s of audio in {time.monotonic() - t:.1f}s)")

    audio = np.interp(np.linspace(0, len(pcm), int(len(pcm) * RATE / speaker.rate), endpoint=False), np.arange(len(pcm)), pcm).astype(np.float32)
    silence = np.zeros(RATE, dtype=np.float32)
    stream = np.concatenate([silence, audio, silence])

    gate, events = Gate(), []
    for i in range(0, len(stream) - FRAME + 1, FRAME):
        change = gate.update(vad.prob(stream[i : i + FRAME]))
        if change is not None:
            events.append((change, i / RATE))
    started = [e for e in events if e[0]]
    stopped = [e for e in events if not e[0]]
    check("voice activity: speech found", len(started) >= 1 and len(stopped) >= 1, f"{events}")
    check("voice activity: starts after the silence", bool(started) and started[0][1] >= 0.9, "")

    t = time.monotonic()
    text = rec.transcribe(stream)
    took = time.monotonic() - t
    low = text.lower()
    check("speech to text", all(w in low for w in ("binwalk", "zip")), f"-> {text!r} ({took:.1f}s)")
    check("silence is not invented into words", rec.transcribe(np.zeros(RATE * 2, dtype=np.float32)) == "")
    # The wake phrase: it must fire on "hey jarvis" and stay quiet on ordinary speech.
    try:
        ww = WakeWord()

        def wake_score(text: str) -> float:
            speech = np.concatenate(list(speaker.engine.synth(text))).astype(np.float32)
            a16 = np.interp(np.linspace(0, len(speech), int(len(speech) * RATE / speaker.rate), endpoint=False), np.arange(len(speech)), speech)
            audio16 = np.concatenate([np.zeros(RATE), a16, np.zeros(RATE)]).astype(np.float32)
            ww.reset()
            best = 0.0
            for i in range(0, len(audio16) - FRAME + 1, FRAME):
                got = ww.feed(audio16[i : i + FRAME])
                best = max(best, got or 0.0)
            return best

        check("wake phrase: 'hey jarvis' is heard", wake_score("Hey Jarvis, where do I start?") >= WakeWord.THRESHOLD)
        check("wake phrase: ordinary speech is not", wake_score("Run binwalk on the file and look for a hidden zip archive.") == 0.0)
    except Exception as e:  # noqa: BLE001
        check("wake phrase engine loads", False, f"({e})")
    check("a leading 'hey jarvis' is not part of the question", WAKE_PREFIX.sub("", "Hey Jarvis, where do I start?") == "where do I start?" and WAKE_PREFIX.sub("", "Jarvis. Run it") == "Run it" and WAKE_PREFIX.sub("", "Tell Jarvis hi") == "Tell Jarvis hi")

    # A broken Kokoro must fall back to Piper, never to silence.
    real = KokoroEngine.__init__
    KokoroEngine.__init__ = lambda self: (_ for _ in ()).throw(RuntimeError("model missing"))  # type: ignore[method-assign]
    try:
        sink_out = sys.stdout
        import io

        sys.stdout = io.StringIO()  # the fallback reports itself as an event; keep the test output clean
        fallback = load_engine() if TTS_ENGINE == "kokoro" else None
        sys.stdout = sink_out
        check("falls back to Piper when Kokoro cannot load", fallback is None or fallback.name == "piper", f"({fallback.name if fallback else 'n/a'})")
    finally:
        KokoroEngine.__init__ = real  # type: ignore[method-assign]

    # A pause inside a sentence must not throw away what was said before it.
    u = Utterance()
    frame = lambda v: np.full(FRAME, v, dtype=np.float32)  # noqa: E731
    for _ in range(5):
        u.push(frame(0.0), False)  # quiet before speech: the pre-roll
    u.push(frame(1.0), True)  # speech starts
    for _ in range(10):
        u.push(frame(1.0), False)  # speaking
    for _ in range(8):
        u.push(frame(0.0), False)  # a pause
    u.push(frame(1.0), True)  # speech starts again after the pause
    got = u.take()
    check("a pause in a sentence keeps the words before it", got.size == 25 * FRAME and got[0] == 0.0 and got[-1] == 1.0, f"({got.size // FRAME} frames, expected 25)")
    check("taking a turn empties the recording", u.take().size == 0 and not u.recording)
    names = ["alsa_input.pci-0000_00_1f.3.analog-stereo", "bluez_input.AA_BB_CC.0", "alsa_input.usb-Cam-00.mono"]
    check("microphone choice: headset, then usb, then built-in", [n for _, n in sorted((rank_source(n), n) for n in names)] == [names[1], names[2], names[0]])
    print("PASS" if ok else "FAILED")
    return 0 if ok else 1


def mic_check(seconds: float) -> int:
    picked = pick_source()
    print("source:", picked)
    if not picked:
        return 1
    source = picked[0]
    proc = subprocess.Popen(record_command(source), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **osdep.quiet())
    levels = []
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        raw = proc.stdout.read(FRAME * 2)
        if len(raw) < FRAME * 2:
            break
        levels.append(level_of(np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0))
    proc.kill()
    if not levels:
        print("no audio arrived")
        return 1
    print(f"frames={len(levels)} level min={min(levels):.2f} mean={sum(levels) / len(levels):.2f} max={max(levels):.2f}")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--selftest", action="store_true", help="check the whole chain without a microphone")
    ap.add_argument("--mic-check", type=float, metavar="SECONDS", help="listen for a few seconds and print the levels")
    args = ap.parse_args()
    if args.selftest:
        sys.exit(selftest())
    if args.mic_check:
        sys.exit(mic_check(args.mic_check))
    serve()
