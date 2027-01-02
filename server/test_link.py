"""Opening a link that the user sent: never into their home, and what's behind it is judged by what it is."""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import sys
from pathlib import Path

sys.path[:0] = [str(Path(__file__).parent)]
import link  # noqa: E402

MKV = b"\x1aE\xdf\xa3" + b"v" * 200_000


class Site(BaseHTTPRequestHandler):
    """One path for each kind of trouble."""
    files = {"/good.mkv": MKV, "/page": b"<!DOCTYPE html><html>press the button</html>", "/movie.mp4": b"MZ" + b"\0" * 900, "/empty": b"", "/list.mkv": b"#EXTM3U\nfile:///etc/passwd"}

    def do_GET(self):
        path = self.path.partition("?")[0]
        to = {"/on": "/good.mkv", "/home": "http://192.168.1.1/good.mkv", "/self": "http://127.0.0.1/good.mkv", "/round": "/round", "/file": "file:///etc/passwd",
              "/other": "http://second.test/good.mkv"}.get(path)
        if to:
            self.send_response(302)
            self.send_header("Location", to)
            self.end_headers()
            return
        if path.startswith("/error"):
            self.send_response(int(path[6:]))
            self.end_headers()
            return
        data, first = self.files[path], 0
        wants = self.headers.get("Range", "")
        if wants and "whole" not in self.path:
            a, _, b = wants[6:].partition("-")
            first, last = int(a), min(int(b or len(data) - 1), len(data) - 1)
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {first}-{last}/{len(data)}")
            part = data[first:last + 1]
        else:
            self.send_response(200)
            part = data
        self.send_header("Content-Length", str(len(part)))
        if "name" in self.path:
            self.send_header("Content-Disposition", "attachment; filename=\"../../Night <b>Train</b>.mkv\"")
        self.end_headers()
        self.wfile.write(part)

    def log_message(self, *_):
        pass


@pytest.fixture(autouse=True)
def site(monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    monkeypatch.setattr(link, "PRETEND", {n: ("127.0.0.1", server.server_port) for n in ("movies.test", "second.test")})
    yield
    server.shutdown()


@pytest.mark.parametrize("address, fine", [
    ("93.184.216.34", True), ("2606:2800:220:1:248:1893:25c8:1946", True), ("127.0.0.1", False), ("10.1.2.3", False), ("192.168.1.10", False), ("172.20.0.1", False),
    ("169.254.169.254", False), ("100.64.0.1", False), ("0.0.0.0", False), ("224.0.0.1", False), ("255.255.255.255", False), ("::1", False), ("fe80::1%eth0", False),
    ("fd00::1", False), ("::ffff:192.168.1.1", False), ("2002:c0a8:0101::1", False), ("64:ff9b::192.168.1.1", False), ("64:ff9b::93.184.216.34", True)])
def test_which_addresses_are_on_the_internet(address, fine):
    assert link.on_the_internet(address) is fine


@pytest.mark.parametrize("url, why", [
    ("http://127.0.0.1:8096/x.mkv", "home network"), ("http://localhost/x.mkv", "home network"), ("http://2130706433/x.mkv", "home network"), ("http://0x7f.1/x.mkv", "home network"),
    ("http://[::1]/x.mkv", "home network"), ("http://192.168.1.1/x.mkv", "home network"), ("http://movies.test/home", "home network"), ("http://movies.test/self", "home network"),
    ("http://movies.test/file", "begin with"), ("file:///etc/passwd", "begin with"), ("ftp://movies.test/x", "begin with"), ("magnet:?xt=urn:btih:abc", "begin with"),
    ("http://you:word@movies.test/good.mkv", "login inside"), ("http://movies.test:22/x", "website"), ("http://movies.test/round", "again and again"), ("http://[broken/x", "complete link"),
    ("http://movies.test/error403", "doesn't let me in"), ("http://movies.test/error404", "nothing behind"), ("http://movies.test/error503", "trouble right now"),
    ("http://this-is-nowhere.invalid/x", "no site called")])
def test_what_isnt_opened(url, why):
    with pytest.raises(link.Refused, match=why):
        link.look(url)


def test_a_site_whose_name_leads_home_isnt_opened(monkeypatch):
    """The name looks fine, and its address is the user's router. One bad address among good ones is enough."""
    for found in (["192.168.1.1"], ["93.184.216.34", "10.0.0.1"]):
        monkeypatch.setattr(link.socket, "getaddrinfo", lambda *_a, found=found, **_k: [(2, 1, 6, "", (a, 80)) for a in found])
        with pytest.raises(link.Refused, match="home network"):
            link.look("http://fine.example/movie.mkv")


def test_it_connects_to_the_address_that_was_looked_at(monkeypatch):
    """A name can lead somewhere else the second time. So it's asked only once."""
    asked, to = [], []
    monkeypatch.setattr(link.socket, "getaddrinfo", lambda host, port, **_k: asked.append(host) or [(2, 1, 6, "", ("93.184.216.34", port))])

    def connect(address, _wait):
        to.append(address)
        raise OSError
    monkeypatch.setattr(link.socket, "create_connection", connect)
    with pytest.raises(link.Refused, match="doesn't answer"):
        link.look("http://fine.example/movie.mkv")
    assert asked == ["fine.example"] and to == [("93.184.216.34", 80)]


def test_what_is_behind_a_link():
    assert link.look("http://movies.test/good.mkv?token=abc") == {"site": "movies.test", "file": "good.mkv", "size": len(MKV), "what": "Matroska", "video": True}
    assert link.look("http://movies.test/on")["video"] and link.look("http://movies.test/other")["site"] == "second.test"
    assert link.look("http://movies.test/good.mkv?whole")["size"] == len(MKV)   # a site that always sends everything
    for path, what in (("page", "web page"), ("movie.mp4", "Windows program"), ("list.mkv", "playlist"), ("empty", "empty")):
        found = link.look(f"http://movies.test/{path}?whole")
        assert what in found["what"] and not found["video"], path
    assert link.look("http://movies.test/good.mkv?name")["file"] == "b .mkv"   # what others wrote can't become a path or a mark-up


@pytest.mark.parametrize("first, what, video", [
    (b"\0\0\0\x20ftypisom", "MP4", True), (b"\0\0\0\x20ftypM4A ", "a song", False), (b"\0\0\0\x20ftypavif", "a picture", False), (b"RIFF\0\0\0\0AVI ", "AVI", True),
    (b"RIFF\0\0\0\0WAVE", "a sound", False), ((b"\x47" + b"\0" * 187) * 3, "MPEG-TS", True), (b"\0\0\1\xba", "MPEG", True), (b"PK\3\4", "a ZIP", False), (b"Rar!", "a RAR", False),
    (b"\x7fELF", "a Linux", False), (b"#!/bin/sh", "a script", False), (b"d8:announce", "a torrent", False), (b"hello", "a text", False), (b"\0\1\2", "something", False)])
def test_kinds_of_files(first, what, video):
    said, is_video = link.what_is_it(first)
    assert said.startswith(what) and is_video is video


def test_it_goes_on_in_the_middle():
    with link.open_link("http://movies.test/good.mkv", 150_000) as a:
        assert a.goes_on and a.start == 150_000 and a.size == len(MKV) and len(a.read(10 ** 6)) == len(MKV) - 150_000
    with link.open_link("http://movies.test/good.mkv?whole", 150_000) as a:
        assert not a.goes_on and a.start == 0
