"""Seeing the screen: phrases, matching windows, and the "is this the one?" dialogue. Nothing is drawn: flash() is fake.
python -I tests/test_screen.py"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from phantom_voice import screen  # noqa: E402
from phantom_voice.screen import Screen, Win  # noqa: E402

WINS = [
    Win("1", "Phantom - Google Chrome", "google-chrome.google-chrome", 0, 0, 800, 600, active=True),
    Win("2", "Inbox - Google Chrome", "google-chrome.google-chrome", 100, 100, 800, 600),
    Win("3", "~ : zsh", "qterminal.qterminal", 50, 50, 500, 300),
    Win("4", "Claude", "com.anthropic.claude.com.anthropic.claude", 10, 10, 900, 700),
    Win("5", "whatsapp", "web.whatsapp.com.whatsappwebwrapper", 0, 0, 300, 300, hidden=True),
]


def make(wins=WINS):
    flashed = []
    s = Screen(windows=lambda: list(wins), flash=flashed.append, clock=lambda: 0.0)
    return s, flashed


class Phrases(unittest.TestCase):
    def test_overview(self):
        for t in ("can you see my screen", "Can you see my screen?", "hey jarvis, do you see my screen",
                  "look at my screen", "what windows do i have open", "can you actually see my desktop"):
            self.assertEqual(screen.parse(t).kind, "overview", t)

    def test_find(self):
        for t, what in (("can you see my chrome", "chrome"), ("can you see my chrome window?", "chrome"),
                        ("show me my terminal", "terminal"), ("where is my browser", "browser"),
                        ("highlight the terminal", "terminal"), ("find my claude window", "claude"),
                        ("do you see firefox", "firefox"), ("point at my chrome", "chrome")):
            a = screen.parse(t)
            self.assertEqual((a.kind, a.what), ("find", what), t)

    def test_yes_no_only_while_waiting(self):
        for t in ("yes", "yeah this one", "yeee", "yep that's it", "this one", "yes this one right", "no", "nope"):
            self.assertIsNone(screen.parse(t), t)  # nobody asked "is this the one?" yet
        for t in ("yeee", "yep that's it", "yes this one right", "no that's wrong"):
            self.assertIn(screen.parse(t, True).kind, ("yes", "no"), t)
        for t in ("yes", "yeah", "yep", "yeah this one", "yes this one", "that's it", "this one", "correct"):
            self.assertEqual(screen.parse(t, True).kind, "yes", t)
        for t in ("no", "nope", "not that one", "the other one", "next one"):
            self.assertEqual(screen.parse(t, True).kind, "no", t)

    def test_not_screen_talk(self):
        for t in ("what is the weather", "open chrome", "can you see the future", "tell me a joke", "",
                  "can you see my screen and also write me a very long poem about the sea and sky"):
            a = make()[0].parse(t)  # through Screen: a name must be a real window or a known app
            self.assertTrue(a is None or t.startswith("can you see the future"), t)


class Dialogue(unittest.TestCase):
    def test_overview_names_open_windows_not_hidden_ones(self):
        s, flashed = make()
        ok, line = s.do(s.parse("can you see my screen"))
        self.assertTrue(ok)
        for name in ("Chrome", "terminal", "Claude"):
            self.assertIn(name, line)
        self.assertNotIn("WhatsApp", line)
        self.assertEqual(flashed, [])

    def test_find_flashes_front_window_first_and_asks(self):
        s, flashed = make()
        ok, line = s.do(s.parse("can you see my chrome"))
        self.assertTrue(ok)
        self.assertEqual([w.id for w in flashed], ["1"])
        self.assertIn("this one", line.lower())
        self.assertIn("2 of them", line)

    def test_no_moves_to_the_next_window_then_runs_out(self):
        s, flashed = make()
        s.do(s.parse("can you see my chrome"))
        _, line = s.do(s.parse("nope the other one"))
        self.assertEqual([w.id for w in flashed], ["1", "2"])
        _, line = s.do(s.parse("no"))
        self.assertIn("only one", line)
        self.assertFalse(s.waiting())

    def test_yes_confirms_and_remembers(self):
        s, _ = make()
        s.do(s.parse("can you see my terminal"))
        self.assertTrue(s.waiting())
        ok, line = s.do(s.parse("yeah this one"))
        self.assertIn("terminal", line.lower())
        self.assertEqual(s.chosen.id, "3")
        self.assertFalse(s.waiting())
        self.assertIsNone(s.parse("yes"))

    def test_not_open_and_minimized_are_said_honestly(self):
        s, flashed = make()
        ok, line = s.do(s.parse("can you see my firefox"))
        self.assertFalse(ok)
        self.assertIn("don't see Firefox", line)
        ok, line = s.do(s.parse("can you see my whatsapp"))
        self.assertIn("minimized", line)
        self.assertEqual(flashed, [])

    def test_unknown_thing_is_left_to_the_model_unless_a_window_has_that_name(self):
        s, _ = make()
        self.assertIsNone(s.parse("find my keys"))
        self.assertIsNone(s.parse("show me the report"))
        self.assertEqual(s.parse("show me inbox").kind, "find")

    def test_waiting_expires(self):
        now = [0.0]
        s = Screen(windows=lambda: list(WINS), flash=lambda w: None, clock=lambda: now[0])
        s.do(s.parse("can you see my chrome"))
        now[0] = 100
        self.assertIsNone(s.parse("yes"))


class Highlight(unittest.TestCase):
    def test_deictic_phrases_mean_the_window_she_just_saw(self):
        for t in ("highlight the window", "highlight the window you're seeing", "highlight this window", "highlight it",
                  "can you highlight the window you are looking at", "show me the window you read that from", "outline that window",
                  "highlight the one you see", "which window are you looking at", "highlight the current window", "flash it"):
            a = screen.parse(t)
            self.assertEqual((a.kind, a.what), ("find", ""), t)

    def test_whole_screen(self):
        for t in ("highlight my screen", "highlight the screen", "highlight the whole screen"):
            self.assertEqual(screen.parse(t).what, "@screen", t)

    def test_points_at_the_window_last_looked_at(self):
        s, flashed = make()
        s.looked = WINS[2]
        ok, line = s.do(s.parse("highlight the window you're seeing"))
        self.assertTrue(ok)
        self.assertEqual([w.id for w in flashed], ["3"])
        self.assertIn("terminal", line)

    def test_falls_back_to_the_chosen_then_the_front_window(self):
        s, flashed = make()
        s.do(s.parse("highlight it"))
        self.assertEqual([w.id for w in flashed], ["1"])  # nothing looked at yet: the one in front
        s.chosen = WINS[3]
        s.do(s.parse("highlight it"))
        self.assertEqual(flashed[-1].id, "4")

    def test_highlight_after_a_whole_screen_look_frames_the_window_the_answer_came_from(self):
        s, flashed = make()
        s.looked = None                      # a whole-screen picture was taken
        s.saw("terminal")                    # ... and the reply said "SEEN: terminal"
        s.do(s.parse("highlight the window you're seeing"))
        self.assertEqual(flashed[-1].id, "3")
        s.saw("screen"); s.saw("nothing like that")  # unknown / whole screen: unchanged
        self.assertEqual(s.looked.id, "3")

    def test_whole_screen_frame(self):
        s, flashed = make()
        s.screen_frame = lambda: Win("root", "screen", "screen", 0, 0, 1920, 1080)
        ok, line = s.do(s.parse("highlight my screen"))
        self.assertEqual((flashed[0].w, flashed[0].h), (1920, 1080))

    def test_named_find_still_works(self):
        a = screen.parse("highlight my chrome")
        self.assertEqual((a.kind, a.what), ("find", "chrome"))


class Looking(unittest.TestCase):
    def test_look_phrases(self):
        for t, what in (("what's in my terminal", ""), ("what is in my chrome", ""), ("read my terminal", ""),
                        ("summarize my chrome tab", ""), ("what's on my terminal", "")):
            a = screen.parse(t)
            self.assertEqual(a.kind, "look", t)
            self.assertTrue(a.what, t)
        for t in ("what am i looking at", "what's on my screen", "read this to me", "what do you see",
                  "what does this say", "why is there an error on my screen", "explain what's on my screen"):
            a = screen.parse(t)
            self.assertEqual((a.kind, a.what), ("look", ""), t)

    def test_can_you_see_stays_a_yes_not_a_picture(self):
        self.assertEqual(screen.parse("can you see my screen").kind, "overview")

    def test_look_needs_a_real_window_name(self):
        s, _ = make()
        self.assertIsNone(s.parse("what's the weather"))
        self.assertIsNone(s.parse("read the report"))
        self.assertEqual(s.parse("what's in my terminal").kind, "look")
        self.assertEqual(s.parse("what's in my terminal").what, "terminal")

    def test_target_named_confirmed_or_whole_screen(self):
        s, _ = make()
        self.assertEqual(s.target("terminal")[0].id, "3")
        self.assertIn("don't see", s.target("firefox")[1])
        self.assertEqual(s.target(""), (None, ""))  # nothing confirmed: the whole screen
        s.do(s.parse("can you see my claude")); s.do(s.parse("yes"))
        self.assertEqual(s.target("")[0].id, "4")  # "what's in it?" after "yes, this one"

    def test_picture_is_private_and_removed(self):
        import os, stat
        s, _ = make()
        made = []

        def fake_run(argv):
            Path(argv[-1][4:]).write_bytes(b"png"); made.append(argv); return 0
        path, err = screen.capture(s.windows()[2], run=fake_run)
        self.assertEqual(err, "")
        self.assertEqual(stat.S_IMODE(os.stat(path.parent).st_mode), 0o700)
        self.assertIn("500x300+50+50", made[0][made[0].index("-crop") + 1])
        screen.forget(path)
        self.assertFalse(path.exists())
        self.assertEqual(screen.capture(None, run=lambda a: 1)[0], None)


class RealParsing(unittest.TestCase):
    def test_list_windows_from_xprop_output(self):
        out = {
            "_NET_CLIENT_LIST_STACKING": "_NET_CLIENT_LIST_STACKING(WINDOW): window id # 0x10, 0x20, 0x30",
            "_NET_ACTIVE_WINDOW": "_NET_ACTIVE_WINDOW(WINDOW): window id # 0x20, 0x0",
        }
        props = {
            "0x10": 'WM_CLASS(STRING) = "xfce4-panel", "Xfce4-panel"',
            "0x20": 'WM_CLASS(STRING) = "Navigator", "firefox"\n_NET_FRAME_EXTENTS(CARDINAL) = 5, 5, 31, 5\n_NET_WM_NAME(UTF8_STRING) = "Docs"',
            "0x30": 'WM_CLASS(STRING) = "qterminal", "qterminal"\n_NET_WM_STATE(ATOM) = _NET_WM_STATE_HIDDEN\n_NET_WM_NAME(UTF8_STRING) = "zsh"',
        }
        geo = "Absolute upper-left X:  105\nAbsolute upper-left Y:  231\nWidth: 400\nHeight: 300\n"

        def q(argv):
            if argv[0] == "xprop" and argv[1] == "-root":
                return out[argv[2]]
            if argv[0] == "xprop":
                return props[argv[2]]
            return geo
        ws = screen.list_windows(q)
        self.assertEqual([w.id for w in ws], ["0x30", "0x20"])  # front first, the panel left out
        ff = ws[1]
        self.assertEqual((ff.x, ff.y, ff.w, ff.h), (100, 200, 410, 336))  # the frame is included
        self.assertTrue(ff.active and ws[0].hidden)
        self.assertEqual(ff.name(), "Firefox")


if __name__ == "__main__":
    unittest.main()
