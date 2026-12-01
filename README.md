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

*Blue: listening. Amber: thinking. Violet: speaking, with the sources under the answer.*

## Privacy

- Your voice never leaves this computer: wake word, listening, transcription and speaking are all local.
- Nothing is recorded or transcribed before the wake phrase.
- Only the **text** of what you asked (plus the last few turns) goes to Claude. No files, no system details.
- Web results are treated as untrusted data. Links are shown on screen, never read aloud.
- Nothing is run on your computer: web search is the assistant's only tool.

## Install

Needs Linux with PipeWire (`pw-record`, `pw-play`, `wpctl`), Python 3.11+ with Tk, and
[Claude Code](https://claude.com/claude-code) signed in.

```
./install.sh
```

No sudo. About 1.2 GB (a private Python environment and the models). Then start **Phantom Voice** from the
application menu, or run `phantom-voice`.

## Use

- Say "Hey Jarvis" (also "Hi/Okay/Yo Jarvis"). A small orb appears: blue listening, amber thinking, violet speaking.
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
