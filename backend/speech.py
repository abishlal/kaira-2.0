"""Client for the models container, plus text helpers for speech."""

import asyncio
import re
import time
from collections.abc import Callable

import httpx
import numpy as np


STT_LIMIT = httpx.Timeout(120, connect=5)   # two minutes of talk need about half a minute, on a busy server more
COLD_AFTER_S = 8   # a PC that is short of memory has moved the speech models to its disk by then. Getting them back takes seconds
A_LITTLE = {"/stt": {"content": bytes(32000)}, "/tts": {"json": {"text": "Ready when you are."}}}   # a second of silence, a few words
AWAY = (httpx.ConnectError, httpx.ConnectTimeout)


class SpeechClient:
    def __init__(self, base_url: str):
        self._http = httpx.AsyncClient(base_url=base_url, timeout=httpx.Timeout(60, connect=5))
        self._last_used = {"/stt": float("-inf"), "/tts": float("-inf")}
        self._warming: dict[str, asyncio.Task] = {}   # kept, so that they run to their end
        self.ok: bool | None = None    # is the speech service there? None = not known yet. Without it, Kaira only writes
        self.voices: list[str] = []
        self.names: Callable[[], list[str]] = list   # names that the user may say, so that they are understood

    def _idle(self, path: str) -> bool:
        return time.monotonic() - self._last_used[path] >= COLD_AFTER_S

    def wake(self, path: str) -> None:
        """Run one of the models once if it hasn't been used for a while: the hearing while the user still talks, and the voice
        while Claude thinks. Not both at once, because then they only slow each other down."""
        if self.ok is not False and self._idle(path):
            self._last_used[path] = time.monotonic()
            self._warming[path] = asyncio.create_task(self._quietly(path, **A_LITTLE[path]))

    async def _quietly(self, path: str, **content) -> None:
        try:
            await self._http.post(path, **content)
        except httpx.HTTPError:
            pass  # only an optimisation; a real problem shows up on the next request

    def warm_soon(self) -> None:
        """Like warm(), but without waiting for it."""
        if self._idle("/stt"):
            self._warming["/warm"] = asyncio.create_task(self.warm())

    async def warm(self) -> None:
        """Run both models once if they haven't been used for a while. Only for when the user is about to talk: otherwise
        speech does no work."""
        if not self._idle("/stt") or self.ok is False:
            return
        self._last_used = dict.fromkeys(self._last_used, time.monotonic())
        await self._quietly("/warm")

    async def check(self, limit: float = 8) -> bool:
        """Is the speech service there? No answer within `limit` seconds changes nothing: it may just be busy."""
        try:
            async with asyncio.timeout(limit):
                r = await self._http.get("/voices")
            r.raise_for_status()
            self.voices, self.ok = r.json()["voices"], True
        except AWAY:
            self.ok = False
        except (httpx.HTTPError, TimeoutError):
            pass
        return bool(self.ok)

    async def _post(self, path: str, **content) -> httpx.Response:
        self._last_used[path] = time.monotonic()
        try:
            r = await self._http.post(path, **content)
        except AWAY:
            self.ok = False
            raise
        r.raise_for_status()
        return r

    async def stt(self, pcm: np.ndarray) -> tuple[str, int]:
        r = await self._post("/stt", content=pcm.astype(np.int16).tobytes(), timeout=STT_LIMIT,
                             params={"hint": f"{', '.join(names)}."} if (names := self.names()) else None,
                             headers={"content-type": "application/octet-stream"})
        data = r.json()
        return data["text"], data["ms"]

    async def tts(self, text: str, voice: str, speed: float) -> bytes:
        return (await self._post("/tts", json={"text": text, "voice": voice, "speed": speed})).content


_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_URL = re.compile(r"https?://\S+")
_MARKS = re.compile(r"[*_#`>|~]+")
_BULLET = re.compile(r"^\s*(?:[-•]|\d+[.)])\s+", re.M)
_EMOJI = re.compile("[\U0001F000-\U0001FFFF☀-➿️]")


def clean_for_speech(text: str) -> str:
    text = _LINK.sub(r"\1", text)
    text = _URL.sub("a link", text)
    text = _BULLET.sub("", text)
    text = _MARKS.sub("", text)
    text = _EMOJI.sub("", text)
    text = text.replace("°C", " degrees").replace("°F", " degrees Fahrenheit").replace("°", " degrees")
    return re.sub(r"\s+", " ", text).strip()


# Nobody ends a request on these, so the user is probably still thinking about the next word.
_UNFINISHED = {
    "a", "an", "the", "and", "or", "but", "so", "because", "if", "that", "to", "of", "for", "with", "from", "in", "on",
    "at", "by", "my", "your", "is", "are", "um", "uh",
}


def sounds_finished(text: str) -> bool:
    """True if a transcript reads like a complete sentence, so there's no need to wait for more silence."""
    text = text.strip()
    if not text.endswith((".", "?", "!")) or text.endswith("..."):
        return False
    words = re.findall(r"[\w']+", text.lower())
    # One word may just be how it starts: "Kaira."
    return len(words) >= 2 and words[-1] not in _UNFINISHED


class SentenceSplitter:
    """Turns a stream of text deltas into speakable sentences as early as possible."""

    # Sentence end = . ! ? followed by whitespace (so "3.5" doesn't split), or a newline.
    _BOUNDARY = re.compile(r"[.!?](?=\s)|\n")

    # For the very first chunk, a comma after enough words is good enough: it gets audio out sooner.
    _FIRST = re.compile(r"[.!?,;:](?=\s)|\n")

    def __init__(self, min_chars: int = 12, first_chars: int = 40):
        self.buf = ""
        self.min_chars = min_chars
        self.first_chars = first_chars
        self.emitted = False

    def feed(self, delta: str) -> list[str]:
        self.buf += delta
        out, start = [], 0
        if not self.emitted:
            for m in self._FIRST.finditer(self.buf):
                if m.group() == "\n" or m.end() >= self.first_chars:
                    first = self.buf[: m.end()].strip()
                    if first:
                        out.append(first)
                        self.emitted = True
                    start = m.end()
                    break
        for m in self._BOUNDARY.finditer(self.buf, start):
            if m.group() != "\n" and m.end() - start < self.min_chars:
                continue  # too short ("Hi."), merge with the next sentence
            sentence = self.buf[start:m.end()].strip()
            start = m.end()
            if sentence:
                out.append(sentence)
        self.buf = self.buf[start:]
        if out:
            self.emitted = True
        return out

    def flush(self) -> list[str]:
        rest, self.buf = self.buf.strip(), ""
        return [rest] if rest else []
