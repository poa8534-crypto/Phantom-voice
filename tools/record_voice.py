#!/home/akshu/.local/opt/ctfdeck-voice/bin/python
"""Record YOUR voice, here, on this computer, for two things:

  wake    ~150 short clips: "hey jarvis" the way you really say it (soft R, fast, slow, quiet, far away ...) and clips that
          must NOT wake her. Then it trains your own wake-word verifier (phantom_voice/wake_verifier.py).
  speech  sentences read aloud, saved with their text, for training a small voice model later (speech-to-text tuning).

Nothing is uploaded or shared: clips go to ~/.local/share/phantom-voice/voice (only you can open it).

    tools/record_voice.py wake        # about 12 minutes; resumes where it stopped
    tools/record_voice.py speech      # as long as you like (Ctrl+C to stop; run again to carry on)
    tools/record_voice.py train       # train the wake verifier from the clips (wake does this at its end)
    tools/record_voice.py status

Stop Phantom Voice first (she would wake to your own "hey jarvis" and talk over you); the tool tells you how.
Run it in a normal terminal window, in a quiet room, with the headset you normally use.
"""
import argparse
import json
import random
import subprocess
import sys
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "phantom_voice"))
import wake_verifier as wv  # noqa: E402

RATE = 16000
FRAME = 320  # 20 ms
SPEECH = wv.DATA / "speech"

# ---- what to say -----------------------------------------------------------------------------------------------------
WAKE_STYLES = [  # (how many, how to say it)
    (10, 'normal, like you really call her'),
    (8, 'fast, almost one word'),
    (8, 'slow and drawn out'),
    (8, 'quiet, like at night'),
    (8, 'louder, across the room'),
    (8, 'leaning back from the mic, a bit far away'),
    (12, 'in YOUR own accent, as relaxed as you like (soft or dropped R is exactly what I need)'),
    (6, 'tired or sleepy voice'),
    (6, 'excited voice'),
    (6, 'just "Jarvis" on its own'),
    (10, 'with a command after it, e.g. "hey jarvis, open firefox" (say anything)'),
]
NEGATIVE_WORDS = [  # sound-alikes and everyday speech that must NOT wake her
    "hey service", "hey Travis", "hey Harvey", "hey Jarvik", "okay Google", "hey Siri", "hey Alexa", "Java is a language", "hey there",
    "hey Garvis", "hey Darius", "hey Marvin", "jar of jam", "hey Jarred", "have a nice day", "hey buddy", "that's marvelous",
    "she served the dinner", "nervous", "I have to go to the market", "can you hear me", "good morning everyone", "hey guys",
    "the car is parked outside", "turn on the lights", "what time is it", "play some music", "my name is not Jarvis",
    "Harvard University", "calling a service", "garbage", "heart of the matter", "hey Gervais", "hey Chelsea", "yeah okay",
]
NEGATIVE_NOISE = [  # (seconds, what to do)
    (4, "stay quiet: just room noise"), (4, "stay quiet: just room noise"), (4, "stay quiet: just room noise"),
    (4, "type on the keyboard"), (4, "type on the keyboard"), (3, "clap your hands twice"), (3, "cough or clear your throat"),
    (4, "tap the desk"), (4, "rustle some paper"), (4, "hum a tune"), (4, "laugh"), (4, "stay quiet: just room noise"),
]
READ_FOR_NEGATIVES = 40  # sentences read normally also count as "not the wake phrase"


def sentences(n: int = 400) -> list[str]:
    rng = random.Random(7)
    apps = ["Firefox", "Chrome", "the terminal", "the file manager", "Obsidian", "WhatsApp", "the calculator", "VS Code", "Burp Suite", "Wireshark"]
    things = ["the weather in Bangalore", "how a buffer overflow works", "the capital of Australia", "what a hash function is", "how far the moon is",
              "the difference between TCP and UDP", "how to read a hex dump", "what base sixty four encoding is", "who invented the telephone",
              "how to solve a Caesar cipher", "what SQL injection is", "the speed of light", "how a rainbow forms", "what port eighty is for"]
    verbs = ["Open", "Close", "Switch to", "Show me", "Find", "Highlight", "Look at", "Start", "Launch"]
    asks = ["Can you tell me", "Could you explain", "I want to know", "Please tell me", "Do you know", "What do you think about", "Quickly explain"]
    base = [
        "Can you see my screen?", "What's on my screen right now?", "Highlight the window you are looking at.", "Go away for now.",
        "Turn yourself off.", "Remember that my exam is on Friday.", "What do you remember about me?", "Read the report to me.",
        "Run the benchmark.", "Volume up a little.", "Lower the volume to thirty percent.", "Take a screenshot.", "Lock the screen.",
        "Talk a bit faster.", "Use the old voice.", "What is the temperature of my GPU?", "Is there an error on my screen?", "Summarize my terminal.",
        "The quick brown fox jumps over the lazy dog.", "Pack my box with five dozen liquor jugs.", "She sells seashells by the seashore.",
        "Four score and seven years ago our fathers brought forth a new nation.", "I would like a cup of tea and two biscuits, please.",
        "The flag is hidden in the last line of the file.", "Try decoding it from base sixty four first.", "Scan the host for open ports.",
        "That looks like a ROT thirteen cipher.", "Check the headers of the request.", "The password is not in the page source.",
        "Thank you, that was really helpful.", "Sorry, I didn't catch that, say it again.", "Never mind, I found it myself.",
    ]
    tasks = ["call my brother", "submit the report", "buy some milk", "check the logs", "push the code", "water the plants", "book the tickets",
             "email the team", "back up the laptop", "read chapter four"]
    names = ["Akshay", "Priya", "Rahul", "Anjali", "Vikram", "Meera", "Arjun", "Sneha", "Karthik", "Divya"]
    out = list(base)
    tries = 0
    while len(set(out)) < n and tries < 20000:
        tries += 1
        kind = rng.randrange(8)
        if kind == 5:
            out.append(f"Remind me to {rng.choice(tasks)} at {rng.randrange(1, 12)} {rng.choice(['AM', 'PM'])}.")
            continue
        if kind == 6:
            out.append(f"Send a message to {rng.choice(names)} saying I will be {rng.randrange(5, 60)} minutes late.")
            continue
        if kind == 7:
            out.append(f"Spell the word {rng.choice(['network', 'payload', 'exploit', 'cipher', 'terminal', 'microphone', 'vulnerability', 'encryption', 'database', 'privilege'])}.")
            continue
        kind %= 5
        if kind == 0:
            out.append(f"{rng.choice(verbs)} {rng.choice(apps)}.")
        elif kind == 1:
            out.append(f"{rng.choice(asks)} {rng.choice(things)}?")
        elif kind == 2:
            out.append(f"Set a timer for {rng.choice(['two', 'five', 'ten', 'fifteen', 'twenty five', 'forty five'])} minutes.")
        elif kind == 3:
            out.append(f"The number is {rng.randrange(100, 99999)}, and the code is {rng.choice('ABCDEFGHJKLMNPQRSTUVWXYZ')}{rng.choice('ABCDEFGHJKLMNPQRSTUVWXYZ')}{rng.randrange(10, 99)}.")
        else:
            out.append(f"What is {rng.randrange(2, 99)} {rng.choice(['plus', 'minus', 'times'])} {rng.randrange(2, 99)}?")
    seen, uniq = set(), []
    for s in out:
        if s not in seen:
            seen.add(s)
            uniq.append(s)
    rng.shuffle(uniq)
    return uniq[:n]


# ---- recording -------------------------------------------------------------------------------------------------------
def phantom_running() -> bool:
    for p in Path("/proc").iterdir():
        if p.name.isdigit():
            try:
                c = (p / "cmdline").read_bytes()
            except OSError:
                continue
            if b"phantom_voice" in c and b"record_voice" not in c:
                return True
    return False


class Mic:
    def __init__(self, source: str | None) -> None:
        self.source = source
        self.proc = subprocess.Popen(
            ["pw-record", *(["--target", source] if source else []), "--rate", str(RATE), "--channels", "1", "--format", "s16", "--latency", "32ms", "-"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)

    def frame(self) -> np.ndarray:
        raw = b""
        while len(raw) < FRAME * 2:
            more = self.proc.stdout.read(FRAME * 2 - len(raw))
            if not more:
                raise SystemExit("The microphone stopped delivering audio.")
            raw += more
        return np.frombuffer(raw, dtype=np.int16)

    def drain(self, seconds: float) -> None:
        for _ in range(int(seconds * RATE / FRAME)):
            self.frame()

    def noise_floor(self) -> float:
        rms = [float(np.sqrt(np.mean(self.frame().astype(np.float64) ** 2))) for _ in range(int(0.8 * RATE / FRAME))]
        return float(np.percentile(rms, 75))

    def record_phrase(self, floor: float, wait: float, tail: float, longest: float) -> np.ndarray | None:
        """Wait for you to start (up to `wait` s), record until `tail` s of quiet, at most `longest` s. None: you never spoke."""
        gate = max(floor * 3.0, 220.0)
        pre: list[np.ndarray] = []
        frames: list[np.ndarray] = []
        started = quiet = 0
        t0 = time.monotonic()
        while True:
            f = self.frame()
            loud = float(np.sqrt(np.mean(f.astype(np.float64) ** 2))) >= gate
            if not started:
                pre = (pre + [f])[-int(0.35 * RATE / FRAME):]
                if loud:
                    started, frames = 1, pre + []
                elif time.monotonic() - t0 > wait:
                    return None
                continue
            frames.append(f)
            quiet = 0 if loud else quiet + 1
            if quiet * FRAME / RATE >= tail or len(frames) * FRAME / RATE >= longest:
                keep = len(frames) - max(0, quiet - int(0.3 * RATE / FRAME))  # leave 0.3 s of quiet after the last word
                return np.concatenate(frames[:keep])

    def record_for(self, seconds: float) -> np.ndarray:
        return np.concatenate([self.frame() for _ in range(int(seconds * RATE / FRAME))])

    def close(self) -> None:
        self.proc.kill()


def save(path: Path, pcm: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.astype(np.int16).tobytes())
    path.chmod(0o600)


def problem(pcm: np.ndarray | None) -> str | None:
    if pcm is None or len(pcm) < RATE * 0.25:
        return "I heard nothing: closer to the mic, or a bit louder"
    peak = int(np.abs(pcm).max())
    if peak < 500:
        return "too quiet: a little louder or closer"
    if np.mean(np.abs(pcm) > 32000) > 0.005:
        return "too loud (it clipped): a bit softer or further back"
    return None


def beep() -> None:
    print("\a", end="", flush=True)


def countdown(mic: Mic, secs: float = 1.0) -> None:
    mic.drain(secs)  # whatever the mic heard meanwhile (including the prompt being read) is thrown away


def wake_plan() -> list[tuple[str, str, str]]:
    """(folder, tag, instruction) in the order they are recorded."""
    plan = []
    for count, style in WAKE_STYLES:
        for i in range(count):
            plan.append(("positive", "".join(c for c in style.split(",")[0] if c.isalnum())[:12], f'Say "Hey Jarvis"  [{style}]'))
    for w in NEGATIVE_WORDS:
        plan.append(("negative", "word", f'Say: "{w}"'))
    for s in sentences(READ_FOR_NEGATIVES + 5)[:READ_FOR_NEGATIVES]:
        plan.append(("negative", "sentence", f"Read: {s}"))
    for secs, what in NEGATIVE_NOISE:
        plan.append(("noise", str(secs), what))
    return plan


def run_wake(mic: Mic, args) -> None:
    plan = wake_plan()
    done = {p.name for d in (wv.POSITIVE, wv.NEGATIVE) for p in d.glob("*.wav")}
    todo = [(i, item) for i, item in enumerate(plan) if f"{i:03d}_{item[1]}.wav" not in done]
    if not todo:
        print("All the wake clips are recorded already.")
    else:
        print(f"{len(todo)} clips to go ({len(plan) - len(todo)} done). Speak when the prompt shows. Ctrl+C stops; run it again to continue.\n")
    floor = mic.noise_floor()
    for n, (i, (folder, tag, text)) in enumerate(todo, 1):
        out = (wv.POSITIVE if folder == "positive" else wv.NEGATIVE) / f"{i:03d}_{tag}.wav"
        for attempt in range(4):
            print(f"[{n}/{len(todo)}] {text}")
            countdown(mic, 0.9)
            beep()
            if folder == "noise":
                pcm, bad = mic.record_for(float(tag)), None
            else:
                pcm = mic.record_phrase(floor, wait=6.0, tail=0.7, longest=5.0 if folder == "positive" else 7.0)
                bad = problem(pcm)
            if bad is None or folder == "noise":
                save(out, pcm)
                print(f"    saved ({len(pcm) / RATE:.1f} s)")
                break
            print(f"    again: {bad}")
        time.sleep(0.2)
    print("\nAll recorded.")


def run_speech(mic: Mic, args) -> None:
    SPEECH.mkdir(parents=True, exist_ok=True)
    manifest = SPEECH / "manifest.jsonl"
    done = {json.loads(l)["text"] for l in manifest.open()} if manifest.exists() else set()
    todo = [s for s in sentences(args.count) if s not in done]
    nxt = len(done) + 1
    print(f"{len(todo)} sentences to read ({len(done)} done). Read each one naturally, in your normal accent. Ctrl+C stops.\n")
    floor = mic.noise_floor()
    for n, text in enumerate(todo, 1):
        for attempt in range(3):
            print(f"[{n}/{len(todo)}]  {text}")
            countdown(mic, 0.8)
            beep()
            pcm = mic.record_phrase(floor, wait=8.0, tail=1.0, longest=20.0)
            bad = problem(pcm)
            if bad is None:
                name = f"utt_{nxt:05d}.wav"
                save(SPEECH / "wav" / name, pcm)
                with manifest.open("a") as f:
                    f.write(json.dumps({"file": f"wav/{name}", "text": text, "seconds": round(len(pcm) / RATE, 2), "accent": args.accent}) + "\n")
                manifest.chmod(0o600)
                nxt += 1
                break
            print(f"    again: {bad}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=["wake", "speech", "train", "status"])
    ap.add_argument("--source", help="microphone node name (default: the same one Phantom Voice uses)")
    ap.add_argument("--count", type=int, default=400, help="speech: how many sentences in the set")
    ap.add_argument("--accent", default="", help="speech: a free note saved with each clip, e.g. 'indian english'")
    ap.add_argument("--force", action="store_true", help="record even while Phantom Voice is running")
    args = ap.parse_args()
    if args.mode == "status":
        wv.status()
        n = len(list((SPEECH / "wav").glob("*.wav")))
        print(f"speech clips: {n} in {SPEECH}")
        return 0
    if args.mode == "train":
        wv.train()
        return 0
    if phantom_running() and not args.force:
        print("Phantom Voice is running: she would wake up to your own 'hey jarvis' and talk over you.\n"
              "Stop her first, then run this again:   ~/.local/bin/phantom-voice-stop\n(start her again afterwards: ~/.local/bin/phantom-voice-start)")
        return 1
    wv.DATA.mkdir(parents=True, exist_ok=True)
    wv.DATA.chmod(0o700)
    source = args.source
    if source is None:
        import worker
        picked = worker.pick_source()
        source = picked[0] if picked else None
        print(f"Microphone: {picked[1] if picked else 'default'}")
    mic = Mic(source)
    try:
        (run_wake if args.mode == "wake" else run_speech)(mic, args)
    except KeyboardInterrupt:
        print("\nStopped. Run the same command again to continue where you left off.")
        return 0
    finally:
        mic.close()
    if args.mode == "wake":
        print("\nTraining your wake verifier ...")
        wv.train()
    return 0


if __name__ == "__main__":
    sys.exit(main())
