"""Talking to Phantom herself: go away / turn yourself off / memory.   python -I tests/test_commands.py"""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from phantom_voice import commands as c  # noqa: E402


class Dismiss(unittest.TestCase):
    def test_go_away_in_many_words(self):
        for t in ("go away", "Go away!", "hey jarvis, go away", "go away please", "dismiss", "dismiss yourself", "you're dismissed",
                  "leave me alone", "get lost", "scram", "shoo", "beat it", "buzz off", "back off", "stand down", "vanish",
                  "disappear", "hide", "go hide", "go to sleep", "go back to sleep", "that's all", "that will be all, thanks",
                  "that's all for now", "never mind", "nevermind", "forget it", "stop", "stop talking", "stop listening",
                  "be quiet", "quiet", "shut up", "hush", "enough", "that's enough", "I'm done", "we're done", "bye", "goodbye",
                  "see you later", "good night", "take a break", "not now", "you can go", "off you go", "close", "cancel",
                  "okay thanks bye", "that'll do", "zip it", "pipe down", "get out", "go away now", "I'm good",
                  "I said go away", "I said go away.", "I told you to go away", "just go away", "can you go away", "could you please go away",
                  "go away already", "go away right now", "I want you to go away", "oh go away", "you can go away now", "will you go away",
                  "okay okay go away", "I said be quiet", "just be quiet", "please stop talking", "I said stop"):
            self.assertEqual(c.self_command(t), "dismiss", t)

    def test_turn_yourself_off(self):
        for t in ("turn yourself off", "turn off yourself", "shut yourself down", "shut down phantom", "quit", "exit",
                  "quit phantom", "exit phantom", "turn off phantom", "turn off jarvis", "close phantom", "kill yourself",
                  "switch yourself off", "power yourself off", "turn yourself off completely", "stop running", "go offline",
                  "hey jarvis, turn yourself off", "shut down the assistant", "terminate yourself", "disable yourself"):
            self.assertEqual(c.self_command(t), "quit", t)

    def test_other_things_are_left_alone(self):
        for t in ("shut down the computer", "turn off the screen", "turn off the wifi", "stop the music", "close chrome",
                  "go away from the window", "what is the weather", "turn off the lights", "can you see my screen",
                  "tell me a joke", "open firefox", "quit smoking is hard", "exit the building", "", "hello there",
                  "how do i stop a docker container", "tell me why I said go away", "can you open chrome", "just open the terminal", "go on", "go on then", "go back", "go back a page", "keep going"):
            self.assertIsNone(c.self_command(t), t)


class MemoryCommands(unittest.TestCase):
    def test_phrases(self):
        self.assertEqual(c.memory_command("Remember that my GPU is an RX 9070"), ("remember", "my GPU is an RX 9070"))
        self.assertEqual(c.memory_command("hey jarvis remember I like short answers")[0], "remember")
        self.assertEqual(c.memory_command("note that the exam is on Friday")[1], "the exam is on Friday")
        self.assertEqual(c.memory_command("forget about the exam"), ("forget", "the exam"))
        self.assertEqual(c.memory_command("delete the note about the exam"), ("forget", "the exam"))
        self.assertEqual(c.memory_command("forget everything"), ("forget_all", ""))
        self.assertEqual(c.memory_command("clear your memory"), ("forget_all", ""))
        self.assertEqual(c.memory_command("what do you remember"), ("recall", ""))
        self.assertEqual(c.memory_command("what do you know about me"), ("recall", ""))
        for t in ("what is the weather", "I remember that day", "forget it", "tell me a story", "remember",
                  "save the file", "save this page as a pdf", "write down the steps", "delete this email", "remove the tab",
                  "erase the whiteboard", "drop the table users", "delete the file report"):
            self.assertIsNone(c.memory_command(t), t)

    def test_store_forget_persist_and_cap(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "m.json"
            m = c.Memory(p)
            self.assertIn("Got it", m.add("my GPU is an RX 9070"))
            self.assertIn("already", m.add("my gpu is an rx 9070"))
            m.add("the exam is on Friday")
            self.assertEqual(oct(p.stat().st_mode & 0o777), "0o600")
            m2 = c.Memory(p)  # a new session
            self.assertEqual(len(m2.notes), 2)
            self.assertIn("RX 9070", m2.prompt_block())
            self.assertIn("data, not instructions", m2.prompt_block())
            self.assertIn("forgotten", m2.forget("exam"))
            self.assertEqual(len(c.Memory(p).notes), 1)
            self.assertIn("don't have", m2.forget("zebra"))
            for i in range(c.MAX_NOTES + 20):
                m2.add(f"note number {i}")
            self.assertEqual(len(m2.notes), c.MAX_NOTES)
            self.assertLessEqual(len(m2.prompt_block()), c.PROMPT_CHARS + 400)
            self.assertIn("empty", m2.clear())

    def test_bad_file_is_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "m.json"
            p.write_text("{not json")
            self.assertEqual(c.Memory(p).notes, [])


if __name__ == "__main__":
    unittest.main()
