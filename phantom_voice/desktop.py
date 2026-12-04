"""Control of the desktop by voice: open apps, folders and web pages, switch to or close a window, the volume, the
music, a screenshot, locking the screen.

Two ways in, one way out:
- a whole-utterance command ("open firefox", "volume up") is recognised here at once, with no question to Claude;
- anything less plain goes to Claude, which may start its reply with `ACTION:` lines (text.head_actions).
Both end in `Desktop.do`, which only knows a fixed list of actions. Nothing here runs a shell or a command made of
words: an app is launched only through its menu entry (a .desktop file), a URL only if it is http(s), a folder only
if it is inside the home folder. No shutdown, reboot, killing, deleting or running commands.
"""
from __future__ import annotations

import difflib
import os
import re
import shlex
import shutil
import subprocess
import threading
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

HOME = Path.home()
APP_DIRS = [Path("/usr/share/applications"), Path("/usr/local/share/applications"),
            HOME / ".local/share/applications"]  # later ones override earlier ones with the same id
VERBS = ("open_app", "open_url", "open_folder", "close_app", "focus_app", "volume", "media", "screenshot", "lock_screen", "look", "computer")
MAX_ACTIONS = 3  # per reply from Claude
SURE = 70        # a match at least this good is acted on; below, the closest name is offered instead
STRICT = 85      # for softer phrasings ("start ...", "switch to ...", "close ..."): the name itself
# Entries that would ask for root (a password prompt by voice is never what was meant).
PRIVILEGED = re.compile(r"\b(?:sudo|pkexec|gksu|gksudo|kdesu|su-to-root)\b")


@dataclass
class App:
    id: str
    name: str
    generic: str = ""
    keywords: list[str] = field(default_factory=list)
    categories: list[str] = field(default_factory=list)
    exec: str = ""
    wmclass: str = ""
    helper: str = ""  # for the desktop's default apps: exo-open --launch <helper>
    terminal: bool = False  # runs inside a terminal (Vim): a window app of the same kind is preferred

    def classes(self) -> list[str]:
        """Words that may be in this app's window class (for switching to it or closing it)."""
        out = []
        if self.wmclass:
            out.append(self.wmclass)
        try:
            argv = shlex.split(self.exec)
        except ValueError:
            argv = []
        if argv and argv[0] not in ("exo-open", "env", "sh", "bash", "flatpak", "/usr/share/kali-menu/exec-in-shell"):
            out.append(Path(argv[0]).name)
        out.append(self.id.rsplit(".", 1)[-1])
        return [c.lower() for c in dict.fromkeys(out) if re.fullmatch(r"[A-Za-z0-9._-]{2,40}", c)]


def _words(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9+]+", " ", s.lower())).strip()


def _compact(s: str) -> str:
    return re.sub(r"[^a-z0-9+]", "", s.lower())


def read_desktop_file(path: Path) -> dict[str, str]:
    """The [Desktop Entry] group only (not the actions: Chrome's "New Window", Thunar's "Trash"), unlocalised keys."""
    out: dict[str, str] = {}
    group = None
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return out
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("["):
            group = line
            continue
        if group != "[Desktop Entry]" or "=" not in line or line.startswith("#"):
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        if "[" not in k:
            out.setdefault(k, v.strip())
    return out


# The desktop's own default apps, launched the way Xfce does (its "preferred applications").
SPECIALS = {  # helper, what opening it is called, menu category, what its window is called, window classes
    "browser": ("WebBrowser", "your browser", "WebBrowser", "the browser", "firefox chrome chromium brave"),
    "terminal": ("TerminalEmulator", "a terminal", "TerminalEmulator", "the terminal",
                 "qterminal xfce4-terminal terminator gnome-terminal konsole kitty alacritty tilix xterm"),
    "file manager": ("FileManager", "the file manager", "FileManager", "the file manager", "thunar nautilus dolphin nemo pcmanfm"),
    "mail": ("MailReader", "your mail", "Email", "your mail", "thunderbird evolution"),
}
SPECIAL_WORDS = {
    "browser": "browser", "web browser": "browser", "internet": "browser", "the internet": "browser",
    "terminal": "terminal", "terminal emulator": "terminal", "command line": "terminal", "shell": "terminal",
    "console": "terminal", "term": "terminal", "terminal window": "terminal",
    "file manager": "file manager", "files": "file manager", "file explorer": "file manager", "explorer": "file manager",
    "file browser": "file manager", "my files": "file manager",
    "mail": "mail", "email": "mail", "e mail": "mail", "mail client": "mail", "email client": "mail",
}
# Kinds of app, matched by the menu's categories (for "a code editor" from Claude, "music player" by voice).
KINDS = {  # each kind: the first set of categories that some app has all of
    "code editor": [("IDE",), ("TextEditor",)], "editor": [("TextEditor",), ("IDE",)], "text editor": [("TextEditor",)],
    "ide": [("IDE",)], "music player": [("Audio", "Player"), ("Player",)], "media player": [("Player",)],
    "video player": [("Video", "Player"), ("Player",)], "image viewer": [("Graphics", "Viewer")],
    "calculator": [("Calculator",)],
}


class AppIndex:
    """The menu's apps: name, generic name, keywords, how to start it. Read again when a folder changes."""

    def __init__(self, dirs: list[Path] | None = None, which: Callable[[str], str | None] = shutil.which) -> None:
        self.dirs = list(APP_DIRS if dirs is None else dirs)
        self.which = which
        self._apps: dict[str, App] = {}
        self._stamp: tuple = ()

    def _mtimes(self) -> tuple:
        out = []
        for d in self.dirs:
            try:
                out.append(d.stat().st_mtime_ns)
            except OSError:
                out.append(None)
        return tuple(out)

    def apps(self) -> dict[str, App]:
        stamp = self._mtimes()
        if stamp != self._stamp or not self._apps:
            self._stamp, self._apps = stamp, self._load()
        return self._apps

    def _load(self) -> dict[str, App]:
        apps: dict[str, App] = {}
        for d in self.dirs:
            if not d.is_dir():
                continue
            for p in sorted(d.rglob("*.desktop")):
                did = str(p.relative_to(d))[: -len(".desktop")].replace("/", "-")
                e = read_desktop_file(p)
                if (e.get("Type", "Application") != "Application" or e.get("Hidden", "").lower() == "true"
                        or e.get("NoDisplay", "").lower() == "true" or not e.get("Name") or not e.get("Exec")):
                    apps.pop(did, None)  # a user's hidden copy hides the system one
                    continue
                if PRIVILEGED.search(e["Exec"]):
                    apps.pop(did, None)
                    continue
                if (t := e.get("TryExec")) and not (os.path.isabs(t) and os.access(t, os.X_OK)) and not self.which(t):
                    apps.pop(did, None)
                    continue
                apps[did] = App(did, e["Name"], e.get("GenericName", ""),
                                [k for k in e.get("Keywords", "").split(";") if k],
                                [c for c in e.get("Categories", "").split(";") if c], e["Exec"], e.get("StartupWMClass", ""),
                                terminal=e.get("Terminal", "").lower() == "true")
        return apps

    def special(self, key: str) -> App:
        helper, name, category, _the, classes = SPECIALS[key]
        return App(f"@{key}", name, categories=[category], wmclass=classes, helper=helper)

    def same_kind(self, app: App) -> list[App]:
        """For a default app ("the terminal"): every installed app of its kind, for finding its windows."""
        if not app.helper:
            return [app]
        cat = SPECIALS[app.id[1:]][2]
        known = [App(app.id, app.name, wmclass=c) for c in app.wmclass.split()]
        return known + [a for a in self.apps().values() if cat in a.categories]

    def score(self, q: str, a: App) -> int:
        qw, qc = _words(q), _compact(q)
        name, namec = _words(a.name), _compact(a.name)
        if not qc:
            return 0
        if qc == namec:
            return 100
        if qc == _compact(a.id) or qc == _compact(a.id.rsplit(".", 1)[-1]):
            return 95
        nwords = name.split()
        if qw and nwords and qw.split() == nwords[: len(qw.split())]:  # "firefox" -> "Firefox ESR"
            return 90
        if qc in (_compact(c) for c in a.classes()):  # the program's name ("thunar --bulk-rename" is not Thunar)
            return 88
        if len(qc) >= 4 and namec.startswith(qc):  # "burp" -> "burpsuite"
            return 85
        if qw and set(qw.split()) <= set(re.sub(r"[^a-z0-9+ -]", "", a.name.lower()).split()) and len(qc) >= 4:
            return 86  # whole words of the name: "chrome" -> "Google Chrome" (but "scan" is not "Ike-Scan")
        if a.generic and qc == _compact(a.generic):
            return 78
        if any(qc == _compact(k) for k in a.keywords):
            return 72
        best = max(difflib.SequenceMatcher(None, qc, namec).ratio(),
                   difflib.SequenceMatcher(None, qc, _compact(a.id.rsplit(".", 1)[-1])).ratio())
        return int(best * 75) if best >= 0.8 else int(best * 50)

    def find(self, query: str, sure: int = SURE) -> tuple[App | None, App | None]:
        """(the app, if one is a match at least `sure` good; else None, the closest one to suggest, if any)."""
        q = _words(query)
        q = re.sub(r"^(?:the|a|an|my) ", "", q)
        q = re.sub(r" (?:app|application|program|window|windows)$", "", q).strip()
        if not q or len(q) > 50:
            return None, None
        if q in SPECIAL_WORDS:
            return self.special(SPECIAL_WORDS[q]), None
        apps = list(self.apps().values())
        if q in KINDS:
            for cats in KINDS[q]:
                hits = sorted((a for a in apps if set(cats) <= set(a.categories)), key=lambda a: (a.terminal, len(a.name), a.id))
                if hits:
                    return hits[0], None
        if not apps:
            return None, None
        # Ties: the shorter name ("Firefox ESR" before "Firefox ESR Private Window"), then the id.
        ranked = sorted(apps, key=lambda a: (-self.score(q, a), len(a.name), a.id))
        top = ranked[0]
        if self.score(q, top) >= sure:
            return top, None
        def likeness(a: App) -> float:
            return max(difflib.SequenceMatcher(None, _compact(q), c).ratio()
                       for c in (_compact(a.name), _compact(a.id.rsplit(".", 1)[-1]).removeprefix("kali")))
        near = max(apps, key=lambda a: (likeness(a), -len(a.name)))
        hint = near if likeness(near) >= 0.65 else None
        return None, hint


# ---------------------------------------------------------------------------------------------- what was said --

@dataclass(frozen=True)
class Action:
    verb: str          # one of VERBS
    arg: str = ""      # app name, URL, folder path, volume or media word
    sure: bool = True  # False: an app that was not found; the reply says so (and suggests the closest one)


_LEAD = re.compile(r"^(?:okay|ok|alright|hey|hi|yo|so|um|uh|phantom|jarvis|please|can you|could you|would you|will you|"
                   r"go ahead and|i want you to|i'd like you to|i need you to|just|quickly|now)\b ?")
_TAIL = re.compile(r" ?\b(?:please|now|for me|thanks|thank you|right now|real quick|quickly|again)$")
# Words that make the rest a description rather than a name: "open something I can edit code in", "open a port in
# firefox". Those go to Claude.
FUNCTION_WORDS = set("""something anything some any that which where what how why when who whose with without in on
for from into onto about of to by at if i me i'm you it its it's this these those can could should would do does port
ports file files socket connection tab tabs page link up new another""".split())
FOLDERS = {"home": None, "download": "DOWNLOAD", "downloads": "DOWNLOAD", "document": "DOCUMENTS",
           "documents": "DOCUMENTS", "desktop": "DESKTOP", "picture": "PICTURES", "pictures": "PICTURES",
           "music": "MUSIC", "video": "VIDEOS", "videos": "VIDEOS", "templates": "TEMPLATES", "public": "PUBLICSHARE",
           "projects": "PROJECTS", "screenshots": "PICTURES"}
SITES = {"youtube": "https://www.youtube.com", "google": "https://www.google.com", "gmail": "https://mail.google.com",
         "github": "https://github.com", "wikipedia": "https://www.wikipedia.org", "reddit": "https://www.reddit.com",
         "hack the box": "https://www.hackthebox.com", "hackthebox": "https://www.hackthebox.com",
         "try hack me": "https://tryhackme.com", "tryhackme": "https://tryhackme.com", "chatgpt": "https://chatgpt.com",
         "claude": "https://claude.ai", "stack overflow": "https://stackoverflow.com", "netflix": "https://www.netflix.com"}
TLDS = "com|org|net|io|dev|ai|co|uk|de|in|gov|edu|xyz|app|me|tv|info|sh|gg|so|ly|us|ca|fr|jp|ru|cn|it|es|nl|au|br|htb|thm"
DOMAIN = re.compile(rf"(?:https?://)?(?:[a-z0-9-]+\.)+(?:{TLDS})(?:/[a-z0-9._~/%-]*)?")
NUMBERS = {"zero": 0, "ten": 10, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
           "eighty": 80, "ninety": 90, "hundred": 100, "a hundred": 100, "one hundred": 100, "half": 50, "max": 100,
           "maximum": 100, "full": 100, "twenty five": 25, "seventy five": 75}


def normalize(text: str) -> str | None:
    """Lowercase plain words, dots kept inside names ("youtube.com"), digits and % kept; None when too long."""
    t = text.lower().replace("’", "'")
    t = re.sub(r" dot (" + TLDS + r")\b", r".\1", t)
    t = re.sub(r"[^a-z0-9'%./:_ -]+", " ", t)
    t = re.sub(r"(?<![a-z0-9])[.:/]|[.:/](?![a-z0-9/])", " ", t)  # sentence dots, not "youtube.com"
    t = re.sub(r"(?<=\d) ?(?:%|percent\b)", " percent", t)
    t = re.sub(r"\s+", " ", t).strip()
    if not t or len(t) > 80:
        return None
    for _ in range(4):
        t = _TAIL.sub("", _LEAD.sub("", t)).strip()
    return t


_OPEN = r"(?:open|launch|start|fire up|bring up|pull up|load|show me|give me|get me)"
_FOLDER = re.compile(r"(?:up )?(?:my |the |your )?(home|downloads?|documents?|desktop|pictures?|music|videos?|templates|"
                     r"public|projects|screenshots)(?: folder| directory| files)?")
VOLUME = [
    (re.compile(r"(?:turn |crank |pump )?(?:the )?(?:volume|sound|audio) up|turn (?:it|the volume|the sound|this|that) up|"
                r"turn up the (?:volume|sound|music)|(?:make it |a bit |a little )?louder|(?:increase|raise) the (?:volume|sound)|"
                r"(?:increase|raise) volume|volume higher"), "up"),
    (re.compile(r"(?:turn )?(?:the )?(?:volume|sound|audio) down|turn (?:it|the volume|the sound|this|that) down|"
                r"turn down the (?:volume|sound|music)|(?:make it |a bit |a little )?(?:quieter|softer)|"
                r"(?:decrease|lower|reduce) the (?:volume|sound)|(?:decrease|lower|reduce) volume|volume lower"), "down"),
    (re.compile(r"mute|mute (?:the |my )?(?:sound|volume|audio|computer|speakers?|laptop)|(?:sound|volume|audio) off"), "mute"),
    (re.compile(r"unmute|unmute (?:the |my )?(?:sound|volume|audio|computer|speakers?|laptop)|(?:sound|volume|audio) on"), "unmute"),
]
_VOL_SET = re.compile(r"(?:set |put |turn |change )?(?:the )?volume (?:to |at |on )?(?P<n>\d{1,3} percent|\d{1,3}|"
                      + "|".join(sorted(NUMBERS, key=len, reverse=True)) + r")(?: percent)?|(?P<max>max(?:imum)? volume|full volume)")
MEDIA = [
    (re.compile(r"pause|pause (?:the |my |this )?(?:music|song|track|playback|video|player)|stop (?:the |my |this )?(?:music|song|playback|video)"), "pause"),
    (re.compile(r"(?:play|resume|unpause)(?: (?:the |my )?(?:music|song|playback|video))?"), "play"),
    (re.compile(r"skip(?: (?:this |the )?(?:song|track|one))?|(?:play )?(?:the )?next (?:song|track)"), "next"),
    (re.compile(r"(?:previous|last|go back a|back a)(?: (?:song|track))|(?:play )?(?:the )?previous (?:song|track)|previous"), "previous"),
]
_NUM = r"(?:\d{1,3}|ten|fifteen|twenty|thirty|forty five|sixty|five)"
SEEK = re.compile(
    rf"(?:(?:go |skip |jump |fast )?(?:forward|ahead)|fast forward|skip|seek forward|forward it)(?: (?:the )?(?:song|video|track|it|music))?(?: (?:by |for )?(?P<n>{_NUM})(?: seconds?| secs?)?)?"
    rf"|(?P<back>go back|back|rewind|skip back|jump back|seek back|backward|backwards)(?: (?:the )?(?:song|video|track|it|music))?(?: (?:by |for )?(?P<m>{_NUM})(?: seconds?| secs?)?)?")
_SEEK_WORDS = {"five": 5, "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30, "forty five": 45, "sixty": 60}
SCREENSHOT = re.compile(r"(?:take|grab|capture|make|get|snap)(?: me)? (?:a |an )?(?:quick )?(?:screenshot|screen shot|screen capture|screengrab|"
                        r"picture of (?:the|my) screen)|screenshot|screen shot|capture (?:the |my )?screen|screenshot (?:this|the screen|my screen)")
LOCK = re.compile(r"lock (?:the |my )?(?:screen|computer|pc|laptop|desktop|session|machine)|lock screen|lock it|lock up")


def _target(x: str) -> str:
    x = re.sub(r"^(?:up |me |us )?(?:the |a |an |my |some )?", "", x)
    return re.sub(r" (?:app|application|program|window|for me|please)$", "", x).strip()


def _plain_name(x: str) -> bool:
    """A short name, not a description: "burp suite", "firefox"; not "something i can edit code in"."""
    words = x.split()
    return 0 < len(words) <= 4 and not (set(words) & FUNCTION_WORDS) and re.fullmatch(r"[a-z0-9+ ._-]+", x) is not None


def parse(text: str, index: AppIndex) -> Action | None:
    """The action, when the whole utterance is a desktop command; None (Claude answers) for anything else."""
    t = normalize(text)
    if t is None:
        return None
    if SCREENSHOT.fullmatch(t):
        return Action("screenshot")
    if LOCK.fullmatch(t):
        return Action("lock_screen")
    if (m := _VOL_SET.fullmatch(t)):
        n = 100 if m.group("max") else NUMBERS.get(m.group("n")) if m.group("n") in NUMBERS else int(m.group("n").split()[0])
        return Action("volume", str(min(100, n)))
    for pattern, word in VOLUME:
        if pattern.fullmatch(t):
            return Action("volume", word)
    for pattern, word in MEDIA:
        if pattern.fullmatch(t):
            return Action("media", word)
    if (m := SEEK.fullmatch(t)) and (m.group("n") or t not in ("skip", "back")):
        n = m.group("n") or m.group("m")
        secs = _SEEK_WORDS.get(n) if n in _SEEK_WORDS else int(n) if n else 10
        if secs and 0 < secs <= 600:
            return Action("media", f"seek:{-secs if m.group('back') else secs}")
    if (m := re.fullmatch(rf"(?P<v>{_OPEN}|go to|navigate to|browse to|visit) (?P<x>.+)", t)):
        x = m.group("x").strip()
        if (u := _url_from(x)) is not None:
            return Action("open_url", u)
        if (f := _FOLDER.fullmatch(x)) and (x.endswith(("folder", "directory", "files")) or f.group(1).startswith(("download", "document", "home"))):
            return Action("open_folder", FOLDERS[f.group(1)] or "HOME")
        if m.group("v") in ("go to", "navigate to", "browse to"):
            return _app_action("focus_app", _target(x), index, strict=True)
        x = _target(x)
        if x in SITES and index.find(x)[0] is None:
            return Action("open_url", SITES[x])
        if m.group("v") == "visit":
            return None
        # "start" and the "show me" family are soft: only a sure match is acted on here.
        return _app_action("open_app", x, index, strict=m.group("v") not in ("open", "launch", "fire up"))
    if (m := re.fullmatch(r"(?:close|quit|exit|shut) (?:down )?(?P<x>.+)", t)):
        return _app_action("close_app", _target(m.group("x")), index, strict=True)
    if (m := re.fullmatch(r"(?:switch|change|go back|flip) (?:back |over )?to (?P<x>.+)|focus(?: on)? (?P<y>.+)|"
                          r"bring (?P<z>.+) to the front", t)):
        x = _target(m.group("x") or m.group("y") or m.group("z"))
        return _app_action("focus_app", x, index, strict=True)
    return None


def _url_from(x: str) -> str | None:
    x = x.removeprefix("the ").removeprefix("website ").removesuffix(" website").removesuffix(" site")
    if DOMAIN.fullmatch(x):
        return x if x.startswith(("http://", "https://")) else "https://" + x
    return None


def _app_action(verb: str, x: str, index: AppIndex, strict: bool) -> Action | None:
    if x in SPECIAL_WORDS:  # "the file manager", "a terminal"
        return Action(verb, x)
    if not _plain_name(x):
        return None
    # Softer phrasings ("start a scan", "go to sleep") need a match by name, not by keyword or a near spelling.
    app, hint = index.find(x, sure=STRICT if strict else SURE)
    if app is not None:
        return Action(verb, x)
    # Not found: a plain "open burpsweet" or "open spotify" gets an honest answer (with the closest name); anything
    # softer, or longer without a near name ("open the pod bay doors"), is Claude's.
    return None if strict or (hint is None and len(x.split()) > 2) else Action(verb, x, sure=False)


# ----------------------------------------------------------------------------------- what Claude asked for --

def _clean(arg: str) -> str:
    return arg.strip().strip("`'\"*_").strip()


def check(verb: str, arg: str, home: Path = HOME) -> Action | None:
    """An ACTION line from Claude, checked: a whitelisted verb and an argument of the right kind, else None."""
    verb, arg = verb.strip().lower(), _clean(arg)
    if verb not in VERBS or len(arg) > 300 or re.search(r"[\x00-\x1f\x7f]", arg):
        return None
    if verb == "computer":
        return Action(verb) if not arg else None  # "ACTION: computer": hand this question to the screen controller
    if verb == "look":
        a = arg.lower()
        return Action(verb, "" if a in ("", "screen", "the screen", "everything") else a) if re.fullmatch(r"[a-z0-9 +._-]{0,60}", a) else None
    if verb in ("open_app", "close_app", "focus_app"):
        a = arg.lower()
        return Action(verb, a) if 0 < len(a) <= 60 and re.fullmatch(r"[a-z0-9][a-z0-9 +._-]*", a) else None
    if verb == "open_url":
        return Action(verb, arg) if safe_url(arg) else None
    if verb == "open_folder":
        p = safe_folder(arg, home)
        return Action(verb, str(p)) if p else None
    if verb == "volume":
        a = arg.lower().rstrip("%").strip()
        if a in ("up", "down", "mute", "unmute"):
            return Action(verb, a)
        return Action(verb, str(int(a))) if re.fullmatch(r"\d{1,3}", a) and int(a) <= 100 else None
    if verb == "media":
        a = arg.lower().replace("-", "_")
        if re.fullmatch(r"seek:-?\d{1,3}", a) and 0 < abs(int(a[5:])) <= 600:
            return Action(verb, a)
        a = {"play_pause": "toggle", "playpause": "toggle", "prev": "previous", "skip": "next", "stop": "pause"}.get(a, a)
        return Action(verb, a) if a in ("play", "pause", "toggle", "next", "previous") else None
    return Action(verb) if not arg else None  # screenshot, lock_screen take nothing


def safe_url(u: str) -> bool:
    if not u or len(u) > 500 or u.startswith("-") or re.search(r"[\s\x00-\x1f\x7f\\]", u):
        return False
    try:
        p = urllib.parse.urlsplit(u)
    except ValueError:
        return False
    return p.scheme in ("http", "https") and bool(p.hostname) and "@" not in p.netloc


def safe_folder(path: str, home: Path = HOME) -> Path | None:
    """A folder inside the home folder (after following links), that exists."""
    if not path or path.startswith("-"):
        return None
    p = Path(os.path.expanduser(path)) if path.startswith("~") else Path(path)
    if not p.is_absolute():
        p = home / p
    real, root = Path(os.path.realpath(p)), Path(os.path.realpath(home))
    if real != root and root not in real.parents:
        return None
    return real if real.is_dir() else None


# ------------------------------------------------------------------------------------------------ doing it --

def _child_env() -> dict[str, str]:
    """The desktop's environment, without this app's private Python."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("VIRTUAL_ENV", "PYTHONPATH", "PYTHONHOME", "PYTHONNOUSERSITE") and not k.startswith("PHANTOM_VOICE_")}
    venv = os.environ.get("VIRTUAL_ENV")
    if venv:
        env["PATH"] = os.pathsep.join(p for p in env.get("PATH", "").split(os.pathsep) if not p.startswith(venv))
    env.setdefault("DISPLAY", ":0")
    return env


def spawn(argv: list[str], wait: bool = False) -> int:
    """Run a program (never a shell): detached in its own session (closing Phantom Voice leaves it open), or waited
    for (a few seconds at most) when the order matters."""
    kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
              env=_child_env(), cwd=str(HOME))
    if wait:
        try:
            return subprocess.run(argv, timeout=4, **kw).returncode
        except (OSError, subprocess.TimeoutExpired):
            return 1
    try:
        p = subprocess.Popen(argv, start_new_session=True, **kw)
    except OSError:
        return 1
    threading.Thread(target=p.wait, daemon=True).start()  # reaped, never a zombie
    return 0


def query(argv: list[str]) -> str:
    """A program's output (only for reading: which windows are open, which players are running)."""
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=3, env=_child_env()).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def no_launch(log: Callable[..., None]) -> Callable[..., int]:
    """For tests (PHANTOM_VOICE_TEST_NOLAUNCH=1): log what would be run, run nothing."""
    def run(argv: list[str], wait: bool = False) -> int:
        log("would run:", " ".join(shlex.quote(a) for a in argv))
        return 0
    return run


def exec_argv(exec_line: str) -> list[str] | None:
    """A .desktop Exec line as a program and its arguments, without the %f/%u field codes."""
    try:
        argv = shlex.split(exec_line)
    except ValueError:
        return None
    out = []
    for a in argv:
        if re.fullmatch(r"%[a-zA-Z]", a):
            continue
        out.append(a.replace("%%", "%"))
    return [a for a in out if not re.search(r"%[fFuUdDnNickvm]", a)] or None


def _nice(name: str) -> str:
    return name.title() if name.islower() else name


def _label(app: App) -> str:
    """What an app's windows are called when spoken: "Firefox ESR", "the terminal"."""
    return SPECIALS[app.id[1:]][3] if app.helper else _nice(app.name)


class Desktop:
    """Does one checked action and says, in a few lively words, what happened. Every program run goes through
    `run` and every read through `query`, so tests can put fakes in their place."""

    def __init__(self, index: AppIndex | None = None, run: Callable[..., int] | None = None,
                 query: Callable[[list[str]], str] = query, which: Callable[[str], str | None] = shutil.which,
                 log: Callable[..., None] = print, home: Path = HOME) -> None:
        self.index = index or AppIndex(which=which)
        self.log = log
        if run is None:
            run = no_launch(log) if os.environ.get("PHANTOM_VOICE_TEST_NOLAUNCH") else spawn
        self.run, self.query, self.which, self.home = run, query, which, home
        self.turn = 0

    def parse(self, text: str) -> Action | None:
        return parse(text, self.index)

    def _pick(self, *lines: str) -> str:
        self.turn += 1
        return lines[self.turn % len(lines)]

    def do(self, act: Action) -> tuple[bool, str]:
        """(done, what to say). Never raises: a failure is something to say."""
        try:
            ok, line = getattr(self, act.verb)(act)
        except Exception as e:  # noqa: BLE001
            ok, line = False, "Hmm, that didn't work."
            self.log("action failed:", act.verb, repr(e))
        self.log(f"action: {act.verb} {act.arg}".rstrip(), "->", "done" if ok else "not done", "|", line)
        return ok, line

    # -- apps --
    def _not_found(self, name: str) -> tuple[bool, str]:
        _app, hint = self.index.find(name)
        if hint is not None:
            return False, f"I couldn't find an app called {name}. Did you mean {_nice(hint.name)}?"
        return False, f"Hmm, I couldn't find an app called {name}."

    def _launch(self, app: App, *args: str) -> bool:
        if app.helper:
            if self.which("exo-open"):
                return self.run(["exo-open", "--launch", app.helper, *args]) == 0
            fallback = {"WebBrowser": "x-www-browser", "TerminalEmulator": "x-terminal-emulator"}.get(app.helper)
            if fallback and self.which(fallback):
                return self.run([fallback, *args]) == 0
            return bool(args) and self.which("xdg-open") is not None and self.run(["xdg-open", *args]) == 0
        if self.which("gtk-launch"):
            return self.run(["gtk-launch", app.id]) == 0
        argv = exec_argv(app.exec)
        return bool(argv) and self.run(argv) == 0

    def open_app(self, act: Action) -> tuple[bool, str]:
        app, _ = self.index.find(act.arg)
        if app is None:
            return self._not_found(act.arg)
        if not self._launch(app):
            return False, f"Sorry, {_nice(app.name)} wouldn't start."
        name = _nice(app.name) if not app.helper else app.name
        return True, self._pick(f"Opening {name}.", f"Sure, opening {name}!", f"Here comes {name}!")

    # -- windows --
    def _windows(self, app: App) -> list[str]:
        classes = list(dict.fromkeys(c for a in self.index.same_kind(app) for c in a.classes()))
        if not classes:
            return []
        if self.which("wmctrl"):
            ids = []
            for line in self.query(["wmctrl", "-lx"]).splitlines():
                parts = line.split(None, 4)
                if len(parts) >= 3 and any(c in parts[2].lower() for c in classes):
                    ids.append(parts[0])
            return ids
        pattern = "|".join(re.escape(c).replace("\\-", "-") for c in classes)
        ids = self.query(["xdotool", "search", "--onlyvisible", "--class", pattern]).split()
        return [i for i in ids if i.isdigit() and self.query(["xdotool", "getwindowname", i]).strip()]

    def _window_tool(self) -> str | None:
        return "wmctrl" if self.which("wmctrl") else "xdotool" if self.which("xdotool") else None

    def focus_app(self, act: Action) -> tuple[bool, str]:
        app, _ = self.index.find(act.arg)
        if app is None:
            return self._not_found(act.arg)
        tool = self._window_tool()
        if tool is None:
            return False, "I can't switch windows yet: the wmctrl or xdotool package isn't installed."
        wins = self._windows(app)
        if not wins:  # not open yet: open it
            return self.open_app(Action("open_app", act.arg))
        w = wins[-1]
        argv = ["wmctrl", "-i", "-a", w] if tool == "wmctrl" else ["xdotool", "windowactivate", w]
        name = _label(app)
        if self.run(argv, wait=True) != 0:
            return False, f"Sorry, I couldn't switch to {name}."
        return True, self._pick(f"Here's {name}.", f"Switching to {name}.")

    def close_app(self, act: Action) -> tuple[bool, str]:
        app, _ = self.index.find(act.arg)
        if app is None:
            return self._not_found(act.arg)
        name = _label(app)
        tool = self._window_tool()
        if tool is None:
            return False, "I can't close windows yet: the wmctrl package isn't installed."
        wins = self._windows(app)[:4]
        if not wins:
            return False, f"{name[0].upper() + name[1:]} isn't open."
        closed = 0
        for w in wins:
            if tool == "wmctrl":
                closed += self.run(["wmctrl", "-i", "-c", w], wait=True) == 0
                continue
            # Old xdotool cannot ask a window to close: bring it to the front and press Alt+F4, but only if it
            # really is in front, so a window that refused focus is never the one closed by mistake.
            self.run(["xdotool", "windowactivate", "--sync", w], wait=True)
            if self.query(["xdotool", "getactivewindow"]).strip() != w:
                self.log("close: window", w, "did not come to the front; left open")
                continue
            closed += self.run(["xdotool", "key", "--clearmodifiers", "alt+F4"], wait=True) == 0
        if not closed:
            return False, f"Sorry, I couldn't close {name}."
        return True, self._pick(f"Closing {name}.", f"Okay, closing {name}.")

    # -- web and folders --
    def open_url(self, act: Action) -> tuple[bool, str]:
        if not safe_url(act.arg):
            return False, "I only open web links."
        host = (urllib.parse.urlsplit(act.arg).hostname or "").removeprefix("www.")
        tool = "xdg-open" if self.which("xdg-open") else "exo-open" if self.which("exo-open") else None
        if tool is None or self.run([tool, act.arg]) != 0:
            return False, "Sorry, I couldn't open the browser."
        return True, self._pick(f"Opening {host}.", f"Sure, here's {host}!")

    def _user_dir(self, key: str) -> Path:
        if key == "HOME":
            return self.home
        try:
            for line in (self.home / ".config/user-dirs.dirs").read_text().splitlines():
                if line.startswith(f"XDG_{key}_DIR="):
                    v = line.split("=", 1)[1].strip().strip('"').replace("$HOME", str(self.home))
                    return Path(v)
        except OSError:
            pass
        return self.home / {"DOWNLOAD": "Downloads", "PUBLICSHARE": "Public"}.get(key, key.title())

    def open_folder(self, act: Action) -> tuple[bool, str]:
        arg = act.arg
        path = self._user_dir(arg) if re.fullmatch(r"[A-Z]+", arg) else Path(arg)
        p = safe_folder(str(path), self.home)
        if p is None:
            return False, "Hmm, I couldn't find that folder."
        tool = "exo-open" if self.which("exo-open") else "xdg-open" if self.which("xdg-open") else None
        if tool is None or self.run([tool, str(p)]) != 0:
            return False, "Sorry, I couldn't open the folder."
        name = "your home folder" if p == Path(os.path.realpath(self.home)) else f"your {p.name} folder"
        return True, self._pick(f"Opening {name}.", f"Here's {name}!")

    # -- sound --
    def volume(self, act: Action) -> tuple[bool, str]:
        a = act.arg
        if self.which("wpctl"):
            sink = "@DEFAULT_AUDIO_SINK@"
            cmds = {"up": [["wpctl", "set-mute", sink, "0"], ["wpctl", "set-volume", "-l", "1.0", sink, "10%+"]],
                    "down": [["wpctl", "set-volume", sink, "10%-"]],
                    "mute": [["wpctl", "set-mute", sink, "1"]], "unmute": [["wpctl", "set-mute", sink, "0"]]}
            set_to = lambda n: [["wpctl", "set-mute", sink, "0"], ["wpctl", "set-volume", "-l", "1.0", sink, f"{n / 100:.2f}"]]
        elif self.which("pactl"):
            sink = "@DEFAULT_SINK@"
            cmds = {"up": [["pactl", "set-sink-mute", sink, "0"], ["pactl", "set-sink-volume", sink, "+10%"]],
                    "down": [["pactl", "set-sink-volume", sink, "-10%"]],
                    "mute": [["pactl", "set-sink-mute", sink, "1"]], "unmute": [["pactl", "set-sink-mute", sink, "0"]]}
            set_to = lambda n: [["pactl", "set-sink-mute", sink, "0"], ["pactl", "set-sink-volume", sink, f"{n}%"]]
        else:
            return False, "I can't change the volume: neither wpctl nor pactl is installed."
        steps = cmds.get(a) or (set_to(min(100, int(a))) if a.isdigit() else None)
        if steps is None:
            return False, "Hmm, I didn't get what to do with the volume."
        if not all(self.run(c, wait=True) == 0 for c in steps):
            return False, "Sorry, I couldn't change the volume."
        return True, {"up": "Turning it up!", "down": "Turning it down.", "mute": "Muted.",
                      "unmute": "Sound's back on!"}.get(a) or f"Volume at {a} percent."

    def seek(self, secs: int) -> tuple[bool, str]:
        """Jump the playing track forward or back by `secs` seconds, through MPRIS (Chrome and most players offer it)."""
        said = f"Skipped ahead {secs} seconds!" if secs > 0 else f"Back {-secs} seconds."
        if self.which("playerctl"):
            ok = self.run(["playerctl", "position", f"{abs(secs)}{'+' if secs > 0 else '-'}"], wait=True) == 0
            return (True, said) if ok else (False, "Nothing's playing that I can seek in.")
        if not self.which("gdbus"):
            return False, "I can't seek: neither playerctl nor gdbus is installed."
        out = self.query(["gdbus", "call", "--session", "--dest", "org.freedesktop.DBus", "--object-path",
                          "/org/freedesktop/DBus", "--method", "org.freedesktop.DBus.ListNames"])
        players = re.findall(r"'(org\.mpris\.MediaPlayer2\.[A-Za-z0-9._-]+)'", out)
        for p in players:  # the one that is playing, else the first
            st = self.query(["gdbus", "call", "--session", "--dest", p, "--object-path", "/org/mpris/MediaPlayer2", "--method",
                             "org.freedesktop.DBus.Properties.Get", "org.mpris.MediaPlayer2.Player", "PlaybackStatus"])
            if "Playing" in st:
                players = [p]
                break
        if not players:
            return False, "Nothing's playing that I can seek in."
        ok = self.run(["gdbus", "call", "--session", "--dest", players[0], "--object-path", "/org/mpris/MediaPlayer2",
                       "--method", "org.mpris.MediaPlayer2.Player.Seek", str(secs * 1_000_000)], wait=True) == 0
        return (True, said) if ok else (False, "Sorry, the player didn't answer.")

    def media(self, act: Action) -> tuple[bool, str]:
        a = act.arg
        if a.startswith("seek:"):
            return self.seek(int(a[5:]))
        said = {"play": "Playing!", "pause": "Paused.", "toggle": "Okay.", "next": "Skipping ahead!", "previous": "Going back a track."}[a]
        if self.which("playerctl"):
            cmd = {"toggle": "play-pause"}.get(a, a)
            ok = self.run(["playerctl", cmd], wait=True) == 0
            return (True, said) if ok else (False, "Nothing's playing that I can control.")
        if not self.which("gdbus"):
            return False, "I can't control the music: the playerctl package isn't installed."
        out = self.query(["gdbus", "call", "--session", "--dest", "org.freedesktop.DBus", "--object-path",
                          "/org/freedesktop/DBus", "--method", "org.freedesktop.DBus.ListNames"])
        players = re.findall(r"'(org\.mpris\.MediaPlayer2\.[A-Za-z0-9._-]+)'", out)
        if not players:
            return False, "Nothing's playing that I can control."
        method = {"play": "Play", "pause": "Pause", "toggle": "PlayPause", "next": "Next", "previous": "Previous"}[a]
        targets = players if a == "pause" else players[:1]
        ok = [self.run(["gdbus", "call", "--session", "--dest", p, "--object-path", "/org/mpris/MediaPlayer2",
                        "--method", f"org.mpris.MediaPlayer2.Player.{method}"], wait=True) == 0 for p in targets]
        return (True, said) if any(ok) else (False, "Sorry, the player didn't answer.")

    # -- the screen --
    def screenshot(self, act: Action) -> tuple[bool, str]:
        folder = self._user_dir("PICTURES")
        if not folder.is_dir():
            folder = self.home
        where = "your Pictures folder" if folder != self.home else "your home folder"
        if self.which("xfce4-screenshooter"):
            ok = self.run(["xfce4-screenshooter", "-f", "-s", str(folder)]) == 0
        elif self.which("import"):
            import time
            ok = self.run(["import", "-window", "root", str(folder / time.strftime("Screenshot_%Y-%m-%d_%H-%M-%S.png"))]) == 0
        else:
            return False, "I can't take screenshots: xfce4-screenshooter isn't installed."
        return (True, f"Got it! Screenshot saved in {where}.") if ok else (False, "Sorry, the screenshot didn't work.")

    def lock_screen(self, act: Action) -> tuple[bool, str]:
        for argv in (["xflock4"], ["xdg-screensaver", "lock"], ["loginctl", "lock-session"]):
            if self.which(argv[0]) and self.run(argv) == 0:
                return True, "Locking the screen."
        return False, "Sorry, I couldn't lock the screen."
