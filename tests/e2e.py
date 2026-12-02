#!/usr/bin/env python3
"""The whole app, no microphone and no sound: "Hey Jarvis, what is two plus two?" is a WAV file, Claude is a script.

Checks: it wakes, hears the question, sends it (alone, with web search as the only tool), speaks the reply sentence by
sentence, never speaks the source line, and shows the source.   python tests/e2e.py
"""
import os
import re
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "phantom_voice"))
import worker  # noqa: E402

RATE = 16000
# What Claude Code prints when it starts a web search.
SEARCH_LINE = """printf '%s\\n' '{"type":"stream_event","event":{"type":"content_block_start","content_block":{"type":"tool_use","name":"WebSearch","input":{}}}}'; sleep 1"""


def voice(k, text):
    s, r = k.create(text, voice="af_bella", speed=1.0, lang="en-us")
    x = np.interp(np.linspace(0, len(s), int(len(s) * RATE / r), endpoint=False), np.arange(len(s)), s).astype(np.float32)
    return x * 10 ** (-22 / 20) / float(np.sqrt(np.mean(x**2)))


def scenario(reply: str, hang: bool = False, extra_env: dict | None = None, question: str = "What is two plus two?", search: bool = False):
    from kokoro_onnx import Kokoro
    k = Kokoro(str(worker.DATA / "kokoro" / "kokoro-v1.0.onnx"), str(worker.DATA / "kokoro" / "voices-v1.0.bin"))
    gap = np.zeros(int(1.2 * RATE), dtype=np.float32)
    audio = np.concatenate([gap, voice(k, "Hey Jarvis"), np.zeros(int(0.8 * RATE), dtype=np.float32),
                            voice(k, question), np.zeros(int(14 * RATE), dtype=np.float32)])
    audio += (np.random.default_rng(1).standard_normal(len(audio)) * 0.0004).astype(np.float32)
    tmp = Path(tempfile.mkdtemp())
    wav, fake, args_log = tmp / "in.wav", tmp / "claude", tmp / "args"
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE)
        w.writeframes((np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes())
    fake.write_text(f"""#!/bin/sh
echo "$@" > {args_log}
cat > {tmp}/prompt
{"sleep 100" if hang else ""}
{SEARCH_LINE if search else ""}
printf '%s\\n' '{{"type":"stream_event","event":{{"type":"content_block_delta","delta":{{"type":"text_delta","text":"{reply}"}}}}}}'
printf '%s\\n' '{{"type":"result","is_error":false,"result":"{reply}"}}'
""")
    fake.chmod(0o755)
    env = dict(os.environ, PHANTOM_VOICE_TEST_AUDIO=str(wav), PHANTOM_VOICE_TEST_NOPLAY="1", PHANTOM_VOICE_TEST_NOLAUNCH="1", PHANTOM_VOICE_CLAUDE=str(fake), XDG_STATE_HOME=str(tmp), **(extra_env or {}))
    py = os.environ.get("PHANTOM_VOICE_PYTHON", sys.executable)
    try:
        out = subprocess.run([py, "-m", "phantom_voice", "--no-orb"], cwd=ROOT, env=env, capture_output=True, text=True, timeout=25).stdout
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or b"").decode() if isinstance(e.stdout, bytes) else (e.stdout or "")
    print(out)
    prompt = (tmp / "prompt").read_text() if (tmp / "prompt").exists() else ""
    args = args_log.read_text() if args_log.exists() else ""
    settings = tmp / "phantom-voice" / "settings.json"
    scenario.settings = settings.read_text() if settings.exists() else ""
    return out, prompt, args


def main() -> int:
    out, prompt, args = scenario("Two plus two is four. Should I proceed?\\nSRC: https://example.org/math\\n")
    checks = {
        "woke": "wake" in out,
        "heard the question": bool(re.search(r"(two|2) plus (two|2)", out.lower())),
        "question alone is sent": bool(re.search(r"(two|2) plus (two|2)", prompt.lower())) and "Earlier" not in prompt,
        "spoke the answer": "saying: Two plus two is four" in out and "saying: Should I proceed" in out,
        "never spoke the source": "saying: SRC" not in out and "example.org" not in out.split("source:")[0].split("saying:")[-1],
        "web search is the only tool": "--tools WebSearch --allowedTools WebSearch" in args,
        "source shown": "source: https://example.org/math" in out,
    }
    # A reply that is only code has nothing to say: it must still go back to listening, then to waiting.
    code_only, _, _ = scenario("```sh\\nls -la\\n```\\n")
    checks["a reply with nothing to say does not get stuck"] = "nobody spoke; waiting for the wake phrase again" in code_only and "saying: ls" not in code_only
    # A hung answer: the watchdog cancels it and goes back to waiting, so it never listens on, unattended.
    hung, _, _ = scenario("never", hang=True, extra_env={"PHANTOM_VOICE_STUCK_AFTER": "6"})
    checks["a hung answer is given up"] = "no progress for 6 s; back to waiting" in hung
    checks["no acknowledgement without a search"] = "saying (while it works)" not in out
    # "Talk faster" is the app's own job: no question to Claude, a new pace that is kept, and a short answer.
    fast, fast_prompt, _ = scenario("never", question="Talk faster.")
    import json
    kept = json.loads(scenario.settings or "{}").get("speed", 0)
    checks["talk faster: Claude is not asked"] = fast_prompt == ""
    checks["talk faster: new pace, said and kept"] = "speed:" in fast and "saying:" in fast and kept > 1.0
    # A real web search: only then does it say it is looking.
    searched, _, _ = scenario("Rust is at 1.100.\\n", search=True)
    checks["acknowledgement when it searches"] = "saying (while it works)" in searched
    # Mood tags from the model set how each sentence sounds and are never said.
    tagged, _, _ = scenario("[upbeat] Two plus two is four! [curious] Want another one?\\n[calm] SRC: https://example.org/math\\n")
    lines = [l for l in tagged.splitlines() if "saying" in l]
    checks["mood tags are never spoken"] = (any("Two plus two is four!" in l for l in lines)
                                            and not any(t in l for l in lines for t in ("[", "upbeat", "curious", "calm")))
    checks["a tagged source is still shown"] = "source: https://example.org/math" in tagged
    # "Use the old voice" is the app's own job too: switched at once, kept, and said in the old voice.
    old_voice, old_prompt, _ = scenario("never", question="Use the old voice.")
    checks["old voice: Claude is not asked"] = old_prompt == ""
    checks["old voice: switched, said and kept"] = ("voice: classic" in old_voice and "saying: Okay, this is my old voice." in old_voice
                                                   and json.loads(scenario.settings or "{}").get("voice") == "classic")
    # "Open Firefox" is the app's own job: no question to Claude, the app started (here only logged), said in a few words.
    opened, open_prompt, _ = scenario("never", question="Open Firefox.")
    checks["open firefox: Claude is not asked"] = open_prompt == ""
    checks["open firefox: launched and said"] = ("would run: gtk-launch firefox-esr" in opened
                                                 and any("saying:" in l and "Firefox" in l for l in opened.splitlines()))
    # Anything less plain goes to Claude, which may start its reply with an ACTION line: done, and never spoken.
    acted, _, _ = scenario("ACTION: open_app firefox\\n[upbeat] Opening Firefox for you!\\n",
                           question="Open something I can browse the web with.")
    checks["ACTION line: done"] = "would run: gtk-launch firefox-esr" in acted
    checks["ACTION line: never spoken"] = ("saying: Opening Firefox for you!" in acted
                                           and not any("saying" in l and "ACTION" in l for l in acted.splitlines()))
    for name, ok in checks.items():
        print(("ok   " if ok else "FAIL ") + name)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
