"""Once a week, the desk looks for newer versions of the apps on the server's list (see versions.py), and Friday decides what is worth it.

It gets what there is as one job: it reads what is new, and asks the user for a plan with one or several updates, tells them about one that
needs more thought, or keeps quiet. A no is about this version, so the desk names an app again only if there's a later one.

If Friday can't be reached, the desk asks by itself: for one app at a time and two a week at most, and only for a version that was the newest
for some days, because bad ones are replaced within days. A big step is then only news, without a question.

After the yes everything goes its usual way, see acting.py.
"""

import json
import logging
from datetime import datetime, timedelta

from actions import Refused, clean_text
from core import ENDED, UPDATES, Desk
from plans import changes
from versions import STORES, Versions, big_step, is_newer, parts
from watch import last_time

log = logging.getLogger("desk.updates")

HOUR, DAY = 3600, 24 * 3600
LOOK_DAY, LOOK_HOUR, HOURS = 5, 12, 8   # Saturday at noon, if the user didn't say another time. So many hours later, no new question comes
WAIT_S = 30 * 60          # for Friday. After that, the desk asks by itself
LATE_S = 1.5 * DAY        # if the server was off on Saturday, Sunday is fine, too
STOOD_S = 5 * DAY         # for this long nothing newer may have come after it
LOOK_BACK = 8             # versions of one app whose dates are looked up
A_WEEK = 2                # questions
TRIES = 3                 # an hour apart, for an app whose versions can't be looked up right now
FRIDAY = "friday"
UPDATE = "update-"        # how the keys of the desk's own questions begin
KEEP_S = 180 * DAY        # when a version was first seen


class Updates:
    def __init__(self, hands, versions: Versions):
        self._hands, self._versions = hands, versions

    def _state(self, desk: Desk) -> dict:
        """`left`: the apps that weren't looked up yet, `line`: what there is for the others, `told`: the big steps that the user knows of,
        `job`: the one in which Friday decides, `alone`: it couldn't, so the desk asks by itself."""
        state = {"job": 0, "alone": False} | (desk.store.get("updates") or {"day": "", "line": [], "told": {}, "seen": {}, "left": {}, "tries": 0, "next": 0})
        return state | {"line": [{"newest": "", "newest_days": 0, "big": "", "told": False} | one for one in state["line"]]}   # from an older desk

    async def round(self, desk: Desk) -> None:
        if FRIDAY not in desk.agents or desk.hold or desk.store.get("telegram") != "connected":
            return
        now, state = desk.clock(), self._state(desk)
        open_ = self._open(desk)
        if not open_ and not self._time(desk, now, state):
            return
        try:
            apps = await self._hands.all(updates=True)
        except Refused:
            return   # the next round tries again. Without a key for Portainer nothing can be updated, so there's nothing to ask
        for job in {job for job, *_ in open_}:   # the user did all of it themselves in the meantime, or took the app off the list
            if all(app not in apps or apps[app]["version"] != old for j, app, old in open_ if j == job):
                desk.not_needed(job)
        if not self._time(desk, now, state):
            return
        due = last_time(desk, UPDATES, (LOOK_DAY, LOOK_HOUR))
        day = f"{due:%Y-%m-%d}"
        if state["day"] != day:
            state |= {"day": day, "until": self._until(now, due), "line": [], "tries": 0, "next": 0, "left": dict.fromkeys(apps, 0), "job": 0, "alone": False}
        if state["left"] and now >= state["next"]:
            await self._look(desk, state, apps, now)
        if not state["left"] and not state["alone"]:
            self._to_friday(desk, state, apps, day)
        if state["alone"]:
            for one in [o for o in state["line"] if o["big"] and o["app"] in apps and not o["told"]]:
                one["told"] = True
                self._tell(desk, state, apps[one["app"]], one["big"])
            if not self._open(desk) and self._asked(desk, day) < A_WEEK:
                await self._offer(desk, state, apps, day)
        desk.store.set("updates", state)

    def _to_friday(self, desk: Desk, state: dict, apps: dict, day: str) -> None:
        """Everything that there is this week, as one job. Afterwards the week is done, or the desk has to ask by itself."""
        now = desk.clock()
        if job := state["job"] and desk.store.one("SELECT * FROM jobs WHERE id=?", state["job"]):
            if job["state"] == "queued" and now - job["created"] >= WAIT_S and desk.not_needed(job["id"]):
                state["alone"] = True
            elif job["state"] == "failed" and not desk.store.one("SELECT 1 FROM asks WHERE job=?", job["id"]):
                state["alone"] = True
            elif job["state"] in ENDED:
                state["line"] = []
            return
        if not state["line"]:
            return
        if not desk.here(FRIDAY):
            state["alone"] = True
            return
        last = desk.store.one("SELECT answer, changed FROM jobs WHERE topic=? AND quiet=1 ORDER BY id DESC LIMIT 1", UPDATES)
        with desk.store.together():
            state["job"] = desk.add_job(
                f"{UPDATES}-{day}", " ".join(["Your weekly look for new versions found this.", *(self._news(apps[o["app"]], o) for o in state["line"] if o["app"] in apps),
                                              *([f"The last time, on {datetime.fromtimestamp(last['changed']):%d %B}, you kept quiet: {last['answer']}"] if last else []),
                                              "Decide which are worth it now."]), FRIDAY, own=True, topic=UPDATES)["id"]
            desk.store.set("updates", state)

    @staticmethod
    def _news(a: dict, one: dict) -> str:
        """What there is for one app, in one line."""
        said = [f"{v}, out for {d} days" + (" and the newest since then" if v == one["to"] and v == one["newest"] else "") for v, d in
                ((one["to"], one["days"]), (one["newest"], one["newest_days"])) if v]
        big = f" A big step is there, too: {one['big']}." if one["big"] else ""
        return f"{a['name']} runs {a['version']}. New: {' and '.join(dict.fromkeys(said)) or 'no small step'}.{big}"

    @staticmethod
    def _open(desk: Desk) -> list[tuple[int, str, str]]:
        """What there are open questions about: the job, the app and the version that ran."""
        found = desk.store.all(f"SELECT jobs.id, asks.action, asks.params FROM jobs JOIN asks ON asks.job=jobs.id WHERE own=1 AND (topic='{UPDATES}' "
                               f"OR key LIKE '{UPDATE}%') AND jobs.state NOT IN {ENDED} AND asks.state='waiting' ORDER BY asks.id")
        return [(r["id"], p["app"], p["from"]) for r in found for _, p in changes(r) if "from" in p]

    @staticmethod
    def _asked(desk: Desk, day: str) -> int:
        """How many questions there were in this week. They are counted where they are saved, so a power cut can't change that."""
        return desk.store.one(f"SELECT COUNT(*) AS n FROM jobs WHERE own=1 AND key LIKE '{UPDATE}%' AND key LIKE '%-' || ?", day)["n"]

    @staticmethod
    def _last_asked(desk: Desk, app: str) -> float:
        return desk.store.one("SELECT MAX(created) AS at FROM jobs WHERE own=1 AND substr(key, 1, ?)=?",
                              len(f"{UPDATE}{app}-"), f"{UPDATE}{app}-")["at"] or 0

    def _time(self, desk: Desk, now: float, state: dict) -> bool:
        if not (due := last_time(desk, UPDATES, (LOOK_DAY, LOOK_HOUR))):
            return False
        if state["day"] == f"{due:%Y-%m-%d}":
            return now < state["until"] and bool(state["left"] or (state["line"] and self._asked(desk, state["day"]) < A_WEEK))
        return now - due.timestamp() < LATE_S and due.hour <= datetime.fromtimestamp(now).hour < due.hour + HOURS

    @staticmethod
    def _until(now: float, due: datetime) -> float:
        """After this, no new question comes that day."""
        return (datetime.fromtimestamp(now).replace(hour=due.hour, minute=0, second=0, microsecond=0) + timedelta(hours=HOURS)).timestamp()

    # ---------- what there is ----------
    async def _look(self, desk: Desk, state: dict, apps: dict, now: float) -> None:
        state |= {"tries": state["tries"] + 1, "next": now + HOUR}
        state["seen"] = {k: at for k, at in state["seen"].items() if now - at < KEEP_S}
        for key in list(state["left"]):
            a = apps.get(key)
            if not a or "update" not in a["may"] or not parts(a["version"])[1] or a["image"].rpartition("/")[2] in STORES:
                del state["left"][key]
                continue
            try:
                newer = await self._versions.newer(a["image"], a["version"])
                near = [v for v in newer if not big_step(a["version"], v)]
                small = await self._stood(a["image"], near, state["seen"], now)
                made = now - (await self._versions.made(a["image"], near[-1]) or state["seen"].get(f"{a['image']}:{near[-1]}", now)) if near else 0
                big = await self._stood(a["image"], [v for v in newer if big_step(a["version"], v)], state["seen"], now)
            except Refused as e:
                log.info("no versions of %s: %s", a["name"], e)
                continue
            del state["left"][key]
            one = {"app": key, "to": "", "days": 0, "newest": "", "newest_days": 0, "big": "", "told": False, "wait": 0}
            if small and not self._known(desk, key, small[0]):
                one |= {"to": small[0], "days": small[1]}
            if near and not self._known(desk, key, near[-1]):
                one |= {"newest": near[-1], "newest_days": int(made // DAY)}
            if big and state["told"].get(key) != (step := parts(big[0])[1][0]):
                state["told"][key] = step
                one["big"] = big[0]
            if one["to"] or one["newest"] or one["big"]:
                state["line"].append(one)
        if state["tries"] >= TRIES:
            state["left"] = {}   # until next week

    async def _stood(self, image: str, versions: list[str], seen: dict, now: float) -> tuple[str, int] | None:
        """The newest one that nothing newer replaced within some days, and for how many days it was or is the newest."""
        after = now
        for version in versions[::-1][:LOOK_BACK]:
            made = await self._versions.made(image, version)
            if made is None:   # its makers don't say, so it counts from when it was first seen here
                made = seen.setdefault(f"{image}:{version}", now)
            if after - made >= STOOD_S:
                return version, int((now - made) // DAY)
            after = min(after, made)
        return None

    @staticmethod
    def _known(desk: Desk, app: str, version: str) -> bool:
        """Did the user already say no to this version or a later one, did it not work, or did they go back from it?"""
        noes = [p for a in desk.store.all("SELECT action, params FROM asks WHERE state='refused'") for action, p in changes(a) if action == "update"]   # also to a whole plan
        if any(p["app"] == app and (p["version"] == version or is_newer(version, p["version"])) for p in noes):
            return True
        for a in desk.store.all("SELECT params, state, result FROM changes WHERE action='update' AND state IN ('done', 'failed', 'unknown')"):
            p = json.loads(a["params"])
            untouched = a["state"] == "failed" and (a["result"] or "").startswith("Nothing was changed")
            if p["app"] == app and not untouched and (p["version"] == version or is_newer(version, p["version"])):
                return True
        return False

    @staticmethod
    def _tell(desk: Desk, state: dict, a: dict, version: str) -> None:
        news = f" What's new: {link}" if (link := whats_new(a, version)) else ""
        text = (f"ℹ️ Friday: {a['name']} {version} is there, and you have {a['version']}. That's a big step, so something can break, and I "
                f"don't offer it with a button.{news}\nIf you want it anyway, ask Kaira for it.")
        with desk.store.together():
            desk.store.insert("notices", text=text, created=desk.clock())
            desk.store.set("updates", state)
        desk.signal.fire()

    # ---------- the question ----------
    async def _offer(self, desk: Desk, state: dict, apps: dict, day: str) -> None:
        """The app that wasn't asked about for the longest time comes first."""
        now = desk.clock()
        for one in sorted(state["line"], key=lambda o: self._last_asked(desk, o["app"])):
            key, a = one["app"], apps.get(one["app"])
            if not one["to"]:   # nothing that stood long enough, or only a big step
                state["line"].remove(one)
                continue
            if one["wait"] > now or self._busy(desk, key):
                continue
            if not a or not is_newer(a["version"], one["to"]):
                state["line"].remove(one)
                continue
            why = (f"{one['to']} came out {one['days']} days ago, and nothing newer replaced it since." if one["days"] < 60 else
                   f"{one['to']} has been out for {one['days'] // 30} months.")
            try:
                await desk.offer(f"{UPDATE}{key}-{one['to']}-{day}", FRIDAY, "update", {"app": key, "version": one["to"]},
                                 f"{a['name']} {one['to']} is there, and {a['version']} runs. Shall I update it?", why)
            except Refused as e:   # it doesn't run well right now, for example, or there's no good backup
                log.info("no question about %s now: %s", a["name"], e)
                one["wait"] = now + HOUR
                continue
            state["line"].remove(one)
            return

    @staticmethod
    def _busy(desk: Desk, app: str) -> bool:
        """Is there an open question about this app already, or a change?"""
        return any(p.get("app") == app for a in desk.store.all("SELECT action, params FROM asks WHERE state IN ('waiting', 'approved', 'doing')")
                   for _, p in changes(a))


def whats_new(app: dict, version: str) -> str:
    """The address where its makers tell that. It stands on the server's list."""
    return clean_text(app.get("news", "").replace("{version}", version), 200)
