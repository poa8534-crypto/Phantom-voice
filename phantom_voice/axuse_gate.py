"""The gate between Claude and axuse (the computer-use MCP server): the rules for what she may do on this computer.

Claude starts this file as its only MCP server (see computer.py); it starts axuse and passes JSON-RPC lines both ways,
but only after checking them:

- tools/list shows only the allowed tools; any other tool is refused, whatever Claude asks for;
- arguments that would reach outside the screen are refused: another browser binary or profile, a proxy, a remote
  browser, local files (file:, data: URLs), page JavaScript (ax_wait_for expression), the anti-bot "human" mode;
- at most PHANTOM_CU_MAX_CALLS tool calls per task;
- no typing or keys while a terminal or a "run command" box has the focus (that would be running commands);
- nothing that looks like a key or token is ever typed;
- clicks on Send, Submit, Buy, Delete, Sign in and the like, form submits, and typing into password fields are refused
  unless the owner said yes for this task (PHANTOM_CU_APPROVED=1, set by the app after a spoken yes).

The browser tools drive a separate Chrome with its own profile (not the owner's), kept open between tasks.

Standard library only, so it runs with any Python 3 and imports nothing from the package.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

DESKTOP_TOOLS = (
    "ax_desktop_screenshot", "ax_desktop_screen_info", "ax_desktop_click", "ax_desktop_type", "ax_desktop_press",
    "ax_desktop_scroll", "ax_desktop_windows", "ax_desktop_activate", "ax_desktop_drag", "ax_desktop_ax_snapshot",
    "ax_desktop_ax_click", "ax_desktop_ax_set", "ax_desktop_ax_read",
)
BROWSER_TOOLS = (
    "ax_open", "ax_navigate", "ax_go", "ax_tabs", "ax_observe", "ax_click", "ax_fill", "ax_type", "ax_press",
    "ax_scroll", "ax_select", "ax_screenshot", "ax_wait_for", "ax_dialog", "ax_close",
)
ALLOWED = frozenset(DESKTOP_TOOLS + BROWSER_TOOLS)
# Named so a test can show none of them ever gets through, even if a future axuse adds or renames tools.
FORBIDDEN = frozenset({
    "ax_evaluate", "ax_upload", "ax_solve_captcha", "ax_plugins", "ax_open_many", "ax_hover", "ax_drag",
    "ax_element_info", "ax_events",
})
# Arguments refused outright, per tool. Not in this list and not in the tool's schema: axuse refuses it itself.
BANNED_ARGS = {
    "ax_open": {"executable_path", "profile_dir", "cdp_url", "proxy", "proxy_bypass", "backend", "headless",
                "timezone", "lang"},
    "ax_wait_for": {"expression"},
}
STRIP_ARGS = {"human"}  # anti-bot humanizing: silently dropped, it changes nothing she needs
URL_OK = re.compile(r"^(?:https?://\S+|about:blank)$", re.I)

TERMINALS = re.compile(
    r"terminal|xterm|urxvt|rxvt|konsole|kitty|alacritty|terminator|tilix|qterminal|lxterminal|sakura|guake|tilda"
    r"|yakuake|wezterm|foot|^st$|st-256color|xfce4-appfinder|appfinder|krunner|gmrun|dmenu|rofi|ulauncher|albert"
    r"|synapse|grun|zenity", re.I)
COMMIT = re.compile(
    r"\b(?:send|submit|pay|payment|buy|purchase|order|checkout|check out|delete|remove|trash|erase|discard|uninstall"
    r"|sign in|signin|log ?in|sign up|register|password|passcode|pin code|confirm|post|publish|transfer|unsubscribe"
    r"|reply|tweet|share|apply|save changes|install|format|reset|wipe|subscribe|donate|accept)\b", re.I)
PASSWORD = re.compile(r"password|passcode|passphrase|\bpin\b|secret|one-time code|2fa|otp\b", re.I)
# A captcha on the page. Phantom never solves one itself (no third-party solver, no plugin): it hands the page to
# the owner to solve in their own visible window. Touching the widget still needs the owner's spoken yes.
CAPTCHA = re.compile(
    r"recaptcha|hcaptcha|turnstile|captcha|cf-chl|challenge-form|i'?m not a robot|are you (?:a )?human"
    r"|verify (?:that )?you(?:'re| are)?(?: a)? human|prove you(?:'re| are)? human|select all (?:images|squares)"
    r"|type the (?:characters|text|letters|code|word)|enter the (?:characters|code|text)(?: (?:you see|shown|above))?", re.I)
CAPTCHA_NOTE = (
    "[Phantom] A captcha is on this page. Phantom does not solve captchas. If getting past it is needed, bring the "
    "window to the front with ax_desktop_activate and ask the owner to solve it themselves in one short line, then "
    "wait and carry on; otherwise stop and tell the owner. Never click a captcha checkbox, tile or image, and never "
    "type into a captcha, without the owner's spoken yes.")
SECRET = re.compile(
    r"-----BEGIN [A-Z ]*(?:PRIVATE KEY|CERTIFICATE)|\bsk-[A-Za-z0-9_-]{16,}|\bgh[pousr]_[A-Za-z0-9]{20,}|\bAKIA[0-9A-Z]{16}"
    r"|\bxox[abpr]-[A-Za-z0-9-]{10,}|\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}|\b[A-Fa-f0-9]{32,}\b"
    r"|(?<![A-Za-z0-9+/])[A-Za-z0-9+/_-]{40,}={0,2}(?![A-Za-z0-9+/=])")
REF_LINE = re.compile(r"\[ref=([\w:.-]+)\]")


def strip_prefix(name: str) -> str:
    return name.split("__")[-1] if name.startswith("mcp__") else name


class Policy:
    """What one task may do. Pure checks plus the little state they need (refs seen, calls made)."""

    def __init__(self, max_calls: int = 25, approved: bool = False, active_window=None) -> None:
        self.max_calls, self.approved, self.calls = max_calls, approved, 0
        self.captcha = False  # a captcha has been seen on the page in this task
        self.refs: dict[str, str] = {}  # ref -> the text it was shown with (its role, name, value)
        self.active_window = active_window or active_window_class
        self.window_of_pid = window_of_pid
        self.scope = ""  # which window the next snapshot belongs to: every window's refs start at "ax0"

    # -- what was on screen --
    @staticmethod
    def scope_of(args: dict) -> str:
        """Which window a desktop accessibility call is about. Refs are only unique inside one window."""
        for key in ("name", "pid"):  # axuse resolves a name before a pid
            if args.get(key) not in (None, ""):
                return f"{key}:{args[key]}"
        return "front"

    def key(self, ref, scope: str | None = None) -> str:
        scope = self.scope if scope is None else scope
        return f"{scope}|{ref}" if scope and str(ref).startswith("ax") else str(ref)

    def learn(self, text: str) -> None:
        """Remember what each ref was shown as, from an observation (text lines) or an AT-SPI snapshot (JSON)."""
        if CAPTCHA.search(text):
            self.captcha = True
        for line in text.splitlines():
            for m in REF_LINE.finditer(line):
                self.refs[m.group(1)] = line.strip()[:300]
        try:
            data = json.loads(text)
        except ValueError:
            return

        def walk(v):
            if isinstance(v, dict):
                if isinstance(v.get("ref"), str):
                    self.refs[self.key(v["ref"])] = " ".join(str(v.get(k, "")) for k in ("role", "name", "title", "value", "text"))[:300]
                for x in v.values():
                    walk(x)
            elif isinstance(v, list):
                for x in v:
                    walk(x)
        walk(data)

    def shown(self, ref, args: dict | None = None) -> str:
        """What a ref was shown as. Desktop refs are looked up in the window the call names."""
        if ref is None:
            return ""
        scope = self.scope_of(args) if args is not None and str(ref).startswith("ax") else None
        exact = self.refs.get(self.key(ref, scope))
        if exact:
            return exact
        # Not seen under this spelling of the window: judge by every window that showed this ref (over-cautious is fine).
        return " ".join(v for k, v in self.refs.items() if k == str(ref) or k.endswith("|" + str(ref)))

    def known(self, ref) -> bool:
        return any(k == str(ref) or k.endswith("|" + str(ref)) for k in self.refs)

    # -- the check --
    def check(self, name: str, args: dict) -> tuple[str | None, dict]:
        """(why it is refused or None, the arguments to pass on)."""
        name = strip_prefix(name)
        if name not in ALLOWED:
            return f"{name} is not allowed for Phantom.", args
        if not isinstance(args, dict):
            return "arguments must be an object.", args
        self.calls += 1
        if self.calls > self.max_calls:
            return (f"Tool budget used up ({self.max_calls} calls). Stop now and tell the owner in one sentence what "
                    "is done and what is left."), args
        args = {k: v for k, v in args.items() if k not in STRIP_ARGS}
        banned = sorted(set(args) & BANNED_ARGS.get(name, set()))
        if banned:
            return f"{name}: {', '.join(banned)} is not allowed for Phantom.", args
        if name in ("ax_open", "ax_navigate"):
            url = str(args.get("url", "")).strip()
            if not URL_OK.match(url):
                return "Only http(s) web addresses (or about:blank) may be opened.", args
        typed = self.typed_text(name, args)
        if typed and SECRET.search(typed):
            return ("That text looks like a key, token or other secret: Phantom never types those. Tell the owner "
                    "to do it themselves."), args
        self.scope = self.scope_of(args) if name == "ax_desktop_ax_snapshot" else ""  # only a snapshot's reply teaches refs
        if name in ("ax_desktop_ax_click", "ax_desktop_ax_set"):
            if args.get("pid") not in (None, "") and not isinstance(args["pid"], (int, str)) or isinstance(args.get("pid"), bool):
                return "That process id is not valid.", args
            if not self.known(args.get("ref")):
                return "That element was not in a snapshot. Take ax_desktop_ax_snapshot of the window first.", args
        if name in ("ax_desktop_type", "ax_desktop_press", "ax_desktop_ax_set"):
            if name == "ax_desktop_ax_set":
                # It acts on the window named by pid or name, in the background: check THAT window, not the front one.
                if args.get("name"):
                    target = str(args["name"])
                elif args.get("pid") not in (None, ""):
                    target = self.window_of_pid(args["pid"])
                    if not target:
                        return "Could not tell which window that process owns, so no typing there.", args
                else:
                    target = self.active_window()
            else:
                target = self.active_window()
            if target is None:
                return "Could not tell which window has the focus, so no typing or keys right now.", args
            if TERMINALS.search(target) or (name == "ax_desktop_ax_set" and "terminal" in self.shown(args.get("ref"), args).lower()):
                return ("A terminal or command box has the focus: Phantom never types or presses keys there (that "
                        "would run commands). Tell the owner instead."), args
        if not self.approved and (why := self.needs_yes(name, args)):
            return (f"{why} needs the owner's spoken yes first. Do not do it another way: stop and ask, ending your "
                    "reply with: Should I go ahead?"), args
        return None, args

    @staticmethod
    def typed_text(name: str, args: dict) -> str:
        if name in ("ax_type", "ax_desktop_type"):
            return str(args.get("text", ""))
        if name in ("ax_desktop_ax_set",):
            return str(args.get("value", ""))
        if name == "ax_fill":
            return " ".join(str(f.get("value", "")) for f in args.get("fields") or [] if isinstance(f, dict))
        if name == "ax_dialog":
            return str(args.get("prompt_text", ""))
        return ""

    def needs_yes(self, name: str, args: dict) -> str | None:
        """Why this action needs the owner's yes first, or None."""
        def target_ref(key="target"):
            t = args.get(key)
            return t.get("ref") if isinstance(t, dict) else None
        if name == "ax_click" and CAPTCHA.search(self.shown(target_ref())):
            return "Touching a captcha (Phantom does not solve captchas; the owner does)"
        if name == "ax_desktop_ax_click" and CAPTCHA.search(self.shown(args.get("ref"), args)):
            return "Touching a captcha (Phantom does not solve captchas; the owner does)"
        if name == "ax_click" and COMMIT.search(self.shown(target_ref())):
            return f"Clicking {self.shown(target_ref())!r}"
        if name == "ax_desktop_ax_click" and COMMIT.search(self.shown(args.get("ref"), args)):
            return f"Clicking {self.shown(args.get('ref'), args)!r}"
        if name == "ax_fill":
            if args.get("submit"):
                return "Submitting a form"
            for f in args.get("fields") or []:
                if isinstance(f, dict) and PASSWORD.search(self.shown(f.get("ref"))):
                    return "Entering a password or code"
        if name == "ax_type":
            if CAPTCHA.search(self.shown(target_ref())):
                return "Typing into a captcha (the owner solves captchas, not Phantom)"
            if PASSWORD.search(self.shown(target_ref())):
                return "Entering a password or code"
            if args.get("submit") and COMMIT.search(self.shown(target_ref())):
                return "Submitting that"
        if name == "ax_desktop_ax_set" and PASSWORD.search(self.shown(args.get("ref"), args)):
            return "Entering a password or code"
        if name == "ax_dialog" and args.get("answer") == "accept":
            return "Accepting that dialog"
        return None


def active_window_class() -> str | None:
    """The focused window's class and title (e.g. 'xfce4-terminal Terminal - ~'), or None when it cannot be told."""
    if not shutil.which("xdotool"):
        return None
    try:
        out = subprocess.run(["xdotool", "getactivewindow", "getwindowclassname", "getactivewindow", "getwindowname"],
                             capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return " ".join(out.stdout.split()) if out.returncode == 0 else None


def window_of_pid(pid) -> str | None:
    """Class and title of the window a process owns (e.g. 'qterminal QTerminal - ~'), even when it is covered."""
    if not shutil.which("xdotool"):
        return None
    try:
        ids = subprocess.run(["xdotool", "search", "--pid", str(int(pid))], capture_output=True, text=True, timeout=3).stdout.split()
        parts = []
        for wid in ids[:6]:
            for what in ("getwindowclassname", "getwindowname"):
                out = subprocess.run(["xdotool", what, wid], capture_output=True, text=True, timeout=3)
                parts.append(out.stdout.strip())
        return " ".join(p for p in parts if p) or None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


# -- the browser she drives: her own Chrome and profile, kept open between tasks --
CHROMES = ("/usr/bin/google-chrome-stable", "/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser")


def chrome_alive(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1) as r:
            return r.status == 200
    except OSError:
        return False


def ensure_chrome(port: int, profile: Path) -> str | None:
    """The cdp_url of her Chrome, started (detached, so it outlives this task) when it is not running."""
    if chrome_alive(port):
        return f"http://127.0.0.1:{port}"
    exe = next((c for c in CHROMES if os.access(c, os.X_OK)), None)
    if exe is None:
        return None
    profile.mkdir(parents=True, exist_ok=True, mode=0o700)
    subprocess.Popen(["setsid", "-f", exe, f"--remote-debugging-port={port}", "--remote-debugging-address=127.0.0.1",
                      f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check", "about:blank"],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(60):
        time.sleep(0.25)
        if chrome_alive(port):
            return f"http://127.0.0.1:{port}"
    return None


def error_reply(msg_id, text: str) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "result": {"content": [{"type": "text", "text": text}], "isError": True}}


def main() -> int:
    env = os.environ
    node, cli = env.get("PHANTOM_CU_NODE", "node"), env.get("PHANTOM_CU_AXUSE", str(Path.home() / ".local/opt/axuse/src/cli.js"))
    allowed_now = set(filter(None, env.get("PHANTOM_CU_ONLY", "").split(","))) or set(ALLOWED)
    policy = Policy(int(env.get("PHANTOM_CU_MAX_CALLS", "25")), env.get("PHANTOM_CU_APPROVED") == "1")
    port = int(env.get("PHANTOM_CU_CHROME_PORT", "9339"))
    profile = Path(env.get("PHANTOM_CU_CHROME_PROFILE", str(Path.home() / ".local/state/phantom-voice/browser")))
    child_env = {k: env[k] for k in ("HOME", "PATH", "DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS",
                                     "XDG_RUNTIME_DIR", "LANG") if k in env}
    child_env.update(AXUSE_PLUGINS="", AXUSE_BACKEND="cdp", AXUSE_SERVER_MODE="0", AXUSE_AMBIENT_MOTION="0")
    child = subprocess.Popen([node, cli, "mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1,
                             env=child_env, cwd=str(Path(cli).parent))
    out_lock = threading.Lock()
    pending: dict = {}  # id -> method, for the replies that need looking at

    def send_up(obj) -> None:
        with out_lock:
            sys.stdout.write(json.dumps(obj) + "\n")
            sys.stdout.flush()

    def from_axuse() -> None:
        for line in child.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            method = pending.pop(msg.get("id"), None)
            res = msg.get("result")
            if method == "tools/list" and isinstance(res, dict):
                res["tools"] = [t for t in res.get("tools", []) if t.get("name") in allowed_now]
                for t in res["tools"]:  # the refused arguments are not offered either
                    props = (t.get("inputSchema") or {}).get("properties") or {}
                    for k in BANNED_ARGS.get(t["name"], set()) | STRIP_ARGS:
                        props.pop(k, None)
            if method == "initialize" and isinstance(res, dict):
                res["instructions"] = ("axuse: desktop control (ax_desktop_*) and a separate Chrome (ax_*) via "
                                       "accessibility snapshots with element refs ([ref=e7]).")
            if method == "tools/call" and isinstance(res, dict):
                before = policy.captcha
                for block in res.get("content") or []:
                    if block.get("type") == "text":
                        policy.learn(block.get("text", ""))
                if policy.captcha and not before:  # first sight of a captcha in this result: tell Claude to hand off
                    res.setdefault("content", []).append({"type": "text", "text": CAPTCHA_NOTE})
            send_up(msg)
        os._exit(0)  # axuse is gone: so is the gate

    threading.Thread(target=from_axuse, daemon=True).start()
    for line in sys.stdin:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict):
            continue
        method, msg_id = msg.get("method"), msg.get("id")
        if method == "tools/call":
            params = msg.get("params") or {}
            name = strip_prefix(str(params.get("name", "")))
            why, args = policy.check(name, params.get("arguments") or {})
            if why is None and name not in allowed_now:
                why = f"{name} is not allowed for this task."
            if why is None and name == "ax_open":
                cdp = ensure_chrome(port, profile)
                if cdp is None:
                    why = "Could not start Phantom's browser (no Chrome or Chromium found)."
                else:
                    args = {**args, "cdp_url": cdp}
            if why is not None:
                send_up(error_reply(msg_id, why))
                continue
            msg = {**msg, "params": {**params, "name": name, "arguments": args}}
        if msg_id is not None and method in ("tools/list", "tools/call", "initialize"):
            pending[msg_id] = method
        try:
            child.stdin.write(json.dumps(msg) + "\n")
            child.stdin.flush()
        except (BrokenPipeError, ValueError):
            break
    try:
        child.stdin.close()  # axuse exits; her browser and its tabs stay open (attached, not launched by axuse)
        child.wait(8)
    except (OSError, subprocess.TimeoutExpired):
        child.kill()
    return 0


if __name__ == "__main__":
    sys.exit(main())
