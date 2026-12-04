import sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "phantom_voice"))
import focus as F  # noqa: E402


def node(i, pid, vols, state="running", cls="Stream/Output/Audio", name="x", mute=False):
    return {"id": i, "info": {"state": state, "props": {"media.class": cls, "node.name": name, "application.process.id": pid},
                              "params": {"Props": [{"channelVolumes": vols, "mute": mute}]}}}


class FocusTest(unittest.TestCase):
    def test_plan(self):
        self.assertEqual(F.plan([1.0, 1.0], True), [F.DUCK_LEFT, F.DUCK_RIGHT])
        self.assertEqual(F.plan([0.5, 0.5], False), [0.5 * F.DUCK_MONO] * 2)
        self.assertEqual(F.plan([1.0], True), [F.DUCK_MONO])  # a mono stream has no sides

    def test_foreign_streams_only(self):
        me = 4242
        nodes = [node(1, 1, [1.0, 1.0]),                              # another app, playing
                 node(2, 1, [1.0, 1.0], state="idle"),                # paused: left alone
                 node(3, 1, [1.0, 1.0], mute=True),                   # muted: left alone
                 node(4, 1, [1.0], cls="Audio/Sink"),                 # not a stream
                 node(5, 1, [1.0, 1.0], name="phantom-voice-ec-playback"),
                 node(6, me, [1.0, 1.0])]                             # her own
        self.assertEqual([s["id"] for s in F.foreign_streams(nodes, me)], [1])

    def test_restore_and_leftover(self):
        d = Path(tempfile.mkdtemp())
        calls = []
        F.set_volumes = lambda i, v: calls.append((i, [round(x, 3) for x in v]))
        F.dump = lambda: [node(7, 1, [0.2, 0.05])]
        F.RAMP_SECONDS = 0
        f = F.Focus(d, me=999999)  # no leftover yet
        f.saved = {7: [1.0, 1.0]}; f.stereo_voice = True; f._write()
        self.assertTrue((d / "focus.json").exists())
        F.Focus(d, me=999999)      # a new run after a crash puts the volume back
        self.assertEqual(calls[-1], (7, [1.0, 1.0])); self.assertFalse((d / "focus.json").exists())

    def test_nothing_else_playing(self):
        F.dump = lambda: []
        f = F.Focus(Path(tempfile.mkdtemp()), me=1)
        self.assertFalse(f.acquire(None)); self.assertEqual(f.saved, {})


if __name__ == "__main__":
    unittest.main()
