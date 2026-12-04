"""The Windows paths, with the system replaced by fakes, so they can be checked on any computer."""
import io
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "phantom_voice")]

from phantom_voice import brain, desktop, desktop_win, osdep  # noqa: E402
import winaudio  # noqa: E402
import worker  # noqa: E402


class FakeSound:
    def __init__(self, mic="Headset Microphone (USB)", speaker="Headphones (USB)", chunks=()):
        self.names = {"input": mic, "output": speaker}
        self.played = b""
        self.chunks = list(chunks)

    def query_devices(self, kind):
        if self.names[kind] is None:
            raise ValueError("none")
        return {"name": self.names[kind]}

    def stream(self, **kw):
        outer = self

        class Stream:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def write(self, data):
                outer.played += bytes(data)

            def read(self, n):
                if not outer.chunks:
                    raise KeyboardInterrupt
                return outer.chunks.pop(0), False

        return Stream()

    RawInputStream = RawOutputStream = stream


class Sound(unittest.TestCase):
    def test_headset_needs_both_ends(self):
        self.assertTrue(winaudio.is_headset(winaudio.devices(FakeSound())))
        self.assertFalse(winaudio.is_headset(winaudio.devices(FakeSound(speaker="Speakers (Realtek)"))))
        self.assertFalse(winaudio.is_headset(winaudio.devices(FakeSound(mic=None))))

    def test_play_and_record_pass_the_bytes_through(self):
        fake = FakeSound(chunks=[b"\x01\x02", b"\x03\x04"])
        out = io.BytesIO()
        with self.assertRaises(KeyboardInterrupt):
            winaudio.record(fake, 16000, out)
        self.assertEqual(out.getvalue(), b"\x01\x02\x03\x04")
        with tempfile.TemporaryFile() as f:
            f.write(bytes(range(256)) * 40 + b"x")  # an odd last byte is not half a sample
            f.seek(0)
            winaudio.play(fake, 24000, f)
        self.assertEqual(fake.played, bytes(range(256)) * 40)

    def test_reading_without_select(self):
        code = "import sys,time\nfor i in range(3): sys.stdout.buffer.write(bytes([i])*1000); sys.stdout.flush()\ntime.sleep(30)"
        p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE)
        try:
            self.assertEqual(worker._read_queued(p, 1500, 5), bytes([0]) * 1000 + bytes([1]) * 500)
            self.assertEqual(worker._read_queued(p, 1500, 5), bytes([1]) * 500 + bytes([2]) * 1000)
            t = time.monotonic()
            self.assertEqual(worker._read_queued(p, 10, 0.3), b"")  # stalled: gives up
            self.assertLess(time.monotonic() - t, 3)
        finally:
            p.kill()
            p.wait()
        self.assertEqual(worker._read_queued(p, 10, 1), b"")  # ended

    def test_commands_use_the_helper(self):
        with mock.patch.object(worker.osdep, "PORTAUDIO", True):
            self.assertEqual(worker.play_command(24000, "x", "60ms")[-2:], ["play", "24000"])
            self.assertEqual(worker.record_command("x", "32ms")[-2:], ["record", "16000"])
            self.assertEqual(worker._dump(), [])
        with mock.patch.object(worker.osdep, "PORTAUDIO", False):
            self.assertEqual(worker.play_command(24000)[0], "pw-play")


class NoSharedInput(unittest.TestCase):
    def test_helpers_never_inherit_the_workers_input(self):
        # On Windows, inheriting a pipe the worker is reading from can hang the helper as it starts.
        seen = []

        def run(cmd, **kw):
            seen.append(kw.get("stdin"))
            return subprocess.CompletedProcess(cmd, 0, stdout='{"mic": "Microphone", "speaker": "Speakers"}')

        def popen(cmd, **kw):
            seen.append(kw.get("stdin"))
            return mock.Mock()

        listener = worker.Listener.__new__(worker.Listener)
        listener.source = "x"
        with mock.patch.object(worker.subprocess, "run", run), mock.patch.object(worker.subprocess, "Popen", popen):
            self.assertEqual(worker.portaudio_source(), ("default:Microphone", "Microphone"))
            listener._open_stream()
            with mock.patch.dict(os.environ, PHANTOM_VOICE_TEST_AUDIO="x.wav"):
                listener._open_stream()
        self.assertEqual(seen, [subprocess.DEVNULL] * 3)


class Claude(unittest.TestCase):
    def test_a_wrapper_script_is_refused_on_windows(self):
        with mock.patch.object(osdep, "WINDOWS", True):
            for found, ok in (("C:\\x\\claude.exe", True), ("C:\\x\\claude.cmd", False), (None, False)):
                with mock.patch("shutil.which", return_value=found):
                    self.assertEqual(osdep.find_claude("claude") is not None, ok, found)

    def test_the_instructions_promise_only_what_works(self):
        text = brain.windows_system()
        self.assertIn("ACTION: open_app notepad", text)
        self.assertIn("SPEED:", text)
        self.assertIn("SRC:", text)
        for gone in ("ACTION: look", "ACTION: computer", "ACTION: screenshot", "ACTION: close_app", "yellow frame"):
            self.assertNotIn(gone, text)

    def test_log_makes_its_own_folder(self):
        # As the Start menu starts it: --log, with no state folder yet (Windows has no lock file to make it).
        with tempfile.TemporaryDirectory() as tmp:
            code = ("import sys; sys.path.insert(0, sys.argv[1]); from phantom_voice import app; "
                    "app.log_to_file_if_unattended(); print('hello from the app')")
            env = dict(os.environ, XDG_STATE_HOME=str(Path(tmp) / "none" / "yet"))
            subprocess.run([sys.executable, "-c", code, str(ROOT)], env=env, check=True, timeout=60)
            log = Path(env["XDG_STATE_HOME"]) / "phantom-voice" / "phantom-voice.log"
            self.assertIn("hello from the app", log.read_text())

    def test_one_copy(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]  # one that is free just now
        self.assertTrue(osdep.hold_port(port))
        self.assertFalse(osdep.hold_port(port))


class Actions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        menu = root / "Programs" / "Tools"
        menu.mkdir(parents=True)
        for name in ("Firefox", "Visual Studio Code", "Uninstall Firefox", "PowerShell (Administrator)"):
            (menu / f"{name}.lnk").write_bytes(b"")
        self.home = root / "home"
        (self.home / "Downloads").mkdir(parents=True)
        self.opened, self.keys = [], []
        self.d = desktop_win.WindowsDesktop(
            index=desktop_win.StartMenu([root / "Programs"]), opener=lambda t: self.opened.append(t) or True,
            keys=lambda k: self.keys.append(k) or True, lock=lambda: True, which=lambda _: None,
            log=lambda *a: None, home=self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def say(self, text):
        act = self.d.parse(text)
        self.assertIsNotNone(act, text)
        return self.d.do(act)

    def test_open_apps(self):
        self.assertTrue(self.say("open firefox")[0])
        self.assertTrue(self.opened[-1].endswith("Firefox.lnk"))
        self.assertTrue(self.say("open calculator")[0])
        self.assertEqual(self.opened[-1], "calc.exe")
        self.assertTrue(self.say("open a terminal")[0])
        self.assertEqual(self.opened[-1], "cmd.exe")
        self.assertNotIn("uninstallfirefox", self.d.index.apps())
        self.assertNotIn("powershelladministrator", self.d.index.apps())

    def test_folders_and_links_are_checked(self):
        self.assertTrue(self.say("open my downloads folder")[0])
        self.assertTrue(self.opened[-1].endswith("Downloads"))
        before = list(self.opened)
        self.assertFalse(self.d.do(desktop.Action("open_url", "file:///c:/windows/system32/calc.exe"))[0])
        self.assertFalse(self.d.do(desktop.Action("open_folder", str(Path(self.tmp.name) / "Programs")))[0])
        self.assertEqual(self.opened, before)

    def test_sound_lock_and_what_is_not_done(self):
        self.assertTrue(self.say("mute")[0])
        self.assertEqual(self.keys[-1], [0xAF, 0xAE, 0xAD])
        self.assertTrue(self.say("next song")[0])
        self.assertTrue(self.say("lock the screen")[0])
        for words in ("take a screenshot", "close firefox", "volume 50 percent", "switch to firefox"):
            ok, line = self.say(words)
            self.assertFalse(ok, words)
            self.assertIn("on Windows yet", line)

    def test_seeking_presses_nothing(self):
        for words in ("forward it", "go back 10 seconds"):
            ok, line = self.say(words)
            self.assertFalse(ok, words)
            self.assertIn("on Windows yet", line)
        self.assertEqual(self.keys, [], "play/pause must not stand in for a seek")


if __name__ == "__main__":
    unittest.main()
