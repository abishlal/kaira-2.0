"""How Kaira feels, as one of eight words. Plain rules, without AI.

A client only gets the word and draws it. So every client shows the same mood, without having to know the rules. What a client sees
by itself comes first there: no connection, the user is talking, she is thinking, she is speaking.
"""

import time
from datetime import datetime
from typing import Callable

from desk import ENDED

WORDS = ("unwell", "petted", "worried", "asking", "happy", "curious", "asleep", "awake")   # the first one that fits wins
PETTED_S = 3
HAPPY_S = 60
ASLEEP_AFTER_S, ASLEEP_AT_NIGHT_S = 10 * 60, 2 * 60
NIGHT_FROM, NIGHT_TO = 23, 7


class Mood:
    def __init__(self, unwell: Callable[[], bool] = lambda: False, clock: Callable[[], float] = time.time):
        self._unwell, self._clock = unwell, clock
        self._petted = self._happy = 0.0     # when that was
        self._active = clock()               # when somebody last did something
        self._open: set[int] | None = None   # Friday's jobs that weren't over at the last look. None = not looked yet
        self._newest = 0
        self.troubles = self.asking = self.working = False

    def active(self) -> None:
        self._active = self._clock()

    def touched(self) -> None:
        self._petted = self._clock()
        self.active()

    def look(self, overview: dict | None) -> None:
        """What the desk says about Friday."""
        jobs, before = (overview or {}).get("jobs", []), self.troubles
        self.troubles = bool((overview or {}).get("troubles"))
        self.asking = any(j["question"] for j in jobs if j["state"] not in ENDED)
        self.working = any(j["state"] in ("queued", "running") for j in jobs)
        if overview is None:
            return
        if self._open is not None:
            new = [j for j in jobs if j["id"] in self._open or j["id"] > self._newest]
            if before and not self.troubles or any(j["state"] == "finished" and not j.get("refused") for j in new):
                self._happy = self._clock()
        self._open = {j["id"] for j in jobs if j["state"] not in ENDED}
        self._newest = max([self._newest, *(j["id"] for j in jobs)])

    def word(self) -> str:
        now = self._clock()
        hour, idle = datetime.fromtimestamp(now).hour, now - self._active
        night = hour >= NIGHT_FROM or hour < NIGHT_TO
        fits = {"unwell": self._unwell(), "petted": now - self._petted < PETTED_S, "worried": self.troubles, "asking": self.asking,
                "happy": now - self._happy < HAPPY_S, "curious": self.working,
                "asleep": idle >= (ASLEEP_AT_NIGHT_S if night else ASLEEP_AFTER_S), "awake": True}
        return next(word for word in WORDS if fits[word])
