"""Tonality (pitch contour), speaking pace and moods.   python -I tests/test_voice.py"""
import sys, unittest
from pathlib import Path
import numpy as np
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "phantom_voice"))
import worker  # noqa: E402
from phantom_voice.text import speakable, speed_in  # noqa: E402


class Contour(unittest.TestCase):
    def test_question_lifts_at_the_end(self):
        c = worker.contour("Did you want the news?")
        self.assertGreater(c[-1], c[len(c) // 2])

    def test_statement_settles(self):
        c = worker.contour("The file is ready.")
        self.assertLess(c[-1], c.max())

    def test_exclamation_is_brighter(self):
        self.assertGreater(worker.contour("That is amazing!").mean(), worker.contour("That is fine.").mean())

    def test_bounds_and_pitch(self):
        for t in ("Hi.", "Really?", "Wow!", "", "no end"):
            c = worker.contour(t)
            self.assertTrue(((c >= 0.85) & (c <= 1.18)).all(), t)
        self.assertGreater(worker.contour("Fine.", 1.05).mean(), worker.contour("Fine.", 1.0).mean())

    def test_intone_keeps_the_pace(self):
        x = np.sin(np.linspace(0, 2000, 24000)).astype(np.float32)
        c = worker.contour("Did you want the news?")
        y = worker.intone(x, c)
        self.assertEqual(y.dtype, np.float32)
        self.assertAlmostEqual(len(y), len(x) / c.mean(), delta=2)


class Speed(unittest.TestCase):
    def test_speed_line(self):
        self.assertEqual(speed_in("SPEED: 1.3\nOkay, faster."), 1.3)
        self.assertEqual(speed_in("SPEED: 3\nok"), 1.6)
        self.assertEqual(speed_in("SPEED: 0.2\nok"), 0.7)
        self.assertIsNone(speed_in("The speed of light is fast."))

    def test_speed_line_is_never_spoken(self):
        said = speakable("SPEED: 1.3\nOkay, is this better?")
        self.assertNotIn("SPEED", said)
        self.assertNotIn("1.3", said)
        self.assertIn("better", said)

    def test_spoken_commands(self):
        from phantom_voice.app import speed_command
        for t in ("Talk faster.", "can you talk quicker", "speak faster please"):
            v = speed_command(t, 1.0)
            self.assertIsNotNone(v, t)
            self.assertGreater(v, 1.0, t)
        for t in ("Speak a bit slower.", "slow down", "talk slower"):
            v = speed_command(t, 1.0)
            self.assertIsNotNone(v, t)
            self.assertLess(v, 1.0, t)
        self.assertEqual(speed_command("normal speed", 1.4), 1.0)
        self.assertGreater(speed_command("talk faster", 1.2), 1.2)  # relative to the current pace
        self.assertLessEqual(speed_command("talk faster", 1.6), 1.6)
        self.assertGreaterEqual(speed_command("slow down", 0.7), 0.7)
        for t in ("how fast is a cheetah", "what is the speed of light", "What is two plus two?"):
            self.assertIsNone(speed_command(t, 1.0), t)

    def test_moods(self):
        from phantom_voice.app import MOOD_PITCH, MOOD_SPEED
        for d in (MOOD_SPEED, MOOD_PITCH):
            self.assertEqual(set(d), {"calm", "upbeat", "careful", "sorry", "curious"})


class ReviewFixes(unittest.TestCase):
    def test_shared_speed_cases(self):
        import json
        from phantom_voice.app import pace_intent
        table = json.loads((Path(__file__).parent / "speed_cases.json").read_text())
        for text, expected in table["cases"]:
            self.assertEqual(pace_intent(text), expected, text)

    def test_loose_tags_never_spoken(self):
        from phantom_voice.text import sources
        for s in ("SPEED: 1.3 Okay, faster!", "**SPEED: 1.3**\nOkay, faster!", "Speed: 1.3\nOkay, faster!"):
            self.assertEqual(speakable(s), "Okay, faster!", s)
        for s in ("SRC: https://a.test/x (Wikipedia)", "- SRC: https://a.test/x", "**SRC:** https://a.test/x"):
            self.assertEqual(speakable(s), "", s)
            self.assertEqual(sources(s), ["https://a.test/x"], s)

    def test_speed_only_at_the_start(self):
        from phantom_voice.text import finish_head_speed, head_speed
        self.assertEqual(head_speed("SPEED: 1.3\nOkay"), (True, 1.3))
        self.assertEqual(head_speed("SPEED: 1."), (False, None))  # the number is still arriving
        self.assertEqual(head_speed("Sure thing.\nSPEED: 1.6\n"), (True, None))
        self.assertEqual(finish_head_speed("SPEED: 1.3"), 1.3)  # a reply that is only the tag
        self.assertIsNone(finish_head_speed("Sure.\nSPEED: 1.3"))

    def test_settings_are_checked(self):
        import tempfile
        from phantom_voice import app
        with tempfile.TemporaryDirectory() as d:
            old, app.STATE_DIR = app.STATE_DIR, Path(d)
            try:
                f = Path(d) / "settings.json"
                for text, speed in (('{"speed": 5}', 1.6), ('{"speed": "fast"}', None), ('[1, 2]', None),
                                    ('{"speed": true}', None), ('not json', None)):
                    f.write_text(text)
                    self.assertEqual(app.load_settings().get("speed"), speed, text)
                app.save_settings({"speed": 1.15})
                self.assertEqual(app.load_settings(), {"speed": 1.15})
                self.assertFalse((Path(d) / "settings.json.tmp").exists())
                app.STATE_DIR = f / "sub"  # a file in the way: an OSError, logged, never raised
                app.save_settings({"speed": 1.0})
            finally:
                app.STATE_DIR = old


class VoiceStyle(unittest.TestCase):
    """The new (expressive) and old (classic) voice: switched by voice, kept in the settings file."""

    def test_shared_voice_cases(self):
        import json
        from phantom_voice.app import pace_intent, voice_intent
        voices = json.loads((Path(__file__).parent / "voice_cases.json").read_text())["cases"]
        speeds = json.loads((Path(__file__).parent / "speed_cases.json").read_text())["cases"]
        for text, expected in voices:
            self.assertEqual(voice_intent(text), expected, text)
            self.assertIsNone(pace_intent(text), text)  # a voice command is never a pace command
        for text, _ in speeds:
            self.assertIsNone(voice_intent(text), text)  # and the other way round

    def test_classic_is_the_earlier_voice(self):
        from phantom_voice.app import CLASSIC_MOOD_PITCH, CLASSIC_MOOD_SPEED, MOOD_PITCH, MOOD_SPEED, mood_tone
        # The values from before the expressive voice (commit ce91c2f).
        self.assertEqual(CLASSIC_MOOD_SPEED, {"calm": 1.0, "upbeat": 1.06, "careful": 0.95, "sorry": 0.93, "curious": 1.0})
        self.assertEqual(CLASSIC_MOOD_PITCH, {"calm": 1.0, "upbeat": 1.04, "careful": 0.98, "sorry": 0.97, "curious": 1.02})
        for mood in MOOD_SPEED:
            self.assertEqual(mood_tone("classic", mood), (CLASSIC_MOOD_SPEED[mood], CLASSIC_MOOD_PITCH[mood]))
            self.assertEqual(mood_tone("expressive", mood), (MOOD_SPEED[mood], MOOD_PITCH[mood]))

    def test_classic_prompt_has_no_tags(self):
        from phantom_voice.brain import Brain, TAGS
        b = Brain("true")
        self.assertIn(TAGS, b.system())  # the default: expressive
        b.voice = "classic"
        self.assertNotIn("mood tag", b.system())
        self.assertNotIn("{", b.system())
        self.assertIn("current pace: 1.00", b.system())

    def test_voice_setting_is_checked(self):
        import tempfile
        from phantom_voice import app
        with tempfile.TemporaryDirectory() as d:
            old, app.STATE_DIR = app.STATE_DIR, Path(d)
            try:
                f = Path(d) / "settings.json"
                for text, voice in (('{"voice": "classic"}', "classic"), ('{"voice": "expressive"}', "expressive"),
                                    ('{"voice": "robot"}', None), ('{"voice": 1}', None), ('{"speed": 1.2}', None)):
                    f.write_text(text)
                    self.assertEqual(app.load_settings().get("voice"), voice, text)
                app.save_settings({"speed": 1.15, "voice": "classic"})
                self.assertEqual(app.load_settings(), {"speed": 1.15, "voice": "classic"})
            finally:
                app.STATE_DIR = old

    def test_switching_by_voice(self):
        """The app itself: "use the old voice" switches, keeps it, and says so in the voice just chosen."""
        import tempfile
        from phantom_voice import app

        class FakeWorker:
            def __init__(self):
                self.sent = []

            def send(self, **cmd):
                self.sent.append(cmd)

        class FakeBrain:
            speed, voice = 1.0, "expressive"

            def cancel(self):
                pass

        with tempfile.TemporaryDirectory() as d:
            old, app.STATE_DIR = app.STATE_DIR, Path(d)
            try:
                a = app.Assistant.__new__(app.Assistant)
                a.worker, a.brain, a.orb = FakeWorker(), FakeBrain(), __import__("phantom_voice.orb", fromlist=["NoOrb"]).NoOrb()
                a.speed, a.voice, a.reply_id, a.state = 1.0, "expressive", 0, "listen"
                a.log = lambda *x: None
                a.ask("Use the old voice.")
                said = [c for c in a.worker.sent if c["cmd"] == "speak"][-1]
                self.assertEqual((a.voice, a.brain.voice, said["style"], said["text"]),
                                 ("classic", "classic", "classic", "Okay, this is my old voice."))
                self.assertNotIn("mood", said)  # the classic voice never had moods sent
                self.assertEqual(app.load_settings()["voice"], "classic")
                self.assertTrue(a.reply_done and a.worker.sent[-1]["cmd"] == "speak_end")
                a.ask("switch to the new voice")
                said = [c for c in a.worker.sent if c["cmd"] == "speak"][-1]
                self.assertEqual((a.voice, said["style"], said["text"]), ("expressive", "expressive", "Okay, this is my new voice!"))
                a.ask("new voice")
                self.assertEqual([c for c in a.worker.sent if c["cmd"] == "speak"][-1]["text"], "This is already my new voice!")
                a.ask("switch voices")
                self.assertEqual(a.voice, "classic")
                # A sentence of a reply in the classic voice: the mood from the words, the old values, no tag mood.
                a.reply_id += 1
                a.handle({"event": "_say", "id": a.reply_id, "text": "Sorry, it failed.", "mood": "upbeat"})
                said = a.worker.sent[-1]
                self.assertEqual((said["style"], said["pitch"], said["speed"]), ("classic", 0.97, 0.93))
            finally:
                app.STATE_DIR = old


if __name__ == "__main__":
    unittest.main()
