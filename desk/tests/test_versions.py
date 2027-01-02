"""What Friday sees under `versions`: every app that runs, not only those that may be changed. The places for images are pretended."""

import asyncio

import httpx2
import pytest

import versions
from actions import Refused
from test_acting import registry
from versions import Newest, Versions, goes_on

OVERVIEW = """server: home, running for 3 days
disks: place, size, used, free, how full
  /, 98G, 41G, 52G, 45%

## apps: 9 containers, 8 of them running. Name, version, state, restarts by itself since it was made
photos_db | ghcr.io/you/postgres:14-vector0.4.3 | running (healthy), since 2026-12-30 20:25 UTC | 0
photos_ml | ghcr.io/you/photos-ml:v1.3.3 | running, since 2026-12-30 20:25 UTC | 0
photos_server | ghcr.io/you/photos:v1.3.3 | running (healthy), since 2026-12-30 20:25 UTC | 2
login | docker.io/you/login:2.6.0 | running, since 2026-12-30 20:25 UTC | 0
login-worker | docker.io/you/login:2.6.0 | running, since 2026-12-30 20:25 UTC | 0
site | you/site | exited, because it crashed with code 1, since 2026-12-30 20:25 UTC | 0
t_site | you/site:1.0.0 | exited, because it could not start: "port 80 / 81 in use", since 2026-12-30 20:25 UTC | 0
helper | you/helper:alpine | running, since 2026-12-30 20:25 UTC | 0
proxy | you/proxy:1.2 | running, since 2026-12-30 20:25 UTC | 0"""
TAGS = {"you/photos": ["v1.3.3", "v1.4.0", "v1.5.0", "v2.0.0", "v2.1.0-rc1"], "you/photos-ml": ["v1.3.3", "v1.4.0"], "you/login": ["2.5.0", "2.6.0"],
        "you/site": ["1.0.0", "1.1.0", "1.10.0", "1.2.0", "2.0.0", "latest"], "you/proxy": ["1.2", "1.2.7", "1.2.8"],
        "you/postgres": ["18-vector0.4.3"], "you/helper": ["alpine", "3.1.0"]}


def look(name="", places=None, known_as=None, overview=OVERVIEW):
    async def shown(word, _params):
        assert word == "overview"
        return overview
    return asyncio.run(asyncio.wait_for(Newest(places or registry(TAGS), shown, known_as).look({"name": name}), 20))


def test_all_apps_at_once_and_the_ones_with_something_newer_first():
    newer, _, rest = look().partition("\n\n## no newer version, or nobody can tell\n")
    assert newer.splitlines() == ["## there is a newer version",
                                  "photos_ml: v1.3.3; newest without a big step: v1.4.0",
                                  "photos_server: v1.3.3; newest without a big step: v1.5.0; newest of all, with a big step: v2.0.0",
                                  "t_site: 1.0.0; newest without a big step: 1.10.0; newest of all, with a big step: 2.0.0"]
    rest = dict(line.split(": ", 1) for line in rest.splitlines())
    assert rest["login, login-worker"] == "2.6.0, the newest"
    assert "never offer it alone" in rest["photos_db"] and "newest" not in rest["photos_db"]   # an app needs a certain database
    assert "way back" in rest["site"] and "'latest'" in rest["site"]


def test_a_version_that_says_nothing_is_never_called_the_newest():
    """`alpine` has no number, so there was nothing newer, and Friday said that it's the newest."""
    assert "no way to tell" in look("helper") and "alpine, the newest" not in look("helper")
    assert look("proxy") == "proxy: 1.2, the newest, but that's only half a version number, so nobody can see here how old it is"
    assert goes_on("8", "8.2.1") and goes_on("8-alpine", "8.2-alpine")
    assert not goes_on("8.2", "8.2") and not goes_on("8", "80.1") and not goes_on("8", "8.2-alpine") and not goes_on("alpine", "3.1")


def test_one_app_by_its_exact_name_by_the_servers_list_or_by_a_part():
    assert look("site").startswith("site: runs as 'latest'") and "t_site" not in look("site")
    assert look("T-Site") == "t_site: 1.0.0; newest without a big step: 1.10.0 (also newer: 1.1.0, 1.2.0); newest of all, with a big step: 2.0.0"
    assert [line.split(":")[0] for line in look("Photos").splitlines()] == ["photos_ml", "photos_server", "photos_db"]

    async def known_as(name):
        if name != "My diary":
            raise Refused("not on the list")
        return ["login"]
    assert look("My diary", known_as=known_as) == "login: 2.6.0, the newest"
    assert look("proxy", known_as=known_as).startswith("proxy: 1.2")
    for wrong in ("nothing", "_"):
        with pytest.raises(Refused, match="There are: helper, login"):
            look(wrong, known_as=known_as)


def test_a_place_that_does_not_answer_spoils_nothing_for_the_others(monkeypatch):
    fine = registry(TAGS)._transport.handler
    asked = []

    def answer(request):
        asked.append(request.url.host)
        if "you/photos" in request.url.path:
            raise httpx2.ConnectError("away")
        return fine(request)
    shown = look(places=Versions(httpx2.MockTransport(answer)))
    assert "photos_server: v1.3.3. Whether there's a newer one can't be looked up right now" in shown and "1.10.0" in shown
    assert set(asked) == {"ghcr.io", "registry-1.docker.io", "auth.test"}

    async def slow(request):
        await asyncio.sleep(0.05 if "site" in request.url.path or "auth" in request.url.host else 5)
        return fine(request)
    monkeypatch.setattr(versions, "LIMIT_S", 0.5)
    shown = look(places=Versions(httpx2.MockTransport(slow)))
    assert "can't be looked up right now" in shown and "photos_server: v1.3.3. Whether" in shown


def test_a_list_that_was_not_read_to_its_end_says_nothing_about_the_newest(monkeypatch):
    """One part of Imagio had more than 20 pages. So an older version was called the newest."""
    monkeypatch.setattr(versions, "PAGES", 1)   # the pretended places give their list in two parts
    assert look("t_site") == "t_site: 1.0.0. Whether there's a newer one can't be looked up right now"
    with pytest.raises(Refused, match="too long"):
        asyncio.run(registry(TAGS).newer("you/site", "1.0.0"))


def test_nothing_is_asked_without_need():
    """Not about databases, and not about versions without a number: Kaira's own parts are only on this server."""
    asked = []

    def answer(request):
        asked.append(request.url.path)
        return httpx2.Response(200, json={"tags": []})
    look(places=Versions(httpx2.MockTransport(answer)))
    assert sorted(asked) == sorted(f"/v2/you/{a}/tags/list" for a in ("login", "photos", "photos-ml", "proxy", "site"))
