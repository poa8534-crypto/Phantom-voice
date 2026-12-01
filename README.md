# Phantom Voice

A voice assistant for Linux. Say **"Hey Jarvis"**, ask anything, hear the answer. It can search the web.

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

## Privacy

- Your voice never leaves this computer: wake word, listening, transcription and speaking are all local.
- Nothing is recorded or transcribed before the wake phrase.
- Only the **text** of what you asked (plus the last few turns) goes to Claude. No files, no system details.
- Web results are treated as untrusted data. Links are shown on screen, never read aloud.
- Nothing is run on your computer: web search is the assistant's only tool.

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
python tests/e2e.py                       # the whole app with a WAV as microphone and a fake Claude
python phantom_voice/bench/interrupt_test.py
```

Derived from the voice assistant in [Phantom](https://github.com/poa8534-crypto/Phantom).

The orb's page is built from `orb-ui/` (`cd orb-ui && npm install && npx vite build`) into `phantom_voice/orb_page/`,
which is committed, so running the app needs no Node. Orb engine: MIT, see `orb-ui/src/LICENSE-THIRD-PARTY.md`.
