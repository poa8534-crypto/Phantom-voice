"""Start the Qt orb window, show it speaking, and check that it is really drawn. `orb_smoke.py out.png`

Two pictures: what the window says it drew (out.png), which must have see-through corners and coloured dots, and what
is on the screen where it sits, which must differ from the same place with the window hidden.
"""
import json
import subprocess
import sys
import time
from pathlib import Path

from PySide6.QtGui import QGuiApplication, QImage

HOST = Path(__file__).parent.parent / "phantom_voice" / "orb_window_win.py"
W, H = 340, 420
out = Path(sys.argv[1] if len(sys.argv) > 1 else "orb.png").resolve()
out.unlink(missing_ok=True)
app = QGuiApplication(sys.argv[:1])


def screen() -> QImage:
    s = app.primaryScreen()
    a = s.availableGeometry()
    return s.grabWindow(0, a.x() + (a.width() - W) // 2, a.y() + a.height() - H - 20, W, H).toImage()


p = subprocess.Popen([sys.executable, str(HOST)], stdin=subprocess.PIPE, text=True)


def send(obj: dict, wait: float) -> None:
    p.stdin.write(json.dumps(obj) + "\n")
    p.stdin.flush()
    time.sleep(wait)


time.sleep(10)
before = screen()
send({"state": "speaking", "visible": True, "mood": "curious", "caption": "Should I proceed?", "sources": []}, 3)
send({"level": 0.6}, 1)
during = screen()
send({"snapshot": str(out)}, 3)
send({"state": "listening", "visible": False}, 1)
p.stdin.close()
code = p.wait(timeout=30)

drawn = QImage(str(out))
corners = see_through = coloured = False
if not drawn.isNull():
    w, h = drawn.width(), drawn.height()
    corners = all(drawn.pixelColor(x, y).alpha() == 0 for x in (2, w - 3) for y in (2, h - 3))
    coloured = sum(c.alpha() > 60 and c.saturation() > 40
                   for c in (drawn.pixelColor(x, y) for x in range(0, w, 2) for y in range(0, h, 2))) > 100
changed = sum(before.pixel(x, y) != during.pixel(x, y)
              for x in range(0, before.width(), 4) for y in range(0, before.height(), 4))
during.save(str(out.with_name("orb-screen.png")))
checks = {"closed cleanly": code == 0, "saved a picture": not drawn.isNull(), "corners see-through": corners,
          "dots drawn": coloured, "visible on the screen": changed > 100}
for name, ok in checks.items():
    print(("ok   " if ok else "FAIL ") + name)
sys.exit(0 if all(checks.values()) else 1)
