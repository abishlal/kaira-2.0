"""Kaira's connection to the desk: the service that hands jobs to Friday and asks the user on Telegram (see desk/).

The desk remembers every job, so nothing about jobs is saved here. Kaira can hand over jobs, look at them and stop them.
She can't say yes for the user: the desk knows no such request.
"""

import asyncio
import json
import logging
import re
import time
import uuid

log = logging.getLogger("kaira.desk")

ENDED = ("finished", "failed", "stopped", "unanswered")
LISTEN_S = 25     # how long one question for new messages from Telegram stays open
NO_QUESTION = "no question waits for the user on Telegram"   # or she goes by what she said earlier
NOTHING_OPEN = f"none of Friday's jobs is under way, and {NO_QUESTION}"
LATELY_S = 30 * 60   # so long Kaira is reminded of what the user didn't want any more
FRIDAY = "friday"
NEWEST_S = 1      # an answer waits no longer than this for the desk
LINK = re.compile(r"(?:https?://|magnet:\?)[^\s<>\"“”]+", re.I)   # the same as in desk/movies.py
UNREACHABLE = "Friday isn't here right now: the desk isn't running or can't be reached."


WHOLE = ("The user gets Friday's whole text right below your words, by itself. So write only one short sentence that leads to it, and "
         "repeat nothing of it.")


class DeskError(Exception):
    """The text can be told to the user."""


class DeskUnreachable(DeskError):
    pass


def report_prompt(jobs: list[dict]) -> str:
    """What Kaira hears when jobs have ended. She goes on with the user's request by herself. That can't become an endless
    chain: the desk only lets her add two."""
    text = ("(Automatic message; the user did not say anything. A job you handed to Friday earlier has ended: "
            f"number {', '.join(str(j['id']) for j in jobs)}. Call friday_jobs with that number. ")
    if all(j.get("may_go_on") for j in jobs):
        text += ("Then look at what the user asked for in this conversation. If this was only one step of it, take the next step "
                 "now, without asking whether you should: what needs a yes goes to their Telegram anyway. If it ended without "
                 "what they wanted, and you can see how to put it right yourself, such as a name that was misheard, hand it over "
                 "once more, corrected. Do only what they asked for: something new that seems useful is only an offer in your "
                 "answer. Don't repeat a step that is done or still waiting, and leave it if they have dropped it or moved on to "
                 "something else. Then tell the user in one or two sentences how it went and, if you took a next step, what that is.)")
    else:
        text += "Then tell the user in one or two sentences what the job was and how it went.)"
    return text + (" (They don't get Friday's own words, so leave out no warning, and nothing that they have to do or decide themselves.)")


class Desk:
    def __init__(self, socket_path: str):
        self._path = socket_path
        self.overview: dict | None = None  # as last seen; None = the desk can't be reached
        self._waiting: set[int] = set()    # jobs whose answer is about to be given in a running turn

    async def _ask(self, limit: float = 10, **request) -> dict:
        try:
            async with asyncio.timeout(limit):
                reader, writer = await asyncio.open_unix_connection(self._path, limit=2 ** 20)
                try:
                    writer.write(json.dumps(request).encode() + b"\n")
                    await writer.drain()
                    answer = json.loads(await reader.readline() or b"null")
                finally:
                    writer.close()
        except (OSError, ValueError, TimeoutError) as e:
            raise DeskUnreachable(UNREACHABLE) from e
        if not isinstance(answer, dict):
            raise DeskUnreachable(UNREACHABLE)
        if "error" in answer:
            raise DeskError(str(answer["error"]))
        return answer

    async def refresh(self) -> None:
        """Get the latest news about Friday."""
        before = self.overview
        try:
            self.overview = await self._ask(do="overview")
        except DeskError as e:
            if before is not None:
                log.warning("%s", e)
            self.overview = None

    async def newest(self) -> None:
        """The same right before an answer, because a button on Telegram may have been pressed a second ago. It may not take long."""
        try:
            async with asyncio.timeout(NEWEST_S):
                await self.refresh()
        except TimeoutError:
            log.warning("the desk was too slow before an answer")

    @property
    def _friday(self) -> dict:
        return next((a for a in (self.overview or {}).get("agents", []) if a["id"] == FRIDAY), {})

    @property
    def now(self) -> list[str]:
        """How things stand with Friday, for Claude. So she knows of a job also after she was interrupted."""
        if not self._friday.get("here"):
            return ["Friday isn't here right now"]
        jobs, dropped, too_late, asked = [], [], [], False
        for j in self.overview["jobs"]:
            if j["state"] == "stopped" and j.get("begun"):
                if time.time() - j["changed"] < LATELY_S:
                    too_late.append(f"number {j['id']}: {j['text'][:160]}")
            elif j.get("refused") or j["state"] == "stopped":   # they did that on Telegram, so nobody told her
                if j["state"] not in ENDED or time.time() - j["changed"] < LATELY_S:
                    dropped.append(f"number {j['id']}, {'they said no' if j.get('refused') else 'stopped'}: {j['text'][:160]}")
            elif j["state"] not in ENDED:
                doing = ("being worked on" if j["state"] != "waiting" else "waits for the user on Telegram" if j["question"]
                         else "they said yes and it's being done")
                jobs.append(f"number {j['id']}, {doing}: {j['text'][:160]}")
                asked |= j["state"] == "waiting" and bool(j["question"])
        return [*([] if self._friday.get("acts") else ["Friday can only look so far, and not change anything"]),
                f"Friday's jobs under way: {' / '.join(jobs[:4])}" if jobs else NOTHING_OPEN,
                *([NO_QUESTION] if jobs and not asked else []),   # between a yes and the end, Friday has the job again
                *([f"Not done, because the user didn't want it any more: {' / '.join(dropped[:2])}"] if dropped else []),
                *([f"Stopped by the user, but only after the change had begun, so that isn't undone: {' / '.join(too_late[:2])}"]
                  if too_late else [])]

    def widget(self) -> dict:
        """What a client shows about Friday."""
        o = self.overview or {}
        return {"here": bool(self._friday.get("here")), "acts": bool(self._friday.get("acts")), "telegram": o.get("telegram", ""),
                "stopped": bool(o.get("hold")), "troubles": o.get("troubles", []),
                "jobs": [{k: j[k] for k in ("id", "text", "state", "answer", "question")} for j in o.get("jobs", [])]}

    @property
    def unreported(self) -> list[int]:
        """Jobs that ended without the user having heard of it."""
        return [j["id"] for j in (self.overview or {}).get("jobs", [])
                if j["state"] in ENDED and not j["told"] and j["id"] not in self._waiting]

    async def begin_to_tell(self, ids: list[int]) -> None:
        """Kaira is about to say how these jobs went, so the desk doesn't do it now. It still does if she never gets to the end."""
        for job_id in ids:
            await self._ask(do="told", id=job_id, begun=True)

    async def told(self, ids: list[int]) -> bool:
        """The user has heard how these jobs went. False if that couldn't be saved."""
        try:
            for job_id in ids:
                await self._ask(do="told", id=job_id)
        except DeskError:
            return False
        for job in (self.overview or {}).get("jobs", []):
            if job["id"] in ids:
                job["told"] = True
        return True

    async def without_links(self, text: str) -> str:
        """The desk keeps the links that the user typed, whole, and a number stands for each. So no key inside one gets any further."""
        try:
            return str((await self._ask(do="links", text=text))["text"])
        except (DeskError, KeyError):
            log.warning("the desk couldn't take a link")
            return LINK.sub("[a link that I couldn't keep, because the desk isn't there]", text)

    async def letters(self) -> list[dict]:
        """What the user wrote on Telegram and Kaira hasn't taken yet. It waits a while for something to come."""
        return (await self._ask(limit=LISTEN_S + 10, do="letters", seconds=LISTEN_S))["letters"]

    async def take(self, ids: list[int]) -> list[int]:
        """Those of them that are hers now. She can take each one only once."""
        return (await self._ask(do="take", ids=ids))["mine"]

    async def say(self, key: str, text: str, letters: list[int] = (), jobs: list[int] = (), followed: bool = False) -> None:
        """Kaira's own words on Telegram: an answer to these letters, or the end of these jobs. With `followed` they are only
        sent if she kept the user posted there about one of the jobs. The same key is only sent once."""
        for attempt in range(3):
            try:
                await self._ask(do="say", key=key, text=text, letters=list(letters), jobs=list(jobs), followed=followed)
                return
            except DeskUnreachable:
                if attempt == 2:
                    raise
                await asyncio.sleep(1)

    async def hand_over(self, text: str, seconds: float, follow: dict | None = None, after: int | None = None) -> dict:
        """Hand over a job and wait a little for its end, or for a question to the user. The job carries on anyway.
        `follow`: the user's name, whether they asked on Telegram, because Kaira keeps them posted there, and what they said, word for
        word. `after`: the job
        that just ended, if she goes on by herself."""
        key = uuid.uuid4().hex  # if the connection breaks, asking again can't make a second job
        for attempt in range(3):
            try:
                job = (await self._ask(do="add_job", key=key, text=text, agent=FRIDAY, follow=follow, after=after))["job"]
                break
            except DeskUnreachable:
                if attempt == 2:
                    raise
                await asyncio.sleep(1)
        self._waiting.add(job["id"])
        await self.refresh()   # if the user talks on now, the next turn already knows about this job
        try:
            return (await self._ask(limit=seconds + 5, do="wait", id=job["id"], seconds=seconds))["job"]
        except DeskUnreachable:
            return job  # the desk is restarting; it still has the job
        finally:
            self._waiting.discard(job["id"])

    async def job(self, job_id: int) -> dict:
        """One job with its whole answer; the overview has only the beginning."""
        return (await self._ask(do="wait", id=job_id, seconds=0))["job"]

    async def stop_job(self, job_id: int) -> dict:
        return (await self._ask(do="stop_job", id=job_id))["job"]

    def describe(self, job: dict, written: bool = False, whole: bool = False) -> dict:
        """One job, as Claude should tell it. `written`: the user reads it on Telegram, instead of hearing it. `whole`: they get
        Friday's whole text there."""
        said = {"number": job["id"], "job": job["text"]}
        if job.get("so_far"):
            said["so_far"] = job["so_far"]
        if job["state"] in ENDED:
            return {**said, "status": job["state"], "answer": job["answer"], **({"next": WHOLE} if whole else {})}
        posted = "You keep them posted on Telegram by yourself, in a message of yours that shows how it's going"
        if job["question"]:
            telegram = (self.overview or {}).get("telegram")
            if telegram != "connected":
                return {**said, "status": "waiting for the user", "wants_to": job["question"],
                        "next": f"Tell the user that this needs their yes on Telegram, but Telegram has a problem: "
                                f"{telegram or 'its state is unknown'}. Nothing has been changed."}
            where = "right here in the chat, with its buttons" if written else "on their Telegram"
            return {**said, "status": "waiting for the user", "wants_to": job["question"],
                    "next": f"Tell the user in one sentence what Friday wants to do, in the words of wants_to, and that the "
                            f"question is {where}. {posted}. "
                            "Nothing has been changed yet. Only the button there counts; a yes in words does not."}
        if written:
            return {**said, "status": "still working",
                    "next": "A message of yours in this chat already shows how it's going. So only say in a few friendly words that "
                            "you're on it. Don't repeat who does it or what happens next, and don't guess the result."}
        return {**said, "status": "still working",
                "next": "Tell the user that Friday is on it, and don't guess the result. If Friday wants to change something, "
                        f"the question comes on Telegram. {posted}."}
