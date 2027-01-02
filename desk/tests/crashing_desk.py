"""The real desk program with the pretend server, stopped dead at the point named in CRASH_AT, like in a power cut."""

import asyncio
import os
import signal
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE), str(HERE.parent.parent / "server")]

import core  # noqa: E402
import main  # noqa: E402
import pretend  # noqa: E402
from store import Store  # noqa: E402


left = [int(os.environ.get("CRASH_NTH", "0"))]   # how often it comes by there unharmed first


def checkpoint(name: str) -> None:
    if name == os.environ.get("CRASH_AT"):
        left[0] -= 1
        if left[0] >= 0:
            return
        print(f"stopped at: {name}", flush=True)
        os.kill(os.getpid(), signal.SIGKILL)


def build(data: Path, _agents: Path) -> core.Desk:
    server = pretend.Server(data / "pretend-server.json", float(os.environ.get("PRETEND_SECONDS", "0")))
    return core.Desk(Store(data / "desk.db"), pretend.actions(server), {"status": server.status}, {"pretend": pretend.AGENT})


core.checkpoint, main.build = checkpoint, build
asyncio.run(main.main())
