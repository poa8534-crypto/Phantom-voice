#!/bin/sh
# Install Phantom Voice for this user: no sudo, no apt. A private Python environment and the speech models
# (about 1.2 GB the first time), then a launcher in your application menu. Safe to run again.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
env="${PHANTOM_VOICE_ENV:-$HOME/.local/opt/phantom-voice}"
data="${PHANTOM_VOICE_DIR:-$HOME/.local/share/phantom-voice}"
stt="${PHANTOM_VOICE_STT_MODEL:-small.en}"
voice="${PHANTOM_VOICE_VOICE:-en_US-lessac-medium}"

for tool in pw-record pw-play pw-dump wpctl; do
    command -v "$tool" >/dev/null || { echo "PipeWire's $tool is needed for the microphone and speaker." >&2; exit 1; }
done
/usr/bin/python3 -c 'import gi; gi.require_version("Gtk", "3.0"); gi.require_version("WebKit2", "4.1")' 2>/dev/null ||
    echo "Note: the orb window needs GTK 3 and WebKitGTK (Debian/Kali: sudo apt install gir1.2-webkit2-4.1). Without it, voice still works." >&2
command -v claude >/dev/null || echo "Note: install Claude Code (claude) for answers: https://claude.com/claude-code" >&2

python3 -m venv "$env"
"$env/bin/pip" install -r "$here/requirements.txt"
mkdir -p "$data/whisper" "$data/piper" "$data/kokoro"
"$env/bin/python" -m piper.download_voices "$voice" --download-dir "$data/piper"
"$env/bin/python" -c "from faster_whisper.utils import download_model; download_model('$stt', cache_dir='$data/whisper')"
kokoro_url="https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
for f in kokoro-v1.0.onnx voices-v1.0.bin; do
    [ -s "$data/kokoro/$f" ] || curl -fSL --retry 3 -o "$data/kokoro/$f" "$kokoro_url/$f"
done

mkdir -p "$HOME/.local/bin" "$HOME/.local/share/applications" "$HOME/.local/share/icons/hicolor/512x512/apps"
cp "$here/assets/phantom-voice.png" "$HOME/.local/share/icons/hicolor/512x512/apps/phantom-voice.png"
cat > "$HOME/.local/bin/phantom-voice" <<LAUNCH
#!/bin/sh
export PATH="\$HOME/.local/bin:\$HOME/.local/opt/node/bin:\$PATH"
cd "$here"
exec "$env/bin/python" -m phantom_voice "\$@"
LAUNCH
chmod +x "$HOME/.local/bin/phantom-voice"
cat > "$HOME/.local/share/applications/phantom-voice.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Version=1.0
Name=Phantom Voice
GenericName=Voice assistant
Comment=Say "Hey Jarvis" and ask anything. Speech runs on this computer; answers come from Claude with web search.
Exec=$HOME/.local/bin/phantom-voice --log
Icon=phantom-voice
Terminal=false
Categories=Utility;
Keywords=voice;assistant;jarvis;phantom;
StartupNotify=false
DESKTOP
# Start with the computer (log in). If the microphone or display is not ready yet, the app keeps looking.
mkdir -p "$HOME/.config/autostart"
sed -e 's/^StartupNotify=false/StartupNotify=false\nX-GNOME-Autostart-enabled=true\nX-GNOME-Autostart-Delay=8/' \
    "$HOME/.local/share/applications/phantom-voice.desktop" > "$HOME/.config/autostart/phantom-voice.desktop"
command -v update-desktop-database >/dev/null && update-desktop-database "$HOME/.local/share/applications" || true
echo "Installed. It starts by itself when you log in; to start it now: phantom-voice --log &"
echo "To stop it starting with the computer: rm ~/.config/autostart/phantom-voice.desktop"
