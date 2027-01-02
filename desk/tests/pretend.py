"""A pretend server, so that the desk can be tested without touching anything real. It's one JSON file."""

import asyncio
import json
import os
from pathlib import Path

from actions import Action, ActionFailed, Card, Refused
from core import Agent

AGENT = Agent("pretend", "The pretend agent", "works on a pretend server with two apps, photos and notes",
              ("restart_app", "publish_app", "reboot"), ("status",), ("status",), minutes=2)   # its program is pretend_agent.py

START = {"apps": {"photos": {"version": "1.0.0", "running": True, "restarts": 0},
                  "notes": {"version": "2.3.0", "running": False, "restarts": 0}},
         "reboots": 0, "broken_versions": ["9.9.9"], "done": []}


class Server:
    def __init__(self, file: Path, seconds: float = 0.0):
        self.file, self.seconds = file, seconds

    def read(self) -> dict:
        return json.loads(self.file.read_text()) if self.file.exists() else json.loads(json.dumps(START))

    def write(self, state: dict) -> None:
        tmp = self.file.with_suffix(".tmp")
        with open(tmp, "w") as f:
            f.write(json.dumps(state))
            f.flush()
            os.fsync(f.fileno())
        tmp.replace(self.file)

    def app(self, name: str) -> dict:
        apps = self.read()["apps"]
        if name not in apps:
            raise Refused(f"There is no app called {name}. There are: {', '.join(apps)}.")
        return apps[name]

    async def status(self, _params: dict) -> dict:
        return self.read()["apps"]


class _Pretend(Action):
    def __init__(self, server: Server):
        self.server = server

    async def check(self, params, before, key):
        return key in self.server.read()["done"]

    async def _change(self, key: str, change) -> None:
        await asyncio.sleep(self.server.seconds)
        state = self.server.read()
        change(state)
        state["done"].append(key)
        self.server.write(state)


class RestartApp(_Pretend):
    name = "restart_app"

    def clean(self, params):
        self.server.app(app := str(params.get("app", "")).strip().lower())
        return {"app": app}

    def leaves(self, params):
        return {"running": True}

    async def before(self, params, will_be=None):
        app = self.server.app(params["app"])
        return {"running": app["running"], "version": app["version"], **(will_be or {})}

    def card(self, params, before):
        effect = "it is away for about 15 seconds" if before["running"] else "it is stopped now and starts again"
        return Card(f"restart {params['app']}", effect, "I tell you at once")

    async def do(self, params, key):
        def change(state):
            app = state["apps"][params["app"]]
            app.update(running=True, restarts=app["restarts"] + 1)
        await self._change(key, change)
        return f"{params['app']} was restarted and is running."


class PublishApp(_Pretend):
    name = "publish_app"
    minutes = 24 * 60

    def clean(self, params):
        self.server.app(app := str(params.get("app", "")).strip().lower())
        version = str(params.get("version", "")).strip()
        if not version or version.lower() == "latest" or len(version) > 40:
            raise Refused("Say the exact version, not 'latest', so there is a way back.")
        return {"app": app, "version": version}

    def leaves(self, params):
        return {"version": params["version"], "running": True}

    async def before(self, params, will_be=None):
        return {"version": {"version": self.server.app(params["app"])["version"], **(will_be or {})}["version"]}

    def card(self, params, before):
        return Card(f"publish {params['app']} {params['version']}", f"it replaces version {before['version']}",
                    f"I put {before['version']} back by myself")

    async def check(self, params, before, key):
        return self.server.app(params["app"])["version"] == params["version"] and await super().check(params, before, key)

    async def do(self, params, key):
        old = self.server.app(params["app"])["version"]
        if params["version"] in self.server.read()["broken_versions"]:
            await self._change(key, lambda state: None)
            raise ActionFailed(f"Version {params['version']} didn't start, so I put {old} back. {params['app']} works.")
        await self._change(key, lambda state: state["apps"][params["app"]].update(version=params["version"], running=True))
        return f"{params['app']} {params['version']} is running."


class Reboot(_Pretend):
    name = "reboot"
    risky = True

    def clean(self, params):
        return {}

    async def before(self, params):
        return {}

    def card(self, params, before):
        return Card("reboot the whole server", "every app is away for some minutes", "you have to look at the server yourself")

    async def do(self, params, key):
        await self._change(key, lambda state: state.update(reboots=state["reboots"] + 1))
        return "The server was rebooted, and every app is running."


def actions(server: Server) -> list[Action]:
    return [RestartApp(server), PublishApp(server), Reboot(server)]
