"""A plan: up to eight changes in a row, on one card and behind one Yes.

`Plan` is for asking: an action like any other, whose details are the steps. So the Yes, the fingerprint and the look at the facts before
anything begins work for it as they do for a single change. `Plans` carries it out. Each step is saved before it begins, and the facts of
each are compared once more just before its turn. If one goes wrong, or things are different from what the user saw, the rest doesn't begin,
and the agent thinks again. After a power cut, the step that was under way is looked back at like a single change, and the rest doesn't
begin either.

A step can wait some minutes or for a time of day, and it can depend on something that only the agent can judge ("only if it's still slow"). Then the agent is
asked at that point, and it can only say go on or leave it out. Leaving out something that the user agreed to needs no new Yes.
"""

import asyncio
import json
import logging
import re
import time
from datetime import datetime, timedelta

import core
from actions import Action, Card, NotNeeded, Refused, answer_text, canonical, clean_text

log = logging.getLogger("desk.plans")

PLAN = "plan"
MOST = 8                  # steps
LONGEST_PAUSE = 30        # minutes before a step
AHEAD_D = 7               # a step can be this many days from now
LONG = 2600               # letters of all steps together, so that the card stays one message
IF_LONG = 120             # of a condition
ROOM = "It's too long for one message on Telegram. Make a plan with fewer steps, and ask for the others after that."
OVER = ("done", "failed", "skipped", "unknown", "stopped")
VERSION = ("update", "go_back")


class Plan(Action):
    name = PLAN

    def __init__(self, actions: dict[str, Action], clock=time.time):
        self._actions, self._clock = actions, clock

    def clean(self, params):
        given = params.get("steps")
        if not isinstance(given, list) or not given:
            raise Refused("A plan needs 'steps'.")
        if len(given) > MOST:
            raise Refused(f"A plan can have {MOST} steps at most.")
        steps, after = [], datetime.fromtimestamp(self._clock())
        for n, s in enumerate(given, 1):
            s = s if isinstance(s, dict) else {}
            action = self._actions.get(str(s.get("action")))
            if action is None or action.name == PLAN:
                raise Refused(f"Step {n}: '{clean_text(s.get('action'), 60)}' is not on your list of actions.")
            pause = s.get("wait_minutes") or 0
            if not isinstance(pause, int | float) or not 0 <= pause <= LONGEST_PAUSE:
                raise Refused(f"Step {n}: 'wait_minutes' can be {LONGEST_PAUSE} at most. For later, use 'at'.")
            step = {"action": action.name, "details": self._said(n, action.clean, s.get("details") or {})}
            if at := str(s.get("at") or "").strip():
                after = self._said(n, self._when, at, after)
                step["at"] = f"{after:%Y-%m-%d %H:%M}"
            elif pause:
                step["wait_minutes"] = round(pause)
            if only_if := clean_text(s.get("only_if"), IF_LONG).rstrip(". "):
                step["only_if"] = only_if
            steps.append(step)
        return {"steps": steps}

    def _said(self, n: int, check, *given):
        """Which step is wrong, so the agent can repair it."""
        try:
            return check(*given)
        except Refused as e:
            raise Refused(f"Step {n}: {e}") from None

    def _when(self, at: str, after: datetime) -> datetime:
        """The next time after the step before it that it's this late, or exactly this day and time."""
        now = datetime.fromtimestamp(self._clock())
        try:
            if re.fullmatch(r"\d\d?:\d\d", at):
                hour, minute = map(int, at.split(":"))
                then = after.replace(hour=hour, minute=minute, second=0, microsecond=0)
                then += timedelta(days=then <= after)
            else:
                then = datetime.fromisoformat(at).replace(tzinfo=None)
        except ValueError:
            raise Refused("Write 'at' like 23:00 or like 2027-01-31 23:00.") from None
        if not after <= then <= now + timedelta(days=AHEAD_D):
            raise Refused(f"'at' has to be in the next {AHEAD_D} days, and not before the step above it. It's {now:%Y-%m-%d %H:%M} now.")
        return then

    async def exact(self, params):
        steps, version, state = [], set(), {}
        for n, s in enumerate(params["steps"], 1):
            action = self._actions[s["action"]]
            try:
                details = await action.exact(s["details"])
            except Refused as e:
                raise Refused(f"Step {n}: {e}") from None
            app = _about(action, details, n)
            if app in version and action.name in (*VERSION, "tidy"):
                raise Refused(f"Step {n}: only one change of an app's version in one plan, and nothing is tidied up after it in the same one.")
            if action.wants and state.get(app) == action.wants and not s.get("only_if"):
                continue   # it's so already after the steps before it, so it says nothing to the user
            if action.name in VERSION:
                version.add(app)
            state[app] = action.leaves(details).get("state", state.get(app))
            steps.append({**s, "details": details})
        return {**params, "steps": steps}

    async def after_yes(self, params, before):
        return await self.before(params, before)

    async def before(self, params, saw=None):
        """The facts of each step, as they will be if the steps before it went well. Whether an app is on then can't be known for a
        step that is only for some cases. `saw`: what the user said yes to. What is so already by then is left out when it's its turn."""
        facts, will_be, idle = [], {}, []
        for n, s in enumerate(params["steps"], 1):
            action, details = self._actions[s["action"]], s["details"]
            app = _about(action, details, n)
            then = will_be.get(app, {}) | ({"state": "?"} if app in will_be and s.get("only_if") else {})
            try:
                facts.append(await action.before(details, **({"will_be": then} if then else {})))
            except NotNeeded as e:
                if saw is None:
                    raise Refused(f"Step {n}: {e}") from None
                facts.append(saw["steps"][n - 1])
                idle.append(str(e))
            except Refused as e:
                raise Refused(f"Step {n}: {e}") from None
            if after := action.leaves(details):
                will_be[app] = {**will_be.get(app, {}), **after}
        if len(idle) == len(facts):
            raise NotNeeded(" ".join(idle))
        return {"steps": facts}

    def still_fine(self, params, before, facts):
        return all(canonical(saw) == canonical(now) or self._actions[s["action"]].still_fine(s["details"], saw, now)
                   for s, saw, now in zip(params["steps"], before["steps"], facts["steps"], strict=True))

    def cards(self, params: dict, before: dict) -> list[Card]:
        return [self._actions[s["action"]].card(s["details"], facts) for s, facts in zip(params["steps"], before["steps"], strict=True)]

    def card(self, params, before):
        cards, lines, titles = self.cards(params, before), [], []
        for n, (s, c) in enumerate(zip(params["steps"], cards, strict=True), 1):
            first = self.condition(s)
            line = f"{n}. {first}{_first(c.title) if not first else c.title}. {_first(c.effect)}."
            if c.fallback != "I tell you at once":
                line += f" If it goes wrong: {c.fallback}."
            lines.append(line + (f" {c.details}" if c.details else ""))
            titles.append(("only if needed, " if s.get("only_if") else "") + c.title)
        if len(text := "\n".join(lines)) > LONG:
            raise Refused(ROOM)
        title = ", then ".join(titles)
        return Card(title if len(title) <= 190 else f"do {len(cards)} things, beginning with this: {titles[0]}",
                    f"it begins on {_day(at)}" if (at := params["steps"][0].get("at")) else "", "the steps after it don't begin. I look at it and tell you",
                    text, risky=any(c.risky or self._actions[s["action"]].risky for s, c in zip(params["steps"], cards, strict=True)))

    @staticmethod
    def condition(step: dict) -> str:
        pause = step.get("wait_minutes")
        words = ([f"on {_day(step['at'])}"] if step.get("at") else []) + ([f"after {pause} minute{'s' if pause > 1 else ''}"] if pause else []) + (
            [f"only if {re.sub('^(only )?if ', '', step['only_if'], flags=re.I)}"] if step.get("only_if") else [])
        return f"{_first(' and '.join(words))}: " if words else ""


class Plans:
    """Carries out what the user agreed to. The desk calls `go_on` in each of its rounds."""
    def __init__(self, desk):
        self.desk, self.store = desk, desk.store

    def steps(self, ask_id: int) -> list[dict]:
        return self.store.all("SELECT * FROM steps WHERE ask=? ORDER BY n", ask_id)

    def begin(self, ask: dict) -> None:
        params, before = json.loads(ask["params"]), json.loads(ask["before"])
        cards = self.desk.actions[PLAN].cards(params, before)
        for n, (s, facts, card) in enumerate(zip(params["steps"], before["steps"], cards, strict=True), 1):
            self.store.insert("steps", ask=ask["id"], n=n, action=s["action"], params=canonical(s["details"]), before=canonical(facts),
                              title=clean_text(card.title, 200), only_if=s.get("only_if", ""), pause=60 * s.get("wait_minutes", 0),
                              due=_time(s.get("at")), changed=self.desk.clock())

    def waiting_for_agent(self, job_id: int) -> dict | None:
        """The step that the agent has to judge now."""
        return self.store.one("SELECT steps.*, asks.why FROM steps JOIN asks ON asks.id=steps.ask WHERE asks.job=? AND asks.state='doing' "
                              "AND steps.state='asking' ORDER BY n LIMIT 1", job_id)

    def told(self, ask_id: int) -> list[str]:
        """How each step went, for the agent."""
        words = {"done": "done", "failed": "didn't work", "skipped": "left out", "unknown": "can't be told", "stopped": "not begun",
                 "doing": "under way", "asking": "waits for your decision", "todo": "not begun yet"}
        return [f"{s['n']}. {s['title']}: {words[s['state']]}{'. ' + s['result'] if s['result'] else ''}" for s in self.steps(ask_id)]

    def _set(self, step: dict, state: str, result: str | None = None, **more) -> None:
        self.store.update("steps", step["id"], state=state, result=result and answer_text(result, 1000), changed=self.desk.clock(), **more)

    async def go_on(self, ask: dict, busy) -> bool:
        """One thing for this plan. True if something happened. `busy(lane)`: is another change under way there?"""
        desk, now = self.desk, self.desk.clock()
        step = next((s for s in self.steps(ask["id"]) if s["state"] not in OVER), None)
        if step is None:
            self._end(ask)
            return True
        action, params, key = desk.actions.get(step["action"]), json.loads(step["params"]), f"ask-{ask['id']}-{step['n']}"
        if step["state"] == "asking":
            return False
        if step["state"] == "doing":
            how = await desk.how_it_went(step["action"], params, json.loads(step["before"]), key)
            return bool(how) and self._did(ask, step, *how)
        if step["pause"] and not step["due"]:
            self._set(step, "todo", due=now + step["pause"])
            return False
        if step["due"] and now < step["due"]:
            return False
        if step["only_if"] and not step["judged"]:
            with self.store.together():
                self._set(step, "asking")
                self.store.update("jobs", ask["job"], state="queued", tries=0, changed=now)
            desk.signal.fire()
            return True
        if action and busy(action.lane):
            return False
        try:
            if action is None:
                raise Refused("This action no longer exists.")
            facts = await asyncio.wait_for(action.before(params), core.LOOK_LIMIT_S)
        except NotNeeded as e:
            return self._did(ask, step, "skipped", str(e))
        except Exception as e:
            log.warning("could not check before step %s: %s", step["n"], e or type(e).__name__)
            return self._did(ask, step, "failed", f"I left it out. {e if isinstance(e, Refused) else 'I could not check how things stand first.'}")
        if self.steps(ask["id"])[step["n"] - 1]["state"] != "todo":
            return True   # stopped in the meantime
        saw = json.loads(step["before"])
        mine = _about(action, params, step["n"])
        if any(_about(desk.actions.get(s["action"]), json.loads(s["params"]), s["n"]) == mine for s in self.steps(ask["id"])[:step["n"] - 1]):
            saw, facts = ({k: v for k, v in f.items() if k != "state"} for f in (saw, facts))   # a step before it may have left it on or off
        if canonical(facts) != canonical(saw) and not action.still_fine(params, saw, facts):
            return self._did(ask, step, "failed", f"I left it out, because something is different from what you saw. {core.difference(saw, facts)}")
        with self.store.together():
            self._set(step, "doing")
            self.store.log("doing", ask["job"], ask["id"], f"step {step['n']}: {step['title']}")
        desk.signal.fire()
        core.checkpoint("before a step")
        how = await desk.try_it(action, params, key)
        core.checkpoint("after a step")
        return bool(how) and self._did(ask, step, *how)

    def _did(self, ask: dict, step: dict, state: str, result: str) -> bool:
        state = "failed" if state == "not done" else state
        with self.store.together():
            self._set(step, state, result)
            self.store.log(state, ask["job"], ask["id"], f"step {step['n']}")
            if state not in ("done", "skipped"):
                self.leave_rest(ask["id"])
        core.checkpoint("step saved")
        self.desk.signal.fire()
        return True

    def leave_rest(self, ask_id: int, why: str = "") -> None:
        for s in self.steps(ask_id):
            if s["state"] in ("todo", "asking"):
                self._set(s, "stopped", why)
                why = ""

    def interrupted(self) -> None:
        """At a start of the desk: there was a power cut, or something like that, in the middle of these."""
        for ask in self.store.all("SELECT id FROM asks WHERE action=? AND state='doing'", PLAN):
            self.leave_rest(ask["id"], "I was interrupted in the middle.")

    def _end(self, ask: dict) -> None:
        """Every step has its end, so the question has one, too. The agent hears about it if something is left to think about."""
        steps = self.steps(ask["id"])
        said = [s["result"] for s in steps if s["result"] and s["state"] != "skipped"]
        rest = [str(s["n"]) for s in steps if s["state"] == "stopped"]
        if rest:
            said.append(f"Step{'s' if rest[1:] else ''} {' and '.join(filter(None, (', '.join(rest[:-1]), rest[-1])))} "
                        f"{'were' if rest[1:] else 'was'} not begun.")
        states = {s["state"] for s in steps}
        state = "failed" if states & {"failed", "stopped"} else "unknown" if "unknown" in states else "done"
        self.desk.did(ask, state, " ".join(said) or "Nothing had to be changed.")

    def decide(self, job: dict, go: bool, why: str) -> None:
        """The agent says whether the step is needed."""
        if not (step := self.waiting_for_agent(job["id"])):
            raise Refused("There's nothing to decide.")
        with self.store.together():
            self._set(step, "todo" if go else "skipped", clean_text(why, 400) or None, judged=1)
            self.store.log("goes on" if go else "left out", job["id"], step["ask"], f"step {step['n']}")
            self.store.update("jobs", job["id"], state="waiting", tries=0, changed=self.desk.clock())
        self.desk.signal.fire()

    def give_up(self, job_id: int) -> None:
        """The agent couldn't judge it, or the user stopped everything: what hasn't begun doesn't begin."""
        for ask in self.store.all("SELECT id FROM asks WHERE job=? AND action=? AND state='doing'", job_id, PLAN):
            self.leave_rest(ask["id"])


def _about(action: Action | None, details: dict, n: int) -> str | int:
    """The app or server that a step is about. If it isn't about one, it stands for itself."""
    return details.get("app") or (action and action.at) or n


def _first(text: str) -> str:
    return text[:1].upper() + text[1:]


def _day(at: str) -> str:
    return f"{datetime.fromisoformat(at):%A, %d %B, at %H:%M}"


def begins(params: str) -> float | None:
    """When the user wants it, if that's not at once."""
    return _time((json.loads(params).get("steps") or [{}])[0].get("at"))


def _time(at: str | None) -> float | None:
    return datetime.fromisoformat(at).timestamp() if at else None


def when(at: float) -> str:
    return _day(f"{datetime.fromtimestamp(at):%Y-%m-%d %H:%M}")


def changes(ask: dict) -> list[tuple[str, dict]]:
    """What a question is about: its own action with its details, or those of each step of a plan."""
    found = json.loads(ask["params"])
    return [(s["action"], s["details"]) for s in found["steps"]] if ask["action"] == PLAN else [(ask["action"], found)]
