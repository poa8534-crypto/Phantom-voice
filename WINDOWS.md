# Phantom Voice on Windows

**Written on Linux and checked on GitHub's Windows test machine, not yet on a real PC.** The microphone, speakers,
the Esc key and the real `claude.exe` are untried, so treat the first install as their first test.

## Install
1. 64-bit Python 3.12 to 3.14 from python.org (tick "Add python.exe to PATH").
2. The native Claude Code (`claude.exe`): https://claude.com/claude-code. Run `claude` once and sign in.
   An npm-installed `claude.cmd` is not used: Windows' command shell would mangle the instructions given to it.
3. In this folder:

       powershell -ExecutionPolicy Bypass -File install.ps1

   About 1.2 GB of speech models, and a few hundred MB of packages, are downloaded the first time. Add `-StartAtLogin` to listen from sign-in.
4. Start "Phantom Voice" from the Start menu and say "Hey Jarvis". Closing its minimised window turns it off.
   The log is `%USERPROFILE%\.local\state\phantom-voice\phantom-voice.log`.

Check the speech chain without a microphone: `%LOCALAPPDATA%\PhantomVoice\env\Scripts\python.exe -X utf8 -m phantom_voice --selftest`

The microphone and speaker are the ones chosen in Windows' sound settings. Windows must allow desktop apps to use
the microphone (Settings > Privacy & security > Microphone).

## What works, as designed
Wake word, listening, speech-to-text, spoken answers from Claude with web search, the orb, Esc, notes it remembers,
speed and voice changes, opening apps from the Start menu, web pages and folders, volume up/down/mute, music keys,
locking the screen.

## Not on Windows
- Seeing the screen, highlighting windows, clicking and typing.
- Closing or switching apps, screenshots, setting the volume to a number.
- The benchmark and report tasks (they live on the Linux PC).
- Echo cancellation: you can interrupt only when both microphone and speaker are a headset's.
