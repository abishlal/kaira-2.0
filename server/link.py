"""Opens a link that the user sent, and tells what is behind it. The desk uses this before it asks them, and the loader on the second server
when it gets the movie (movie.py).

A link can lead anywhere, and each site can send on to another one. So every address on the way is looked at: it has to be on the internet,
never in the user's home or on the machine itself, and the connection goes to exactly the address that was looked at. What is behind a link is
judged by its first bytes, not by what the site or the name says.

It needs Python 3.10 and no other packages.
"""

import http.client
import ipaddress
import re
import socket
import ssl
import time
import urllib.parse

WAIT_S = 20             # for one answer
LOOK_S = 45             # for all of them together
HOPS = 8                # a download site often sends on two or three times
FIRST = 64 * 1024       # so much of a file is enough to see what it is
SENT_ON = (301, 302, 303, 307, 308)
PRETEND: dict[str, tuple[str, int]] = {}   # only for tests: a name, and the address of a pretend site

VIDEO = {"MP4": "mov", "Matroska": "matroska", "AVI": "avi", "MPEG-TS": "mpegts", "MPEG": "mpeg", "Windows Media": "asf"}   # and ffmpeg's name for it
OTHER = [(b"PK\x03\x04", "a ZIP file or a program for a phone"), (b"PK\x05\x06", "a ZIP file"), (b"Rar!", "a RAR file"), (b"7z\xbc\xaf\x27\x1c", "a 7-Zip file"),
         (b"\x1f\x8b", "a packed file"), (b"BZh", "a packed file"), (b"\xfd7zXZ", "a packed file"), (b"MZ", "a Windows program"), (b"\x7fELF", "a Linux program"),
         (b"\xca\xfe\xba\xbe", "a program"), (b"\xcf\xfa\xed\xfe", "a Mac program"), (b"\xd0\xcf\x11\xe0", "a Windows installer or an old Office file"),
         (b"#!", "a script"), (b"%PDF", "a PDF"), (b"#EXTM3U", "a playlist and not a movie"), (b"ID3", "a song"), (b"fLaC", "a song"),
         (b"\x89PNG", "a picture"), (b"\xff\xd8\xff", "a picture"), (b"GIF8", "a picture"), (b"d8:announce", "a torrent, and those don't work yet"),
         (b"d10:", "a torrent, and those don't work yet"), (b"d13:", "a torrent, and those don't work yet"), (b"xar!", "a Mac installer")]
TROUBLE = {401: "the site wants a login", 403: "the site doesn't let me in. Maybe the link has run out, or works only in your browser", 404: "there's nothing behind it any more",
           410: "there's nothing behind it any more", 416: "the file there is empty", 429: "the site says that I asked too often. Try it later",
           451: "the site may not show it here"}


class Refused(Exception):
    """This link isn't opened. The text says why, after "The link doesn't work:"."""


def on_the_internet(address: str) -> bool:
    """Not in a home, not on this machine, and not hidden in another kind of address."""
    ip = ipaddress.ip_address(address.partition("%")[0])
    if ip.version == 6:
        if ip in ipaddress.ip_network("64:ff9b::/96"):   # an old address, written as a new one
            return on_the_internet(str(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)))
        inside = [ip.ipv4_mapped, ip.sixtofour, *(ip.teredo or ())]
        if any(i is not None and not on_the_internet(str(i)) for i in inside):
            return False
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


def _address(host: str, port: int) -> tuple[str, int]:
    if host in PRETEND:
        return PRETEND[host]
    try:
        found = [i[4][0] for i in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]
    except (OSError, UnicodeError):
        raise Refused(f"there's no site called {host[:80]}") from None
    if not found or not all(on_the_internet(a) for a in found):
        raise Refused("it leads to an address inside a home network, and not to a site on the internet")
    return found[0], port


class _Connection(http.client.HTTPConnection):
    """Goes to the address that was looked at, and nowhere else."""

    def __init__(self, host: str, port: int, secure: bool):
        super().__init__(host, port, timeout=WAIT_S)
        self._to, self._secure = _address(host, port), secure

    def connect(self) -> None:
        self.sock = socket.create_connection(self._to, WAIT_S)
        if self._secure:
            self.sock = ssl.create_default_context().wrap_socket(self.sock, server_hostname=self.host)


class Answer:
    """What a site sends for a link. `size` is the whole file, or None if the site doesn't say. `start`: where this part of it begins."""

    def __init__(self, url: str, response, connection):
        self.url, self._response, self._connection = url, response, connection
        h, self.site = response.headers, urllib.parse.urlsplit(url).hostname or ""
        whole = re.fullmatch(r"bytes (\d+)-\d+/(\d+|\*)", (h.get("Content-Range") or "").strip())
        self.start = int(whole[1]) if response.status == 206 and whole else 0
        length = h.get("Content-Length") or ""
        self.size = (int(whole[2]) if whole[2] != "*" else None) if response.status == 206 and whole else int(length) if length.isdigit() else None
        self.tag = h.get("ETag") or h.get("Last-Modified") or ""   # is it still the same file, when it goes on later
        self.goes_on = response.status == 206   # the site can begin in the middle
        self.file = _file_name(h.get("Content-Disposition") or "", url)

    def read(self, most: int) -> bytes:
        return self._response.read(most)

    def close(self) -> None:
        self._connection.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def open_link(url: str, start: int = 0, last: int | None = None, same: str = "") -> Answer:
    """Follows the link to its end. `same`: the tag of the file when it was begun, so that two different files never get mixed."""
    until = time.monotonic() + LOOK_S
    for _ in range(HOPS):
        if time.monotonic() > until:
            break
        parts = _parts(url)
        connection = _Connection(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80), parts.scheme == "https")
        where = urllib.parse.quote(parts.path or "/", safe="/%:=&+,;@!$'()*~-._") + (f"?{urllib.parse.quote(parts.query, safe='/%:=&+,;@!$()*~-._?[]|')}" if parts.query else "")
        more = {"If-Range": same} if same and start and not same.startswith("W/") else {}
        try:
            connection.request("GET", where, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64)", "Accept": "*/*", "Accept-Encoding": "identity",
                                                      "Range": f"bytes={start}-{'' if last is None else last}", **more})
            response = connection.getresponse()
        except ssl.SSLCertVerificationError:
            connection.close()
            raise Refused(f"{parts.hostname} can't prove that it's really that site (its certificate isn't valid)") from None
        except (OSError, http.client.HTTPException, ValueError):
            connection.close()
            raise ConnectionError(f"{parts.hostname} doesn't answer") from None
        if response.status in SENT_ON and response.headers.get("Location"):
            url = urllib.parse.urljoin(url, response.headers["Location"])
            connection.close()
            continue
        if response.status not in (200, 206):
            connection.close()
            if response.status >= 500:
                raise ConnectionError(f"{parts.hostname} has trouble right now ({response.status})")
            raise Refused(TROUBLE.get(response.status, f"the site answers with error {response.status}"))
        return Answer(url, response, connection)
    raise Refused("the site sends me on again and again")


def _parts(url: str) -> urllib.parse.SplitResult:
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
        parts = parts._replace(netloc=parts.netloc.encode("idna").decode() if parts.hostname and not parts.hostname.isascii() else parts.netloc)
    except (ValueError, UnicodeError):
        raise Refused("this isn't a complete link") from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise Refused("it has to begin with https:// or http://")
    if parts.username or parts.password:
        raise Refused("there's a login inside the link. Send me one without it")
    if port is not None and port not in (80, 443) and port < 1024:
        raise Refused("it doesn't lead to a website")
    return parts


def _file_name(says: str, url: str) -> str:
    """The name of the file, as far as it can be read safely: others wrote it."""
    found = re.search(r"filename\*\s*=\s*[\w-]*'[\w-]*'([^;]+)", says, re.I) or re.search(r'filename\s*=\s*"([^"]+)"', says, re.I) or re.search(r"filename\s*=\s*([^;]+)", says, re.I)
    name = urllib.parse.unquote(found[1] if found else urllib.parse.urlsplit(url).path).strip().rstrip("/").rpartition("/")[2]
    return " ".join(re.sub(r"[^\w .,()&'+-]|_", " ", name.rpartition("\\")[2]).split())[:80] or "a file without a name"


def what_is_it(first: bytes) -> tuple[str, bool]:
    """What a file is, by its first bytes, and whether that's a kind of video."""
    if first[4:8] == b"ftyp":
        if first[8:11] in (b"M4A", b"M4B"):
            return "a song", False
        return ("MP4", True) if first[8:12] not in (b"avif", b"heic", b"mif1", b"heix") else ("a picture", False)
    if first[:4] == b"\x1aE\xdf\xa3":
        return "Matroska", True
    if first[:4] == b"RIFF":
        return ("AVI", True) if first[8:12] == b"AVI " else ("a sound file or a picture", False)
    if first[:4] == b"\x00\x00\x01\xba":
        return "MPEG", True
    if first[:4] == b"0&\xb2u":
        return "Windows Media", True
    if len(first) > 376 and first[0] == first[188] == first[376] == 0x47:
        return "MPEG-TS", True
    for begin, what in OTHER:
        if first.startswith(begin):
            return what, False
    text = first[:2000].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if text.startswith((b"<!doctype html", b"<html", b"<head", b"<script", b"<body")) or b"<html" in text:
        return "a web page, and not the movie itself", False
    if not first:
        return "an empty file", False
    return ("a text", False) if not re.search(rb"[\x00-\x08\x0e-\x1f]", first[:2000]) else ("something that I don't know", False)


def look(url: str) -> dict:
    """What is behind the link, without loading it: `site`, `file`, `size`, `what` and whether that's a `video`."""
    until = time.monotonic() + LOOK_S
    try:
        with open_link(url, 0, FIRST - 1) as a:
            first = b""
            while len(first) < FIRST and time.monotonic() < until and (more := a.read(FIRST - len(first))):
                first += more
    except ConnectionError as e:
        raise Refused(str(e)) from None
    except (OSError, http.client.HTTPException):
        raise Refused("the line to the site broke") from None
    what, video = what_is_it(first)
    return {"site": a.site, "file": a.file, "size": a.size, "what": what, "video": video}
