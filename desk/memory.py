"""What an agent keeps in mind about the user and the server: short lines that it gets with every job.

Three kinds: what the user likes, facts that they told, and lessons from what it did. The user hears of each line in one message, with a button
that takes it back. A line can only make the agent plan differently. It never replaces a Yes, and nothing that is off limits opens by it. The
desk reads two things from a line: when the user wants to have what comes once a week, such as the report, and what they allowed once and for
all. Only their own press on "Always allow" can write the second, and only for what does no harm.

Nobody else can write here. A like or a fact needs the user's own words, and the desk looks whether they really said them. In a turn in
which the agent read something that others can write, such as the messages of an app, it can't keep or forget anything. `figures` in its
agent.toml are the looks without such text.
"""

import json
import re
import secrets

from actions import HIDDEN, Refused, answer_text, clean_text
from plans import changes

KINDS = {"like": "what the user wants", "fact": "what the user told", "lesson": "what you learned from what happened"}
ALLOWED = "allowed"     # the fourth kind: what the user allowed once and for all, with a button. It saves them a press, see second.py
MOST = 60               # lines, so that all of them fit into each job
LONGEST = 240           # letters
REGULAR = ("report", "updates", "images")   # what the desk begins by itself once a week, and a line can move to another time
DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


class Memory:
    def __init__(self, desk):
        self.desk, self.store = desk, desk.store
        self._read: set[tuple[int, int]] = set()   # the turns in which an agent read others' words

    def lines(self, agent: str) -> list[dict]:
        return self.store.all("SELECT id, kind, text, created, used FROM memories WHERE agent=? AND state='on' ORDER BY id", agent)

    def looked(self, mine: tuple[int, int], what: str) -> None:
        if what not in self.desk.agents[self.desk.still_mine(mine)["agent"]].figures:
            self._read.add(mine)

    def said(self, job: dict) -> str:
        """The user's own words in this job: what they said when they gave it, and what they wrote about its questions."""
        return " \n ".join([job["said"], *self.wrote(job["id"])])

    def wrote(self, job_id: int) -> list[str]:
        return [q["text"] for q in self.store.all("SELECT q.text FROM questions q JOIN asks a ON a.id=q.ask WHERE a.job=? ORDER BY q.id", job_id)]

    def _may(self, mine: tuple[int, int]) -> dict:
        job = self.desk.still_mine(mine)
        if mine in self._read:
            raise Refused("You have read text that others wrote in this turn, so you can't keep or forget anything now.")
        return job

    def remember(self, mine: tuple[int, int], kind: str, text: str, words: str = "", instead_of: list[int] = (),
                 regular: dict | None = None) -> dict:
        job = self._may(mine)
        if kind not in KINDS:
            raise Refused(f"'kind' is one of these: {', '.join(KINDS)}.")
        text, words = clean_text(text, LONGEST + 1).strip(), clean_text(words, 300).strip()
        if not text or len(text) > LONGEST:
            raise Refused(f"Write it in one short sentence, with {LONGEST} letters at most.")
        if HIDDEN in text:
            raise Refused("Passwords and keys are never kept.")
        noes = self.noes(job)
        if kind != "lesson" and not (_plain(words) and _plain(words) in _plain(self.said(job))) and noes < 3:
            raise Refused("'words' has to be what the user wrote, word for word. This isn't in their words, so you can't keep it.")
        regular = _regular(regular) if regular and kind == "like" else None
        lines = self.lines(job["agent"])
        if same := next((m for m in lines if _plain(m["text"]) == _plain(text)), None):
            return {"number": same["id"]}
        old = [m for m in lines if m["id"] in set(instead_of)]
        if len(old) != len(set(instead_of)):
            raise Refused("'instead_of' has a number that isn't in your memory.")
        if len(lines) - len(old) >= MOST:
            raise Refused(f"Your memory is full, it has room for {MOST} lines. Put some that belong together into one, with 'instead_of'.")
        with self.store.together():
            for m in old:
                self.store.update("memories", m["id"], state="replaced", settled=0)
            number = self.store.insert("memories", agent=job["agent"], kind=kind, text=text, job=job["id"], token=secrets.token_urlsafe(16),
                                       words=words or (f"No, {noes} times" if noes else ""), created=self.desk.clock(),
                                       instead_of=",".join(str(m["id"]) for m in old), regular=regular)
            self.store.log("remembered", job["id"], detail=text)
        self.desk.signal.fire()
        return {"number": number}

    def forget(self, mine: tuple[int, int], numbers: list[int]) -> dict:
        job = self._may(mine)
        if job["own"] and not self.said(job):
            raise Refused("Only the user can say that you should forget something.")
        mine_ = {m["id"]: m["text"] for m in self.lines(job["agent"])}
        if not numbers or not set(numbers) <= set(mine_):
            raise Refused("There's no line with this number.")
        with self.store.together():
            for n in set(numbers):
                self.store.update("memories", n, state="forgotten", settled=0, message=None)
                self.store.log("forgot", job["id"], detail=mine_[n])
        self.desk.signal.fire()
        return {"forgotten": [mine_[n] for n in sorted(set(numbers))]}

    def undo(self, token: str) -> str:
        """The button on the message about a line. It takes back what the agent did: to keep it, or to forget it."""
        m = self.store.one("SELECT * FROM memories WHERE token=?", token)
        if not m or m["state"] not in ("on", "forgotten"):
            return "This is closed."
        with self.store.together():
            if m["state"] == "forgotten":
                self.store.update("memories", m["id"], state="on", settled=0)
            else:
                self.store.update("memories", m["id"], state="undone", settled=0)
                for n in filter(None, m["instead_of"].split(",")):
                    self.store.update("memories", int(n), state="on", settled=0)
            self.store.log("taken back", m["job"], detail=m["text"])
        self.desk.signal.fire()
        return "I keep it." if m["state"] == "forgotten" else "Forgotten."

    def allow(self, agent: str, action, job: int) -> None:
        """The user pressed "Always allow". Only that button gets here, so an agent can't write such a line. They can take it back like the others."""
        if not self.allowed(agent, action):
            self.store.insert("memories", agent=agent, kind=ALLOWED, text=action.always, job=job, token=secrets.token_urlsafe(16), words="",
                              created=self.desk.clock())
            self.store.log("always allowed", job, detail=action.name)

    def disallow(self, agent: str, action, job: int) -> None:
        for m in self.store.all("SELECT id FROM memories WHERE agent=? AND kind=? AND text=? AND state='on'", agent, ALLOWED, action.always):
            self.store.update("memories", m["id"], state="undone", settled=0)
            self.store.log("not allowed any more", job, detail=action.name)

    def allowed(self, agent: str, action) -> bool:
        return bool(action.always and self.store.one("SELECT 1 FROM memories WHERE agent=? AND kind=? AND text=? AND state='on'", agent, ALLOWED, action.always))

    def when(self, agent: str, what: str, usual: tuple[int, int]) -> tuple[int, int, float] | None:
        """The weekday and hour for something that comes once a week, and since when that holds. None if the user doesn't want it at all."""
        for m in self.store.all("SELECT regular, created FROM memories WHERE agent=? AND state='on' AND regular IS NOT NULL ORDER BY id DESC", agent):
            if (r := json.loads(m["regular"]))["what"] == what:
                return (r["day"], r["hour"], m["created"]) if r["day"] is not None else None
        return *usual, 0

    def used(self, agent: str, numbers: list[int]) -> str:
        """The lines that a plan is based on, as they stand on its card."""
        found = [m for m in self.lines(agent) if m["id"] in set(numbers)][:3]
        for m in found:
            self.store.update("memories", m["id"], used=self.desk.clock())
        return " ".join(m["text"].rstrip(".") + "." for m in found)

    def tried_again(self, job_id: int) -> bool:
        """Was the same app changed more than once in this job? Then the first try didn't help, and that can be a lesson."""
        apps = [json.loads(c["params"]).get("app") for c in
                self.store.all("SELECT params FROM changes WHERE job=? AND state IN ('done', 'failed')", job_id)]
        return any(app and apps.count(app) > 1 for app in apps)

    def noes(self, job: dict) -> int:
        """How often the user said no to what this job asked last, or to the same change of the same app before. A newer version counts as
        the same."""
        last = self.store.one("SELECT * FROM asks WHERE job=? ORDER BY id DESC LIMIT 1", job["id"])
        if not last or last["state"] != "refused":
            return 0
        about = _about(last)
        return sum(bool(about & _about(a)) for a in self.store.all("SELECT action, params FROM asks WHERE state='refused'"))


def _regular(said: dict) -> str:
    """When something that comes once a week should come, as it's saved."""
    what, day = (str(said.get(k) or "").strip().lower() for k in ("what", "day"))
    if what not in REGULAR or day not in (*DAYS, "never"):
        raise Refused(f"In 'regular', 'what' is one of these: {', '.join(REGULAR)}. 'day' is a weekday or never.")
    try:
        hour = int(said["hour"]) if said.get("hour") is not None else 9
    except (TypeError, ValueError):
        hour = -1
    if not 0 <= hour <= 23:
        raise Refused("'hour' is a number from 0 to 23.")
    return json.dumps({"what": what, "day": None if day == "never" else DAYS.index(day), "hour": hour})


def _about(ask: dict) -> set[tuple]:
    return {(action, str(d.get("app") or sorted(d.items()))) for action, d in changes(ask)}


def _plain(text: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", answer_text(text, 20_000).lower()))
