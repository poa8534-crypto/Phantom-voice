"""The few things that differ between Linux and Windows. Linux behaves as it always did."""
import os
import shutil
import signal
import socket
import subprocess
import sys

WINDOWS = sys.platform == "win32"
# Sound through the sounddevice library (winaudio.py) instead of PipeWire's tools. Always on Windows; elsewhere only
# when asked for, so that path can be tried on Linux too.
PORTAUDIO = WINDOWS or os.environ.get("PHANTOM_VOICE_AUDIO") == "sounddevice"
NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW: no console window flashing up for each helper program
INSTANCE_PORT = 47813   # held while running on Windows, so only one copy listens


def quiet() -> dict:
    """Extra Popen arguments for a helper program that must stay out of sight."""
    return {"creationflags": NO_WINDOW} if WINDOWS else {}


def kill_group(proc: subprocess.Popen) -> None:
    """End a program started with start_new_session=True, and everything it started."""
    try:
        if WINDOWS:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=10, **quiet())
            if proc.poll() is None:
                proc.kill()
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.TimeoutExpired):  # already gone
        pass


def claude_argv(program: str) -> list[str]:
    """How Claude Code is started."""
    if program.endswith(".py"):
        return [sys.executable, program]
    return [(find_claude(program) or program) if WINDOWS else program]


def find_claude(program: str) -> str | None:
    """Claude Code, as a program that can be given a long instruction safely. On Windows that means claude.exe:
    a .cmd or .bat wrapper runs through cmd.exe, which cuts the instruction at its first line and treats characters
    in it as commands."""
    if program.endswith(".py"):  # tests: a script standing in for Claude
        return program if os.path.isfile(program) else None
    found = (shutil.which(program + ".exe") if WINDOWS and "." not in os.path.basename(program) else None) or shutil.which(program)
    if found and WINDOWS and not found.lower().endswith(".exe"):
        return None
    return found


_HELD: list = []


def hold_port(port: int = INSTANCE_PORT) -> bool:
    """True when no other copy holds it. Bound to this computer only, never listened on."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    try:
        s.bind(("127.0.0.1", port))
    except OSError:
        s.close()
        return False
    _HELD.append(s)
    return True
