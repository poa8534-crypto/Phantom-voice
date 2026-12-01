"""What may be said out loud, and where a spoken reply is cut into sentences.

Only prose is spoken. Code, links, paths, long values and source lines stay on screen (or in the log).
"""
import re

FENCE = re.compile(r"(?:```|~~~)[^\n]*\n.*?(?:```|~~~|$)", re.S)
URL = re.compile(r"\bhttps?://[^\s)]+")
PATH = re.compile(r"(?:^|\s)(?:/|~/|\./)[^\s]{2,}|\b[A-Za-z]:\\\S*|\b[\w.-]+/[\w./-]+")
DOMAIN = re.compile(r"\b(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|org|net|io|dev|ai|co|uk|de|in|gov|edu|xyz|app)\b(?:/\S*)?", re.I)
INDENTED = re.compile(r"^(?: {4,}|\t)(?![-*+]\s|\d+[.)]\s)\S.*$", re.M)
LONG = re.compile(r"(?<![A-Za-z0-9+/_=-])(?:[A-Fa-f0-9]{16,}|[A-Za-z0-9+/_-]{28,}={0,2})(?![A-Za-z0-9+/_-])")
SRC = re.compile(r"^\s*SRC:\s*(\S+)\s*$", re.M)
SPEED = re.compile(r"^\s*SPEED:\s*([0-9]*\.?[0-9]+)\s*$", re.M)
WEB_LEAD = None


def sources(reply: str) -> list[str]:
    return SRC.findall(reply)


def speed_in(reply: str) -> float | None:
    """The pace the model asked for with a `SPEED:` line, if any (never spoken)."""
    m = SPEED.search(reply)
    return max(0.7, min(1.6, float(m.group(1)))) if m else None


def speakable(text: str) -> str:
    text = SRC.sub(" ", text)
    text = SPEED.sub(" ", text)
    text = FENCE.sub(" ", text)
    text = re.sub(r"`([^`\n]+)`", lambda m: m.group(1) if re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{1,20}", m.group(1)) else " ", text)
    text = INDENTED.sub(" ", text)
    text = URL.sub(" a link ", text)
    text = DOMAIN.sub(" a link ", text)
    text = PATH.sub(" a file path ", text)
    text = LONG.sub(" a long value ", text)
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"^\s{0,3}#{1,6}\s+", "", text, flags=re.M)
    text = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", text, flags=re.M)
    text = re.sub(r"[*_~>|]+", " ", text)
    text = re.sub(r"\s*\n\s*", ". ", text)
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"(?:\.\s*){2,}", ". ", text)
    text = re.sub(r"\s+([.,;:!?])", r"\1", text).strip(" .")
    return text if re.search(r"[A-Za-z0-9]", text) else ""


ABBREV = re.compile(r"\b(?:e\.g|i\.e|etc|vs|Mr|Mrs|Dr|St)\.$", re.I)


class Sentences:
    """Feed it the reply as it is written; it hands back each finished sentence. Code blocks are never split open."""

    END = re.compile(r"(?<=[.!?])\s+|\n\n")

    def __init__(self) -> None:
        self.buf = ""

    CLOSED = re.compile(r"^[ \t]*(```|~~~)[^\n]*\n.*?^[ \t]*\1[^\n]*(?:\n|$)", re.S | re.M)
    OPEN = re.compile(r"^[ \t]*(?:```|~~~)", re.M)

    def feed(self, piece: str) -> list[str]:
        self.buf += piece
        # Finished code blocks are never spoken: drop them whole, before anything is split.
        self.buf = self.CLOSED.sub("\n\n", self.buf)
        out: list[str] = []
        while True:
            # Text after a code block that is still open waits until it closes.
            opened = self.OPEN.search(self.buf)
            head = self.buf[: opened.start()] if opened else self.buf
            m = next((m for m in self.END.finditer(head) if not ABBREV.search(head[: m.start()])), None)
            if not m:
                break
            sentence, self.buf = self.buf[: m.end()], self.buf[m.end():]
            if (s := speakable(sentence)):
                out.append(s)
        return out

    def flush(self) -> list[str]:
        s = speakable(self.CLOSED.sub("\n\n", self.buf))
        self.buf = ""
        return [s] if s else []
