#!/usr/bin/env python3
"""Loads one movie on the second server, and checks that it's really one. Only what passes may leave this box, see second.py.

systemd runs it as a user of its own in a closed box: it can reach the internet, but not the home network, the backups or the other movies. It gets
one folder, with `job.json`, and says in `state.json` how far it is. What it loads is never run. ffprobe and ffmpeg read it, with the one format that its
first bytes say, and what they write is a new file: the picture, the sound and the subtitles with their languages, and nothing else that was in it.

If the line breaks or the server was off, it goes on where it stopped. While the backup runs, it waits.
It needs Python 3.10 and ffmpeg.
"""

import fcntl
import http.client
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import link
from second import SETTINGS, backup_runs

CHUNK = 1 << 20
SAY_S = 2               # how often it writes down how far it is
TRIES = 8               # without getting any further
SHORTEST_S = 40 * 60    # of a movie, see "shortest_s" in the settings
PROBE_S = 180
COPY_S = 60 * 60
WHOLE = 0.95            # of the length that the file says
WAITING = "waits until the backup is done"
# What a film becomes. An old AVI stays one: it doesn't say when each picture comes, so in another kind of file they'd come at the wrong moment.
BECOMES = {"mov": ("mp4", "mov"), "avi": ("avi", "avi")}   # the ending, and ffmpeg's name for it. All others become an MKV
SUBTITLES = {"mp4": {"mov_text"}, "avi": set(), "mkv": {"subrip", "ass", "ssa", "webvtt", "text", "hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle"}}
LANGUAGE = re.compile(r"[a-z]{2,3}(-[A-Za-z]{2,4})?")
MARKS = ("default", "forced", "original", "dub", "comment", "hearing_impaired", "visual_impaired")   # what is played by itself, and what it's for


class Failed(Exception):
    """It's over, and nothing of it is kept."""


class Box:
    def __init__(self, folder: Path, settings: dict):
        self.folder, self.settings = folder, settings
        self.job = json.loads((folder / "job.json").read_text(encoding="utf-8")) if (folder / "job.json").exists() else {}
        self.part, self.quick = folder / "part", float(settings.get("speed", 1))
        self._said, self._looked = 0.0, 0.0
        link.PRETEND.update({n: tuple(a) for n, a in settings.get("pretend_sites", {}).items()})

    def say(self, state: str, text: str = "", **more) -> None:
        """Either the old or the new one is there, never half of it."""
        new = self.folder / "state.new"
        new.write_text(json.dumps({"state": state, "text": text, "loaded": self.part.stat().st_size if self.part.exists() else 0, "size": self.job.get("size"), **more}))
        new.replace(self.folder / "state.json")

    def work(self) -> None:
        try:
            self.load()
            self.say("busy", "checks it")
            found, streams = self.probe()
            out, lost = self.copy(streams)
            found |= {"seconds": self.length(out, found["seconds"]), "lost": lost}
            self.say("checked" if found["seconds"] >= self.settings.get("shortest_s", SHORTEST_S) else "short", out=out.name, **found)
            for done in (self.folder / "job.json", self.part):   # the link isn't needed any more
                done.unlink()
        except Exception as e:   # a file that confuses this program isn't kept either
            if not isinstance(e, Failed):
                print(f"{type(e).__name__}: {e}", file=sys.stderr)
            if not self.disk_works():   # then nothing is wrong with the movie. second.py says it, and this goes on when the disk is back
                sys.exit("the disk doesn't take anything any more")
            self.clear()
            self.say("failed", str(e) if isinstance(e, Failed) else "Something went wrong while I checked it, so I didn't keep it.")

    def disk_works(self) -> bool:
        """A USB disk can give up under a heavy load."""
        try:
            with open(self.folder / "try", "w") as f:
                f.write("x")
                f.flush()
                os.fsync(f.fileno())
            (self.folder / "try").unlink()
            return True
        except OSError:
            return False

    def clear(self) -> None:
        for f in self.folder.glob("*"):
            if f.name not in ("state.json", "lock"):
                f.unlink()   # the link, too

    # ---------- loading ----------
    def load(self) -> None:
        tries, tag = 0, self.folder / "tag"
        if tag.exists() and not self.job.get("size"):   # the site said it only when it was begun
            self.job["size"] = int(tag.read_text().partition("\n")[0] or 0) or None
        while True:
            had = self.part.stat().st_size if self.part.exists() else 0
            if had and had == self.job.get("size"):
                return
            self.wait_for_the_backup()
            try:
                if self.some(had, tag):
                    return
            except link.Refused as e:
                if not had or tries:   # a link can run out in the middle, but a site can also have a bad moment
                    raise Failed(f"The link doesn't work: {e}.") from None
            except (ConnectionError, OSError, http.client.HTTPException):
                if not self.disk_works():
                    raise
            further = self.part.exists() and self.part.stat().st_size > had
            tries = 0 if further else tries + 1
            if tries >= TRIES:
                raise Failed("The line to the site broke again and again.")
            time.sleep(min(60, 2 ** tries) * self.quick)

    def some(self, had: int, tag: Path) -> bool:
        """As much as comes in one go. True if that was all of it."""
        with link.open_link(self.job["url"], had, same=tag.read_text().partition("\n")[2] if had and tag.exists() else "") as a:
            if self.job.get("size") and a.size != self.job["size"]:
                raise Failed("The site has another file there now than the one you said yes to.")
            self.job["size"] = a.size   # not each site says it before the first time
            if had and not a.goes_on:
                had = 0   # the site can't go on in the middle, or it's another file now
            if a.start != had:
                raise Failed("The site sends another part of the file than the one I asked for.")
            tag.write_text(f"{a.size or ''}\n{a.tag}")
            with open(self.part, "r+b" if had else "wb") as f:
                f.seek(had)
                if not had:
                    first = b""
                    while len(first) < link.FIRST and (more := a.read(link.FIRST - len(first))):
                        first += more
                    what, video = link.what_is_it(first)
                    if not video:
                        raise Failed(f"That's {what}, so I didn't keep it.")
                    f.write(first)
                while more := a.read(CHUNK):
                    f.write(more)
                    self.look_around(f)
                here = f.tell()
            return here == a.size if a.size is not None else True

    def look_around(self, f) -> None:
        now = time.monotonic()
        if f.tell() > self.job["most"]:
            raise Failed(f"It's bigger than {self.job['most'] / 1e9:.0f} GB, and then too little space would be left for your backups.")
        if now - self._said > SAY_S * self.quick:
            self._said = now
            f.flush()
            self.say("busy", "loads it")
            disk = os.statvfs(self.folder)
            if disk.f_bavail * disk.f_frsize < self.settings.get("keep_free_gb", 100) * 1e9:
                raise Failed(f"The disk got too full while I loaded it: {self.settings.get('keep_free_gb', 100)} GB have to stay free for your backups.")
            if backup_runs(self.settings):
                raise ConnectionError   # it goes on after that

    def wait_for_the_backup(self) -> None:
        while backup_runs(self.settings):
            self.say("busy", WAITING)
            time.sleep(20 * self.quick)

    # ---------- is it really a movie ----------
    def _run(self, *command: str, limit: float, why: str = "It begins like a video, but it isn't a good one, so I didn't keep it.") -> str:
        """With a limit for time and memory, and without any way to open something else than this one file."""
        try:
            r = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=limit, cwd=self.folder)
        except subprocess.TimeoutExpired:
            raise Failed("It took too long to check it, so I didn't keep it.") from None
        if r.returncode != 0:
            print(r.stderr[-500:], file=sys.stderr)
            raise Failed(why)
        return r.stdout

    def _format(self) -> str:
        with open(self.part, "rb") as f:
            return link.VIDEO[link.what_is_it(f.read(link.FIRST))[0]]

    def _about(self, file: str, kind: str) -> dict:
        return json.loads(self._run(*self.settings.get("ffprobe", ["ffprobe"]), "-v", "error", "-protocol_whitelist", "file", "-f", kind, "-show_format", "-show_streams", "-of", "json", file,
                                    limit=PROBE_S) or "{}")

    def probe(self) -> tuple[dict, list]:
        only, found = ("-protocol_whitelist", "file", "-f", self._format()), self._about("part", self._format())
        streams = found.get("streams") or []
        picture = [s for s in streams if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic") and int(s.get("height") or 0) > 0]
        if not picture or not any(s.get("codec_type") == "audio" for s in streams):
            raise Failed(f"It has no {'picture' if not picture else 'sound'}, so it isn't a movie. I didn't keep it.")
        try:
            seconds = float(found["format"]["duration"])
        except (KeyError, ValueError):
            seconds = 0
        seconds = max(seconds, _pictures(picture[0]))   # an AVI without its end says only there how long it was
        for at in {0, int(seconds / 2)}:   # a good beginning can have anything after it
            shown = self._run(*self.settings.get("ffmpeg", ["ffmpeg"]), "-nostdin", "-v", "error", *only, "-ss", str(at), "-i", "part", "-map", "0:V:0", "-frames:v", "25", "-f", "framecrc", "-",
                              limit=PROBE_S)
            if not [line for line in shown.splitlines() if line and not line.startswith("#")]:
                raise Failed("It begins like a video, but there's no picture further in. So I didn't keep it.")
        return {"seconds": seconds, "height": max(int(s["height"]) for s in picture), "width": max(int(s.get("width") or 0) for s in picture)}, streams

    def copy(self, streams: list) -> tuple[Path, int]:
        """Only the picture, the sound and the subtitles go into a new file, and of all the words about them only the languages. Whatever else was in there
        stays behind. It also tells how many subtitles don't fit into such a file."""
        kind = self._format()
        ending = BECOMES.get(kind, ("mkv",))[0]
        out = self.folder / f"out.{ending}"
        sound, all_words = ([s for s in streams if s.get("codec_type") == what] for what in ("audio", "subtitle"))
        words = [s for s in all_words if s.get("codec_name") in SUBTITLES[ending]]
        for these in (words, []) if words else ([],):   # a strange one can still break it
            try:
                self._run(*self.settings.get("ffmpeg", ["ffmpeg"]), "-nostdin", "-v", "error", "-y", "-protocol_whitelist", "file", "-f", kind, "-i", "part", "-map", "0:V", "-map", "0:a",
                          *(w for s in these for w in ("-map", f"0:{int(s['index'])}")), "-c", "copy", "-map_metadata", "-1", *_marks("a", sound), *_marks("s", these),
                          *(("-movflags", "+faststart") if ending == "mp4" else ()), out.name, limit=COPY_S,
                          why="It looks like a movie, but I can't make a good file for Jellyfin of it. So I didn't keep it.")
                break
            except Failed:
                if not these:
                    raise
        if not out.stat().st_size > self.part.stat().st_size * 0.5:
            raise Failed("Most of that file wasn't a movie, so I didn't keep it.")
        return out, len(all_words) - len(these)

    def length(self, out: Path, says: float) -> float:
        """How long it really is. A file whose end is missing still says how long it was before."""
        try:
            is_ = float(self._about(out.name, BECOMES.get(self._format(), ("mkv", "matroska"))[1])["format"]["duration"])
        except (KeyError, ValueError):
            return says
        if is_ < says * WHOLE and self._format() not in ("mpeg", "mpegts"):   # these two don't say it, so that was only a guess
            raise Failed(f"A part of it is missing: it ends after {is_ / 60:.0f} of {says / 60:.0f} minutes. So I didn't keep it.")
        return is_


def _pictures(stream: dict) -> float:
    """How long all pictures take that the file says it has. 0 if it doesn't say that."""
    try:
        pictures, seconds = str(stream.get("avg_frame_rate")).split("/")
        return int(stream["nb_frames"]) * int(seconds) / int(pictures)
    except (KeyError, ValueError, ZeroDivisionError):
        return 0


def _marks(kind: str, streams: list) -> list[str]:
    """For each sound and each subtitle: its language, and whether it's played by itself. Others wrote the file, so only what has the right form is passed on."""
    out = []
    for n, s in enumerate(streams):
        language = str((s.get("tags") or {}).get("language") or "")
        out += ["-metadata:s:%s:%d" % (kind, n), f"language={language}"] if LANGUAGE.fullmatch(language) else []
        out += ["-disposition:%s:%d" % (kind, n), "+".join(m for m in MARKS if (s.get("disposition") or {}).get(m) == 1) or "0"]
    return out


def main(folder: Path) -> None:
    with open(folder / "lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return   # it's being loaded already
        if (box := Box(folder, json.loads(SETTINGS.read_text(encoding="utf-8")))).job:   # otherwise it's over
            box.work()


if __name__ == "__main__":
    main(Path(sys.argv[1]))
