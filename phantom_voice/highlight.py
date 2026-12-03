#!/usr/bin/python3
"""Draws a yellow frame round a window, flashing twice, then exits.   highlight.py X Y W H [flashes]

Runs with the system Python (GTK 3), like orb_window.py. The frame is a window shaped (X Shape extension) to a thin
ring, so it needs no compositor, and it is click-through: your mouse and keys go to the window underneath.
"""
import sys

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
import cairo  # noqa: E402
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

THICK = 8
YELLOW = (1.0, 0.85, 0.0)
ON_MS, OFF_MS = 450, 300


def ring(w: int, h: int, t: int) -> cairo.Region:
    r = cairo.Region(cairo.RectangleInt(0, 0, w, h))
    if w > 2 * t and h > 2 * t:
        r.subtract(cairo.RectangleInt(t, t, w - 2 * t, h - 2 * t))
    return r


class Frame(Gtk.Window):
    def __init__(self, x: int, y: int, w: int, h: int, flashes: int) -> None:
        super().__init__(type=Gtk.WindowType.POPUP)
        # a little outside the window, so the frame is not hidden by its own border
        self.x, self.y = x - THICK // 2, y - THICK // 2
        self.w, self.h = w + THICK, h + THICK
        self.set_app_paintable(True)
        self.set_decorated(False)
        self.set_skip_taskbar_hint(True)
        self.set_keep_above(True)
        self.set_accept_focus(False)
        self.set_default_size(self.w, self.h)
        self.move(self.x, self.y)
        self.connect("draw", self.draw)
        self.connect("realize", self.shape)
        self.left = flashes
        self.show_all()
        self.move(self.x, self.y)
        GLib.timeout_add(ON_MS, self.blink)

    def shape(self, *_):
        win = self.get_window()
        win.shape_combine_region(ring(self.w, self.h, THICK), 0, 0)  # only the ring is drawn...
        win.input_shape_combine_region(cairo.Region(), 0, 0)  # ...and nothing takes the mouse

    def draw(self, _w, cr):
        cr.set_source_rgb(*YELLOW)
        cr.paint()
        return False

    def blink(self):
        if self.get_visible():
            self.hide()
            self.left -= 1
            if self.left <= 0:
                Gtk.main_quit()
                return False
            GLib.timeout_add(OFF_MS, self.blink)
        else:
            self.show()
            self.move(self.x, self.y)
            GLib.timeout_add(ON_MS, self.blink)
        return False


def main() -> None:
    x, y, w, h = (int(v) for v in sys.argv[1:5])
    flashes = int(sys.argv[5]) if len(sys.argv) > 5 else 2
    Frame(x, y, max(w, 20), max(h, 20), flashes)
    GLib.timeout_add(6000, Gtk.main_quit)  # never linger
    Gtk.main()


if __name__ == "__main__":
    main()
