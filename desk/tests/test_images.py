"""The second opinion about the user's own images: what it finds, what it says, and when. Docker Hub is pretended, with one image for each fault."""

import asyncio
import base64
import hashlib
import json
from datetime import UTC, datetime, timedelta

import httpx2
import pytest

import core
import versions
from actions import Refused
from conftest import AGENTS
from images import KINDS, Images, in_words, leaks, read_login
from store import Store
from versions import Versions
from watch import DAY, HOUR, Watch

SUNDAY = datetime.fromisoformat("2027-01-03 08:50").timestamp()
KEY = "dckr_pat_made-up-for-this-test"


def digest(data: bytes) -> str:
    return f"sha256:{hashlib.sha256(data).hexdigest()}"


class Hub:
    """Docker Hub and its passes, as strict as the real one."""

    def __init__(self):
        self.tags, self.files, self.private, self.asked, self.wrong = {}, {}, set(), [], None

    def put(self, name, tags=("latest", "1.0.0"), days=10.0, user="app", check=True, env=(), steps=("RUN npm ci",), mb=50, labels=None, single=False):
        """A new version is published. Returns its fingerprints: of all kinds of computers together, and of the usual one."""
        made = datetime.fromtimestamp(SUNDAY - days * DAY, UTC)
        about = {"created": made.strftime("%Y-%m-%dT%H:%M:%S.123456789Z"), "history": [{"created_by": s} for s in steps],
                 "config": {"User": user, "Env": ["PATH=/bin", *env], "Labels": labels,
                            **({"Healthcheck": {"Test": ["CMD", "true"]}} if check is True else {"Healthcheck": check} if check else {})}}
        about = self.file(about)
        one = self.file({"config": {"digest": about}, "layers": [{"size": mb * 10 ** 6 - 1000}, {"size": 1000}]})
        all_ = one if single else self.file({"manifests": [
            {"digest": "sha256:other", "platform": {"os": "linux", "architecture": "arm64"}},
            {"digest": one, "platform": {"os": "linux", "architecture": "amd64"}},
            {"digest": "sha256:proof", "platform": {"os": "unknown", "architecture": "unknown"}}]})
        for tag in tags:
            self.tags.setdefault(name, {})[tag] = all_
        return all_, one

    def file(self, what):
        data = json.dumps(what).encode()
        self.files[digest(data)] = data
        return digest(data)

    def answer(self, request):
        url, given = request.url, request.headers.get("Authorization", "")
        self.asked.append((request.method, url.host, url.path, given))
        if self.wrong and (r := self.wrong(request)):
            return r
        if url.host == "auth.docker.io":
            name = url.params["scope"].split(":")[1]
            mine = given == "Basic " + base64.b64encode(f"you:{KEY}".encode()).decode()
            return httpx2.Response(200, json={"token": f"{name} {'mine' if mine else 'anybody'}"}) if mine or not given else httpx2.Response(401)
        if url.host == "files.test":
            assert not given
            return httpx2.Response(200, content=self.files[url.path[1:]])
        name, _, rest = url.path.removeprefix("/v2/").replace("/tags/list", " tags/list").replace("/manifests/", " manifests/").replace(
            "/blobs/", " blobs/").partition(" ")
        if given != f"Bearer {name} mine" and (given != f"Bearer {name} anybody" or name in self.private or name not in self.tags):
            return httpx2.Response(401, headers={"WWW-Authenticate": 'Bearer realm="https://auth.docker.io/token",service="s",scope="x"'})
        kind, _, what = rest.partition("/")
        if kind == "tags":
            return httpx2.Response(200, json={"tags": sorted(self.tags[name])})
        if kind == "blobs":
            return httpx2.Response(307, headers={"Location": f"https://files.test/{what}"})
        if (print_ := self.tags[name].get(what, what)) not in self.files:
            return httpx2.Response(404)
        return httpx2.Response(200, headers={"Docker-Content-Digest": print_}, content=b"" if request.method == "HEAD" else self.files[print_])

    def reads(self):
        """What counts as a download there."""
        return [a for a in self.asked if a[0] == "GET" and "/manifests/" in a[2]]


class World:
    def __init__(self, folder):
        self.folder, self.now, self.hub, self.rows, self.mine = folder, SUNDAY - 6 * DAY, Hub(), {}, ["You"]
        self.apps, self.can, self.login, self.script = {}, True, None, True
        self.start()

    def start(self):
        self.store = Store(self.folder / "desk.db")
        self.images = Images(self, self, Versions(httpx2.MockTransport(self.hub.answer), lambda: self.login), self.store)
        friday = core.load_agents(AGENTS)["friday"]
        friday = core.Agent("friday", "Friday", "x", ("quiet",), ("my-images",))
        self.desk = core.Desk(self.store, self.images.actions, self.images.looks, {"friday": friday}, lambda: self.now)
        self.store.set("telegram", "connected")
        self.desk.watch = Watch(self)
        self.desk.watch.desk, self.desk.watch.images = self.desk, self.images
        self.desk.recover()

    # the eyes and the hands
    async def look(self, word="", _params=None, do=""):
        if do:
            return {"busy": "", "can_update": self.can, "mine": self.mine, "apps": self.apps}
        assert word == "images"
        if not self.script:
            return "I only know: overview, usage, logs, backup, updates, security, starts."
        return "\n".join(["container | image | fingerprint | made on | runs as | health check", *self.rows.values()])

    def runs(self, name, prints=None, tag=":latest", days=10.0, user="-", check="no", container=None):
        prints = ",".join(f"{name}@{p}" for p in prints) if prints else "none"
        made = datetime.fromtimestamp(SUNDAY, UTC) - timedelta(days=days)
        self.rows[container or name] = f"{(container or name).partition('/')[2]} | {name}{tag} | {prints} | {made:%Y-%m-%d} | {user} | {check}"

    def app(self, name, **about):
        self.runs(name, self.hub.put(name, **about)[:1], days=about.get("days", 10.0))

    async def round(self, at=None):
        """Every quarter of an hour until then. Returns what the user got."""
        until = at or self.now
        while True:
            await self.images.round(self.desk)
            if self.now >= until:
                break
            self.now = min(until, self.now + 900)
        rows = self.store.all("SELECT * FROM notices WHERE sent=0 ORDER BY id")
        for row in rows:
            self.store.update("notices", row["id"], sent=1)
        return [r["text"] for r in rows]

    async def quiet(self, presses=1, **what):
        job = self.desk.add_job(f"q{len(self.store.all("SELECT id FROM jobs"))}", "That's fine as it is.", "friday")
        job = self.desk.next_job("friday")
        await self.desk.ask((job["id"], job["turn"]), "quiet", what, "You said so.")
        ask = self.store.one("SELECT * FROM asks ORDER BY id DESC LIMIT 1")
        for verb in ("yes", "sure")[:presses]:
            ask = self.store.one("SELECT * FROM asks WHERE id=?", ask["id"])
            self.desk.press(verb, ask["sure" if verb == "sure" else "token"], ask["fingerprint"][:8])
        while await self.desk.step():
            pass
        ask = self.store.one("SELECT * FROM asks WHERE id=?", ask["id"])
        self.desk.stop_job(job["id"])
        return ask


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(versions, "WAITS", (0.001, 0.001, 0))
    return lambda go: asyncio.run(asyncio.wait_for(go(World(tmp_path)), 30))


# ---------- what it finds ----------
def test_a_good_image_gets_no_word(world):
    async def go(w):
        w.app("you/site")
        w.runs("you/site", w.hub.put("you/site"), tag=":1.0.0")
        w.runs("someone/else", tag=":latest")       # not the user's own
        w.runs("ghcr.io/you/site", tag=":latest")   # another place
        text = await w.images.look({})
        assert text == ("the user's own images on Docker Hub that run on the server: you/site\n\nNothing has to be better.\n\n"
                        "The server runs the newest one that is on Docker Hub of: you/site")
        assert not [a for a in w.hub.asked if "else" in a[2]] and not await w.round(SUNDAY + DAY)
    world(go)


@pytest.mark.parametrize("about, kind, words", [
    ({"tags": ("latest",)}, "no-number", ["site has no version numbers", "no way back", "Docker image you/site a version number such as 1.0.0"]),
    ({"tags": ("latest", "sha-1a2b3c4", "main")}, "no-number", ["no version numbers"]),
    ({"days": 200}, "old", ["last built on 17 June 2026", "Build my Docker image you/site again"]),
    ({"user": ""}, "administrator", ["runs as administrator", "not as root"]),
    ({"user": "root"}, "administrator", ["administrator"]),
    ({"user": "0:0"}, "administrator", ["administrator"]),
    ({"check": None}, "no-health-check", ["has no health check", "Add a health check"]),
    ({"check": {"Test": ["NONE"]}}, "no-health-check", ["has no health check"]),
    ({"mb": 812}, "big", ["812 MB", "smaller"]),
    ({"mb": 150, "steps": ("CMD [\"nginx\" \"-g\" \"daemon off;\"]",)}, "big", ["150 MB"]),
    ({"env": ("DB_PASSWORD=hunter2-hunter2",)}, "secret", ["password or key: DB_PASSWORD.", "never write it down", "make a new one"])])
def test_each_fault_is_found_and_nothing_else(world, about, kind, words):
    async def go(w):
        w.app("you/site", **{"tags": ("latest", "1.0.0")} | about)
        if "1.0.0" in about.get("tags", ("1.0.0",)):
            w.runs("you/site", w.hub.tags["you/site"].values(), tag=":1.0.0", days=about.get("days", 10))
        text = await w.images.look({})
        assert [k for k in KINDS if f"[{k}]" in text] == [kind] and all(word in text for word in words), text
        assert "hunter2" not in text and (kind in ("not-live", "use-number") or "For Claude: “" in text)
    world(go)


@pytest.mark.parametrize("about", [{"mb": 390}, {"mb": 110, "steps": ("FROM nginx",)}, {"days": 170}, {"user": "1000"}, {"user": "node:node"},
                                   {"env": ("GPG_KEY=7169605F62C751356D054A26A821E680E5FA6305", "TOKEN_URL=https://a.test", "TOKEN=")}])
def test_what_is_fine_stays_unmentioned(world, about):
    async def go(w):
        w.app("you/site", **about)
        w.runs("you/site", w.hub.tags["you/site"].values(), tag=":1.0.0", days=about.get("days", 10))
        assert "Nothing has to be better." in await w.images.look({})
    world(go)


def test_a_check_or_a_user_from_the_apps_setup_counts(world):
    async def go(w):
        prints = w.hub.put("you/site", user="", check=None)
        w.runs("you/site", prints, tag=":1.0.0", user="1000:1000", check="yes")
        assert "Nothing has to be better." in await w.images.look({})
        w.runs("you/site", prints, tag=":1.0.0", user="root", check="no")
        text = await w.images.look({})
        assert "[administrator]" in text and "[no-health-check]" in text
    world(go)


@pytest.mark.parametrize("setting", ["API_KEY=abcdef123456", "stripeSecretKey=abcdef", "JWT_SECRET=x9x9x9", "MYSQL_ROOT_PASSWORD=1234", "OPENAI_APIKEY=abc123",
                                     "DATABASE_URL=postgres://me:hunter2@db/x", "HARMLESS=ghp_abcdefghijklmnop1234", "VITE_OPENAI=sk-abcdefghijklmnop",
                                     "VITE_ADMIN_PASSWORD=hunter2", "AUTH_TOKEN=abc123"])
def test_a_password_or_key_is_named_wherever_it_is_built_in(setting):
    name, _, value = setting.partition("=")
    for about in ({"config": {"Env": [setting]}}, {"history": [{"created_by": f"ENV {setting}"}]}, {"history": [{"created_by": f"ARG {setting}"}]},
                  {"history": [{"created_by": f"|2 A=1 {setting} /bin/sh -c npm ci"}]}, {"history": [{"created_by": f"RUN /bin/sh -c {name}='{value}' npm ci"}]}):
        assert leaks(about) == [name], about
    assert value not in str(leaks({"config": {"Env": [setting]}}))


@pytest.mark.parametrize("setting", ["PATH=/usr/bin", "GPG_KEY=ABCDEF0123456789", "NEXT_PUBLIC_API_KEY=abc", "VITE_FIREBASE_API_KEY=AIzaSyA-abcdefghijklmnop", "TOKEN_TTL=3600",
                                     "PASSWORD_FILE=/run/secrets/x", "SECRET=", "API_KEY=$API_KEY", "API_KEY=${KEY}", "API_KEY=your-api-key", "JWT_SECRET=dummy-for-build",
                                     "SECRET_KEY=change_me", "USE_TOKEN=true", "KEYBOARD=us", "PASSENGER=abc", "TOKENIZERS_PARALLELISM=false", "MONKEY=abc",
                                     "SITE=https://a.test/x@y", "NODE_VERSION=22.1.0", "PWD=/app"])
def test_what_is_no_password_is_no_alarm(setting):
    assert leaks({"config": {"Env": [setting]}, "history": [{"created_by": f"ENV {setting}"}]}) == []


def test_a_key_in_a_command_or_label_has_no_name_but_is_found():
    assert leaks({"history": [{"created_by": "RUN git clone https://me:hunter2@github.test/x"}]}) == ["one of its build steps"]
    assert leaks({"config": {"Labels": {"x": "-----BEGIN RSA PRIVATE KEY-----"}}}) == ["one of its build steps"]
    assert leaks({}) == leaks({"config": None, "history": None}) == leaks({"config": {"Env": ["odd"], "Labels": None}}) == []


# ---------- is the newest one live? ----------
def test_a_version_that_was_published_but_isnt_live_is_told_each_time(world):
    async def go(w):
        old = w.hub.put("you/site", days=40)
        w.runs("you/site", old[:1], days=40)
        assert "[not-live]" not in await w.images.look({})
        w.runs("you/site", old[1:], days=40)   # the server can know it by the other fingerprint, too
        assert "[not-live]" not in await w.images.look({})
        w.hub.put("you/site", days=3)
        text = await w.images.look({})
        assert "Your server runs the one from 24 November 2026 of site, and on Docker Hub there is the one from 31 December 2026." in text
        await w.round()
        assert "31 December" in (await w.round(SUNDAY + HOUR))[0]
        assert not await w.round(SUNDAY + 8 * DAY)                 # not again
        w.hub.put("you/site", days=-8)
        assert "11 January" in (await w.round(SUNDAY + 15 * DAY))[0]
    world(go)


def test_without_a_fingerprint_only_a_later_day_counts(world):
    async def go(w):
        w.hub.put("you/site", days=10)
        unclear = "I can't tell whether the server runs the newest one of: you/site"
        w.runs("you/site", None, days=10)
        text = await w.images.look({})
        assert "[not-live]" not in text and unclear in text and "The server runs the newest" not in text
        w.runs("you/site", None, days=11)
        text = await w.images.look({})
        assert "[not-live]" in text and "newest one" not in text
        w.runs("you/site", ["sha256:" + "a" * 64], days=9)   # built at home and never published: it's newer than the one there
        text = await w.images.look({})
        assert "[not-live]" not in text and unclear in text and "The server runs the newest" not in text
        w.rows["you/site"] = "site | you/site:latest | none | none | - | no"   # the server knows nothing about it
        text = await w.images.look({})
        assert "[not-live]" not in text and unclear in text and "The server runs the newest" not in text
    world(go)


def test_with_numbers_the_next_step_is_said(world):
    async def go(w):
        w.app("you/site", tags=("latest", "1.9.0", "1.10.0"))
        assert "site has version numbers now, the newest is 1.10.0, but your server runs 'latest'." in await w.images.look({})
        w.runs("you/site", tag=":1.9.0")
        assert "Your server runs 1.9.0 of site, and on Docker Hub there is 1.10.0." in await w.images.look({})
        w.apps = {"site": {"image": "you/site", "may": ["restart", "update"]}}   # Friday asks about that one on Saturdays
        text = await w.images.look({})
        assert "Nothing has to be better." in text and "the newest one" not in text and not await w.round(SUNDAY + HOUR)
        assert "There's a newer you/site on Docker Hub, 1.10.0, and the server runs 1.9.0. The user is asked about it on a Saturday" in text
        w.can = False
        assert "1.10.0" in await w.images.look({})
    world(go)


def test_several_images_with_the_same_fault_are_one_thing(world):
    async def go(w):
        for name in ("you/a", "you/b", "you/c"):
            w.app(name, tags=("latest",))
        w.app("you/b", tags=("latest",), check=None)
        w.runs("you/a", w.hub.put("you/a", tags=("test",)), tag=":test", container="you/a-test")
        text, = await w.round() or await w.round(SUNDAY + HOUR)
        assert text.startswith("🐳 Friday: 2 things about your Docker images.\n\n1. a, a:test, b and c have no version numbers on Docker Hub")
        assert "Give my Docker images you/a, you/a:test, you/b and you/c a version number" in text and "2. b has no health check" in text
        assert text.endswith("tell Kaira, and I won't mention it again.") and "[" not in text
    world(go)


# ---------- when the user hears of it ----------
def test_once_a_week_and_only_what_is_new_or_worse(world):
    async def go(w):
        w.app("you/site", tags=("latest",), days=180, mb=450)
        assert not await w.round(SUNDAY + 9 * 60)             # Sunday at 8:59
        first, = await w.round(SUNDAY + 3 * HOUR)
        assert "no version numbers" in first and "450 MB" in first and "last built" not in first
        w.start()                                             # a restart changes nothing
        second, = await w.round(SUNDAY + 8 * DAY)             # by now it's half a year old
        assert "last built" in second and "450" not in second and "numbers" not in second
        w.app("you/site", tags=("latest",), days=1, mb=700)   # new, but bigger
        third, = await w.round(SUNDAY + 15 * DAY)
        assert "700 MB" in third and "last built" not in third
        w.app("you/site", tags=("latest", "1.0.0"), days=1, mb=50)
        fourth, = await w.round(SUNDAY + 22 * DAY)
        assert "Put the number" in fourth
        w.hub.tags["you/site"].pop("1.0.0")                   # the numbers are gone again, and that's news
        fifth, = await w.round(SUNDAY + 29 * DAY)
        assert "no version numbers" in fifth
        assert not await w.round(SUNDAY + 60 * DAY)
    world(go)


def test_no_message_at_a_bad_time(world):
    async def go(w):
        w.app("you/site", tags=("latest",))
        await w.round()
        w.store.set("hold", True)
        assert not await w.round(SUNDAY + 2 * HOUR)
        w.store.set("hold", False)
        w.store.set("telegram", "gone")
        assert not await w.round(SUNDAY + 3 * HOUR) and not w.hub.asked
        w.store.set("telegram", "connected")
        assert len(await w.round(SUNDAY + 4 * HOUR)) == 1
        w.now = SUNDAY + 10 * DAY                             # the PC was off for the whole weekend
        w.app("you/two", check=None, tags=("latest",))
        assert not await w.round()
        assert "two" in (await w.round(SUNDAY + 15 * DAY))[0]
    world(go)


def test_fine_as_it_is_means_never_again(world):
    async def go(w):
        w.app("you/site", tags=("latest",), check=None)
        w.app("you/two", tags=("latest",))
        ask = await w.quiet(what="no-number", image="site")
        assert ask["state"] == "done" and ask["title"] == "stop telling you about this" and ask["details"].startswith("site has no version numbers")
        assert ask["result"] == "OK, you won't hear of it again."
        text, = await w.round() or await w.round(SUNDAY + HOUR)
        assert "1. two has no version numbers" in text and "site has no health check" in text
        shown = await w.images.look({})                       # but it isn't hidden from a question
        assert "the user said that this is fine as it is: site has no version numbers" in shown
        w.start()
        assert not await w.round(SUNDAY + 30 * DAY)
        action = w.images.actions[0]
        w.app("you/three", tags=("latest",))
        assert (await action.exact({"what": "no-number", "image": "you/two, three"}))["keys"] == ["you/three no-number", "you/two no-number"]
        assert len((await action.exact({"what": "no-number", "image": ""}))["keys"]) == 2
        with pytest.raises(Refused, match="nothing in 'my-images' about four"):
            await action.exact({"what": "no-number", "image": "two and four"})
        with pytest.raises(Refused, match="nothing like that"):
            await w.images.actions[0].exact({"what": "no-number", "image": "you/site"})
        for wrong in ({"what": "everything"}, {}, {"what": "old", "image": ""}):
            with pytest.raises(Refused):
                await w.images.actions[0].exact(w.images.actions[0].clean(wrong))
    world(go)


def test_a_password_needs_two_presses_and_a_new_one_is_news_again(world):
    async def go(w):
        env = ["API_KEY=abc123abc123"]
        w.app("you/site", env=env)
        w.runs("you/site", w.hub.tags["you/site"].values(), tag=":1.0.0")
        assert (await w.quiet(what="secret"))["state"] == "waiting"      # one press isn't enough
        assert (await w.quiet(presses=2, what="secret"))["state"] == "done"
        assert not await w.round(SUNDAY + HOUR)
        w.app("you/site", env=[*env, "DB_PASSWORD=hunter2"])
        w.runs("you/site", w.hub.tags["you/site"].values(), tag=":1.0.0")
        text, = await w.round(SUNDAY + 8 * DAY)
        assert "DB_PASSWORD" in text and "API_KEY" not in text and "hunter2" not in text + str(w.store.all("SELECT * FROM kv"))
    world(go)


# ---------- when Docker Hub can't tell ----------
def test_it_tries_again_an_hour_later_and_then_tells_the_rest(world):
    async def go(w):
        w.app("you/site", tags=("latest",))
        w.app("you/two", tags=("latest",))
        w.hub.wrong = lambda r: httpx2.Response(503) if "you/two" in r.url.path else None
        assert not await w.round() and not await w.round(SUNDAY + 2 * HOUR)
        assert "Docker Hub can't tell right now about: you/two" in await w.images.look({})
        text, = await w.round(SUNDAY + 3 * HOUR)
        assert "site has no" in text and "two" not in text
        w.hub.wrong = None
        assert "two has no" in (await w.round(SUNDAY + 8 * DAY))[0]
    world(go)


MANY, AWAY, OK = httpx2.Response(429), httpx2.ConnectError("away"), None


@pytest.mark.parametrize("how", [(MANY, AWAY), (AWAY, httpx2.Response(502)), (OK, MANY), (OK, AWAY, OK, httpx2.Response(503)), (OK, OK, MANY, MANY)])
def test_too_many_questions_or_a_broken_line_are_tried_again_at_once(world, how):
    """Every second one can be the question for the pass."""
    async def go(w):
        w.app("you/site", tags=("latest",))
        fails = iter(how)

        def wrong(_):
            if isinstance(one := next(fails, None), Exception):
                raise one
            return one
        w.hub.wrong = wrong
        assert "[no-number]" in await w.images.look({})
    world(go)


@pytest.mark.parametrize("answer", [{"json": []}, {"json": {"tags": None}}, {"text": "<html>"}, {"json": {"manifests": []}}, {"json": {"manifests": [{}]}}])
def test_a_strange_answer_breaks_nothing(world, answer):
    async def go(w):
        w.app("you/site", tags=("latest",))
        w.app("you/two", tags=("latest",))
        w.hub.wrong = lambda r: httpx2.Response(200, **answer) if "you/two" in r.url.path else None
        text = await w.images.look({})
        assert "site has no version numbers" in text and ("about: you/two" in text or "about two" in text or "nothing about you/two" in text)
    world(go)


def test_asking_often_costs_no_downloads(world):
    async def go(w):
        w.app("you/site", tags=("latest",))
        first = await w.images.look({})
        assert len(w.hub.reads()) == 2
        assert await w.images.look({}) == first and len(w.hub.reads()) == 2
        w.app("you/site", tags=("latest",), check=None)   # something new is seen at once
        assert "[no-health-check]" in await w.images.look({}) and len(w.hub.reads()) == 4
    world(go)


# ---------- private images ----------
def test_a_private_image_is_said_once_and_the_key_opens_it(world):
    async def go(w):
        w.app("you/site", tags=("latest",))
        w.hub.private.add("you/site")
        assert "Docker Hub shows me nothing about you/site" in await w.images.look({})
        text, = await w.round() or await w.round(SUNDAY + HOUR)
        assert text.startswith("🐳 Friday:\n\nDocker Hub shows me nothing about you/site.") and "Claude for the command" in text
        assert not await w.round(SUNDAY + 8 * DAY)
        w.login = ("you", KEY)
        w.hub.asked.clear()
        assert "no version numbers" in (await w.round(SUNDAY + 15 * DAY))[0]
        given = {host for _, host, _, said in w.hub.asked if "Basic" in said}
        assert given == {"auth.docker.io"} and KEY not in str(w.store.all("SELECT * FROM kv"))
    world(go)


def test_the_key_goes_to_docker_hub_only():
    asked = []

    def answer(request):
        asked.append((request.url.host, request.headers.get("Authorization", "")))
        if request.url.host in ("ghcr.io", "registry-1.docker.io") and "Authorization" not in request.headers:
            return httpx2.Response(401, headers={"WWW-Authenticate": 'Bearer realm="https://passes.test/token",service="s"'})
        return httpx2.Response(200, json={"token": "t", "tags": []})
    places = Versions(httpx2.MockTransport(answer), lambda: ("you", KEY))
    for image in ("ghcr.io/you/site", "you/site"):   # another place, and a wrong address for the passes
        asyncio.run(places.newer(image, "1.0.0"))
    assert asked and not [a for a in asked if "Basic" in a[1]]


def test_the_saved_key_is_read_or_there_is_none(tmp_path):
    assert read_login(tmp_path / "hub.json") is None
    for text in ("", "[]", "{}", '{"user": "you"}'):
        (tmp_path / "hub.json").write_text(text)
        assert read_login(tmp_path / "hub.json") is None
    (tmp_path / "hub.json").write_text(json.dumps({"user": "you", "token": KEY}))
    assert read_login(tmp_path / "hub.json") == ("you", KEY)


# ---------- when it's off ----------
def test_without_names_on_the_servers_list_it_is_off(world):
    async def go(w):
        w.app("you/site", tags=("latest",))
        w.mine = []
        assert not await w.round(SUNDAY + DAY) and not w.hub.asked
        with pytest.raises(Refused, match="doesn't say which images"):
            await w.images.look({})
        w.mine, w.script = ["you"], False   # the look script on the server is older
        assert not await w.round(SUNDAY + 8 * DAY) and not w.hub.asked
        with pytest.raises(Refused, match="can't tell yet"):
            await w.images.look({})
    world(go)


def test_every_kind_has_words_and_something_to_do():
    from images import Thing
    about = {"name": "X", "new": "2", "old": "1", "number": "1.0.0", "tag": "latest", "made": "today", "size": 1}
    for many in (["you/a"], ["you/a", "you/b"]):
        said = in_words([Thing("secret X" if k == "secret" else k, n, 1, about) for k in KINDS for n in many])
        assert [k for k, *_ in said] == list(KINDS) and all(wrong and (claude or you) for _, wrong, claude, you in said)
