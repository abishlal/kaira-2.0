"""When a voice turn ends, what gets transcribed, and how speech is sent back. Fake speech models and a fake Claude."""

import asyncio
import json
from types import SimpleNamespace

import numpy as np
import pytest

import config
import session as session_module
from listening import FRAME
from main import Hub
from mood import Mood
from tools import TurnState
from session import AUDIO_CHUNK, EARLY_STT_MAX, END_SILENCE, QUICK_END, Session


def sound(level):
    """A frame that the fake voice detector scores as level / 1000."""
    return np.full(FRAME, level, dtype=np.int16).tobytes()


TALK, SOFT_TALK, FAINT, QUIET = sound(900), sound(600), sound(400), sound(0)


class FakeVoiceActivity:
    def prob(self, frame):
        return frame[0] / 1000

    def reset(self):
        pass


class FakeSpeech:
    def __init__(self, *texts):
        self.texts = list(texts)     # one per stt call; an exception is raised instead
        self.heard: list[int] = []   # length of each stt call's audio, in frames
        self.pcm = b"\x01\x00" * 24000
        self.woken: list[str] = []
        self.ok = True

    def wake(self, path):
        self.woken.append(path)

    def warm_soon(self):
        pass

    async def stt(self, pcm):
        self.heard.append(len(pcm) // FRAME)
        text = self.texts.pop(0)
        if isinstance(text, Exception):
            raise text
        return text, 5

    async def tts(self, text, voice, speed):
        return self.pcm


class FakeBrain:
    def __init__(self, answers=True, tool=None):
        self.answers, self.tool = answers, tool
        self.asked: list[str] = []

    async def ask(self, text, **seen):
        self.asked.append(text)
        if self.tool:
            yield {"type": "tool", "name": self.tool, "label": self.tool}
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

    def got(self, kind):
        return [m for m in self.messages if m["type"] == kind]


@pytest.fixture
def make(db, monkeypatch):
    monkeypatch.setattr(session_module, "VoiceActivity", FakeVoiceActivity)

    def build(speech, brain=None):
        ctx = SimpleNamespace(db=db, speech=speech, brain=brain or FakeBrain(), mood=Mood(), turn=TurnState())
        ctx.hub = Hub(ctx)
        return Session(FakeSocket(), ctx)
    return build


async def talk(s, on=True):
    await s.on_message({"type": "talk", "on": on})


async def feed(s, frame, count):
    for _ in range(count):
        await s.on_audio(frame)
        await asyncio.sleep(0.002)  # let the transcription and the turn run


def test_complete_sentence_ends_the_turn_early(make):
    s = make(FakeSpeech("What time is it?"))

    async def run():
        await talk(s)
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
        await talk(s)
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
        await talk(s)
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
        await talk(s)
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


def test_short_addition_before_the_answer_is_heard(make):
    s = make(FakeSpeech("Remind me to call Mom.", "Remind me to call Mom at two."), FakeBrain(answers=False))

    async def run():
        await talk(s)
        await feed(s, TALK, 5)
        await feed(s, QUIET, QUICK_END + 2)
        assert s.state == "thinking"
        await feed(s, SOFT_TALK, 2)
        await feed(s, QUIET, QUICK_END)
        assert s.ctx.brain.asked[-1] == "Remind me to call Mom at two."
        await s.close()
    asyncio.run(run())


def test_question_that_used_a_tool_is_not_asked_again(make):
    s = make(FakeSpeech("Remind me to call Mom.", "Thank you Kaira."), FakeBrain(answers=False, tool="remember"))

    async def run():
        await talk(s)
        await feed(s, TALK, 5)
        await feed(s, QUIET, QUICK_END)
        assert s.state == "thinking"
        await feed(s, SOFT_TALK, 3)
        assert s.state == "thinking"  # not a pause any more, so it takes clear speech to interrupt
        await feed(s, TALK, 4)
        assert s.state == "listening"
        await feed(s, QUIET, QUICK_END)
        assert s.ctx.speech.heard[1] <= 5 + 4 + 2  # only the new words (and their short lead-in)
        await s.close()
    asyncio.run(run())


def test_noise_after_ending_the_question_with_the_button_does_not_interrupt(make):
    s = make(FakeSpeech("What time is it?"), FakeBrain(answers=False))

    async def run():
        await talk(s)
        await feed(s, TALK, 6)
        await talk(s, on=False)
        assert s.state == "thinking"  # at once, without waiting for silence
        await feed(s, SOFT_TALK, 3)
        assert s.state == "thinking" and s.ctx.brain.asked == ["What time is it?"]
        await s.close()
    asyncio.run(run())


def test_quiet_last_words_are_transcribed(make):
    s = make(FakeSpeech("Remind me at seven.", "Remind me at seven in the evening."))

    async def run():
        await talk(s)
        await feed(s, TALK, 5)
        await feed(s, QUIET, 2)
        await feed(s, FAINT, 3)
        await feed(s, QUIET, 3)
        assert s.ctx.brain.asked == ["Remind me at seven in the evening."]
        assert s.ctx.speech.heard == [7, 11]  # the second one starts once the faint words are over
        await s.close()
    asyncio.run(run())


def test_long_recording_is_only_transcribed_once(make):
    s = make(FakeSpeech("A long question?"))
    length = EARLY_STT_MAX // FRAME + 1

    async def run():
        await talk(s)
        await feed(s, TALK, length)
        await feed(s, QUIET, END_SILENCE - 1)
        assert s.state == "listening" and s.ctx.speech.heard == []
        await feed(s, QUIET, 1)
        assert s.ctx.brain.asked == ["A long question?"]
        assert s.ctx.speech.heard == [length + END_SILENCE]
        await s.close()
    asyncio.run(run())


def test_full_pause_is_needed_when_interrupting_is_turned_off(make):
    s = make(FakeSpeech("Remind me to call Mom."))
    config.update_settings({"barge_in": False})

    async def run():
        await talk(s)
        await feed(s, TALK, 5)
        await feed(s, QUIET, END_SILENCE - 1)
        assert s.state == "listening"
        await feed(s, QUIET, 1)
        assert s.ctx.brain.asked == ["Remind me to call Mom."]
        await s.close()
    asyncio.run(run())


def test_models_are_warmed_up_as_soon_as_the_user_presses_talk(make):
    s = make(FakeSpeech())

    async def run():
        await talk(s)
        assert s.state == "listening" and s.ctx.speech.woken == ["/stt"]   # while the user talks
        await s.close()
    asyncio.run(run())


def test_interrupting_an_answer_starts_a_new_question(make):
    s = make(FakeSpeech("Tell me a story.", "Stop that please."))

    async def run():
        await talk(s)
        await feed(s, TALK, 5)
        await feed(s, QUIET, QUICK_END)
        await asyncio.sleep(0.02)
        assert s.state == "speaking"
        await feed(s, TALK, 6)
        await feed(s, QUIET, QUICK_END)
        assert s.ctx.speech.heard[1] <= 5 + 6 + 2  # only the interruption (and its short lead-in)
        await s.close()
        said = [m["text"] for m in s.ctx.db.recent_messages() if m["role"] == "assistant"]
        assert said[0] == "Here is the answer." and not any("…" in x for x in said)   # not saved twice
    asyncio.run(run())


def test_failed_early_transcription_is_tried_again(make):
    s = make(FakeSpeech(RuntimeError("connection lost"), "What time is it?"))

    async def run():
        await talk(s)
        await feed(s, TALK, 5)
        await feed(s, QUIET, END_SILENCE)
        assert s.ctx.brain.asked == ["What time is it?"]
        await s.close()
    asyncio.run(run())


def test_a_question_is_heard_again_if_the_first_try_fails(make):
    """It was lost, and the user had to say it again. Too long to be heard early, or ended with the button."""
    s = make(FakeSpeech(RuntimeError("connection lost"), "What time is it?"))

    async def run():
        await talk(s)
        await feed(s, TALK, 5)
        await s.on_message({"type": "talk", "on": False})
        await s._task
        assert s.ctx.brain.asked == ["What time is it?"]
        await s.close()
    asyncio.run(run())


def test_speech_is_sent_in_small_pieces(make):
    s = make(FakeSpeech())
    asyncio.run(s.send_audio(s.ctx.speech.pcm + b"\x02\x00"))
    assert max(map(len, s.ws.audio)) == AUDIO_CHUNK and all(len(a) % 2 == 0 for a in s.ws.audio)
    assert b"".join(s.ws.audio) == s.ctx.speech.pcm + b"\x02\x00"


def test_nothing_is_heard_until_talk_is_pressed(make):
    s = make(FakeSpeech())

    async def run():
        await feed(s, TALK, 20)
        assert s.state == "idle" and s.ctx.speech.heard == [] and s.ws.messages == []
        await s.close()
    asyncio.run(run())


def test_words_said_right_before_the_button_message_arrives_are_kept(make):
    s = make(FakeSpeech("What time is it?"))

    async def run():
        await feed(s, TALK, 3)  # the microphone was faster
        await talk(s)
        await feed(s, TALK, 3)
        await talk(s, on=False)
        await feed(s, QUIET, 1)
        assert s.ctx.speech.heard == [6]
        await s.close()
    asyncio.run(run())


def test_after_the_answer_a_follow_up_needs_no_button_and_then_the_microphone_goes_off(make, monkeypatch):
    s = make(FakeSpeech("What time is it?", "And in London?"))
    s.ctx.speech.pcm = b"\x01\x00" * 240  # a very short answer
    monkeypatch.setattr(session_module, "FOLLOW_UP_S", 0.3)

    async def ask():
        await feed(s, TALK, 5)
        await feed(s, QUIET, QUICK_END)
        for _ in range(50):
            await s.on_message({"type": "playback_done"})
            await feed(s, QUIET, 1)
            if s.state == "idle":
                return
        raise AssertionError("the answer never ended")

    async def run():
        await talk(s)
        await ask()
        assert s.ws.got("mic_off") == []
        await ask()  # without the button
        assert s.ctx.brain.asked == ["What time is it?", "And in London?"]
        await asyncio.sleep(0.35)
        await feed(s, TALK, 10)  # too late: this is not for her any more
        assert len(s.ws.got("mic_off")) == 1 and s.state == "idle" and len(s.ctx.speech.heard) == 2
        await s.close()
    asyncio.run(run())


def test_microphone_goes_off_when_nothing_is_said(make, monkeypatch):
    monkeypatch.setattr(session_module, "NO_SPEECH_TIMEOUT", 10)
    s = make(FakeSpeech())

    async def run():
        await talk(s)
        await feed(s, QUIET, 12)
        assert s.state == "idle" and len(s.ws.got("mic_off")) == 1 and s.ctx.speech.heard == []
        await s.close()
    asyncio.run(run())


def test_writing_instead_of_talking_ends_the_listening(make):
    """She used to go on listening while she answered: she heard herself, and her page said that she was done."""
    s = make(FakeSpeech("Not for her."), FakeBrain(answers=False))

    async def run():
        await talk(s)
        await feed(s, TALK, 3)
        await s.on_message({"type": "text", "text": "Tell me a story."})
        await feed(s, SOFT_TALK, 3)
        await feed(s, QUIET, END_SILENCE + 1)
        assert s.state == "thinking" and s.ctx.brain.asked == ["Tell me a story."] and s.ctx.speech.heard == []
        await s.close()
    asyncio.run(run())


def test_new_chat_while_she_listens_starts_afresh(make):
    s = make(FakeSpeech())

    async def run():
        async def reset():
            pass
        s.ctx.brain.reset = s.ctx.hub.broadcast_claude = reset
        await talk(s)
        await feed(s, TALK, 3)
        await s.on_message({"type": "reset"})
        await feed(s, QUIET, 1)
        assert s.state == "idle" and len(s.ws.got("cleared")) == len(s.ws.got("mic_off")) == 1
        await s.close()
    asyncio.run(run())


def test_microphone_goes_off_after_stop(make):
    s = make(FakeSpeech("Tell me a story."), FakeBrain(answers=False))

    async def run():
        await talk(s)
        await feed(s, TALK, 5)
        await feed(s, QUIET, QUICK_END)
        await s.on_message({"type": "cancel"})
        await feed(s, QUIET, 1)
        assert s.state == "idle" and len(s.ws.got("mic_off")) == 1
        await s.close()
    asyncio.run(run())


def test_without_speech_kaira_answers_in_writing(make):
    s = make(FakeSpeech())
    s.ctx.speech.ok = False

    async def run():
        await s.on_message({"type": "text", "text": "Hello"})
        await s._task
        assert s.ws.got("transcript")[-1]["text"] == "Here is the answer." and s.state == "idle"
        assert s.ws.audio == [] and s.ws.got("error") == []
        await talk(s)
        assert s.state == "idle" and s.ws.got("mic_off") and "type" in s.ws.got("error")[0]["message"]
        assert s.ws.audio == [] and len(s.ws.got("error")) == 1
        await s.close()
    asyncio.run(run())


def test_speech_that_goes_away_during_an_answer_is_mentioned_once(make):
    class Brain(FakeBrain):
        async def ask(self, text, **seen):
            yield {"type": "text", "text": "This is the first sentence. This is the second one. This is the third one."}
            yield {"type": "done", "duration_ms": 5}
    s = make(FakeSpeech(), Brain())

    async def gone(*_):
        s.ctx.speech.ok = False
        raise ConnectionError("gone")
    s.ctx.speech.tts = gone

    async def run():
        await s.on_message({"type": "text", "text": "Hello"})
        await s._task
        assert len(s.ws.got("error")) == 1 and s.ws.got("transcript")[-1]["text"].endswith("third one.")
        await s.close()
    asyncio.run(run())


def test_page_says_whether_it_is_in_view(make):
    s = make(FakeSpeech())
    assert s.visible
    asyncio.run(s.on_message({"type": "visible", "value": False}))
    assert not s.visible


def test_the_mood_is_only_sent_when_it_changes(make):
    s = make(FakeSpeech())

    async def run():
        for _ in range(3):
            await s.show_mood()
        for _ in range(3):
            await s.on_message({"type": "touch"})
        assert [m["value"] for m in s.ws.got("mood")] == ["awake", "petted"]
        await s.on_message({"type": "a word from a newer client"})   # and it does no harm
    asyncio.run(run())


def test_the_real_voice_detector_tells_noise_from_silence():
    from listening import VoiceActivity
    vad = VoiceActivity()
    silence = [vad.prob(np.zeros(FRAME, np.int16)) for _ in range(5)]
    assert all(0 <= p < 0.2 for p in silence)


@pytest.mark.parametrize("seconds", [25, 45])
def test_a_long_wish_with_a_pause_in_it_is_kept_whole(make, seconds):
    """More than 20 seconds used to be thrown away if the user went on after a pause, and everything was cut after 30."""
    s = make(FakeSpeech("Let me choose the pause.", "Let me choose the pause. One, two or three hours."), FakeBrain(answers=False))

    async def run():
        long = int(seconds / 0.08)
        await talk(s)
        await feed(s, TALK, long)
        assert s.state == "listening"
        await feed(s, QUIET, END_SILENCE)
        assert s.state == "thinking"
        await feed(s, TALK, 6)
        await feed(s, QUIET, END_SILENCE)
        assert s.ctx.brain.asked[-1] == "Let me choose the pause. One, two or three hours."
        assert s.ctx.speech.heard[-1] >= long + END_SILENCE + 6   # frames: the first part is in it
        await s.close()
    asyncio.run(run())


def test_what_is_too_long_is_not_dropped_silently(make, monkeypatch):
    monkeypatch.setattr(session_module, "RESUME_MAX", 16000)
    s = make(FakeSpeech("One.", "Two."), FakeBrain(answers=False))

    async def run():
        await talk(s)
        await feed(s, TALK, 20)
        await feed(s, QUIET, END_SILENCE)
        await feed(s, TALK, 6)
        assert session_module.TOO_LONG in str(s.ws.got("error"))
        await s.close()
    asyncio.run(run())
