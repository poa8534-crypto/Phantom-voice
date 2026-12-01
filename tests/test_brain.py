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
    def test_two_text_blocks_never_run_together(self):
        f = Path(tempfile.mkdtemp()) / "claude"; f.write_text(FAKE); f.chmod(f.stat().st_mode | stat.S_IXUSR)
        s, said = Sentences(), []
        Brain(str(f)).ask("hi", lambda p: said.extend(s.feed(p)))
        said += s.flush()
        self.assertEqual(said, ["Let me check again", "Rust is at 1.100"])


if __name__ == "__main__":
    unittest.main()
