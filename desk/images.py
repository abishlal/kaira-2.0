"""What could be better about the user's own images on Docker Hub, each with a text that they can give to Claude.

What is found follows plain rules, without AI: once a week next to Friday's report, and whenever the user asks. The desk reads what Docker Hub
tells about each image, some kilobytes, and never downloads one. It can't change anything there, and Friday repairs nothing itself. What the
user hears of it once a week is Friday's choice: it knows what they care about. Only a password or key is always told, and if Friday can't
be reached, they get all of it. Each thing comes up once, and again only if it gets worse. "That's fine as it is" makes it quiet for good.

Which images are the user's own stands on the server's list ("mine", the names of their accounts). Without that, this is off.
"""

import asyncio
import json
import logging
import math
import re
import time
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime

from actions import Action, Card, Refused
from core import IMAGES, Desk
from store import Store
from versions import HUB, NotThere, Versions, is_newer, moment, parts, place
from watch import DAY, FRIDAY, HOUR, REPORT_DAY, REPORT_HOUR, REPORT_LATE_S, last_time

log = logging.getLogger("desk.images")

OLD_S = 182 * DAY
BIG, BIG_PAGE = 400e6, 120e6   # bytes to download. The second one is for an image that only hands out the files of a website
TRIES = 3                      # an hour apart, if Docker Hub can't tell right now
WAIT_S = 30 * 60               # so long may Friday take to choose
NUMBER = re.compile(r"v?\d+(\.\d+){1,3}")

# ---------- settings that look like a password or key ----------
_SECRET = re.compile(r"(^|_)(PASS|PASSWD|PASSWORD|PASSPHRASE|SECRETS?|TOKEN|CREDENTIALS?|API_?KEY|(PRIVATE|SECRET|ACCESS|AUTH|MASTER|SERVICE|"
                     r"ENCRYPTION|SIGNING|JWT)_?KEY)(_|$)")
_HARMLESS = re.compile(r"PUBLIC|_(FILE|PATH|DIR|URL|URI|LENGTH|SIZE|EXPIRY|EXPIRES|EXPIRES_IN|TTL|ENABLED|NAME|HEADER|ID|ALGORITHM|TYPE|"
                       r"MINUTES|SECONDS|DAYS|HOURS)$")
_IN_PAGE = re.compile(r"^(VITE|REACT_APP|NG_APP|EXPO)_")   # these are in the website anyway, and such an API_KEY is often meant for everybody
_NOTHING = re.compile(r"(?i)|true|false|none|null|/.*|\$.*|<.*>|.*(dummy|placeholder|example|change[-_ ]?me|x{4}).*|your[-_ ].*")
_KEY = re.compile(r"\b(sk-|sk_live_|gh[opsu]_|github_pat_|glpat-|npm_|dckr_pat_|xox\w-|AKIA)[\w-]{10,}|-----BEGIN [A-Z ]*PRIVATE KEY|"
                  r"://[^\s/:@]+:[^\s/@$]+@")
_SET = re.compile(r"(?:^|[\s|])([A-Za-z_][A-Za-z0-9_]{0,60})=(\"[^\"]*\"|'[^']*'|\S*)")


def leaks(about: dict) -> list[str]:
    """The names of the settings in an image that look like a password or key. Never what they are."""
    found = set()
    config = about.get("config") or {}
    steps = [str(h.get("created_by") or "") for h in about.get("history") or []]
    said = [tuple(str(e).partition("=")[::2]) for e in config.get("Env") or []]
    said += [m.groups() for s in steps for m in _SET.finditer(s)]
    for name, value in said:
        name, value = re.sub(r"[^A-Za-z0-9_]", "", name)[:60], value.strip("\"'")
        big = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).upper()
        if _NOTHING.fullmatch(value):
            continue
        by_name = _SECRET.search(big) and not _HARMLESS.search(big) and not (_IN_PAGE.match(big) and re.search(r"API_?KEY", big))
        if by_name or _KEY.search(value):
            found.add(name)
    more = [*steps, *(str(v) for v in (config.get("Labels") or {}).values())]
    if not found and any(_KEY.search(text) for text in more):
        found.add("one of its build steps")
    return sorted(found)


# ---------- the rules ----------
@dataclass(frozen=True)
class Runs:
    """One image, as the server runs it."""
    name: str                      # on Docker Hub: you/site
    tag: str
    made: str = ""                 # the day
    prints: frozenset[str] = frozenset()   # its fingerprints. The same version on Docker Hub has one of them
    user: str = ""                 # who its program runs as, if that was said
    healthy: bool = False          # it has a health check, from the image or from its setup

    @property
    def label(self) -> str:
        return self.name if self.tag == "latest" or NUMBER.fullmatch(self.tag) else f"{self.name}:{self.tag}"


@dataclass(frozen=True)
class Thing:
    """One thing that could be better about one image. If `grade` grows, or is another text, it got worse."""
    kind: str
    label: str
    grade: float | str = 1
    about: dict = field(default_factory=dict, compare=False)

    @property
    def key(self) -> str:
        return f"{self.label} {self.kind}"


def is_live(runs: Runs, hub: dict, numbers: list[str]) -> bool:
    """The server surely runs the newest one that is on Docker Hub. Without a fingerprint or a number nobody can say that."""
    if NUMBER.fullmatch(runs.tag):
        return bool(numbers) and not any(is_newer(runs.tag, n) for n in numbers)
    return hub["print"] in runs.prints or hub.get("one") in runs.prints


def day(at: float) -> str:
    d = datetime.fromtimestamp(at)
    return f"{d.day} {d:%B %Y}"


def judge(runs: Runs, hub: dict, numbers: list[str], now: float) -> list[Thing]:
    """`hub`: what Docker Hub says about its newest version. `numbers`: its versions with a number, the newest one last."""
    found, config, made = [], hub.get("config") or {}, moment(hub.get("created"))
    add = lambda kind, grade=1, **about: found.append(Thing(kind, runs.label, grade, about))   # noqa: E731
    for name in leaks(hub):
        add(f"secret {name}", name=name)
    if NUMBER.fullmatch(runs.tag):
        if newer := [n for n in numbers if is_newer(runs.tag, n)]:
            add("not-live", newer[-1], new=newer[-1], old=runs.tag)
    else:
        same = hub["print"] in runs.prints or hub.get("one") in runs.prints
        on = f"{datetime.fromtimestamp(made, UTC):%Y-%m-%d}" if made else ""   # the server knows only the day of the one that runs
        if runs.made and not same and (on > runs.made or (on == runs.made and runs.prints)):
            add("not-live", hub["print"], new=f"the one from {day(made)}", old=f"the one from {day(datetime.fromisoformat(runs.made).timestamp())}")
        if numbers:
            add("use-number", number=numbers[-1], tag=runs.tag)
        else:
            add("no-number")
    if made and now - made > OLD_S:
        add("old", int((now - made) // OLD_S), made=day(made))
    if all(re.fullmatch(r"(root|0)?(:.*)?", u) for u in (str(config.get("User") or ""), runs.user)):
        add("administrator")
    if not runs.healthy and (config.get("Healthcheck") or {}).get("Test") in (None, [], ["NONE"]):
        add("no-health-check")
    page = any("nginx" in str(h.get("created_by")).lower() for h in hub.get("history") or [])
    if (size := hub["bytes"]) > (most := BIG_PAGE if page else BIG):
        add("big", int(math.log(size / most, 1.5)), size=round(size / 1e6))
    return found


# ---------- in words ----------
def short(label: str) -> str:
    return label.partition("/")[2]


def names(all_: Iterable[str]) -> str:
    all_ = list(dict.fromkeys(all_))
    return " and ".join([", ".join(all_[:-1]), all_[-1]] if all_[1:] else all_)


# in the order of their weight
KINDS = ("secret", "not-live", "no-number", "use-number", "old", "administrator", "no-health-check", "big")


def in_words(things: list[Thing]) -> list[tuple[str, str, str, str]]:
    """One entry for each kind: the kind, what is wrong, a text for Claude, and what only the user can do."""
    result = []
    for kind in KINDS:
        all_ = [t for t in things if t.kind.partition(" ")[0] == kind]
        if not all_:
            continue
        labels = list(dict.fromkeys(t.label for t in all_))
        who, mine, many = names(short(n) for n in labels), names(labels), len(labels) > 1
        have, image, it = ("have", "images", "they") if many else ("has", "image", "it")
        wrong, claude, you = "", "", ""
        match kind:
            case "secret":
                of = {n: names(t.about["name"] for t in all_ if t.label == n) for n in labels}
                wrong = " ".join(f"{short(n)} has something built in that looks like a password or key: {of[n]}." for n in labels)
                wrong += f" Whoever can download the {image} can read that."
                claude = (f"In my Docker {image} {mine}, something that looks like a password or key is built in "
                          f"({'; '.join(f'{short(n)}: {of[n]}' for n in labels)}). Check whether it's a real one, but never write it down "
                          "anywhere. If it is, take it out of the Dockerfile and the build, let the app get it only when it starts, and check "
                          "whether it's in the Git history, too.")
                you = "If it's a real one, make a new one and end the old one, because the old one can be known already."
            case "not-live":
                wrong = " ".join(f"Your server runs {t.about['old']} of {short(t.label)}, and on Docker Hub there is {t.about['new']}." for t in all_)
                you = "If you want the new one live, open the app in Portainer and update it there. Let it load the image again."
            case "no-number":
                wrong = (f"{who} {have} no version numbers on Docker Hub, such as 1.4.0. So there's no way back if a new one breaks, and Friday "
                         f"can't update {'them' if many else 'it'} for you.")
                claude = (f"Give my Docker {image} {mine} a version number such as 1.0.0 each time {it} {'are' if many else 'is'} built, and "
                          "publish that next to latest. Take the number from one place in the project, and tell me how I raise it.")
            case "use-number":
                wrong = " ".join(f"{short(t.label)} has version numbers now, the newest is {t.about['number']}, but your server runs "
                                 f"'{t.about['tag']}'." for t in all_)
                you = "Put the number into the app's setup in Portainer. Then tell Claude to let Friday update it."
            case "old":
                wrong = " ".join(f"{short(t.label)} was last built on {t.about['made']}." for t in all_)
                wrong += f" What {it} {'are' if many else 'is'} built on most likely has known faults by now."
                claude = (f"Build my Docker {image} {mine} again, on the newest version of what {it} {'are' if many else 'is'} built on. Update "
                          "the packages inside, too, but without a big step, test everything, and publish it with a new version number.")
            case "administrator":
                wrong = f"The program in {who} runs as administrator. If somebody breaks into it, that does more harm."
                claude = (f"Let the program in my Docker {image} {mine} run as a normal user and not as root. Make sure that it can still write "
                          "where it has to and that it listens on a port above 1024. If its port changes, tell me what I have to change in "
                          "Portainer. Test it before you publish it.")
            case "no-health-check":
                wrong = f"{who} {have} no health check, so nobody notices if {it} {'hang' if many else 'hangs'}."
                claude = (f"Add a health check to my Docker {image} {mine}. It should ask the app itself whether it works, use only what is in the "
                          "image already, and give the app enough time to start.")
            case "big":
                wrong = " ".join(f"{short(t.label)} is a download of {t.about['size']} MB, which is a lot for such an app." for t in all_)
                claude = (f"Make my Docker {image} {mine} smaller. Build in one step and take only the result into a small image, without the tools "
                          "and packages that are only needed for building. Check that the app still works, and tell me the size before and after.")
        result.append((kind, wrong, claude, you))
    return result


def _lines(things: list[Thing], marks: bool = False) -> str:
    entries = []
    for n, (kind, wrong, claude, you) in enumerate(in_words(things), 1):
        entries.append("\n".join([f"{n}. {f'[{kind}] ' if marks else ''}{wrong}", *([f"For Claude: “{claude}”"] if claude else []),
                                  *([f"For you: {you}"] if you else [])]))
    return "\n\n".join(entries)


# ---------- looking and telling ----------
class Images:
    def __init__(self, eyes, hands, versions: Versions, store: Store):
        self._eyes, self._hands, self._versions, self._store, self.desk = eyes, hands, versions, store, None
        self.looks = {"my-images": self.look}
        self.actions = [Quiet(self)] if hands else []

    def state(self) -> dict:
        """`told`: what the user heard of, and how bad it was. `fine`: what they don't want to hear of again. `new`: what Friday chooses from."""
        return self._store.get("images") or {"week": "", "tries": 0, "next": 0, "told": {}, "fine": []}

    async def _mine(self) -> tuple[list[Runs], set[str]]:
        """The user's own images that the server runs, and those that Friday may update."""
        answer = await self._hands.look(do="apps") if self._hands else {}
        accounts = {str(a).strip("/").lower() for a in answer.get("mine") or []}
        if not accounts:
            raise Off("The server's list doesn't say which images are the user's own, so I can't check them.")
        text = await self._eyes.look("images", {})
        if not text.startswith("container | image | "):
            raise Refused("The script on the server can't tell yet which images run there.")
        found: dict[tuple[str, str], Runs] = {}
        for line in text.splitlines()[1:]:
            if len(row := [p.strip() for p in line.split(" | ")]) != 6:
                continue
            _, image, prints, made, user, check = row
            image, _, exact = image.partition("@")
            name, colon, tag = image.rpartition(":")
            name, tag = (name, tag) if colon and "/" not in tag else (image, "" if exact else "latest")
            host, name = place(name)
            if host != HUB or name.partition("/")[0].lower() not in accounts or not tag:
                continue
            one = Runs(name, tag, made if re.fullmatch(r"\d{4}-\d\d-\d\d", made) else "",
                       frozenset(re.findall(r"@(sha256:[0-9a-f]{64})", prints)), "" if user == "-" else user, check == "yes")
            if (was := found.get((name, tag))) is None or one.made < was.made:   # if two apps run different ones, the older one counts
                found[name, tag] = one
        can = {place(a["image"])[1] for a in answer["apps"].values() if "update" in a["may"]} if answer["can_update"] else set()
        return [found[k] for k in sorted(found)], can

    async def _one(self, runs: Runs) -> tuple[list[Thing], bool]:
        numbers = await self._versions.numbers(runs.name, NUMBER)
        newer = [n for n in numbers if is_newer(runs.tag, n)]
        hub = await self._versions.described(runs.name, newer[-1] if newer else runs.tag, often=True)
        return judge(runs, hub, numbers, self.desk.clock() if self.desk else time.time()), is_live(runs, hub, numbers)

    async def find(self) -> tuple[list[Thing], list[str], list[str], list[str], list[str]]:
        """What could be better, the images that were looked at, those that Docker Hub doesn't show, those that it can't tell about now,
        and those of which the server surely runs the newest one."""
        mine, can = await self._mine()
        answers = await asyncio.gather(*(self._one(r) for r in mine), return_exceptions=True)
        things, seen, hidden, later, live = [], [], [], [], []
        for runs, a in zip(mine, answers):
            if isinstance(a, NotThere):
                hidden.append(runs.label)
            elif isinstance(a, Refused):
                later.append(runs.label)
            elif isinstance(a, BaseException):
                raise a
            else:
                seen.append(runs.label)
                live += [runs.label] if a[1] else []
                things += [replace(t, kind="asked") if t.kind == "not-live" and runs.name in can else t for t in a[0]]   # see updates.py
        return things, seen, hidden, later, live

    async def look(self, _params: dict) -> str:
        things, seen, hidden, later, live = await self.find()
        fine = set(self.state()["fine"])
        waits = [t for t in things if t.kind == "asked"]
        unclear = [n for n in seen if n not in live and n not in {t.label for t in things if t.kind in ("asked", "not-live")}]
        open_, quiet = [t for t in things if t.key not in fine and t not in waits], [t for t in things if t.key in fine]
        bad = {t.label for t in open_}
        return "\n\n".join([
            f"the user's own images on Docker Hub that run on the server: {names(seen + hidden + later) or 'none'}",
            _lines(open_, marks=True) or "Nothing has to be better.",
            *([f"The server runs the newest one that is on Docker Hub of: {names(live)}"] if live else []),
            *([f"I can't tell whether the server runs the newest one of: {names(unclear)}"] if unclear else []),
            *([f"There's a newer {t.label} on Docker Hub, {t.about['new']}, and the server runs {t.about['old']}. The user is asked about it on a "
               "Saturday, or you can ask now" for t in waits]),
            *([f"nothing to say about: {names(good)}"] if (good := [n for n in seen if n not in bad]) and open_ else []),
            *([f"the user said that this is fine as it is: {'; '.join(w for _, w, _, _ in in_words(quiet))}"] if quiet else []),
            *([_hidden(hidden)] if hidden else []),
            *([f"Docker Hub can't tell right now about: {names(later)}"] if later else [])])

    async def round(self, desk: Desk) -> None:
        self.desk = desk
        if FRIDAY not in desk.agents or desk.hold or desk.store.get("telegram") != "connected" \
                or not (due := last_time(desk, IMAGES, (REPORT_DAY, REPORT_HOUR))):
            return
        now, state = desk.clock(), self.state()
        week = f"{due:%Y-%m-%d}"
        if not state["week"]:   # like the first report, at the end of this week
            return self._store.set("images", state | {"week": week})
        if state["week"] == week or now - due.timestamp() > REPORT_LATE_S or now < state["next"]:
            return
        state |= {"tries": state["tries"] + 1, "next": now + HOUR}
        over = state["tries"] >= TRIES
        try:
            things, seen, hidden, later, _ = await self.find()
        except Off:
            return self._store.set("images", state | {"week": week, "tries": 0, "next": 0})
        except Refused as e:
            log.info("no check of the images: %s", e)
            return self._store.set("images", state | ({"week": week, "tries": 0, "next": 0} if over else {}))
        if later and not over:
            return self._store.set("images", state)
        things = [t for t in things if t.kind != "asked"] + [Thing("hidden", label) for label in hidden]
        told, fine = state["told"], set(state["fine"])
        new = [t for t in things if t.key not in fine and (t.key not in told or worse(told[t.key], t.grade))]
        gone = {k for k in told if k.partition(" ")[0] in seen} - {t.key for t in things}   # repaired. If it comes back, it's news again
        state |= {"week": week, "tries": 0, "next": 0,
                  "told": {k: g for k, g in told.items() if k not in gone} | {t.key: t.grade for t in things if t.key not in fine},
                  "new": [asdict(t) for t in new]}
        with desk.store.together():
            if new and desk.here(FRIDAY):
                desk.add_job(f"{IMAGES}-{week}", "Your weekly look at the user's own Docker images found this: "
                             + " ".join(f"{n}. {wrong}" for n, wrong in enumerate(_found(new), 1)) + " Pick what they should hear of.",
                             FRIDAY, own=True, topic=IMAGES, only={"actions": []}, facts=message(new), within=WAIT_S)
            elif new:
                desk.store.insert("notices", text=message(new), created=now)
            self._store.set("images", state)
        desk.signal.fire()

    def picked(self, numbers: list[int], words: str) -> str:
        """The message about what Friday chose. A password or key that's built in is always in it."""
        new = [Thing(**t) for t in self.state().get("new", [])]
        kinds = _kinds(new)
        chosen = {k for n, k in enumerate(kinds, 1) if n in numbers or k == "secret"}
        return message([t for t in new if _kind(t) in chosen], words if numbers else "") if chosen else ""


class Off(Refused):
    """Nobody wants this check."""


def worse(before: float | str, now: float | str) -> bool:
    return now != before if isinstance(now, str) or isinstance(before, str) else now > before


def _hidden(labels: list[str]) -> str:
    return (f"Docker Hub shows me nothing about {names(labels)}. If that's a private one, I need a key that may only read. Ask Claude for the "
            "command.")


def _kind(t: Thing) -> str:
    return t.kind.partition(" ")[0]


def _kinds(things: list[Thing]) -> list[str]:
    """The kinds in the order in which they are told. One that Docker Hub doesn't show comes last."""
    return [k for k in (*KINDS, "hidden") if k in {_kind(t) for t in things}]


def _found(things: list[Thing]) -> list[str]:
    """What is wrong, one text for each kind."""
    hidden = [t.label for t in things if t.kind == "hidden"]
    return [*(wrong for _, wrong, _, _ in in_words([t for t in things if t.kind != "hidden"])), *([_hidden(hidden)] if hidden else [])]


def message(new: list[Thing], words: str = "") -> str:
    hidden, things = [t.label for t in new if t.kind == "hidden"], [t for t in new if t.kind != "hidden"]
    n = len(in_words(things))
    return "\n\n".join([f"🐳 Friday: {words}" if words else f"🐳 Friday: {n} thing{'s' * (n > 1)} about your Docker images." if n else "🐳 Friday:",
                        *([_lines(things)] if n else []), *([_hidden(hidden)] if hidden else []),
                        *(["Copy a text to Claude to have it repaired. If something is fine as it is, tell Kaira, and I won't mention it again."]
                          if n else [])])


class Quiet(Action):
    """The user is fine with something. From then on they don't hear of it again."""
    name = "quiet"

    def __init__(self, images: Images):
        self._images = images

    def clean(self, params):
        what, image = (str(params.get(k) or "").strip().lower() for k in ("what", "image"))
        if what not in KINDS:
            raise Refused(f"'what' has to be one of the words in brackets that 'my-images' shows: {', '.join(KINDS)}.")
        return {"what": what, "image": image[:500]}

    async def exact(self, params):
        """All that it covers right now, by name. So a new password in an image is news again."""
        things, *_ = await self._images.find()
        fine, said = set(self._images.state()["fine"]), set(re.split(r"[,\s]+", params["image"])) - {"", "and"}
        if wrong := said - {n.lower() for t in things for n in (t.label, short(t.label))}:
            raise Refused(f"There's nothing in 'my-images' about {names(sorted(wrong))}.")
        keys = sorted(t.key for t in things if t.kind.partition(" ")[0] == params["what"] and t.key not in fine
                      and (not said or said & {t.label.lower(), short(t.label).lower()}))
        if not keys:
            raise Refused("There's nothing like that to be quiet about. Look at 'my-images' again.")
        return {"what": params["what"], "keys": keys}

    async def before(self, params):
        things, *_ = await self._images.find()
        return {"wrong": " ".join(w for _, w, _, _ in in_words([t for t in things if t.key in params["keys"]]))}

    def card(self, params, before):
        return Card("stop telling you about this", "you don't hear of it again, also not if it gets worse. It still shows when you ask",
                    "nothing changes", before["wrong"], risky=params["what"] == "secret")

    async def do(self, params, key):
        state = self._images.state()
        self._images._store.set("images", state | {"fine": sorted({*state["fine"], *params["keys"]})})
        return "OK, you won't hear of it again."

    async def check(self, params, before, key):
        return set(params["keys"]) <= set(self._images.state()["fine"])


def read_login(file) -> tuple[str, str] | None:
    """The user's name on Docker Hub and a key that may only read. Only for private images, see connect_hub.py."""
    try:
        saved = json.loads(file.read_text())
        return saved["user"], saved["token"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
