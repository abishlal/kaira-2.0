import asyncio

from speech import KEEP_WARM_S, SentenceSplitter, SpeechClient, clean_for_speech, sounds_finished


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
        speech._last_used -= KEEP_WARM_S
        await speech.warm()
        assert posts == ["/warm"] * 2
    asyncio.run(run())


def test_voice_saved_by_an_older_version_is_replaced(db):
    import config

    db.set_kv("settings", {"voice": "af_heart", "speed": 1.2})
    config.init(db)
    settings = config.get_settings()
    assert settings["voice"] == config.DEFAULTS["voice"]
    assert settings["speed"] == 1.2
