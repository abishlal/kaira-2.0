"""A pretend second server on this PC. It sleeps until somebody calls it with the right packet, needs a moment to start, and has a pretend Jellyfin.
The real programs (gate.py and second.py) talk to it, so the tests and the try-out see what these really do.

It's one object with threads of its own, for a test or for another pretend server.
"""

import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
CARD = "02:00:00:00:00:01"
KEY = "a pretend key for a pretend Jellyfin"


class Machine:
    def __init__(self, folder: Path, starts_s: float = 0.2, jellyfin_s: float = 0.2, speed: float = 0.02, **more):
        """`speed`: how much faster than usual the gate waits."""
        self.folder, self.starts_s, self.jellyfin_s = folder, starts_s, jellyfin_s
        self.on, self.dead, self.calls, self.times_off, self.playing, self.refreshed = False, False, 0, 0, [], 0
        self.scanned, self.sees = [], True   # the movies that Jellyfin shows, and whether it looks when it's told to
        self._door = self._web = self._backup = None
        self._lock = threading.RLock()
        for name in ("movies", "box"):
            (folder / name).mkdir(parents=True, exist_ok=True)
        (folder / "jellyfin-key").write_text(KEY)
        self._wake = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._wake.bind(("127.0.0.1", 0))
        self.port, self.web = _free(), _free()
        self.off_word = folder / "off"
        self.settings = {"jellyfin": f"http://127.0.0.1:{self.web}", "jellyfin_key": str(folder / "jellyfin-key"), "movies": str(folder / "movies"),
                         "backups_on_the_same_disk": True, "keep_free_gb": 0, "off": ["touch", str(self.off_word)],
                         "never_interrupt": [f"pretend-sftp-{self.port}"], "box": str(folder / "box"), "jellyfin_looks_s": 2, "speed": speed,
                         "loader": [sys.executable, str(HERE / "movie.py"), str(folder / "box" / "{key}")],
                         "stop_loader": [sys.executable, str(HERE / "pretend/machine.py"), str(folder / "box" / "{key}")],
                         "ffprobe": [sys.executable, str(HERE / "pretend/video.py"), "ffprobe"], "ffmpeg": [sys.executable, str(HERE / "pretend/video.py"), "ffmpeg"], **more}
        self.gate = {"address": "127.0.0.1", "port": self.port, "card": CARD, "everyone": "127.0.0.1", "wake_port": self._wake.getsockname()[1],
                     "speed": speed, "talk": ["env", f"SECOND_SETTINGS={folder / 'second.json'}", sys.executable, str(HERE / "second.py")]}
        self.save()
        for work in (self._listen, self._look):
            threading.Thread(target=work, daemon=True).start()

    def save(self) -> None:
        (self.folder / "second.json").write_text(json.dumps(self.settings))
        (self.folder / "gate.json").write_text(json.dumps(self.gate))

    # ---------- on and off ----------
    def _listen(self) -> None:
        good = b"\xff" * 6 + bytes.fromhex(CARD.replace(":", "")) * 16
        while True:
            packet = self._wake.recv(1000)
            if packet == good:
                self.calls += 1
                if not self.on and not self.dead:
                    threading.Thread(target=self.start, daemon=True).start()

    def start(self) -> None:
        with self._lock:
            if self.on:
                return
            time.sleep(self.starts_s)
            self.on = True
            self.off_word.unlink(missing_ok=True)
            self._door = socket.create_server(("127.0.0.1", self.port))
            time.sleep(self.jellyfin_s)
            self._web = ThreadingHTTPServer(("127.0.0.1", self.web), self._pages())
            threading.Thread(target=self._web.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def stop(self) -> None:
        with self._lock:
            if not self.on:
                return
            self.on, self.playing = False, []
            end_loaders(str(self.folder / "box"))   # the power is gone
            self.times_off += 1
            self._door.close()
            if self._web:
                self._web.shutdown()
                self._web.server_close()
                self._web = None

    def _look(self) -> None:
        while True:
            time.sleep(0.05)
            if self.on and self.off_word.exists():
                self.stop()

    def backup(self, runs: bool) -> None:
        """Something that reads the backups, seen from there."""
        if self._backup:
            self._backup.kill()
            self._backup.wait()
        self._backup = subprocess.Popen(["bash", "-c", f"exec -a pretend-sftp-{self.port} sleep 3600"]) if runs else None
        while runs and f"pretend-sftp-{self.port}".encode() not in Path(f"/proc/{self._backup.pid}/cmdline").read_bytes().split(b"\0")[0]:
            time.sleep(0.01)

    # ---------- Jellyfin ----------
    def _pages(machine):   # noqa: N805
        class Pages(BaseHTTPRequestHandler):
            def _say(self, what, code: int = 200) -> None:
                body = json.dumps(what).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                if self.path == "/System/Info/Public":
                    return self._say({"Version": "pretend", "ServerName": "pretend"})
                if KEY not in self.headers.get("Authorization", ""):
                    return self._say({}, 401)
                if self.path == "/Sessions":
                    return self._say([{"DeviceName": "a phone"}, *({"DeviceName": where, "NowPlayingItem": {"Name": what}} for what, where in machine.playing)])
                if self.path.startswith("/Items?") and "IncludeItemTypes=Movie" in self.path:
                    return self._say({"Items": [{"Name": f.parent.name, "Path": f"/media/movies/{f.parent.name}/{f.name}"} for f in machine.scanned]})
                self._say({}, 404)

            def do_POST(self) -> None:
                right = KEY in self.headers.get("Authorization", "") and self.path == "/Library/Refresh"
                machine.refreshed += right
                if right and machine.sees:
                    machine.scanned = [f for f in (machine.folder / "movies").glob("*/*") if f.suffix in (".mkv", ".mp4", ".avi")]
                self._say({}, 200 if right else 401)

            def log_message(self, *_) -> None:
                pass
        return Pages


def end_loaders(folder: str) -> None:
    for p in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            words = p.read_bytes().split(b"\0")
            if any(w.endswith(b"movie.py") for w in words) and any(w.startswith(folder.encode()) for w in words):
                os.kill(int(p.parent.name), signal.SIGKILL)
        except (OSError, ProcessLookupError):
            continue


def _free() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


if __name__ == "__main__":   # what systemctl stop does on the real one
    end_loaders(sys.argv[1])
