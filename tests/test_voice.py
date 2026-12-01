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


if __name__ == "__main__":
    unittest.main()
