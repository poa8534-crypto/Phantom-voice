"""Desktop actions on Windows: open apps, web pages and folders, change the volume, control the music, lock the screen.

The words are understood, and Claude's ACTION lines checked, by desktop.py exactly as on Linux; only the doing differs.
Nothing is run with arguments that came from speech: an app is a shortcut from the Start menu or one of a short fixed
list, a web page has passed safe_url and a folder safe_folder. Closing and switching apps, screenshots and setting the
volume to a number are not done on Windows yet, and she says so.
"""
import os
import re
import shutil
from pathlib import Path
from typing import Callable

from .desktop import (Action, App, AppIndex, Desktop, HOME, _compact, _nice, safe_folder, safe_url)

# Shortcuts that are not the app itself.
SKIP = re.compile(r"\b(?:uninstall|readme|release notes|documentation|help|website|web site|administrator|elevated)\b", re.I)
# Apps that come with Windows and may have no Start menu shortcut file.
BUILTIN = {"notepad": ("Notepad", "notepad.exe"), "calculator": ("Calculator", "calc.exe"),
           "paint": ("Paint", "mspaint.exe"), "task manager": ("Task Manager", "taskmgr.exe"),
           "settings": ("Settings", "ms-settings:"), "snipping tool": ("Snipping Tool", "ms-screenclip:")}
# "the browser", "a terminal": what is opened for each.
SPECIAL = {"@browser": "https://www.google.com", "@terminal": "", "@file manager": "explorer.exe", "@mail": "mailto:"}
KEY_UP = 0x0002
VOLUME_MUTE, VOLUME_DOWN, VOLUME_UP = 0xAD, 0xAE, 0xAF
MEDIA_NEXT, MEDIA_PREVIOUS, MEDIA_PLAY_PAUSE = 0xB0, 0xB1, 0xB3


def start_menu_dirs(env: dict | None = None) -> list[Path]:
    env = os.environ if env is None else env
    return [Path(env[k]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" for k in ("ProgramData", "APPDATA") if env.get(k)]


class StartMenu(AppIndex):
    def __init__(self, dirs: list[Path] | None = None) -> None:
        super().__init__(start_menu_dirs() if dirs is None else dirs)

    def _load(self) -> dict[str, App]:
        apps = {_compact(key): App(_compact(key), name, keywords=[key])
                for key, (name, _target) in BUILTIN.items()}
        self.targets = {_compact(key): target for key, (_name, target) in BUILTIN.items()}
        for d in self.dirs:
            if not d.is_dir():
                continue
            for p in sorted(d.rglob("*.lnk")):
                name = p.stem
                if SKIP.search(name):
                    continue
                key = _compact(name) or name.lower()
                apps[key] = App(key, name)
                self.targets[key] = str(p)
        return apps

    def target(self, app: App) -> str | None:
        if app.id in SPECIAL:
            return SPECIAL[app.id]
        self.apps()
        return self.targets.get(app.id)


# Windows' own numbers for the user's folders, which OneDrive often moves.
KNOWN_FOLDERS = {"DESKTOP": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641", "DOCUMENTS": "FDD39AD0-238F-46AF-ADB4-6C85480369C7",
                 "DOWNLOAD": "374DE290-123F-4565-9164-39C4925E467B", "PICTURES": "33E28130-4E1E-4676-835A-98395C3BC3BB",
                 "MUSIC": "4BD8D571-6D19-48D3-BE97-422220080E43", "VIDEOS": "18989B1D-99B5-455B-841C-AB7C74E4DDFC"}


def known_folder(key: str) -> Path | None:
    """Where Windows says that folder is, or None (also on other systems)."""
    if key not in KNOWN_FOLDERS or os.name != "nt":
        return None
    import ctypes
    import uuid

    guid = (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(KNOWN_FOLDERS[key]).bytes_le)
    out = ctypes.c_wchar_p()
    if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(out)) != 0:
        return None
    path = out.value
    ctypes.windll.ole32.CoTaskMemFree(out)
    return Path(path) if path else None


def press_keys(keys: list[int]) -> bool:
    import ctypes

    for key in keys:
        ctypes.windll.user32.keybd_event(key, 0, 0, 0)
        ctypes.windll.user32.keybd_event(key, 0, KEY_UP, 0)
    return True


def lock_station() -> bool:
    import ctypes

    return bool(ctypes.windll.user32.LockWorkStation())


def open_with_windows(target: str) -> bool:
    """As a double-click would. `target` is only ever one of the checked things described at the top."""
    try:
        os.startfile(target)  # type: ignore[attr-defined]
    except OSError:
        return False
    return True


class WindowsDesktop(Desktop):
    def __init__(self, index: StartMenu | None = None, opener: Callable[[str], bool] | None = None,
                 keys: Callable[[list[int]], bool] = press_keys, lock: Callable[[], bool] = lock_station,
                 which: Callable[[str], str | None] = shutil.which, log: Callable[..., None] = print,
                 home: Path = HOME) -> None:
        super().__init__(index=index or StartMenu(), which=which, log=log, home=home)
        if opener is None:
            quiet = os.environ.get("PHANTOM_VOICE_TEST_NOLAUNCH")
            opener = (lambda t: log("would open:", t) or True) if quiet else open_with_windows
        self.opener, self.keys, self.lock = opener, keys, lock

    def _user_dir(self, key: str) -> Path:
        real = known_folder(key) if self.home == HOME else None
        return real or super()._user_dir(key)

    def _launch(self, app: App, *args: str) -> bool:
        target = self.index.target(app)
        if target is None:
            return False
        if app.id == "@terminal":
            target = "wt.exe" if self.which("wt.exe") else "cmd.exe"
        return self.opener(target)

    def _not_yet(self, what: str) -> tuple[bool, str]:
        return False, f"Sorry, I can't {what} on Windows yet."

    def focus_app(self, act: Action) -> tuple[bool, str]:
        return self._not_yet("switch windows")

    def close_app(self, act: Action) -> tuple[bool, str]:
        return self._not_yet("close apps")

    def screenshot(self, act: Action) -> tuple[bool, str]:
        return self._not_yet("take screenshots")

    def open_url(self, act: Action) -> tuple[bool, str]:
        if not safe_url(act.arg):
            return False, "I only open web links."
        if not self.opener(act.arg):
            return False, "Sorry, I couldn't open the browser."
        return True, "Opening it in your browser."

    def open_folder(self, act: Action) -> tuple[bool, str]:
        arg = act.arg
        path = self._user_dir(arg) if re.fullmatch(r"[A-Z]+", arg) else Path(arg)
        p = safe_folder(str(path), self.home)
        if p is None:
            return False, "Hmm, I couldn't find that folder."
        if not self.opener(str(p)):
            return False, "Sorry, I couldn't open the folder."
        name = "your home folder" if p == Path(os.path.realpath(self.home)) else f"your {_nice(p.name)} folder"
        return True, f"Opening {name}."

    def volume(self, act: Action) -> tuple[bool, str]:
        # Windows' volume keys. The mute key only flips, so first nudge the volume (which always unmutes).
        unmuted = [VOLUME_UP, VOLUME_DOWN]
        keys = {"up": [VOLUME_UP] * 5, "down": [VOLUME_DOWN] * 5, "unmute": unmuted,
                "mute": [*unmuted, VOLUME_MUTE]}.get(act.arg)
        if keys is None:
            return self._not_yet("set the volume to a number")
        self.keys(keys)
        return True, {"up": "Turning it up!", "down": "Turning it down.", "mute": "Muted.", "unmute": "Sound's back on!"}[act.arg]

    def media(self, act: Action) -> tuple[bool, str]:
        if act.arg.startswith("seek:"):  # no media key skips by seconds, and play/pause must not stand in for it
            return self._not_yet("skip forward or back by seconds")
        # One key plays and pauses, and nothing says which it did, so neither is claimed.
        key = {"next": MEDIA_NEXT, "previous": MEDIA_PREVIOUS}.get(act.arg, MEDIA_PLAY_PAUSE)
        self.keys([key])
        return True, {"next": "Skipping ahead!", "previous": "Going back a track."}.get(act.arg, "Okay.")

    def lock_screen(self, act: Action) -> tuple[bool, str]:
        return (True, "Locking the screen.") if self.lock() else (False, "Sorry, I couldn't lock the screen.")
