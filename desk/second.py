"""The user's second server, which is only on when somebody needs it: whether it's on, waking it, and turning it off.

The desk can't reach it. It asks a small program on the main server (server/gate.py), through a socket file, and that one asks the program
on the second server (server/second.py). What may never be interrupted there is decided by these two, and not here.

Waking is the only thing that the user can allow once and for all, with a button. That's a line in Friday's memory, which only the
button can write, and they can take it back like every other line.
"""

import asyncio
import json
import time

from actions import Action, ActionFailed, Card, NotNeeded, Refused, StillBusy, answer_text, clean_text

LOOK_S = 40
LONGEST_S = 10 * 60   # waking an old PC, and Jellyfin there
AT_ONCE_S = 20
NO_DISK = "the disk with the movies doesn't answer there. Maybe its cable is out"
OFF_ANYWAY_S = 3 * 60   # after a restart of the desk: so long it can still be on its way off


class Second:
    def __init__(self, path: str):
        self._path = path
        self._under_way: dict[str, asyncio.Task] = {}
        self.looks = {"second": self.look}
        self.actions = [Wake(self), TurnOff(self)]

    async def ask(self, limit: float = LOOK_S, **request) -> dict:
        try:
            async with asyncio.timeout(limit):
                reader, writer = await asyncio.open_unix_connection(self._path, limit=2 ** 20)
                try:
                    writer.write(json.dumps(request).encode() + b"\n")
                    await writer.drain()
                    answer = json.loads(await reader.readline() or b"null")
                finally:
                    writer.close()
            if not isinstance(answer, dict):
                raise ValueError("no answer")
        except (OSError, ValueError, TimeoutError):
            raise Refused("I can't reach the program that looks after the second server.") from None
        if "error" in answer:
            raise Refused(answer_text(answer["error"], 500))
        return answer

    async def status(self) -> dict:
        """`on`, and if its program answers, what runs there."""
        return await self.ask(do="status")

    async def look(self, _params: dict) -> str:
        s = await self.status()
        if not s["on"]:
            return "\n".join(["the second server is off. It can be woken, and that takes some minutes. Jellyfin and the movies are there", *_more(s)])
        if "free" not in s:
            return "\n".join(["the second server is on, but my program there doesn't answer yet. It may still be starting", *_more(s)])
        playing = s["watching"]
        loading = [f"a movie is being loaded: {clean_text(m['name'], 120)}, {gigabytes(m['loaded'])}{' of ' + gigabytes(m['size']) if m['size'] else ''} are there"
                   f"{', ' + clean_text(m['text'], 100) if m['text'] else ''}" for m in s["loading"]]
        return "\n".join([
            f"the second server is on, since {time.strftime('%A, %H:%M', time.localtime(s['since']))}",
            f"Jellyfin there: {'ready' if s['jellyfin'] else 'does not answer'}",
            f"somebody is watching: {'I can not see that' if playing is None else ', '.join(clean_text(p, 120) for p in playing) or 'nobody'}",
            f"a backup or a test of it is running there: {'yes' if s['backup'] else 'no'}",
            *loading, NO_DISK if s.get("disk") is False else f"free space on the disk of the movies: {gigabytes(s['free'])} of {gigabytes(s['size'])}"
            + (f". The backups are on the same disk, and {gigabytes(s['keep_free'])} of it are kept free for them" if s["backups_here"] else ""), *_more(s)])

    # ---------- a change, and how it ended ----------
    async def change(self, key: str, **request) -> str:
        """If it takes longer, StillBusy says so, and `ended` knows more later."""
        self._under_way[key] = asyncio.create_task(self.ask(LONGEST_S, **request))
        return await self.ended(key, AT_ONCE_S)

    def knows(self, key: str) -> bool:
        return key in self._under_way

    async def ended(self, key: str, seconds: float = 0) -> str:
        task = self._under_way[key]
        await asyncio.wait([task], timeout=seconds)
        if not task.done():
            raise StillBusy
        del self._under_way[key]
        try:
            answer = task.result()
        except Refused as e:
            raise ActionFailed(f"Nothing was changed. {e}") from None
        text = answer_text(answer.get("text"), 500)
        if answer.get("state") != "done":
            raise ActionFailed(text)
        return text


def gigabytes(n: float) -> str:
    return f"{n / 1e6:.0f} MB" if n < 1e9 else f"{n / 1e9:.1f} GB" if n < 1e10 else f"{n / 1e9:.0f} GB"


def _more(s: dict) -> list[str]:
    return [t for t in (s.get("busy"), s.get("late") and f"good to know for tonight: {s['late']}") if t]


class _There(Action):
    """One change to the second server. There is only one, so it has no details."""
    lane = at = "second"

    def __init__(self, second: Second):
        self.second = second

    def clean(self, params):
        return {}

    def leaves(self, params):
        return {"state": self.wants}


class Wake(_There):
    name, wants = "wake", "on"
    always = "You want the second server turned on without being asked."   # the line in Friday's memory, if they press "Always allow"

    async def exact(self, params):
        return {"late": late} if (late := (await self.second.status()).get("late")) else {}

    async def before(self, params, will_be=None):
        s = await self.second.status()
        if will_be["state"] == "on" if will_be else s["on"]:
            raise NotNeeded("The second server is on already." + (" Jellyfin is ready." if s.get("jellyfin") else ""))
        if s["busy"]:
            raise Refused(s["busy"])
        return {"state": "off"}

    def card(self, params, before):
        late = f". Good to know: {params['late']}" if params.get("late") else ""
        return Card("turn on the second server", f"it starts with Jellyfin, which takes some minutes, and stays on until you ask me to turn it off{late}",
                    "I tell you at once")

    async def do(self, params, key):
        return await self.second.change(key, do="wake")

    async def check(self, params, before, key):
        if not self.second.knows(key):   # the desk was interrupted. Calling it twice does no harm, and they said yes to it
            return await self.second.change(key, do="wake")
        return await self.second.ended(key)


class TurnOff(_There):
    name, wants = "turn_off", "off"

    def __init__(self, second: Second):
        super().__init__(second)
        self._seen: list[str] = []   # at the last look, which is always right before it's done
        self._since: dict[str, float] = {}   # when a desk that was interrupted looked for the first time

    async def before(self, params, will_be=None):
        s = await self.second.status()
        if s["busy"]:
            raise Refused(s["busy"])
        if will_be and will_be.get("state") in ("on", "?") and not s["on"]:
            return {"state": "on", "watching": [], "loading": []}
        if not s["on"]:
            raise NotNeeded("The second server is off already.")
        if "free" not in s:
            raise Refused("The second server is on, but my program there doesn't answer. So I can't see whether a backup runs there, and I leave it on.")
        if s["backup"]:
            raise Refused("The backup, or a test of it, is running on the second server right now, so I leave it on.")
        loading = [m["name"] for m in s["loading"]]
        self._seen = [*(s["watching"] or []), *loading]
        return {"state": "on", "watching": s["watching"], "loading": loading}

    def still_fine(self, params, before, facts):
        """Less is going on than they knew of. So "turn it off at 11" works, also if they said it in the middle of a movie."""
        now = facts["watching"]
        return now is not None and set(now) <= set(before["watching"] or []) and set(facts["loading"]) <= set(before["loading"])

    def card(self, params, before):
        watching, loading = ([clean_text(w, 120) for w in before[k] or []] for k in ("watching", "loading"))
        said = [f"Somebody is watching: {' and '.join(watching)}. That stops in the middle."] if watching else ["I can't see whether somebody is watching."] if before["watching"] is None else []
        said += [f"A movie is being loaded: {' and '.join(loading)}. That stops, and goes on when you ask for it again."] if loading else []
        return Card("turn off the second server", "Jellyfin and your movies are away until it's on again. The nightly backup wakes it by itself",
                    "I tell you at once", "\n".join(said), risky=bool(watching or loading))

    async def do(self, params, key):
        return await self.second.change(key, do="off", seen=self._seen)   # who began after that isn't cut off, see server/second.py

    async def check(self, params, before, key):
        if self.second.knows(key):
            return await self.second.ended(key)
        if not (await self.second.status())["on"]:
            return "The second server is off."
        if time.monotonic() - self._since.setdefault(key, time.monotonic()) < OFF_ANYWAY_S:
            raise StillBusy   # it can still be on its way off
        return False
