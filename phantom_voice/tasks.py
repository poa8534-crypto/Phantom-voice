"""Owner-defined background tasks the voice can start by name.

A FIXED allowlist. Saying "run the benchmark" runs exactly one known program, with no shell and with no argument
ever built from the spoken words: the words only pick which known task, never what it does. This is the one place
the voice starts a program that is not a desktop app (desktop.py), and like that one it never runs an arbitrary
command, never takes a path or flag from you, and never asks for root.

A task is long (a benchmark is a minute or more), so the app runs it off the turn and speaks a short result at the
end; `run` streams the program's own output line by line so the caller can keep the turn alive while it works.

Only the standard library here; the app imports this as a plain module.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Callable, Iterable

PY = Path.home() / ".local/opt/ctfdeck-voice/bin/python"
HARNESS = Path.home() / "Documents/CTF-Benchmark/harness"
REPORTS = Path.home() / "Documents/CTF-Benchmark/Reports"

# intent -> the exact argv to run. Absolute, fixed, no slot for spoken words.
ARGV: dict[str, list[str]] = {
    "benchmark": [str(PY), "-I", str(HARNESS / "run_benchmark.py"), "--models", "claude"],
    "report": [str(PY), "-I", str(HARNESS / "summarize.py"), "--model", "inkling"],
    "solve": [str(PY), "-I", str(HARNESS / "pi_solve.py"), "--tier", "exorvio"],
}
START: dict[str, str] = {
    "benchmark": "On it. Running the CTF benchmark now, this takes a minute.",
    "report": "On it. Having Inkling write the benchmark report.",
    "solve": "On it. Solving the Exorvio challenges with Pi and the local model; this needs a couple of minutes.",
}

# Whole-utterance phrases only (fullmatch), so a word like "benchmark" inside a real question never fires a task.
# Intents: "benchmark" and "report" run a program (ARGV); "read_report" reads the existing report aloud and loads
# it for questions (handled in the app, not here).
_PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"(?:please )?(?:run|start|do|kick off|begin)(?: the| a)?(?: ctf| capability)? "
                r"benchmark(?: run| suite| again)?(?: for me)?"), "benchmark"),
    (re.compile(r"(?:please )?benchmark (?:the |your )?(?:app|tool|phantom|ctfdeck|yourself|engine|models?)"), "benchmark"),
    (re.compile(r"(?:please )?(?:generate|make|write|create|produce|refresh|update)(?: the| a| my)?"
                r"(?: ctf)?(?: benchmark| capability)? report(?: again)?"), "report"),
    (re.compile(r"(?:please )?(?:summari[sz]e|write up) (?:the )?(?:benchmark|results|runs)"), "report"),
    (re.compile(r"(?:please )?(?:run|start) (?:the )?(?:exorvio |ctf |pi )?(?:challenge )?solver"), "solve"),
    (re.compile(r"(?:please )?(?:solve|have pi solve|run) (?:the )?(?:exorvio |ctf )?(?:challenges?|exercises?)"
                r"(?: with pi)?"), "solve"),
    (re.compile(r"(?:please )?read(?: me| it| us| out| aloud)*(?: the| my| this)?(?: whole| full| entire)?"
                r"(?: ctf)?(?: benchmark| capability)? report(?: aloud| out loud| to me)?"), "read_report"),
    (re.compile(r"(?:please )?(?:give me|get me|say|play)(?: me)?(?: the| my)?(?: whole| full)?"
                r"(?: ctf)?(?: benchmark| capability)? report(?: aloud| out loud| to me)?"), "read_report"),
    (re.compile(r"(?:please )?read it (?:to me|out loud|aloud)"), "read_report"),
]


def _norm(text: str) -> str:
    """Lowercase, drop surrounding politeness and punctuation, collapse spaces: a plain utterance to match."""
    t = (text or "").strip().lower()
    t = re.sub(r"^(?:hey |ok |okay |jarvis[, ]+|phantom[, ]+|can you |could you |would you |please )+", "", t)
    t = re.sub(r"[\s,.!?]+$", "", t)
    t = re.sub(r"\s+", " ", t).strip(" .,!?")
    return t


def match(text: str) -> str | None:
    """The task intent if the WHOLE utterance is one of the known task commands, else None."""
    t = _norm(text)
    if not t:
        return None
    for pattern, intent in _PATTERNS:
        if pattern.fullmatch(t):
            return intent
    return None


def summarize_output(intent: str, text: str, ok: bool) -> str:
    """Turn a task's own stdout into one short spoken line. Pure: the caller tests it without running anything."""
    if not ok:
        return {"benchmark": "The benchmark hit a problem and stopped. Have a look at the terminal for what went wrong.",
                "report": "I couldn't finish the report. The model or the benchmark folder may not be ready.",
                "solve": "The solver couldn't finish. The local model may not have started, or a challenge timed out."}.get(
                    intent, "That didn't finish.")
    if intent in ("benchmark", "solve"):
        wins = re.findall(r"^\s*([\w-]+)\s+(\d+)/(\d+)\s+solved", text, re.M)
        lead = "Benchmark done. " if intent == "benchmark" else "Done solving. "
        where = " The runs are saved in your CTF benchmark vault."
        if wins:
            parts = [f"{m} solved {s} of {n}" for m, s, n in wins]
            return lead + ", and ".join(parts) + "." + where
        return lead + "The results are saved in your CTF benchmark vault."
    if intent == "report":
        return ("The report is ready. It's in the Reports folder of your CTF benchmark vault, as a PDF and as notes "
                "I can read to you.")
    return "Done."


def run(intent: str, on_line: Callable[[str], None] | None = None,
        runner: Callable[[list[str]], Iterable[str]] | None = None) -> tuple[bool, str]:
    """Run the task, streaming each output line to `on_line` (to keep the turn alive), returning (ok, spoken line).

    `runner` yields the program's output lines and raises/stops when it ends; it defaults to a real subprocess. A
    test passes its own, so nothing is launched.
    """
    if intent not in ARGV:
        return False, "I don't have a task by that name."
    collected: list[str] = []

    def default_runner(argv: list[str]) -> Iterable[str]:
        p = subprocess.Popen(argv, cwd=str(HARNESS), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, bufsize=1)
        try:
            assert p.stdout is not None
            for line in p.stdout:
                yield line.rstrip("\n")
        finally:
            p.wait()
            if p.returncode:
                raise subprocess.CalledProcessError(p.returncode, argv)

    r = runner or default_runner
    ok = True
    try:
        for line in r(list(ARGV[intent])):
            collected.append(line)
            if on_line:
                on_line(line)
    except Exception:  # noqa: BLE001 - a non-zero exit or a missing program: report it, never crash the app
        ok = False
    return ok, summarize_output(intent, "\n".join(collected), ok)


# -- reading the existing report aloud (handled in the app, not run as a program) --

def latest_report(reports_dir: Path = REPORTS) -> Path | None:
    """The newest report markdown, or None if none has been written yet."""
    files = sorted(reports_dir.glob("benchmark-*.md")) if reports_dir.exists() else []
    return files[-1] if files else None


def report_for_speech(md: str) -> str:
    """The report's prose, cleaned of markdown so it reads naturally: drop the title and the italic byline, turn a
    '- ' bullet into a sentence, strip emphasis and stray symbols. The app splits the result into sentences."""
    out = []
    for raw in md.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("*") and line.endswith("*"):  # the "*By inkling, date*" byline
            continue
        if line.startswith(("-", "*", "•")):
            line = line.lstrip("-*• ").rstrip()
            if line and line[-1] not in ".!?":
                line += "."
        line = line.replace("**", "").replace("`", "").replace("*", "")
        if line:
            out.append(line)
    return " ".join(out)
