#!/usr/bin/python3
"""The orb window: Phantom's own orb (the same one as in the Phantom app) on a see-through, click-through window.

Runs with the system Python (GTK 3 and WebKitGTK come with the desktop). Reads one JSON object per line on stdin:
    {"state": "listening", "mood": "calm", "visible": true, "caption": "...", "sources": [...]}
    {"level": 0.4}
"""
import functools
import http.server
import json
import socketserver
import sys
import threading
from pathlib import Path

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


def main() -> None:
    port = serve()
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
    mon = display.get_primary_monitor() or display.get_monitor(0)
    if mon is not None:
        g = mon.get_geometry()
        win.move(g.x + (g.width - W) // 2, g.y + g.height - H - 20)
    else:  # no monitor reported yet (early at login): the screen's size will do
        win.move((screen.get_width() - W) // 2, screen.get_height() - H - 20)
    # Click-through: the orb floats over other windows without taking the mouse.
    import cairo
    win.input_shape_combine_region(cairo.Region())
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
        GLib.idle_add(Gtk.main_quit)

    threading.Thread(target=reader, daemon=True).start()
    Gtk.main()


if __name__ == "__main__":
    main()
