"""When a voice turn ends, what gets transcribed, and how speech is sent back. Fake speech models and a fake Claude."""

import asyncio
import json
from types import SimpleNamespace

import numpy as np
import pytest

import config
import session as session_module
from listening import FRAME
from session import AUDIO_CHUNK, END_SILENCE, QUICK_END, Session

TALK = np.full(FRAME, 1000, dtype=np.int16).tobytes()
QUIET = np.zeros(FRAME, dtype=np.int16).tobytes()


class FakeVoiceActivity:
    def prob(self, frame):
        return 0.9 if frame.any() else 0.0


class FakeSpeech:
    def __init__(self, *texts):
        self.texts = list(texts)     # one per stt call; an exception is raised instead
        self.heard: list[int] = []   # length of each stt call's audio, in frames
        self.pcm = b"\x01\x00" * 24000

    async def stt(self, pcm):
        self.heard.append(len(pcm) // FRAME)
        text = self.texts.pop(0)
        if isinstance(text, Exception):
            raise text
        return text, 5

    async def tts(self, text, voice, speed):
        return self.pcm


class FakeBrain:
    def __init__(self, answers=True):
        self.answers = answers
        self.asked: list[str] = []

    async def ask(self, text):
        self.asked.append(text)
        if not self.answers:
            await asyncio.sleep(3600)
        yield {"type": "text", "text": "Here is the answer."}
        yield {"type": "done", "duration_ms": 5}

    async def interrupt(self):
        pass


class FakeSocket:
    def __init__(self):
        self.audio: list[bytes] = []
        self.messages: list[dict] = []

    async def send_json(self, msg):
        self.messages.append(json.loads(json.dumps(msg)))

    async def send_bytes(self, data):
        self.audio.append(data)


@pytest.fixture
def make(db, monkeypatch):
    monkeypatch.setattr(session_module, "VoiceActivity", FakeVoiceActivity)
    config.update_settings({"mode": "handsfree"})

    def build(speech, brain=None):
        ctx = SimpleNamespace(db=db, speech=speech, brain=brain or FakeBrain(), make_wake_word=lambda: None)
        return Session(FakeSocket(), ctx)
    return build


async def feed(s, frame, count):
    for _ in range(count):
        await s.on_audio(frame)
        await asyncio.sleep(0.002)  # let the transcription and the turn run


def test_complete_sentence_ends_the_turn_early(make):
    s = make(FakeSpeech("What time is it?"))

    async def run():
        await feed(s, TALK, 5)
        await feed(s, QUIET, QUICK_END - 1)
        assert s.state == "listening"
        await feed(s, QUIET, 1)
        assert s.ctx.brain.asked == ["What time is it?"]
        assert len(s.ctx.speech.heard) == 1  # the transcript made during the pause is reused
        await s.close()
    asyncio.run(run())


def test_unfinished_sentence_gets_the_full_pause(make):
    s = make(FakeSpeech("Remind me to."))

    async def run():
        await feed(s, TALK, 5)
        await feed(s, QUIET, END_SILENCE - 1)
        assert s.state == "listening"
        await feed(s, QUIET, 1)
        assert s.ctx.brain.asked == ["Remind me to."]
        await s.close()
    asyncio.run(run())


def test_talking_on_after_a_short_pause_drops_the_early_transcript(make):
    s = make(FakeSpeech("Call Mom.", "Call Mom at seven."))

    async def run():
        await feed(s, TALK, 5)
        await feed(s, QUIET, 3)
        await feed(s, TALK, 5)
        await feed(s, QUIET, QUICK_END)
        assert s.ctx.brain.asked == ["Call Mom at seven."]
        assert s.ctx.speech.heard == [7, 15]  # the second one covers everything said
        await s.close()
    asyncio.run(run())


def test_talking_again_before_the_answer_keeps_the_first_part(make):
    s = make(FakeSpeech("Book a table.", "Book a table for two."), FakeBrain(answers=False))

    async def run():
        await feed(s, TALK, 5)
        await feed(s, QUIET, QUICK_END)
        assert s.state == "thinking"
        first = 5 + QUICK_END
        await feed(s, TALK, 6)
        assert s.state == "listening"
        await feed(s, QUIET, QUICK_END)
        assert s.ctx.brain.asked == ["Book a table.", "Book a table for two."]
        assert s.ctx.speech.heard[1] == first + 6 + 2
        await s.close()
    asyncio.run(run())


def test_interrupting_an_answer_starts_a_new_question(make):
    s = make(FakeSpeech("Tell me a story.", "Stop that please."))

    async def run():
        await feed(s, TALK, 5)
        await feed(s, QUIET, QUICK_END)
        await asyncio.sleep(0.02)
        assert s.state == "speaking"
        await feed(s, TALK, 6)
        await feed(s, QUIET, QUICK_END)
        assert s.ctx.speech.heard[1] <= 5 + 6 + 2  # only the interruption (and its short lead-in)
        await s.close()
    asyncio.run(run())


def test_failed_early_transcription_is_tried_again(make):
    s = make(FakeSpeech(RuntimeError("connection lost"), "What time is it?"))

    async def run():
        await feed(s, TALK, 5)
        await feed(s, QUIET, END_SILENCE)
        assert s.ctx.brain.asked == ["What time is it?"]
        await s.close()
    asyncio.run(run())


def test_speech_is_sent_in_small_pieces(make):
    s = make(FakeSpeech())
    asyncio.run(s.send_audio(s.ctx.speech.pcm + b"\x02\x00"))
    assert max(map(len, s.ws.audio)) == AUDIO_CHUNK and all(len(a) % 2 == 0 for a in s.ws.audio)
    assert b"".join(s.ws.audio) == s.ctx.speech.pcm + b"\x02\x00"
