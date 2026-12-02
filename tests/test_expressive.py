"""Mood tags (never spoken), per-mood voice blends and pitch inside the voice model.   python -I tests/test_expressive.py
Silent: nothing is played, and the real voice model is not needed (a tiny model stands in for it)."""
import sys, unittest
from pathlib import Path
import numpy as np
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "phantom_voice"))
import prosody  # noqa: E402
from phantom_voice.text import (MOODS, Sentences, finish_head_speed, head_speed, sources, speakable,  # noqa: E402
                                strip_tags, tag_mood)


def said(*pieces):
    s, out = Sentences(), []
    for p in pieces:
        out += s.feed_tagged(p)
    return out + s.flush_tagged()


class Tags(unittest.TestCase):
    def test_tags_are_never_spoken(self):
        for raw, spoken in (("[upbeat] That's great!", "That's great!"), ("**[sorry]** I couldn't find it.", "I couldn't find it"),
                            ("[ Calm ] It is at three.", "It is at three"), ("Well [laugh] that was close.", "Well that was close"),
                            ("[excited] Wow!", "Wow!"), ("[whispering] Quiet now.", "Quiet now"), ("[upbeat]", "")):
            self.assertEqual(speakable(raw), spoken, raw)

    def test_other_brackets_are_left_alone(self):
        self.assertIn("[1]", speakable("See note [1] for more."))
        self.assertIn("citation needed", speakable("It was big [citation needed]."))

    def test_mood_of_a_tag(self):
        self.assertEqual(tag_mood("[upbeat] Yes!"), "upbeat")
        self.assertEqual(tag_mood("[happy] Yes!"), "upbeat")  # a synonym
        self.assertEqual(tag_mood("[sigh] [sorry] No."), "sorry")  # a sound has no mood
        self.assertIsNone(tag_mood("[angry] No."))  # unknown: no mood
        self.assertIsNone(tag_mood("No tag here."))

    def test_each_sentence_gets_its_mood(self):
        self.assertEqual(said("[upbeat] Great news! [calm] It ships ", "on Friday. [curious] Want the details?"),
                         [("upbeat", "Great news!"), ("calm", "It ships on Friday"), ("curious", "Want the details?")])

    def test_a_tag_split_across_pieces(self):
        self.assertEqual(said("[up", "beat] Wo", "w! [so", "rry] It broke."), [("upbeat", "Wow!"), ("sorry", "It broke")])

    def test_a_tag_on_its_own_carries_on(self):
        self.assertEqual(said("[upbeat]\n\nGreat!"), [("upbeat", "Great!")])
        self.assertEqual(said("[careful] Back it up. Then delete it."), [("careful", "Back it up"), ("careful", "Then delete it")])

    def test_no_tags_no_mood(self):
        self.assertEqual(said("Two plus two is four."), [(None, "Two plus two is four")])
        s = Sentences()
        self.assertEqual(s.feed("[upbeat] Yes! "), ["Yes!"])  # the plain interface still gives strings

    def test_tags_do_not_hide_speed_or_sources(self):
        self.assertEqual(speakable("[upbeat] SPEED: 1.3\nOkay, faster!"), "Okay, faster!")
        self.assertEqual(speakable("[calm] SRC: https://a.test/x"), "")
        self.assertEqual(sources("Hi.\n[calm] SRC: https://a.test/x\n"), ["https://a.test/x"])
        self.assertEqual(head_speed("[upbeat] SPEED: 1.3\nOkay"), (True, 1.3))
        self.assertEqual(head_speed("[upb"), (False, None))  # the tag is still arriving
        self.assertEqual(head_speed("[upbeat]"), (False, None))
        self.assertEqual(head_speed("[upbeat] Sure thing."), (True, None))
        self.assertEqual(finish_head_speed("[upbeat] SPEED: 1.3"), 1.3)

    def test_strip_keeps_words_apart(self):
        self.assertEqual(strip_tags("one[calm]two"), "one two")


class Moods(unittest.TestCase):
    def test_only_known_moods(self):
        from phantom_voice.app import MOOD_PITCH, MOOD_SPEED, sentence_mood
        self.assertEqual(set(MOODS), set(prosody.MOODS))
        for table in (MOOD_SPEED, MOOD_PITCH, prosody.MOOD_RANGE, prosody.MOOD_STYLE):
            self.assertEqual(set(table), set(MOODS))
        self.assertEqual(sentence_mood("upbeat", "It broke."), "upbeat")  # the tag wins over the word rules
        self.assertEqual(sentence_mood(None, "Sorry, it failed."), "sorry")  # no tag: the word rules
        self.assertEqual(sentence_mood("__class__", "Fine."), "calm")  # anything else is never used
        self.assertEqual(prosody.mood_name("shouting"), "calm")
        self.assertEqual(prosody.mood_name(None), "calm")

    def test_pitch_stays_in_the_worker_bounds(self):
        from phantom_voice.app import MOOD_PITCH, MOOD_SPEED
        # The mood level multiplies the model's own pitch (worker.py, pitch_inside), so it is deliberately wide:
        # the moods must be plainly different. The contour it rides on stays in [0.85, 1.18], so the whole factor
        # never leaves a range the voice model handles without turning her into a chipmunk or a drone.
        self.assertTrue(all(0.8 <= v <= 1.25 for v in MOOD_PITCH.values()))
        self.assertTrue(all(0.85 <= v * 1.18 <= 1.45 and 0.55 <= v * 0.85 for v in MOOD_PITCH.values()))
        self.assertTrue(all(0.7 <= v <= 1.6 for v in MOOD_SPEED.values()))
        self.assertGreater(MOOD_PITCH["upbeat"], MOOD_PITCH["calm"])
        self.assertLess(MOOD_PITCH["sorry"], MOOD_PITCH["calm"])
        self.assertGreater(prosody.MOOD_RANGE["upbeat"], prosody.MOOD_RANGE["sorry"])


class Blend(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(0)
        self.voices = {"af_bella": rng.standard_normal((510, 1, 256)).astype(np.float32),
                       "af_heart": rng.standard_normal((510, 1, 256)).astype(np.float32)}

    def test_timbre_half_is_untouched(self):
        b, d = self.voices["af_bella"], self.voices["af_heart"]
        out = prosody.blend(b, d, 0.4)
        self.assertTrue(np.array_equal(out[..., :128], b[..., :128]))
        np.testing.assert_allclose(out[..., 128:], 0.6 * b[..., 128:] + 0.4 * d[..., 128:], rtol=1e-6)
        self.assertTrue(np.array_equal(prosody.blend(b, d, 0.0), b))
        self.assertTrue(np.array_equal(prosody.blend(b, d, 5.0)[..., 128:], d[..., 128:]))  # weight is clamped

    def test_one_style_per_mood(self):
        styles = prosody.mood_voices(self.voices, "af_bella")
        self.assertEqual(set(styles), set(MOODS))
        for mood, arr in styles.items():
            self.assertEqual(arr.shape, (510, 1, 256))
            self.assertTrue(np.array_equal(arr[..., :128], self.voices["af_bella"][..., :128]), mood)
        w = {m: prosody.MOOD_STYLE[m][1] for m in MOODS}
        moved = {m: float(np.abs(styles[m][..., 128:] - self.voices["af_bella"][..., 128:]).mean()) for m in MOODS}
        self.assertEqual(max(moved, key=moved.get), max(w, key=w.get))  # the most blended mood moved the most

    def test_missing_donor_is_her_own_voice(self):
        styles = prosody.mood_voices({"af_bella": self.voices["af_bella"]}, "af_bella")
        for arr in styles.values():
            self.assertTrue(np.array_equal(arr, self.voices["af_bella"]))


def tiny_model() -> bytes:
    """A model shaped like Kokoro around the pitch: an input, a Reshape that writes the pitch tensor, and a consumer."""
    p = prosody
    shape = p._node("Constant", [], ["shape"], "shape", [p._s(1, "value") + p._ld(5, p._varint(1 << 3) + p._varint(2)
            + p._varint(2 << 3) + p._varint(7) + p._ld(9, np.array([1, -1], dtype=np.int64).tobytes())) + p._varint(20 << 3) + p._varint(4)])
    graph = (shape + p._node("Reshape", ["f0_in", "shape"], [p.F0_TENSOR], "/encoder/Reshape")
             + p._node("Identity", [p.F0_TENSOR], ["out"], "consumer") + p._s(2, "tiny")
             + p._float_input("f0_in", [1, "frames"]) + p._ld(12, p._s(1, "out") + p._ld(2, p._ld(1, p._varint(1 << 3) + p._varint(1)))))
    return p._varint(1 << 3) + p._varint(8) + p._ld(7, graph) + p._ld(8, p._varint(2 << 3) + p._varint(20))


class PitchInside(unittest.TestCase):
    def setUp(self):
        import onnxruntime as ort
        self.sess = ort.InferenceSession(prosody.patch_model(tiny_model()), providers=["CPUExecutionProvider"])
        # 200 Hz with a wobble, and unvoiced frames (about 0) at both ends.
        self.f0 = np.concatenate([[0.1, -0.3], 200 + 20 * np.sin(np.linspace(0, 6, 40)), [0.2, 0.0]]).astype(np.float32)[None]

    def run_with(self, spread=1.0, curve=None):
        curve = np.ones((1, prosody.CURVE_POINTS), np.float32) if curve is None else curve
        return self.sess.run(None, {"f0_in": self.f0, "pitch_range": np.array([spread], np.float32), "pitch_curve": curve})[0]

    def test_inputs(self):
        self.assertEqual({i.name for i in self.sess.get_inputs()}, {"f0_in", "pitch_range", "pitch_curve"})

    def test_neutral_is_unchanged(self):
        np.testing.assert_array_equal(self.run_with(), self.f0)

    def test_shift_and_range(self):
        voiced = self.f0[0] > 50
        up = self.run_with(curve=np.full((1, prosody.CURVE_POINTS), 2 ** (2 / 12), np.float32))[0]
        np.testing.assert_allclose(up[voiced] / self.f0[0][voiced], 2 ** (2 / 12), rtol=1e-5)
        wide = self.run_with(spread=1.5)[0]
        self.assertAlmostEqual(float(wide[voiced].mean()), float(self.f0[0][voiced].mean()), places=2)
        self.assertAlmostEqual(float(wide[voiced].std() / self.f0[0][voiced].std()), 1.5, places=3)
        for out in (up, wide):
            np.testing.assert_array_equal(out[~voiced], self.f0[0][~voiced])  # silence stays silence

    def test_a_contour_along_the_sentence(self):
        rise = np.linspace(1.0, 1.2, prosody.CURVE_POINTS, dtype=np.float32)[None]
        out = self.run_with(curve=rise)[0]
        voiced = np.flatnonzero(self.f0[0] > 50)
        ratio = out[voiced] / self.f0[0][voiced]
        self.assertLess(ratio[0], 1.02)
        self.assertGreater(ratio[-1], 1.17)

    def test_wrong_model_is_refused(self):
        with self.assertRaises(ValueError):
            prosody.patch_model(tiny_model().replace(prosody.F0_TENSOR.encode(), b"/encoder/Reshape_output_9"))
        with self.assertRaises(ValueError):
            prosody.patch_model(prosody.patch_model(tiny_model()))  # never patched twice


if __name__ == "__main__":
    unittest.main()
