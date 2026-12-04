"""Audio focus: while she talks, everything else that is playing steps back so her voice is clear.

Music, a video, or the far end of a call cannot be paused (you would lose the call), so instead:
  * every OTHER app's playing stream is turned down for the length of her reply, its right side more than its
    left, and her voice is played only in the right ear. Two sounds in two places, so the ear separates them
    (the "cocktail party" effect); a call keeps playing, quieter, on the left.
  * on a mono link (a Bluetooth headset in call mode) there is no left and right: the others are just turned down.
  * nothing is touched when nothing else is playing, and her voice stays centred then.
Only per-stream volume is changed, never the system volume, and the original values are written to a file first,
so a crash cannot leave your music quiet: the next start (or the end of the reply) puts them back.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path

DUCK_LEFT = 0.22   # the others, left side: still there, clearly behind her (about -13 dB)
DUCK_RIGHT = 0.05  # the others, right side, where she is (about -26 dB)
DUCK_MONO = 0.14   # no sides to use: the others just step back (about -17 dB)
RAMP_STEPS = 4
RAMP_SECONDS = 0.16


def plan(volumes: list[float], stereo_voice: bool) -> list[float]:
    """The volumes to give one foreign stream, from its own: left kept more, right cut when her voice is on the right."""
    if stereo_voice and len(volumes) == 2:
        return [volumes[0] * DUCK_LEFT, volumes[1] * DUCK_RIGHT]
    return [v * DUCK_MONO for v in volumes]


def ancestors(pid: int) -> set[int]:
    out: set[int] = set()
    while pid > 1 and pid not in out:
        out.add(pid)
        try:
            pid = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])
        except Exception:  # noqa: BLE001
            break
    return out


def dump() -> list:
    try:
        return json.loads(subprocess.run(["pw-dump"], capture_output=True, text=True, timeout=5).stdout)
    except Exception:  # noqa: BLE001
        return []


def foreign_streams(nodes: list, me: int) -> list[dict]:
    """Playing streams that belong to other apps (not her own player or chime): [{id, volumes}]."""
    out = []
    for n in nodes:
        info = n.get("info") or {}
        props = info.get("props") or {}
        if props.get("media.class") != "Stream/Output/Audio" or info.get("state") != "running":
            continue
        if str(props.get("node.name", "")).startswith("phantom-voice"):
            continue
        try:
            pid = int(props.get("application.process.id", 0))
        except (TypeError, ValueError):
            pid = 0
        if pid and me in ancestors(pid):
            continue  # started by her
        pr = next((x for x in (info.get("params") or {}).get("Props", []) if isinstance(x, dict) and "channelVolumes" in x), None)
        if not pr or pr.get("mute"):
            continue
        out.append({"id": int(n["id"]), "volumes": [float(v) for v in pr["channelVolumes"]]})
    return out


def sink_is_stereo(nodes: list, sink_name: str | None) -> bool:
    """True when the speaker her voice goes to has a left and a right (unknown: assume yes)."""
    for n in nodes:
        props = (n.get("info") or {}).get("props") or {}
        if sink_name and props.get("media.class") == "Audio/Sink" and props.get("node.name") == sink_name:
            try:
                return int(props.get("audio.channels", 2)) >= 2
            except (TypeError, ValueError):
                return True
    return True


def set_volumes(stream_id: int, volumes: list[float]) -> None:
    try:
        subprocess.run(["pw-cli", "s", str(stream_id), "Props", "{ channelVolumes: [" + ", ".join(f"{v:.4f}" for v in volumes) + "] }"],
                       capture_output=True, timeout=3)
    except Exception:  # noqa: BLE001 - a stream that vanished is fine
        pass


class Focus:
    def __init__(self, state_dir: Path, me: int | None = None) -> None:
        self.file = state_dir / "focus.json"
        self.me = me or os.getpid()
        self.saved: dict[int, list[float]] = {}
        self.lock = threading.RLock()
        self.stereo_voice = False
        self.release_timer: threading.Timer | None = None
        self.restore_leftover()

    # --- crash safety -------------------------------------------------------------------------

    def _write(self) -> None:
        try:
            self.file.parent.mkdir(parents=True, exist_ok=True)
            self.file.write_text(json.dumps({str(k): v for k, v in self.saved.items()}))
        except OSError:
            pass

    def restore_leftover(self) -> None:
        """A previous run died while others were turned down: give those streams their volume back (if they still exist)."""
        try:
            old = json.loads(self.file.read_text())
        except Exception:  # noqa: BLE001
            return
        ids = {int(n["id"]) for n in dump()}
        for k, v in old.items():
            if int(k) in ids and isinstance(v, list):
                set_volumes(int(k), [float(x) for x in v])
        try:
            self.file.unlink()
        except OSError:
            pass

    # --- the calls the speaker makes ----------------------------------------------------------

    def acquire(self, sink_name: str | None = None) -> bool:
        """A reply is about to start. Returns True when her voice should be played on the right only."""
        with self.lock:
            if self.release_timer is not None:
                self.release_timer.cancel()
                self.release_timer = None
            if self.saved:
                return self.stereo_voice  # still stepped back from the reply before
            nodes = dump()
            streams = foreign_streams(nodes, self.me)
            self.stereo_voice = bool(streams) and sink_is_stereo(nodes, sink_name)
            if not streams:
                return False
            self.saved = {s["id"]: s["volumes"] for s in streams}
            self._write()
            self._ramp({s["id"]: (s["volumes"], plan(s["volumes"], self.stereo_voice)) for s in streams})
            return self.stereo_voice

    def release(self, delay: float = 1.2) -> None:
        """The reply is over. A moment later (the next reply may follow at once) everything comes back."""
        with self.lock:
            if not self.saved:
                return
            if self.release_timer is not None:
                self.release_timer.cancel()
            self.release_timer = threading.Timer(delay, self.restore)
            self.release_timer.daemon = True
            self.release_timer.start()

    def restore(self) -> None:
        with self.lock:
            saved, self.saved = self.saved, {}
            if self.release_timer is not None:
                self.release_timer.cancel()
                self.release_timer = None
            if not saved:
                return
            now = {int(n["id"]) for n in dump()}
            self._ramp({i: (plan(v, self.stereo_voice), v) for i, v in saved.items() if i in now})
            try:
                self.file.unlink()
            except OSError:
                pass

    def _ramp(self, moves: dict[int, tuple[list[float], list[float]]]) -> None:
        for step in range(1, RAMP_STEPS + 1):
            f = step / RAMP_STEPS
            for sid, (a, b) in moves.items():
                set_volumes(sid, [x + (y - x) * f for x, y in zip(a, b)])
            if step < RAMP_STEPS:
                time.sleep(RAMP_SECONDS / RAMP_STEPS)
