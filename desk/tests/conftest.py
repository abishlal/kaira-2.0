import os
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE), str(HERE.parent.parent / "server")]   # there is link.py, which the image has beside the desk's files
os.environ.pop("TELEGRAM_API", None)

import core  # noqa: E402
import pretend  # noqa: E402
from store import Store  # noqa: E402

AGENTS = Path(os.environ.get("DESK_AGENTS", HERE.parent.parent / "agents"))
PRETEND = {"pretend": pretend.AGENT}


class Clock:
    def __init__(self):
        import time
        self.now = time.time()

    def __call__(self):
        return self.now


class Bench:
    """A desk with a pretend server, and shortcuts for what Kaira, an agent and the user do."""

    def __init__(self, folder: Path):
        self.folder, self.clock = folder, Clock()
        self.server = pretend.Server(folder / "server.json")
        self.start()

    def start(self):
        """Like a restart: everything in memory is gone, only the saved files stay."""
        self.desk = core.Desk(Store(self.folder / "desk.db"), pretend.actions(self.server),
                              {"status": self.server.status}, PRETEND, self.clock)
        self.desk.recover()
        self.store = self.desk.store

    def job(self, text="Restart photos", key="k1"):
        return self.desk.add_job(key, text)["id"]

    def turn(self):
        job = self.desk.next_job("pretend")
        return job and (job["id"], job["turn"])

    async def asked(self, action="restart_app", params=None, text="Restart photos", key="k1", **more):
        """A new job whose agent asked for something. Returns the job's and the question's numbers."""
        job = self.job(text, key)
        mine = self.turn()
        answer = await self.desk.ask(mine, action, params if params is not None else {"app": "photos"}, "Because.", **more)
        assert answer["state"] == "waiting"
        return job, self.open_ask()["id"]

    def open_ask(self):
        return self.store.one("SELECT * FROM asks WHERE state='waiting' ORDER BY id DESC")

    def ask(self, ask_id):
        return self.store.one("SELECT * FROM asks WHERE id=?", ask_id)

    def press(self, verb, ask, shown=None):
        return self.desk.press(verb, ask["sure"] if verb == "sure" else ask["token"], shown or ask["fingerprint"][:8])

    async def settle(self):
        while await self.desk.step():
            pass

    def restarts(self, app="photos"):
        return self.server.read()["apps"][app]["restarts"]


@pytest.fixture
def bench(tmp_path):
    return Bench(tmp_path)
