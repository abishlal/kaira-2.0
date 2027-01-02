"""Movies for Jellyfin on the second server: the link that the user sends, what is behind it, loading it, and what comes after that.

A link goes its own way. The desk takes it out of what the user wrote, before anybody reads that, and puts a number in its place, such as
"[link 3: example.com, Night.Train.2019.mkv]". So a key inside the link is never shown, never goes to Claude, and arrives whole. And only what the user
sent can be loaded: an agent can name a number, but never an address that it read somewhere. When the movie is there, the link is deleted.

What is behind it is checked twice: here before the question, and on the second server while it's loaded (server/link.py and server/movie.py).
"""

import asyncio
import json
import logging
import re
import secrets
import time

import link
from actions import Action, ActionFailed, Card, NotNeeded, Refused, StillBusy, clean_text
from second import NO_DISK, Second, TurnOff, gigabytes

log = logging.getLogger("desk.movies")

LINK = re.compile(r"(?:https?://|magnet:\?)[^\s<>\"“”]+", re.I)
END = ".,;:!?'…"       # after a link, this belongs to the sentence
KEPT_S = 7 * 24 * 3600  # a link that nobody used
FRESH_S = 10 * 60       # so long, what was found behind it still holds
LOOK_EVERY_S = 5        # while it's being loaded
OFF_S = 10 * 60         # so long the second server may be away in the middle
ROUND_S = 3
LATER_S = 60            # until a question that couldn't be asked is tried again
HABIT = (4, 3)          # of the last four answers, three were the same
NAME = re.compile(r"[^\w .,()&'!+-]|_")


class Movies:
    def __init__(self, second: Second, look=link.look):
        self.second, self._look, self.desk, self.store = second, look, None, None
        self._looked: dict[str, float] = {}
        self._away: dict[str, float] = {}
        self._later: dict[int, float] = {}   # a question that couldn't be asked yet
        self.looks = {"link": self.look}
        self.actions = [Load(self), StopLoading(self), Keep(self), After(self)]

    def belongs_to(self, desk) -> None:
        self.desk, self.store = desk, desk.store

    # ---------- links ----------
    def take_out(self, text: str, forwarded: bool = False) -> str:
        """What the user wrote, with a number for each link in it."""
        self.store.forget_links(self.desk.clock() - KEPT_S)

        def one(found) -> str:
            url, rest = found[0], ""
            while url and (url[-1] in END or url[-1] in ")]" and url.count("[" if url[-1] == "]" else "(") < url.count(url[-1])):
                url, rest = url[:-1], url[-1] + rest
            site, file = self._name(url)
            n = self.store.insert("links", url=url, site=site, file=file, forwarded=int(forwarded), created=self.desk.clock(), key=secrets.token_hex(6))
            return f"[link {n}: {', '.join(filter(None, (site, file)))}]{rest}"
        return LINK.sub(one, text)

    @staticmethod
    def _name(url: str) -> tuple[str, str]:
        if url.lower().startswith("magnet:"):
            return "a torrent", ""
        try:
            parts = link._parts(url)
        except link.Refused:
            return "not a complete link", ""
        return clean_text(parts.hostname, 80), clean_text(link._file_name("", url), 80) if parts.path.strip("/") else ""

    def get(self, n: int) -> dict:
        found = self.store.one("SELECT * FROM links WHERE id=?", n)
        if not found:
            raise Refused("There's no link with this number. Only a link that the user sent to Kaira has one.")
        return found

    async def behind(self, n: int) -> dict:
        """What is there, as far as the site says it and the first bytes show it."""
        row = self.get(n)
        if not row["url"]:
            raise Refused(f"Link {n} was used already or is too old, so I don't have it any more. The user has to send it again.")
        if row["url"].lower().startswith("magnet:"):
            raise Refused("That's a torrent, and those don't work yet. Only a link to the file itself does.")
        if row["found"] and self.desk.clock() - row["looked"] < FRESH_S:
            return json.loads(row["found"])
        try:
            found = await asyncio.to_thread(self._look, row["url"])
        except link.Refused as e:
            raise Refused(f"The link doesn't work: {clean_text(e, 300)}.") from None
        found |= {"site": clean_text(found["site"], 80), "file": clean_text(found["file"], 80)}
        self.store.update("links", n, found=json.dumps(found), looked=self.desk.clock())
        return found

    async def look(self, params: dict) -> str:
        try:
            n = int(str(params.get("name") or "").strip().removeprefix("link").strip())
        except ValueError:
            raise Refused("`link` needs the number of the link as its name.") from None
        row = self.get(n)
        sent = f"link {n}{', which was in a message that the user only forwarded' if row['forwarded'] else ''}: {row['site']}, {row['file'] or 'no file name'}"
        found = await self.behind(n)
        size = gigabytes(found["size"]) if found["size"] is not None else "the site doesn't say how big"
        return f"{sent}\nbehind it: {found['what']}, {size}, from {found['site']}, file name {found['file']}\n" + (
            "that's a kind of video, so it can be loaded" if found["video"] else "that's no video file, so it can't be loaded")

    # ---------- what comes after a movie ----------
    async def run(self) -> None:
        while True:
            try:
                await self.round()
            except Exception:
                log.exception("a round for the movies failed")
            await asyncio.sleep(ROUND_S)

    async def round(self) -> None:
        """One question after a movie. It's asked once, also if the desk was off in between."""
        for row in self.store.all("SELECT * FROM links WHERE next IN ('ready', 'short')"):
            if not (change := self._change(row)) or change["state"] == "doing" or time.monotonic() < self._later.get(row["id"], 0):
                continue
            if row["next"] == "ready" and self._goes_off_anyway(change):
                self.store.update("links", row["id"], next="")
                continue
            try:
                await self.desk.offer(f"{row['next']}-{row['key']}", "friday", "after_movie" if row["next"] == "ready" else "keep_movie", {"link": row["id"]},
                                      f"{row['movie']} is {'ready' if row['next'] == 'ready' else 'very short'}", "")
            except NotNeeded:
                pass   # it's off already
            except Refused as e:   # not now, for example because the backup runs
                log.info("no question after a movie yet: %s", e)
                self._later[row["id"]] = time.monotonic() + LATER_S
                continue
            self.store.update("links", row["id"], next="asked")
        for ask in self.store.all("SELECT * FROM asks WHERE action='keep_movie' AND state IN ('refused', 'expired', 'stopped')"):
            row = self.get(json.loads(ask["params"])["link"])
            if row["next"] == "asked" and (await self._ask("drop", row)).get("ok"):
                self.store.update("links", row["id"], next="dropped")

    def _change(self, row: dict) -> dict | None:
        return self.store.one("SELECT * FROM changes WHERE action='load_movie' AND params LIKE ? ORDER BY at DESC LIMIT 1", f'%"link":{row["id"]},%')

    def _goes_off_anyway(self, change: dict) -> bool:
        return any(s["action"] == "turn_off" and s["state"] in ("todo", "asking", "doing", "done") for s in self.desk.plans.steps(change["ask"]))

    def habit(self, at: float) -> str:
        """What they mostly choose after a movie on such a day. It only says so: the choice stays theirs."""
        def weekend(t: float) -> bool:
            return time.localtime(t).tm_wday >= 5
        last = [a["state"] != "refused" for a in self.store.all("SELECT state, decided, created FROM asks WHERE action='after_movie' AND state IN ('refused', 'done', 'failed') "
                                                                "ORDER BY id DESC LIMIT 40") if weekend(a["created"]) == weekend(at)][:HABIT[0]]
        day = "at the weekend" if weekend(at) else "on weekdays"
        for choice, words in ((True, "turn it off"), (False, "leave it on")):
            if last.count(choice) >= HABIT[1]:
                return f" You mostly {words} {day}."
        return ""

    async def _ask(self, do: str, row: dict, **more) -> dict:
        return await self.second.ask(do=do, key=row["key"], **more)


class _Movie(Action):
    at = "second"
    lane = "movie"   # it can take hours, and a restart on the other server need not wait for it

    def __init__(self, movies: Movies):
        self.movies = movies

    def clean(self, params):
        try:
            return {"link": int(params.get("link"))}
        except (TypeError, ValueError):
            raise Refused("'link' has to be the number of a link that the user sent.") from None

    async def before(self, params, will_be=None):
        return {}


class Load(_Movie):
    name = "load_movie"

    def clean(self, params):
        name = " ".join(NAME.sub(" ", clean_text(params.get("name"), 120)).split()).strip(". ")
        named = re.fullmatch(r"(.*?)\s*\((\d{4})\)", name)
        year = str(params.get("year") or (named[2] if named else "")).strip()
        name = (named[1] if named else name)[:80].strip()
        if not name:
            raise Refused("'name' has to be the name of the movie.")
        if year and not re.fullmatch(r"(19|20)\d\d", year):
            raise Refused("'year' has to be a year such as 2019. Leave it out if you don't know it.")
        return super().clean(params) | {"name": f"{name} ({year})" if year else name}

    async def exact(self, params):
        found = await self.movies.behind(params["link"])
        if not found["video"]:
            raise Refused(f"Behind this link is {found['what']}, so there's no movie to load. It has to be the link to the file itself.")
        return params | {k: found[k] for k in ("site", "file", "size", "what")}

    async def before(self, params, will_be=None):
        s = await self.movies.second.status()
        if s["busy"]:
            raise Refused(s["busy"])
        if not s["on"]:
            if (will_be or {}).get("state") in ("on", "?"):
                return {}
            raise Refused("The second server is off. Ask for two steps: first `wake`, then this one.")
        if s.get("backup"):
            raise Refused("The backup, or a test of it, is running on the second server right now. Ask me again when it's done.")
        if s.get("disk") is False:
            raise Refused(f"The second server is on, but {NO_DISK}.")
        if "free" in s and (s["free"] - s["keep_free"]) / 2 < (params["size"] or 0):
            raise Refused(f"There isn't enough space: {gigabytes(s['free'])} are free on the second server, and {gigabytes(s['keep_free'])} of it stay free"
                          f"{' for the backups' if s['backups_here'] else ''}. The movie needs {gigabytes(2 * params['size'])} while it's checked.")
        return {}

    def card(self, params, before):
        size = gigabytes(params["size"]) if params["size"] is not None else "the site doesn't say how big it is, so I stop before too little space is left"
        row = self.movies.get(params["link"])
        given = " It's from a message that you forwarded." if row["forwarded"] else ""
        site = params["site"] if params["site"] == row["site"] else f"{row['site']}, which sends on to {params['site']}"   # the user knows only the first one
        return Card(f"load “{params['name']}” into Jellyfin", f"{size}, from {site}, file name {params['file']}. I check that it's really a movie, and keep nothing else from that file.{given}".rstrip("."),
                    "I delete what I loaded, and tell you")

    async def do(self, params, key):
        row = self.movies.get(params["link"])
        if not row["url"]:
            raise ActionFailed("I don't have this link any more. Send it again.")
        self.movies.store.update("links", row["id"], movie=params["name"], next="")
        if (await self._tell("load", row, url=row["url"], name=params["name"], size=params["size"]))["state"] == "off":
            raise ActionFailed("The second server is off, so nothing was loaded.")
        raise StillBusy

    async def _tell(self, do: str, row: dict, **more) -> dict:
        try:
            return await self.movies._ask(do, row, **more)
        except Refused as e:
            raise ActionFailed(f"Nothing was loaded. {e}") from None

    def stop(self, params):
        self.movies.store.update("links", params["link"], next="stop")
        return True

    async def check(self, params, before, key):
        m, row = self.movies, self.movies.get(params["link"])
        if row["next"] == "stopped":
            raise ActionFailed("You stopped it, so nothing of it is left.")
        if row["next"] != "stop" and time.monotonic() - m._looked.get(key, 0) < LOOK_EVERY_S:
            raise StillBusy
        m._looked[key] = time.monotonic()
        s = await m._ask("loading", row)
        if s["state"] == "off":
            if time.monotonic() - m._away.setdefault(key, time.monotonic()) < OFF_S:
                raise StillBusy
            raise ActionFailed(f"{clean_text(s.get('text') or 'The second server went off before the movie was there.', 200)} What I have of it stays for a week. "
                               "Ask me for it again, and it goes on from there.")
        m._away.pop(key, None)
        if row["next"] == "stop" and s["state"] != "done":   # if it's there already, it stays
            await m._ask("drop", row)
            m.store.update("links", row["id"], next="stopped", url="")
            raise ActionFailed("You stopped it, so nothing of it is left.")
        if s["state"] == "none":
            return False   # it never got there
        if s["state"] == "busy":
            raise StillBusy
        if s["state"] == "failed":
            await m._ask("drop", row)
            raise ActionFailed(clean_text(s["text"], 400))
        m.store.update("links", row["id"], url="", about=json.dumps({k: s.get(k, 0) for k in ("seconds", "height", "width", "lost")} | {"shown": s.get("shown", False)}),
                       next="ready" if s["state"] == "done" else "short")
        return _is_ready(m.get(row["id"])) if s["state"] == "done" else f"{params['name']} is loaded, but it's only {_length(s['seconds'])} long. So I ask you first whether you want it."


class StopLoading(_Movie):
    name, lane = "stop_movie", "second"

    def clean(self, params):
        return {}

    def _now(self) -> dict | None:
        found = self.movies.store.one("SELECT params FROM changes WHERE action='load_movie' AND state='doing' ORDER BY at DESC LIMIT 1")
        return found and self.movies.get(json.loads(found["params"])["link"])

    async def before(self, params, will_be=None):
        if not (row := self._now()):
            raise NotNeeded("No movie is being loaded right now.")
        return {"link": row["id"]}

    def card(self, params, before):
        return Card(f"stop loading “{self.movies.get(before['link'])['movie']}”", "what is there of it is deleted", "I tell you at once")

    async def do(self, params, key):
        if not (row := self._now()):
            return "It was over already."
        self.movies.store.update("links", row["id"], next="stopped", url="")
        try:
            await self.movies._ask("drop", row)
        except Refused as e:
            raise ActionFailed(f"I couldn't stop it there: {e}") from None
        return "It's stopped, and nothing of it is left."

    async def check(self, params, before, key):
        return self.movies.get(before["link"])["next"] == "stopped"


class Keep(Load):
    """Only the desk asks this, after a movie that is very short. Without a yes it's deleted."""
    name = "keep_movie"

    def clean(self, params):
        return _Movie.clean(self, params)

    async def exact(self, params):
        return params

    async def before(self, params, will_be=None):
        return {}

    def card(self, params, before):
        row = self.movies.get(params["link"])
        return Card(f"put {row['movie']} into Jellyfin", "Do you want it in Jellyfin anyway? Without your answer I delete it", "I tell you at once",
                    head=f"🎬 {row['movie']} is loaded, but it's only {_length(json.loads(row['about'])['seconds'])} long.", yes="Keep it", no="Delete it")

    async def do(self, params, key):
        row = self.movies.get(params["link"])
        if (await self._tell("keep", row))["state"] == "off":
            raise ActionFailed("The second server is off. Ask me again when it's on.")
        raise StillBusy

    async def check(self, params, before, key):
        return await super().check(params | {"name": self.movies.get(params["link"])["movie"]}, before, key)


class After(TurnOff):
    """Only the desk asks this, when a movie is ready: leave the second server on, or turn it off? The press is the yes, and there's no second
    question, except if somebody is watching."""
    name = "after_movie"

    def __init__(self, movies: Movies):
        super().__init__(movies.second)
        self.movies = movies

    clean = _Movie.clean

    def card(self, params, before):
        row = self.movies.get(params["link"])
        card = super().card({}, before)
        return Card(card.title, f"Leave the second server on, or turn it off? Without your answer it stays on.{self.movies.habit(row['looked'])}", card.fallback, card.details, card.risky,
                    head=f"🎬 {_is_ready(row)}", yes="Turn it off", no="Leave it on")


def _is_ready(row: dict) -> str:
    about = json.loads(row["about"])
    quality = next((words for least, words in ((3000, "4K"), (1800, "full HD"), (1200, "HD")) if about["width"] >= least), f"not in HD, {about['height']} lines")
    return f"{row['movie']} is {'ready in Jellyfin' if about['shown'] else 'on the second server, but Jellyfin does not show it yet'}. {_length(about['seconds']).capitalize()}, {quality}." + (
        " Its subtitles are of a kind that doesn't fit, so they aren't there." if about.get("lost") else "")


def _length(seconds: float) -> str:
    hours, minutes = divmod(round(seconds / 60), 60)
    return " ".join(f"{n} {word}{'s' if n != 1 else ''}" for n, word in ((hours, "hour"), (minutes, "minute")) if n) or "less than a minute"
