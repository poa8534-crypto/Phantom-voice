#!/usr/bin/env python3
"""Tuning session for listening accuracy, measured on YOUR voice and YOUR microphone.

    python phantom_voice/bench/stt_tune.py record            # a window shows each sentence; you read it; it moves on by itself
    python phantom_voice/bench/stt_tune.py record --headless # the same, printed in the terminal
    python phantom_voice/bench/stt_tune.py score             # tries each recogniser setting and reports the word error rate
    python phantom_voice/bench/stt_tune.py forget            # delete the recordings

How it works (a redesign: the first version stalled after a few sentences and could not be scored fairly):
- ONE continuous microphone stream for the whole session. Nothing is opened and closed between sentences, and
  nothing is played through the headset, so the Bluetooth link is never asked to switch direction.
- Each sentence is shown on screen. You read it in your own voice. The same voice detector as the app decides
  when you have finished (about a second of quiet) and saves that sentence on its own. Skip and Redo are buttons.
- If the microphone stalls, it is reopened (the same recovery as the app) and the sentence is asked again.
- The audio is saved first (one WAV per sentence, plus manifest.json); scoring is a separate offline step,
  one sentence at a time, and each setting is tested on its own against a baseline.

Everything stays in ~/.local/share/phantom-voice/tuning/ and nothing is sent anywhere.
"""

from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import sys
import time
import wave
from collections import deque
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import worker  # noqa: E402

FOLDER = Path(os.environ.get("PHANTOM_VOICE_TUNING_DIR", worker.DATA / "tuning"))
CLIPS = FOLDER / "clips"
MANIFEST = FOLDER / "manifest.json"

SENTENCES = [
    "Where should I start with this image?",
    "Run binwalk on the file and look for a hidden zip archive.",
    "Check the strings output for anything that looks like a flag.",
    "Open the pcap in tshark and follow the first TCP stream.",
    "The server header says Apache and the port is open.",
    "Try sqlmap on the login form, but only against the target in scope.",
    "The binary is an ELF and it is not stripped.",
    "Use exiftool to read the metadata and look at the comment field.",
    "That looks like an encoded string, decode it and tell me what you see.",
    "Is the stack canary enabled, and is the binary position independent?",
    "Crack this hash with john using the rockyou wordlist.",
    "Show me the decompiled main function.",
    "No, not that one. Go back and try the other file.",
    "Okay, approve that command and run it.",
    "Stop. Never mind, I will type it myself.",
]
TOOLS = {"binwalk", "tshark", "sqlmap", "exiftool", "john", "rockyou", "pcap", "elf", "strings", "stack", "canary", "decompiled"}

END_SILENCE_FRAMES = 31  # about 1 s of quiet after speech: that sentence is finished
MIN_SPEECH_S = 0.6  # shorter than this is a click or a cough
MAX_SENTENCE_S = 20.0
SESSION_LIMIT_S = 900  # a whole session should take a few minutes; stop at 15


# ----------------------------------------------------------------------------------- scoring helpers


def words(text: str) -> list[str]:
    return re.sub(r"[^a-z0-9 ]", " ", text.lower().replace("-", " ")).split()


def edit_distance(a: list[str], b: list[str]) -> int:
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return prev[-1]


def read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0


def write_wav(path: Path, samples: np.ndarray) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(worker.RATE)
        w.writeframes((np.clip(samples, -1, 1) * 32767).astype(np.int16).tobytes())


def speech_probs(x: np.ndarray) -> np.ndarray:
    vad = worker.StreamVAD()
    return np.array([vad.prob(x[i : i + worker.FRAME]) for i in range(0, len(x) - worker.FRAME + 1, worker.FRAME)])


def trim(x: np.ndarray) -> np.ndarray:
    """From a little before the first run of speech to a little after the last, as the app's turn would be."""
    p = speech_probs(x)
    voiced = np.flatnonzero(p >= 0.5)
    if len(voiced) < 3:
        return np.zeros(0, dtype=np.float32)
    first, last = int(voiced[0]), int(voiced[-1])
    pad = 10 * worker.FRAME
    return x[max(0, first * worker.FRAME - pad) : min(len(x), (last + 1) * worker.FRAME + pad)]


def leveller(x: np.ndarray, target_db: float = -23.0, max_gain_db: float = 20.0) -> np.ndarray:
    """Scale to a steady loudness measured on the SPEECH only (the room noise between words must not count)."""
    p = speech_probs(x)
    frames = [x[i * worker.FRAME : (i + 1) * worker.FRAME] for i in np.flatnonzero(p >= 0.5)]
    if not frames:
        return x
    rms = float(np.sqrt(np.mean(np.concatenate(frames) ** 2)))
    if rms < 1e-5:
        return x
    gain = min(10 ** (target_db / 20) / rms, 10 ** (max_gain_db / 20))
    return np.clip(x * gain, -1.0, 1.0).astype(np.float32)


# ------------------------------------------------------------------------------------------ capture


class Capture:
    """One continuous microphone stream for the whole session."""

    def __init__(self) -> None:
        self.proc: subprocess.Popen | None = None
        self.source: tuple[str, str] | None = None
        self.address: str | None = None
        self.restore: str | None = None
        self.skip = 0

    def open(self) -> str:
        test = os.environ.get("PHANTOM_VOICE_TEST_AUDIO")
        self.source = ("test-file", "test audio") if test else worker.pick_source()
        if not self.source:
            raise RuntimeError("no microphone found")
        if not test and self.source[0].startswith("bluez_input"):
            self.address = worker.bt_address(self.source[0])
            dev = worker.bt_device(self.address) if self.address else None
            if dev and dev[1] and not dev[1].startswith("headset"):
                self.restore = dev[1]
            if self.address:
                _, changed = worker.bt_switch(self.address, ("headset-head-unit", "headset-head-unit-cvsd"))
                self.skip = 10 if changed else 0  # the start-up pop
                time.sleep(0.5 if changed else 0.1)
        self._start()
        # Before anything is asked of you: is audio actually arriving?
        got = worker.read_audio(self.proc, worker.FRAME * 2 * 40, timeout=3.0)
        if len(got) < worker.FRAME * 2 * 20:
            self.close()
            raise RuntimeError("the microphone is not delivering audio (is the headset connected?)")
        return self.source[1]

    def _start(self) -> None:
        test = os.environ.get("PHANTOM_VOICE_TEST_AUDIO")
        if test:
            self.proc = subprocess.Popen([sys.executable, str(Path(worker.__file__).parent / "bench" / "feed_wav.py"), test], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        else:
            self.proc = subprocess.Popen(["pw-record", "--target", self.source[0], "--rate", str(worker.RATE), "--channels", "1", "--format", "s16", "--latency", "32ms", "-"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def reopen(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()
        time.sleep(0.4)
        if self.address:
            _, changed = worker.bt_switch(self.address, ("headset-head-unit", "headset-head-unit-cvsd"))
            self.skip = 10 if changed else 0
            time.sleep(0.5 if changed else 0.1)
        self._start()

    def frames(self, status):
        """Frames of audio for as long as the stream lives, reopening it if it stalls (then yields None once)."""
        stalls = recoveries = 0
        while True:
            raw = worker.read_audio(self.proc, worker.FRAME * 2, timeout=2.0)
            if len(raw) < worker.FRAME * 2:
                stalls += 1
                if stalls >= 2 or self.proc.poll() is not None:
                    recoveries += 1
                    if recoveries > 3:
                        raise RuntimeError("the microphone stopped delivering audio")
                    status("The microphone stopped; reconnecting...")
                    self.reopen()
                    stalls = 0
                    yield None  # the caller starts the current sentence again
                continue
            stalls = 0
            if self.skip > 0:
                self.skip -= 1
                continue
            yield np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0

    def close(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()
        if self.address and self.restore:
            worker.bt_set_profile(self.address, (self.restore,))  # back to music mode, even after an error


def run_session(sentences: list[str], ui) -> list[dict]:
    """Show each sentence, wait for it to be read, save it. Returns the manifest entries."""
    CLIPS.mkdir(parents=True, exist_ok=True)
    cap = Capture()
    entries: dict[int, dict] = {}
    began = time.monotonic()
    try:
        ui.status(f"Opening the microphone... ({cap.open()})")
        vad = worker.StreamVAD()
        i = 0
        while i < len(sentences) and time.monotonic() - began < SESSION_LIMIT_S:
            ui.show(i, len(sentences), sentences[i])
            pre: deque[np.ndarray] = deque(maxlen=10)
            clip: list[np.ndarray] = []
            recording, quiet, voiced = False, 0, 0
            vad.reset()
            gate = worker.Gate()
            ui.status("Read it when you are ready.")
            for frame in cap.frames(ui.status):
                cmd = ui.poll()
                if cmd == "quit":
                    return list(entries.values())
                if cmd == "skip":
                    i += 1
                    break
                if cmd == "redo" and i > 0:
                    i -= 1
                    entries.pop(i, None)
                    break
                if frame is None:
                    clip, recording, quiet, voiced = [], False, 0, 0
                    ui.status("Reconnected. Please read it again.")
                    continue
                p = vad.prob(frame)
                change = gate.update(p)
                if not recording:
                    pre.append(frame)
                    if change is True:
                        recording, clip = True, list(pre)
                        ui.status("Listening...")
                    continue
                clip.append(frame)
                if p >= 0.5:
                    voiced += 1
                    quiet = 0
                else:
                    quiet += 1
                seconds = len(clip) * worker.FRAME / worker.RATE
                if (quiet >= END_SILENCE_FRAMES and voiced * worker.FRAME / worker.RATE >= MIN_SPEECH_S) or seconds > MAX_SENTENCE_S:
                    audio = np.concatenate(clip)
                    name = f"{i + 1:02d}.wav"
                    write_wav(CLIPS / name, audio)
                    rms = float(np.sqrt(np.mean(audio**2))) + 1e-9
                    entries[i] = {"index": i, "text": sentences[i], "file": name, "seconds": round(seconds, 1), "dbfs": round(20 * np.log10(rms), 1)}
                    ui.status(f"Got it ({seconds:.1f} s).")
                    i += 1
                    break
                if quiet >= END_SILENCE_FRAMES:  # a click, not a sentence: start over quietly
                    recording, clip, quiet, voiced = False, [], 0, 0
                    pre.clear()
            else:
                break
        ui.status("Done. Closing the microphone...")
        return list(entries.values())
    finally:
        cap.close()
        FOLDER.mkdir(parents=True, exist_ok=True)
        MANIFEST.write_text(json.dumps(sorted(entries.values(), key=lambda e: e["index"]), indent=2))


class Headless:
    def status(self, msg: str) -> None:
        print("   ", msg, flush=True)

    def show(self, i: int, n: int, text: str) -> None:
        print(f"\n[{i + 1}/{n}]  {text}", flush=True)

    def poll(self) -> str | None:
        return None


class Window:
    """A small always-on-top window with the sentence in large type and Skip, Redo and Stop buttons."""

    def __init__(self) -> None:
        import tkinter as tk

        self.q: queue.Queue[str] = queue.Queue()
        self.root = tk.Tk()
        self.root.title("Voice tuning")
        self.root.attributes("-topmost", True)
        self.root.geometry("760x330+400+300")
        self.root.configure(bg="#0a0e0d")
        self.head = tk.Label(self.root, text="", fg="#88aaaa", bg="#0a0e0d", font=("sans", 12))
        self.head.pack(pady=(16, 0))
        self.text = tk.Label(self.root, text="", fg="#e6fff5", bg="#0a0e0d", font=("sans", 22, "bold"), wraplength=700, justify="center")
        self.text.pack(expand=True, padx=24)
        self.info = tk.Label(self.root, text="", fg="#6ee7b7", bg="#0a0e0d", font=("sans", 12))
        self.info.pack(pady=(0, 8))
        row = tk.Frame(self.root, bg="#0a0e0d")
        row.pack(pady=(0, 16))
        for label, cmd in (("Redo the last one", "redo"), ("Skip this one", "skip"), ("Stop", "quit")):
            tk.Button(row, text=label, command=lambda c=cmd: self.q.put(c), padx=12, pady=4).pack(side="left", padx=6)
        self.root.protocol("WM_DELETE_WINDOW", lambda: self.q.put("quit"))

    def status(self, msg: str) -> None:
        self.info.config(text=msg)
        self.root.update()

    def show(self, i: int, n: int, text: str) -> None:
        self.head.config(text=f"Sentence {i + 1} of {n}. Read it out loud, at your normal pace.")
        self.text.config(text=text)
        self.root.update()

    def poll(self) -> str | None:
        self.root.update()
        try:
            return self.q.get_nowait()
        except queue.Empty:
            return None

    def close(self) -> None:
        try:
            self.root.destroy()
        except Exception:  # noqa: BLE001
            pass


def record(headless: bool, count: int | None) -> None:
    sentences = SENTENCES[:count] if count else SENTENCES
    ui = Headless() if headless else Window()
    try:
        entries = run_session(sentences, ui)
    except RuntimeError as e:
        ui.status(str(e))
        print("ERROR:", e)
        return
    finally:
        if not headless:
            time.sleep(1.0)
            ui.close()
    print(f"\nsaved {len(entries)} of {len(sentences)} sentences to {CLIPS}")
    print("next: python phantom_voice/bench/stt_tune.py score")


# ------------------------------------------------------------------------------------------ scoring


def score(quick: bool = False) -> None:
    from faster_whisper import WhisperModel

    if not MANIFEST.exists():
        sys.exit("no recording yet: run `stt_tune.py record` first")
    entries = json.loads(MANIFEST.read_text())
    clips = []
    for e in entries:
        audio = trim(read_wav(CLIPS / e["file"]))
        if audio.size == 0:
            print(f"  (sentence {e['index'] + 1} had no speech in it; left out)")
            continue
        clips.append((e, audio))
    if not clips:
        sys.exit("nothing to score")
    print(f"{len(clips)} sentences, {sum(len(a) for _, a in clips) / worker.RATE:.0f} s of speech")

    prompt_now = worker.PROMPT
    prompt_natural = "The student is working on a capture the flag challenge and asks about tools like binwalk, tshark, sqlmap, exiftool and john."
    hot = "binwalk tshark sqlmap exiftool john rockyou pcap ELF strings canary decompiled"
    # Each setting alone against the baseline, then the best ones together.
    configs = [
        ("baseline (what the app uses now)", dict(beam_size=1, initial_prompt=prompt_now), False),
        ("no prompt", dict(beam_size=1), False),
        ("natural-sentence prompt", dict(beam_size=1, initial_prompt=prompt_natural), False),
        ("hotwords instead of the prompt", dict(beam_size=1, hotwords=hot), False),
        ("beam size 5", dict(beam_size=5, initial_prompt=prompt_now), False),
        ("levelled (speech loudness)", dict(beam_size=1, initial_prompt=prompt_now), True),
    ]
    if not quick:
        configs.append(("beam 5 + hotwords + levelled", dict(beam_size=5, hotwords=hot), True))
    model = WhisperModel(worker.STT_MODEL, device="cpu", compute_type="int8", cpu_threads=max(2, (os.cpu_count() or 4) // 2), download_root=str(worker.DATA / "whisper"), local_files_only=True)

    print(f"\n{'setting':36} {'word errors':>11} {'tool words':>11} {'sec/sentence':>13}")
    results = []
    for label, opts, level in configs:
        errors = total = tool_hit = tool_all = 0
        spent = 0.0
        heard_lines = []
        for e, audio in clips:
            x = leveller(audio) if level else audio
            t = time.monotonic()
            segs, _ = model.transcribe(x, language="en", condition_on_previous_text=False, vad_filter=False, no_speech_threshold=0.6, **{"temperature": 0.0, **opts})
            heard = worker.WAKE_PREFIX.sub("", " ".join(s.text.strip() for s in segs).strip())
            spent += time.monotonic() - t
            ref, got = words(e["text"]), words(heard)
            errors += edit_distance(ref, got)
            total += len(ref)
            tools = [w for w in ref if w in TOOLS]
            tool_all += len(tools)
            tool_hit += sum(1 for w in tools if w in got)  # only within THIS sentence
            heard_lines.append(heard)
        wer = errors / max(1, total)
        print(f"{label:36} {100 * wer:10.1f}% {100 * tool_hit / max(1, tool_all):10.0f}% {spent / len(clips):13.2f}")
        results.append((wer, label, heard_lines))
    best = min(results, key=lambda r: r[0])
    print(f"\nlowest word errors: {best[1]} ({100 * best[0]:.1f}%)")
    print("what it heard with that setting, sentence by sentence:")
    for (e, _), line in zip(clips, best[2]):
        mark = "  " if words(e["text"]) == words(line) else "!!"
        print(f" {mark} {e['index'] + 1:2}. {line}")


def forget() -> None:
    for f in CLIPS.glob("*.wav") if CLIPS.exists() else []:
        f.unlink()
    MANIFEST.unlink(missing_ok=True)
    print("deleted the tuning recordings")


if __name__ == "__main__":
    args = sys.argv[1:]
    cmd = args[0] if args else ""
    if cmd == "record":
        count = int(args[args.index("--count") + 1]) if "--count" in args else None
        record("--headless" in args, count)
    elif cmd == "score":
        score("--quick" in args)
    elif cmd == "forget":
        forget()
    else:
        sys.exit(__doc__)
