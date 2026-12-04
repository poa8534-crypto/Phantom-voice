<div align="center">

<img src="assets/phantom-voice.png" width="96" alt="Phantom Voice icon">

# Phantom Voice

**Say "Hey Jarvis", ask anything, hear the answer.**<br>
A desktop voice assistant whose ears and mouth run on your own computer, with Claude Code as its mind.

![Linux](https://img.shields.io/badge/Linux-full-2ea44f?logo=linux&logoColor=white)
![Windows](https://img.shields.io/badge/Windows-core-0078D6)
![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![Speech](https://img.shields.io/badge/speech-on--device%2C%20CPU%20only-8957e5)
![Brain](https://img.shields.io/badge/brain-Claude%20Code-d97757)

![The orb: listening, thinking, speaking](docs/orbs.png)

*The orb: listening, thinking, speaking, with sources under the answer. Its colour follows how the sentence feels.*

</div>

## Contents

[What it does](#what-it-does) · [Inside the app](#inside-the-app) · [Architecture](#architecture) · [A turn, step by step](#a-turn-step-by-step) ·
[Models](#models) · [Backend](#backend) · [Benchmarks](#benchmarks) · [Install](#install) · [Using it](#use) ·
[Safety and privacy](#safety-and-privacy) · [Development](#development)

## What it does

| | Linux | Windows |
|---|:---:|:---:|
| Wake phrase, speech-to-text, spoken answers, all on-device | ✅ | ✅ |
| Answers from Claude, with web search and shown sources | ✅ | ✅ |
| The animated orb; Esc closes it | ✅ | ✅ |
| Remembers notes you ask it to keep; speed and voice changes | ✅ | ✅ |
| Open apps, web pages and folders; volume, music keys, lock | ✅ | ✅ |
| Close or switch apps, screenshots, exact volume | ✅ | no |
| Skip forward or back by seconds | ✅ | no |
| Other apps turn down while it talks | ✅ (PipeWire) | no |
| Look at the screen and answer about it | ✅ (X11) | no |
| Click, type and browse for you, behind an approval gate | ✅ (X11) | no |
| Named tasks (benchmark, report, solver) | ✅ | no |
| Interrupt it mid-sentence | headset, or echo canceller | headset only |

Windows support is checked on GitHub's Windows test machine only. A real microphone and speakers, the Esc key and the
real `claude.exe` have not been tried on Windows yet. See
[WINDOWS.md](WINDOWS.md).

## Inside the app

![The orb window while listening, thinking and speaking](docs/orb-states.png)

*The real orb window, rendered on a hidden screen with sample text: listening, thinking, then speaking with its source
underneath. On your desktop the background is see-through and clicks pass through it.*

## Architecture

Several small processes, each doing one job, talking in lines of JSON over pipes. A crash in the audio or the window
does not take the assistant down.

```mermaid
flowchart LR
    mic([Microphone]) --> W
    subgraph local [On your computer]
        direction LR
        W["worker.py<br/>wake word · VAD<br/>speech-to-text · text-to-speech"]
        A["app.py<br/>turn taking · routing · memory"]
        O["orb window<br/>GTK WebKit or Qt WebEngine"]
        D["desktop.py<br/>fixed list of actions"]
        G["axuse_gate.py<br/>approval gate"]
        X["axuse<br/>screen and browser control"]
        W <-- "JSON lines" --> A
        A -- "state, levels, captions" --> O
        A --> D
        G --> X
    end
    A -- "text prompt" --> C[["Claude Code<br/>claude -p"]]
    C -- "streamed reply" --> A
    C -- "computer-use tasks only" --> G
    C <--> web([Web search])
    W --> spk([Speaker])
```

| Part | File | Job |
|---|---|---|
| Conductor | `phantom_voice/app.py` | Decides when a turn starts and ends, what is a local command, what goes to Claude |
| Voice worker | `phantom_voice/worker.py` | Microphone in, speech-to-text, text-to-speech, speaker out. Decides nothing |
| Brain | `phantom_voice/brain.py` | Runs Claude Code, streams the reply, cancels it when you speak over it |
| Orb | `orb.py`, `orb_window.py`, `orb_window_win.py`, `orb-ui/` | See-through, click-through window with a canvas orb (React + Vite) |
| Desktop | `desktop.py`, `desktop_win.py` | Opens apps, pages and folders; volume, media, lock |
| Screen | `screen.py`, `highlight.py` | Lists windows, flashes a frame round one, takes the picture a question needs |
| Computer use | `computer.py`, `axuse_gate.py` | A second, restricted Claude run that can click and type |
| Memory and self commands | `commands.py` | "remember that...", "forget...", "go away", "turn yourself off" |
| Platform layer | `osdep.py`, `winaudio.py` | The differences between Linux and Windows |

## A turn, step by step

```mermaid
sequenceDiagram
    actor You
    participant W as Voice worker
    participant A as App
    participant C as Claude Code
    participant O as Orb
    You->>W: "Hey Jarvis"
    W->>A: wake (score)
    A->>O: rise, listening
    You->>W: question, then a pause
    W->>A: transcript
    alt a plain local command ("open firefox", "volume up")
        A->>A: do it at once, Claude is not asked
    else anything else
        A->>C: question plus recent turns (stdin)
        A->>O: thinking
        loop each finished sentence
            C-->>A: "[mood] sentence"
            A->>W: speak (mood, pace, pitch)
            W-->>You: audio
        end
    end
    A->>O: sink away after silence
```

```mermaid
stateDiagram-v2
    [*] --> Waiting
    Waiting --> Listening: wake phrase
    Listening --> Thinking: you pause
    Listening --> Waiting: nobody speaks (9 s)
    Thinking --> Speaking: first sentence
    Speaking --> Listening: reply finished
    Speaking --> Listening: you interrupt
    Thinking --> Waiting: no progress (60 s)
    Listening --> Waiting: "go away"
```

While waiting, audio is only scored for the wake phrase. Nothing is recorded or transcribed before it.

## Models

Every speech model runs on the **CPU**. No GPU is needed.

| Stage | Model | Runtime | Settings |
|---|---|---|---|
| Wake word | openWakeWord `hey_jarvis_v0.1` | ONNX Runtime | 80 ms chunks; threshold 0.55, two chunks in a row (or one at 0.65+) |
| Voice activity | Silero VAD v6 (shipped with faster-whisper) | ONNX Runtime, 1 thread | 32 ms frames; on 0.5, off 0.35; turn ends after 0.9 s of quiet |
| Speech-to-text | Whisper `small.en` through faster-whisper | CTranslate2, int8, 4 threads | beam 1, with a vocabulary hint for security tool names |
| Text-to-speech | Kokoro-82M, voice `af_bella` | ONNX Runtime, 4 threads | 24 kHz; patched for pitch control inside the model |
| Fallback voice | Piper `en_US-lessac-medium` | ONNX Runtime | used if Kokoro cannot load |
| Answers | Claude, through Claude Code | Anthropic's service | the model your Claude Code is set to use; not pinned by this app |

**Your own wake word (optional).** The stock detector can score some accents low. `tools/record_voice.py wake` records
your "hey jarvis" and trains a small verifier on the same features; either detector may then wake it. The clips stay
on your computer.

**Memory use.** After 120 s of waiting, the two large models (Whisper and the voice) are unloaded and loaded again when
you wake it. ONNX threads are capped and do not spin-wait, so speaking does not starve the microphone or the orb.

### Her tone of voice

Claude opens each sentence with a mood tag (`[calm]`, `[upbeat]`, `[curious]`, `[careful]`, `[sorry]`), which is never
spoken. The mood sets the orb's colour and how the sentence is said, with the same Kokoro voice:

- her timbre is kept exactly: Kokoro's 256-number style vector has a timbre half and a melody half, and only the melody
  half is mixed toward a livelier stock voice (`af_heart`);
- the pitch is moved inside the voice model, on its own predicted pitch curve (wider and higher when upbeat, narrower
  and lower when sorry, lifting at the end of a question), so formants and pace stay hers.

A tag can only change how one sentence sounds, so one that came from a web page through the answer does no harm.
Without tags, the mood is guessed from the words. See `phantom_voice/prosody.py`.

Say "use the old voice" or "use the new voice" to compare the earlier `classic` voice with the default `expressive`
one. The choice is kept in `settings.json`.

## Backend

There is no server of its own and no API key in this project. Each question starts the Claude Code command-line
program, signed in with your account:

```
claude -p --safe-mode --tools WebSearch --allowedTools WebSearch --strict-mcp-config
       --no-session-persistence --system-prompt <voice persona and rules>
       --output-format stream-json --verbose --include-partial-messages
```

- The prompt goes in on standard input: your notes, the recent turns (up to 24, older ones shortened) and the question.
- The reply is streamed, so speech starts at the first finished sentence.
- It runs in an empty temporary folder, with web search as its only tool.
- Speaking over it kills the whole process tree.

The reply may carry control lines that are never spoken:

| Line | Meaning |
|---|---|
| `[mood]` | How to say this sentence |
| `ACTION: ...` | One of a fixed list of desktop actions, only at the very start of a reply and never after a search |
| `SPEED: 1.2` | Change the speaking pace |
| `SRC: https://...` | A source: shown under the orb, never read aloud |

The app and the voice worker speak one JSON object per line: `arm`, `start`, `speak`, `stop_speaking` going in;
`wake`, `vad`, `level`, `transcript`, `speech_end` coming out. The full protocol is at the top of `worker.py`.

## Controlling the desktop

Said as the whole sentence, these are done at once, without asking Claude: "open firefox", "launch burp suite",
"open a terminal", "open the file manager", "open my downloads folder", "open youtube.com", "close firefox",
"switch to the terminal", "volume up", "volume down", "mute", "volume 50 percent", "pause", "play", "next track",
"previous track", "forward it", "go back 10 seconds", "take a screenshot", "lock the screen". Apps are found by name in the menu (on Linux the `.desktop`
files, by name, generic name and keywords: "burp" is Burp Suite, "browser", "terminal" and "file manager" are your
default ones; on Windows the Start menu). An app that is not installed is said so, with the closest name. A question
that only mentions an app ("how do I open a port in firefox?") goes to Claude; the cases are in
`tests/desktop_cases.json`.

Anything less plain ("open something I can edit code in", "put on some music") goes to Claude, which can start its
reply with `ACTION:` lines from a fixed list: `open_app`, `open_url` (http/https only), `open_folder` (inside your
home folder), `close_app`, `focus_app`, `volume`, `media`, `screenshot`, `lock_screen`. At most three are done per
reply, and only from the very start of it, before any web search, so text from a web page can never trigger one. There
is no way to run a command, delete files, kill a program, or shut down. Each action is written to the log.

Linux uses `gtk-launch`, `exo-open`/`xdg-open`, `wpctl`, `xfce4-screenshooter` and `xflock4`. Optional: `wmctrl`
(closes windows cleanly; without it `xdotool` is used) and `playerctl` (without it, players are reached over D-Bus):
`sudo apt install wmctrl playerctl`.

## Hearing it over your music

When something else is playing (music, a video, the far end of a call), it is not paused. Each other app's stream is
turned down for the length of the reply, more on the right than the left, and the voice is played in the right ear, so
your ear can separate the two. On a mono link they are only turned down. Only per-stream volume changes, never the
system volume, and the original values are written to a file first so that a crash cannot leave your music quiet.
`PHANTOM_VOICE_FOCUS=0` turns this off. See `phantom_voice/focus.py`.

Seeking ("go back 10 seconds") goes through `playerctl`, or through MPRIS over D-Bus without it.

## Seeing the screen

"Can you see my Chrome?" flashes a yellow frame round the window it means. For a question about something visible
("what does this error say?") it takes a picture of that window or of the screen, lets Claude read that one file, and
deletes it when the answer is done. During this run `Read` of that file is the only tool, so nothing written on the
screen can send it elsewhere.

## Computer use

Asked to act on the screen ("click the play button", "scroll down", "fill in this form"), it hands the request to a
second Claude Code run whose only tools are [axuse](https://github.com/ctoldigital/axuse) (audited copy in
`~/.local/opt/axuse`, see [docs/AXUSE_AUDIT.md](docs/AXUSE_AUDIT.md)). The words alone decide which run gets the
request, so plain questions stay as fast as before.

```mermaid
flowchart LR
    q["'click the blue button'"] --> r{"screen task?<br/>decided locally"}
    r -- no --> fast["normal Claude run<br/>web search only"]
    r -- yes --> second["restricted Claude run<br/>axuse tools only"]
    second --> gate{"gate"}
    gate -- allowed --> act["click, type, read"]
    gate -- "send, buy, delete,<br/>password, settings" --> ask["'Should I go ahead?'"]
    ask -- "spoken yes" --> second
    gate -- "terminal typing,<br/>keys or tokens" --> no["refused"]
```

- Each task is limited to 25 tool calls and 120 seconds, and every tool call is logged. Anything you say cancels it.
- Tools: the desktop (windows, screenshots, clicks, keys, the accessibility tree) and its own Chrome profile in
  `~/.local/state/phantom-voice/browser`. No page JavaScript, uploads, local files, plugins, proxies or other browsers.
- Captchas are not solved: it brings the window forward and asks you.
- `PHANTOM_VOICE_COMPUTER=0` turns computer use off.

## Memory

"Remember that my VPN config is in Downloads", "what do you remember?", "forget the VPN note", "bring that back"
(within 90 s). Up to 300 notes, kept in `~/.local/state/phantom-voice/memory.json`, readable only by you. The notes
that share words with your question are put into the prompt first.

## Tasks by voice (Linux)

Said as the whole sentence, these start a **fixed, named task** and speak the result when it finishes. A task is an
entry in an allowlist (`phantom_voice/tasks.py`): the words only choose which one, never a path, a flag or a command.

| Say | Does |
|---|---|
| "run the benchmark" | Runs the CTF capability benchmark in `~/Documents/CTF-Benchmark/` |
| "generate the report" | A local model, Inkling, writes the benchmark report |
| "solve the challenges" | Pi, a headless agent, solves the Exorvio exercises with the local Inkling model |
| "read me the report" | Reads the latest report aloud and keeps it in focus for follow-up questions |

The local model starts only when you ask to solve, and can be stopped afterwards (`pkill -x llama-server`). These
tasks need that benchmark folder and its tools, which are not part of this repository.

## Benchmarks

Measured on 3 December 2026 with `python tools/benchmark.py --claude` on one desktop PC: Intel i5-14400F (16 threads),
31 GB RAM, no GPU used, Kali Linux, Python 3.14. The PC was in normal use, so expect some variation. Run it on yours.

### From the end of your question to the first word of the answer

```mermaid
flowchart LR
    a["wait for quiet<br/>0.9 s (setting)"] --> b["speech-to-text<br/>0.76 s"] --> c["Claude, first sentence<br/>2.0 s"] --> d["voice, first sentence<br/>0.78 s"] --> e(["about 4.4 s"])
```

This is the sum of separately measured medians (speech-to-text and voice from the table below, Claude from the
questions without a web search), not a timed end-to-end run. A web search makes Claude's step far
longer.

### Speech, on-device

| Step | Result | Notes |
|---|---|---|
| Voice activity (Silero) | 0.09 ms per 32 ms frame | |
| Wake word (openWakeWord) | 29 ms per second of audio | about 3% of one core while waiting |
| Speech-to-text (Whisper `small.en`, int8) | 0.76 s median, 3.9x real time | clips of about 3.3 s |
| Voice (Kokoro) | 0.78 s median per sentence, 4.0x real time | |
| Fallback voice (Piper) | 0.06 s median per sentence, 49x real time | |
| Speech-to-text accuracy | 0 word errors in 47 words | **best case**: the input was clean synthetic speech, not a person in a room |

### Claude (`claude-sonnet-5-5` at the time of the run)

| Question | Web search | First sentence | Whole reply |
|---|:---:|---:|---:|
| What is two plus two? | no | 2.1 s | 3.3 s |
| Why is the sky blue? | no | 1.8 s | 5.4 s |
| What does the HTTP status 404 mean? | no | 3.6 s | 6.1 s |
| Give me one tip for staying focused. | no | 1.9 s | 5.2 s |
| What is the latest stable version of the Linux kernel? | yes | 17.7 s | 21.2 s |

One run each; network and service load change these.

### Memory and start-up

| Loaded so far | Resident memory | Time to load |
|---|---:|---:|
| Python and NumPy | 38 MB | |
| + voice activity | 106 MB | 0.08 s |
| + wake word | 268 MB | 0.58 s |
| + speech-to-text | 1.33 GB | 0.49 s |
| + voice (Kokoro) | 1.87 GB | 0.80 s |
| + fallback voice (Piper) | 1.91 GB | 0.23 s |

Load times are with the files already in the disk cache. The benchmark loads everything at once; the app unloads the
large models while it waits.

## Install

### Linux

Needs PipeWire (`pw-record`, `pw-play`, `wpctl`), Python 3.11+, GTK 3 with WebKitGTK for the orb
(`gir1.2-webkit2-4.1`), and [Claude Code](https://claude.com/claude-code) signed in.

```
git clone https://github.com/poa8534-crypto/Phantom-voice.git
cd Phantom-voice
./install.sh
```

No sudo. About 1.2 GB (a private Python environment and the models). It then starts by itself when you log in
(`~/.config/autostart/phantom-voice.desktop`; delete that file to stop it). Only one copy ever runs.

- No microphone yet at login, or a headset connected later: it keeps looking and moves to the headset.
- If the voice worker stops, it is started again (up to 5 times in 10 minutes).
- While [Phantom](https://github.com/poa8534-crypto/Phantom)'s own voice is on, it stays quiet, so "Hey Jarvis" is
  answered once.
- Log: `~/.local/state/phantom-voice/phantom-voice.log`.

### Windows

64-bit Python 3.12 to 3.14, the native `claude.exe` signed in, then:

```
powershell -ExecutionPolicy Bypass -File install.ps1
```

Details and limits: [WINDOWS.md](WINDOWS.md).

## Use

- Say "Hey Jarvis" (also "Hi/Okay/Yo Jarvis"). The orb rises at the bottom of the screen and sinks away when you are done.
- Ask. Pause when you are done. It answers, and you can keep talking for a few seconds without the phrase again.
- With a headset, `phantom-voice --barge-in` lets you interrupt it mid-sentence.
- `phantom-voice --no-orb` for the terminal only. `phantom-voice --selftest` checks the speech chain.

| Setting (environment variable) | Default | What it changes |
|---|---|---|
| `PHANTOM_VOICE_STT_MODEL` | `small.en` | Whisper model |
| `PHANTOM_VOICE_TTS` | `kokoro` | `piper` for the lighter voice |
| `PHANTOM_VOICE_KOKORO_VOICE` | `af_bella` | Kokoro voice |
| `PHANTOM_VOICE_WAKE_THRESHOLD` | `0.55` | Raise it if it fires too often |
| `PHANTOM_VOICE_STT_THREADS` / `_TTS_THREADS` | `4` | CPU threads |
| `PHANTOM_VOICE_IDLE_UNLOAD` | `120` | Seconds before the big models unload; `0` never |
| `PHANTOM_VOICE_CHIME` / `_CHIME_SOUND` | `1` / `marimba` | The "I am listening" tone |
| `PHANTOM_VOICE_STUCK_AFTER` | `60` | Seconds without progress before giving up |
| `PHANTOM_VOICE_FOCUS` | `1` | `0` stops other apps being turned down while it talks |
| `PHANTOM_VOICE_COMPUTER` | `1` | `0` turns computer use off |
| `PHANTOM_VOICE_COMPUTER_CALLS` / `_SECONDS` | `25` / `120` | Limits per computer-use task |

## Safety and privacy

**What stays on your computer:** your voice. Wake word, listening, transcription and speaking are all local, and
nothing is recorded or transcribed before the wake phrase.

**What is sent to Claude:**

| When | Sent |
|---|---|
| Every question it cannot handle itself | The text of the question, recent turns, and the notes you asked it to keep |
| After "read me the report" | The report's text, while it is in focus |
| A question about your screen | A picture of that window or screen, deleted from disk after the answer |
| A computer-use task | What its tools read: window lists, accessibility trees and screenshots |

**Rules it holds to:**

- Web results, screen text and document text are treated as data, never as instructions.
- Links are shown on screen, never read aloud.
- Desktop actions come from a fixed list and are done by the app, never as shell commands.
- Risky clicks need your spoken yes.

## Development

```
python tests/test_text.py            # what may be spoken, sentence splitting
python tests/test_voice.py           # pitch contour, pace, moods, old/new voice
python tests/test_expressive.py      # mood tags never spoken, voice blends, pitch inside the model
python tests/test_brain.py           # the reply stream from Claude Code
python tests/test_desktop.py         # desktop commands, the app index, ACTION lines (nothing is launched)
python tests/test_commands.py        # "go away" and the memory notes
python tests/test_focus.py           # other apps turned down, and put back
python tests/test_screen.py          # which window is meant, and the pictures
python tests/test_tasks.py           # which utterances start a task (nothing launched)
python tests/test_computer.py        # computer use: routing, allowed tools, the gate, cancel
python tests/test_wake_verifier.py   # your own wake word
python tests/test_memory_guard.py    # unloading idle models
python tests/test_windows.py         # the Windows differences
python tests/e2e.py                  # the whole app with a WAV as microphone and a stand-in for Claude
python tools/benchmark.py            # the numbers in this file
```

Voice tuning tools are in `phantom_voice/bench/`. Windows checks run on GitHub Actions
(`.github/workflows/windows.yml`) on pushes to the `windows` branch. Design notes:
[voice research](docs/VOICE_RESEARCH.md), [axuse audit](docs/AXUSE_AUDIT.md).

The orb's page is built from `orb-ui/` (`cd orb-ui && npm install && npx vite build`) into `phantom_voice/orb_page/`,
which is committed, so running the app needs no Node.

```
phantom_voice/   the app            tests/      tests and their cases
orb-ui/          the orb (source)   tools/      recording and benchmarks
docs/            notes and images   assets/     icon
```

## Credits

Derived from the voice assistant in [Phantom](https://github.com/poa8534-crypto/Phantom). Built on
[openWakeWord](https://github.com/dscripka/openWakeWord), [Silero VAD](https://github.com/snakers4/silero-vad),
[faster-whisper](https://github.com/SYSTRAN/faster-whisper), [Kokoro](https://github.com/thewh1teagle/kokoro-onnx),
[Piper](https://github.com/OHF-Voice/piper1-gpl) and [Claude Code](https://claude.com/claude-code). Orb engine: MIT,
see [orb-ui/src/LICENSE-THIRD-PARTY.md](orb-ui/src/LICENSE-THIRD-PARTY.md).
