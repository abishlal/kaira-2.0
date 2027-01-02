"""How sound becomes text, with a pretend model, so this is quick. See Tests in the README."""

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest import mock

import numpy as np

TOKENS = ["<unk>", "▁K", "▁C", "ai", "a", "ra", "ira", "▁Ben", "▁them", "▁tell", "▁", ".", "<blk>"]
BLANK = len(TOKENS) - 1
WAITS = [0, 1, 2, 3, 4]   # the last outputs of the decoder: how many steps to go on


class Decoder:
    """Gives out one prepared answer per call: ({token: score}, steps to go on)."""

    def __init__(self):
        self.answers, self.calls = [], []

    def get_inputs(self):
        return [SimpleNamespace(name=n, shape=[2, "batch", 4]) for n in ("input_states_1", "input_states_2")]

    def run(self, outputs, inputs):
        self.calls.append(SimpleNamespace(last=int(inputs["targets"][0, 0]), state=float(inputs["input_states_1"].max())))
        scores, wait = self.answers.pop(0) if self.answers else ({"<blk>": 9}, 1)
        out = np.full(len(TOKENS) + len(WAITS), -20, np.float32)
        for token, score in scores.items():
            out[TOKENS.index(token)] = score
        out[len(TOKENS) + wait] = 1
        state = np.full((2, 1, 4), len(self.calls), np.float32)
        return out[None, None, None], state, state


class Encoder:
    def run(self, outputs, inputs):
        steps = inputs["audio_signal"].shape[2] // 8
        return np.zeros((1, 16, steps + 1), np.float32), np.array([steps])


class Features:
    def __init__(self):
        self.lengths = []

    def run(self, outputs, inputs):
        n = int(inputs["waveforms_lens"][0])
        self.lengths.append(n)
        return np.zeros((1, 128, n // 160), np.float32), np.array([n // 160])


class SessionOptions:
    def add_session_config_entry(self, key, value):
        pass


class Piper:
    config = SimpleNamespace(length_scale=1.0)

    @classmethod
    def load(cls, path):
        return cls()

    def synthesize(self, text, options):
        return []


def pretend(name, **contents):
    module = ModuleType(name)
    module.__dict__.update(contents)
    return module


folder = tempfile.TemporaryDirectory()
(Path(folder.name) / "parakeet").mkdir()
(Path(folder.name) / "parakeet" / "vocab.txt").write_text("".join(f"{t} {i}\n" for i, t in enumerate(TOKENS)), "utf-8")
PARTS = {"nemo128.onnx": Features(), "encoder-model.int8.onnx": Encoder(), "decoder_joint-model.int8.onnx": Decoder()}
with mock.patch.dict("os.environ", MODEL_DIR=folder.name), mock.patch.dict(sys.modules, {
    "onnxruntime": pretend("onnxruntime", SessionOptions=SessionOptions,
                           InferenceSession=lambda path, options, providers: PARTS[Path(path).name]),
    "piper": pretend("piper", PiperVoice=Piper, SynthesisConfig=lambda **options: None),
}):
    import hearing
    import server
folder.cleanup()


def seconds(n):
    return np.zeros(int(16000 * n), dtype=np.float32)


class Case(unittest.TestCase):
    def setUp(self):
        self.features, _, self.decoder = PARTS.values()
        self.features.lengths, self.decoder.answers, self.decoder.calls = [], [], []

    def text(self, *answers, names="", audio=None):
        self.decoder.answers = list(answers)
        return server.hearing.text(seconds(1) if audio is None else audio, names)


class Writing(Case):
    def test_pieces_of_words_become_words(self):
        text = self.text(({"▁tell": 5}, 1), ({"<blk>": 5}, 2), ({"▁K": 5}, 0), ({"ai": 5}, 1), ({"ra": 5}, 1), ({".": 5}, 1))
        self.assertEqual(text, "tell Kaira.")

    def test_only_a_written_piece_changes_what_the_model_remembers(self):
        self.text(({"▁tell": 5}, 1), ({"<blk>": 5}, 1), ({"▁Ben": 5}, 1))
        self.assertEqual([(c.last, c.state) for c in self.decoder.calls[:4]],
                         [(BLANK, 0), (TOKENS.index("▁tell"), 1), (TOKENS.index("▁tell"), 1), (TOKENS.index("▁Ben"), 3)])

    def test_it_always_comes_to_an_end(self):
        self.assertEqual(self.text(*[({"a": 5}, 0)] * 5000), "a" * 12 * hearing.MAX_TOKENS_PER_STEP)   # 1 s is 12 steps
        self.assertEqual(self.text(*[({"<blk>": 5}, 0)] * 5000), "")

    def test_no_sound_is_no_text(self):
        self.assertEqual(self.text(audio=seconds(0.1)), "")


class Names(Case):
    KARA = [({"▁C": 5, "▁K": 4}, 1), ({"a": 5}, 1), ({"ra": 5, "ira": 3}, 1)]

    def test_a_name_wins_against_a_word_that_sounds_alike(self):
        self.assertEqual(self.text(*self.KARA), "Cara")
        self.assertEqual(self.text(*self.KARA, names="Kaira, Telegram."), "Kaira")
        self.assertEqual(self.text(({"▁them": 5, "▁Ben": 4}, 1), names="Ben Robot."), "Ben")

    def test_a_clearly_different_word_stays(self):
        self.assertEqual(self.text(({"▁them": 15, "▁Ben": 4}, 1), names="Ben Robot."), "them")

    def test_silence_never_becomes_a_name(self):
        self.assertEqual(self.text(({"<blk>": 5, "▁Ben": 4.9}, 1), names="Ben Robot."), "")

    def test_the_middle_of_another_word_is_no_place_for_a_name(self):
        word = [({"▁tell": 5}, 1), ({"a": 5, "ai": 4}, 1)]
        self.assertEqual(self.text(*word, names="Kaira."), "tella")

    def test_other_names_replace_the_earlier_ones(self):
        self.text(names="Ben.")
        self.assertEqual(self.text(*self.KARA, names="Kaira."), "Kaira")
        self.assertEqual(self.text(*self.KARA), "Cara")


class LongRecordings(Case):
    def test_they_are_cut_where_it_is_quiet(self):
        audio = np.random.default_rng(1).normal(0, 0.1, 50 * hearing.RATE).astype(np.float32)
        quiet = int(hearing.MAX_PIECE * 0.8)
        audio[quiet:quiet + hearing.RATE] = 0
        pieces = hearing._pieces(audio)
        self.assertTrue(quiet < len(pieces[0]) < quiet + hearing.RATE)
        self.assertTrue(all(len(p) <= hearing.MAX_PIECE for p in pieces))
        np.testing.assert_array_equal(np.concatenate(pieces), audio)

    def test_each_part_is_heard(self):
        self.text(audio=seconds(50))
        self.assertGreater(len(self.features.lengths), 1)
        self.assertEqual(sum(self.features.lengths), 50 * hearing.RATE)


class Service(Case):
    LOUD = np.full(16000, 9000, np.int16).tobytes()

    def test_a_question_comes_back_as_text_with_the_names_in_mind(self):
        self.decoder.answers = [({"▁tell": 5}, 1), *Names.KARA]
        self.assertEqual(server._transcribe(self.LOUD, "Kaira, Telegram.")["text"], "tell Kaira")

    def test_a_cough_is_nothing(self):
        with mock.patch.object(server.hearing, "text", lambda audio, names: "Mm."):
            self.assertEqual(server._transcribe(self.LOUD)["text"], "")
        with mock.patch.object(server.hearing, "text", lambda audio, names: "Yeah."):
            self.assertEqual(server._transcribe(self.LOUD)["text"], "Yeah.")   # that's an answer

    def test_question_does_not_wait_for_the_voice_to_warm_up(self):
        locked = {}
        with mock.patch.object(server, "_warm_up_stt", lambda: locked.update(stt=server.stt_lock.locked())), \
             mock.patch.object(server, "_warm_up_tts", lambda: locked.update(tts=server.stt_lock.locked())):
            asyncio.run(server.warm())
        self.assertEqual(locked, {"stt": True, "tts": False})


if __name__ == "__main__":
    unittest.main()
