#!/usr/bin/python3
"""The orb window: Phantom's own orb (the same one as in the Phantom app) on a see-through, click-through window.

Runs with the system Python (GTK 3 and WebKitGTK come with the desktop). Reads one JSON object per line on stdin:
    {"state": "listening", "mood": "calm", "visible": true, "caption": "...", "sources": [...]}
    {"level": 0.4}
"""
import ctypes
import ctypes.util
import functools
import http.server
import json
import os
import socketserver
import sys
import threading
import time
from pathlib import Path

# WebKitGTK's DMA-BUF renderer draws garbage and flickers on some AMD/Intel setups; the plain renderer is steady.
os.environ.setdefault("WEBKIT_DISABLE_DMABUF_RENDERER", "1")

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("WebKit2", "4.1")
from gi.repository import Gdk, GLib, Gtk, WebKit2  # noqa: E402

PAGE = Path(__file__).parent / "orb_page"
W, H = 340, 420


def serve() -> int:
    # A page with module scripts is not allowed from file:// in WebKit, so it is served from this computer only.
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a, **k):
            pass

    handler = functools.partial(Quiet, directory=str(PAGE))
    socketserver.TCPServer.allow_reuse_address = True
    server = socketserver.TCPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server.server_address[1]


class EscapeKey:
    """While the orb is on screen, Esc closes it, whichever window has the focus (the orb itself cannot take the
    focus: it floats click-through over your work). The key is grabbed only while the orb is visible, on its own
    connection to the display, and given back the moment the orb hides. Told to the app as {"event": "esc"}."""

    # Plain Esc, and Esc with Caps Lock and/or Num Lock on. Not "any modifier": a single combination another program
    # already holds (Ctrl+Esc is the task manager's here) would make the whole request fail, and Xlib's default answer
    # to that error is to end this process.
    MODIFIERS = (0, 2, 16, 18)
    KEY_PRESS = 2

    def __init__(self) -> None:
        self.wanted = threading.Event()
        lib = ctypes.util.find_library("X11")
        self.x = ctypes.CDLL(lib) if lib else None
        if self.x is not None:
            self.x.XOpenDisplay.restype = ctypes.c_void_p
            self.x.XOpenDisplay.argtypes = [ctypes.c_char_p]
            self.x.XDefaultRootWindow.restype = ctypes.c_ulong
            self.x.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
            self.x.XStringToKeysym.restype = ctypes.c_ulong
            self.x.XKeysymToKeycode.restype = ctypes.c_ubyte
            self.x.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
            self.x.XGrabKey.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_uint, ctypes.c_ulong, ctypes.c_int, ctypes.c_int, ctypes.c_int]
            self.x.XUngrabKey.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_uint, ctypes.c_ulong]
            self.x.XPending.argtypes = [ctypes.c_void_p]
            self.x.XNextEvent.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            self.x.XFlush.argtypes = [ctypes.c_void_p]
            self.x.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
            # A failed grab is an answer, not a reason to exit.
            self.ignore = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)(lambda display, event: 0)
            self.x.XSetErrorHandler(self.ignore)
            threading.Thread(target=self.loop, daemon=True).start()

    def want(self, on: bool) -> None:
        (self.wanted.set if on else self.wanted.clear)()

    def loop(self) -> None:
        display = self.x.XOpenDisplay(None)
        if not display:
            return
        root = self.x.XDefaultRootWindow(display)
        code = self.x.XKeysymToKeycode(display, self.x.XStringToKeysym(b"Escape"))
        grabbed = False
        event = ctypes.create_string_buffer(192)
        while True:
            if self.wanted.is_set() and not grabbed:
                for mod in self.MODIFIERS:
                    self.x.XGrabKey(display, code, mod, root, 0, 1, 1)
                self.x.XSync(display, 0)
                grabbed = True
            elif not self.wanted.is_set() and grabbed:
                for mod in self.MODIFIERS:
                    self.x.XUngrabKey(display, code, mod, root)
                self.x.XSync(display, 0)
                grabbed = False
            while self.x.XPending(display):
                self.x.XNextEvent(display, event)
                if grabbed and ctypes.c_int.from_buffer(event).value == self.KEY_PRESS:
                    print(json.dumps({"event": "esc"}), flush=True)
            time.sleep(0.05)


def main() -> None:
    port = serve()
    escape = EscapeKey()
    win = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
    win.set_title("Phantom Voice")
    win.set_decorated(False)
    win.set_keep_above(True)
    win.set_skip_taskbar_hint(True)
    win.set_accept_focus(False)
    win.set_default_size(W, H)
    win.set_app_paintable(True)
    screen = win.get_screen()
    if screen.get_rgba_visual() is not None:
        win.set_visual(screen.get_rgba_visual())
    view = WebKit2.WebView()
    view.set_background_color(Gdk.RGBA(0, 0, 0, 0))
    view.load_uri(f"http://127.0.0.1:{port}/index.html")
    win.add(view)
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    display = Gdk.Display.get_default()

    def place() -> bool:
        """Bottom centre of the main screen. Done again whenever the window is shown: the window manager places a
        window that was hidden and shown again where it likes (the middle of the screen), whatever it was told before."""
        mon = display.get_primary_monitor() or display.get_monitor(0)
        if mon is not None:
            g = mon.get_workarea()
            win.move(g.x + (g.width - W) // 2, g.y + g.height - H - 20)
        else:  # no monitor reported yet (early at login): the screen's size will do
            win.move((screen.get_width() - W) // 2, screen.get_height() - H - 20)
        return False

    place()
    # Click-through: the orb floats over other windows without taking the mouse.
    import cairo
    win.input_shape_combine_region(cairo.Region())
    # Nothing has asked to be seen yet: withdraw it at once, so it does not sit there drawing
    # (at full speed, all day) before the first real wake asks to show it.
    win.hide()
    ready = {"ok": False}
    view.connect("load-changed", lambda v, ev: ready.update(ok=True) if ev == WebKit2.LoadEvent.FINISHED else None)

    def call(js: str) -> bool:
        if ready["ok"]:
            view.evaluate_javascript(js, -1, None, None, None, None, None)
        return False

    def snapshot(path: str) -> bool:
        def done(v, res):
            v.get_snapshot_finish(res).write_to_png(path)
        view.get_snapshot(WebKit2.SnapshotRegion.VISIBLE, WebKit2.SnapshotOptions.TRANSPARENT_BACKGROUND, None, done)
        return False

    # Drives the page's own fade-out, then actually withdraws the window: nothing here is drawn while
    # hidden. Without this, the orb kept rendering at full speed around the clock even "invisible",
    # because fading it out in CSS never tells WebKit the page itself is hidden.
    FADE_OUT_MS = 320
    pending_hide = {"id": 0}

    def cancel_pending_hide() -> None:
        if pending_hide["id"]:
            GLib.source_remove(pending_hide["id"])
            pending_hide["id"] = 0

    def do_hide() -> bool:
        pending_hide["id"] = 0
        win.hide()
        return False

    def set_visible(visible: bool) -> bool:
        cancel_pending_hide()
        if visible:
            win.show_all()
            place()
            GLib.timeout_add(120, place)  # once more after the window manager has mapped it
            escape.want(True)
        else:
            escape.want(False)
            pending_hide["id"] = GLib.timeout_add(FADE_OUT_MS, do_hide)
        return False

    def reader() -> None:
        for line in sys.stdin:
            try:
                m = json.loads(line)
            except ValueError:
                continue
            if "snapshot" in m:  # for the README: the page alone, never the desktop behind it
                GLib.idle_add(snapshot, m["snapshot"])
            elif "level" in m and len(m) == 1:
                GLib.idle_add(call, f"window.phantomOrb&&window.phantomOrb.level({float(m['level'])})")
            else:
                GLib.idle_add(call, f"window.phantomOrb&&window.phantomOrb.set({json.dumps(m)})")
                if "visible" in m:
                    GLib.idle_add(set_visible, m["visible"] is not False)
        GLib.idle_add(Gtk.main_quit)

    threading.Thread(target=reader, daemon=True).start()
    Gtk.main()


if __name__ == "__main__":
    main()
