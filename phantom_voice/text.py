"""What may be said out loud, and where a spoken reply is cut into sentences.

Only prose is spoken. Code, links, paths, long values and source lines stay on screen (or in the log).
"""
import re

FENCE = re.compile(r"(?:```|~~~)[^\n]*\n.*?(?:```|~~~|$)", re.S)
URL = re.compile(r"\bhttps?://[^\s)]+")
PATH = re.compile(r"(?:^|\s)(?:/|~/|\./)[^\s]{2,}")
LONG = re.compile(r"(?<![A-Za-z0-9+/_=-])(?:[A-Fa-f0-9]{16,}|[A-Za-z0-9+/_-]{28,}={0,2})(?![A-Za-z0-9+/_-])")
SRC = re.compile(r"^\s*SRC:\s*(\S+)\s*$", re.M)
WEB_LEAD = None


def sources(reply: str) -> list[str]:
    return SRC.findall(reply)


def speakable(text: str) -> str:
    text = SRC.sub(" ", text)
    text = FENCE.sub(" ", text)
    text = re.sub(r"`([^`\n]+)`", lambda m: m.group(1) if re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{1,20}", m.group(1)) else " ", text)
    text = URL.sub(" a link ", text)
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


class Sentences:
    """Feed it the reply as it is written; it hands back each finished sentence. Code blocks are never split open."""

    END = re.compile(r"(?<=[.!?])\s+|\n\n")

    def __init__(self) -> None:
        self.buf = ""

    def feed(self, piece: str) -> list[str]:
        self.buf += piece
        out: list[str] = []
        while True:
            if self.buf.count("```") % 2 == 1:  # inside a code block: wait for it to close
                break
            m = self.END.search(self.buf)
            if not m:
                break
            sentence, self.buf = self.buf[: m.end()], self.buf[m.end():]
            if (s := speakable(sentence)):
                out.append(s)
        return out

    def flush(self) -> list[str]:
        s = speakable(self.buf)
        self.buf = ""
        return [s] if s else []
