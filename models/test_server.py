"""When speech recognition tries again, and with what. Fake models, so this is quick. See Tests in the README."""

import asyncio
import sys
import unittest
from types import ModuleType, SimpleNamespace
from unittest import mock

import numpy as np


class FakeWhisper:
    window = 0

    def __init__(self, *args, **kwargs):
        self.results: list[tuple[str, int]] = []  # (text, number of tokens) per call
        self.calls: list[SimpleNamespace] = []

    def transcribe(self, audio, **options):
        self.calls.append(SimpleNamespace(window=self.window, **options))
        text, tokens = self.results.pop(0) if self.results else ("", 0)
        return iter([SimpleNamespace(text=text, tokens=[0] * tokens, no_speech_prob=0.0)]), None


class FakePiper:
    config = SimpleNamespace(length_scale=1.0)

    @classmethod
    def load(cls, path):
        return cls()

    def synthesize(self, text, options):
        return []


def fake_module(name, **contents):
    module = ModuleType(name)
    module.__dict__.update(contents)
    return module


with mock.patch.dict(sys.modules, {
    "faster_whisper": fake_module("faster_whisper", WhisperModel=FakeWhisper),
    "piper": fake_module("piper", PiperVoice=FakePiper, SynthesisConfig=lambda **options: None),
}):
    import server


def seconds(n):
    return np.zeros(int(16000 * n), dtype=np.float32)


class WhisperText(unittest.TestCase):
    def transcribe(self, audio, *results):
        server.whisper.results, server.whisper.calls = list(results), []
        return server._whisper_text(audio, vad=True), server.whisper.calls

    def test_normal_question_takes_one_quick_try(self):
        text, calls = self.transcribe(seconds(3), ("What time is it?", 5))
        self.assertEqual(text, "What time is it?")
        self.assertEqual([(c.window, c.temperature) for c in calls], [(server.MIN_WINDOW, 0.0)])

    def test_repeated_text_is_tried_again_with_more_room(self):
        text, calls = self.transcribe(seconds(3), ("Tell me a joke. Tell me a joke.", 10), ("Tell me a joke.", 5))
        self.assertEqual(text, "Tell me a joke.")
        self.assertEqual([c.window for c in calls], [server.MIN_WINDOW, server.RETRY_WINDOW])

    def test_text_cut_off_in_the_middle_of_a_word_is_tried_again(self):
        good = "How long does it take to drive from Chennai to Bangalore?"
        # 3 s allow 56 new tokens, of which CTranslate2 uses about half.
        text, calls = self.transcribe(seconds(3), (f"{good} {good} How long does it take to dri", 29), (good, 12))
        self.assertEqual(text, good)
        self.assertEqual(len(calls), 2)

    def test_last_try_has_whispers_own_protection_against_repeating(self):
        _, short = self.transcribe(seconds(3), ("Yes yes", 2), ("Yes.", 2))
        _, long = self.transcribe(seconds(30), ("A long story.", 4))
        self.assertEqual([len(short), len(long)], [2, 1])
        for call in (short[-1], long[-1]):
            self.assertEqual(call.temperature, server.TEMPERATURES)
            self.assertIsNone(call.max_new_tokens)


class Warm(unittest.TestCase):
    def test_question_does_not_wait_for_the_voice_to_warm_up(self):
        locked = {}
        with mock.patch.object(server, "_warm_up_stt", lambda: locked.update(stt=server.stt_lock.locked())), \
             mock.patch.object(server, "_warm_up_tts", lambda: locked.update(tts=server.stt_lock.locked())):
            asyncio.run(server.warm())
        self.assertEqual(locked, {"stt": True, "tts": False})


if __name__ == "__main__":
    unittest.main()
