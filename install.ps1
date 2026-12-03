# Install Phantom Voice on Windows for this user: no administrator rights. A private Python environment, the speech
# models (about 1.2 GB the first time) and a Start menu entry. Safe to run again.
#   powershell -ExecutionPolicy Bypass -File install.ps1                 install
#   powershell -ExecutionPolicy Bypass -File install.ps1 -StartAtLogin   also listen from the moment you sign in
param([switch]$StartAtLogin)
# Programs report failure by their exit code (Check); their warnings on stderr are not errors.
$ErrorActionPreference = "Continue"

function Check($what) { if ($LASTEXITCODE -ne 0) { throw "$what failed" } }

$here = $PSScriptRoot
$env_dir = Join-Path $env:LOCALAPPDATA "PhantomVoice\env"
$data = if ($env:PHANTOM_VOICE_DIR) { $env:PHANTOM_VOICE_DIR } else { Join-Path $HOME ".local\share\phantom-voice" }

python -c "import sys; sys.exit(0 if (3, 12) <= sys.version_info[:2] <= (3, 14) and sys.maxsize > 2**32 else 1)"
Check "Python 3.12 to 3.14 (64-bit) from python.org is needed; the check"

python -m venv $env_dir; Check "Making the Python environment"
$py = Join-Path $env_dir "Scripts\python.exe"
& $py -m pip install -r (Join-Path $here "requirements-windows.txt"); Check "Installing the packages"

New-Item -ErrorAction Stop -ItemType Directory -Force -Path "$data\whisper", "$data\piper", "$data\kokoro" | Out-Null
& $py -m piper.download_voices en_US-lessac-medium --download-dir "$data\piper"; Check "Downloading the Piper voice"
& $py -c "import sys; from faster_whisper.utils import download_model; download_model('small.en', cache_dir=sys.argv[1])" "$data\whisper"
Check "Downloading the speech-to-text model"
$kokoro = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
foreach ($f in "kokoro-v1.0.onnx", "voices-v1.0.bin") {
    if (-not (Test-Path "$data\kokoro\$f")) {
        curl.exe -fSL --retry 3 -o "$data\kokoro\$f.part" "$kokoro/$f"; Check "Downloading $f"
        Move-Item -ErrorAction Stop "$data\kokoro\$f.part" "$data\kokoro\$f"
    }
}

if (-not (Get-Command claude.exe -ErrorAction SilentlyContinue)) {
    Write-Warning "Answers need the native Claude Code (claude.exe): https://claude.com/claude-code - then run 'claude' once and sign in."
}

function Shortcut($path) {
    $link = (New-Object -ComObject WScript.Shell).CreateShortcut($path)
    $link.TargetPath = $py
    $link.Arguments = "-X utf8 -m phantom_voice --log"
    $link.WorkingDirectory = $here
    $link.WindowStyle = 7  # minimised
    $link.Description = "Say 'Hey Jarvis' and ask anything"
    $link.Save()
}
Shortcut (Join-Path ([Environment]::GetFolderPath("Programs")) "Phantom Voice.lnk")
$startup = Join-Path ([Environment]::GetFolderPath("Startup")) "Phantom Voice.lnk"
if ($StartAtLogin) {
    Shortcut $startup
    Write-Host "Phantom Voice will start listening when you sign in. To stop that, delete: $startup"
}
Write-Host "Installed. Start it from the Start menu: Phantom Voice. Close its minimised window to turn it off."
