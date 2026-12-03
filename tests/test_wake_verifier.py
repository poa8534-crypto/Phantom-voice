"""The own-voice wake verifier's logic and the recorder's prompts (no microphone, no models).  python -I tests/test_wake_verifier.py"""
import sys
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "phantom_voice"))
sys.path.insert(0, str(ROOT / "tools"))
import record_voice as rv  # noqa: E402
import wake_verifier as wv  # noqa: E402


class Logic(unittest.TestCase):
    def test_speech_end_is_where_the_loud_part_stops(self):
        quiet = (np.random.default_rng(1).normal(0, 20, wv.CHUNK * 20)).astype(np.int16)
        loud = (np.random.default_rng(2).normal(0, 3000, wv.CHUNK * 6)).astype(np.int16)
        pcm = np.concatenate([quiet[: wv.CHUNK * 4], loud, quiet[: wv.CHUNK * 10]])
        self.assertEqual(wv.speech_end_chunk(pcm), 4 + 6 - 1)
        self.assertIsNone(wv.speech_end_chunk(quiet[: wv.CHUNK * 2]))

    def test_fires_needs_hits_in_a_row(self):
        self.assertTrue(wv.fires(np.array([0.1, 0.9, 0.9, 0.1]), 0.8))
        self.assertFalse(wv.fires(np.array([0.9, 0.1, 0.9, 0.1]), 0.8))

    def test_positive_rows_cover_the_phrase_end_and_skip_warmup(self):
        feats, scores = np.zeros((40, 4)), np.zeros(40)
        rows = wv.positive_rows(feats, scores, 20)
        self.assertEqual(rows, list(range(19, 25)))
        self.assertEqual(wv.positive_rows(feats, scores, 11)[0], wv.WARMUP)
        self.assertEqual(wv.positive_rows(feats, scores, None), [])

    def test_missing_or_broken_verifier_is_just_none(self):
        with __import__("tempfile").TemporaryDirectory() as d:
            old = wv.VERIFIER
            wv.VERIFIER = Path(d) / "nope.pkl"
            self.assertIsNone(wv.Verifier.load())
            (Path(d) / "bad.pkl").write_bytes(b"not a pickle")
            wv.VERIFIER = Path(d) / "bad.pkl"
            self.assertIsNone(wv.Verifier.load())
            wv.VERIFIER = old

    def test_training_refuses_too_few_clips(self):
        with __import__("tempfile").TemporaryDirectory() as d:
            (Path(d) / "p").mkdir(); (Path(d) / "n").mkdir()
            with self.assertRaises(SystemExit):
                wv.train(Path(d) / "p", Path(d) / "n", Path(d) / "v.pkl", Path(d) / "v.json", log=lambda *a: None)


class Recorder(unittest.TestCase):
    def test_plan_has_wake_variety_and_confusables(self):
        plan = rv.wake_plan()
        pos = [p for p in plan if p[0] == "positive"]
        neg = [p for p in plan if p[0] != "positive"]
        self.assertGreaterEqual(len(pos), 80)
        self.assertGreaterEqual(len(neg), 80)
        self.assertTrue(any("accent" in p[2] for p in pos))
        self.assertTrue(any("hey Travis" in p[2] for p in neg))
        self.assertEqual(len({(i, p[1]) for i, p in enumerate(plan)}), len(plan))  # file names never collide

    def test_sentences_are_many_unique_and_repeatable(self):
        s = rv.sentences(400)
        self.assertEqual(len(s), len(set(s)))
        self.assertGreaterEqual(len(s), 300)
        self.assertEqual(s, rv.sentences(400))  # same set every run, so "resume" skips the right ones

    def test_problem_checks(self):
        self.assertIn("nothing", rv.problem(None))
        self.assertIn("quiet", rv.problem(np.full(16000, 100, np.int16)))
        self.assertIn("loud", rv.problem(np.full(16000, 32700, np.int16)))
        self.assertIsNone(rv.problem((np.sin(np.arange(16000) / 7) * 6000).astype(np.int16)))


if __name__ == "__main__":
    unittest.main()
