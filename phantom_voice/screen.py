"""Seeing the screen: which windows are open, and pointing at one ("can you see my chrome?" -> a yellow frame flashes
twice round it, "is this one?").

What she can see is the window list the window manager keeps (titles, which app, where, which is in front), not the
pixels. Nothing is changed on the desktop: she reads the list and draws a frame, and never clicks or types.
Pure logic here; the frame itself is drawn by highlight.py. Tests: tests/test_screen.py
"""
import os
import re
import shutil
import subprocess
import tempfile
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

HIGHLIGHT = Path(__file__).with_name("highlight.py")
PENDING_FOR = 45.0  # seconds she waits for "yes, that one" after pointing at a window

# What you call it -> words found in the window's class or title.
ALIASES = {
    "chrome": ("chrome", "chromium"), "google chrome": ("chrome", "chromium"), "chromium": ("chromium", "chrome"),
    "firefox": ("firefox",), "browser": ("chrome", "chromium", "firefox", "brave", "librewolf", "epiphany"),
    "terminal": ("terminal", "xterm", "konsole", "alacritty", "kitty", "tilix", "urxvt", "foot", "wezterm"),
    "console": ("terminal", "konsole", "xterm"), "shell": ("terminal", "konsole", "xterm"),
    "claude": ("anthropic.claude", "claude"), "whatsapp": ("whatsapp",),
    "code": ("code", "vscodium"), "vs code": ("code", "vscodium"), "vscode": ("code", "vscodium"),
    "files": ("thunar", "nautilus", "dolphin", "nemo", "pcmanfm", "caja"), "file manager": ("thunar", "nautilus", "dolphin", "nemo", "pcmanfm", "caja"),
    "obsidian": ("obsidian",), "spotify": ("spotify",), "discord": ("discord",), "slack": ("slack",),
    "ember": ("ember",), "settings": ("settings", "xfce4-settings"),
}
NICE = {"anthropic.claude": "Claude", "claude": "Claude", "qterminal": "the terminal", "xfce4-terminal": "the terminal",
        "google-chrome": "Chrome", "chromium": "Chromium", "chrome": "Chrome", "firefox": "Firefox", "navigator": "Firefox",
        "code": "VS Code", "thunar": "the file manager", "obsidian": "Obsidian", "whatsapp": "WhatsApp",
        "ember-gpu": "Ember", "ember_gui.py": "Ember"}
IGNORE_CLASS = ("xfdesktop", "xfce4-panel", "xfce4-notifyd", "plank", "latte", "conky", "phantom", "orb_window", "highlight")

LEAD = re.compile(r"^(?:(?:hey|ok|okay|hi)\s+)?(?:jarvis|phantom|computer)\b[, ]*|^(?:please|so|and|now|also)\s+", re.I)
SEE_SCREEN = re.compile(
    r"^(?:(?:can|could|do|will|would) you (?:actually |really )?(?:see|look at|view|tell what is on) (?:my|the) (?:whole |entire |current )?(?:screen|desktop|display|monitor)"
    r"|(?:are you (?:able|going) to|you able to) (?:see|look at) (?:my|the) (?:screen|desktop|display)"
    r"|(?:look at|check|see|view) (?:my|the) (?:screen|desktop|display)"
    r"|what(?:s| is) (?:on|open on) (?:my|the) (?:screen|desktop|display)"
    r"|what do you see(?: on (?:my|the) (?:screen|desktop))?"
    r"|what (?:windows|apps|programs|applications) (?:do i have|are|have i got) (?:open|running)"
    r"|what(?:s| is) open|which (?:windows|apps) are open|list (?:my |the )?(?:open )?windows)(?: right now| for me| please)?$")
FIND = re.compile(
    r"^(?:(?:can|could|do|will) you (?:actually |also )?(?:see|find|spot|show me|point (?:at|to)|highlight|look at)"
    r"|(?:show me|find|spot|highlight|outline|frame|mark|circle|flash|box|underline|indicate|point (?:at|to|out)|look at|where(?:s| is)|which one is|which is|show me which|tell me which)"
    r") (?:me )?(?:my |the |this |that )?(?P<what>.+?)(?: window| app| application| program)?(?: right now| for me| please| on my screen| on the screen)?$")
YES = re.compile(r"^(?:yes+|yeah+|yea+|yep|yup|ye+s*|correct|right|exactly|that(?:s| is) (?:it|the one|right)|this (?:one|is it)|(?:yes |yeah |yep )?(?:this|that)(?: one)?(?: right)?|thats? it|you got it|nice|perfect|good)(?: (?:this|that) one| it is| thats? it| right)?$")
# "what's in my terminal", "read my chrome", "summarize my chrome tab": look INSIDE a window (the name is checked later).
LOOK_IN = re.compile(
    r"^(?:what(?:s| is| are)|read|summari[sz]e|explain|describe|tell me (?:what(?:s| is) )?(?:in|on|about)|have a look (?:in|at)|look (?:in|inside)|check)"
    r"(?: what(?:s| is))?(?: (?:going on |written |open |happening |showing |shown )?(?:in|on|inside|of|at))? (?:my |the )(?P<what>.+?)"
    r"(?: window| tab| app| application)?(?: right now| for me| please| out loud| to me)?$")
# "what am I looking at", "what's on my screen", "read this to me", "what does this error say": the whole screen.
LOOK_ALL = re.compile(
    r"^(?:what am i (?:looking|staring) at|what(?:s| is) (?:this|that|going on(?: here| on my screen)?)|what does (?:this|that|it) say"
    r"|what(?:s| is) (?:on|showing on) (?:my|the) (?:whole |entire )?(?:screen|display|monitor|desktop)"
    r"|(?:read|describe|summari[sz]e|explain) (?:this|that|it|my screen|the screen|my display|what(?:s| is) on (?:my|the) screen|what you see)(?: out loud| to me| for me)?"
    r"|what do you see|tell me what you see|what(?:s| is) (?:the )?(?:error|problem|issue) (?:here|on (?:my|the) screen))(?: please)?$"
    r"|\b(?:on|in|at) (?:my|the) (?:whole |entire )?(?:screen|display|monitor)\b.*\b(?:what|why|how|read|tell|explain|summari[sz]e|error|says?)\b"
    r"|\b(?:what|why|how|read|tell|explain|summari[sz]e)\b.*\b(?:on|at) (?:my|the) (?:whole |entire )?(?:screen|display|monitor)$")
NO = re.compile(r"^(?:(?:no+|nope|nah)(?: .*)?|not (?:that|this) one|wrong (?:one|window)|(?:the )?(?:other|another|next) one|something else|not it|that(?:s| is) not it|try (?:the )?(?:other|another|next))(?: one)?$")


# "highlight the window", "highlight the window you're seeing", "highlight it", "highlight this": the window she just
# looked at (or the one in front), not a window with that name.
DEICTIC = re.compile(r"^(?:it|this|that|them|current|active|front|focused|top|same|last|(?:this |that |the |current |active |front |focused |top |same |last |one |other )*(?:window|one|app|thing|tab)(?: .*)?|(?:the )?(?:one|window) (?:you|that you).*)$")
WHOLE = re.compile(r"^(?:my |the |this |whole |entire |full )*(?:screen|desktop|display|monitor)$")


def norm(text: str) -> str:
    t = re.sub(r"[^\w\s'.]", " ", text.lower().replace("’", "'"))
    t = re.sub(r"\s+", " ", t.replace("'", "")).strip(" .")
    for _ in range(2):
        t = LEAD.sub("", t).strip()
    return t


@dataclass
class Win:
    id: str
    title: str
    cls: str  # "instance.Class" lower-cased, e.g. "navigator.firefox"
    x: int = 0
    y: int = 0
    w: int = 0
    h: int = 0
    hidden: bool = False
    active: bool = False

    def name(self) -> str:
        for part in self.cls.split("."):
            for key, nice in NICE.items():
                if key == part or key in self.cls:
                    return nice
        base = self.cls.split(".")[-1].replace("-", " ").replace("_", " ").strip()
        return base.capitalize() if base else (self.title or "a window")

    def words(self) -> str:
        return f"{self.cls} {self.title}".lower()


@dataclass
class Action:
    kind: str  # "overview", "find", "look", "yes", "no"
    what: str = ""  # for find / look: the window ("" = the whole screen, or the one just confirmed)


def parse(text: str, pending: bool = False) -> Action | None:
    t = norm(text)
    if not t or len(t.split()) > 12:
        return None
    if pending:
        if YES.match(t):
            return Action("yes")
        if NO.match(t):
            return Action("no")
    if SEE_SCREEN.match(t) and not t.startswith(("what do you see", "what is on", "whats on", "what is open on")):
        return Action("overview")
    if re.match(r"^(?:which|what) (?:window|one|app) (?:are|is|were|was) (?:you|it) (?:looking at|seeing|reading|using|talking about)$", t):
        return Action("find", "")
    if LOOK_ALL.search(t):
        return Action("look")
    m = LOOK_IN.match(t)
    if m:
        what = re.sub(r"^(?:my|the)\s+", "", m.group("what").strip())
        if what and what not in ("screen", "it", "this", "that"):
            return Action("look", what)
    m = FIND.match(t)
    if m:
        what = re.sub(r"^(?:my|the|a|an)\s+", "", m.group("what").strip())
        what = re.sub(r"\s+(?:window|windows|app|tab|tabs)$", "", what)
        if WHOLE.match(what) and what not in ("screen",) or what == "screen":
            return Action("find", "@screen")
        if DEICTIC.match(what):
            return Action("find", "")  # the window she just looked at, or the one in front
        if what and what not in ("him", "her"):
            return Action("find", what)
    return None


def matches(what: str, wins: list[Win]) -> list[Win]:
    """Windows that are `what`, the one in front first."""
    key = what.lower().strip()
    needles = ALIASES.get(key) or ((key,) if key else ())
    out = [w for w in wins if any(n in w.words() for n in needles)]
    if not out and len(key) > 3:  # "the pdf", "the report": by the title
        out = [w for w in wins if key in w.title.lower()]
    return sorted(out, key=lambda w: (not w.active, w.hidden))


def known_or(what: str) -> str:
    """The name the model gave for a window; "screen" means the whole screen."""
    return "" if what.strip().lower() in ("screen", "the screen", "") else what.strip().lower()


def known(what: str) -> bool:
    return what.lower().strip() in ALIASES


def say_list(names: list[str]) -> str:
    uniq = list(dict.fromkeys(names))
    if len(uniq) <= 1:
        return "".join(uniq)
    return ", ".join(uniq[:-1]) + " and " + uniq[-1]


def default_query(argv: list[str]) -> str:
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=4).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def list_windows(query: Callable[[list[str]], str] = default_query) -> list[Win]:
    """Real top-level windows, back to front, from the window manager's own list."""
    ids = re.findall(r"0x[0-9a-fA-F]+", query(["xprop", "-root", "_NET_CLIENT_LIST_STACKING"]))
    active = re.search(r"0x[0-9a-fA-F]+", query(["xprop", "-root", "_NET_ACTIVE_WINDOW"]))
    wins = []
    for i in ids:
        p = query(["xprop", "-id", i, "WM_CLASS", "_NET_WM_STATE", "_NET_FRAME_EXTENTS", "_NET_WM_NAME", "WM_NAME", "_NET_WM_WINDOW_TYPE"])
        cls = re.search(r'WM_CLASS\(STRING\) = "([^"]*)", "([^"]*)"', p)
        if not cls:
            continue
        cls_s = f"{cls.group(1)}.{cls.group(2)}".lower()
        if any(c in cls_s for c in IGNORE_CLASS) or re.search(r"_NET_WM_WINDOW_TYPE_(DOCK|DESKTOP|SPLASH|NOTIFICATION|TOOLTIP|MENU)", p):
            continue
        title = re.search(r'_NET_WM_NAME\(UTF8_STRING\) = "(.*)"', p) or re.search(r'WM_NAME\(\w+\) = "(.*)"', p)
        geo = query(["xwininfo", "-id", i])
        try:
            x = int(re.search(r"Absolute upper-left X:\s+(-?\d+)", geo).group(1))
            y = int(re.search(r"Absolute upper-left Y:\s+(-?\d+)", geo).group(1))
            w = int(re.search(r"Width:\s+(\d+)", geo).group(1))
            h = int(re.search(r"Height:\s+(\d+)", geo).group(1))
        except AttributeError:
            continue
        fe = re.search(r"_NET_FRAME_EXTENTS\(CARDINAL\) = (\d+), (\d+), (\d+), (\d+)", p)
        left, right, top, bottom = (int(v) for v in fe.groups()) if fe else (0, 0, 0, 0)
        wins.append(Win(i, title.group(1) if title else "", cls_s, x - left, y - top, w + left + right, h + top + bottom,
                        hidden="_NET_WM_STATE_HIDDEN" in p, active=bool(active and int(active.group(0), 16) == int(i, 16))))
    return [w for w in reversed(wins) if w.w > 40 and w.h > 40]  # front first


def default_flash(w: Win) -> None:
    subprocess.Popen(["/usr/bin/python3", str(HIGHLIGHT), str(w.x), str(w.y), str(w.w), str(w.h), "2"],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def available() -> bool:
    """Windows can be listed only on an X11 desktop with xprop (Wayland hides other programs' windows)."""
    return bool(os.environ.get("DISPLAY")) and shutil.which("xprop") is not None and shutil.which("xwininfo") is not None


SHOT_WIDTH = 1600  # wider than this is shrunk: the model reads it fine and answers sooner


def _is_black(path: Path) -> bool:
    """A capture with nothing in it (the root window can read as all black while a compositor draws the real screen)."""
    out = default_query(["identify", "-format", "%[fx:maxima]", str(path)]).strip()
    try:
        return float(out) < 0.01
    except ValueError:
        return False


def capture(w: Win | None, run: Callable[[list[str]], int] | None = None, wins: list[Win] | None = None) -> tuple[Path | None, str]:
    """A PNG of one window (or the whole screen) in a private folder only you can open. Returns (path, "") or
    (None, what to say). The caller deletes the folder (shutil.rmtree(path.parent)) as soon as the answer is done.
    If the screen itself reads back black, the picture is built from the windows' own pictures instead."""
    if shutil.which("import") is None:
        return None, "I can't take pictures of the screen: ImageMagick isn't installed."
    do = run or (lambda a: subprocess.run(a, capture_output=True, timeout=15).returncode)
    folder = Path(tempfile.mkdtemp(prefix="phantom-voice-shot-"))
    os.chmod(folder, 0o700)
    out = folder / "screen.png"
    shrink = ["-resize", f"{SHOT_WIDTH}x>", f"png:{out}"]
    argv = ["import", "-window", "root"]
    if w is not None:
        argv += ["-crop", f"{w.w}x{w.h}+{max(w.x, 0)}+{max(w.y, 0)}", "+repage"]
    ok = do(argv + shrink) == 0 and out.exists()
    if run is None and ok and _is_black(out):
        ok = False
        if w is not None and w.id != "root" and do(["import", "-window", w.id] + shrink) == 0 and out.exists() and not _is_black(out):
            ok = True  # that one window's own picture
        elif w is None and wins:
            ok = compose(wins, out, do)
    if not ok or not out.exists():
        shutil.rmtree(folder, ignore_errors=True)
        return None, "Sorry, the screen picture didn't work."
    return out, ""


def compose(wins: list[Win], out: Path, do: Callable[[list[str]], int]) -> bool:
    """The screen from each visible window's own picture, back to front, on a canvas the size of the screen."""
    shown = [w for w in reversed(wins) if not w.hidden and w.id != "root"]
    if not shown:
        return False
    width = max(w.x + w.w for w in shown) if shown else 1920
    height = max(w.y + w.h for w in shown) if shown else 1080
    argv = ["convert", "-size", f"{max(width, 1)}x{max(height, 1)}", "xc:black"]
    pieces = []
    for i, w in enumerate(shown):
        piece = out.parent / f"w{i}.png"
        if do(["import", "-window", w.id, f"png:{piece}"]) == 0 and piece.exists():
            argv += ["(", str(piece), "-geometry", f"+{max(w.x, 0)}+{max(w.y, 0)}", ")", "-composite"]
            pieces.append(piece)
    if not pieces:
        return False
    ok = do(argv + ["-resize", f"{SHOT_WIDTH}x>", f"png:{out}"]) == 0 and out.exists()
    for piece in pieces:
        piece.unlink(missing_ok=True)
    return ok


def forget(path: Path | None) -> None:
    if path is not None:
        shutil.rmtree(path.parent, ignore_errors=True)


def active_window() -> str | None:
    """The window in front, as xdotool's decimal id."""
    out = default_query(["xdotool", "getactivewindow"]).strip()
    return out if out.isdigit() else None


def restore_window(win: str | None) -> bool:
    """Put a window back in front (it was covered to look at or click in another one). False: nothing to do."""
    if not win or active_window() == win:
        return False
    try:
        if subprocess.run(["xdotool", "getwindowname", win], capture_output=True, timeout=3).returncode != 0:
            return False  # closed meanwhile
        return subprocess.run(["xdotool", "windowactivate", win], capture_output=True, timeout=3).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def default_raise(w: Win) -> None:
    default_query(["xdotool", "windowactivate", w.id])


@dataclass
class Screen:
    """What she says and does about the screen. `windows` and `flash` can be replaced (the tests do)."""
    windows: Callable[[], list[Win]] = list_windows
    flash: Callable[[Win], None] = default_flash
    clock: Callable[[], float] = time.monotonic
    queue: list[Win] = field(default_factory=list)  # windows she could mean, the one just shown first
    asked_at: float = -1e9
    chosen: Win | None = None
    looked: Win | None = None  # the window of her last picture ("highlight the window you're seeing")
    tries: int = 0

    def waiting(self) -> bool:
        return bool(self.queue) and self.clock() - self.asked_at < PENDING_FOR

    def parse(self, text: str) -> Action | None:
        act = parse(text, self.waiting())
        if act is not None and act.kind in ("find", "look") and act.what and not act.what.startswith("@") and not known(act.what):
            # "find my keys", "show me the report": only when a window really has that name, else not for her
            if not matches(act.what, self.windows()):
                return None
        return act

    def target(self, what: str) -> tuple[Win | None, str]:
        """Which window a "what's in ..." is about: the one named, else the one you just confirmed (if still open),
        else (for "what's on my screen") None = the whole screen. Returns (window, "" or what to say instead)."""
        wins = [w for w in self.windows() if not w.hidden]
        if what:
            found = matches(what, wins)
            if not found:
                return None, f"I don't see {what} open right now."
            return found[0], ""
        if self.chosen is not None and any(w.id == self.chosen.id for w in wins):
            return next(w for w in wins if w.id == self.chosen.id), ""
        return None, ""

    def saw(self, name: str) -> None:
        """The reply to a picture said which window it read ("SEEN: Ember"): that is the one "highlight it" means."""
        name = name.strip(" .*_`").lower()
        if not name or name in ("screen", "the screen", "whole screen", "desktop"):
            return
        found = matches(name, [w for w in self.windows() if not w.hidden])
        if found:
            self.looked = found[0]

    def picture(self, what: str, raise_window: Callable[[Win], None] | None = default_raise) -> tuple[Path | None, str, str]:
        """Take the picture a "look" needs. Returns (path, spoken_error, what_it_shows)."""
        if self.blind():
            return None, self.BLIND, ""
        w, err = self.target(what)
        if err:
            return None, err, ""
        before = None
        if w is not None and not w.active and raise_window is not None:
            before = active_window()
            raise_window(w)  # it may be behind another window: bring it forward so the picture shows it
            time.sleep(0.6)
        path, err = capture(w, wins=self.windows() if w is None else None)
        if before is not None:
            restore_window(before)  # and give the owner's window back, as it was
        if path is not None:
            self.looked = w
        return path, err, (w.name() if w else "the whole screen")

    def known_or(self, what: str) -> str:
        return known_or(what)

    def blind(self) -> bool:
        return self.windows is list_windows and not available()

    BLIND = "I can't see your windows on this kind of desktop yet. It only works with the X11 desktop."

    def do(self, act: Action) -> tuple[bool, str]:
        if self.blind() and act.kind in ("overview", "find"):
            return False, self.BLIND
        if act.kind == "overview":
            return self.overview()
        if act.kind == "find":
            return self.find(act.what)
        if act.kind == "yes":
            return self.yes()
        return self.no()

    def overview(self) -> tuple[bool, str]:
        wins = [w for w in self.windows() if not w.hidden]
        self.queue = []
        if not wins:
            return True, "Yeah, I can see it, and it's empty right now. No windows open."
        front = wins[0]
        names = [w.name() for w in wins]
        n = len(list(dict.fromkeys(names)))
        lead = "Yep, I can see it!"
        if n == 1:
            return True, f"{lead} Just {names[0]} is open, and it's in front."
        return True, f"{lead} You've got {say_list(names[:6])} open, and {front.name()} is in front."

    def screen_frame(self) -> Win:
        out = default_query(["xwininfo", "-root"])
        try:
            w, h = (int(re.search(rf"{k}:\s+(\d+)", out).group(1)) for k in ("Width", "Height"))
        except AttributeError:
            w, h = 1920, 1080
        return Win("root", "screen", "screen", 0, 0, w, h)

    def point_at(self, what: str) -> tuple[bool, str]:
        """"Highlight the window" / "highlight it" / "highlight my screen": no search, just draw the frame."""
        if what == "@screen":
            self.flash(self.screen_frame())
            return True, "There, that's your whole screen."
        wins = [w for w in self.windows() if not w.hidden]
        ids = {w.id: w for w in wins}
        for w in (self.looked, self.chosen):
            if w is not None and w.id in ids:
                self.flash(ids[w.id])
                return True, f"Here it is, {w.name()}."
        if self.looked is None and self.chosen is None and wins:
            front = next((w for w in wins if w.active), wins[0])
            self.flash(front)
            return True, f"This is the one in front, {front.name()}."
        return False, "I don't have a window in mind yet. Tell me which one, like my terminal."

    def find(self, what: str) -> tuple[bool, str]:
        if what == "" or what.startswith("@"):
            return self.point_at(what)
        found = matches(what, self.windows())
        shown = [w for w in found if not w.hidden]
        label = what if what not in ALIASES else {"chrome": "Chrome", "firefox": "Firefox", "claude": "Claude", "whatsapp": "WhatsApp"}.get(what, what)
        if not found:
            self.queue = []
            return False, f"I don't see {label} open right now."
        if not shown:
            self.queue = []
            return True, f"I see {label}, but it's minimized, so there's nothing to point at."
        self.queue, self.tries, self.asked_at = shown, 0, self.clock()
        self.flash(shown[0])
        more = f" I can see {len(shown)} of them, so tell me if it's another one." if len(shown) > 1 else ""
        return True, f"Yeah, this one, right?{more}"

    def yes(self) -> tuple[bool, str]:
        w = self.queue[0] if self.queue else None
        self.chosen, self.queue = w, []
        return True, f"Got it, {w.name()}." if w else "Okay!"

    def no(self) -> tuple[bool, str]:
        self.queue = self.queue[1:]
        if not self.queue:
            return True, "That was the only one I could see. Tell me which window you mean."
        self.asked_at = self.clock()
        self.flash(self.queue[0])
        return True, "How about this one?"


if __name__ == "__main__":  # python screen.py [name]: print what she sees, or flash that window
    s = Screen()
    for w in s.windows():
        print(w.id, w.name(), "|", w.title, (w.x, w.y, w.w, w.h), "hidden" if w.hidden else "", "FRONT" if w.active else "")
    if len(sys.argv) > 1:
        print(s.find(" ".join(sys.argv[1:])))
        time.sleep(3)
