#!/usr/bin/env python3
"""The old (classic) and new (expressive) voice side by side: the same six replies in both, saved as WAV files.
Nothing is played and no setting is changed.

    ~/.local/opt/ctfdeck-voice/bin/python phantom_voice/bench/compare_voices.py ~/Music/phantom-voice-compare

Each reply goes the way the app sends it: split into sentences by the same splitter, the new voice with Claude's
mood tags, the old one with the mood guessed from the words; then each voice's own pace and pitch for that mood.
Files: 1-old-upbeat.wav, 1-new-upbeat.wav, ... and all-old.wav, all-new.wav.
"""
from __future__ import annotations

import sys
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import worker  # noqa: E402
from phantom_voice.app import mood_tone, sentence_mood  # noqa: E402
from phantom_voice.text import Sentences  # noqa: E402

# (name, the reply as the expressive voice's prompt makes Claude write it). The old voice gets it without tags.
REPLIES = [
    ("upbeat", "[upbeat] Hey, good morning! [upbeat] Oh, it's great to hear from you, what are we doing today?"),
    ("calm", "[calm] A rainbow appears when sunlight passes through raindrops. [calm] Each drop bends the light and "
             "splits it into its colours, a bit like a tiny prism."),
    ("curious", "[curious] Hmm, so you want to learn the guitar? [curious] Have you played any instrument before, "
                "or would this be your very first?"),
    ("sorry", "[sorry] I'm really sorry, I couldn't find that article anywhere. [sorry] It may have been taken down."),
    ("careful", "[careful] Be careful with that command, it deletes everything in the folder. [careful] Make sure "
                "you have a backup before you run it."),
    ("technical", "[calm] A hash table stores each key in a slot chosen by a hash function, so finding it again "
                  "takes about the same time however many keys there are. [calm] When two keys land in the same "
                  "slot, the table either chains them in a small list or probes for the next free slot. [careful] "
                  "If it gets too full, lookups slow down, so it grows and moves every key once it passes a load "
                  "factor of about three quarters. [upbeat] That's why Python dictionaries stay fast even with "
                  "millions of entries!"),
]
GAP = 0.35  # seconds between sentences, about what the player leaves
PAUSE = 1.0  # seconds between replies in all-*.wav


def sentences(reply: str, voice: str) -> list[tuple[str, str]]:
    """(mood, text) per sentence, as the app would decide them for that voice."""
    s = Sentences()
    pieces = s.feed_tagged(reply) + s.flush_tagged()
    return [(sentence_mood(tag if voice == "expressive" else None, text), text) for tag, text in pieces]


def say(eng, reply: str, voice: str) -> np.ndarray:
    out = []
    for mood, text in sentences(reply, voice):
        pace, pitch = mood_tone(voice, mood)
        out += list(eng.synth(text, pace, pitch, mood, voice)) + [np.zeros(int(GAP * eng.rate), np.float32)]
    return np.concatenate(out[:-1])


def save(path: Path, x: np.ndarray, rate: int) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype(np.int16).tobytes())


def main() -> int:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "phantom-voice-compare").expanduser()
    out.mkdir(parents=True, exist_ok=True)
    eng = worker.KokoroEngine()
    print("pitch inside the model (new voice):", eng.pitch_inside)
    every = {"old": [], "new": []}
    for i, (name, reply) in enumerate(REPLIES, 1):
        for label, voice in (("old", "classic"), ("new", "expressive")):
            x = say(eng, reply, voice)
            save(out / f"{i}-{label}-{name}.wav", x, eng.rate)
            every[label] += [x, np.zeros(int(PAUSE * eng.rate), np.float32)]
            print(f"{i}-{label}-{name}.wav  {len(x) / eng.rate:5.1f} s  "
                  + " | ".join(m for m, _ in sentences(reply, voice)))
    for label, parts in every.items():
        save(out / f"all-{label}.wav", np.concatenate(parts[:-1]), eng.rate)
    print("files in", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
