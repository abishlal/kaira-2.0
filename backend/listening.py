"""Voice activity detection with Silero's model (MIT licence): is someone talking in this piece of sound?"""

from pathlib import Path

import numpy as np
import onnxruntime

FRAME = 1280  # 80 ms at 16 kHz
_PART = 640   # the model looks at 40 ms at a time
_RATE = np.array(16000, np.int64)
_MODEL_FILE = Path(__file__).parent / "vad" / "silero_vad.onnx"
_model: onnxruntime.InferenceSession | None = None


def _load() -> onnxruntime.InferenceSession:
    """One model for all dashboards. What each of them has heard so far is kept in VoiceActivity."""
    global _model
    if _model is None:
        options = onnxruntime.SessionOptions()
        options.inter_op_num_threads = options.intra_op_num_threads = 1
        _model = onnxruntime.InferenceSession(_MODEL_FILE, options, providers=["CPUExecutionProvider"])
    return _model


class VoiceActivity:
    def __init__(self):
        self._model = _load()
        self.reset()

    def prob(self, frame: np.ndarray) -> float:
        """How likely someone is talking, from 0 to 1."""
        probs = []
        for i in range(0, len(frame), _PART):
            part = (frame[i:i + _PART] / 32767).astype(np.float32)[None]
            prob, self._h, self._c = self._model.run(None, {"input": part, "h": self._h, "c": self._c, "sr": _RATE})
            probs.append(prob[0][0])
        return float(np.mean(probs))

    def reset(self) -> None:
        self._h = np.zeros((2, 1, 64), np.float32)
        self._c = np.zeros((2, 1, 64), np.float32)
