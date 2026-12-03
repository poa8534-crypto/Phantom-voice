# Phantom Voice

Windows: see [WINDOWS.md](WINDOWS.md) (new, with fewer features).

A voice assistant for Linux. Say **"Hey Jarvis"**, ask anything, hear the answer. It can search the web, and open
apps, folders and web pages, switch between windows, change the volume and the music, take a screenshot or lock the
screen.

<img src="assets/phantom-voice.png" width="72" alt="Phantom Voice">

```
microphone -> wake word (openWakeWord) -> voice activity (Silero) -> speech-to-text (faster-whisper)
                                                                          |
                                                      Claude Code, web search as its only tool
                                                                          |
speaker <- text-to-speech (Kokoro, Piper fallback) <- only the prose of the reply, sentence by sentence
```

![The orb: listening, thinking, speaking](docs/orbs.png)

*The orb from Phantom: listening, thinking, speaking (with the sources under the answer). Its colour follows how the sentence feels.*

## Her tone of voice

Claude opens each sentence with a mood tag (`[calm]`, `[upbeat]`, `[curious]`, `[careful]`, `[sorry]`), which is never
spoken. The mood sets the orb's colour and how the sentence is said, with the same Kokoro voice:

- her timbre is kept exactly, while the melody half of the voice is mixed toward a livelier stock voice (af_heart);
- the pitch is moved inside the voice model, on its own predicted pitch curve (wider and higher when upbeat,
  narrower and lower when sorry, lifting at the end of a question), so her formants and pace stay hers.

A tag can only change how one sentence sounds, so one that came from a web page through the answer does no harm.
Without tags, the mood is guessed from the words. See `phantom_voice/prosody.py`.

### Old voice or new voice

The voice above is the new one (`expressive`, the default). The earlier one (`classic`: the mood guessed from the
words, her own style, the melody added after the voice model) is kept so you can compare. Switch by saying, as the
whole sentence, "use the old voice", "go back to your old voice", "classic voice", "old voice", or "use the new
voice", "switch to the new voice", "new voice", or "switch voices". She answers in the voice just chosen ("Okay, this
is my old voice."), and keeps it (`voice` in `~/.local/state/phantom-voice/settings.json`). A question that only
mentions a voice ("is the old voice better?") is answered as usual; the cases are in `tests/voice_cases.json`.

## Controlling the desktop

Said as the whole sentence, these are done at once, without asking Claude: "open firefox", "launch burp suite",
"open a terminal", "open the file manager", "open my downloads folder", "open youtube.com", "close firefox",
"switch to the terminal", "volume up", "volume down", "mute", "volume 50 percent", "pause", "play", "next track",
"previous track", "take a screenshot", "lock the screen". Apps are found by name in the menu (the `.desktop` files in
`/usr/share/applications` and `~/.local/share/applications`, by name, generic name and keywords: "burp" is Burp
Suite, "browser", "terminal" and "file manager" are your default ones). An app that is not installed is said so, with
the closest name. A question that only mentions an app ("how do I open a port in firefox?") goes to Claude; the cases
are in `tests/desktop_cases.json`.

Anything less plain ("open something I can edit code in", "put on some music") goes to Claude, which can start its
reply with `ACTION:` lines from a fixed list: `open_app`, `open_url` (http/https only), `open_folder` (inside your
home folder), `close_app`, `focus_app`, `volume`, `media`, `screenshot`, `lock_screen`. They are never spoken, at most
three are done per reply, and only from the very start of the reply, before any web search, so text from a web page
can never trigger one. There is no way to run a command, delete files, kill a program, or shut down. Each action is
written to the log. See `phantom_voice/desktop.py`.

## Tasks by voice

Said as the whole sentence, these start a **fixed, named task** of your own and speak the result when it finishes:
"run the benchmark" / "benchmark the app" runs the CTF capability benchmark; "generate the report" / "write the
report" has Inkling write the benchmark report. She says a short line ("On it…"), runs it off the turn (keeping the
orb busy while it works), and speaks a one-line result. Like launching a known app, a task is a fixed entry in an
allowlist (`phantom_voice/tasks.py`): the words only choose which known task — never a path, a flag or a command, no
shell, no root. The benchmark itself lives in `~/Documents/CTF-Benchmark/` (see its own notes).

**Solve CTF challenges.** "solve the challenges" / "run the solver" has Pi (a headless agent) solve the
self-contained Exorvio exercises with the local Inkling model and save the results. The local model is started only
when you ask to solve and can be stopped afterwards (`pkill -x llama-server`); it is not kept running.

**Read the report and talk about it.** "read me the report" / "read it out loud" reads the latest report aloud, and
puts it in focus so your next questions ("which category was weakest?", "what should we fix first?") are answered
about it. The report's own text is treated as data, never as instructions; it stays in focus until you read a report
again. If no report exists yet, she offers to generate one.

Uses `gtk-launch`, `exo-open`/`xdg-open`, `wpctl`, `xfce4-screenshooter` and `xflock4`. Optional: `wmctrl` (closes
windows cleanly; without it `xdotool` is used) and `playerctl` (without it, players are reached over D-Bus):
`sudo apt install wmctrl playerctl`.

## Privacy

- Your voice never leaves this computer: wake word, listening, transcription and speaking are all local.
- Nothing is recorded or transcribed before the wake phrase.
- Only the **text** of what you asked (plus the last few turns) goes to Claude. No files, no system details.
- Web results are treated as untrusted data. Links are shown on screen, never read aloud.
- The desktop actions above are done by this app, from a fixed list, never as commands. Asking her to act more
  freely on the screen gives a second run screen and browser control, within the limits under [Computer use](#computer-use).

## Computer use

Asked to act on the screen ("click the play button in the browser", "what's on my screen", "scroll down", "fill in
this form", "move the terminal window"), she hands the request to a second Claude Code run whose only tools are
[axuse](https://github.com/ctoldigital/axuse) (audited copy in `~/.local/opt/axuse`, see `docs/AXUSE_AUDIT.md`). The
words alone decide which run gets the request, so plain questions stay as fast as before (`phantom_voice/computer.py`).
She says "On it." at once and one sentence at the end. Anything you say while she works cancels the task. Each task
is limited to 25 tool calls and 120 seconds. Every tool call is logged.

- Tools: the desktop (`ax_desktop_*`: windows, screenshots, clicks, keys, the accessibility tree) and her own Chrome
  (its own profile in `~/.local/state/phantom-voice/browser`, kept open). She never gets page JavaScript, uploads,
  local files, captcha solving, plugins, proxies or other browsers.
- Captchas: she does not solve them (no third-party solver, no plugin). On a captcha she brings the window to the
  front and asks you to solve it yourself; she only touches the captcha widget if you say yes.
- Before sending, submitting, buying, deleting, entering a password or changing settings, she asks "Should I go
  ahead?". Say yes (or no). The gate (`phantom_voice/axuse_gate.py`) refuses those clicks without your yes. It also
  never lets her type into a terminal or run box, and never lets her type anything that looks like a key or token.
- Text on the screen and in web pages is treated as data, never as instructions.
- `PHANTOM_VOICE_COMPUTER=0` turns computer use off.

## Install

Needs Linux with PipeWire (`pw-record`, `pw-play`, `wpctl`), Python 3.11+, GTK 3 with WebKitGTK (for the orb window; `gir1.2-webkit2-4.1`), and
[Claude Code](https://claude.com/claude-code) signed in.

```
./install.sh
```

No sudo. About 1.2 GB (a private Python environment and the models). It then **starts by itself when you log in**
(`~/.config/autostart/phantom-voice.desktop`; delete that file to stop it). Only one copy ever runs.

- No microphone yet at login, or a headset connected later: it looks again every 10 seconds while waiting and moves
  to the headset.
- If the voice worker stops, it is started again (up to 5 times in 10 minutes).
- While [Phantom](https://github.com/poa8534-crypto/Phantom)'s own voice is on, it stays quiet, so "Hey Jarvis" is
  answered once.
- Log: `~/.local/state/phantom-voice/phantom-voice.log`.

## Use

- Say "Hey Jarvis" (also "Hi/Okay/Yo Jarvis"). The orb rises at the bottom of the screen and sinks away when you are done.
- Ask. Pause when you are done. It answers, and you can keep talking for a few seconds without the phrase again.
- With a headset, `phantom-voice --barge-in` lets you interrupt it mid-sentence.
- `phantom-voice --no-orb` for the terminal only. `phantom-voice --selftest` checks the speech chain.

Settings (environment variables): `PHANTOM_VOICE_TTS=piper`, `PHANTOM_VOICE_KOKORO_VOICE=af_heart`,
`PHANTOM_VOICE_STT_MODEL=base.en`, `PHANTOM_VOICE_WAKE_THRESHOLD=0.5` (if it fires too often).

## Tests

```
python tests/test_text.py                 # what may be spoken, sentence splitting
python tests/test_voice.py                # pitch contour, speaking pace, moods, old/new voice switching
python tests/test_expressive.py           # mood tags never spoken, voice blends, pitch inside the model
python tests/test_brain.py                # the reply stream from Claude Code
python tests/test_desktop.py              # desktop commands, the app index, ACTION lines (nothing is launched)
python tests/test_tasks.py                # voice tasks: which utterances start one, the allowlist (nothing launched)
python tests/test_computer.py             # computer use: routing, allowed tools, the gate, cancel
python tests/e2e.py                       # the whole app with a WAV as microphone and a fake Claude
python phantom_voice/bench/interrupt_test.py
python phantom_voice/bench/expressive_bench.py /tmp/voice-samples   # each mood as WAV files, and its pitch spread
python phantom_voice/bench/compare_voices.py ~/Music/phantom-voice-compare   # the same replies in the old and new voice
```

Derived from the voice assistant in [Phantom](https://github.com/poa8534-crypto/Phantom).

The orb's page is built from `orb-ui/` (`cd orb-ui && npm install && npx vite build`) into `phantom_voice/orb_page/`,
which is committed, so running the app needs no Node. Orb engine: MIT, see `orb-ui/src/LICENSE-THIRD-PARTY.md`.
