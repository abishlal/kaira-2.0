"""A pretend agent without any AI, for the desk's tests. It understands: status, restart <app>, publish <app> <version>, and
reboot. If the job begins with "plan", it asks for all of it at once, and the last step is only for if the user is patient. It only works on the pretend server (see pretend.py)."""

import asyncio
import json
import os
import re
import sys

SOCKET = os.environ.get("DESK_SOCKET", "/run/desk/desk.sock")


class Desk:
    """The connection to the desk. One request at a time, as one line of JSON each way."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self._reader, self._writer = reader, writer

    async def __call__(self, do: str, **details) -> dict:
        self._writer.write(json.dumps({"do": do, **details}).encode() + b"\n")
        await self._writer.drain()
        if not (line := await self._reader.readline()):
            raise ConnectionError("the desk closed the connection")
        return json.loads(line)


def steps(text: str, apps: dict) -> list[tuple[str, dict]]:
    """What the job asks for, in its order."""
    found, words = [], text.lower()
    starts = [m.start() for m in re.finditer(r"\b(restart|publish|reboot)", words)]
    for start, end in zip(starts, [*starts[1:], len(words)]):
        part = words[start:end]
        app = next((w for w in re.findall(r"\w+", part) if w in apps), None)
        version = re.search(r"\d+(\.\d+)+", part)
        if part.startswith("reboot"):
            found.append(("reboot", {}))
        elif app and part.startswith("restart"):
            found.append(("restart_app", {"app": app}))
        elif app and version:
            found.append(("publish_app", {"app": app, "version": version.group()}))
    return found


def status(apps: dict) -> str:
    return " ".join(f"{name} {'is running' if a['running'] else 'is stopped'}, version {a['version']}, restarted "
                    f"{a['restarts']} times." for name, a in apps.items())


async def work(desk: Desk) -> None:
    """One turn: until the job is finished, or until the user has to answer."""
    job = (await desk("next"))["job"]
    apps = (await desk("look", what="status")).get("result", {})
    if job["question"]:
        await desk("answer", text=f"I only know this: {status(apps)}")
        return
    if job["decide"]:
        await desk("decide", go=True, why="They are.")
        return
    if job["text"].startswith("plan"):
        if job["history"]:
            await desk("finish", answer=job["history"][-1]["result"] or "Nothing happened.")
            return
        plan = [{"action": action, "details": params} for action, params in steps(job["text"], apps)]
        plan[-1]["only_if"] = "the user is patient"
        await desk("ask", action="plan", params={"steps": plan}, why="You asked me to.")
        return
    said = []
    for action, params in steps(job["text"], apps):
        answer = await desk("ask", action=action, params=params, why="You asked me to.", urgent=False)
        if answer.get("state") == "waiting":
            return  # the desk hands the job back when there's an answer
        said.append({"refused": f"You said no to this: {action} {' '.join(params.values())}".strip() + "."}.get(
            answer.get("state"), answer.get("result") or answer.get("error") or "Nothing happened."))
    await desk("finish", answer=" ".join(said) or status(apps))


async def main() -> None:
    while True:
        try:
            desk = Desk(*await asyncio.open_unix_connection(SOCKET, limit=2 ** 22))
            print("connected to the desk", flush=True)
            while True:
                await work(desk)
        except (OSError, ValueError) as e:
            print(f"no connection to the desk ({type(e).__name__}), trying again", file=sys.stderr, flush=True)
            await asyncio.sleep(0.5)


if __name__ == "__main__":
    asyncio.run(main())
