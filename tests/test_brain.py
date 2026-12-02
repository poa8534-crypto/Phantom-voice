import os, stat, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from phantom_voice.brain import Brain
from phantom_voice.text import Sentences

FAKE = """#!/bin/sh
cat >/dev/null
printf '%s\\n' '{"type":"stream_event","event":{"type":"content_block_start","content_block":{"type":"text"}}}'
printf '%s\\n' '{"type":"stream_event","event":{"type":"content_block_delta","delta":{"type":"text_delta","text":"Let me check again."}}}'
printf '%s\\n' '{"type":"stream_event","event":{"type":"content_block_start","content_block":{"type":"text"}}}'
printf '%s\\n' '{"type":"stream_event","event":{"type":"content_block_delta","delta":{"type":"text_delta","text":"Rust is at 1.100."}}}'
printf '%s\\n' '{"type":"result","is_error":false,"result":"Let me check again.Rust is at 1.100."}'
"""


class T(unittest.TestCase):
    def test_context_is_prepended_and_clears(self):
        b = Brain.__new__(Brain)
        b.turns, b.keep, b.context = [], 6, ""
        self.assertNotIn("document", b.prompt("hello"))
        b.set_context("CTF benchmark report", "We solved ten of ten.")
        p = b.prompt("which category was weakest?")
        self.assertIn("We solved ten of ten.", p)
        self.assertIn("CTF benchmark report", p)
        self.assertIn("which category was weakest?", p)
        b.set_context("CTF benchmark report", "   ")  # empty clears it
        self.assertNotIn("document", b.prompt("hello"))

    def test_two_text_blocks_never_run_together(self):
        f = Path(tempfile.mkdtemp()) / "claude"; f.write_text(FAKE); f.chmod(f.stat().st_mode | stat.S_IXUSR)
        s, said = Sentences(), []
        Brain(str(f)).ask("hi", lambda p: said.extend(s.feed(p)))
        said += s.flush()
        self.assertEqual(said, ["Let me check again", "Rust is at 1.100"])


SLOW = """#!/bin/sh
cat >/dev/null
echo run >> {log}
sleep 3
printf '%s\\n' '{{"type":"result","is_error":false,"result":"late"}}'
"""


class Cancel(unittest.TestCase):
    def test_a_question_waiting_its_turn_is_cancelled_too(self):
        import threading, time
        d = Path(tempfile.mkdtemp()); f, log = d / "claude", d / "runs"
        f.write_text(SLOW.format(log=log)); f.chmod(0o755)
        b = Brain(str(f)); results = {}
        ta = threading.Thread(target=lambda: results.update(a=b.ask("a", lambda _: None))); ta.start()
        time.sleep(0.3)
        tb = threading.Thread(target=lambda: results.update(b=b.ask("b", lambda _: None))); tb.start()
        time.sleep(0.2)
        b.cancel()  # cancels A, and B which is still waiting for A
        ta.join(5); tb.join(5)
        self.assertEqual(results.get("b"), "")
        self.assertEqual(log.read_text().count("run"), 1, "B must never start")
        self.assertEqual(b.turns, [], "nothing unheard goes into the history")


SEARCH = """#!/bin/sh
cat >/dev/null
printf '%s\\n' '{"type":"stream_event","event":{"type":"content_block_start","content_block":{"type":"tool_use","name":"WebSearch","input":{}}}}'
printf '%s\\n' '{"type":"stream_event","event":{"type":"content_block_start","content_block":{"type":"text"}}}'
printf '%s\\n' '{"type":"stream_event","event":{"type":"content_block_delta","delta":{"type":"text_delta","text":"Found it."}}}'
printf '%s\\n' '{"type":"result","is_error":false,"result":"Found it."}'
"""


class Search(unittest.TestCase):
    def test_on_search_only_when_it_really_searches(self):
        for script, expected in ((SEARCH, 1), (FAKE, 0)):
            f = Path(tempfile.mkdtemp()) / "claude"; f.write_text(script); f.chmod(0o755)
            calls = []
            Brain(str(f)).ask("hi", lambda _: None, lambda: calls.append(1))
            self.assertEqual(len(calls), expected)


if __name__ == "__main__":
    unittest.main()
