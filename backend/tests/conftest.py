"""Test setup: isolated temp folders, no real Claude, no models service."""

import os
import sys
import tempfile
from pathlib import Path

_tmp = Path(tempfile.mkdtemp(prefix="kaira-test-"))
os.environ.update({
    "KAIRA_DATA": str(_tmp / "data"),
    "KAIRA_WORKSPACE": str(_tmp / "workspace"),
    "KAIRA_STATIC": str(_tmp / "no-static"),
    "MODELS_URL": "http://127.0.0.1:9",      # nothing listens here: speech calls fail fast
    "CLAUDE_CONFIG_DIR": str(_tmp / "claude"),
    "KAIRA_PUBLIC_PORT": "8765",
})
for var in ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY"):
    os.environ.pop(var, None)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

import config  # noqa: E402
from db import DB  # noqa: E402


@pytest.fixture
def db(tmp_path):
    d = DB(tmp_path / "kaira.db")
    config.init(d)
    return d


class Recorder:
    """Async callback that remembers what it was called with."""

    def __init__(self):
        self.calls = []

    async def __call__(self, *args):
        self.calls.append(args)


@pytest.fixture
def recorder():
    return Recorder()
