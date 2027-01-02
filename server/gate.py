#!/usr/bin/env python3
"""The way from the main server to the second one, for the desk: it wakes that server, asks how it is, has it load a movie, and has it switched off.

This runs on the main server for one request at a time: one line of JSON comes in, one goes back. It's the only one of Kaira's programs there
that may use the network, and only to the second server (systemd sees to that). It never asks the user: the desk does, and sends a request that
changes something only after their Yes. What may not be interrupted is decided on the second server, see second.py.

Its settings are in a file that only an administrator can change, see `pretend/gate.json`. It needs Python 3.10 and no other packages.
"""

import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

SETTINGS = Path(os.environ.get("GATE_SETTINGS", "/etc/kaira/second.json"))
REACH_S = 2              # for a server in the same network
ASK_S = 30
CALL_AGAIN_S = 10        # one call can get lost
WAKE_S = 5 * 60          # an old PC needs some minutes
JELLYFIN_S = 3 * 60      # from then on
OFF_S = 3 * 60
UNSURE_S = 30             # its answer can get lost while it already switches off
STEADY = 3               # looks in a row that find it off. A server that restarts is away for a moment, too


class Refused(Exception):
    """Nothing was changed. The text says why."""


class Gate:
    def __init__(self, settings: dict):
        self.settings = settings
        self.quick = float(settings.get("speed", 1))   # the tests don't want to wait for minutes

    # ---------- the way there ----------
    def on(self) -> bool:
        try:
            socket.create_connection((self.settings["address"], self.settings.get("port", 22)), REACH_S).close()
            return True
        except OSError:
            return False

    def ask(self, **request) -> dict:
        """What the program on the second server says. Empty if it doesn't answer, for example while that server starts."""
        try:
            r = subprocess.run(self.settings["talk"], input=json.dumps(request) + "\n", capture_output=True, text=True, timeout=ASK_S)
            answer = json.loads(r.stdout.splitlines()[0])
        except (subprocess.TimeoutExpired, OSError, ValueError, IndexError):
            return {}
        if "error" in answer:
            raise Refused(answer["error"])
        return answer

    def call(self) -> None:
        """The packet that wakes it: six times FF, and then sixteen times the number of its network card."""
        mac = bytes.fromhex(re.sub(r"[^0-9a-fA-F]", "", self.settings["card"]))
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            s.sendto(b"\xff" * 6 + mac * 16, (self.settings["everyone"], self.settings.get("wake_port", 9)))

    # ---------- what the user has to know ----------
    def backup(self) -> str:
        """Why nothing may be changed right now. The nightly backup wakes that server itself, and switches it off in the end."""
        b = self.settings.get("backup", {})
        if b.get("program") and _runs(b["program"]):
            return "The nightly backup is running right now, and it needs the second server. Ask me again when it's done."
        if b.get("from") and b["from"] <= time.strftime("%H:%M") < b["to"]:
            return f"The nightly backup starts soon, and it needs the second server. I change nothing there until {b['to']}."
        return ""

    def late(self) -> str:
        """Will the backup switch it off while somebody may still be watching?"""
        b, now = self.settings.get("backup", {}), time.strftime("%H:%M")
        return b.get("switches_it_off", "") if b.get("from") and (now >= b.get("near", "23:00") or now < b["from"]) else ""

    # ---------- the requests ----------
    def status(self) -> dict:
        there = self.on()
        return {"on": there, "busy": self.backup(), "late": self.late(), **(self.ask(do="status") if there else {})}

    def wake(self) -> dict:
        """It's fine to ask this twice."""
        if not self.on():
            if busy := self.backup():
                raise Refused(busy)
            if not self.wait(self.on, WAKE_S, self.call):
                return {"state": "failed", "text": "I called the second server for five minutes, but it doesn't wake up. Maybe it has no power, or its cable "
                                                   "is out."}
        if self.wait(lambda: self.ask(do="status").get("jellyfin"), JELLYFIN_S):
            if self.ask(do="status").get("disk") is False:
                return {"state": "done", "text": "The second server is on, but the disk with your movies doesn't answer there. Maybe its cable is out."}
            return {"state": "done", "text": "The second server is on, and Jellyfin is ready."}
        return {"state": "done", "text": "The second server is on, but Jellyfin doesn't answer there yet."}

    def off(self, seen: list[str] | None) -> dict:
        if busy := self.backup():
            raise Refused(busy)
        told = bool(self.on() and self.ask(do="off", seen=seen))
        gone = []   # it's off after some looks in a row

        def away() -> bool:
            gone.append(0) if not self.on() else gone.clear()
            return len(gone) >= STEADY
        if self.wait(away, OFF_S if told else UNSURE_S):
            return {"state": "done", "text": "The second server is off."}
        if not told:
            raise Refused("The second server is still on: the program there doesn't answer, so I couldn't switch it off.")
        return {"state": "failed", "text": "I told the second server to switch off, but it's still on after three minutes."}

    def movie(self, do: str, **more) -> dict:
        """Passed on as it is. `off`: that server isn't on, or it's still starting."""
        if do in ("load", "keep") and (busy := self.backup()):
            raise Refused(busy)
        return (self.ask(do=do, **more) if self.on() else {}) or {"state": "off"}

    def wait(self, for_, seconds: float, again=None) -> bool:
        end, call = time.monotonic() + seconds * self.quick, 0.0
        while time.monotonic() < end:
            if again and time.monotonic() >= call:
                again()
                call = time.monotonic() + CALL_AGAIN_S * self.quick
            if for_():
                return True
            time.sleep(2 * self.quick)
        return False


def _runs(program: str) -> bool:
    for p in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            if program.encode() in p.read_bytes().replace(b"\0", b" "):
                return True
        except OSError:
            continue   # it just ended
    return False


def main() -> None:
    try:
        r = json.loads(sys.stdin.readline(20_000))
        gate = Gate(json.loads(SETTINGS.read_text(encoding="utf-8")))
        if r.get("do") in ("status", "wake"):
            answer = getattr(gate, r["do"])()
        elif r.get("do") == "off":
            answer = gate.off(r.get("seen"))
        elif r.get("do") == "load":
            answer = gate.movie("load", **{k: r.get(k) for k in ("key", "url", "name", "size")})
        elif r.get("do") in ("loading", "keep", "drop"):
            answer = gate.movie(r["do"], key=r["key"])
        else:
            raise Refused("I don't know this request.")
    except Refused as e:
        answer = {"error": str(e)}
    except (OSError, ValueError, AttributeError, KeyError, TypeError) as e:
        print(f"{type(e).__name__}: {e}", file=sys.stderr)
        answer = {"error": "Something is wrong with this request or with the settings for the second server."}
    try:
        print(json.dumps(answer), flush=True)
    except BrokenPipeError:   # the desk went away. It asks again when it's back
        os._exit(0)


if __name__ == "__main__":
    main()
