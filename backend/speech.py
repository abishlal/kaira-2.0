"""Client for the models container, plus text helpers for speech."""

import asyncio
import re
import time

import httpx
import numpy as np


KEEP_WARM_S = 60   # while someone may talk to Kaira, don't let the speech models sit idle longer than this


class SpeechClient:
    def __init__(self, base_url: str):
        self._http = httpx.AsyncClient(base_url=base_url, timeout=httpx.Timeout(60, connect=5))
        self._last_used = float("-inf")
        self._warm_task: asyncio.Task | None = None

    def _idle(self) -> bool:
        return time.monotonic() - self._last_used >= KEEP_WARM_S

    def warm_soon(self) -> None:
        """Like warm(), but without waiting for it."""
        if self._idle():
            self._warm_task = asyncio.create_task(self.warm())

    async def warm(self) -> None:
        """Run the models once if they haven't been used for a while: after sitting idle they start very slowly."""
        if not self._idle():
            return
        self._last_used = time.monotonic()
        try:
            await self._http.post("/warm")
        except httpx.HTTPError:
            pass  # only an optimisation; a real problem shows up on the next request

    async def health(self) -> bool:
        try:
            return (await self._http.get("/health")).status_code == 200
        except httpx.HTTPError:
            return False

    async def voices(self) -> list[str]:
        try:
            r = await self._http.get("/voices")
            r.raise_for_status()
            return r.json()["voices"]
        except httpx.HTTPError:
            return []

    async def stt(self, pcm: np.ndarray) -> tuple[str, int]:
        self._last_used = time.monotonic()
        r = await self._http.post(
            "/stt", content=pcm.astype(np.int16).tobytes(), headers={"content-type": "application/octet-stream"}
        )
        r.raise_for_status()
        data = r.json()
        return data["text"], data["ms"]

    async def tts(self, text: str, voice: str, speed: float) -> bytes:
        self._last_used = time.monotonic()
        r = await self._http.post("/tts", json={"text": text, "voice": voice, "speed": speed})
        r.raise_for_status()
        return r.content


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
    # One word may just be the end of the wake word, before the actual question.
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
