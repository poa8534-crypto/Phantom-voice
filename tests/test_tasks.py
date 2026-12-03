"""The voice task layer: which utterances start a task, the fixed allowlist, and turning output into a spoken line.
Nothing is launched: run() is given a fake runner.   python -I tests/test_tasks.py"""
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "phantom_voice"))
from phantom_voice import tasks  # noqa: E402


class Match(unittest.TestCase):
    def test_benchmark_phrases(self):
        for t in ("run the benchmark", "run the ctf benchmark", "run benchmark",
                  "start the capability benchmark", "kick off the benchmark run", "do the benchmark again",
                  "benchmark the app", "benchmark the tool", "benchmark yourself", "benchmark the models",
                  "Hey Jarvis, run the benchmark", "Can you run the benchmark for me?", "please run the benchmark."):
            self.assertEqual(tasks.match(t), "benchmark", t)

    def test_generate_report_phrases(self):
        for t in ("generate the report", "write the report", "make the ctf report", "create the report",
                  "refresh the benchmark report", "summarize the benchmark", "summarise the results"):
            self.assertEqual(tasks.match(t), "report", t)

    def test_solve_phrases(self):
        for t in ("run the solver", "start the exorvio solver", "run the ctf solver", "run the challenge solver",
                  "solve the challenges", "solve the exorvio challenges", "solve the ctf challenges",
                  "have pi solve the challenges", "solve the exercises", "jarvis, solve the challenges"):
            self.assertEqual(tasks.match(t), "solve", t)

    def test_read_report_phrases(self):
        for t in ("read me the report", "read the report", "read me the whole report", "read the full report",
                  "read me the benchmark report", "read the report out loud", "read it to me", "read it out loud",
                  "give me the report", "give me the benchmark report", "say the report", "jarvis, read me the report"):
            self.assertEqual(tasks.match(t), "read_report", t)

    def test_non_tasks_never_match(self):
        for t in ("what is a ctf benchmark", "open the benchmark folder", "how did the benchmark go",
                  "tell me about the report", "run firefox", "what's in the report", "benchmark",
                  "the report says we solved ten", "", "   ", "report this bug", "run a scan on the file"):
            self.assertIsNone(tasks.match(t), t)


class Allowlist(unittest.TestCase):
    def test_every_intent_has_a_fixed_safe_argv(self):
        self.assertEqual(set(tasks.ARGV), set(tasks.START))
        for intent, argv in tasks.ARGV.items():
            self.assertIsInstance(argv, list)
            self.assertTrue(all(isinstance(a, str) for a in argv))
            self.assertIn("-I", argv)  # python runs isolated from the working dir
            self.assertTrue(argv[0].endswith("/python"), argv)  # a known interpreter, not a shell
            joined = " ".join(argv)
            for meta in ("&&", "||", ";", "|", "$(", "`", ">", "<", "sudo"):
                self.assertNotIn(meta, joined, (intent, meta))

    def test_an_unknown_intent_is_refused(self):
        ok, line = tasks.run("rm-rf", runner=lambda argv: iter(()))
        self.assertFalse(ok)
        self.assertIn("task", line.lower())


class Summaries(unittest.TestCase):
    def test_benchmark_summary_reads_the_tally(self):
        out = "5 challenge(s)\n\n  bench-x claude ... solved\n\nsummary:\n  claude   10/10 solved\n"
        line = tasks.summarize_output("benchmark", out, ok=True)
        self.assertIn("claude solved 10 of 10", line)

    def test_benchmark_summary_lists_several_models(self):
        out = "summary:\n  claude   9/10 solved\n  inkling  4/10 solved\n"
        line = tasks.summarize_output("benchmark", out, ok=True)
        self.assertIn("claude solved 9 of 10", line)
        self.assertIn("inkling solved 4 of 10", line)

    def test_solve_summary_reads_the_tally(self):
        line = tasks.summarize_output("solve", "summary:\n  pi-inkling  1/1 solved\n", ok=True)
        self.assertIn("pi-inkling solved 1 of 1", line)

    def test_failure_lines_are_honest(self):
        self.assertIn("problem", tasks.summarize_output("benchmark", "", ok=False).lower())
        self.assertIn("couldn't", tasks.summarize_output("report", "", ok=False).lower())
        self.assertIn("couldn't", tasks.summarize_output("solve", "", ok=False).lower())

    def test_report_success_points_at_the_vault(self):
        self.assertIn("report", tasks.summarize_output("report", "pdf: /x\n", ok=True).lower())


class Run(unittest.TestCase):
    def test_lines_are_streamed_and_the_result_parsed(self):
        seen = []
        out_lines = ["5 challenge(s)", "  bench-x claude ... solved", "summary:", "  claude   10/10 solved"]
        ok, line = tasks.run("benchmark", on_line=seen.append, runner=lambda argv: iter(out_lines))
        self.assertTrue(ok)
        self.assertEqual(seen, out_lines)  # every line reached the caller (it keeps the turn alive)
        self.assertIn("10 of 10", line)

    def test_a_failing_task_is_reported_not_raised(self):
        def boom(argv):
            yield "starting"
            raise subprocess.CalledProcessError(1, argv)
        ok, line = tasks.run("benchmark", runner=boom)
        self.assertFalse(ok)
        self.assertIn("problem", line.lower())

    def test_the_real_runner_targets_the_known_argv(self):
        # Without launching: capture what the default runner would exec by stubbing Popen.
        import phantom_voice.tasks as T
        captured = {}

        class FakePopen:
            def __init__(self, argv, **kw):
                captured["argv"], captured["kw"] = argv, kw
                self.stdout, self.returncode = iter(["summary:", "  claude   1/1 solved"]), 0

            def wait(self):
                return 0
        old = subprocess.Popen
        subprocess.Popen = FakePopen
        try:
            ok, line = T.run("benchmark")
        finally:
            subprocess.Popen = old
        self.assertTrue(ok)
        self.assertEqual(captured["argv"], T.ARGV["benchmark"])
        self.assertFalse(captured["kw"].get("shell", False))


class ReportReading(unittest.TestCase):
    def test_report_for_speech_drops_markdown_keeps_prose(self):
        md = ("# CTF Benchmark Report\n\n*By inkling, 2026-12-02. 10 runs.*\n\n"
              "The engine solved 10 of 10. Crypto was strong.\n\n"
              "- Add more medium challenges.\n- Track per-category timing.\n")
        s = tasks.report_for_speech(md)
        self.assertNotIn("#", s)
        self.assertNotIn("*", s)
        self.assertNotIn("By inkling", s)       # the byline is dropped
        self.assertIn("The engine solved 10 of 10.", s)
        self.assertIn("Add more medium challenges.", s)  # a bullet became a sentence

    def test_latest_report_picks_the_newest_or_none(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            self.assertIsNone(tasks.latest_report(p))
            (p / "benchmark-20261201.md").write_text("a")
            (p / "benchmark-20261202.md").write_text("b")
            self.assertEqual(tasks.latest_report(p).name, "benchmark-20261202.md")


class Dispatch(unittest.TestCase):
    """ask() sends a task phrase to run_task, and a normal question does not."""

    def _app(self):
        import types
        from phantom_voice.app import Assistant
        app = Assistant.__new__(Assistant)
        app.speed = 1.0
        app.voice = "expressive"
        app.desktop = types.SimpleNamespace(parse=lambda q: None)
        app.screen = types.SimpleNamespace(parse=lambda q: None, queue=[])
        app.calls = []
        app.run_task = lambda q, intent: app.calls.append(("run_task", q, intent))
        app.read_report = lambda q: app.calls.append(("read_report", q))
        return app

    def test_task_phrase_is_routed_to_run_task(self):
        from phantom_voice.app import Assistant
        app = self._app()
        Assistant.ask(app, "run the benchmark")
        self.assertEqual(app.calls, [("run_task", "run the benchmark", "benchmark")])

    def test_read_phrase_is_routed_to_read_report(self):
        from phantom_voice.app import Assistant
        app = self._app()
        Assistant.ask(app, "read me the whole report")
        self.assertEqual(app.calls, [("read_report", "read me the whole report")])

    def test_a_normal_question_is_not_a_task(self):
        from phantom_voice.app import Assistant
        app = self._app()
        # A plain question must fall through past run_task; stub the brain path it then enters.
        app.brain = type("B", (), {"cancel": lambda self: None})()
        app.worker = type("W", (), {"send": lambda self, **k: None})()
        import queue as _q
        app.events, app.reply_id = _q.Queue(), 0
        app.reply_done = app.speaking = app.said_in_reply = False
        app.set = lambda *a, **k: None
        app.log = lambda *a, **k: None
        app.brain.final_only = False
        try:
            Assistant.ask(app, "what is the flag format")
        except Exception:
            pass  # the brain thread setup may need more, but run_task must not have been called
        self.assertEqual(app.calls, [])


class ScreenDispatch(unittest.TestCase):
    """A spoken "what's in my terminal" takes a picture and hands it to the brain; "can you see my chrome" never does."""

    def _app(self, picture_ok=True):
        import queue as _q
        import threading
        from pathlib import Path
        import types
        from phantom_voice import screen as scr
        from phantom_voice.app import Assistant
        app = Assistant.__new__(Assistant)
        app.speed, app.voice = 1.0, "expressive"
        app.desktop = types.SimpleNamespace(parse=lambda q: None)
        wins = [scr.Win("3", "zsh", "qterminal.qterminal", 5, 5, 500, 300)]
        app.screen = scr.Screen(windows=lambda: wins, flash=lambda w: None)
        made = []

        def fake_picture(what, raise_window=None):
            if not picture_ok:
                return None, "Sorry, the screen picture didn't work.", ""
            d = Path(__import__("tempfile").mkdtemp(prefix="phantom-voice-shot-")); (d / "screen.png").write_bytes(b"x")
            made.append(d / "screen.png"); return d / "screen.png", "", "the terminal"
        app.screen.picture = fake_picture
        got, done = {}, threading.Event()

        def ask(q, on_text, on_search=lambda: None, image=None, image_of=""):
            got.update(q=q, image=image, image_of=image_of, existed=bool(image and Path(image).exists())); done.set(); return "ok"
        app.brain = types.SimpleNamespace(cancel=lambda: None, ask=ask)
        app.worker = types.SimpleNamespace(send=lambda **k: None)
        app.events, app.reply_id, app.log = _q.Queue(), 0, lambda *a: None
        app.set = lambda *a, **k: None
        app.said = []
        app.answer_at_once = lambda q, change: app.said.append(change())
        return app, got, done, made, Assistant

    def test_look_sends_the_picture_then_deletes_it(self):
        app, got, done, made, A = self._app()
        A.ask(app, "what's in my terminal")
        self.assertTrue(done.wait(3))
        self.assertTrue(got["existed"])
        self.assertEqual((got["q"], got["image_of"]), ("what's in my terminal", "the terminal"))
        for _ in range(50):
            if not made[0].exists():
                break
            __import__("time").sleep(0.05)
        self.assertFalse(made[0].exists())

    def test_failed_picture_is_said_not_sent(self):
        app, got, done, made, A = self._app(picture_ok=False)
        A.ask(app, "what's in my terminal")
        for _ in range(60):
            if app.events.qsize() >= 2:
                break
            __import__("time").sleep(0.05)
        evs = [app.events.get_nowait() for _ in range(app.events.qsize())]
        self.assertIn("Sorry, the screen picture didn't work.", [e.get("text") for e in evs])
        self.assertIn("_reply_done", [e["event"] for e in evs])
        self.assertFalse(done.is_set())  # never reached the model

    def test_can_you_see_does_not_take_a_picture(self):
        app, got, done, made, A = self._app()
        A.ask(app, "can you see my terminal")
        self.assertEqual(made, [])
        self.assertFalse(done.is_set())
        self.assertEqual(len(app.said), 1)


class SelfCommands(unittest.TestCase):
    """"Go away" hides her, "turn yourself off" exits, "ACTION: look" takes a picture and asks again."""

    def _app(self):
        import types
        from phantom_voice.app import Assistant
        app = Assistant.__new__(Assistant)
        app.speed, app.voice = 1.0, "expressive"
        app.said, app.woke, app.quit = [], [], []
        app.answer_at_once = lambda q, change: app.said.append(change())
        app.to_wake = lambda instant=False: app.woke.append(instant)
        app.orb = types.SimpleNamespace(quit=lambda: app.quit.append(1))
        app.worker = types.SimpleNamespace(send=lambda **k: None)
        app.log = lambda *a: None
        app.memory = __import__("phantom_voice.commands", fromlist=["x"]).Memory(Path(__import__("tempfile").mkdtemp()) / "m.json")
        return app, Assistant

    def test_go_away_hides_at_once_without_a_goodbye(self):
        import types
        app, A = self._app()
        app.brain = types.SimpleNamespace(cancel=lambda: None)
        app.reply_id = 0
        A.ask(app, "go away")
        self.assertEqual((app.woke, app.said, app.after, app.reply_id), ([True], [], None, 1))  # hidden at once

    def test_turn_yourself_off_exits_after_the_goodbye(self):
        app, A = self._app()
        A.ask(app, "turn yourself off")
        A.after_reply(app)
        self.assertEqual((app.quit, app.woke), ([1], []))

    def test_fallback_timer_if_the_goodbye_never_ends(self):
        app, A = self._app()
        app.after, app.after_at = "dismiss", 0.0
        self.assertTrue(A.finish_leaving(app))
        self.assertEqual(app.woke, [True])

    def test_remember_and_recall_by_voice(self):
        app, A = self._app()
        A.ask(app, "remember that my GPU is an RX 9070")
        A.ask(app, "what do you remember")
        self.assertIn("RX 9070", app.said[1][0])

    def test_model_asked_to_operate_the_screen_hands_over_to_the_controller(self):
        app, A = self._app()
        asked = []
        app.ask = lambda q: asked.append((q, app.force_computer))
        app.last_question, app.reply_id = "do 2 plus 2 on the calculator", 4
        app.looking = None
        A.run_actions(app, 4, [("computer", "")])
        self.assertEqual(app.looking, (4, None))
        A.handle(app, {"event": "_reply_done", "id": 4, "reply": "ACTION: computer"})
        self.assertEqual(asked, [("do 2 plus 2 on the calculator", True)])

    def test_computer_verb_is_allowed_only_without_arguments(self):
        from phantom_voice.desktop import check
        self.assertEqual(check("computer", "").verb, "computer")
        self.assertIsNone(check("computer", "rm -rf /"))

    def test_model_asked_to_look_takes_a_picture_and_asks_again(self):
        app, A = self._app()
        asked = []
        app.ask = lambda q: asked.append((q, app.force_look))
        app.last_question, app.reply_id, app.looking = "what is my gpu temperature", 7, (7, "")
        A.handle(app, {"event": "_reply_done", "id": 7, "reply": "ACTION: look screen"})
        self.assertEqual(asked, [("what is my gpu temperature", "screen")])
        self.assertIsNone(app.looking)


if __name__ == "__main__":
    unittest.main()
