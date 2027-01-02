"""Looking at the user's server: only the known words, only through the socket file, and never a password."""

import asyncio
import time
from contextlib import asynccontextmanager

import pytest

import core
import main
import server
from actions import Refused
from conftest import AGENTS
from server import MOST, WORDS, Eyes


@asynccontextmanager
async def script(folder, answer="fine", wait=0):
    """A pretend look script. It gives back the lines that it was asked."""
    asked = []

    async def one(reader, writer):
        asked.append((await reader.readline()).decode())
        await asyncio.sleep(wait)
        writer.write(answer.encode())
        writer.close()

    path = str(folder / "eyes.sock")
    async with await asyncio.start_unix_server(one, path):
        yield Eyes(path), asked


@pytest.fixture
def real_desk(tmp_path, monkeypatch):
    """The desk as the user gets it, without the pretend agent. `real_desk(True)` can look at a server."""

    def build(eyes):
        monkeypatch.setenv("DESK_EYES", str(tmp_path / "eyes.sock") if eyes else "")
        return main.build(tmp_path, AGENTS)
    return build


def run(coroutine):
    return asyncio.run(asyncio.wait_for(coroutine, 20))


def test_every_word_reaches_the_script_and_only_two_take_a_name(tmp_path):
    async def go():
        async with script(tmp_path) as (eyes, asked):
            for word in WORDS:
                assert await eyes.looks[word]({"name": "imagio_server"}) == "fine"
            assert asked == [f"{w} imagio_server\n" if w in ("logs", "setup") else f"{w}\n" for w in WORDS]
    run(go())


@pytest.mark.parametrize("name", ["", " ", None, "a b", "a\noverview", "../x", "-f", "$(id)", "a;id", "x" * 90])
def test_a_name_that_is_no_container_never_reaches_the_script(tmp_path, name):
    async def go():
        async with script(tmp_path) as (eyes, asked):
            with pytest.raises(Refused, match="exact name"):
                await eyes.looks["logs"]({"name": name})
            assert asked == []
    run(go())


@pytest.mark.parametrize("more, asked_for", [
    ({"text": "Error: disk full", "hours": 48}, "search db 48 Error: disk full\n"), ({"text": "a\noverview"}, "search db 24 a overview\n"), ({"hours": "3"}, "search db 3\n"),
    ({"text": "x" * 300, "hours": 10 ** 9}, f"search db 744 {'x' * 79}…\n"), ({"text": "", "hours": None}, "logs db\n")])
def test_an_apps_messages_can_be_searched(tmp_path, more, asked_for):
    async def go():
        async with script(tmp_path) as (eyes, asked):
            await eyes.looks["logs"]({"name": "db", **more})
            assert asked == [asked_for]
            with pytest.raises(Refused, match="a number"):
                await eyes.looks["logs"]({"name": "db", "hours": "many"})
    run(go())


def test_an_older_script_says_so(tmp_path):
    async def go():
        async with script(tmp_path, "I only know: overview, logs.") as (eyes, _):
            with pytest.raises(server.TooOld):
                await eyes.looks["setup"]({"name": "db"})
    run(go())


def test_passwords_are_taken_out_and_long_answers_keep_their_end(tmp_path):
    async def go():
        async with script(tmp_path, "DB_PASSWORD=hunter22 postgres://u:geheim77@db/x\nready") as (eyes, _):
            shown = await eyes.looks["logs"]({"name": "db"})
            assert "hunter22" not in shown and "geheim77" not in shown and shown.endswith("ready")
        async with script(tmp_path, "first " + "x" * MOST + "the end") as (eyes, _):
            shown = await eyes.looks["logs"]({"name": "db"})
            assert shown.startswith("(only the latest part)") and shown.endswith("the end") and len(shown) < MOST + 50
    run(go())


def test_a_server_that_does_not_answer(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "LIMIT_S", 0.1)

    async def go():
        with pytest.raises(Refused, match="can't be looked at"):
            await Eyes(str(tmp_path / "nothing.sock")).looks["overview"]({})
        async with script(tmp_path, wait=1) as (eyes, _):
            with pytest.raises(Refused, match="can't be looked at"):
                await eyes.looks["overview"]({})
        async with script(tmp_path, "") as (eyes, _):
            with pytest.raises(Refused, match="no answer"):
                await eyes.looks["overview"]({})
    run(go())


def test_friday_is_only_there_when_the_desk_can_look_at_a_server(real_desk):
    assert list(real_desk(False).agents) == []
    desk = real_desk(True)
    assert list(desk.agents) == ["friday"] and not desk.agents["friday"].actions
    assert set(core.load_agents(AGENTS)["friday"].looks) == {*WORDS, "sites", "versions", "my-images", "week", "history"}


def test_friday_looks_during_a_job_and_can_do_nothing_else(tmp_path, real_desk):
    async def go():
        async with script(tmp_path, "12 apps run"):
            service = main.Service(real_desk(True))
            number = service.desk.add_job("k", "How many apps run?")["id"]   # the only agent, so nobody has to name her
            job = service.desk.next_job("friday")
            mine = (job["id"], job["turn"])

            async def friday(**request):
                return await main._answer(service.for_agent("friday", mine, request))

            assert await friday(do="look", what="overview") == {"result": "12 apps run"}
            assert "not on your list" in (await friday(do="look", what="status"))["error"]
            assert "error" in await friday(do="ask", action="restart_app", params={"app": "photos"}, why="x")
            assert await friday(do="finish", answer="Twelve.") == {}
            assert service.desk.job(number)["answer"] == "Twelve."
            assert "no longer yours" in (await friday(do="look", what="overview"))["error"]
    run(go())


def test_times_are_the_ones_of_the_users_own_clock(monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Kolkata")
    time.tzset()
    try:
        assert server.own_clock("Imagio | running, since 2026-12-30 20:25 UTC | 0") == "Imagio | running, since 2026-12-31 01:55 | 0"
        assert server.own_clock("the latest messages of x, times are UTC\n2026-12-30T12:25:07 started 2026-12-30T01:00 (local)\nmore") == \
            "the latest messages of x\n2026-12-30 17:55 started 2026-12-30T01:00 (local)\nmore"
        for same in ("the list was last refreshed: 2026-12-30 00:34", "at 2026-99-99 10:00 UTC", "2026-12-30T12:25:07 no head line"):
            assert server.own_clock(same) == same
    finally:
        monkeypatch.undo()
        time.tzset()
