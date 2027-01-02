"""Each of the eight words, and which one wins if two fit."""

from datetime import datetime

from mood import ASLEEP_AFTER_S, HAPPY_S, PETTED_S, WORDS, Mood

NOON = datetime(2027, 1, 4, 12).timestamp()


class World:
    def __init__(self, at=NOON):
        self.now, self.ill = at, False
        self.mood = Mood(lambda: self.ill, lambda: self.now)

    def friday(self, *jobs, troubles=()):
        self.mood.look({"jobs": [{"id": i, "state": s, "question": "restart it" if s == "waiting" else None, **more}
                                 for i, s, more in ((*j, {})[:3] for j in jobs)], "troubles": list(troubles)})

    @property
    def word(self):
        return self.mood.word()


def test_nothing_special_and_then_sleep():
    w = World()
    assert w.word == "awake"
    w.now += ASLEEP_AFTER_S - 1
    assert w.word == "awake"
    w.now += 1
    assert w.word == "asleep"
    w.mood.active()
    assert w.word == "awake"


def test_at_night_she_falls_asleep_sooner():
    for hour, asleep in ((22, False), (23, True), (3, True), (6, True), (7, False)):
        w = World(datetime(2027, 1, 4, hour).timestamp())
        w.now += 2 * 60
        assert (w.word == "asleep") is asleep, hour


def test_petting_wakes_her_and_lasts_three_seconds():
    w = World()
    w.now += ASLEEP_AFTER_S
    w.mood.touched()
    assert w.word == "petted"
    w.now += PETTED_S
    assert w.word == "awake"


def test_fridays_job_from_the_beginning_to_the_end():
    w = World()
    w.friday((1, "finished"))   # from before she started, so it's no news
    assert w.word == "awake"
    w.friday((1, "finished"), (2, "running"))
    assert w.word == "curious"
    w.friday((1, "finished"), (2, "waiting"))
    assert w.word == "asking"
    w.friday((1, "finished"), (2, "finished"))
    assert w.word == "happy"
    w.now += HAPPY_S
    w.friday((1, "finished"), (2, "finished"))
    assert w.word == "awake"
    w.friday((3, "finished"))   # so quick that she never saw it running
    assert w.word == "happy"


def test_a_job_that_did_not_go_well_makes_nobody_happy():
    for state, more in (("failed", {}), ("stopped", {}), ("unanswered", {}), ("finished", {"refused": True})):
        w = World()
        w.friday((1, "running"))
        w.friday((1, state, more))
        assert w.word == "awake", state


def test_a_problem_on_the_server_and_its_end():
    w = World()
    w.friday()
    w.friday(troubles=["Imagio keeps restarting."])
    assert w.word == "worried"
    w.friday()
    assert w.word == "happy"
    w.mood.look(None)   # the desk is gone, so nobody knows
    w.now += HAPPY_S
    assert w.word == "awake"


def test_which_one_wins():
    """All at once, and then the first one goes away each time."""
    w = World()
    w.friday((1, "running"), (2, "running"), (3, "running"))
    w.now += ASLEEP_AFTER_S
    w.friday((1, "finished"), (2, "waiting"), (3, "running"), troubles=["The disk is full."])
    w.ill = True
    w.mood._petted = w.now
    seen = [w.word]
    w.ill = False
    seen.append(w.word)
    w.mood._petted = 0
    seen.append(w.word)
    w.mood.troubles = False
    seen.append(w.word)
    w.mood.asking = False
    seen.append(w.word)
    w.mood._happy = 0
    seen.append(w.word)
    w.mood.working = False
    seen.append(w.word)
    w.mood.active()
    seen.append(w.word)
    assert tuple(seen) == WORDS
