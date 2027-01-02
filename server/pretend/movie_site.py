"""A pretend site with movies, and with everything else that can be behind a link: for the tests and the try-out. Nothing here is a real movie or a
real program."""

import functools
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from video import film

PAGE = b"<!DOCTYPE html><html><h1>Night Train</h1><button>Download now</button></html>"


@functools.cache   # one copy of them for all sites of a test run
def files() -> dict[str, bytes]:
    return {
        "Night.Train.2019.1080p.mkv": film(), "Blue.Harbour.2021.mp4": film(kind="mov", height=720, minutes=95), "Old.Lamp.1950.avi": film(kind="avi", height=480, minutes=88),
        "Short.Trip.2020.mkv": film(minutes=12), "Strange.Words.2018.mkv": film(subtitles="dvb_teletext"), "Broken.Words.mkv": film(subtitles="ass"),
        "Good.Words.mkv": film(subtitles="subrip"), "Odd.Languages.mkv": film(languages=("../x", "ta -y /etc/x", "pt-BR")),
        # what isn't a movie, and what only looks like one
        "page": PAGE, "program.mkv": b"MZ" + b"\0" * 900_000, "linux.mp4": b"\x7fELF" + b"\0" * 900_000, "script.mkv": b"#!/bin/sh\necho hello\n", "packed.mkv": b"PK\x03\x04" + b"\0" * 900_000,
        "packed.rar": b"Rar!" + b"\0" * 900_000, "song.mp4": b"\0\0\0\x20ftypM4A " + b"\0" * 900_000, "list.mkv": b"#EXTM3U\nhttp://127.0.0.1/secret\n", "movie.torrent": b"d8:announce20:x",
        "empty.mkv": b"", "broken.mkv": b"\x1aE\xdf\xa3" + b"\x01" * 900_000, "silent.mkv": film(sound=False), "black.mkv": film(picture=False),
        "half.mkv": film(good_until=0.3), "end.mkv": film(really=71), "end.avi": film(kind="avi", really=71), "stuffed.mkv": film(movie_part=0.1)}


class Site:
    """`speed`: bytes a second, or 0 for at once. `breaks`: how often the line still breaks. `asked`: the path of each request and where it began."""

    def __init__(self, port: int = 0):
        self.files, self.speed, self.breaks, self.whole, self.asked, self.later = dict(files()), 0, 0, False, [], {}
        self.server = ThreadingHTTPServer(("127.0.0.1", port), self._pages())
        self.address = self.server.server_address
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()

    def _pages(site):   # noqa: N805
        class Pages(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                name = self.path.partition("?")[0].lstrip("/")
                start, _, last = self.headers.get("Range", "bytes=0-")[6:].partition("-")
                site.asked.append((name, int(start)))
                if to := {"go": "/Night.Train.2019.1080p.mkv", "home": "http://192.168.1.1/movie.mkv", "round": "/round"}.get(name):
                    self.send_response(302)
                    self.send_header("Location", to)
                    self.end_headers()
                    return
                if name not in site.files:
                    self.send_error(403 if name == "over.mkv" else 404)
                    return
                data = site.later.get(name, site.files[name]) if not last else site.files[name]   # `later`: another file, as soon as it's loaded and not only looked at
                huge = 5 * 10 ** 12 if name == "huge.mkv" else 0
                first, end = 0, len(data)
                if "Range" in self.headers and not site.whole and data:
                    first, end = int(start), min(int(last) + 1 if last else len(data), len(data))
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {first}-{end - 1}/{huge or len(data)}")
                else:
                    self.send_response(200)
                self.send_header("Content-Length", str(end - first))
                self.send_header("ETag", f'"{len(data)}"')
                self.end_headers()
                breaks = site.breaks > 0 and not last
                site.breaks -= breaks
                try:
                    while first < end and not (breaks and first > len(data) // 3 and first > int(start)):
                        piece = data[first:min(end, first + (max(1, site.speed // 10) if site.speed and not last else 1 << 18))]
                        self.wfile.write(piece)
                        first += len(piece)
                        if site.speed and not last:
                            time.sleep(0.1)
                except OSError:
                    pass
                self.close_connection = True

            def log_message(self, *_) -> None:
                pass
        return Pages
