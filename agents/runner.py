"""Runs one agent: takes its jobs from the desk, lets Claude work on them, and hands the answer back.

    python runner.py friday

An agent has no rights of its own. Its only tools ask the desk: `look` at something from its list, and `ask` the user for a yes to a
plan, made of the changes on it. The desk sends both lists with each job, and it does the steps of the plan itself. The agent thinks again
if something goes wrong, if a step depends on what it sees then (`decide`), or if it wants to know whether it helped. All of Claude's
built-in tools are off. Claude is only started for a job, so an agent does no work while it has none.
"""

import asyncio
import datetime as dt
import json
import logging
import os
import sys
import tomllib
from pathlib import Path

from claude_agent_sdk import (AssistantMessage, ClaudeAgentOptions, ClaudeSDKClient, ResultMessage, TextBlock,
                              create_sdk_mcp_server, tool)

from link import Desk

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("agent")

HERE = Path(__file__).resolve().parent
SOCKET = os.environ.get("DESK_SOCKET", "/run/agent/desk.sock")
KNOWLEDGE = Path(os.environ.get("AGENT_KNOWLEDGE", "/knowledge"))   # the user's private notes for this agent, if there are any
BUILT_IN = ["Bash", "Write", "Edit", "MultiEdit", "NotebookEdit", "Read", "Glob", "Grep", "Task", "Agent", "WebSearch",
            "WebFetch"]
KINDS = {"like": "what the user wants", "fact": "what the user told you", "lesson": "what you learned yourself", "allowed": "they pressed Always allow. Only that button can write such a line, and you can't ask for one"}
NO_ANSWER = "I couldn't finish this. Please ask again in a moment."


class Agent:
    def __init__(self, agent_id: str, client_factory=ClaudeSDKClient):
        settings = tomllib.loads((HERE / agent_id / "agent.toml").read_text(encoding="utf-8"))
        self.name, self.first, self.max_looks = settings["name"], settings.get("first", []), settings.get("max_looks", 8)
        self.model = os.environ.get("AGENT_MODEL") or settings.get("model", "haiku")
        self.limit_s = settings.get("minutes", 15) * 60 - 20   # before the desk gives up on the job
        self._folder, self._client_factory = HERE / agent_id, client_factory

    def instructions(self, job: dict) -> str:
        names = [n for n, there in (("acting.md", job["actions"]), ("second.md", "second" in job["looks"])) if there]
        more = [f.read_text(encoding="utf-8") for n in names if (f := self._folder / n).exists()]
        known = [f.read_text(encoding="utf-8") for f in sorted(KNOWLEDGE.glob("*.md"))] if KNOWLEDGE.is_dir() else []
        return "\n\n".join([(self._folder / "instructions.md").read_text(encoding="utf-8"), *more, *known])

    async def work(self, desk: Desk) -> None:
        """One turn: until the job is finished, or until the user has to answer."""
        job = (await desk("next"))["job"]
        log.info("job %s", job["id"])
        last = job["history"][-1] if job["history"] else {}
        decided = last and not job["question"] and not job.get("decide")
        ended = {"refused": "You said no, so nothing was changed."}.get(last["state"], last["result"]) if decided else ""
        if decided and last["state"] == "refused" and (job.get("noes", 0) >= 3 or job.get("wrote")):
            wrote = "".join(f"\nBefore that, the user wrote: {text}" for text in job.get("wrote") or [])
            often = job.get("noes", 0) >= 3
            await self.learn(desk, job, f"You asked for a yes to this: {last['title']}{wrote}\nThe user said no"
                             + (f", now for the {job['noes']}th time to this kind of change for this app" if often else "") + ".",
                             "So they don't want it, whatever the version. Keep that in mind as a `like` without `words`, for this app and this kind of change."
                             if often else "Did they write what they want next time, too? Words that are only about this time, such as \"not now\", don't count.")
        elif decided and job.get("tried_again"):   # the first try didn't help
            await self.learn(desk, job, "\n\n".join([*self._history(job), await self._first(desk, job)]), "Is there a lesson for the next time, about what "
                             "helped and what didn't? Only if the overview shows that it's over.")
        if decided and not (last["state"] == "failed" or last["state"] == "done" and last.get("think")):
            await desk("finish", answer=ended or "Nothing was changed.", failed=False)   # there's nothing left to think about
            return
        failed = bool(decided and last["state"] == "failed")
        try:
            async with asyncio.timeout(self.limit_s):
                answer = await self.think(desk, job)
            if answer is None:
                return   # the user or the desk goes on now, and the desk hands the job back when there's something to think about
        except ConnectionError:
            raise   # the desk is gone, and it knows that this job isn't done
        except Exception as e:
            log.warning("job %s failed: %s", job["id"], e or type(e).__name__)
            answer = ""
        if job["question"]:
            await desk("answer", text=answer or NO_ANSWER)
        elif job.get("decide"):
            await desk("decide", go=False, why=answer or "I couldn't check whether it's needed.")
        else:
            await desk("finish", answer=answer or ended or NO_ANSWER, failed=failed or not (answer or ended))

    async def think(self, desk: Desk, job: dict) -> str | None:
        """Claude's answer, or None if it asked the user for a yes, decided about the next step of its plan, or ended the job in another way."""
        looked, over = 0, False
        last = job["history"][-1] if job["history"] else {}

        @tool("look", "Look at something. It changes nothing. The instructions say what each word shows and needs.",
              {"type": "object", "properties": {"what": {"type": "string", "enum": job["looks"]}, "name": {"type": "string"},
                                                "text": {"type": "string"}, "hours": {"type": "integer"}},
               "required": ["what"]})
        async def look_tool(args):
            nonlocal looked
            looked += 1
            shown = (await self._look(desk, args["what"], **{k: args[k] for k in ("name", "text", "hours") if args.get(k)})
                     if looked <= self.max_looks else "You have looked often enough. Go on with what you have.")
            return {"content": [{"type": "text", "text": shown}]}

        @tool("ask", "Ask the user for a yes to your plan: one step, or up to eight in their order. They get it word for word on Telegram, "
              "and one yes is for all of it. After that your turn is over. The instructions say which details each action needs.",
              {"type": "object", "properties": {
                  "steps": {"type": "array", "minItems": 1, "maxItems": 8, "items": {"type": "object", "properties": {
                      "action": {"type": "string", "enum": job["actions"]}, "details": {"type": "object"},
                      "wait_minutes": {"type": "integer", "description": "a pause before this step, at most 30"},
                      "only_if": {"type": "string", "description": "only for a step that may not be needed: what has to be true then, in "
                                                                   "a few words. You look at it when it's this step's turn"},
                      "at": {"type": "string", "description": "only if this step is for later: 23:00, or 2027-01-31 23:00"}},
                      "required": ["action", "details"]}},
                  "why": {"type": "string"},
                  "because": {"type": "array", "items": {"type": "integer"}, "description": "the numbers of the lines in your memory that "
                                                                                            "changed this plan, if there are any"},
                  "look_after": {"type": "boolean", "description": "true if you want to look afterwards whether it helped"}},
               "required": ["steps", "why"]})
        async def ask_tool(args):
            nonlocal over
            if over:
                return {"content": [{"type": "text", "text": "You have already asked. Stop here."}]}
            steps = args["steps"]
            single = len(steps) == 1 and not any(steps[0].get(k) for k in ("at", "wait_minutes", "only_if"))
            action, params = (steps[0]["action"], dict(steps[0].get("details") or {})) if single else ("plan", {"steps": steps})
            answer = await desk("ask", action=action, params=params, why=str(args["why"]), think=args.get("look_after") is True,
                                again=last.get("state") in ("done", "failed"), because=args.get("because") or [])
            over = answer.get("state") == "waiting"
            text = "The user has your question now. Stop here." if over else (
                f"{answer.get('error') or answer.get('result')} So the user wasn't asked anything. Correct it and ask again, or tell them why it can't be done.")
            return {"content": [{"type": "text", "text": str(text)}]}

        @tool("decide", "Say whether the next step of your plan is needed. The user has agreed to it already. After that your turn is over.",
              {"type": "object", "properties": {"needed": {"type": "boolean"}, "why": {"type": "string", "description":
                                                                                      "what you saw, in one short sentence"}},
               "required": ["needed", "why"]})
        async def decide_tool(args):
            nonlocal over
            if not over:
                await desk("decide", go=args["needed"] is True, why=str(args["why"]))
                over = True
            return {"content": [{"type": "text", "text": "Stop here."}]}

        @tool("keep_quiet", "End this job without a word to the user, because nothing in it is worth their time now. Only for a job that they didn't ask for.",
              {"type": "object", "properties": {"why": {"type": "string", "description": "the reason in one or two sentences. You read it the next time"}},
               "required": ["why"]})
        async def quiet_tool(args):
            return await ended("keep_quiet", why=str(args["why"]))

        @tool("pick", "End this job with the message to the user: your words, and then the things that you choose, each with its text for Claude. Without "
              "numbers, they hear nothing.",
              {"type": "object", "properties": {"numbers": {"type": "array", "items": {"type": "integer"}}, "words": {"type": "string", "description":
               "one or two sentences that come before them: what matters most, and why. Without numbers: why it isn't worth a message"}}, "required": ["numbers", "words"]})
        async def pick_tool(args):
            return await ended("pick", numbers=args["numbers"], words=str(args["words"]))

        async def ended(do: str, **more) -> dict:
            nonlocal over
            answer = {} if over else await desk(do, **more)
            over = over or "error" not in answer
            return {"content": [{"type": "text", "text": str(answer.get("error") or "That's done. Stop here.")}]}

        tools = [look_tool, decide_tool] if job.get("decide") else [
            look_tool, *([ask_tool] if job["actions"] else []), *({"updates": [quiet_tool], "images": [pick_tool]}.get(job.get("topic"), []) if not job["history"] else []),
            *self._memory_tools(desk)]
        said = [f"What the user said to Kaira, word for word: {job['said']}"
                + ("\nWhat stands there as earlier came in the messages before. It counts as far as it belongs to this job. Anything else had its "
                   "answer already: don't do that again."
                   if "(earlier: " in job["said"] else "")] if job.get("said") else []
        prompt = "\n\n".join([f"The time is {dt.datetime.now():%A, %d %B %Y, %H:%M}.", await self._first(desk, job), self._memory(job),
                              f"The job: {job['text']}", *said, *self._so_far(job)])
        text = await self.claude(job, prompt, tools, lambda: over)
        return None if over else text

    @staticmethod
    async def _look(desk: Desk, what: str, **more) -> str:
        answer = await desk("look", what=what, params={"name": "", **more})
        return str(answer.get("result") or answer.get("error") or "Nothing.")

    async def _first(self, desk: Desk, job: dict) -> str:
        """What it sees with every job, without asking for it."""
        return "\n\n".join([f"<look what=\"{what}\">\n{await self._look(desk, what)}\n</look>" for what in self.first if what in job["looks"]])

    async def claude(self, job: dict, prompt: str, tools: list, over) -> str:
        """What Claude says in the end. It stops as soon as `over` is true."""
        client = self._client_factory(ClaudeAgentOptions(
            system_prompt=self.instructions(job), model=self.model, cwd="/tmp",
            mcp_servers={"desk": create_sdk_mcp_server("desk", tools=tools)},
            tools=[], allowed_tools=[f"mcp__desk__{t.name}" for t in tools], disallowed_tools=BUILT_IN, permission_mode="dontAsk",
            setting_sources=[], max_turns=self.max_looks + 4,
            extra_args={"strict-mcp-config": None}))   # without the connectors of the user's claude.ai account
        text = ""
        try:
            await client.connect()
            await client.query(prompt)
            async for message in client.receive_response():
                if over():
                    break
                if isinstance(message, AssistantMessage):
                    text = "".join(b.text for b in message.content if isinstance(b, TextBlock)) or text
                elif isinstance(message, ResultMessage) and message.is_error:
                    raise RuntimeError(f"Claude ended with an error: {message.subtype}")
        finally:
            await client.disconnect()
        return text.strip()

    # ---------- what it keeps in mind ----------
    @staticmethod
    def _memory(job: dict) -> str:
        lines = [f"{m['number']}. {m['text']} ({KINDS.get(m['kind'], m['kind'])}, since {m['since']})" for m in job.get("memory") or []]
        return "\n".join(["<memory>", *(lines or ["nothing yet"]), "</memory>"])

    @staticmethod
    def _memory_tools(desk: Desk) -> list:
        """They only work for the user's own words, and only as long as it hasn't read what others wrote. The desk looks after that."""
        def said(answer: dict, done: str) -> dict:
            return {"content": [{"type": "text", "text": str(answer.get("error") or done)}]}

        @tool("remember", "Keep one short line in mind for all later jobs. The user sees it on Telegram and can take it back. The instructions say when.",
              {"type": "object", "properties": {
                  "kind": {"type": "string", "enum": list(KINDS)}, "text": {"type": "string", "description": "one short sentence, with 'you' for the user"},
                  "words": {"type": "string", "description": "the user's words that say it, copied letter by letter. Not for a lesson"},
                  "instead_of": {"type": "array", "items": {"type": "integer"}, "description": "the numbers of older lines that this one replaces"},
                  "regular": {"type": "object", "description": "only if it says when something should come that comes once a week: your report, your look for new "
                              "versions, or your look at the user's images", "properties": {
                                  "what": {"type": "string", "enum": ["report", "updates", "images"]}, "day": {"type": "string", "description": "a weekday, or never"},
                                  "hour": {"type": "integer"}}, "required": ["what", "day"]}},
               "required": ["kind", "text"]})
        async def remember_tool(args):
            return said(await desk("remember", **{k: args.get(k) for k in ("kind", "text", "words", "instead_of", "regular")}),
                        "You keep it in mind now, and the user sees that on Telegram.")

        @tool("forget", "Forget lines of your memory, because the user says so.",
              {"type": "object", "properties": {"numbers": {"type": "array", "items": {"type": "integer"}, "minItems": 1}}, "required": ["numbers"]})
        async def forget_tool(args):
            return said(await desk("forget", numbers=args["numbers"]), "It's forgotten.")
        return [remember_tool, forget_tool]

    async def learn(self, desk: Desk, job: dict, happened: str, question: str) -> None:
        """A second look at a job, only for the memory: with what the desk knows, and nothing that others wrote. Nothing depends on it."""
        prompt = (f"{self._memory(job)}\n\nThe job was: {job['text']}\n{happened}\n\n{question} If so, use `remember`, once. If it's in your memory "
                  "already, or if you would have to guess, do nothing. Answer only with: ok")
        try:
            async with asyncio.timeout(60):
                await self.claude(job, prompt, self._memory_tools(desk)[:1], lambda: False)
        except ConnectionError:
            raise
        except Exception as e:
            log.warning("nothing learned from job %s: %s", job["id"], e or type(e).__name__)

    @staticmethod
    def _history(job: dict) -> list[str]:
        """What it asked for in this job already, and how that went."""
        words = {"done": "the user said yes, and it was done", "failed": "the user said yes, but it didn't work", "refused": "the user said no",
                 "waiting": "the user hasn't decided yet", "doing": "the user said yes, and it's under way", "unknown": "nobody can tell whether it was done"}
        said = []
        for a in job["history"]:
            steps = "\n".join(a.get("steps") or [a["result"] or ""])
            said.append(f"You asked for a yes to this: {a.get('title') or a['action']}\n{json.dumps(a['params'], ensure_ascii=False)}\n"
                        f"Now: {words.get(a['state'], a['state'])}." + (f"\n{steps}" if steps else ""))
        return said

    def _so_far(self, job: dict) -> list[str]:
        """What happened in this job already, and what there is to do now."""
        said, (*_, last) = self._history(job), job["history"] or [{}]
        if job["question"]:
            said.append(f"Before deciding, the user writes: {job['question']['text']}\n\nIf they want it different, ask again with a new plan "
                        "instead of an answer: the old question goes away then. If they want to know something, answer that in a few plain "
                        "sentences, and the question stays.")
        elif step := job.get("decide"):
            said.append(f"You're in the middle of this plan. The next step is: {step['step']}. It's for this case: {step['only_if']}.\nLook "
                        "now whether that's so, and then use `decide`. If you can't tell, it isn't needed.")
        elif last.get("state") == "failed":
            said.append("Something didn't work, and nothing after it was begun. Look why, if that isn't clear. If another step can help, ask for it. "
                        "If not, tell the user in two to four sentences what was done, what wasn't, how it is now, and what they could do.")
        elif last:
            said.append("It was done. Look now whether that reached what the user wanted. If it did, tell them so in one or two sentences, with "
                        "what was done. If not, ask for another step that can help, or tell them what you know and what they could do.")
        return said


async def main(agent_id: str) -> None:
    agent, wait = Agent(agent_id), 3
    while True:
        desk = None
        try:
            desk = await Desk.open(SOCKET)
            log.info("%s is connected to the desk", agent.name)
            wait = 3
            while True:
                await agent.work(desk)
        except (OSError, ValueError) as e:
            if wait == 3:   # an agent that the desk doesn't know stays quiet
                log.warning("no connection to the desk (%s), I keep trying", type(e).__name__)
        finally:
            if desk:
                desk.close()
        await asyncio.sleep(wait)
        wait = min(wait * 2, 60)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
