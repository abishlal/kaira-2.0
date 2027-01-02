"""Brain with a fake Claude client: streaming, time-outs, recovery, busy handling, instructions."""

import asyncio
import dataclasses

from claude_agent_sdk import ResultMessage, StreamEvent

from brain import Brain
from desk import Desk
from tools import TurnState, build_tools

HANG = object()


def delta(text):
    return StreamEvent(uuid="u", session_id="s", parent_tool_use_id=None,
                       event={"type": "content_block_delta", "delta": {"type": "text_delta", "text": text}})


def tool_start(name):
    return StreamEvent(uuid="u", session_id="s", parent_tool_use_id=None,
                       event={"type": "content_block_start", "content_block": {"type": "tool_use", "name": name}})


def result(**overrides):
    base = {"subtype": "success", "duration_ms": 5, "duration_api_ms": 5, "is_error": False, "num_turns": 1,
            "session_id": "s"}
    values = {f.name: base.get(f.name) for f in dataclasses.fields(ResultMessage)
              if f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING}
    values.update(overrides)
    return ResultMessage(**values)


class FakeClient:
    def __init__(self, script):
        self.script = script
        self.prompts = []
        self.options = None
        self.interrupted = self.disconnected = False

    async def connect(self):
        pass

    async def query(self, prompt):
        self.prompts.append(prompt)

    def receive_response(self):
        async def gen():
            for item in self.script:
                if item is HANG:
                    await asyncio.sleep(3600)
                yield item
        return gen()

    async def interrupt(self):
        self.interrupted = True

    async def disconnect(self):
        self.disconnected = True

    async def set_model(self, model):
        pass


def make_brain(db, recorder, scripts, **timeouts):
    """Each new client (initial and after recovery) gets the next script."""
    clients = []
    turn = TurnState()

    def factory(options):
        client = FakeClient(scripts[len(clients)])
        client.options = options
        clients.append(client)
        return client

    brain = Brain(build_tools(db, recorder, turn), db, turn, client_factory=factory, login_check=lambda: True)
    for k, v in timeouts.items():
        setattr(brain, k, v)
    return brain, clients, turn


async def collect(brain, text):
    return [ev async for ev in brain.ask(text)]


def test_streams_text_and_finishes(db, recorder):
    brain, clients, _ = make_brain(db, recorder, [[delta("Hello "), delta("there."), result()]])
    events = asyncio.run(collect(brain, "hi"))
    assert "".join(e["text"] for e in events if e["type"] == "text") == "Hello there."
    assert events[-1]["type"] == "done"
    assert clients[0].prompts[0].endswith("] hi")  # date/time prefix added
    assert brain.ready


def test_the_brackets_in_front_of_a_question_are_never_read_out(db, recorder):
    """Now and then Claude begins its answer with them, too."""
    end = StreamEvent(uuid="u", session_id="s", parent_tool_use_id=None, event={"type": "content_block_stop"})
    def said(*script):
        async def go():
            brain, *_ = make_brain(db, recorder, [[*script, result()]])
            return [e["text"] async for e in brain.ask("hi") if e["type"] == "text"]
        return asyncio.run(go())
    assert "".join(said(delta("[Thurs"), delta("day 31 December 2026, 03:06 PM"), delta("] I don't"), delta(" post."), end)) == "I don't post.\n"
    assert "".join(said(delta("Let me see."), end, delta("[Friday 1 January 2027, 09:00 AM; Friday isn't here]\n\nNo."), end)) == "Let me see.\nNo.\n"
    assert said(delta("[so"), delta("ftly] La"), delta(" la [Monday 1] la"), end) == ["[softly] La", " la [Monday 1] la", "\n"]   # her own brackets stay
    assert said(delta("[never closed"), end) == ["[never closed\n"]


def test_each_answer_has_its_own_cost(db, recorder):
    """Claude Code says what the whole session has cost so far."""
    brain, clients, _ = make_brain(db, recorder, [[result(total_cost_usd=0.02)], [result(total_cost_usd=0.01)]])

    async def run():
        costs = [(await collect(brain, "one"))[-1]["cost_usd"]]
        clients[0].script = [result(total_cost_usd=0.05)]
        costs.append((await collect(brain, "two"))[-1]["cost_usd"])
        await brain.reset()
        await brain._warm_task   # this has its cost as well
        clients[1].script = [result(total_cost_usd=0.04)]
        return [*costs, (await collect(brain, "three"))[-1]["cost_usd"]]
    assert [round(c, 4) for c in asyncio.run(run())] == [0.02, 0.03, 0.03]


def test_hung_reply_times_out_and_recovers(db, recorder):
    scripts = [[delta("Let me"), HANG], [delta("Fresh answer."), result()]]
    brain, clients, _ = make_brain(db, recorder, scripts, idle_timeout=0.2)

    async def run():
        first = await collect(brain, "slow question")
        second = await collect(brain, "next question")
        return first, second

    first, second = asyncio.run(run())
    errors = [e for e in first if e["type"] == "error"]
    assert errors and errors[0].get("timeout")
    assert brain.recoveries == 1
    assert clients[0].interrupted and clients[0].disconnected
    assert len(clients) == 2  # a new session replaced the stuck one
    assert "".join(e["text"] for e in second if e["type"] == "text") == "Fresh answer."


class SlowClient(FakeClient):
    """Takes a moment to connect and to hand over a question."""
    connecting = sending = 0.0

    async def connect(self):
        await asyncio.sleep(self.connecting)

    async def query(self, prompt):
        await asyncio.sleep(self.sending)
        await super().query(prompt)


def cut_off(db, recorder, connecting=0.0, sending=0.0):
    """The user talks on while the question is on its way to Claude, and asks something else after that."""
    clients = []

    def factory(options):
        clients.append(client := SlowClient([delta("Sure."), result()]))
        client.connecting, client.sending = connecting, sending
        return client

    async def go():
        turn = TurnState()
        brain = Brain(build_tools(db, recorder, turn), db, turn, client_factory=factory, login_check=lambda: True)
        brain.lock_timeout = 1
        first = asyncio.create_task(collect(brain, "Oh."))
        await asyncio.sleep(0.05)
        first.cancel()
        await brain.interrupt()
        events = await collect(brain, "How is Friday?")
        await asyncio.wait_for(brain.reset(), 3)   # New chat works as well
        return "".join(e.get("text") or e.get("message") or "" for e in events)
    return asyncio.run(go()), clients


def test_a_question_cut_off_on_its_way_does_not_block_the_next_one(db, recorder):
    """31 December 2026: after such a moment she only said that she was still finishing the last answer, until a restart."""
    said, clients = cut_off(db, recorder, sending=0.2)
    assert said == "Sure." and clients[0].interrupted
    assert [p.split("] ")[1] for p in clients[0].prompts] == ["Oh.", "How is Friday?"]


def test_a_question_cut_off_before_it_is_sent_never_reaches_claude(db, recorder):
    said, clients = cut_off(db, recorder, connecting=0.2)
    assert said == "Sure." and not clients[0].interrupted
    assert [p.split("] ")[1] for p in clients[0].prompts] == ["How is Friday?"]


def test_a_question_is_not_lost_if_claude_died_since_the_last_one(db, recorder):
    """The first question after that used to end with "Claude error: Cannot write to terminated process"."""
    brain, clients, _ = make_brain(db, recorder, [[delta("One."), result()], [delta("Two."), result()]])

    async def dead(_prompt):
        raise ConnectionError("Cannot write to terminated process (exit code: -9)")

    async def run():
        await collect(brain, "first")
        clients[0].query = dead
        return await collect(brain, "second")
    events = asyncio.run(run())
    assert [e["type"] for e in events] == ["text", "done"] and events[0]["text"] == "Two."
    assert clients[0].disconnected and clients[1].prompts[0].endswith("] second") and brain.ready


def test_if_claude_does_not_come_back_the_user_hears_it(db, recorder):
    brain, clients, _ = make_brain(db, recorder, [[], [], []])
    make, tried = brain._client_factory, []

    def factory(options):
        client = make(options)

        async def dead(prompt):
            tried.append(prompt)
            raise ConnectionError("gone")
        client.query = dead
        return client
    brain._client_factory = factory
    events = asyncio.run(collect(brain, "hi"))
    assert [e["type"] for e in events] == ["error"] and "gone" in events[0]["message"] and len(tried) == 2 and not brain.ready


def test_total_turn_timeout(db, recorder):
    async def slow_stream():
        pass

    # Deltas keep arriving (no idle time-out) but the whole turn is too long.
    class Trickle(FakeClient):
        def receive_response(self):
            async def gen():
                while True:
                    await asyncio.sleep(0.05)
                    yield delta(".")
            return gen()

    turn = TurnState()
    made = []

    def factory(options):
        made.append(Trickle([]) if not made else FakeClient([result()]))
        return made[-1]

    brain = Brain(build_tools(db, recorder, turn), db, turn, client_factory=factory, login_check=lambda: True)
    brain.turn_timeout = 0.3
    events = asyncio.run(collect(brain, "go"))
    assert any(e["type"] == "error" and e.get("timeout") for e in events)
    assert brain.recoveries == 1


def test_busy_brain_answers_quickly_instead_of_waiting_forever(db, recorder):
    brain, _, _ = make_brain(db, recorder, [[HANG], [result()]], idle_timeout=0.6, lock_timeout=0.1)

    async def run():
        first = asyncio.create_task(collect(brain, "one"))
        await asyncio.sleep(0.05)
        second = await collect(brain, "two")
        await first
        return second

    second = asyncio.run(run())
    assert second[0]["type"] == "error" and "still finishing" in second[0]["message"]


def test_instructions_include_memory_and_recent_context(db, recorder):
    fid = db.add_fact("Works at Infinii")
    db.add_message("user", "Do you like rain?")
    db.add_message("assistant", "I love rain.")
    brain, clients, _ = make_brain(db, recorder, [[result()], [result()]])

    async def run():
        await brain.start()      # after a restart: recent context included
        await brain.reset()      # New chat: no recent context

    asyncio.run(run())
    restarted = clients[0].options.system_prompt
    fresh = clients[1].options.system_prompt
    assert f"#{fid} Works at Infinii" in restarted and f"#{fid} Works" in fresh and "(1 of 60 lines)" in fresh
    assert "User: Do you like rain?" in restarted and "Kaira: I love rain." in restarted
    assert "Do you like rain?" not in fresh


def test_claude_gets_five_tools_and_nothing_of_its_own(db, recorder, tmp_path):
    options = {}
    for desk in (None, Desk(str(tmp_path / "none.sock"))):
        turn = TurnState()
        options[bool(desk)] = Brain(build_tools(db, recorder, turn, desk), db, turn)._options(include_recent=False)
    for o in options.values():
        assert o.tools == [] and {"WebSearch", "WebFetch", "Bash", "Read"} <= set(o.disallowed_tools)
        assert o.permission_mode == "dontAsk" and o.setting_sources == [] and "strict-mcp-config" in o.extra_args
    assert options[True].allowed_tools == [f"mcp__kaira__{t}" for t in ("remember", "forget", "ask_friday", "friday_jobs", "stop_friday")]
    assert options[False].allowed_tools == ["mcp__kaira__remember", "mcp__kaira__forget"]
    assert "Friday isn't set up" in options[False].system_prompt and "Friday isn't set up" not in options[True].system_prompt


def test_new_session_is_warmed_up_before_the_first_question(db, recorder):
    brain, clients, _ = make_brain(db, recorder, [[delta("ready"), result()]])

    async def run():
        await brain.start()
        await brain._warm_task
        return await collect(brain, "hi")

    events = asyncio.run(run())
    assert [p.endswith("hi") for p in clients[0].prompts] == [False, True]
    assert events[-1]["type"] == "done"


def test_warm_up_is_skipped_once_the_user_has_asked(db, recorder):
    brain, clients, _ = make_brain(db, recorder, [[delta("Hello."), result()]])

    async def run():
        await collect(brain, "hi")
        await brain._pump_task
        await brain._warm_up()

    asyncio.run(run())
    assert len(clients[0].prompts) == 1


def test_stuck_warm_up_gets_a_fresh_session(db, recorder):
    brain, clients, _ = make_brain(db, recorder, [[HANG], [delta("Hello."), result()]], warm_up_timeout=0.05)

    async def run():
        await brain.start()
        await brain._warm_task
        return await collect(brain, "hi")

    events = asyncio.run(run())
    assert clients[0].disconnected and len(clients) == 2
    assert "".join(e["text"] for e in events if e["type"] == "text") == "Hello."


def test_question_waits_for_a_stuck_warm_up_to_be_replaced(db, recorder):
    brain, clients, _ = make_brain(db, recorder, [[HANG], [delta("Hello."), result()]],
                                   warm_up_timeout=0.1, lock_timeout=0.05)

    async def slow_disconnect():
        await asyncio.sleep(0.1)

    async def run():
        await brain.start()
        clients[0].disconnect = slow_disconnect
        await asyncio.sleep(0.02)  # the warm-up is running
        return await collect(brain, "hi")

    events = asyncio.run(run())
    assert [e["text"] for e in events if e["type"] == "text"] == ["Hello."]
    assert not [e for e in events if e["type"] == "error"]


def test_no_login_reports_error_without_starting(db, recorder):
    turn = TurnState()
    brain = Brain(build_tools(db, recorder, turn), db, turn, client_factory=lambda o: FakeClient([]),
                  login_check=lambda: False)
    events = asyncio.run(collect(brain, "hi"))
    assert events[0]["type"] == "error" and "login" in events[0]["message"].lower()


def test_each_question_carries_how_friday_is_doing(db, recorder):
    async def go():
        brain, clients, _ = make_brain(db, recorder, [[result()]])
        await brain.start()
        await brain._warm_task
        [_ async for _ in brain.ask("hello")]
        assert ";" not in clients[0].prompts[-1] and clients[0].prompts[-1].endswith("] hello")
        brain._toolset.now = lambda: ["Friday isn't here right now"]
        [_ async for _ in brain.ask("hello", written=True)]
        assert clients[0].prompts[-1].endswith("; on Telegram; Friday isn't here right now] hello")
    asyncio.run(go())
