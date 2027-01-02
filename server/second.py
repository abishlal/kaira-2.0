#!/usr/bin/env python3
"""Friday's hands on the user's second server, the one that is only on when somebody needs it. They tell how it is, load a movie, and switch it off.

This runs there for one request at a time: one line of JSON comes in, one goes back. The program on the main server (gate.py) starts it
over SSH, with a key that can start only this. Its user has no rights to the backups. If that server keeps them, it isn't switched off while
something reads or writes them, and that isn't decided on the main server but here.

A movie is loaded by another program, movie.py, as another user in a closed box. This one only starts it, looks how far it is, and puts what
passed its checks to the other movies. So it never opens a file that came from the internet.

Its settings are in a file that only an administrator can change, see `pretend/second.json`. It needs Python 3.10 and no other packages.
"""

import errno
import fcntl
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

SETTINGS = Path(os.environ.get("SECOND_SETTINGS", "/etc/friday/second.json"))
ANSWER_S = 5             # for Jellyfin
KEY = re.compile(r"[\w-]{1,60}", re.ASCII)   # it becomes part of a name in systemd
STARTS = 5              # of the loader, without getting any further
KEPT_D = 7              # a movie that was begun, and that nobody asked for again
BUSY = "The backup, or a test of it, is running on the second server right now."
NO_DISK = "The disk with your movies doesn't answer on the second server. Maybe its cable is out."
GIVEN_UP = {errno.EIO, errno.EROFS, errno.ENODEV, errno.ENXIO, errno.ENOTCONN, errno.ESHUTDOWN}   # what Linux says then


class Refused(Exception):
    """Nothing was done. The text says why."""


def backup_runs(settings: dict) -> bool:
    """Does something read or write the backups? They come over the network, so these are the programs that serve them."""
    names = set(settings.get("never_interrupt", ["restic", "sftp-server", "rsync", "rclone"]))
    for p in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            words = p.read_bytes().split(b"\0")
        except OSError:
            continue   # it just ended
        if names & {Path(w.decode(errors="replace").strip("-: ")).name for w in words[:2]}:
            return True
    return False


class Second:
    def __init__(self, settings: dict):
        self.settings = settings
        self.movies, self.box = Path(settings["movies"]), Path(settings["box"])
        self.keep_free = int(settings.get("keep_free_gb", 100) * 1e9)

    # ---------- how it is ----------
    def status(self) -> dict:
        disk = self.disk()
        free, size = self.space() if disk else (0, 0)
        return {"since": self.since(), "jellyfin": self.ready(), "watching": self.watching(), "backup": backup_runs(self.settings),
                "disk": disk, "free": free, "size": size, "keep_free": self.keep_free, "backups_here": bool(self.settings.get("backups_on_the_same_disk")),
                "loading": [{"name": j["name"], "loaded": s["loaded"], "size": j["size"], "text": s["text"]} for j, s in self.under_way()]}

    def disk(self) -> bool:
        """Is the disk with the movies there? One at a USB cable can be missing, and then its empty folder still is there, on the disk of the system.
        If it gives up while it's used, nothing can be written any more."""
        try:
            return os.path.ismount(self.settings.get("disk", "/")) and not os.statvfs(self.movies).f_flag & os.ST_RDONLY and self.box.is_dir()
        except OSError:
            return False

    def space(self) -> tuple[int, int]:
        disk = os.statvfs(self.movies)
        return disk.f_bavail * disk.f_frsize, disk.f_blocks * disk.f_frsize

    @staticmethod
    def since() -> float:
        return time.time() - float(Path("/proc/uptime").read_text().split()[0])

    def _jellyfin(self, path: str, key: str = "", tell: bool = False):
        """`tell`: it should do something, and has nothing to answer."""
        ask = urllib.request.Request(self.settings["jellyfin"].rstrip("/") + path, headers={"Authorization": f'MediaBrowser Token="{key}"'} if key else {},
                                     data=b"" if tell else None)
        with urllib.request.urlopen(ask, timeout=ANSWER_S) as r:
            return None if tell else json.load(r)

    def _key(self) -> str:
        return Path(self.settings["jellyfin_key"]).read_text().strip()

    def ready(self) -> bool:
        try:
            return bool(self._jellyfin("/System/Info/Public").get("Version"))
        except (OSError, ValueError, AttributeError, KeyError):
            return False

    def watching(self) -> list[str] | None:
        """What is playing, and where. None if that can't be told."""
        try:
            playing = [s for s in self._jellyfin("/Sessions", self._key()) if s.get("NowPlayingItem")]
        except (OSError, ValueError, AttributeError, KeyError):
            return None
        return [f"{s['NowPlayingItem'].get('Name') or 'something'} on {s.get('DeviceName') or 'a device'}"[:120] for s in playing]

    # ---------- off ----------
    def off(self, seen: list[str] | None) -> dict:
        """`seen`: what the user knows that is playing or being loaded. Something can have begun since then."""
        if backup_runs(self.settings):
            raise Refused(BUSY)
        if new := set(self.watching() or []) - set(seen or []):
            raise Refused(f"Somebody is watching now: {' and '.join(sorted(new))}.")
        if new := {j["name"] for j, _ in self.under_way()} - set(seen or []):
            raise Refused(f"A movie is being loaded now: {' and '.join(sorted(new))}.")
        return {"ok": True}

    def go_off(self) -> None:
        subprocess.run(self.settings.get("off", ["sudo", "-n", "/usr/bin/systemctl", "poweroff"]), stdin=subprocess.DEVNULL, timeout=60)

    # ---------- a movie ----------
    # What the user said yes to stands in <key>.json, and only this program can write that. The closed box gets a folder of its own, <key>/. Whatever
    # stands in there could come from a file that broke out of ffmpeg, so nothing in it decides where something goes or what it's called.
    def _record(self, key) -> Path:
        if not isinstance(key, str) or not KEY.fullmatch(key):
            raise Refused("I don't know this movie.")
        return self.box / f"{key}.json"

    def _job(self, key) -> dict | None:
        try:
            return json.loads(self._record(key).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None

    def _save(self, job: dict) -> None:
        new = self.box / f".{job['key']}.new"
        new.write_text(json.dumps(job), encoding="utf-8")
        new.replace(self._record(job["key"]))

    def _state(self, key: str) -> dict:
        try:
            said = json.loads(_from_the_box(self.box / key / "state.json"))
            state = said["state"] if said["state"] in ("busy", "checked", "short", "failed") else "busy"
            return {"state": state, "text": str(said.get("text") or "")[:300], "out": said.get("out") if said.get("out") in ("out.mp4", "out.mkv", "out.avi") else None,
                    **{k: max(0, int(said.get(k) or 0)) for k in ("loaded", "seconds", "height", "width", "lost")}}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return {"state": "busy", "text": "", "out": None, "loaded": 0, "seconds": 0, "height": 0, "width": 0, "lost": 0}

    def _runs(self, key: str) -> bool:
        try:
            lock = os.open(self.box / key / "lock", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            return False
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return False
        except OSError:
            return True
        finally:
            os.close(lock)

    def under_way(self) -> list[tuple[dict, dict]]:
        """What is really being loaded at this moment."""
        if not self.disk():
            return []
        jobs = [j for f in self.box.glob("*.json") if (j := self._job(f.stem)) and not j.get("put")]
        return [(j, s) for j in jobs if (s := self._state(j["key"]))["state"] == "busy" and self._runs(j["key"])]

    def load(self, key: str, url: str, name: str, size: int | None) -> dict:
        """It begins, or goes on if it stopped in the middle."""
        job = self._job(key)
        if backup_runs(self.settings):
            raise Refused(BUSY)
        if not job:
            name = " ".join(re.sub(r"[^\w .,()&'!+-]|_", " ", str(name)).split()).strip(". ")[:120]
            if not name:
                raise Refused("The movie needs a name.")
            if (self.movies / name).exists():
                raise Refused(f"There's a movie called {name} already, and I don't replace it.")
            self._clear_old()
            free = self.space()[0]
            room = (free - self.keep_free) // 2   # while it's checked, it's there twice
            if room < (size or 1):
                raise Refused(f"There isn't enough space: {free / 1e9:.0f} GB are free, and {self.keep_free / 1e9:.0f} GB of it are kept free"
                              f"{' for your backups' if self.settings.get('backups_on_the_same_disk') else ''}. The movie needs {(size or 0) * 2 / 1e9:.1f} GB while I check it.")
            job = {"key": key, "name": name, "size": size, "began": time.time(), "starts": 0}
            folder = self.box / key
            folder.mkdir(exist_ok=True)
            folder.chmod(0o770)   # the user of the box is in the group of this folder
            (folder / "job.json").write_text(json.dumps({"url": url, "size": size, "most": room}), encoding="utf-8")
            self._save(job)
        if not self._runs(key):
            self._begin(job)
        return {"state": "busy"}

    def _begin(self, job: dict) -> None:
        """systemd starts it in its closed box. In a test it's just a program that goes on by itself."""
        loaded = self._state(job["key"])["loaded"]
        job |= {"starts": job["starts"] + 1 if loaded <= job.get("had", 0) else 1, "had": loaded}
        self._save(job)
        subprocess.Popen(self._command("loader", job["key"]), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

    def _command(self, what: str, key: str) -> list[str]:
        return [part.replace("{key}", key) for part in self.settings[what]]

    def loading(self, key: str) -> dict:
        """How far it is. What has passed the checks goes to the other movies now."""
        if not (job := self._job(key)):
            return {"state": "none"}
        s = self._state(key)
        if not job.get("put"):
            if s["state"] == "busy" and not self._runs(key):   # this server was off in the middle
                if job["starts"] >= STARTS:
                    return {"state": "failed", "text": "The program that loads it doesn't work on the second server.", "name": job["name"]}
                self._begin(job)
            if s["state"] != "checked" and not (s["state"] == "short" and job.get("keep")):
                return {**s, "name": job["name"], "size": job["size"]}
            if self._runs(key):   # it's good, but the loader still tidies up. That takes a moment with a big one
                return {**s, "state": "busy", "text": "checks it", "name": job["name"], "size": job["size"]}
            self._put(job, s)
        shown = self.shows(job["name"])
        if not shown and time.time() - job["put"] < self.settings.get("jellyfin_looks_s", 180):
            return {"state": "busy", "text": "Jellyfin looks for it", "loaded": 0, "name": job["name"]}
        return {"state": "done", "text": "", "shown": shown, "name": job["name"], **{k: job.get(k, 0) for k in ("seconds", "height", "width", "lost")}}

    def _put(self, job: dict, s: dict) -> None:
        """A checked movie leaves the box. It's moved and not read, so a shortcut to another file brings nothing out."""
        out = self.box / job["key"] / (s["out"] or "out.mkv")
        place = self.movies / job["name"] / f"{job['name']}{out.suffix}"
        if out.exists() or out.is_symlink():
            there = out.lstat()
            if not stat.S_ISREG(there.st_mode) or there.st_nlink != 1 or self._runs(job["key"]):
                raise Refused("Something is wrong with this file, so I didn't put it to your movies.")
            place.parent.mkdir(exist_ok=True)
            place.parent.chmod(0o775)   # the folder's group is that of the user, so they can delete it themselves
            out.rename(place)
        elif not place.exists():
            raise Refused("The movie is gone from its place.")
        job |= {"put": time.time(), **{k: s[k] for k in ("seconds", "height", "width", "lost")}}
        self._save(job)
        shutil.rmtree(self.box / job["key"])   # with the link
        try:
            self._jellyfin("/Library/Refresh", self._key(), tell=True)
        except (OSError, ValueError, KeyError):
            pass   # it also looks by itself from time to time

    def shows(self, name: str) -> bool:
        """Does Jellyfin have a movie in this folder?"""
        try:
            found = self._jellyfin("/Items?Recursive=true&IncludeItemTypes=Movie&Fields=Path&Limit=50&SortBy=DateCreated&SortOrder=Descending", self._key())["Items"]
            return any(f"/{name}/" in str(i.get("Path")) for i in found)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return False

    def keep(self, key: str) -> dict:
        """The user wants it, although it's short."""
        if not (job := self._job(key)):
            raise Refused("This movie isn't here any more.")
        self._save(job | {"keep": True})
        return self.loading(key)

    def drop(self, key: str) -> dict:
        """Stops it, and deletes what is there of it. What is in Jellyfin already stays."""
        if self._job(key):
            if self._runs(key):
                subprocess.run(self._command("stop_loader", key), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
                for _ in range(50):
                    if not self._runs(key):
                        break
                    time.sleep(0.1)
            self._forget(key)
        return {"ok": True}

    def _forget(self, key: str) -> None:
        shutil.rmtree(self.box / key, ignore_errors=True)
        self._record(key).unlink(missing_ok=True)

    def _clear_old(self) -> None:
        for f in self.box.glob("*.json"):
            if time.time() - f.stat().st_mtime > KEPT_D * 86400 and not self._runs(f.stem):
                self._forget(f.stem)


def _from_the_box(file: Path) -> str:
    """A small, usual file, and no shortcut to another one."""
    f = os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(f).st_mode):
            raise ValueError("not a file")
        return os.read(f, 20_000).decode("utf-8")
    finally:
        os.close(f)


def _no_disk(request: dict) -> dict:
    """Who asks how far a movie is asks again. It goes on from there when the disk is back."""
    return {"state": "off", "text": NO_DISK} if request.get("do") == "loading" else {"error": NO_DISK}


def main() -> None:
    go = False
    try:
        r = json.loads(sys.stdin.readline(20_000))
        second = Second(json.loads(SETTINGS.read_text(encoding="utf-8")))
        if r.get("do") == "status":
            answer = second.status()
        elif r.get("do") == "off":
            answer, go = second.off(r.get("seen")), True
        elif r.get("do") in ("load", "loading", "keep", "drop") and not second.disk():
            answer = _no_disk(r)
        elif r.get("do") == "load":
            answer = second.load(r["key"], r["url"], r["name"], r.get("size"))
        elif r.get("do") in ("loading", "keep", "drop"):   # by name, and nothing else
            answer = {"loading": second.loading, "keep": second.keep, "drop": second.drop}[r["do"]](r["key"])
        else:
            raise Refused("I don't know this request.")
    except Refused as e:
        answer = {"error": str(e)}
    except (OSError, ValueError, AttributeError, KeyError, TypeError) as e:
        print(f"{type(e).__name__}: {e}", file=sys.stderr)
        answer = _no_disk(r) if getattr(e, "errno", None) in GIVEN_UP else {"error": "Something is wrong with this request or with the settings of the second server."}
    print(json.dumps(answer), flush=True)
    if go and "error" not in answer:
        second.go_off()


if __name__ == "__main__":
    main()
