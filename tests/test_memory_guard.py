"""Idle unloading of the speech models: unloaded only when idle AND waiting for the wake phrase, reloaded on demand.
Real models are loaded here (takes ~5 s).   python -I tests/test_memory_guard.py"""
import gc
import sys
import threading
import time
import types
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "phantom_voice"))
import worker  # noqa: E402


def rss() -> float:
    return int(open("/proc/self/statm").read().split()[1]) * 4096 / 1e6


class Guard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rec, cls.speaker = worker.Recogniser(), worker.Speaker()

    def test_unload_frees_memory_and_everything_reloads_on_use(self):
        full = rss()
        self.rec.unload(); self.speaker.unload(); gc.collect(); worker.trim_memory()
        self.assertFalse(self.rec.loaded or self.speaker.loaded)
        self.assertLess(rss(), full - 800, f"expected >800 MB back, got {full - rss():.0f}")
        # used again: loads by itself
        pcm = np.concatenate(list(self.speaker.engine.synth("Hello there."))).astype(np.float32)
        self.assertGreater(pcm.size, 10000)
        self.assertEqual(self.rec.transcribe(np.concatenate([np.zeros(8000, np.float32), pcm[:48000]])).strip() != "x", True)
        self.assertTrue(self.rec.loaded and self.speaker.loaded)
        self.assertEqual((self.speaker.engine_name, self.speaker.rate > 0), (self.speaker.engine.name, True))

    def _run_guard(self, mode, idle_for, busy=False):
        worker.IDLE_UNLOAD_S = 0.05
        worker._ACTIVE[0] = time.monotonic() - idle_for
        rec = types.SimpleNamespace(loaded=True, unload=lambda: calls.append("rec"))
        spk = types.SimpleNamespace(loaded=True, unload=lambda: calls.append("spk"), busy=lambda: busy)
        calls = []
        real_sleep = time.sleep
        n = [0]

        def sleep(_):
            n[0] += 1
            if n[0] > 1:
                raise SystemExit  # one pass of the loop is enough
        worker.time.sleep = sleep
        try:
            worker.memory_guard(types.SimpleNamespace(mode=mode), rec, spk)
        except SystemExit:
            pass
        finally:
            worker.time.sleep = real_sleep
        return calls

    def test_only_when_idle_and_waiting_for_the_wake_phrase(self):
        self.assertEqual(self._run_guard("wake", 10), ["rec", "spk"])
        self.assertEqual(self._run_guard("talk", 10), [])      # a conversation or the mic button: never
        self.assertEqual(self._run_guard("wake", 0.0), [])     # just used
        self.assertEqual(self._run_guard("wake", 10, busy=True), [])  # still speaking
        worker.IDLE_UNLOAD_S = 120.0

    def test_waking_loads_the_models_in_the_background(self):
        self.rec.unload(); self.speaker.unload()
        t = time.monotonic()
        worker.warm_up(self.rec, self.speaker)
        self.assertTrue(self.rec.loaded and self.speaker.loaded)
        self.assertLess(time.monotonic() - t, 6)


if __name__ == "__main__":
    unittest.main()
