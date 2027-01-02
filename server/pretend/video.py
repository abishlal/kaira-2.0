"""Stands in for ffprobe and ffmpeg where these aren't installed. It reads only made-up movies (see `film`), so a real file is never judged by it.
What the real ones say about real files has to be tried with the real ones."""

import json
import sys
from pathlib import Path

BEGIN = {"matroska": b"\x1aE\xdf\xa3", "mov": b"\0\0\0\x20ftypisom", "avi": b"RIFF\0\0\0\0AVI "}
MARK = b"\nPRETEND "


def film(size: int = 3_000_000, kind: str = "matroska", minutes: float = 102, height: int = 1080, picture: bool = True, sound: bool = True, good_until: float = 1, subtitles: str = "",
         movie_part: float = 1, really: float = 0, languages: tuple = ("eng", "tam")) -> bytes:
    """A made-up movie. `good_until`: after this part of it there's no picture any more. `movie_part`: so much of the file is the movie, and the rest is something else.
    `really`: so many minutes are in there, whatever it says. `languages`: of its two sounds; the second one is played by itself."""
    about = {"minutes": minutes, "height": height, "picture": picture, "sound": sound, "good_until": good_until, "subtitles": subtitles, "movie_part": movie_part, "really": really, "languages": languages}
    head = BEGIN[kind] + MARK + json.dumps(about).encode() + b"\n"
    return head + b"m" * (size - len(head))


def _read(file: str, kind: str) -> dict:
    first = Path(file).open("rb").read(65536)
    if not first.startswith(BEGIN[kind]) or MARK not in first:
        sys.exit("Invalid data found when processing input")
    return json.loads(first.split(MARK, 1)[1].split(b"\n", 1)[0])


def main(tool: str, args: list[str]) -> None:
    def after(word: str) -> str:
        return args[args.index(word) + 1]
    assert after("-protocol_whitelist") == "file", "it may only open files"
    kind = after("-f")
    if tool == "ffprobe":
        a = _read(args[-1], kind)
        cut = kind == "avi" and a["really"]   # such a file says its length only by the number of its pictures
        print(json.dumps({"format": {"duration": str((cut or a["minutes"]) * 60)}, "streams": [
            *([{"codec_type": "video", "nb_frames": str(int(a["minutes"] * 60 * 25)) if kind == "avi" else "N/A", "avg_frame_rate": "25/1", "height": a["height"], "width": a["height"] * 16 // 9}] if a["picture"] else []),
            *([{"codec_type": "audio", "tags": {"language": one, "title": "www.spam.example"}, "disposition": {"default": n}} for n, one in enumerate(a["languages"])] if a["sound"] else []),
            *([{"codec_type": "subtitle", "index": 3, "codec_name": a["subtitles"], "tags": {"language": "eng"}}] if a["subtitles"] else []),
            {"codec_type": "video", "height": 600, "disposition": {"attached_pic": 1}}]}))
        return
    a = _read(after("-i"), kind)
    if args[-1] == "-":
        print("#software: pretend")
        if float(after("-ss")) <= a["minutes"] * 60 * a["good_until"]:
            print("0, 0, 0, 1, 100, 0x0")
        return
    assert "www.spam.example" not in " ".join(args) and after("-map_metadata") == "-1"
    if "0:3" in args and a["subtitles"] == "ass":
        sys.exit("these subtitles are broken")
    size = int(Path(after("-i")).stat().st_size * a["movie_part"])
    said = [next((w.partition("=")[2] for o, w in zip(args, args[1:]) if o == f"-metadata:s:a:{n}"), "") + ("*" if after(f"-disposition:a:{n}") == "default" else "") for n in range(len(a["languages"]))]
    Path(args[-1]).write_bytes(film(size, {"mp4": "mov", "avi": "avi"}.get(args[-1][-3:], "matroska"), a["really"] or a["minutes"], languages=said, subtitles=a["subtitles"] if "0:3" in args else "",
                                    **{k: a[k] for k in ("height", "picture", "sound", "good_until")}))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:])
