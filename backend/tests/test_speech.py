import asyncio

import httpx
import numpy as np
import pytest

from speech import COLD_AFTER_S, SentenceSplitter, SpeechClient, clean_for_speech, sounds_finished


def split(chunks):
    sp = SentenceSplitter()
    out = []
    for c in chunks:
        out += sp.feed(c)
    return out + sp.flush()


def test_splits_on_sentence_end_across_chunks():
    # The first chunk waits for ~40 characters so the opening audio isn't a one-word blip.
    assert split(["Hello there, how are", " you today? I am fine. The weather is lovely. Bye"]) == [
        "Hello there, how are you today? I am fine.", "The weather is lovely.", "Bye"]


def test_decimal_point_does_not_split():
    assert split(["It is 28.5 degrees outside right now."]) == ["It is 28.5 degrees outside right now."]


def test_short_sentences_are_merged():
    assert split(["Hi. Ok. Here is a longer sentence."]) == ["Hi. Ok. Here is a longer sentence."]


def test_long_first_phrase_splits_at_comma_for_early_audio():
    out = split(["Once upon a time in a small workshop by the sea, there lived a robot. It painted."])
    assert out[0] == "Once upon a time in a small workshop by the sea,"


def test_newline_is_a_boundary():
    assert split(["First line\nSecond line"]) == ["First line", "Second line"]


def test_clean_for_speech_strips_markdown_links_and_units():
    assert clean_for_speech("**Sure**, see [docs](http://x.y) - it's 28°C") == "Sure, see docs - it's 28 degrees"
    assert clean_for_speech("- item one\n- item two") == "item one item two"
    assert clean_for_speech("visit https://example.com now") == "visit a link now"


def test_sounds_finished():
    assert sounds_finished("What's the weather like today?")
    assert sounds_finished("Turn it off.")
    for text in ("", "Remind me to.", "I want tea and...", "remember that my name is", "Jarvis."):
        assert not sounds_finished(text), text


def test_models_are_only_warmed_up_after_sitting_idle():
    async def run():
        speech, posts = SpeechClient("http://127.0.0.1:9"), []

        async def post(path, **_):
            posts.append(path)
        speech._http.post = post
        for _ in range(2):
            speech.warm_soon()
            await asyncio.sleep(0)
        assert posts == ["/warm"]

        def later():
            speech._last_used = {path: at - COLD_AFTER_S for path, at in speech._last_used.items()}
        later()
        await speech.warm()
        assert posts == ["/warm"] * 2
        speech.wake("/stt")   # used just now
        later()
        for _ in range(2):
            speech.wake("/stt")   # the user talks
            await asyncio.sleep(0)
        assert posts[2:] == ["/stt"]
        speech.wake("/tts")   # Claude thinks
        await asyncio.sleep(0)
        assert posts[2:] == ["/stt", "/tts"]
        later()
        speech.ok = False
        await speech.warm()  # there is nothing to warm up
        speech.wake("/stt")
        await asyncio.sleep(0)
        assert len(posts) == 4
    asyncio.run(run())


def test_speech_that_is_away_is_noticed_but_a_busy_one_is_not_called_away():
    async def run():
        away = SpeechClient("http://127.0.0.1:9")  # nothing listens here
        assert away.ok is None and not await away.check() and away.ok is False
        away.ok = True
        with pytest.raises(httpx.ConnectError):
            await away.tts("Hello.", "v", 1.0)
        assert away.ok is False

        async def busy(*_, **__):
            await asyncio.sleep(5)
        away.ok, away._http.get = True, busy
        assert await away.check(limit=0.05) and away.ok is True
    asyncio.run(run())


def test_voice_saved_by_an_older_version_is_replaced(db):
    import config

    db.set_kv("settings", {"voice": "af_heart", "speed": 1.2})
    config.init(db)
    settings = config.get_settings()
    assert settings["voice"] == config.DEFAULTS["voice"]
    assert settings["speed"] == 1.2


def test_the_speech_service_hears_which_names_to_expect():
    async def run():
        asked = []

        def answer(request):
            asked.append(request.url)
            return httpx.Response(200, json={"text": "Tell Kaira.", "ms": 1})
        speech = SpeechClient("http://models")
        speech._http = httpx.AsyncClient(base_url="http://models", transport=httpx.MockTransport(answer))
        assert await speech.stt(np.zeros(10)) == ("Tell Kaira.", 1) and "hint" not in asked[0].params
        speech.names = lambda: ["Kaira", "Ben Robot"]
        await speech.stt(np.zeros(10))
        assert asked[1].params["hint"] == "Kaira, Ben Robot."
    asyncio.run(run())
