"""Changes on the user's server: restart, stop, start or update one app, put the version from before its last update back, or remove what
updates left behind. Each one only after their Yes.

The desk itself can't touch the server. It asks a small program there (server/hands.py), through a socket file. That program
knows only these six words and only the apps on its own list, which nobody can change from here. The facts on the question to the
user come from it, too.
"""

import asyncio
import json
import re
import secrets
import time

from actions import Action, ActionFailed, Card, NotNeeded, Refused, StillBusy, answer_text
from news import News
from store import Store
from updates import whats_new
from versions import Versions, big_step, is_newer
from watch import Unreadable, judge_backup

QUICK_S = 45      # for an answer that changes nothing
AT_ONCE_S = 20    # most changes are done by then. Longer ones go on, and the desk does other things in the meantime
LONGEST_S = 45 * 60
NO_KEY = "There's no key for Portainer on the server yet, so I can't update an app."
AROUND = {"the", "my", "our", "app", "site", "website"}   # words that people put around an app's name


class Hands:
    def __init__(self, path: str, store: Store, versions: Versions | None = None, eyes=None):
        self._path, self._eyes, self.versions = path, eyes, versions or Versions()
        if not (mark := store.get("hands")):   # so the numbers of another desk can't be mixed up with ours
            store.set("hands", mark := secrets.token_hex(4))
        self._mark = mark
        self._under_way: dict[str, asyncio.Task] = {}
        self.looks = {"apps": self.look_apps, "news": News(self).look}
        self.actions = [Restart(self), Stop(self), Start(self), Update(self), GoBack(self), Tidy(self)]

    # ---------- talking to the program on the server ----------
    async def _ask(self, limit: float, **request) -> dict:
        """Refused: nothing happened. Any other error leaves that open."""
        async with asyncio.timeout(limit):
            reader, writer = await asyncio.open_unix_connection(self._path, limit=2 ** 20)
            try:
                writer.write(json.dumps(request).encode() + b"\n")
                await writer.drain()
                answer = json.loads(await reader.readline() or b"null")
            finally:
                writer.close()
        if not isinstance(answer, dict):
            raise ConnectionError("the server gave no answer")
        if "error" in answer:
            raise Refused(answer_text(answer["error"], 500))
        return answer

    async def look(self, **request) -> dict:
        try:
            return await self._ask(QUICK_S, **request)
        except (OSError, ValueError, TimeoutError):
            raise Refused("The server can't be reached for changes right now.") from None

    async def all(self, updates: bool = False) -> dict[str, dict]:
        """Every app on the server's list, as it is now. `updates`: only if one could be updated at all."""
        answer = await self.look(do="apps")
        if updates and (answer["busy"] or not answer["can_update"]):
            raise Refused(answer["busy"] or NO_KEY)
        return answer["apps"]

    async def app(self, name: str) -> tuple[str, dict]:
        """The app with exactly this name. The user can have another one that is called nearly the same."""
        apps = await self.all()
        said = _plain(name)
        for fits in (lambda k, a: said in (_plain(k), _plain(a["name"])),
                     lambda k, a: said in [_plain(c) for c in (*a["containers"], *a["behind"])],
                     lambda k, a: _plain(name, AROUND) in (_plain(k), _plain(a["name"]))):
            if len(found := [(k, a) for k, a in apps.items() if fits(k, a)]) == 1:
                return found[0]
        raise Refused(f"There's no app '{answer_text(name, 60)}' that I may change. "
                      f"There is: {', '.join(a['name'] for a in apps.values())}.{_only_looking(apps)}")

    async def facts(self, app: str) -> dict:
        """The same for an app that was already found, just before asking the user and again after their Yes."""
        answer = await self.look(do="apps")
        if answer["busy"]:
            raise Refused(answer["busy"])
        if app not in answer["apps"]:
            raise Refused("This app isn't on the server's list any more.")
        return {"can_update": answer["can_update"], **answer["apps"][app]}

    async def no_good_backup(self) -> str:
        """Why last night's backup can't be relied on. Empty if it's good, or if the server has no script that could tell."""
        if not self._eyes:
            return ""
        try:
            wrong = judge_backup(await self._eyes.look("backup", {}), {}, {}, time.time())
        except Unreadable:
            return "I can't see whether last night's backup worked."
        return wrong[0].text if wrong else ""

    # ---------- a change, and how it ended ----------
    async def change(self, key: str, **request) -> str:
        """It's only sent once. If it takes longer, StillBusy says so, and `ended` knows more later."""
        self._under_way[key] = asyncio.create_task(self._ask(LONGEST_S, key=self._name(key), **request))
        return await self._wait(key, AT_ONCE_S)

    async def ended(self, key: str) -> str | bool:
        """What happened if it was done, or False if it wasn't. Raises ActionFailed if it went wrong."""
        if key not in self._under_way:
            self._under_way[key] = asyncio.create_task(self._ask(LONGEST_S, do="result", key=self._name(key)))
            return await self._wait(key, AT_ONCE_S)
        return await self._wait(key, 0)

    def _name(self, key: str) -> str:
        return f"{key}-{self._mark}"

    async def _wait(self, key: str, seconds: float) -> str | bool:
        task = self._under_way[key]
        await asyncio.wait([task], timeout=seconds)
        if not task.done():
            raise StillBusy
        del self._under_way[key]
        answer = task.result()   # an error here means that the server has to be asked what became of it
        if answer["state"] == "busy":
            raise StillBusy
        text = answer_text(answer.get("text"), 1000)
        if answer["state"] == "failed":
            raise ActionFailed(text)
        return text if answer["state"] == "done" else False

    # ---------- what Friday can look at ----------
    async def look_apps(self, _params: dict) -> str:
        answer = await self.look(do="apps")
        lines = [answer["busy"]] if answer["busy"] else []
        for key, a in answer["apps"].items():
            parts = ", ".join(f"{n} {s}" for n, s in {**a["containers"], **a["behind"]}.items())
            may, no = [m + (f" (to {a['back']['version']}, which ran until {_day(a['back']['at'])})" if m == "go_back" else
                            f" ({_much(a['left_over'])} of old versions and copies)" if m == "tidy" else "") for m in a["may"]], ""
            if "update" in may and (a["version"] == "latest" or not answer["can_update"]):
                may = [m for m in may if m != "update"]
                no = (" (no update, because there's no key for Portainer on the server yet)" if a["version"] != "latest" else
                      " (no update, because it runs as 'latest': without a version number there's no way back. It needs one first)")
            lines.append(f"{key} | {a['name']} | version {a['version']} | {parts} | "
                         f"you may ask for: {', '.join(may) or 'nothing'}{no}")
        return "\n".join(["app | name | version | its parts | changes", *lines, *filter(None, [_only_looking(answer["apps"]).strip()])])

    async def names(self) -> dict[str, str]:
        """How the user calls what each container belongs to."""
        names = {}
        for a in (await self.all()).values():
            parts = [*a["containers"], *a["behind"]]
            names |= {c: a["name"] if len(parts) == 1 or _plain(c) == _plain(a["name"]) else f"{a['name']} (its part {c})" for c in parts}
        return names

    async def containers(self, name: str) -> list[str]:
        """Those of the app that is called like this on the server's list."""
        _, a = await self.app(name)
        return [*a["containers"]]


def _only_looking(apps: dict[str, dict]) -> str:
    return "" if any(a["may"] for a in apps.values()) else " Right now you may only look: no app can be changed, not even after a Yes. That's set on the server."


def _day(at: float) -> str:
    return time.strftime("%A, %d %B, %H:%M", time.localtime(at))


def _much(size: float) -> str:
    return f"{size / 1e9:.1f} GB" if size >= 1e9 else f"{max(size / 1e6, 1):.0f} MB"


def _plain(name: str, without=()) -> str:
    return "".join(w for w in re.findall(r"[^\W_]+", str(name).lower()) if w not in without)


class _OnServer(Action):
    """One change to one app."""
    def __init__(self, hands: Hands):
        self.hands = hands

    def clean(self, params):
        if not (app := str(params.get("app") or "").strip()):
            raise Refused("Say which app, with the name from 'apps'.")
        return {"app": answer_text(app, 60)}

    async def exact(self, params):
        key, a = await self.hands.app(params["app"])
        if self.name not in a["may"]:
            raise Refused(f"I may not {self.name} {a['name']}. That's set on the server.")
        return {**params, "app": key}

    async def before(self, params, will_be=None):
        """`will_be`: what an earlier step of the same plan changes."""
        a = await self.hands.facts(params["app"])
        on = {s.startswith("running") for s in a["containers"].values()}
        return {"name": a["name"], "state": "partly on" if len(on) > 1 else "on" if True in on else "off",
                "version": a["version"], "containers": list(a["containers"]), "comes_back": a["comes_back"],
                **{k: a[k] for k in ("careful", "when_off", "on_update", "on_back", "slow") if a.get(k)}, **(will_be or {})}

    def leaves(self, params):
        return {"state": "on"}

    def request(self, params: dict) -> dict:
        return {"do": self.name, "app": params["app"]}

    async def do(self, params, key):
        try:
            if done := await self.hands.change(key, **self.request(params)):
                return done
        except Refused as e:   # the program on the server looked once more, and touched nothing
            raise ActionFailed(f"Nothing was changed. {e}") from None
        raise ActionFailed("Nothing was changed, because it was interrupted before it began.")

    async def check(self, params, before, key):
        return await self.hands.ended(key)


class Restart(_OnServer):
    name = "restart"

    def card(self, params, before):
        away = "some minutes, because it starts slowly" if before.get("slow") else "a moment, usually less than a minute"
        effect = f"it's away for {away}" if before["state"] != "off" else "it's off now and starts again"
        return Card(f"restart {before['name']}", _with(effect, before.get("careful")), "I tell you at once")


class Start(_OnServer):
    name, wants = "start", "on"

    async def before(self, params, will_be=None):
        before = await super().before(params, will_be)
        if before["state"] == "on":
            raise NotNeeded(f"{before['name']} is on already.")
        return before

    def card(self, params, before):
        version = "" if before["version"] == "latest" else f", with version {before['version']}"
        return Card(f"start {before['name']}", f"it runs again{version}", "I tell you at once")


class Stop(_OnServer):
    name, wants = "stop", "off"

    async def before(self, params, will_be=None):
        before = await super().before(params, will_be)
        if before["state"] == "off":
            raise NotNeeded(f"{before['name']} is off already.")
        return before

    def leaves(self, params):
        return {"state": "off"}

    def card(self, params, before):
        until = " or until the whole server restarts" if before["comes_back"] else ""
        return Card(f"stop {before['name']}", _with(f"it stays off until you ask me to start it{until}", before.get("careful"),
                                                    before.get("when_off")),
                    "I tell you at once", risky=bool(before.get("careful")))


class Update(_OnServer):
    name = "update"

    def clean(self, params):
        version = str(params.get("version") or "").strip()
        if not version or version.lower() == "latest" or len(version) > 60:
            raise Refused("Say the exact version, not 'latest', so there's a way back. 'versions' shows which there are.")
        return {**super().clean(params), "version": version, "from": str(params.get("from") or "")}

    async def exact(self, params):
        params = await super().exact(params)
        a = await self.hands.facts(params["app"])
        if a["version"] == "latest":
            raise Refused(f"{a['name']} runs as 'latest', without a version number. So there'd be no way back, and I don't update it. "
                          "It has to run with a version number first.")
        if not is_newer(a["version"], params["version"]):
            raise Refused(f"{a['name']} runs {a['version']}, and {answer_text(params['version'], 60)} isn't a newer version of the "
                          "same kind.")
        if params["version"] not in await self.hands.versions.newer(a["image"], a["version"]):
            raise Refused(f"There's no version {answer_text(params['version'], 60)} of {a['name']}.")
        return {**params, "from": a["version"]}

    def leaves(self, params):
        return {"state": "on", "version": params["version"]}

    async def before(self, params, will_be=None):
        a = await self.hands.facts(params["app"])
        if not a["can_update"]:
            raise Refused(NO_KEY)
        await self.hands.look(**{**self.request(params), "do": "check_update"})
        if a["data"] and (wrong := await self.hands.no_good_backup()):
            raise Refused(f"{a['name']} has data of yours, so I only update it after a good backup. {wrong}")
        return {**await super().before(params, will_be), "data": a["data"], "news": whats_new(a, params["version"])}

    def card(self, params, before):
        old, new = params["from"], params["version"]
        big = big_step(old, new)
        copied = "it's away for some minutes, and its database is copied first" if before["data"] else "it's away for a moment"
        return Card(f"update {before['name']} from {old} to {new}",
                    _with(copied, "This is a big step, so please read what's new in it first." if big else "", before.get("careful"),
                          before.get("on_update")),
                    f"I put {old} back by myself" + (", with its database as it was" if before["data"] else ""),
                    f"What's new: {before['news']}" if before["news"] else "", risky=big or bool(before.get("careful")))

    def request(self, params):
        return {**super().request(params), "from": params["from"], "to": params["version"]}


class GoBack(_OnServer):
    """Undoes the last update, also days later."""
    name = "go_back"

    async def exact(self, params):
        key, a = await self.hands.app(params["app"])
        if "go_back" not in a["may"]:
            raise Refused(f"There's no earlier version of {a['name']} that I could put back. I can only undo its last update.")
        return {"app": key, "from": a["version"], "to": a["back"]["version"]}

    def leaves(self, params):
        return {"state": "on", "version": params["to"]}

    async def before(self, params, will_be=None):
        a = await self.hands.facts(params["app"])
        if not a["can_update"]:
            raise Refused(NO_KEY)
        found = await self.hands.look(**{**self.request(params), "do": "check_go_back"})
        return {**await super().before(params, will_be), "data": a["data"], "copied": int(found["copied"])}

    def card(self, params, before):
        effect = "it's away for a moment" if not before["data"] else (
            f"it's away for some minutes, and its database goes back to how it was on {_day(before['copied'])}. What you did in it since "
            "then is lost")
        return Card(f"put {before['name']} back from {params['from']} to {params['to']}",
                    _with(effect, before.get("on_back") if before["data"] else "", before.get("careful")),
                    f"{params['from']} comes back by itself" + (", with everything that is in it now" if before["data"] else ""),
                    risky=before["data"] or bool(before.get("careful")))

    def request(self, params):
        return {**super().request(params), "from": params["from"], "to": params["to"]}


class Tidy(_OnServer):
    """The only one that deletes something: old versions that nothing uses, and the copies of the app's database."""
    name = "tidy"

    async def exact(self, params):
        key, a = await self.hands.app(params["app"])
        if "tidy" not in a["may"]:
            raise Refused(f"There's nothing left over from updates of {a['name']}.")
        return {"app": key}

    def leaves(self, params):
        return {}

    async def before(self, params, will_be=None):
        a = await self.hands.facts(params["app"])
        found = await self.hands.look(do="check_tidy", app=params["app"])
        return {"name": a["name"], "old": found["old"], "copies": found["copies"], "size": _much(found["bytes"]),
                "back": a["back"]["version"] if a["data"] and a.get("back") else ""}

    def card(self, params, before):
        what = [*([f"{len(before['old'])} old version{'s' if before['old'][1:] else ''}"] if before["old"] else []),
                *(["the copies of its database from the updates"] if before["copies"] else [])]
        return Card(f"remove what {before['name']}'s updates left behind",
                    _with(f"{' and '.join(what)} are deleted for good, up to {before['size']}. The app itself and its data stay as they are",
                          f"I can't go back to {before['back']} after that" if before["back"] else ""),
                    "the app runs on, and I tell you", ", ".join(i.rpartition("/")[2] for i in before["old"]), risky=bool(before["copies"]))


def _with(first: str, *more: str | None) -> str:
    return ". ".join(t.rstrip(".") for t in (first, *more) if t)
