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
# Lines for the screen, never spoken. The model does not always keep the exact format ("**SPEED: 1.3**",
# "Speed: 1.3 Okay!", "- SRC: https://a (Wikipedia)"), so markup around the tag and its case are allowed.
_MARK = r"[ \t>*_`-]*"
SRC = re.compile(rf"^{_MARK}SRC\s*:.*$", re.M | re.I)
SPEED = re.compile(rf"^{_MARK}SPEED\s*:[ \t*_`]*([0-9]*\.?[0-9]+)[ \t*_`]*", re.M | re.I)
SPEED_HEAD = re.compile(rf"\A\s*{_MARK}SPEED\s*:[ \t*_`]*([0-9]*\.?[0-9]+)", re.I)
# `ACTION: open_app firefox`: something to do on the desktop (desktop.py). Never spoken, wherever it is; acted on only
# at the very start of the reply (head_actions), never inside a quote, a code block, or after a web search.
ACTION = re.compile(rf"^{_MARK}ACTION\s*:.*$", re.M | re.I)
SEEN = re.compile(rf"^{_MARK}SEEN\s*:(.*)$", re.M | re.I)  # which window a picture answer came from: never spoken
ACTION_LINE = re.compile(r"[ \t*_`-]*ACTION\s*:[ \t*_`]*([A-Za-z_]+)(?:[ \t]+(.*?))?[ \t*_`]*", re.I)

# Mood tags: the model opens each sentence with one, "[upbeat] That's great!". They set how the sentence is said
# and are never spoken. Only these names mean anything; a close synonym is mapped, a sound ("[laugh]") is dropped.
# A tag can only ever change how one sentence sounds (pitch, pace, the orb's colour), so a tag that came from a
# web page through the model is harmless.
MOODS = ("calm", "upbeat", "careful", "sorry", "curious")
SYNONYMS = {
    "neutral": "calm", "plain": "calm", "relaxed": "calm", "warm": "calm", "gentle": "calm", "informative": "calm",
    "happy": "upbeat", "excited": "upbeat", "cheerful": "upbeat", "bright": "upbeat", "playful": "upbeat",
    "enthusiastic": "upbeat", "joyful": "upbeat", "amused": "upbeat", "proud": "upbeat",
    "serious": "careful", "cautious": "careful", "warning": "careful", "firm": "careful", "concerned": "careful",
    "sad": "sorry", "apologetic": "sorry", "sympathetic": "sorry", "disappointed": "sorry", "regretful": "sorry",
    "inquisitive": "curious", "questioning": "curious", "thoughtful": "curious", "wondering": "curious",
    "intrigued": "curious", "surprised": "curious",
}
SOUNDS = ("laugh", "laughs", "chuckle", "sigh", "sighs", "hmm", "pause", "breath", "gasp")
_KNOWN = "|".join(sorted({*MOODS, *SYNONYMS, *SOUNDS}, key=len, reverse=True))
TAG = re.compile(rf"[ \t]*[*_`]*\[\s*({_KNOWN})\s*\][*_`]*[ \t]*", re.I)
# A bare lowercase "[word]" at the start of a line is a tag the model made up: never spoken, no mood.
# "[1]" or "[citation needed]" are left alone.
LOOSE_TAG = re.compile(r"^([ \t>*_`-]*)\[[a-z]{2,14}\][ \t]*", re.M)
# A tag still arriving at the very start of the reply ("[", "[upb"): wait before deciding anything.
PARTIAL_TAG = re.compile(r"\A\s*[*_`]*\[[A-Za-z ]{0,14}\Z")


def mood_of_tag(word: str) -> str | None:
    w = word.strip().lower()
    return w if w in MOODS else SYNONYMS.get(w)


def tag_mood(text: str) -> str | None:
    """The mood of the first mood tag in `text` (sounds and unknown tags have none)."""
    for m in TAG.finditer(text):
        if (mood := mood_of_tag(m.group(1))) is not None:
            return mood
    return None


def strip_tags(text: str) -> str:
    """Every mood or sound tag removed, wherever it is, and any made-up tag at the start of a line."""
    text = TAG.sub(lambda m: " " if m.start() and not text[m.start() - 1].isspace() and m.end() < len(text) else "", text)
    return LOOSE_TAG.sub(r"\1", text)


def sources(reply: str) -> list[str]:
    return [m.group(0).rstrip(".,;") for line in SRC.findall(strip_tags(reply)) if (m := URL.search(line))]


def clamp_speed(v: float) -> float:
    return max(0.7, min(1.6, v))


def speed_in(reply: str) -> float | None:
    """The pace the model asked for with a `SPEED:` line, if any (never spoken)."""
    m = SPEED.search(reply)
    return clamp_speed(float(m.group(1))) if m else None


def head_speed(raw: str) -> tuple[bool, float | None]:
    """The pace set by a SPEED tag at the very start of a reply, as it streams in: (decided, pace).
    Only the start counts, so a SPEED line later on (say, from a web page) never changes anything.
    A mood tag before it ("[upbeat] SPEED: 1.3") does not hide it."""
    if PARTIAL_TAG.match(raw):
        return False, None  # a tag is still arriving
    raw = strip_tags(raw)
    m = SPEED_HEAD.match(raw)
    if m:
        rest = raw[m.end():]
        if rest and not re.match(r"[0-9.]", rest):
            return True, clamp_speed(float(m.group(1)))
        return False, None  # the number may not be complete yet
    start = raw.lstrip(" \t\n>*_`-")
    if "speed:".startswith(start.lower()[:6]) and len(start) < 6:
        return False, None  # could still become a SPEED tag
    return True, None


def finish_head_speed(raw: str) -> float | None:
    """At the end of a reply: a reply that is only "SPEED: 1.3" (no newline) still counts."""
    raw = strip_tags(raw)
    m = SPEED_HEAD.match(raw)
    return clamp_speed(float(m.group(1))) if m and not raw[m.end():].strip(" \t\n*_`") else None


def head_actions(raw: str, final: bool = False) -> tuple[bool, list[tuple[str, str]]]:
    """The `ACTION:` lines at the very start of a reply, as it streams in: (decided, [(verb, argument), ...]).
    Only finished lines count, and only up to the first line that is anything else (prose, a quote, a code fence),
    so an ACTION line further on (quoted from a web page, say) never does anything. A mood tag or a SPEED line
    before them does not hide them. `final`: the reply is complete, so its last line is finished too."""
    if not final and PARTIAL_TAG.match(raw):
        return False, []
    lines = strip_tags(raw).split("\n")
    done, tail = (lines, "") if final else (lines[:-1], lines[-1])
    found: list[tuple[str, str]] = []
    for line in done:
        if not line.strip():
            continue
        if (m := ACTION_LINE.fullmatch(line)):
            found.append((m.group(1), (m.group(2) or "").strip()))
        elif not SPEED_HEAD.match(line):
            return True, found
    if final:
        return True, found
    start = tail.lstrip(" \t*_`-").lower()
    if len(start) < 7 and ("action:".startswith(start) or "speed:".startswith(start[:6])) \
            or start.startswith(("action", "speed")):
        return False, found  # could still be (or is) an ACTION or SPEED line
    return True, found


def action_lines(reply: str) -> int:
    """How many ACTION lines a reply has anywhere (to log the ones that were not acted on)."""
    return len(ACTION.findall(strip_tags(reply)))


def speakable(text: str) -> str:
    text = strip_tags(text)
    text = SRC.sub(" ", text)
    text = SPEED.sub(" ", text)
    text = ACTION.sub(" ", text)
    text = SEEN.sub(" ", text)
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
        self.mood: str | None = None  # the last mood tag of this reply: an untagged sentence keeps it

    CLOSED = re.compile(r"^[ \t]*(```|~~~)[^\n]*\n.*?^[ \t]*\1[^\n]*(?:\n|$)", re.S | re.M)
    OPEN = re.compile(r"^[ \t]*(?:```|~~~)", re.M)

    def feed(self, piece: str) -> list[str]:
        return [s for _, s in self.feed_tagged(piece)]

    def flush(self) -> list[str]:
        return [s for _, s in self.flush_tagged()]

    def _said(self, raw: str) -> list[tuple[str | None, str]]:
        """A finished piece of the reply: its mood (its own tag, else the last one) and what is said."""
        if (mood := tag_mood(raw)) is not None:
            self.mood = mood  # a tag on its own ("[upbeat]" then a new paragraph) carries to the next sentence
        s = speakable(raw)
        return [(self.mood, s)] if s else []

    def feed_tagged(self, piece: str) -> list[tuple[str | None, str]]:
        """Like feed, with each sentence's mood (None until the reply has used a tag)."""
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
            out += self._said(sentence)
        return out

    def flush_tagged(self) -> list[tuple[str | None, str]]:
        rest, self.buf = self.CLOSED.sub("\n\n", self.buf), ""
        return self._said(rest)
