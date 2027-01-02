"""An agent's runner: one job at a time, one tool, and an answer to the desk whatever happens."""

import asyncio
import json
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock

BACKEND = Path(__file__).resolve().parent.parent
AGENTS = Path(os.environ.get("KAIRA_AGENTS") or next(p for p in (BACKEND / "agents", BACKEND.parent / "agents") if p.is_dir()))
sys.path.insert(0, str(AGENTS))

import runner  # noqa: E402
from link import Desk  # noqa: E402

MEMORY = ["mcp__desk__remember", "mcp__desk__forget"]


class PretendDesk:
    """Hands out one job, answers looks, and keeps what the agent sends."""

    def __init__(self, **job):
        self.requests = []
        self.job = {"id": 1, "turn": 1, "text": "Is Imagio fine?", "history": [], "question": None,
                    "looks": ["overview", "usage", "logs", "backup"], "actions": [], **job}   # the desk says what it can do

    async def connection(self, reader, writer):
        while line := await reader.readline():
            r = json.loads(line)
            self.requests.append(r)
            if r["do"] == "next":
                answer = {"job": self.job}
            elif r["do"] == "ask":
                answer = {"state": "waiting"} if r["params"].get("app") == "photos" or "steps" in r["params"] else {"error": "There is no such app."}
            elif r["do"] == "look" and r["what"] == "backup":
                answer = {"error": "The server can't be looked at right now."}
            elif r["do"] == "look":
                answer = {"result": f"{r['what']} {r['params']['name']}".strip()}
            else:
                answer = {}
            writer.write(json.dumps(answer).encode() + b"\n")
        writer.close()


class FakeClaude:
    """Uses its tools as told, the look tool unless `asks` are given, then answers."""

    def __init__(self, uses=(), answer="Yes, it runs.", error=False, delay=0, asks=(), keeps=None, does=()):
        self.does = does   # other tools by their names
        self.uses, self.answer, self.error, self.delay, self.asks = uses, answer, error, delay, asks
        self.shown, self.ended, self.keeps = [], 0, keeps

    def __call__(self, options):
        self.options = options
        return self

    async def connect(self):
        await asyncio.sleep(self.delay)

    async def query(self, prompt):
        self.prompt = prompt

    async def receive_response(self):
        look, *ask = self.options.mcp_servers["desk"]
        self.prompts = [*getattr(self, "prompts", []), self.prompt]
        remember = next((x for x in (look, *ask) if x.name == "remember"), None)
        if self.keeps and remember:
            self.shown.append((await remember.handler(self.keeps))["content"][0]["text"])
        for name, args in self.does:
            self.shown.append((await next(x for x in ask if x.name == name).handler(args))["content"][0]["text"])
        for args in self.uses if look.name == "look" else ():
            self.shown.append((await look.handler(args))["content"][0]["text"])
        for args in self.asks:
            if "app" in args:
                args = {"steps": [{"action": "restart", "details": args}]}
            asked = await ask[0].handler({"why": "It hangs.", **args})
            self.shown.append(asked["content"][0]["text"])
        yield AssistantMessage(content=[TextBlock(text=self.answer)], model="x")
        yield ResultMessage(subtype="error" if self.error else "success", duration_ms=1, duration_api_ms=1,
                            is_error=self.error, num_turns=1, session_id="x")

    async def disconnect(self):
        self.ended += 1


@pytest.fixture(autouse=True)
def tools_in_reach(monkeypatch):
    monkeypatch.setattr(runner, "create_sdk_mcp_server", lambda name, tools: tools)


@asynccontextmanager
async def one_job(tmp_path, claude, job=None, **settings):
    """The desk after Friday worked on one job."""
    pretend = PretendDesk(**(job or {}))
    async with await asyncio.start_unix_server(pretend.connection, tmp_path / "d.sock"):
        agent = runner.Agent("friday", claude)
        for name, value in settings.items():
            setattr(agent, name, value)
        link = await Desk.open(str(tmp_path / "d.sock"))
        await asyncio.wait_for(agent.work(link), 10)
        link.close()
        yield pretend


def test_a_job_gets_an_overview_and_its_answer_goes_back(tmp_path, monkeypatch):
    (tmp_path / "server.md").write_text("Imagio keeps the photos.", encoding="utf-8")
    monkeypatch.setattr(runner, "KNOWLEDGE", tmp_path)
    claude = FakeClaude([{"what": "logs", "name": "imagio_server"}, {"what": "backup"}])

    async def go():
        async with one_job(tmp_path, claude) as desk:
            assert [r["do"] for r in desk.requests] == ["next", "look", "look", "look", "finish"]
            assert desk.requests[-1] == {"do": "finish", "answer": "Yes, it runs.", "failed": False}
    asyncio.run(go())
    assert "Is Imagio fine?" in claude.prompt and '<look what="overview">\noverview\n</look>' in claude.prompt
    assert claude.shown == ["logs imagio_server", "The server can't be looked at right now."]
    assert "You are Friday" in claude.options.system_prompt and "Imagio keeps the photos." in claude.options.system_prompt
    assert claude.ended == 1


def test_claude_gets_no_tool_but_the_look(tmp_path):
    claude = FakeClaude()

    async def go():
        async with one_job(tmp_path, claude):
            pass
    asyncio.run(go())
    o = claude.options
    assert o.tools == [] and o.allowed_tools == ["mcp__desk__look", *MEMORY] and list(o.mcp_servers) == ["desk"]
    assert o.permission_mode == "dontAsk" and o.setting_sources == [] and "strict-mcp-config" in o.extra_args
    assert {"Bash", "Read", "Write", "WebFetch"} <= set(o.disallowed_tools)


def test_friday_gets_a_second_tool_only_if_the_desk_can_act(tmp_path):
    def instructions(**job):
        claude = FakeClaude()

        async def go():
            async with one_job(tmp_path, claude, job=job) as desk:
                return [r["what"] for r in desk.requests if r["do"] == "look"], claude.options
        return asyncio.run(go())
    looked, o = instructions()
    assert looked == ["overview"] and len(o.mcp_servers["desk"]) == 3 and "## Changing something" not in o.system_prompt
    looked, o = instructions(looks=["overview", "apps"], actions=["restart", "stop"])
    assert looked == ["overview", "apps"] and "## Changing something" in o.system_prompt
    assert o.allowed_tools == ["mcp__desk__look", "mcp__desk__ask", *MEMORY]
    step = o.mcp_servers["desk"][1].input_schema["properties"]["steps"]["items"]
    assert step["properties"]["action"]["enum"] == ["restart", "stop"]


def test_friday_only_hears_of_a_second_server_if_there_is_one():
    friday = runner.Agent("friday", {"model": "haiku"})
    text = (runner.HERE / "friday/second.md").read_text(encoding="utf-8")
    assert text not in friday.instructions({"looks": ["overview"], "actions": ["restart"]})
    assert text in friday.instructions({"looks": ["overview", "second"], "actions": []})


def test_an_agent_that_looks_again_and_again_is_stopped(tmp_path):
    claude = FakeClaude([{"what": "usage"}] * 17)

    async def go():
        async with one_job(tmp_path, claude) as desk:
            assert sum(r["do"] == "look" for r in desk.requests) == 1 + 15
    asyncio.run(go())
    assert claude.shown[-1].startswith("You have looked often enough")


@pytest.mark.parametrize("wrong, settings", [({"error": True}, {}), ({"answer": " "}, {}), ({"delay": 5}, {"limit_s": 0.1})])
def test_a_job_that_goes_wrong_still_gets_an_end(tmp_path, wrong, settings):
    claude = FakeClaude(**wrong)

    async def go():
        async with one_job(tmp_path, claude, **settings) as desk:
            assert desk.requests[-1] == {"do": "finish", "answer": runner.NO_ANSWER, "failed": True}
    asyncio.run(go())
    assert claude.ended == 1


ASK = {"id": 7, "action": "restart", "params": {"app": "photos"}, "result": None}


def heard_from(tmp_path, claude, **job) -> list[dict]:
    """What the desk hears for one job, if it can change something."""
    async def go():
        async with one_job(tmp_path, claude, {"actions": ["restart", "stop"], **job}) as desk:
            return desk.requests
    return asyncio.run(go())


def test_after_asking_for_a_yes_the_turn_is_over(tmp_path):
    claude = FakeClaude(asks=[{"app": "other"}, {"app": "photos"}, {"app": "photos"}])
    heard = heard_from(tmp_path, claude)
    assert [r["do"] for r in heard if r["do"] != "look"] == ["next", "ask", "ask"]   # the third one never leaves
    assert heard[-1] == {"do": "ask", "action": "restart", "params": {"app": "photos"}, "why": "It hangs.", "think": False, "again": False,
                         "because": []}
    assert claude.shown[0].startswith("There is no such app. So the user wasn't asked anything.") and "already asked" in claude.shown[2] and claude.ended == 1
    assert claude.options.allowed_tools == ["mcp__desk__look", "mcp__desk__ask", *MEMORY]


@pytest.mark.parametrize("state, result, answer, failed", [
    ("done", "Photos was restarted.", "Photos was restarted.", False),
    ("refused", None, "You said no, so nothing was changed.", False),
    ("unknown", "I can't tell.", "I can't tell.", False),
    ("expired", None, "Nothing was changed.", False)])
def test_a_decided_job_ends_without_claude(tmp_path, state, result, answer, failed):
    claude = FakeClaude()
    heard = heard_from(tmp_path, claude, history=[{**ASK, "state": state, "result": result}])
    assert heard == [{"do": "next"}, {"do": "finish", "answer": answer, "failed": failed}]
    assert not hasattr(claude, "options")   # never started


@pytest.mark.parametrize("wants_it_different", [False, True])
def test_the_user_asks_something_before_deciding(tmp_path, wants_it_different):
    claude = FakeClaude(answer="About a minute.", asks=[{"app": "photos"}] if wants_it_different else [])
    heard = heard_from(tmp_path, claude, history=[{**ASK, "state": "waiting"}], question={"text": "How long?"})
    assert '{"app": "photos"}' in claude.prompt and "How long?" in claude.prompt
    if wants_it_different:
        assert heard[-1]["do"] == "ask"
    else:
        assert heard[-1] == {"do": "answer", "text": "About a minute."}


@pytest.mark.parametrize("more, plan", [
    ({}, False), ({"steps": [{"action": "restart", "details": {"app": "photos"}, "at": "23:00"}]}, True), ({"steps": [{"action": "restart", "details": {"app": "photos"}, "only_if": "it hangs"}]}, True),
    ({"steps": [{"action": "restart", "details": {"app": a}} for a in ("photos", "notes")]}, True)])
def test_only_what_needs_it_is_a_plan(tmp_path, more, plan):
    steps = more.get("steps") or [{"action": "restart", "details": {"app": "photos"}}]
    heard = heard_from(tmp_path, FakeClaude(asks=[{"steps": steps, "look_after": True, **more}]))
    assert heard[-1]["think"] and heard[-1]["action"] == ("plan" if plan else "restart")
    assert heard[-1]["params"] == ({"steps": steps} if plan else {"app": "photos"})


DONE = {**ASK, "title": "restart photos", "state": "done", "result": "Photos was restarted.", "steps": []}


@pytest.mark.parametrize("wrong", [{}, {"error": True}])
@pytest.mark.parametrize("last", [{"state": "failed", "result": "It didn't start.", "think": False}, {"think": True}])
def test_it_thinks_again_if_it_failed_or_if_it_wants_to_look(tmp_path, last, wrong):
    claude, last = FakeClaude(answer="It's fast again.", **wrong), {**DONE, **last}
    heard = heard_from(tmp_path, claude, history=[last])
    assert "restart photos" in claude.prompt and last["result"] in claude.prompt
    assert heard[-1] == {"do": "finish", "answer": last["result"] if wrong else "It's fast again.", "failed": last["state"] == "failed"}


def test_after_a_failure_it_can_ask_for_the_same_again(tmp_path):
    heard = heard_from(tmp_path, FakeClaude(asks=[{"app": "photos"}]), history=[{**DONE, "state": "failed", "result": "Busy."}])
    assert heard[-1]["do"] == "ask" and heard[-1]["again"]


@pytest.mark.parametrize("says, sent", [({"needed": True, "why": "It's slow."}, {"go": True, "why": "It's slow."}),
                                        ({"needed": False, "why": "It's fast."}, {"go": False, "why": "It's fast."}),
                                        (None, {"go": False, "why": "I don't know."})])
def test_it_decides_about_the_next_step_of_its_plan(tmp_path, says, sent):
    claude = FakeClaude(answer="I don't know.", asks=[says] if says else [])
    heard = heard_from(tmp_path, claude, history=[{**DONE, "state": "doing"}], decide={"step": "update photos to 2.0", "only_if": "it's slow"})
    assert [r for r in heard if r["do"] != "look"][1:] == [{"do": "decide", **sent}]
    assert claude.options.allowed_tools == ["mcp__desk__look", "mcp__desk__decide"]   # no new wishes now
    assert "update photos to 2.0. It's for this case: it's slow." in claude.prompt


LIKE = {"kind": "like", "text": "You want no updates during the week.", "words": "never during the week"}
NO = {"action": "update", "params": {"app": "imagio"}, "why": "New.", "state": "refused", "result": None, "title": "update Imagio"}


def test_its_memory_and_the_users_words_come_with_each_job(tmp_path):
    claude = FakeClaude(keeps=LIKE)

    async def go():
        memory = [{"number": 4, "kind": "lesson", "text": "Imagio needs 4 minutes.", "since": "01 January 2027"}]
        async with one_job(tmp_path, claude, {"said": "update it, but never during the week", "memory": memory}) as desk:
            assert {"do": "remember", **LIKE, "instead_of": None, "regular": None} in desk.requests
    asyncio.run(go())
    assert "4. Imagio needs 4 minutes. (what you learned yourself, since 01 January 2027)" in claude.prompt
    assert "word for word: update it, but never during the week" in claude.prompt and claude.shown[0].startswith("You keep it in mind now")


@pytest.mark.parametrize("topic, does, sent", [
    ("updates", ("keep_quiet", {"why": "Only small repairs."}), {"do": "keep_quiet", "why": "Only small repairs."}),
    ("images", ("pick", {"numbers": [2], "words": "This one matters."}), {"do": "pick", "numbers": [2], "words": "This one matters."})])
def test_a_job_that_nobody_asked_for_can_end_without_an_answer(tmp_path, topic, does, sent):
    async def go(claude, **job):
        async with one_job(tmp_path, claude, {"actions": ["restart"], **job}) as desk:
            return desk.requests[-1], [t.name for t in claude.options.mcp_servers["desk"]]
    last, tools = asyncio.run(go(FakeClaude(does=[does, does]), topic=topic))
    assert last == sent and does[0] in tools   # once, and the words that Claude ends with go nowhere
    for job in ({}, {"topic": "trouble"}, {"topic": topic, "history": [{**NO, "state": "done", "think": True}]}):   # there, the user waits for an answer
        last, tools = asyncio.run(go(FakeClaude(), **job))
        assert last["do"] == "finish" and does[0] not in tools


@pytest.mark.parametrize("said, marked", [("(earlier: Restart photos)\nIs something wrong with my images?", True), ("Is something wrong with my images?", False)])
def test_what_the_user_said_before_isnt_done_again(tmp_path, said, marked):
    claude = FakeClaude()

    async def go():
        async with one_job(tmp_path, claude, {"said": said}):
            pass
    asyncio.run(go())
    assert said in claude.prompt and ("don't do that again" in claude.prompt) == marked


def test_it_can_search_in_an_apps_messages(tmp_path):
    async def go():
        async with one_job(tmp_path, FakeClaude([{"what": "logs", "name": "db", "text": "error", "hours": 48, "line": 3}])) as desk:
            assert desk.requests[2]["params"] == {"name": "db", "text": "error", "hours": 48}
    asyncio.run(go())


@pytest.mark.parametrize("more, learns", [({}, False), ({"noes": 2}, False), ({"noes": 3}, True), ({"wrote": ["never during the week"]}, True)])
def test_it_learns_from_a_no_only_if_that_says_something(tmp_path, more, learns):
    claude = FakeClaude(keeps=LIKE)

    async def go():
        async with one_job(tmp_path, claude, {"history": [NO], "actions": ["update"], **more}) as desk:
            assert desk.requests[-1]["answer"] == "You said no, so nothing was changed."
            assert [r["do"] for r in desk.requests] == ["next", *(["remember"] if learns else []), "finish"]
    asyncio.run(go())
    if learns:
        assert [t.name for t in claude.options.mcp_servers["desk"]] == ["remember"]   # it can't read anything there that others wrote


def test_if_learning_goes_wrong_the_job_still_ends(tmp_path):
    async def go():
        async with one_job(tmp_path, FakeClaude(error=True), {"history": [NO], "noes": 5}) as desk:
            assert desk.requests[-1] == {"do": "finish", "answer": "You said no, so nothing was changed.", "failed": False}
    asyncio.run(go())


def test_it_looks_for_a_lesson_if_the_first_try_didnt_help(tmp_path):
    claude = FakeClaude()

    async def go():
        tried = [{**NO, "state": "done", "think": True, "result": "Imagio runs.", "action": a, "title": f"{a} Imagio"} for a in ("restart", "go_back")]
        async with one_job(tmp_path, claude, {"history": tried, "tried_again": True, "actions": ["restart", "go_back"]}) as desk:
            assert desk.requests[-1]["do"] == "finish"
    asyncio.run(go())
    lesson, job = claude.prompts
    assert "Is there a lesson" in lesson and "restart Imagio" in lesson and "Is there a lesson" not in job
