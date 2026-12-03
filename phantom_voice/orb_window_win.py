"""The orb window on Windows (Qt): the same page as on Linux, on a see-through, click-through window.

Reads the same JSON lines on stdin as orb_window.py, and reports Esc the same way.
"""
import functools
import http.server
import json
import os
import socketserver
import sys
import threading
import time
from pathlib import Path

PAGE = Path(__file__).parent / "orb_page"
W, H = 340, 420
FADE_OUT_MS = 320


def serve() -> int:
    # A page with module scripts is not allowed from file://, so it is served from this computer only.
    class Quiet(http.server.SimpleHTTPRequestHandler):
        extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map,
                          ".js": "text/javascript"}  # Windows' registry can say otherwise, and modules then do not run

        def log_message(self, *a, **k):
            pass

    server = socketserver.TCPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(PAGE)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server.server_address[1]


class EscapeKey:
    """While the orb is on screen, Esc closes it, whichever window has the focus. The key is taken only while the orb
    is visible and given back when it hides."""

    def __init__(self) -> None:
        self.wanted = threading.Event()
        if sys.platform == "win32":
            threading.Thread(target=self.loop, daemon=True).start()

    def want(self, on: bool) -> None:
        (self.wanted.set if on else self.wanted.clear)()

    def loop(self) -> None:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        MOD_NOREPEAT, VK_ESCAPE, WM_HOTKEY, PM_REMOVE, ID = 0x4000, 0x1B, 0x0312, 1, 1
        msg = wintypes.MSG()
        held = False
        while True:  # registering and receiving must happen on the same thread
            if self.wanted.is_set() and not held:
                held = bool(user32.RegisterHotKey(None, ID, MOD_NOREPEAT, VK_ESCAPE))
            elif not self.wanted.is_set() and held:
                user32.UnregisterHotKey(None, ID)
                held = False
            while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                if msg.message == WM_HOTKEY and held:
                    print(json.dumps({"event": "esc"}), flush=True)
            time.sleep(0.05)


def main() -> int:
    os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-logging")
    from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
    from PySide6.QtGui import QColor
    from PySide6.QtWebEngineWidgets import QWebEngineView
    from PySide6.QtWidgets import QApplication

    port = serve()
    app = QApplication(sys.argv[:1])
    escape = EscapeKey()
    view = QWebEngineView()
    view.setWindowTitle("Phantom Voice")
    kind = Qt.WindowType
    view.setWindowFlags(kind.FramelessWindowHint | kind.WindowStaysOnTopHint | kind.Tool
                        | kind.WindowTransparentForInput | kind.WindowDoesNotAcceptFocus)
    view.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    view.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    view.page().setBackgroundColor(QColor(0, 0, 0, 0))
    view.resize(W, H)
    ready = {"ok": False}
    view.loadFinished.connect(lambda ok: ready.update(ok=ok))
    view.load(QUrl(f"http://127.0.0.1:{port}/index.html"))
    hide_later = QTimer()
    hide_later.setSingleShot(True)
    hide_later.timeout.connect(view.hide)

    def call(js: str) -> None:
        if ready["ok"]:
            view.page().runJavaScript(js)

    def place() -> None:
        area = app.primaryScreen().availableGeometry()
        view.move(area.x() + (area.width() - W) // 2, area.y() + area.height() - H - 20)

    def set_visible(visible: bool) -> None:
        hide_later.stop()
        if visible:
            place()
            view.show()
            escape.want(True)
        else:
            escape.want(False)
            hide_later.start(FADE_OUT_MS)

    def handle(line: str) -> None:
        try:
            m = json.loads(line)
        except ValueError:
            return
        if "snapshot" in m:
            view.grab().save(str(m["snapshot"]))
        elif "level" in m and len(m) == 1:
            call(f"window.phantomOrb&&window.phantomOrb.level({float(m['level'])})")
        else:
            call(f"window.phantomOrb&&window.phantomOrb.set({json.dumps(m)})")
            if "visible" in m:
                set_visible(m["visible"] is not False)

    class Lines(QObject):  # from the reading thread to the window's thread
        line = Signal(str)
        closed = Signal()

    lines = Lines()
    lines.line.connect(handle)
    lines.closed.connect(app.quit)

    def reader() -> None:
        for line in sys.stdin:
            lines.line.emit(line)
        lines.closed.emit()

    app.setQuitOnLastWindowClosed(False)
    threading.Thread(target=reader, daemon=True).start()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
