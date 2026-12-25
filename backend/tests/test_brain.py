"""Brain with a fake Claude client: streaming, time-outs, recovery, busy handling, instructions."""

import asyncio
import dataclasses

from claude_agent_sdk import ResultMessage, StreamEvent

from brain import Brain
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


def test_web_tool_marks_turn(db, recorder):
    brain, _, turn = make_brain(db, recorder, [[tool_start("WebSearch"), delta("Found it."), result()]])
    events = asyncio.run(collect(brain, "search"))
    assert turn.web_seen
    assert any(e["type"] == "tool" and e["label"] == "Searching the web" for e in events)


def test_instructions_include_memory_and_recent_context(db, recorder):
    fid = db.add_fact("Works at Infinii", "work")
    db.add_message("user", "What's the weather?")
    db.add_message("assistant", "Sunny and warm.")
    brain, clients, _ = make_brain(db, recorder, [[result()], [result()]])

    async def run():
        await brain.start()      # after a restart: recent context included
        await brain.reset()      # New chat: no recent context

    asyncio.run(run())
    restarted = clients[0].options.system_prompt
    fresh = clients[1].options.system_prompt
    assert f"#{fid} [work] Works at Infinii" in restarted and f"#{fid} [work]" in fresh
    assert "User: What's the weather?" in restarted and "Kaira: Sunny and warm." in restarted
    assert "What's the weather?" not in fresh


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
