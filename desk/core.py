"""The desk's rules: which job runs, what an agent may ask, and what a Yes allows. No AI and no network in here.

A job goes queued -> running -> waiting (for the user) -> queued -> running ... and ends as finished, failed, stopped or
unanswered. A question goes waiting -> approved -> doing -> done. It can also end as refused, expired, failed, changed,
replaced, interrupted, stopped, over (nobody needs it any more) or unknown.

Every step is saved before it happens. After a power cut, `recover` and `step` look at what is really true and carry on
from there. An action is never simply repeated.
"""

import asyncio
import hashlib
import json
import logging
import secrets
import time
import tomllib
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import plans
from actions import CUT, Action, ActionFailed, Refused, StillBusy, answer_text, canonical, clean_text
from memory import Memory
from store import Store

log = logging.getLogger("desk")

ENDED = ("finished", "failed", "stopped", "unanswered")
ANSWERED = ("waiting", "approved", "doing", "done", "failed", "refused", "unknown")  # asking the same again gives this
MAX_OPEN_JOBS = 20
MAX_ANSWER = 12_500      # what Kaira or an agent gets to read of an answer
SHORT_ANSWER = 600       # ...and what the list of jobs shows of it
MAX_WHY = 6000           # an agent's reason; the user gets all of it
MAX_ASKS = 12            # questions per job, so an agent that goes in circles can't flood the user
OWN_ASK_S = 12 * 3600    # a question that the user didn't expect stays open for this long
MAX_TRIES = 3            # an agent that stops in the middle gets the job this many times
LOOK_LIMIT_S = 60
ACTION_LIMIT_S = 15 * 60
LOOK_BACK_S = 10 * 60    # after an interruption, how long to keep trying to find out whether an action was done
MAX_CHAIN = 2            # jobs that Kaira may add by herself after one that the user asked for
HERE_S = 30              # an agent that lost its connection for no longer than this still counts as here
AWAKE_S = 40             # Kaira counts as running for this long after she was last heard
ANSWER_LIMIT_S = 210     # she has this long to answer what the user wrote. After that it counts as lost
CANT_JUDGE = "I couldn't check whether it's needed."
REPORT = "Give me the weekly report about my server."   # the job for it, which nobody has to ask for
TROUBLE, UPDATES, IMAGES = "trouble", "updates", "images"   # what the desk's own jobs are about, see watch.py, updates.py and images.py
UNCLEAR = "I was interrupted and can't tell whether it was done. Please have a look."
LATE_S = 60              # a Yes that couldn't be carried out within this time after the question ran out is void
BEGINS_LATE_S = 3600     # the same for a plan that should begin later: after that time


def checkpoint(_name: str) -> None:
    """Does nothing. The tests stop the desk at these points."""


@dataclass(frozen=True)
class Agent:
    id: str
    name: str
    about: str
    actions: tuple[str, ...]
    looks: tuple[str, ...]
    figures: tuple[str, ...] = ()   # those of them that show nothing that others can write, see memory.py
    minutes: int = 15        # time limit for one turn
    may_wake: bool = False   # may its urgent questions make a sound at night
    acting: dict = field(default_factory=dict)   # what it can do on top of that if this desk can act there, see main.py
    second: dict = field(default_factory=dict)   # the same for the user's second server
    acts: bool = False       # can it change something, and not only look


def load_agents(folder: Path) -> dict[str, Agent]:
    agents = {}
    for file in sorted(folder.glob("*/agent.toml")):
        d = tomllib.loads(file.read_text(encoding="utf-8"))
        agents[file.parent.name] = Agent(file.parent.name, d["name"], d["about"], tuple(d.get("actions", ())),
                                         tuple(d.get("looks", ())), tuple(d.get("figures", ())), d.get("minutes", 15),
                                         d.get("may_wake", False), d.get("acting", {}), second=d.get("second", {}))
    return agents


@dataclass
class Course:
    """How a job has gone so far, as Kaira tells it on Telegram."""
    steps: list[tuple[float, str, str]]   # when, a mark, and what happened
    now: str = ""            # what happens right now
    end: str = ""            # finished, failed, stopped, unanswered or refused. Empty as long as it isn't over
    changed: float = 0


class Signal:
    """Wakes everyone who is waiting for something to change."""

    def __init__(self):
        self._event = asyncio.Event()

    def fire(self) -> None:
        self._event.set()
        self._event = asyncio.Event()

    async def wait(self, seconds: float) -> None:
        try:
            await asyncio.wait_for(self._event.wait(), seconds)
        except TimeoutError:
            pass


class Desk:
    def __init__(self, store: Store, actions: list[Action], looks: dict, agents: dict[str, Agent], clock=time.time):
        self.store, self.agents, self.clock = store, agents, clock
        self.actions = {a.name: a for a in actions}
        self.actions[plans.PLAN] = plans.Plan(self.actions, clock)
        self.plans = plans.Plans(self)
        self.memory = Memory(self)
        self.looks = looks
        self.signal = Signal()
        self._lost: dict[str, float] = {}   # since when it can't be checked whether an action was done
        self._begun: dict[int, float] = {}  # when Kaira began to tell how a job went
        self._connected: Counter[str] = Counter()   # the agents' open connections
        self._left: dict[str, float] = {}
        self.kaira_seen = 0.0    # when she last asked for something
        self.watch = None        # what looks after the user's server by itself, see watch.py
        self.movies = None       # the links that the user sends, if there's a second server for movies, see movies.py
        for agent in agents.values():
            if unknown := (set(agent.actions) - set(self.actions)) | (set(agent.looks) - set(looks)):
                raise ValueError(f"agent {agent.id} lists unknown actions: {', '.join(sorted(unknown))}")

    # ---------- Kaira's side: jobs ----------
    @property
    def hold(self) -> bool:
        return self.store.get("hold", False)

    def add_job(self, key: str, text: str, agent: str | None = None, follow: dict | None = None,
                after: int | None = None, own: bool = False, only: dict | None = None, topic: str = "", facts: str = "",
                within: float | None = None) -> dict:
        """`follow`: Kaira keeps the user posted about it on Telegram. It has their name, whether they asked there, and what they `said`.
        `after`: the job that just ended, if Kaira goes on by herself, without a new word from the user.
        `own`: the desk itself wants it, see watch.py. The answer goes to Telegram as it is, and Kaira has nothing to add.
        `only`: the `actions` that the agent may ask for in this job, and which details they must have, such as the one `app`.
        `facts`: what the user has to hear about it in any case. The agent puts the reason to it. If it can't, or not `within` so many seconds,
        they get just that."""
        if job := self.store.one("SELECT * FROM jobs WHERE key=?", key):
            return self.job(job["id"])  # Kaira didn't hear the first answer and asks again
        if self.hold:
            raise Refused("Friday is stopped. The user can let it work again with /go on Telegram.")
        if not (text := clean_text(text, 2000)):
            raise Refused("The job is empty.")
        if agent is None and len(self.agents) == 1:
            agent = next(iter(self.agents))
        if agent not in self.agents:
            raise Refused("Say which agent should do it: "
                          + "; ".join(f"{a.id} ({a.about})" for a in self.agents.values()) + ".")
        if len(self._jobs("state IN ('queued', 'running', 'waiting')")) >= MAX_OPEN_JOBS:
            raise Refused("There are too many open jobs already.")
        for same in [] if topic else self.store.all("SELECT id FROM jobs WHERE agent=? AND lower(text)=lower(?) ORDER BY id DESC", agent, text):
            if (job := self.job(same["id"]))["state"] not in ENDED:
                return job   # word for word what is being worked on already, so it was handed over twice by mistake
        chain = 0
        if after is not None:
            if not self.job(after)["may_go_on"]:
                raise Refused("You can't go on by yourself here. Only the user can ask for more.")
            chain = self.store.one("SELECT chain FROM jobs WHERE id=?", after)["chain"] + 1
        now, about = self.clock(), follow or {}
        with self.store.together():
            job_id = self.store.insert("jobs", key=key, agent=agent, text=text, created=now, changed=now,
                                       follow=int(follow is not None), greet=clean_text(about.get("name"), 40),
                                       chat=int(bool(about.get("chat"))), chain=chain, own=int(own), said=clean_text(about.get("said"), 1500),
                                       only=only and json.dumps(only), topic=topic, facts=facts, due=now + within if within else None)
            self.store.log("job added", job_id)
        checkpoint("job saved")
        self.signal.fire()
        return self.job(job_id)

    def _jobs(self, where: str, *args) -> list[dict]:
        return self.store.all(f"SELECT * FROM jobs WHERE {where} ORDER BY id", *args)

    def job(self, job_id: int) -> dict:
        """A job as Kaira sees it, with its whole answer. `refused`: the user said no to what it asked last. `begun`: something was
        changed for it, or is being changed. `chat`: they asked for it on Telegram. `trouble`: nobody asked, the desk saw something wrong.
        `facts`: what that is, if they haven't heard of it yet."""
        job = self.store.one("SELECT * FROM jobs WHERE id=?", job_id)
        if not job:
            raise Refused("There is no such job.")
        ask = self.store.one("SELECT title FROM asks WHERE job=? AND state='waiting'", job_id)
        last = self.store.one("SELECT state FROM asks WHERE job=? ORDER BY id DESC LIMIT 1", job_id)
        refused = bool(last and last["state"] == "refused")
        may_go_on = job["state"] in ("finished", "failed") and not self.hold and job["chain"] < MAX_CHAIN and not refused
        so_far = self._so_far(job_id) if job["state"] not in ENDED and job["follow"] else []
        return {"id": job["id"], "agent": self._name(job), "text": job["text"], "state": job["state"],
                "answer": job["answer"], "told": bool(job["told"]), "question": ask["title"] if ask else None,
                "refused": refused, "begun": bool(self._begun_changes(job_id)), "chat": bool(job["chat"]), "may_go_on": may_go_on,
                "so_far": so_far, "trouble": job["topic"] == TROUBLE, "facts": job["facts"],
                "created": job["created"], "changed": job["changed"]}

    def _begun_changes(self, job_id: int) -> list[dict]:
        return self.store.all("SELECT title, state, action, params FROM changes WHERE job=? AND state IN ('doing', 'done') ORDER BY ask", job_id)

    def _can_stop(self, change: dict) -> bool:
        return change["action"] in self.actions and self.actions[change["action"]].stop(json.loads(change["params"]))

    def course(self, job_id: int) -> Course:
        """How it has gone so far. Worked out afresh each time."""
        job, c, last = self.store.one("SELECT * FROM jobs WHERE id=?", job_id), Course([]), None
        who = self._name(job)
        marks = {"done": ("✅", "Done: "), "failed": ("❌", "It didn't work: "), "refused": ("👌", "You said no: "),
                 "expired": ("⌛", "No answer in time: "), "unknown": ("⚠️", "I can't tell whether it was done: "),
                 "skipped": ("⏭", "Left out, because it wasn't needed: ")}
        for last in self.store.all("SELECT * FROM asks WHERE job=? AND state NOT IN ('replaced', 'changed', 'interrupted') "
                                   "ORDER BY id", job["id"]):
            for one in self.plans.steps(last["id"]) or [{**last, "changed": last["decided"] or job["changed"]}]:
                if one["state"] in marks:
                    mark, said = marks[one["state"]]
                    c.steps.append((one["changed"], mark, said + one["title"]))
        if job["state"] in ENDED:
            c.end = "refused" if last and last["state"] == "refused" else job["state"]
        elif self._open_question(job["id"]):
            c.now = f"{who} is looking into your question."
        elif last and last["state"] == "waiting":
            c.now = f"{who} wants to {last['title']}. The question is below and waits for your Yes."
        elif last and last["state"] == "approved" and (last["begins"] or 0) > self.clock():
            c.now = f"You said yes, and {last['effect']}: {last['title']}."
        elif last and last["state"] in ("approved", "doing"):
            step = next((s for s in self.plans.steps(last["id"]) if s["state"] in ("doing", "asking", "todo")), last)
            c.now = (f"{who} looks whether this is needed: {step['title']}." if step["state"] == "asking" else
                     f"You said yes, and the next step comes on {plans.when(step['due'])}: {step['title']}."
                     if step["state"] == "todo" and (step["due"] or 0) > self.clock() else
                     f"You said yes, so this happens now: {step['title']}.")
        else:
            c.now = f"{who} is on it."
        c.changed = job["changed"]
        return c

    def _so_far(self, job_id: int) -> list[str]:
        course = self.course(job_id)
        return [f"{time.strftime('%H:%M', time.localtime(at))} {text}" for at, _, text in course.steps] + [f"now: {course.now}"]

    def _name(self, job: dict) -> str:
        """An agent that is gone still has its old jobs. Until the end of 2026, Kaira had some in her own name, too."""
        agent = self.agents.get(job["agent"])
        return agent.name if agent else "Kaira" if job["agent"] == "kaira" else f"The {job['agent']} agent"

    def overview(self) -> dict:
        ids = self.store.all("SELECT id FROM jobs WHERE id IN (SELECT id FROM jobs ORDER BY id DESC LIMIT 10) "
                             f"OR (told='' AND state IN {ENDED}) OR state NOT IN {ENDED} ORDER BY id DESC LIMIT 30")
        jobs = [self.job(r["id"]) for r in ids]
        for job in jobs:
            if len(job["answer"] or "") > SHORT_ANSWER:
                job["answer"] = job["answer"][:SHORT_ANSWER] + CUT
        return {"jobs": jobs, "hold": self.hold,
                "telegram": self.store.get("telegram", "not connected"),
                "agents": [{"id": a.id, "name": a.name, "about": a.about, "acts": a.acts, "here": self.here(a.id)}
                           for a in self.agents.values()],
                "troubles": self.watch.troubles() if self.watch else []}

    def arrived(self, agent: str) -> None:
        self._connected[agent] += 1

    def left(self, agent: str) -> None:
        self._connected[agent] -= 1
        self._left[agent] = self.clock()

    def here(self, agent: str) -> bool:
        """Is its program running?"""
        return self._connected[agent] > 0 or self.clock() - self._left.get(agent, 0) < HERE_S

    def told(self, job_id: int, how: str) -> None:
        job = self.store.one("SELECT * FROM jobs WHERE id=?", job_id)
        if job and job["state"] in ENDED and not job["told"]:
            self.store.update("jobs", job_id, told=how)
            self.signal.fire()

    def begin_to_tell(self, job_id: int) -> None:
        """Kaira is about to say how it went. If she never gets to the end, bot.py says it a little later."""
        self._begun[job_id] = self.clock()

    def waits_since(self, job: dict) -> float:
        """Since when the user could have heard from her how it went."""
        return max(job["changed"], self._begun.get(job["id"], 0))

    # ---------- the user and Kaira write to each other on Telegram ----------
    @property
    def kaira_awake(self) -> bool:
        return self.clock() - self.kaira_seen < AWAKE_S

    @property
    def kaira_thinks(self) -> bool:
        """Is she working on an answer to what the user wrote?"""
        return self.kaira_awake and bool(self.store.one("SELECT 1 FROM letters WHERE state IN ('new', 'taken')"))

    def wrote(self, key: str, text: str, quoted: str = "", forwarded: bool = False) -> None:
        """The user wrote to Kaira. bot.py calls this after checking that it was the user."""
        text, quoted = self.without_links(text, forwarded), self.without_links(quoted, True)
        if text := answer_text(text, 4000):
            now = self.clock()
            with self.store.together():
                self.store.forget_letters(now - 7 * 24 * 3600)
                if not self.store.one("SELECT 1 FROM letters WHERE key=?", key):
                    self.store.insert("letters", key=key, text=text, quoted=answer_text(quoted, 800),
                                      forwarded=int(forwarded), created=now, changed=now)
            self.signal.fire()

    def without_links(self, text: str, forwarded: bool = False) -> str:
        """Each link that the user sent is kept here, and a number stands in its place."""
        return self.movies.take_out(text, forwarded) if self.movies else text

    def letters(self) -> list[dict]:
        """What she hasn't read yet. It stays there until she takes it."""
        return self.store.all("SELECT id, text, quoted, forwarded, created FROM letters WHERE state='new' ORDER BY id")

    def take(self, ids: list[int]) -> list[int]:
        """She starts on these now. Each one can only be taken once, so nothing that the user wrote is done twice."""
        with self.store.together():
            mine = [i for i in ids if self.store.one("SELECT 1 FROM letters WHERE id=? AND state='new'", i)]
            for i in mine:
                self.store.update("letters", i, state="taken", changed=self.clock())
        return mine

    def say(self, key: str, text: str, letters: list[int] = (), jobs: list[int] = (), followed: bool = False) -> None:
        """Kaira's own words for the user, on Telegram. `letters`: what they answer. `jobs`: whose end they tell.
        `followed`: the user heard them already, so they only go out if she has kept them posted there about these jobs.
        If the desk told the end of these jobs in the meantime, because she took so long, it doesn't come again."""
        if (state := self.store.get("telegram", "not connected")) in ("not connected", "the bot's key was refused"):
            raise Refused(f"Telegram: {state}.")
        with self.store.together():
            wanted = not followed or any(self.followed(i) for i in jobs)
            if jobs and not letters:
                wanted = wanted and any(self.store.one("SELECT 1 FROM jobs WHERE id=? AND told!='telegram'", i) for i in jobs)
            if (text := answer_text(text, 2 * MAX_ANSWER)) and wanted and not self.store.one("SELECT 1 FROM notices WHERE key=?", key):
                self.store.insert("notices", key=key, text=text, created=self.clock())
            for i in letters:
                self.store.update("letters", i, state="answered", changed=self.clock())
            for i in jobs:
                self.told(i, "telegram")
        self.signal.fire()

    def followed(self, job_id: int) -> bool:
        """Has Kaira kept the user posted about it on Telegram?"""
        return bool(self.store.one("SELECT 1 FROM jobs WHERE id=? AND live IS NOT NULL", job_id))

    def _look_after_letters(self) -> None:
        """The user always hears something, also if Kaira isn't running or stopped in the middle."""
        now = self.clock()
        for lost in self.store.all("SELECT * FROM letters WHERE state='taken' AND changed<=?", now - ANSWER_LIMIT_S):
            with self.store.together():
                self.store.update("letters", lost["id"], state="lost", changed=now)
                self._notice(f"Sorry, I was interrupted while I was on this: “{clean_text(lost['text'], 200)}” "
                             "I don't do it again by myself, so that nothing happens twice. Please write it again if you still "
                             "need it.")
        if not self.kaira_awake and (late := self.store.all("SELECT id FROM letters WHERE state='new' AND warned=0 AND created<=?",
                                                            now - 20)):
            with self.store.together():
                for letter in late:
                    self.store.update("letters", letter["id"], warned=1)
                self._notice("I got your message, but I can't think right now, because a part of me isn't running. I'll answer "
                             "as soon as it's back. /stop and the buttons work anyway.")

    def _notice(self, text: str) -> None:
        self.store.insert("notices", text=text, created=self.clock())
        self.signal.fire()

    def stop_job(self, job_id: int) -> dict:
        job = self.store.one("SELECT * FROM jobs WHERE id=?", job_id)
        if not job:
            raise Refused("There is no such job.")
        if job["state"] not in ENDED:
            self._stop(job)
            self.signal.fire()
        return self.job(job_id)

    def _stop(self, job: dict) -> None:
        with self.store.together():
            for ask in self.store.all("SELECT * FROM asks WHERE job=? AND state IN ('waiting', 'approved')", job["id"]):
                self.store.update("asks", ask["id"], state="stopped")
            self.plans.give_up(job["id"])
            said = [f"This {'was done already' if a['state'] == 'done' else 'is being stopped' if self._can_stop(a) else 'had begun already and still finishes'}: {a['title']}."
                    for a in self._begun_changes(job["id"])]
            self._end(job, "stopped", " ".join(["Stopped by the user.", *said]), told="user")

    def not_needed(self, job_id: int) -> bool:
        """What a job of the desk's own is about is over by itself, so they needn't hear of it any more. False if the user said yes already:
        then it goes on."""
        job = self.store.one("SELECT * FROM jobs WHERE id=?", job_id)
        if job["state"] in ENDED or self.store.one("SELECT 1 FROM asks WHERE job=? AND state NOT IN "
                                                   "('waiting', 'replaced', 'changed', 'interrupted')", job_id):
            return False
        with self.store.together():
            for ask in self.store.all("SELECT id FROM asks WHERE job=? AND state='waiting'", job_id):
                self.store.update("asks", ask["id"], state="over")
            self._end(job | {"facts": ""}, "stopped", "It wasn't needed any more.")
        self.signal.fire()
        return True

    def stop_all(self) -> int:
        """Stops every agent, and nothing new starts until `go`. An action that is already running finishes, except one that does no harm half done."""
        with self.store.together():
            self.store.set("hold", True)
            jobs = self._jobs("state IN ('queued', 'running', 'waiting')")
            for job in jobs:
                self._stop(job)
            self.store.log("everything stopped", detail=f"{len(jobs)} jobs")
        self.signal.fire()
        return len(jobs)

    def go(self) -> None:
        with self.store.together():
            self.store.set("hold", False)
            self.store.log("started again")
        self.signal.fire()

    def _end(self, job: dict, state: str, answer: str, told: str = "") -> None:
        """Who decided about a job on Telegram also hears its end there, unless the last card says it already."""
        answer, owed = answer_text(answer, MAX_ANSWER), 0
        ask = self.store.one("SELECT * FROM asks WHERE job=? ORDER BY id DESC LIMIT 1", job["id"])
        if ask and state in ("finished", "failed"):
            on_card = (answer.startswith("You said no") if ask["state"] == "refused" else
                       ask["state"] in ("done", "failed") and ask["result"] == answer)
            owed = int(not on_card)
            if on_card and ask["state"] == "refused":
                told = "telegram"   # they just pressed No and see that nothing happens
        facts = job["facts"]
        if job["own"]:   # nobody waits for it, so the user only hears of it if there's something to read
            told, owed = "telegram", int((state == "finished" or ask is not None and state == "failed") and not (ask and on_card))
            if facts and not (job["topic"] == TROUBLE and state == "finished"):   # there, they stand above the answer
                self.store.insert("notices", text=facts, created=self.clock())
                facts, owed = "", 0
        self.store.update("jobs", job["id"], state=state, answer=answer, told=told, owed=owed, facts=facts, due=None, changed=self.clock())
        self.store.log(f"job {state}", job["id"])

    def _too_slow(self, job: dict) -> None:
        """The user hears now what there is to hear. What the agent finds out follows."""
        with self.store.together():
            self.store.insert("notices", text=job["facts"], created=self.clock())
            self.store.update("jobs", job["id"], facts="", due=None)
            self.store.log("told without the agent", job["id"])
        self.signal.fire()

    # ---------- an agent's side ----------
    def next_job(self, agent: str) -> dict | None:
        """The agent's next job, with everything that was asked and done for it so far. One job runs at a time."""
        if self.hold or self._jobs("state='running'"):
            return None
        job = self.store.one("SELECT * FROM jobs WHERE state='queued' AND agent=? ORDER BY id LIMIT 1", agent)
        if not job:
            return None
        now = self.clock()
        with self.store.together():
            self.store.update("jobs", job["id"], state="running", turn=job["turn"] + 1, handed=now, changed=now)
            self.store.log("job handed to agent", job["id"])
        checkpoint("job handed out")
        asked = self.store.all("SELECT * FROM asks WHERE job=? AND state NOT IN "
                               "('replaced', 'changed', 'interrupted', 'expired') ORDER BY id", job["id"])
        question = self._open_question(job["id"])
        return {"id": job["id"], "turn": job["turn"] + 1, "text": job["text"], "said": job["said"], "own": bool(job["own"]), "topic": job["topic"],
                "memory": [{"number": m["id"], "kind": m["kind"], "text": m["text"], "since": time.strftime("%d %B %Y", time.localtime(m["created"]))}
                           for m in self.memory.lines(agent)], "noes": self.memory.noes(job),
                "tried_again": self.memory.tried_again(job["id"]),
                "looks": self.agents[agent].looks, "actions": self._may_ask(job),
                "history": [{"action": a["action"], "params": json.loads(a["params"]), "why": a["why"], "think": bool(a["think"]),
                             "state": a["state"], "result": a["result"], "title": a["title"], "steps": self.plans.told(a["id"])} for a in asked],
                "wrote": self.memory.wrote(job["id"]),
                "question": question and {"about": question["title"], "text": question["text"]},
                "decide": (step := self.plans.waiting_for_agent(job["id"])) and {"step": step["title"], "only_if": step["only_if"]}}

    def _may_ask(self, job: dict) -> tuple[str, ...]:
        only = json.loads(job["only"]) if job["only"] else {}
        return tuple(a for a in self.agents[job["agent"]].actions if a in only.get("actions", [a]))

    def _open_question(self, job_id: int) -> dict | None:
        return self.store.one("SELECT q.*, a.title FROM questions q JOIN asks a ON a.id=q.ask "
                              "WHERE a.job=? AND a.state='waiting' AND q.answer IS NULL ORDER BY q.id LIMIT 1", job_id)

    def still_mine(self, mine: tuple[int, int]) -> dict:
        """The job this agent is working on, if it's still its turn."""
        job = self.store.one("SELECT * FROM jobs WHERE id=? AND turn=? AND state='running'", *mine)
        if not job:
            raise Refused("This job is no longer yours. Stop working on it.")
        return job

    async def look(self, mine: tuple[int, int], name: str, params: dict) -> dict:
        """Read something. That needs no Yes, but only what is on the agent's list."""
        agent = self.agents[self.still_mine(mine)["agent"]]
        if name not in agent.looks:
            raise Refused(f"'{name}' is not on your list.")
        self.memory.looked(mine, name)
        return await asyncio.wait_for(self.looks[name](params), LOOK_LIMIT_S)

    def _check_may(self, job: dict, name: str, params: dict) -> None:
        """An agent can only ask for what is on its list, also inside a plan."""
        may = self._may_ask(job)
        for one in [s.get("action") for s in params.get("steps") or [] if isinstance(s, dict)] if name == plans.PLAN and may else [name]:
            if one not in self.actions or one not in may:
                self.store.log("not allowed", job["id"], detail=clean_text(one, 100))
                raise Refused(f"'{clean_text(one, 60)}' is not on your list of actions.")

    async def ask(self, mine: tuple[int, int], name: str, params: dict, why: str, urgent: bool = False,
                  again: bool = False, think: bool = False, because: list[int] = ()) -> dict:
        """Ask the user for one exact action, or for a plan with several. While the answer is 'waiting', the agent's turn is over. It gets
        the job again when there's an answer. Asking for the same thing twice gives the first answer, unless it's `again`. `think`: the
        agent wants to look afterwards whether it helped. `because`: the lines of its memory that it went by."""
        job = self.still_mine(mine)
        if self.plans.waiting_for_agent(job["id"]):
            raise Refused("You're in the middle of a plan. First decide about its next step.")
        self._check_may(job, name, params)
        agent, action = self.agents[job["agent"]], self.actions[name]
        params = await asyncio.wait_for(action.exact(action.clean(params)), LOOK_LIMIT_S)
        self.still_mine(mine)
        only = {k: v for k, v in json.loads(job["only"] or "{}").items() if k != "actions"}
        for details in [s["details"] for s in params["steps"]] if name == plans.PLAN else [params]:
            if any(details.get(k) != v for k, v in only.items()):
                raise Refused(f"This job is only about {' and '.join(f'{k} {v}' for k, v in only.items())}.")
        old = self.store.one(f"SELECT * FROM asks WHERE job=? AND action=? AND params=? AND state IN {ANSWERED} "
                             "ORDER BY id DESC LIMIT 1", job["id"], name, canonical(params))
        if old and again and old["state"] == "done":
            raise Refused("You did exactly that in this job already, and it didn't help.")
        if old and not (again and old["state"] == "failed"):
            if old["state"] in ("waiting", "approved", "doing"):
                self.answer(mine, why)  # if the user had a question about it, the reason is the answer
                return {"state": "waiting", "result": None}
            return {"state": old["state"], "result": old["result"]}
        before = await asyncio.wait_for(action.before(params), LOOK_LIMIT_S)
        job = self.still_mine(mine)  # it may have been stopped in the meantime
        if self.store.one("SELECT 1 FROM asks WHERE job=? AND state IN ('approved', 'doing')", job["id"]):
            self._settle(job["id"])  # the user just said yes to the earlier question; first see how that goes
            return {"state": "waiting", "result": None}
        if self.store.one("SELECT COUNT(*) AS n FROM asks WHERE job=?", job["id"])["n"] >= MAX_ASKS:
            raise Refused("You have asked too many questions for one job. Finish it with what you know.")
        with self.store.together():
            for other in self.store.all("SELECT id FROM asks WHERE job=? AND state='waiting'", job["id"]):
                self.store.update("asks", other["id"], state="replaced")
            self._new_ask(job, action, params, before, answer_text(why, MAX_WHY), urgent and agent.may_wake, job["facts"], think=int(think),
                          because=self.memory.used(agent.id, list(because)))
            self.store.update("jobs", job["id"], state="waiting", tries=0, facts="", due=None, changed=self.clock())
        checkpoint("question saved")
        self.signal.fire()
        return {"state": "waiting", "result": None}

    async def offer(self, key: str, agent: str, name: str, params: dict, text: str, why: str) -> dict:
        """The desk itself asks the user for one exact action, see updates.py. From then on it's a job of the agent like any other: it
        answers if the user has a question, but it can't ask for anything else. The same `key` gives one question."""
        if job := self.store.one("SELECT id FROM jobs WHERE key=?", key):
            return self.job(job["id"])
        if not (action := self.actions.get(name)):
            raise Refused("This action no longer exists.")
        try:
            params = await asyncio.wait_for(action.exact(action.clean(params)), LOOK_LIMIT_S)
            before = await asyncio.wait_for(action.before(params), LOOK_LIMIT_S)
        except TimeoutError:
            raise Refused("That took too long.") from None
        with self.store.together():
            only = {"actions": [name], **{k: params[k] for k in ("app", "version") if k in params}}
            job = self.store.one("SELECT * FROM jobs WHERE id=?", self.add_job(key, text, agent, own=True, only=only)["id"])
            if job["key"] != key:
                raise Refused("The same question is open already.")
            self._new_ask(job, action, params, before, answer_text(why, MAX_WHY), False)
            self.store.update("jobs", job["id"], state="waiting", changed=self.clock())
        checkpoint("question saved")
        self.signal.fire()
        return self.job(job["id"])

    def _new_ask(self, job: dict, action: Action, params: dict, before: dict, why: str, urgent: bool,
                 note: str = "", **more) -> None:
        # The card is written from what is saved, because that is what gets compared and done after the yes.
        params, before = json.loads(canonical(params)), json.loads(canonical(before))
        card, now = action.card(params, before), self.clock()
        row = {"action": action.name, "params": canonical(params), "before": canonical(before),
               "title": clean_text(card.title, 200), "effect": clean_text(card.effect, 300),
               "fallback": clean_text(card.fallback, 300), "details": card.details,
               "risky": int(action.risky or card.risky), "head": clean_text(card.head, 300)}
        begins = plans.begins(row["params"])   # a question about something for later stays open until then
        about = [self.actions.get(name) for name, _ in plans.changes(row)]
        once = not job["own"] and not row["risky"] and all(a and a.always for a in about)   # may they say yes to it once and for all
        always = 2 if once and all(self.memory.allowed(job["agent"], a) for a in about) else int(once)
        ask = self.store.insert("asks", job=job["id"], token=secrets.token_urlsafe(16), **row,
                                fingerprint=fingerprint(row), why=why, note=note, urgent=int(urgent), created=now, always=always, yes=card.yes, no=card.no,
                                expires=max(now + self._open_for(job, action), begins or 0), begins=begins, **more)
        self.store.log("asked", job["id"], ask, row["title"])
        if always == 2:
            self.store.update("asks", ask, state="approved", decided=now)
            self.store.log("allowed once and for all", job["id"], ask, row["title"])

    @staticmethod
    def _open_for(job: dict, action: Action | None) -> float:
        return OWN_ASK_S if job["own"] else (action.minutes if action else 30) * 60

    def answer(self, mine: tuple[int, int], text: str) -> None:
        """The agent answers what the user wanted to know about its question. The question then starts afresh."""
        job = self.still_mine(mine)
        question = self._open_question(job["id"])
        if question:
            ask = self.store.one("SELECT * FROM asks WHERE id=?", question["ask"])
            action = self.actions.get(ask["action"])
            with self.store.together():
                self.store.update("questions", question["id"], answer=answer_text(text, MAX_ANSWER) or "I don't know.")
                self.store.update("asks", ask["id"], old_message=ask["message"], message=None, prompt=None,
                                  expires=max(self.clock() + self._open_for(job, action), ask["begins"] or 0))
                self.store.update("jobs", job["id"], tries=0)
        self._settle(job["id"])

    def finish(self, mine: tuple[int, int], answer: str, failed: bool = False) -> None:
        job = self.still_mine(mine)
        if self.plans.waiting_for_agent(job["id"]):
            return self.plans.decide(job, False, answer)   # it didn't say that the step is needed
        if self.store.one("SELECT 1 FROM asks WHERE job=? AND state IN ('approved', 'doing')", job["id"]):
            self._settle(job["id"])  # the end has to wait for how the action went
            return
        with self.store.together():
            for ask in self.store.all("SELECT id FROM asks WHERE job=? AND state='waiting'", job["id"]):
                self.store.update("asks", ask["id"], state="replaced")
            self._end(job, "failed" if failed else "finished", answer or "No answer.")
        checkpoint("job finished")
        self.signal.fire()

    def keep_quiet(self, mine: tuple[int, int], why: str) -> None:
        """Nobody asked for this job, and there's nothing in it that the user has to hear."""
        job = self.still_mine(mine)
        if job["topic"] != UPDATES:
            raise Refused("The user waits for an answer, or has to hear of this. Write it.")
        with self.store.together():
            self._end(job, "finished", why)
            self.store.update("jobs", job["id"], owed=0, quiet=1)
        self.signal.fire()

    def pick(self, mine: tuple[int, int], numbers: list[int], words: str) -> None:
        """What the user should hear of the things that were found about their images, see images.py."""
        job = self.still_mine(mine)
        if job["topic"] != IMAGES:
            raise Refused("There's nothing to pick here.")
        text = self.watch.images.picked(numbers, answer_text(words, MAX_WHY)) if job["facts"] else ""   # otherwise they got all of it already
        with self.store.together():
            self._end(job | {"facts": text}, "finished", words)
            self.store.update("jobs", job["id"], owed=0, quiet=int(not text))
        self.signal.fire()

    def decide(self, mine: tuple[int, int], go: bool, why: str) -> None:
        """In the middle of a plan: is the next step needed?"""
        self.plans.decide(self.still_mine(mine), go, why)

    def dropped(self, mine: tuple[int, int]) -> None:
        """The agent went away in the middle of its turn."""
        try:
            job = self.still_mine(mine)
        except Refused:
            return
        with self.store.together():
            if job["tries"] + 1 >= MAX_TRIES and self.plans.waiting_for_agent(job["id"]):
                self.plans.decide(job, False, CANT_JUDGE)
            elif job["tries"] + 1 >= MAX_TRIES:
                self._stop_asking(job)
                self._end(job, "failed", f"The agent stopped in the middle {MAX_TRIES} times, so I gave up.")
            else:
                self.store.update("jobs", job["id"], state="queued", tries=job["tries"] + 1, changed=self.clock())
                self.store.log("agent went away", job["id"])
        self.signal.fire()

    def _stop_asking(self, job: dict) -> None:
        for ask in self.store.all("SELECT id FROM asks WHERE job=? AND state='waiting'", job["id"]):
            self.store.update("asks", ask["id"], state="stopped")
        self.plans.give_up(job["id"])

    def _settle(self, job_id: int) -> None:
        """Puts a job where it belongs after something changed: back to the agent, or waiting for the user."""
        open_ask = self.store.one("SELECT 1 FROM asks WHERE job=? AND state IN ('waiting', 'approved', 'doing')", job_id)
        state = "waiting" if open_ask and not self._open_question(job_id) and not self.plans.waiting_for_agent(job_id) else "queued"
        self.store.update("jobs", job_id, state=state, changed=self.clock())
        self.signal.fire()

    # ---------- the user's side: only bot.py calls these, after checking that it was the user ----------
    def press(self, verb: str, token: str, shown: str) -> str:
        """A button was pressed. `shown` is the fingerprint on the card the user saw. Returns a short answer."""
        ask = self.store.one("SELECT * FROM asks WHERE sure=?" if verb == "sure" else
                             "SELECT * FROM asks WHERE token=?", token)
        if not ask or verb not in ("yes", "sure", "no", "more", "again", "always", "next") or ask["always"] != {"always": 1, "next": 2}.get(verb, ask["always"]):
            return "I don't know this question."
        job = self.store.one("SELECT * FROM jobs WHERE id=?", ask["job"])
        if verb == "again":
            return self._ask_again(ask, job)
        if verb == "next":   # what they once allowed for good. What is under way goes on
            with self.store.together():
                self.store.update("asks", ask["id"], always=3, settled=0)
                for name, _ in plans.changes(ask):
                    self.memory.disallow(job["agent"], self.actions[name], job["id"])
            self.signal.fire()
            return "I'll ask you next time."
        if verb == "no" and ask["state"] == "approved" and (ask["begins"] or 0) > self.clock():
            with self.store.together():
                self._close(ask, "refused")
                self.store.log("took the yes back", job["id"], ask["id"])
            return "OK, I leave it."
        if ask["state"] != "waiting":
            return {"approved": "I'm already doing it.", "doing": "I'm already doing it.", "done": "That's already done.",
                    "refused": "You already said no.", "expired": "This ran out."}.get(ask["state"], "This is closed.")
        if self.clock() >= ask["expires"]:
            self._expire(ask)
            return "This ran out, so nothing was changed."
        if verb == "more":
            return "Write what you want."
        if verb == "no":
            with self.store.together():
                self._close(ask, "refused")
                self.store.log("said no", job["id"], ask["id"])
            return "OK, I leave it."
        if not secrets.compare_digest(shown, ask["fingerprint"][:8]) or fingerprint(ask) != ask["fingerprint"]:
            with self.store.together():
                self._close(ask, "changed")
                self.store.log("question didn't match its card", job["id"], ask["id"])
            return "This question has changed. I'll ask again."
        if ask["risky"] and verb == "yes":
            if not ask["sure"]:
                self.store.update("asks", ask["id"], sure=secrets.token_urlsafe(16))
                self.signal.fire()
            return "This one is risky. Please confirm."
        with self.store.together():
            self.store.update("asks", ask["id"], state="approved", decided=self.clock())
            self.store.log("said yes", job["id"], ask["id"], ask["title"])
            for name, _ in plans.changes(ask) if verb == "always" else []:
                self.memory.allow(job["agent"], self.actions[name], job["id"])
        checkpoint("yes saved")
        self.signal.fire()
        return "I'll do it then." if (ask["begins"] or 0) > self.clock() else "Doing it now."

    def question(self, ask_id: int, text: str) -> bool:
        """The user wants to know more before deciding. The job goes back to the agent, and the question stays open."""
        ask = self.store.one("SELECT * FROM asks WHERE id=? AND state='waiting'", ask_id)
        if not ask or not (text := clean_text(text, 800)):
            return False
        if self.store.one("SELECT 1 FROM questions WHERE ask=? AND text=? AND answer IS NULL", ask_id, text):
            return True  # Telegram sent the same message again
        with self.store.together():
            self.store.insert("questions", ask=ask_id, text=text, created=self.clock())
            self.store.update("asks", ask_id, prompt=None)
            job = self.store.one("SELECT * FROM jobs WHERE id=?", ask["job"])
            if job["state"] == "waiting":
                self._settle(job["id"])
        return True

    def _ask_again(self, ask: dict, job: dict) -> str:
        if self.hold:
            return "Friday is stopped. Send /go first."
        if job["agent"] not in self.agents:
            return "This can't be done any more."
        if ask["state"] != "expired" or job["state"] != "unanswered":
            return "This is closed."
        with self.store.together():
            self.store.update("asks", ask["id"], state="replaced", settled=0)
            self.store.update("jobs", job["id"], state="queued", answer=None, told="", changed=self.clock())
            self.store.log("asked for it again", job["id"], ask["id"])
        self.signal.fire()
        return "I'll look again and ask you afresh."

    def _close(self, ask: dict, state: str, result: str | None = None) -> None:
        """A question got its end. The agent hears about it, unless its job was stopped or it's still busy."""
        self.store.update("asks", ask["id"], state=state, result=result)
        if self.store.one("SELECT 1 FROM jobs WHERE id=? AND state='waiting'", ask["job"]):
            self.store.update("jobs", ask["job"], tries=0)
            self._settle(ask["job"])
        self.signal.fire()

    def _expire(self, ask: dict, reason: str = "There was no answer on Telegram in time") -> None:
        job = self.store.one("SELECT * FROM jobs WHERE id=?", ask["job"])
        with self.store.together():
            self.store.update("asks", ask["id"], state="expired")
            if job["state"] not in ENDED:
                self._end(job, "unanswered", f"{reason}, so I did not {ask['title']}.")
        self.signal.fire()

    # ---------- what happens by itself ----------
    def recover(self) -> None:
        """At a start, before any agent connects: those that were at work lost their turn and get their job again. If an agent
        no longer exists, its open jobs end."""
        self.plans.interrupted()
        for job in self._jobs("state='running'"):
            self._settle(job["id"])
        for job in self._jobs("state IN ('queued', 'waiting')"):
            if job["agent"] not in self.agents:
                self._agent_is_gone(job)

    def _agent_is_gone(self, job: dict) -> None:
        said = "I can't do this any more." if job["agent"] == "kaira" else f"{self._name(job)} is no longer here."
        with self.store.together():
            for ask in self.store.all("SELECT * FROM asks WHERE job=? AND state IN ('waiting', 'approved', 'doing')", job["id"]):
                if ask["state"] == "doing":
                    said += f" {UNCLEAR}"
                    self.store.update("asks", ask["id"], state="unknown", result=UNCLEAR)
                else:
                    self.store.update("asks", ask["id"], state="stopped")
            self._end(job, "failed", said)

    async def run(self) -> None:
        while True:
            try:
                worked = await self.step()
            except Exception:
                log.exception("the desk's round failed")
                worked = False
            if not worked:
                await self.signal.wait(1)

    async def step(self) -> bool:
        """One round: questions that ran out, agents that take too long, then one approved action."""
        now = self.clock()
        self._look_after_letters()
        for job in self._jobs("due<=? AND facts!=''", now):
            self._too_slow(job)
        for ask in self.store.all("SELECT * FROM asks WHERE state='waiting' AND expires<=?", now):
            self._expire(ask)
        for job in self._jobs("state='running'"):
            minutes = self.agents[job["agent"]].minutes if job["agent"] in self.agents else 0
            if now - job["handed"] >= minutes * 60:
                if self.plans.waiting_for_agent(job["id"]):
                    self.plans.decide(job, False, CANT_JUDGE)
                    continue
                with self.store.together():
                    self._stop_asking(job)
                    self._end(job, "failed", f"The agent took longer than {minutes} minutes, so I stopped it.")
                self.signal.fire()
        for ask in self.store.all("SELECT * FROM asks WHERE state='doing' ORDER BY id"):
            if await (self.plans.go_on(ask, self._busy) if ask["action"] == plans.PLAN else self._look_back(ask)):
                return True
        for ask in self.store.all("SELECT * FROM asks WHERE state='approved' AND (begins IS NULL OR begins<=?) ORDER BY decided", now):
            if not any(self._busy(lane) for lane in self._lanes(ask)):
                await self._carry_out(ask)
                return True
        return False

    def _lanes(self, ask: dict) -> set[str]:
        names = [s["action"] for s in json.loads(ask["params"])["steps"][:1]] if ask["action"] == plans.PLAN else [ask["action"]]
        return {self.actions[n].lane for n in names if n in self.actions}

    def _busy(self, lane: str) -> bool:
        """Is a change under way there? A plan that waits for something doesn't count."""
        return any(a["action"] in self.actions and self.actions[a["action"]].lane == lane
                   for a in self.store.all("SELECT action FROM changes WHERE state='doing'"))

    async def _carry_out(self, ask: dict) -> None:
        action = self.actions.get(ask["action"])
        params, before = json.loads(ask["params"]), json.loads(ask["before"])
        if self.clock() > max(ask["expires"] + LATE_S, (ask["begins"] or 0) + BEGINS_LATE_S if ask["begins"] else 0):
            return self._expire(ask, "Your yes came through too late")  # the desk was off just then
        try:
            if action is None:
                raise Refused("This action no longer exists.")
            facts = await asyncio.wait_for(action.after_yes(params, before), LOOK_LIMIT_S)
            facts = before if action.still_fine(params, before, facts) else facts
            card = action.card(params, facts)
        except Exception as e:
            log.warning("could not check before action %s: %s", ask["action"], e or type(e).__name__)
            reason = str(e) if isinstance(e, Refused) else "I couldn't check how things stand first."
            with self.store.together():
                self._close(ask, "failed", clean_text(f"Nothing was changed. {reason}", 800))
            return
        ask = self.store.one("SELECT * FROM asks WHERE id=?", ask["id"])
        if ask["state"] != "approved":
            return  # stopped in the meantime
        same = canonical(facts) == ask["before"] and fingerprint(ask) == ask["fingerprint"] and (
            clean_text(card.title, 200), clean_text(card.effect, 300), clean_text(card.fallback, 300), card.details,
            int(action.risky or card.risky)) == (ask["title"], ask["effect"], ask["fallback"], ask["details"], ask["risky"])
        if not same:
            return self._ask_afresh(ask, action, params, facts, "changed",
                                    f"Something changed since you said yes, so I ask again. {difference(before, facts)}")
        with self.store.together():
            self.store.update("asks", ask["id"], state="doing")
            self.store.log("doing", ask["job"], ask["id"])
            if ask["action"] == plans.PLAN:
                self.plans.begin(ask)
        self.signal.fire()
        checkpoint("before the action")
        if ask["action"] != plans.PLAN and (how := await self.try_it(action, params, self._key(ask))):   # the next rounds do a plan's steps
            checkpoint("after the action")
            self.did(ask, *how)

    async def try_it(self, action: Action, params: dict, key: str) -> tuple[str, str] | None:
        """Does it once. None if that takes longer or was interrupted: then `how_it_went` knows more in one of the next rounds."""
        try:
            return "done", await asyncio.wait_for(action.do(params, key), ACTION_LIMIT_S)
        except ActionFailed as e:
            return "failed", str(e)
        except StillBusy:
            return None   # other things can be done in between
        except Exception as e:
            log.warning("action %s was interrupted: %s", action.name, e or type(e).__name__)
            return None   # the next round looks at what is really true

    async def how_it_went(self, name: str, params: dict, before: dict, key: str) -> tuple[str, str] | None:
        """For one that takes longer or was interrupted. It's never just done again. None as long as it can't be told."""
        action, done = self.actions.get(name), None
        if action:
            try:
                done = await asyncio.wait_for(action.check(params, before, key), LOOK_LIMIT_S)
            except StillBusy:
                self._lost.pop(key, None)
                return None
            except ActionFailed as e:
                return "failed", str(e)
            except Exception as e:
                if self.clock() - self._lost.setdefault(key, self.clock()) < LOOK_BACK_S:
                    log.info("can't check action %s yet: %s", name, e or type(e).__name__)
                    return None  # try again in the next round
        if done:
            return "done", done if isinstance(done, str) else "I was interrupted, but I checked: it was done."
        return ("unknown", UNCLEAR) if done is None else ("not done", "I was interrupted, and it was not done.")

    @staticmethod
    def _key(ask: dict) -> str:
        return f"ask-{ask['id']}"

    def did(self, ask: dict, state: str, result: str) -> None:
        with self.store.together():
            self.store.log(state, ask["job"], ask["id"])
            self._close(ask, state, answer_text(result, MAX_ANSWER))
        checkpoint("result saved")

    async def _look_back(self, ask: dict) -> bool:
        """An action was interrupted. Find out whether it was done, and never just do it again."""
        params = json.loads(ask["params"])
        if not (how := await self.how_it_went(ask["action"], params, json.loads(ask["before"]), self._key(ask))):
            return False
        if how[0] != "not done":
            self.did(ask, *how)
            return True
        action = self.actions[ask["action"]]
        try:
            facts = await asyncio.wait_for(action.before(params), LOOK_LIMIT_S)
        except Exception:
            self.did(ask, "failed", how[1])
        else:
            self._ask_afresh(ask, action, params, facts, "interrupted", "I was interrupted, and this was not done. So I ask again.")
        return True

    def _ask_afresh(self, ask: dict, action: Action, params: dict, facts: dict, state: str, note: str) -> None:
        with self.store.together():
            self.store.update("asks", ask["id"], state=state)
            self.store.log(state, ask["job"], ask["id"])
            job = self.store.one("SELECT * FROM jobs WHERE id=?", ask["job"])
            if job["state"] not in ENDED:
                self._new_ask(job, action, params, facts, ask["why"], bool(ask["urgent"]), clean_text(note, 400),
                              think=ask["think"], because=ask["because"])
        self.signal.fire()


def fingerprint(row: dict) -> str:
    fields = ("action", "params", "before", "title", "effect", "fallback", "details", "risky")
    return hashlib.sha256(canonical([*(row[f] for f in fields), *filter(None, [row["head"]])]).encode()).hexdigest()


def difference(before: dict, after: dict) -> str:
    if "steps" in before and "steps" in after:   # a plan
        return " ".join(f"Step {n}: {said}" for n, (b, a) in enumerate(zip(before["steps"], after["steps"]), 1) if (said := difference(b, a)))
    return " ".join(f"{k}: was {before.get(k)}, now {after.get(k)}." for k in sorted({*before, *after})
                    if before.get(k) != after.get(k))
