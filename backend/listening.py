"""Wake word (openWakeWord) and voice activity detection (Silero, bundled with openWakeWord)."""

import numpy as np
from openwakeword.model import Model
from openwakeword.vad import VAD

FRAME = 1280  # 80 ms at 16 kHz, openWakeWord's native frame size


class WakeWord:
    def __init__(self, name: str):
        self.name = name
        self._model = Model(wakeword_models=[name], inference_framework="onnx")

    def score(self, frame: np.ndarray) -> float:
        preds = self._model.predict(frame)
        return float(max(preds.values())) if preds else 0.0

    def reset(self) -> None:
        self._model.reset()


class VoiceActivity:
    def __init__(self):
        self._vad = VAD()

    def prob(self, frame: np.ndarray) -> float:
        return float(self._vad.predict(frame, frame_size=640))

    def reset(self) -> None:
        self._vad.reset_states()
