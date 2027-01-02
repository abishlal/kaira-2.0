"""Speech to text with NVIDIA's Parakeet TDT 0.6B v2 (English), as converted to ONNX by istupakov, on the CPU.

Three small steps: nemo128 turns sound into features, the encoder listens to all of it at once, and the decoder then
writes the words, one piece of a word (a token) at a time. Names that the user is likely to say get a small advantage in
that last step, because "Kaira" and "Ben" are otherwise written as more common words that sound alike.
"""

import re
from pathlib import Path

import numpy as np
import onnxruntime

RATE = 16000
MAX_PIECE = 20 * RATE     # memory grows with the length, so longer recordings are heard in pieces
MAX_TOKENS_PER_STEP = 10
# How much a name is preferred, in the model's own log scale: for its first piece, and for each later one. Measured with
# spoken requests that hold names, and with ones that hold none, where a name must not show up.
NAME_START, NAME_GOES_ON = 2.0, 3.0


class Hearing:
    def __init__(self, folder: str | Path, threads: int):
        folder = Path(folder)
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads, options.inter_op_num_threads = threads, 1
        options.enable_cpu_mem_arena = False   # gives the memory back after each request
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")   # a waiting thread uses no processor

        def load(name: str) -> onnxruntime.InferenceSession:
            return onnxruntime.InferenceSession(folder / name, options, providers=["CPUExecutionProvider"])
        self._features = load("nemo128.onnx")
        self._encoder = load("encoder-model.int8.onnx")
        self._decoder = load("decoder_joint-model.int8.onnx")
        lines = (folder / "vocab.txt").read_text("utf-8").splitlines()
        self._tokens = [line.rsplit(" ", 1)[0].replace("▁", " ") for line in lines]   # a space starts a new word
        self._blank = self._tokens.index("<blk>")
        shapes = {i.name: i.shape for i in self._decoder.get_inputs()}
        self._start = [np.zeros((shapes[n][0], 1, shapes[n][2]), np.float32) for n in ("input_states_1", "input_states_2")]
        self._names: tuple[str, dict[str, np.ndarray]] = ("", {})

    def text(self, audio: np.ndarray, names: str = "") -> str:
        """What is said in `audio` (float32, 16 kHz, mono). `names`: what the user may say, separated by commas."""
        better = self._advantage(names)
        said = " ".join(self._write(self._listen(part), better) for part in _pieces(audio))
        return re.sub(r"\s+", " ", said).strip()

    def _listen(self, audio: np.ndarray) -> np.ndarray:
        features, length = self._features.run(None, {"waveforms": audio[None], "waveforms_lens": np.array([len(audio)])})
        sound, steps = self._encoder.run(["outputs", "encoded_lengths"], {"audio_signal": features, "length": length})
        return sound[0].T[:steps[0]]

    def _write(self, sound: np.ndarray, better: dict[str, np.ndarray]) -> str:
        said, last, state = "", self._blank, self._start
        at = tokens_here = 0
        while at < len(sound):
            out, *new_state = self._decoder.run(
                ["outputs", "output_states_1", "output_states_2"],
                {"encoder_outputs": sound[at][None, :, None], "targets": np.array([[last]], np.int32),
                 "target_length": np.array([1], np.int32), "input_states_1": state[0], "input_states_2": state[1]})
            scores, skip = out.squeeze()[:len(self._tokens)], int(out.squeeze()[len(self._tokens):].argmax())
            token = int(scores.argmax())
            if token != self._blank:   # only what is a word anyway can become a name, so silence never does
                word = " " + said.rpartition(" ")[2] if said else ""
                if (bonus := better.get(word)) is not None or (bonus := better.get("")) is not None:
                    token = int((scores + bonus).argmax())
                said, last, state = said + self._tokens[token], token, new_state
                tokens_here += 1
            if skip or token == self._blank or tokens_here >= MAX_TOKENS_PER_STEP:
                at, tokens_here = at + max(skip, 1), 0
        return said

    def _advantage(self, names: str) -> dict[str, np.ndarray]:
        """For each beginning of a name, such as " Ka": what to add to the score of each token that could come next. The
        key "" is for the start of a word."""
        if names != self._names[0]:
            better: dict[str, np.ndarray] = {}
            for name in re.findall(r"[^\W\d_]{3,}", names):
                name = f" {name}"
                for token, text in enumerate(self._tokens):
                    if not text.strip() or text.startswith("<"):
                        continue
                    at = name.find(text)
                    while at >= 0:
                        table = better.setdefault(name[:at], np.zeros(len(self._tokens), np.float32))
                        table[token] = NAME_GOES_ON if at else NAME_START
                        at = name.find(text, at + 1)
            for begun, table in better.items():   # a new word can start after any other one
                if begun and "" in better:
                    better[begun] = np.maximum(table, better[""])
            self._names = names, better
        return self._names[1]


def _pieces(audio: np.ndarray) -> list[np.ndarray]:
    """Cut a long recording at the quietest moment in the second half of each piece."""
    pieces = []
    while len(audio) > MAX_PIECE:
        half = audio[MAX_PIECE // 2: MAX_PIECE]
        loud = np.convolve(half ** 2, np.ones(RATE // 4), "valid")[::160]
        cut = MAX_PIECE // 2 + int(loud.argmin()) * 160 + RATE // 8
        pieces.append(audio[:cut])
        audio = audio[cut:]
    return [*pieces, audio]
