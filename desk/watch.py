"""The watch over the user's server. It sees when something gets worse, and once a week it has Friday write a report.

What counts as wrong are plain rules, without AI. Now and then the desk asks the look script the same words that Friday can ask (see
server.py) and compares the answer with what it saw before. Nothing counts before a second look some minutes later still shows it, so a
restart or an update is no alarm. And nothing is saved as long as nothing changes, which spares the server's disk.

What to make of it is Friday's part. By day it gets everything that came up together as one job, looks for the reason, and tells the user in
one message, or asks them for what can help. What begins at night waits until the morning. This is the safety net: if Friday isn't there, can't
reach Claude or needs more than some minutes, or if it began too often today, the user gets the plain warning. Something serious is told at
once, and the reason follows. The user hears of a problem once, and once more when it's over. If it's over by itself, the question closes. And
what is over before they heard of it is only in Friday's weekly report.

What the user switched off themselves, with Friday's help, is no problem (see acting.py).
"""

import asyncio
import json
import logging
import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from actions import Refused, clean_text
from core import ENDED, REPORT, TROUBLE, Desk
from server import Eyes, TooOld
from sites import APP, FINE, GONE, TUNNEL, Off, Sites, read_sites

log = logging.getLogger("desk.watch")

HOUR = 3600
DAY = 24 * HOUR
FIRST_LOOK_S = 3 * 60          # after a start, so that the apps are up again too
SECOND_LOOK_S = 3 * 60
EVERY = {"overview": 15 * 60, "security": HOUR, "sites": 15 * 60}   # the backup and the apps' logins are looked at once a day
NOT_THERE_S = 6 * HOUR         # then it asks again for something that this server doesn't tell
MORNING = 8                    # the backup is judged then, and warnings make a sound from then on. No question before that
BLIND_S = HOUR                 # the server can't be looked at for this long: that's a warning too

DISK_FULL, DISK_FINE = (90, 95, 98), 88            # percent. Each step is one more warning
MEMORY_LOW, MEMORY_FINE = 0.5, 1.0                 # gigabytes that are free
HOT, COOL = (85, 95), 78                           # degrees Celsius of the hottest part
MANY_FAILED, FEW_FAILED = (20, 200), 5             # logins over SSH that failed within a day
MANY_TRIES, FEW_TRIES = (10, 100), 3               # the same for one app. Only a few people use it
OFFLINE_S = 5 * 60                                 # shorter breaks of the internet at home are no news
ANY_PORT = 32768                                   # from here on, programs get their ports by chance
BACKUP_OLD_S = DAY

WAIT_S = 5 * 60                # so long Friday may look for the reason, before the user hears the plain warning
A_DAY = 6                      # jobs that it begins by itself because something is wrong. After that, only the plain warnings come
CHANGES = ("restart", "stop", "start", "update", "go_back", "tidy")   # what the desk can do to an app, see acting.py
FRIDAY, BAD, GOOD = "friday", "⚠️", "✅"
REPORT_DAY, REPORT_HOUR = 6, 9     # Sunday, after the weekly check of the backup
REPORT_LATE_S = 2 * DAY            # if the server was off by then
REPORT_TRIES = 3                   # an hour apart, for when Claude can't be reached or its limit is used up
CARE = "care-"                     # how the keys of the jobs begin in which Friday looks why something is wrong
CARE_AT_ONCE = 3                   # then it waits until these are answered
KEEP_S, KEEP = 31 * DAY, 120       # of the news, for the look "history"
WEEKS, PACE_S = 9, 5 * DAY         # how full the disks were at the last reports, and how long ago the first one has to be


class Unreadable(Exception):
    """The script's answer doesn't look like it should."""


@dataclass(frozen=True)
class Problem:
    key: str                 # what it's about, such as "app:photos"
    text: str
    fine: str = ""           # what the user hears when it's over. Without it, it's news and not a state: told once
    level: int = 1           # a higher one than before is told again
    behind: str = ""         # the container that it comes from. If the user knows of that one already, this is nothing new
    serious: bool = False    # the user hears of it at once, and of the reason later


def _find(pattern: str, text: str) -> re.Match:
    if not (found := re.search(pattern, text, re.M)):
        raise Unreadable(pattern)
    return found


def _level(value: float, steps: tuple) -> int:
    return sum(value > s for s in steps)


# ---------- what the script's answers say. `known`: what was there before, with the time it was first seen ----------
def read_overview(text: str) -> tuple[float, dict[str, int], dict[str, tuple[str, int]]]:
    """Free memory, how full each disk is, and each app's state and how often it restarted by itself."""
    free = float(_find(r"^memory: .*?([\d.]+) GB free for use", text)[1])
    disks = {m[1]: int(m[2]) for m in re.finditer(r"^  (/\S*), \S+, \S+, \S+, (\d+)%$", text, re.M)}
    rows = [line.split(" | ") for line in text[_find(r"^## apps: ", text).end():].splitlines()[1:] if line.count(" | ") == 3]
    if not disks or not rows or not all(r[3].strip().isdigit() for r in rows):
        raise Unreadable("disks or apps")
    return free, disks, {r[0]: (r[2], int(r[3])) for r in rows}


def read_images(text: str) -> dict[str, str]:
    """What each app runs."""
    return {m[1]: m[2].partition("@")[0] for m in re.finditer(r"^(\S+) \| (\S+) \| [^|]+ \| \d+$", text, re.M)}


def read_space(text: str) -> dict[str, list[float]]:
    """How many gigabytes of each disk are used, and how many are free."""
    much = lambda n, unit: float(n) * {"K": 1e-6, "M": 1e-3, "G": 1, "T": 1000}[unit]   # noqa: E731
    return {m[1]: [much(m[2], m[3]), much(m[4], m[5])]
            for m in re.finditer(r"^  (/\S*), \S+, ([\d.]+)([KMGT]), ([\d.]+)([KMGT]), \d+%$", text, re.M)}


def judge_overview(text: str, known: dict, open_: dict, now: float, restarts: dict[str, int]) -> list[Problem]:
    free, disks, apps = read_overview(text)
    found, stays = [], {key for key, since in known.items() if now - since >= DAY}   # not just a program that did one job
    for name, (state, count) in apps.items():
        key, fine = f"app:{name}", f"{name} runs fine again."
        if state.startswith("restarting") or count > restarts.get(name, count):
            found.append(Problem(key, f"{name} keeps restarting.", fine))
        elif not state.startswith("running") and (key in stays or "(unhealthy)" in state):   # Docker says that of a stopped app, too
            found.append(Problem(key, f"{name} isn't running any more.", fine))
        elif "(unhealthy)" in state:
            found.append(Problem(key, f"{name} is running, but its own health check fails.", fine))
    for place, full in disks.items():
        key = f"disk:{place}"
        if level := _level(full, DISK_FULL) or int(key in open_ and full > DISK_FINE):
            found.append(Problem(key, f"The disk {place} is {full} percent full.", f"The disk {place} has space again.", level, serious=level > 1))
    if free < (MEMORY_FINE if "memory" in open_ else MEMORY_LOW):
        found.append(Problem("memory", f"Only {free} gigabytes of memory are free.", "There's enough free memory again."))
    if hot := re.search(r"^hottest part: (\d+) degrees", text, re.M):
        if level := _level(int(hot[1]), HOT) or int("hot" in open_ and int(hot[1]) > COOL):
            found.append(Problem("hot", f"Your server is {hot[1]} degrees hot. Please check that its fan runs and that nothing covers it.",
                                 "Your server has cooled down.", level, serious=level > 1))
    here = {*(f"app:{n}" for n in apps), *(f"disk:{p}" for p in disks)}
    for key in sorted(stays - here):
        kind, _, name = key.partition(":")
        if kind in ("app", "disk"):
            found.append(Problem(key, f"{name} is gone. If you removed it yourself, that's fine." if kind == "app" else
                                 f"The disk {name} is gone. It's no longer connected or can't be read.", serious=kind == "disk"))
    return found


def seen_overview(text: str) -> set[str]:
    _, disks, apps = read_overview(text)
    return {*(f"app:{n}" for n, (state, _) in apps.items() if state.startswith("running")), *(f"disk:{p}" for p in disks)}


def read_security(text: str) -> tuple[int, list[str], dict[int, str]]:
    """Failed logins of the last day, who logged in from where, and the open ports with the app that each belongs to."""
    failed = int(_find(r"logins over SSH, (\d+) failed tries", text)[1])
    logins = sorted({f"{m[1]} from {m[2]}" for m in re.finditer(r"^ +\d+ +\S+ for (\S+) from (\S+)$", text, re.M)})
    ports = [int(p) for p in _find(r"^## ports of the server.*\n([\d ]*)$", text)[1].split()]
    owner = {int(port): app[1] for app in re.finditer(r"^(\S+): (.*->.*)$", text, re.M)
             for port in re.findall(r"(\d+)->", app[2])}
    return failed, logins, {p: owner.get(p, "") for p in ports if p < ANY_PORT}


def judge_security(text: str, known: dict, open_: dict, *_) -> list[Problem]:
    failed, logins, ports = read_security(text)
    found = [Problem(f"login:{who}", f"Somebody logged in to your server over SSH as {who}. That's the first time from there. "
                                     "If it wasn't you, somebody else can get in.", serious=True)
             for who in logins if f"login:{who}" not in known]
    found += [Problem(f"port:{port}", f"Port {port} is new. Every device in your home network can reach it"
                                      + (f", and it leads to {app}." if app else "."))
              for port, app in ports.items() if f"port:{port}" not in known]
    if level := _level(failed, MANY_FAILED) or int("failed" in open_ and failed > FEW_FAILED):
        found.append(Problem("failed", f"{failed} tries to log in to your server over SSH failed within a day.",
                             "The failed logins over SSH have stopped.", level, serious=level > 1))
    return found


def seen_security(text: str) -> set[str]:
    _, logins, ports = read_security(text)
    return {*(f"login:{w}" for w in logins), *(f"port:{p}" for p in ports)}


def judge_backup(text: str, _known: dict, _open: dict, now: float, *_) -> list[Problem]:
    """The backup tells the user itself when it fails. But if it never ran, nobody says so."""
    good, result = None, None
    for line in text.partition("\n## ")[0].splitlines():
        if line.startswith("=== Backup started"):
            result = None
        elif m := re.match(r"Backup exit=(\d+)", line):
            result = int(m[1])
        elif result in (0, 3) and (m := re.match(r"=== Backup finished: \w+ (\w+ +\d+ [\d:]+ [AP]M) \S+ (\d{4})", line)):
            good = datetime.strptime(f"{m[1]} {m[2]}", "%b %d %I:%M:%S %p %Y").timestamp()
    if good and now - good < BACKUP_OLD_S:
        return []
    last = f"The last good one is from {datetime.fromtimestamp(good):%A, %d %B, %H:%M}." if good else "I can't find a good one."
    return [Problem("backup", f"There's no good backup from last night. {last}", "The nightly backup works again.")]


def judge_logins(text: str, _known: dict, open_: dict, *_) -> list[Problem]:
    """Failed logins to the apps themselves. Only how many: the look script tells neither names nor addresses."""
    _find(r"^failed logins", text)
    found = []
    for app, many in re.findall(r"^(\S+) \| (\d+)$", text, re.M):
        key, many = f"tries:{app}", int(many)
        if level := _level(many, MANY_TRIES) or int(key in open_ and many > FEW_TRIES):
            found.append(Problem(key, f"{many} tries to log in to {app} failed within a day. If that wasn't you, somebody is guessing the password.",
                                 f"The failed logins to {app} have stopped.", level, serious=level > 1))
    return found


NOT_REACHED = {TUNNEL: "Cloudflare has no connection to your server, so the tunnel is off. At home it can still work.",
               APP: "The tunnel works, but the app behind it doesn't answer.", GONE[0]: "Its name can't be found on the internet.",
               GONE[1]: "Its certificate isn't valid, so browsers warn of it.", GONE[2]: "It gives no answer, although your internet works."}
ALL_SITES = "site:*"


def judge_sites(text: str, _known: dict, open_: dict, *_) -> list[Problem]:
    rows, _online = read_sites(text)
    bad = [row for row in rows if row[2] != FINE]
    one = lambda name, part, how: Problem(f"site:{name}", f"{name} can't be reached from outside. "   # noqa: E731
                                          f"{NOT_REACHED.get(how) or how[0].upper() + how[1:] + '.'}", f"{name} can be reached from outside again.", behind=part)
    if len(bad) > 1 and (len(bad) > len(rows) / 2 if ALL_SITES in open_ else len(bad) == len(rows) and not any(how == APP or "error" in how for *_, how in bad)):
        why = NOT_REACHED[TUNNEL] if any(how == TUNNEL for *_, how in bad) else "Your internet works, so it's probably Cloudflare itself."
        parts = {part for _, part, how in bad if how == TUNNEL}
        return [Problem(ALL_SITES, f"None of your websites can be reached from outside. {why}", "Your websites can be reached from outside again.",
                        behind=min(parts, default=""), serious=True), *(p for p in (one(*row) for row in bad) if p.key in open_)]
    return [one(*row) for row in bad]


AREAS = {"overview": ("app", "disk", "memory", "hot"), "security": ("login", "port", "failed"), "backup": ("backup",), "logins": ("tries",),
         "sites": ("site",)}
JUDGE = {"overview": judge_overview, "security": judge_security, "backup": judge_backup, "logins": judge_logins, "sites": judge_sites}
SEEN = {"overview": seen_overview, "security": seen_security}


class Watch:
    def __init__(self, eyes: Eyes, sites: Sites | None = None):
        self._eyes, self.desk = eyes, None
        self._sites = sites or Sites(None)
        self.updates = None    # looks for newer versions once a week, see updates.py
        self.images = None     # tells once a week what could be better about the user's own images, see images.py
        self.names = None      # tells how the user calls the app that a container belongs to, see acting.py
        self._called: tuple[float, dict[str, str]] = (0.0, {})   # since when that is known, and the answer
        self._due = {word: 0.0 for word in AREAS}
        self._doubt: dict[str, set[str]] = {word: set() for word in AREAS}   # seen once, so not told yet
        self._calm: dict[str, float] = {}       # since when an open problem doesn't show any more
        self._restarts: dict[str, int] = {}
        self._disks: dict[str, int] = {}
        self._now_there: dict[str, dict] = {"apps": {}, "space": {}}   # what each app runs, and how full the disks are
        self._blind: dict[str, float] = {}      # since when a word gets no answer that can be used

    # ---------- what is saved ----------
    def _state(self) -> dict:
        """`open`: what is wrong now, and if the user doesn't know of it yet, it's `unheard`. `cares`: the jobs in which Friday looks for a
        reason, and what each is about. `brief`: what was over before the user heard of it: from when to when, and what it was."""
        return {"cares": {}, "brief": []} | (self.desk.store.get("watch") or {"known": {}, "based": [], "open": {}, "closed": {}, "news": [], "week": "",
                                                                 "since": 0, "disks": {}})

    def _save(self, state: dict, before: str, bad: list[str] = (), good: list[str] = (), wait: list[Problem] = ()) -> None:
        """What changed, together with the message about it. So after a power cut the user has heard of it, or will. `wait`: new problems of
        which Friday tells the user, with the reason. If it can't or takes too long, the desk tells them as it does with the others."""
        if not bad and not good and not wait and json.dumps(state) == before:
            return
        now, store = self.desk.clock(), self.desk.store
        with store.together():
            if wait:
                try:
                    self._begin(state, [(p.key, p.text) for p in wait], [p.text for p in wait])
                except Refused:   # too many open jobs
                    bad = [*bad, *(p.text for p in wait)]
            for mark, texts in ((BAD, bad), (GOOD, good)):
                if texts:
                    store.insert("notices", text=_message(mark, texts), created=now)
                    state["news"] += [[now, mark, clean_text(t, 300)] for t in texts]
            state["news"] = [n for n in state["news"] if n[0] > now - KEEP_S][-KEEP:]
            state["brief"] = [b for b in state["brief"] if b[1] > now - KEEP_S][-KEEP:]
            store.set("watch", state)
        self.desk.signal.fire()

    def troubles(self) -> list[str]:
        """What is wrong right now, in one line each. Kaira's face shows it."""
        return [clean_text(p["text"], 300) for p in self._state()["open"].values()] if self.desk else []

    # ---------- the rounds ----------
    async def run(self, desk: Desk) -> None:
        self.desk = desk
        await asyncio.sleep(FIRST_LOOK_S)
        while True:
            wait = SECOND_LOOK_S
            try:
                wait = await self.round()
                await self.care()
                self.report()
                for more in filter(None, (self.updates, self.images)):
                    await more.round(desk)
            except Exception:
                log.exception("a round of the watch failed")
            await asyncio.sleep(max(wait, 5))

    async def round(self) -> float:
        """Looks at what is due, and returns after how many seconds the next look is."""
        for word in [w for w, at in self._due.items() if at <= self.desk.clock()]:
            if word in ("overview", "sites") and self.desk.store.one(f"SELECT 1 FROM changes WHERE state='doing' AND action IN {CHANGES}"):
                self._due[word] = self.desk.clock() + SECOND_LOOK_S   # an app is being changed right now
                continue
            try:
                text = await (self._sites.look({}) if word == "sites" else self._eyes.look(word, {}))
                now = self.desk.clock()
                if word == "sites" and self._offline(not read_sites(text)[1]):
                    self._due[word] = now + SECOND_LOOK_S
                    continue
                if word == "backup" and re.search(r"^## is a backup running right now\nyes", text, re.M):
                    self._due[word] = now + EVERY["overview"]
                    continue
                if word == "overview":
                    await self._ask_names()
                again = self._judge(word, text)
            except (Off, TooOld):
                self._due[word] = self.desk.clock() + NOT_THERE_S
                self._blind.pop(word, None)
                continue
            except (Refused, Unreadable) as e:
                self._cannot_look(word, e)
                continue
            self._due[word] = now + (SECOND_LOOK_S if again else EVERY[word]) if again or word in EVERY else _next_morning(now)
            if word == "sites" and again:   # is it the app itself? Then the user hears of that, and not of the website
                self._due |= {"overview": now, "sites": now + SECOND_LOOK_S + 60}
        return min(self._due.values()) - self.desk.clock()

    async def _ask_names(self) -> None:
        """Once a day is enough. Without an answer, the names of the containers have to do."""
        if self.names and self.desk.clock() - self._called[0] >= DAY:
            try:
                self._called = (self.desk.clock(), await self.names())
            except Refused as e:
                log.info("the apps' names aren't known: %s", e)

    def _as_called(self, p: Problem) -> Problem:
        """The same problem, with the name that the user knows. Both texts begin with the container's."""
        kind, _, name = p.key.partition(":")
        called = self._called[1].get(name) if kind == "app" else None
        return replace(p, **{k: called + t[len(name):] for k in ("text", "fine") if (t := getattr(p, k)).startswith(name)}) if called else p

    def _judge(self, word: str, text: str) -> bool:
        """True if something new shows, and a second look has to confirm it."""
        now, state = self.desk.clock(), self._state()
        before = json.dumps(state)
        known, open_, bad, over = state["known"], state["open"], [], []
        here = SEEN[word](text) if word in SEEN else set()
        if word not in state["based"]:   # the very first look: this is how it's meant to be
            state["based"].append(word)
            known |= dict.fromkeys(sorted(here), 0)
        found = [self._as_called(p) for p in JUDGE[word](text, known, open_, now, self._restarts)]
        if word == "sites":
            reason = set(open_) | {f"app:{name}" for name in self._switched_off()}
            for p in [p for p in found if f"app:{p.behind}" in reason]:
                found.remove(p)
                open_.pop(p.key, None)
        if word == "overview":
            self._now_there = {"apps": read_images(text), "space": read_space(text)}
            off = {f"app:{name}" for name in self._switched_off()}
            found = [p for p in found if p.key not in off]
            for key in off & set(open_):   # it had a problem, and now it's off
                del open_[key]
                self._calm.pop(key, None)
            _, self._disks, apps = read_overview(text)
            self._restarts = {name: count for name, (_, count) in apps.items()}
            for key in [k for k in known if k.startswith(("app:", "disk:")) and k not in here and now - known[k] < DAY]:
                del known[key]   # its first day only counts if it's there all day
            known |= {key: now for key in sorted(here - set(known))}
            if not state["since"]:
                state |= {"since": now, "disks": self._disks}
            state.setdefault("began", state["since"])
            state.setdefault("apps", self._now_there["apps"])
            state.setdefault("space", [[now, self._now_there["space"]]])
        told = {p.key for p in found if p.fine and p.key in open_ and p.level <= open_[p.key]["level"]
                and not ("job" in open_[p.key] and open_[p.key].get("unheard"))}   # Friday had begun, and then it seemed to be over
        new = {p.key for p in found} - told
        for p in found:
            if p.key not in new or p.key not in self._doubt[word]:
                continue
            new.discard(p.key)
            if p.fine:
                back = now - state["closed"].get(p.key, 0) < DAY   # then it has to be fine for longer, or there'd be no end
                calm = DAY if back else HOUR if p.key.startswith("app:") else 0
                was = open_.get(p.key, {})   # if it got worse while Friday still has a question about it, that question stays
                open_[p.key] = {"at": was.get("at", now), "level": p.level, "fine": p.fine, "text": p.text, "calm": calm,
                                **({k: was[k] for k in ("job", "tries")} if was.get("job") in self._care_jobs() else {})}
                self._calm.pop(p.key, None)
                log.info("problem: %s", p.key)
                bad.append(p)
            elif p.key.startswith(("app:", "disk:")):   # it's gone, and with it what was wrong with it
                del known[p.key]
                if not open_.pop(p.key, None):
                    bad.append(p)
            else:
                known[p.key] = now
                bad.append(p)
        self._doubt[word] = new
        still = {p.key for p in found}
        for key in [k for k in open_ if k.partition(":")[0] in AREAS[word]]:
            if key in still:
                self._calm.pop(key, None)
            elif (cured := self._cured(key, open_[key])) or now - self._calm.setdefault(key, now) >= open_[key]["calm"]:
                one = open_.pop(key)
                if not cured:   # otherwise they heard it right after their yes
                    over.append(one)
                self._calm.pop(key, None)
                state["closed"] = {k: at for k, at in state["closed"].items() if now - at < DAY} | {key: now}
        unheard = self._questions(state)
        good = []
        for one in over:
            if one.get("unheard") or one.get("job") in unheard:   # they never knew that it was wrong
                state["brief"].append([one.get("at", now), now - one["calm"], one["text"]])
                state["news"] = [n for n in state["news"] if n[0] < one.get("at", now) or n[2] != clean_text(one["text"], 300)]
            else:
                good.append(one["fine"])
        self._blind.pop(word, None)
        if not self._blind and (blind := open_.pop("blind", None)):
            good.append(blind["fine"])
        wait = []
        if FRIDAY in self.desk.agents and self.desk.here(FRIDAY):
            if self._night():
                for p in [p for p in bad if p.fine and not p.serious]:   # nobody reads it now, and by the morning it may be over
                    bad.remove(p)
                    open_[p.key]["unheard"] = True
            elif self._may_begin():
                wait = [p for p in bad if not p.serious]
        self._save(state, before, [p.text for p in bad if p not in wait], good, wait)
        return bool(new)

    def _offline(self, off: bool) -> bool:
        """The internet at home is off, so nobody can tell how the websites are. The user hears of it when it's back."""
        now, state = self.desk.clock(), self._state()
        before = json.dumps(state)
        if off:
            self._doubt["sites"] = set()
            state.setdefault("offline", now)
            self._save(state, before)
        elif since := state.pop("offline", None):
            self._save(state, before, good=[f"Your internet at home works again. It was off from about {_when(since)} to {datetime.fromtimestamp(now):%H:%M}."]
                       if now - since >= OFFLINE_S else [])
        return off

    # ---------- Friday looks for the reason ----------
    def _night(self) -> bool:
        return datetime.fromtimestamp(self.desk.clock()).hour < MORNING

    def _may_begin(self) -> bool:
        """Friday begins by itself only by day, and only so often. Without it, the plain warnings come as always."""
        desk, today = self.desk, datetime.fromtimestamp(self.desk.clock())
        if FRIDAY not in desk.agents or desk.hold or desk.store.get("telegram") != "connected" or self._night():
            return False
        begun = desk.store.one("SELECT COUNT(*) AS n FROM jobs WHERE topic=? AND created>=?", TROUBLE, today.replace(hour=0, minute=0, second=0).timestamp())["n"]
        return begun < A_DAY and len(self._care_jobs()) < CARE_AT_ONCE

    def _begin(self, state: dict, problems: list[tuple[str, str]], untold: list[str]) -> None:
        """One job for everything that came up together: it often has one reason. `problems`: what each is about, and its text. `untold`: those
        of which the user doesn't know yet. Friday tells them, or if it takes too long, the desk does."""
        now = self.desk.clock()
        more = {"facts": _message(BAD, untold), "within": WAIT_S} if untold else {}
        problems = [(key, clean_text(text, 300)) for key, text in problems]
        job = self.desk.add_job(f"{CARE}{now:.0f}-{len(state['cares'])}", f"Your watch saw this: {' '.join(text for _, text in problems)} Find out why, and "
                                "tell me, or ask me for what can help.", FRIDAY, own=True, topic=TROUBLE, **more)["id"]
        state["cares"][str(job)] = [key if key in state["open"] else "" for key, _ in problems]   # what is news is never over
        state["news"] += [[now, BAD, clean_text(t, 300)] for t in untold]
        for key, _ in problems:
            if one := state["open"].get(key):
                one |= {"job": job, "tries": one.get("tries", 0) + 1}
                one.pop("unheard", None)

    async def care(self) -> None:
        """What came up at night, and what the user was told of without a reason. Friday looks for that now, once for each problem."""
        if self._night():
            return
        state = self._state()
        before = json.dumps(state)
        new = [one for key, one in state["open"].items() if one.get("unheard") and "job" not in one and key not in self._calm]
        untold = [one["text"] for one in new]
        if new and not (self.desk.here(FRIDAY) and self._may_begin()):
            for one in new:
                del one["unheard"]
            self._save(state, before, untold)
            return
        ill = [(key, one["text"]) for key, one in state["open"].items() if key != "blind" and key not in self._calm and self._waits_for_care(one)]
        if not ill or not self._may_begin():
            return
        with self.desk.store.together():   # the job, and that there is one
            try:
                self._begin(state, ill, untold)
            except Refused:
                return   # too many open jobs. The next round tries again
            self._save(state, before)

    def _questions(self, state: dict) -> set[int]:
        """Closes the questions that nobody needs any more, and returns those jobs of which the user hadn't heard yet. If the same trouble is
        back for two looks, Friday may ask once more."""
        open_, unheard, now_open = state["open"], set(), self._care_jobs()
        for key, one in open_.items():
            if "back" in one and key not in self._calm:
                one["back"] += 1
                if one["back"] >= 2:
                    del one["back"], one["job"]
        for job, keys in list(state["cares"].items()):
            if int(job) not in now_open:
                del state["cares"][job]
            elif not any(key == "" or key in open_ and key not in self._calm for key in keys):
                secret = bool(self.desk.store.one("SELECT 1 FROM jobs WHERE id=? AND facts!=''", int(job)))
                if self.desk.not_needed(int(job)):
                    unheard |= {int(job)} if secret else set()
                    del state["cares"][job]
                    for one in open_.values():
                        if one.get("job") == int(job):
                            one |= {"back": 0} | ({"unheard": True} if secret else {})
        return unheard

    def _care_jobs(self) -> list[int]:
        """Those that aren't over yet."""
        return [j["id"] for j in self.desk.store.all("SELECT id FROM jobs WHERE topic=? AND state IN ('queued', 'running', 'waiting') ORDER BY id", TROUBLE)]

    def _cured(self, key: str, one: dict) -> bool:
        """Did the user say yes to what Friday offered for it, and did it work?"""
        done = self.desk.store.all("SELECT before FROM changes WHERE job=? AND state='done'", one["job"]) if "job" in one else []
        kind, _, name = key.partition(":")
        return any(name in json.loads(c["before"]).get("containers", [name]) for c in done) if kind == "app" else bool(done)

    def _waits_for_care(self, one: dict) -> bool:
        if "job" not in one:
            return one.get("tries", 0) < REPORT_TRIES
        job = self.desk.store.one("SELECT state, changed FROM jobs WHERE id=?", one["job"])   # Claude couldn't be reached, for example
        return job["state"] == "failed" and one["tries"] < REPORT_TRIES and self.desk.clock() - job["changed"] >= HOUR \
            and not self.desk.store.one("SELECT 1 FROM asks WHERE job=?", one["job"])

    def _switched_off(self) -> dict[str, str]:
        """The containers that are off because the user wanted it, and the names of their apps."""
        off: dict[str, dict] = {}
        for ask in self.desk.store.all(f"SELECT action, params, before FROM changes WHERE state='done' AND action IN {CHANGES} ORDER BY at"):
            if ask["action"] != "tidy":
                off[json.loads(ask["params"])["app"]] = json.loads(ask["before"]) if ask["action"] == "stop" else {}
        return {name: before["name"] for before in off.values() for name in before.get("containers", [])}

    def _cannot_look(self, word: str, why: Exception) -> None:
        now, state = self.desk.clock(), self._state()
        before = json.dumps(state)
        self._due[word] = now + EVERY["overview"]
        if word == "sites":   # their list comes from another program, and the server itself can be seen
            return
        since = self._blind.setdefault(word, now)
        log.warning("can't look at the server's %s: %s", word, why)
        if now - since >= BLIND_S and "blind" not in state["open"]:
            text = "I can't look at your server any more, so I can't warn you if something goes wrong there."
            state["open"]["blind"] = {"level": 1, "fine": "I can see your server again.", "text": text, "calm": 0}
            self._save(state, before, [text])

    # ---------- the weekly report ----------
    def report(self) -> None:
        now, state, desk = self.desk.clock(), self._state(), self.desk
        if FRIDAY not in desk.agents:
            return
        due, before = last_time(desk, "report", (REPORT_DAY, REPORT_HOUR)), json.dumps(state)
        week = f"weekly-{due:%Y-%m-%d}" if due else "none yet"
        if not state["week"]:   # the watch is new, so the first report comes the next time
            state["week"] = week
            self._save(state, before)
        if not due or state["week"] == week or now - due.timestamp() > REPORT_LATE_S:
            return
        last = None
        for n in range(1, REPORT_TRIES + 1):
            job = desk.store.one("SELECT * FROM jobs WHERE key=?", f"{week}-{n}")
            if job is None:
                waits = last and now - last["changed"] < HOUR
                if not (waits or desk.hold or desk.store.get("telegram") != "connected"):
                    desk.add_job(f"{week}-{n}", REPORT, FRIDAY, own=True, only={"actions": [], "app": ""})
                return
            if job["state"] not in ENDED:
                return
            last = job
            if job["state"] != "failed":
                break
        state |= {"week": week, "since": now, "disks": self._disks, "apps": self._now_there["apps"] or state.get("apps", {}),
                  "space": [*state.get("space", []), [now, self._now_there["space"]]][-WEEKS:]}
        with desk.store.together():
            if last["state"] == "failed":
                desk.store.insert("notices", created=now, text="Friday couldn't write its weekly report about your server. The "
                                                               "warnings work anyway. Ask me for it later if you want it.")
            self._save(state, before)

    async def week(self, _params: dict) -> str:
        """What Friday sees with the word "week"."""
        if not self.desk or not (state := self._state())["since"]:
            return "I have only just begun to watch, so there's nothing to tell about the last days yet."
        news = [line for _, line in self._news(state["since"])]
        changes = [line for _, line in self._changes(state["since"])]
        disks = ", ".join(f"{place} {full}%" for place, full in state["disks"].items())
        return "\n".join([f"what the user was told on Telegram since {_when(state['since'])}:",
                          *(news or ["  nothing, no problem came up"]),
                          "what was changed through you, after the user's yes:", *(changes or ["  nothing"]),
                          *(["what you looked at by yourself without telling the user, and why:", *quiet]
                            if (quiet := self._kept_quiet(state["since"])) else []),
                          *(["what was over by itself before you told the user of it:", *brief] if (brief := self._brief(state["since"])) else []),
                          "problems that are still there now:", *([f"  {p['text']}" for p in state["open"].values()] or ["  none"]),
                          "New open ports, logins from a new place, and apps that stopped would be in this list.",
                          *([f"switched off because the user wanted it: {', '.join(sorted(off))}"]
                            if (off := set(self._switched_off().values())) else []),
                          "what is different on the server since then:", *self._different(state.get("apps", {})),
                          f"how full the disks were then: {disks or 'unknown'}", *self._pace(state.get("space", []))])

    def _kept_quiet(self, since: float) -> list[str]:
        return [f"  {_when(j['changed'])} {'new versions' if j['topic'] == 'updates' else 'their Docker images'}: {clean_text(j['answer'], 300)}"
                for j in self.desk.store.all("SELECT topic, answer, changed FROM jobs WHERE quiet=1 AND changed>? ORDER BY changed", since)]

    def _brief(self, since: float) -> list[str]:
        return [f"  from about {_when(began)} to {datetime.fromtimestamp(ended):%H:%M}: {text}" for began, ended, text in self._state()["brief"] if ended > since]

    def _different(self, before: dict[str, str]) -> list[str]:
        now = self._now_there["apps"]
        if not now or not before:
            return ["  nobody can tell yet"]
        return [*(f"  new: {n}, which runs {now[n]}" for n in sorted(now.keys() - before.keys())), *(f"  gone: {n}" for n in sorted(before.keys() - now.keys())),
                *(f"  {n} has another version: {before[n]} before, {now[n]} now" for n in sorted(now.keys() & before.keys()) if now[n] != before[n])] or ["  no app is new or gone, and no version changed"]

    def _pace(self, space: list) -> list[str]:
        """How fast each disk fills up, over the last weeks."""
        lines, now = [], self.desk.clock()
        for place, (used, free) in self._now_there["space"].items():
            then = next(((at, there[place][0]) for at, there in space if place in there), None)
            if not then or now - then[0] < PACE_S:
                continue
            weeks = (now - then[0]) / (7 * DAY)
            more = (used - then[1]) / weeks
            pace = (f"grows by about {more:.1f} GB a week, so it's full in about {_long(free / more)}" if more >= 0.2 else
                    f"gets emptier, by about {-more:.1f} GB a week" if more <= -0.2 else "hardly grows")
            lines.append(f"the disk {place} {pace} (looking at the last {round(weeks * 7)} days)")
        return lines

    async def history(self, _params: dict) -> str:
        """What Friday sees with the word "history"."""
        if not self.desk or not (state := self._state())["since"]:
            return "I have only just begun to watch, so there's nothing to tell about the last days yet."
        begin = max(self.desk.clock() - KEEP_S, state.get("began") or state["since"])
        lines = [line for _, line in sorted([*self._news(begin), *self._changes(begin)])]
        return "\n".join([f"what the user was told and what was changed through you since {_when(begin)}, the newest last:",
                          *(lines or ["  nothing"]),
                          *(["what was over by itself before you told the user of it:", *brief] if (brief := self._brief(begin)) else []),
                          "Not in this list: what the user did without you, for example in Portainer, and short breaks of a few minutes."])

    def _news(self, since: float) -> list[tuple[float, str]]:
        return [(at, f"  {_when(at)} {'got worse' if mark == BAD else 'fine again'}: {text}")
                for at, mark, text in self._state()["news"] if at > since]

    def _changes(self, since: float) -> list[tuple[float, str]]:
        how = {"done": "Done", "failed": "It didn't work", "unknown": "Nobody can tell whether it was done"}
        return [(a["at"], f"  {_when(a['at'])} the user said yes to: {a['title']}, which "
                               f"{'you had offered by yourself' if a['own'] else 'they had asked for'}. {how[a['state']]}: "
                               f"{clean_text(a['result'], 300)}" + (f" Your reason for it: {clean_text(a['why'], 400)}" if a["own"] else ""))
                for a in self.desk.store.all("SELECT changes.*, asks.why, jobs.own FROM changes JOIN asks ON asks.id=changes.ask JOIN jobs ON "
                                             "jobs.id=changes.job WHERE changes.state IN ('done', 'failed', 'unknown') "
                                             f"AND changes.action IN {CHANGES} AND at>? ORDER BY at", since)]


def _long(weeks: float) -> str:
    return f"{weeks:.0f} weeks" if 1.5 <= weeks < 12 else "a week" if weeks < 1.5 else f"{weeks / 4.35:.0f} months" if weeks < 104 else "more than two years"


def _when(at: float) -> str:
    return f"{datetime.fromtimestamp(at):%A, %d %B, %H:%M}"


def _message(mark: str, texts: list[str]) -> str:
    texts = [clean_text(t, 300) for t in texts]
    many = "Friday sees {} problems on your server:" if mark == BAD else "Friday: {} things are fine again:"
    return f"{mark} " + (f"Friday: {texts[0]}" if len(texts) == 1 else "\n• ".join([many.format(len(texts)), *texts]))


def _next_morning(now: float) -> float:
    today = datetime.fromtimestamp(now).replace(hour=MORNING, minute=0, second=0, microsecond=0)
    return (today if today.timestamp() > now else today + timedelta(days=1)).timestamp()


def last_time(desk: Desk, what: str, usual: tuple[int, int]) -> datetime | None:
    """When something that comes once a week was due the last time: at the usual weekday and hour, or when the user wants it, see memory.py.
    None if they don't want it at all, or only since now at another time."""
    if not (when := desk.memory.when(FRIDAY, what, usual)):
        return None
    day, hour, since = when
    due = last_due(desk.clock(), day, hour)
    return due if due.timestamp() >= since else None


def last_due(now: float, day: int, hour: int) -> datetime:
    today = datetime.fromtimestamp(now)
    due = (today - timedelta(days=(today.weekday() - day) % 7)).replace(hour=hour, minute=0, second=0, microsecond=0)
    return due if due.timestamp() <= now else due - timedelta(days=7)
