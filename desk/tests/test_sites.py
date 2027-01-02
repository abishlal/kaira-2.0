"""Whether the user's websites can be reached from outside: what each kind of fault is called, and that little is asked."""

import asyncio
import ssl

import httpx2
import pytest

import sites
from actions import Refused
from sites import APP, FINE, GONE, OTHERS, TUNNEL, Off, Sites, read_sites

LIST = {"sites": [{"name": "Photos", "address": "https://photos.example.org", "container": "photos"},
                  {"name": "Notes", "address": "https://notes.example.org/login", "container": "notes"}], "tunnel": "tunnel"}


class Hands:
    def __init__(self, answer):
        self.answer, self.asked = answer, 0

    async def look(self, **request):
        self.asked += 1
        assert request == {"do": "apps"}
        return self.answer


class Web:
    """The internet. `says` has a number, or what goes wrong, for each host. The others answer with 200."""

    def __init__(self, **says):
        self.says, self.asked, self.read = says, [], 0

    def __call__(self, request):
        self.asked.append(request)
        how = self.says.get(request.url.host.split(".")[0] if "example" in request.url.host else "others", 200)
        if isinstance(how, Exception):
            raise how
        return httpx2.Response(how, headers={"location": "https://login.example.net/"}, stream=self.Page(self))

    class Page(httpx2.AsyncByteStream):
        def __init__(self, web):
            self.web = web

        async def __aiter__(self):
            self.web.read += 1
            yield b"x" * 1000


def look(web, answer=LIST):
    text = asyncio.run(Sites(Hands(answer), httpx2.MockTransport(web)).look({}))
    return text, *read_sites(text)


NO_NAME = httpx2.ConnectError("[Errno -2] Name or service not known")
NO_ANSWER, REFUSED = httpx2.ConnectTimeout(""), httpx2.ConnectError("[Errno 111] Connection refused")
BAD_PAPER = httpx2.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: certificate has expired (_ssl.c:1000)")


def test_websites_that_work():
    web = Web()
    text, rows, online = look(web)
    assert rows == [("Photos", "photos", FINE), ("Notes", "notes", FINE)] and online and "internet at home: works" in text and "all 2 are fine" in text
    assert [str(r.url) for r in web.asked] == ["https://photos.example.org", "https://notes.example.org/login"]
    assert web.read == 0 and all(r.headers["user-agent"] == "website-check" and "cookie" not in r.headers for r in web.asked)


@pytest.mark.parametrize("answer, how", [
    (200, FINE), (302, FINE), (401, FINE), (403, FINE), (404, FINE), (429, FINE), (500, "the app answers with an error (500)"),
    (503, "the app answers with an error (503)"), (502, APP), (504, APP), (521, APP), (523, APP), (530, TUNNEL),
    (NO_NAME, GONE[0]), (BAD_PAPER, GONE[1]), (NO_ANSWER, GONE[2]), (REFUSED, GONE[2]), (httpx2.ReadError(""), GONE[2])])
def test_what_each_fault_is_called(answer, how):
    web = Web(photos=answer)
    text, rows, online = look(web)
    assert rows == [("Photos", "tunnel" if how == TUNNEL else "photos", how), ("Notes", "notes", FINE)] and online
    assert (". all 2 are fine\n" if how == FINE else ". NOT fine: Photos. Fine: 1 of 2\n") in text   # Friday said "the others are fine" without it
    assert len(web.asked) == (2 if how not in GONE else 4)   # only a missing answer makes it look whether the internet works


@pytest.mark.parametrize("others, online", [(200, True), (NO_ANSWER, False), (NO_NAME, False)])
def test_it_tells_the_internet_at_home_from_the_websites(others, online):
    text, rows, works = look(Web(photos=NO_ANSWER, notes=NO_ANSWER, others=others))
    assert works == online and {r[2] for r in rows} == {GONE[2]} and ("nobody can tell" in text) != online
    assert ("NOT fine: Photos, Notes. Fine: 0 of 2" in text) == online and ("how they are can't be told" in text) != online


def test_one_that_answers_too_slowly_does_not_hold_up_the_others(monkeypatch):
    async def go():
        async def slow(reader, writer):
            await reader.readline()
            await asyncio.sleep(9)
            writer.close()

        async def quick(reader, writer):
            await reader.readline()
            writer.write(b"HTTP/1.1 200 OK\r\ncontent-length: 5\r\n\r\nhello")
            await writer.drain()
            writer.close()
        monkeypatch.setattr(sites, "LIMIT_S", 3)
        async with await asyncio.start_server(slow, "127.0.0.1", 0) as a, await asyncio.start_server(quick, "127.0.0.1", 0) as b:
            slow_at, quick_at = (f"http://127.0.0.1:{s.sockets[0].getsockname()[1]}" for s in (a, b))
            monkeypatch.setattr(sites, "OTHERS", (quick_at,))
            started = asyncio.get_running_loop().time()
            text = await Sites(Hands({"sites": [{"name": "Slow", "address": slow_at}, {"name": "Quick", "address": quick_at},
                                                {"name": "Shut", "address": "http://127.0.0.1:9"},
                                                {"name": "Nowhere", "address": "http://nothing.invalid"}]})).look({})
            assert asyncio.get_running_loop().time() - started < 8   # one after the other would take longer
            assert read_sites(text) == ([("Slow", "-", GONE[2]), ("Quick", "-", FINE), ("Shut", "-", GONE[2]), ("Nowhere", "-", GONE[0])], True)
    asyncio.run(go())


def test_a_certificate_that_is_not_valid_for_real(tmp_path, monkeypatch):
    """With a real connection, as the words of the fault come from the system."""
    import subprocess
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=localhost", "-keyout",
                    str(tmp_path / "k"), "-out", str(tmp_path / "c")], check=True, capture_output=True)

    async def go():
        paper = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        paper.load_cert_chain(tmp_path / "c", tmp_path / "k")
        async with await asyncio.start_server(lambda _r, w: w.close(), "127.0.0.1", 0, ssl=paper) as s:
            address = f"https://localhost:{s.sockets[0].getsockname()[1]}"
            monkeypatch.setattr(sites, "OTHERS", ())
            return await Sites(Hands({"sites": [{"name": "Photos", "address": address}]})).look({})
    assert f"Photos | - | {GONE[1]}" in asyncio.run(go())


@pytest.mark.parametrize("answer", [{}, {"sites": []}, {"sites": None}, {"sites": [{"name": "x"}]}, {"sites": [{"address": "file:///etc/passwd"}]},
                                    {"sites": [{"address": "https://me:secret@example.org"}]}])
def test_without_addresses_it_is_off_and_asks_nobody(answer):
    web = Web()
    with pytest.raises(Off, match="no addresses"):
        look(web, answer)
    assert not web.asked
    with pytest.raises(Off):
        asyncio.run(Sites(None).look({}))


def test_the_list_is_remembered_and_a_server_that_does_not_answer_is_told():
    async def go():
        hands = Hands(LIST)
        s = Sites(hands, httpx2.MockTransport(Web()))
        for _ in range(5):
            await s.look({})
        assert hands.asked == 1

        async def fails(**_):
            raise Refused("The server can't be reached right now.")
        hands.look = fails
        await s.look({})   # it still knows the addresses
        s._list = (0, [], "")
        with pytest.raises(Refused, match="can't be reached"):
            await s.look({})
    asyncio.run(go())


def test_strange_names_cannot_break_the_lines():
    _, rows, _ = look(Web(), {"sites": [{"name": "A | B\nC", "address": "https://photos.example.org", "container": "x|y"}]})
    assert len(rows) == 1 and len(rows[0]) == 3 and rows[0][2] == FINE


def test_the_two_places_it_asks_are_only_asked_if_needed():
    web = Web(photos=NO_ANSWER)
    look(web)
    assert {str(r.url) for r in web.asked[2:]} == set(OTHERS)
