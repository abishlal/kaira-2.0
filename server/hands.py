#!/usr/bin/env python3
"""The desk's hands on the user's server: they restart, stop, start or update one app, put its last version back, or remove what
updates left behind. They can do nothing else.

This runs on the server itself, for one request at a time: one line of JSON comes in, one goes back. Nothing of it runs in
between. It may restart, stop and start every app, except those that are off limits (see OFF_LIMITS). For more than that, an app has to
stand in a list that only an administrator can change (see `pretend/apps.json`). "changes_only" in that list lets only the apps it names be
changed, and none at all if it's empty. It never asks the user: the desk does that, and sends a
request only after their Yes.

A change goes on if the desk goes away, and every step is saved first. After a power cut, the next question about it (`result`)
brings the app back to a good state before it's answered. Before a new version starts, the app's database is copied, and if the
old one has to come back, what the new version left is kept, too. Only `tidy` deletes something: these copies, and old versions that
nothing uses any more.

It needs Docker, Portainer (which holds the setup of each app) and Python 3.10, and no other packages.
"""

import fcntl
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

SETTINGS = Path(os.environ.get("HANDS_LIST", "/etc/kaira/apps.json"))
KEY = Path(os.environ.get("CREDENTIALS_DIRECTORY", "/etc/kaira")) / "portainer"   # systemd passes it to this program only
CHANGES = ("restart", "stop", "start", "update", "go_back", "tidy")
CHECKS = ("check_update", "check_go_back", "check_tidy")   # everything that can be known before, for the question to the user
HELPER = "kaira-hands-helper"
# Words in the name, the image or the project of an app that nobody here may touch: the way in from outside, the logins, what this
# program itself needs, the two who ask for changes, and the backup. "never" in the list of apps adds more.
OFF_LIMITS = ("authentik", "cloudflare", "portainer", "kaira", "friday", "backup", "restic")
DATABASES = ("postgres", "pgvector", "timescale", "mysql", "mariadb", "percona", "mongo", "redis", "valkey", "keydb", "dragonfly", "memcached",
             "influxdb", "clickhouse", "couchdb", "cassandra", "elasticsearch", "opensearch", "neo4j", "mssql", "qdrant", "etcd")
STOP_S = 60             # a database gets this long to close its files
COPY_S = 15 * 60
PULL_S = 9 * 60
STEADY_S = {"start": 8, "update": 30}      # an app has to be fine for this long without a break
READY_S = {"start": 180, "update": 240}    # ...and it has this long to get there
UNITS = {"B": 1, "KB": 10 ** 3, "MB": 10 ** 6, "GB": 10 ** 9, "TB": 10 ** 12}
WAIT_S = 40             # how long `result` waits for a change that is under way
SPACE = 3 * 2 ** 30     # this much has to stay free on the disk


class Refused(Exception):
    """Nothing was changed. The text says why."""


class Undone(Exception):
    """It was interrupted before it began to count, and everything is as it was."""


class Failed(Exception):
    """It was tried and didn't work. The text says how things stand now."""


# ---------- Docker ----------
def docker(*words: str, limit: float = 120, ok: bool = True, **more) -> str:
    try:
        r = subprocess.run(["docker", *words], capture_output=True, text=True, errors="replace", timeout=limit, **more)
    except subprocess.TimeoutExpired:
        raise Failed(f"Docker took too long ({words[0]}).") from None
    if ok and r.returncode:
        raise Failed(f"Docker said no ({words[0]}): {_short(r.stderr)}")
    return r.stdout if r.returncode == 0 else ""


def _short(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip() and not line.startswith("Run 'docker")]
    return (lines[-1] if lines else "no reason given")[:200]


def look(*names: str) -> dict[str, dict]:
    """The containers that exist, as Docker describes them."""
    text = docker("inspect", "--type", "container", *names, ok=False) if names else ""
    if not text:   # one that is missing spoils the whole answer
        text = "[" + ",".join(filter(None, (docker("inspect", "--type", "container", "-f", "{{json .}}", n, ok=False).strip()
                                           for n in names))) + "]"
    return {c["Name"].lstrip("/"): c for c in json.loads(text)}


def state(container: dict | None) -> str:
    if not container:
        return "missing"
    s = container["State"]
    health = (s.get("Health") or {}).get("Status", "none")
    return s["Status"] + (f" ({health})" if s["Status"] == "running" and health not in ("none", "") else "")


def running(container: dict | None) -> bool:
    return bool(container) and container["State"]["Status"] == "running"


# ---------- the list of apps ----------
class App:
    def __init__(self, key: str, given: dict, helper: str):
        self.key, self.name, self.helper = key, given.get("name", key), helper
        self.own: list[str] = given["containers"]          # in the order in which they start
        self.behind: list[str] = given.get("behind", [])   # databases and the like. They keep running when the app is stopped
        self.newer: list[str] = given.get("update", [])    # those that get a new version, all of them the same one
        port = given.get("port", [])                       # it answers here when it's ready. One, or a list of them
        self.ports: list[int] = port if isinstance(port, list) else [port]
        self.ready_s: float = given.get("ready_s", 0)      # for one that needs longer than usual to get ready
        self.data: dict[str, list[str]] = given.get("data", {})   # a container, and where its database is inside of it
        self.may: list[str] = [c for c in given.get("may", CHANGES[:4]) if c in CHANGES[:4] and (c != "update" or self.newer)]
        if "update" in self.may:
            self.may += CHANGES[4:]
        self.words = {k: given[k] for k in ("careful", "when_off", "on_update", "on_back", "news") if given.get(k)}   # for the question

    def seen(self) -> dict[str, dict]:
        return look(*self.own, *self.behind)

    def image(self, seen: dict) -> tuple[str, str]:
        """The place where its versions come from, and the one that runs."""
        first = seen.get((self.newer or self.own)[0])
        return split(first["Config"]["Image"]) if first else ("", "")

    # ---------- is it all right? ----------
    def trouble(self) -> str:
        """What's wrong with it right now. Empty if nothing is."""
        seen = self.seen()
        for name in [*self.behind, *self.own]:
            c = seen.get(name)
            if not running(c):
                return f"{name} isn't running"
            if (c["State"].get("Health") or {}).get("Status", "none") in ("starting", "unhealthy"):
                return f"the health check of {name} doesn't pass"
        for port in self.ports:
            try:
                web = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                web.request("GET", "/")
                if (code := web.getresponse().status) >= 500:
                    return f"it answers with an error ({code})"
            except (OSError, http.client.HTTPException):
                return "it doesn't answer"
            finally:
                web.close()
        return ""

    def wait(self, what: str) -> str:
        """Until it has been fine for some time, or until that took too long. Then it says what's wrong."""
        end, fine, counted, wrong = time.monotonic() + max(READY_S[what], self.ready_s), None, {}, ""
        while True:
            if wrong := self.trouble():
                fine = None
            now = time.monotonic()
            if not wrong and (fine := fine or now) and now - fine >= STEADY_S[what]:
                return ""
            for name, c in look(*self.own).items():
                if c["RestartCount"] - counted.setdefault(name, c["RestartCount"]) >= 3:
                    return f"{name} keeps restarting"
            if now >= end and (wrong or now >= end + 2 * STEADY_S[what]):
                return wrong or "it doesn't stay up"
            time.sleep(1)

    # ---------- on and off ----------
    def off(self, names: list[str]) -> None:
        for name in reversed(names):   # an app has the ten seconds that are usual to close by itself, a database more
            docker("stop", *(["-t", str(STOP_S)] if name in self.data else []), name, limit=STOP_S + 60)

    def on(self) -> None:
        seen = self.seen()
        for name in [*self.behind, *self.own]:
            if not running(seen.get(name)):
                docker("start", name)

    # ---------- its database ----------
    def _with_files(self, container: str, script: str, places: list[str], limit: float, write: bool = False, **io) -> bytes:
        """A small helper that sees the files of a container, and has no network. One that was left over is ended first."""
        docker("rm", "-f", HELPER, ok=False)
        if look(HELPER):   # it can't be ended as long as it waits for a disk
            raise Failed("An earlier try still hangs, so a disk of the server doesn't answer.")
        with subprocess.Popen(["docker", "run", "--rm", "-i", "--name", HELPER, "--network", "none", "--user", "0", "--memory", "128m",
                               "--volumes-from", container + ("" if write else ":ro"), "--entrypoint", "sh", self.helper, "-c", script,
                               "sh", *places], stderr=subprocess.PIPE, **{"stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, **io}) as p:
            try:
                out, said = p.communicate(timeout=limit)
            except subprocess.TimeoutExpired:
                docker("rm", "-f", HELPER, ok=False)
                p.kill()
                raise Failed("That took too long.") from None
        if p.returncode:
            raise Failed(_short(said.decode(errors="replace")))
        return out

    def size(self) -> int:
        """How much there is to copy, in bytes."""
        total = 0
        for container, places in self.data.items():
            out = self._with_files(container, 'for p; do [ ! -e "$p" ] || du -sk "$p"; done', places, 300)
            total += sum(int(line.split()[0]) * 1024 for line in out.decode().splitlines())
        if self.data and not total:
            raise Failed("I can't find its database.")
        return total

    def copies(self, folder: Path) -> list[Path]:
        """What was saved of its database, and what is left of one that was cut off."""
        return [f for f in folder.glob(f"{self.key}-*") if re.fullmatch(re.escape(self.key) + r"-\d+-(before|after)\.(tar|part)", f.name)]

    def copy(self, folder: Path, label: str) -> None:
        """Saves the database's files as they are. The containers that use them have to be off."""
        script = 'cd /; for p; do shift; [ ! -e "$p" ] || set -- "$@" ".$p"; done; [ $# -gt 0 ] && exec tar c --numeric-owner "$@"'
        for n, (container, places) in enumerate(self.data.items()):
            part = folder / f"{self.key}-{n}-{label}.part"
            try:
                with open(part, "wb") as f:
                    self._with_files(container, script, places, COPY_S, stdout=f)
                    os.fsync(f.fileno())
            except Failed as e:
                raise Failed(f"Its database couldn't be copied: {e}") from None
            part.replace(part.with_suffix(".tar"))
        _sync(folder)

    def bring_back(self, folder: Path, label: str) -> None:
        """The database's files exactly as they were copied, also if this was interrupted before."""
        # Only its own disk has to finish writing. A plain `sync` waits for all of them, also for one that hangs.
        script = ('for p; do if [ -d "$p" ]; then find "$p" -mindepth 1 -delete; else rm -f "$p"; fi; done; '
                  'cd / && tar xp --numeric-owner && for p; do [ ! -e "$p" ] || sync -f "$p" || exit 1; done')
        for n, (container, places) in enumerate(self.data.items()):
            try:
                with open(folder / f"{self.key}-{n}-{label}.tar", "rb") as f:
                    self._with_files(container, script, places, COPY_S, write=True, stdin=f)
            except (Failed, OSError) as e:
                raise Failed(f"The copy of its database couldn't be put back: {e}") from None


def split(image: str) -> tuple[str, str]:
    """`ghcr.io/x/app:1.2` is the place `ghcr.io/x/app` and the version `1.2`. Also with ${...} in either of them."""
    depth = 0
    for i in range(len(image) - 1, -1, -1):
        depth += {"}": 1, "{": -1}.get(image[i], 0)
        if depth == 0 and image[i] == "/":
            break
        if depth == 0 and image[i] == ":":
            return image[:i], image[i + 1:]
    return image, "latest"


# ---------- Portainer, which holds each app's setup ----------
VARIABLE = re.compile(r"\$\$|\$\{(\w+)(?:(:?[-?])([^}]*))?\}|\$(\w+)")
IMAGE = re.compile(r"""^(\s*(?:-\s+)?image:\s*)(["']?)([^"'\s#]+)\2(\s*(?:\#.*)?)$""")


def filled(text: str, values: dict[str, str]) -> str:
    """The text with its ${...} filled in, as Docker Compose does it."""
    def one(m: re.Match) -> str:
        if m[0] == "$$":
            return "$"
        value = values.get(m[1] or m[4])
        if m[2] in (":-", "-") and (value is None or (m[2] == ":-" and value == "")):
            return m[3]
        return value or ""
    return VARIABLE.sub(one, text)


def with_version(text: str, values: dict[str, str], images: set[str], version: str) -> tuple[str, dict[str, str]]:
    """An app's setup with another version for `images`, and nothing else changed."""
    lines, new, after, found = text.split("\n"), dict(values), {}, False
    for i, line in enumerate(lines):
        if not (m := IMAGE.match(line)):
            continue
        after[i] = filled(m[3], values)
        if after[i] not in images:
            continue
        found = True
        place, tag = split(m[3])
        if v := re.fullmatch(r"\$\{(\w+)(?::?-[^}]*)?\}|\$(\w+)", tag):   # the version stands among the app's values
            new[v[1] or v[2]] = version
        elif "$" in tag or "@" in m[3]:
            raise Refused("Its version stands in Portainer in a way that I can't change.")
        else:
            lines[i] = f"{m[1]}{m[2]}{place}:{version}{m[2]}{m[4]}"
        after[i] = f"{split(after[i])[0]}:{version}"
    if not found:
        raise Refused("I can't find its version in Portainer.")
    if any(filled(IMAGE.match(lines[i])[3], new) != image for i, image in after.items()):
        raise Refused("Another part of it shares this version in Portainer, so I can't change only this one.")
    return "\n".join(lines), new


class Portainer:
    def __init__(self, address: str):
        self._address = address

    def _call(self, method: str, path: str, sent: dict | None = None, limit: float = 30) -> dict | list:
        try:
            key = KEY.read_text().strip()
        except OSError:
            raise Refused("There's no key for Portainer yet, and without it I can't update an app.") from None
        r = urllib.request.Request(self._address + path, method=method, data=sent and json.dumps(sent).encode(),
                                   headers={"X-API-Key": key, "Content-Type": "application/json"})
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(r, timeout=limit) as answer:
                return json.loads(answer.read() or b"{}")
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise Refused("Portainer doesn't accept my key any more.") from None
            try:   # never the whole answer, because it can hold parts of the setup
                said = json.loads(e.read()).get("message", "")
            except (ValueError, AttributeError):
                said = ""
            raise Failed(f"Portainer said no ({e.code}): {_short(str(said))}") from None
        except (OSError, ValueError):
            raise Failed("Portainer doesn't answer.") from None

    def stack(self, project: str) -> dict:
        for s in self._call("GET", "/api/stacks"):
            if s["Name"].lower() == project.lower():
                return s
        raise Refused("Portainer doesn't know this app, so I can't update it.")

    def setup(self, project: str) -> tuple[dict, str, dict[str, str]]:
        s = self.stack(project)
        text = self._call("GET", f"/api/stacks/{s['Id']}/file")["StackFileContent"]
        return s, text, {v["name"]: v["value"] for v in s.get("Env") or []}

    def set_version(self, project: str, images: set[str], version: str) -> None:
        """Sends the app's own setup back with only the version changed. Portainer replaces everything with what it gets."""
        s, text, values = self.setup(project)
        text, values = with_version(text, values, images, version)
        self._call("PUT", f"/api/stacks/{s['Id']}?endpointId={s['EndpointId']}", limit=6 * 60, sent={
            "stackFileContent": text, "env": [{"name": k, "value": v} for k, v in values.items()], "prune": False,
            "pullImage": False})


# ---------- the changes ----------
def _unused() -> dict[str, int]:
    """The images on this server that have a name and that no container was made from, and about how many bytes each is."""
    found, used = {}, set(docker("ps", "-a", "--format", "{{.Image}}").split())
    for line in docker("image", "ls", "--format", "{{.Repository}}:{{.Tag}} {{.Size}}").splitlines():
        name, _, size = line.rpartition(" ")
        if name not in used and (m := re.fullmatch(r"([\d.]+)([kKMGT]?B)", size)):
            found[name] = int(float(m[1]) * UNITS[m[2].upper()])
    return found


def _has_key() -> bool:
    try:
        return KEY.stat().st_size > 0
    except OSError:
        return False


def _sync(folder: Path) -> None:
    f = os.open(folder, os.O_RDONLY)
    os.fsync(f)
    os.close(f)


class Hands:
    def __init__(self):
        try:
            self.settings = json.loads(SETTINGS.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise Refused("The list of apps on the server is missing or broken.") from None
        self.apps = {k: App(k, v, self.settings["helper"]) for k, v in self.settings["apps"].items()}
        self.apps.update(self._others())
        if "changes_only" in self.settings:   # also for apps that aren't on the list. If it's empty or broken, nothing may be changed
            only = self.settings["changes_only"]
            for key, app in self.apps.items():
                if not isinstance(only, list) or key not in only:
                    app.may = []
        self.folder = Path(self.settings["folder"])
        self.portainer = Portainer(self.settings.get("portainer", "http://127.0.0.1:9000"))

    def _others(self) -> dict[str, App]:
        """The apps that aren't on the list, such as new ones. They can only be restarted, stopped and started. What belongs together is
        known from Docker Compose. An app of which one part is off limits is so as a whole, and so is a database without an app."""
        listed = {n for a in self.apps.values() for n in [*a.own, *a.behind]}
        together: dict[str, list[dict]] = {}
        for c in look(*docker("ps", "-a", "--format", "{{.Names}}").split()).values():
            together.setdefault((c["Config"].get("Labels") or {}).get("com.docker.compose.project") or c["Name"].lstrip("/"), []).append(c)
        never, found = (*OFF_LIMITS, *(w.lower() for w in self.settings.get("never", []))), {}
        for project, parts in together.items():
            parts.sort(key=lambda c: c["Created"])
            names = [c["Name"].lstrip("/") for c in parts]
            said = " ".join([project, *names, *(c["Config"]["Image"] for c in parts)]).lower()
            behind = [n for n, c in zip(names, parts) if any(d in split(c["Config"]["Image"])[0].rpartition("/")[2] for d in DATABASES)]
            if listed & set(names) or any(w in said for w in never) or len(behind) == len(names) or any(
                    c["HostConfig"].get("AutoRemove") for c in parts):
                continue
            key = re.sub(r"[^a-z0-9]+", "-", project.lower()).strip("-") or "app"
            while key in self.apps or key in found:
                key += "-2"
            found[key] = App(key, {"name": project, "containers": [n for n in names if n not in behind], "behind": behind,
                                   "may": ["restart", "stop", "start"]}, self.settings["helper"])
        return found

    # ---------- only looking ----------
    def busy(self) -> str:
        """Why nothing may be changed right now. The nightly backup needs every app as it is."""
        backup = self.settings.get("backup", {})
        if backup.get("program") and subprocess.run(["pgrep", "-f", backup["program"]], capture_output=True).returncode == 0:
            return "The nightly backup is running right now. Ask me again when it's done."
        if backup.get("from") and backup["from"] <= time.strftime("%H:%M") < backup["to"]:
            return f"The nightly backup starts soon, so I change nothing until {backup['to']}."
        return ""

    def show(self) -> dict:
        seen = look(*(n for a in self.apps.values() for n in [*a.own, *a.behind]))
        jobs, images, more = self._jobs(), None, {}
        for a in self.apps.values():
            if "update" not in a.may:
                continue
            images = _unused() if images is None else images
            back, left = self.earlier(a, seen, jobs), self.left_over(a, seen, images)
            more[a.key] = {"may": [m for m in a.may if (m != "go_back" or back) and (m != "tidy" or left["bytes"])],
                           **({"back": {"version": back["from"], "at": back["at"]}} if back else {}), "left_over": left["bytes"]}
        return {"busy": self.busy(), "can_update": _has_key(), **{k: self.settings.get(k, []) for k in ("mine", "sites", "tunnel")}, "apps": {a.key: {
            "name": a.name, "may": a.may, "containers": {n: state(seen.get(n)) for n in a.own},
            "behind": {n: state(seen.get(n)) for n in a.behind}, "image": a.image(seen)[0], "version": a.image(seen)[1],
            "comes_back": any(c["HostConfig"]["RestartPolicy"]["Name"] == "always" for n, c in seen.items() if n in a.own),
            "data": bool(a.data), "slow": a.ready_s > READY_S["start"], **a.words, **more.get(a.key, {})} for a in self.apps.values()}}

    def ready(self) -> dict:
        """For whoever sets this up: could each app be updated? It only looks. How big its database is shows how long it would be away."""
        if not self._alone(5):   # it uses the same helper as a change
            raise Refused("I'm still busy with another change.")
        found = {}
        for a in self.apps.values():
            if "update" not in a.may:
                continue
            try:
                seen = a.seen()
                self._in_portainer(a, seen, a.image(seen)[1], "0.0.1")
                found[a.name] = "ready" + (f", its database has {a.size() / 1e6:.0f} MB" if a.data else "")
            except (Refused, Failed, KeyError) as e:
                found[a.name] = str(e)
        return {"ready": found}

    def _jobs(self) -> list[dict]:
        """All changes so far, the newest first."""
        found = []
        for file in self.folder.glob("*.json"):
            try:
                found.append(json.loads(file.read_text()))
            except (OSError, ValueError):
                pass
        return sorted(found, key=lambda j: j["at"], reverse=True)

    def earlier(self, app: App, seen: dict, jobs: list[dict]) -> dict | None:
        """The update that can be undone. There's only one copy of each database, so it has to be the last update."""
        for j in jobs:
            if j["app"] != app.key or j["do"] not in ("update", "go_back"):
                continue
            if j["do"] == "update" and j["state"] == "done":
                if {split(seen[n]["Config"]["Image"])[1] for n in app.newer if n in seen} != {j["to"]}:
                    return None
                copies = [self.folder / f"{app.key}-{n}-before.tar" for n in range(len(app.data))]
                if not all(f.exists() for f in copies):
                    return None
                return {**j, "at": copies[0].stat().st_mtime if copies else j["at"]}
            if (j["do"] == "go_back" and j["state"] == "done") or (app.data and j["do"] == "update" and j["step"] != "begun"):
                return None   # it was undone already, or a later try put its own copy in that place
        return None

    def left_over(self, app: App, seen: dict, images: dict[str, int]) -> dict:
        """Its old versions and copies, and how many bytes they are."""
        mine = {split(seen[n]["Config"]["Image"])[0] for n in app.newer if n in seen}
        old = sorted(i for i in images if split(i)[0] in mine)
        copies = app.copies(self.folder)
        return {"old": old, "copies": len(copies), "bytes": sum(images[i] for i in old) + sum(f.stat().st_size for f in copies)}

    # ---------- what is saved about each change ----------
    def _file(self, key: str) -> Path:
        if not re.fullmatch(r"[\w-]{1,80}", key):
            raise Refused("This request has no proper number.")
        return self.folder / f"{key}.json"

    def _read(self, key: str) -> dict | None:
        try:
            return json.loads(self._file(key).read_text())
        except (OSError, ValueError):
            return None

    def _save(self, job: dict, **new) -> None:
        job.update(new)
        part = self._file(job["key"]).with_suffix(".part")
        with open(part, "w") as f:
            f.write(json.dumps(job))
            f.flush()
            os.fsync(f.fileno())
        part.replace(self._file(job["key"]))
        _sync(self.folder)

    def _alone(self, wait: float) -> bool:
        """Only one change at a time, whoever asks. It's free again when this program ends, however it ends."""
        self._lock = open(self.folder / "lock", "w")
        end = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return True
            except OSError:
                if time.monotonic() >= end:
                    return False
                time.sleep(0.3)

    # ---------- one change ----------
    def change(self, r: dict) -> dict:
        what, app, key = r["do"], self._app(r), str(r.get("key"))
        if self._read(key):   # asked twice; it's never done twice
            return self.result(key)
        if not self._alone(5):
            raise Refused("I'm still busy with another change.")
        if why := self.busy():
            raise Refused(why)
        job = {"key": key, "do": what, "app": app.key, "state": "busy", "step": "begun", "at": time.time()}
        if f"check_{what}" in CHECKS:
            job |= getattr(self, f"check_{what}")(r)
        self._save(job)
        return self._run(job, getattr(self, f"_{what}"), app)

    def _app(self, r: dict) -> App:
        if not (app := self.apps.get(str(r.get("app")))) or r["do"].removeprefix("check_") not in app.may:
            raise Refused("This app isn't on my list for that.")
        return app

    def _run(self, job: dict, do, app: App) -> dict:
        try:
            self._save(job, state="done", text=do(app, job))
        except Undone:
            self._save(job, state="undone")
        except (Failed, Refused) as e:
            self._save(job, state="failed", text=str(e))
        except Exception as e:   # no answer, so the desk asks for the result, and that cleans up
            raise RuntimeError(f"{job['key']} was cut off: {type(e).__name__}: {e}") from e
        return self._answer(job)

    @staticmethod
    def _answer(job: dict) -> dict:
        return {"state": job["state"], "text": job.get("text", "")}

    def _restart(self, app: App, job: dict) -> str:
        began, was = time.monotonic(), any(running(c) for c in look(*app.own).values())
        try:
            app.off(app.own)
            app.on()
        except Failed as e:
            raise Failed(f"{str(e).rstrip('.')}. {app.name} may be off now. Please have a look at it.") from None
        if wrong := app.wait("start"):
            raise Failed(f"{app.name} was restarted, but {wrong}. Please have a look at it.")
        away = time.monotonic() - began - STEADY_S["start"]
        return f"{app.name} was restarted and runs. It was away for {away:.0f} seconds." if was else f"{app.name} runs again."

    def _start(self, app: App, job: dict) -> str:
        app.on()
        if wrong := app.wait("start"):
            raise Failed(f"{app.name} was started, but {wrong}. Please have a look at it.")
        return f"{app.name} runs."

    def _stop(self, app: App, job: dict) -> str:
        app.off(app.own)
        if left := [n for n, c in look(*app.own).items() if running(c)]:
            raise Failed(f"{' and '.join(left)} didn't stop.")
        return f"{app.name} is off."

    # ---------- a new version ----------
    def check_update(self, r: dict) -> dict:
        """Everything that can be known before anything is touched. The desk asks for it before it asks the user."""
        app, old, new = self._app(r), str(r.get("from")), str(r.get("to"))
        if not all(re.fullmatch(r"[A-Za-z0-9_][\w.-]{0,100}", v) and v != "latest" for v in (old, new)) or old == new:
            raise Refused("An update needs two exact versions.")
        seen = app.seen()
        if any(n not in seen for n in [*app.own, *app.behind]):
            raise Refused(f"A part of {app.name} is missing, so I don't update it.")
        if wrong := app.trouble():
            raise Refused(f"{app.name} has to run well first, or I couldn't tell whether the new version works. Right now {wrong}.")
        return self._in_portainer(app, seen, old, new)

    def _in_portainer(self, app: App, seen: dict, old: str, new: str) -> dict:
        """Where its version stands there. This looks whether it could be changed, and changes nothing."""
        images = {n: seen[n]["Config"]["Image"] for n in app.newer}
        if {split(i)[1] for i in images.values()} != {old}:
            raise Refused(f"{app.name} doesn't run {old} any more.")
        project = (seen[app.newer[0]]["Config"]["Labels"] or {}).get("com.docker.compose.project", "")
        try:
            _, text, values = self.portainer.setup(project)
        except Failed as e:
            raise Refused(str(e)) from None
        with_version(text, values, set(images.values()), new)
        return {"from": old, "to": new, "project": project, "images": sorted({split(i)[0] for i in images.values()})}

    def _update(self, app: App, job: dict) -> str:
        """The old version runs until the new one is here. From then on, every step has a way back."""
        try:
            self._space(docker("info", "-f", "{{.DockerRootDir}}").strip(), SPACE)
            for image in job["images"]:
                docker("pull", "-q", f"{image}:{job['to']}", limit=PULL_S)
            self._space(self.folder, 2 * app.size() + SPACE)
        except Failed as e:
            raise Failed(f"{app.name} still runs {job['from']}, and nothing was changed. {e}") from None
        if app.data:
            self._save(job, step="copying")   # from here on it's off for a moment
            try:
                app.off(app.own)
                app.off([n for n in app.behind if n in app.data])
                app.copy(self.folder, "before")
            except Failed as e:
                self._as_before(app, job)
                raise Failed(f"{e} So {app.name} runs {job['from']} as before.") from None
        self._save(job, step="switching")
        return self._switch(app, job)

    @staticmethod
    def _space(place: Path | str, need: int) -> None:
        if shutil.disk_usage(place).free < need:
            raise Failed(f"There's too little space on the disk. It needs {need / 2 ** 30:.0f} gigabytes for a moment.")

    def _switch(self, app: App, job: dict) -> str:
        try:
            for name in app.behind:
                docker("start", name)
            self.portainer.set_version(job["project"], self._refs(job, "from"), job["to"])
            wrong = "" if self._runs(app, job["to"]) else "the new version didn't start"
            wrong = wrong or app.wait("update")
        except (Failed, Refused) as e:
            wrong = str(e).rstrip(".")
        if not wrong:
            return f"{app.name} runs {job['to']} now, and it works."
        self._save(job, step="going back", wrong=wrong)
        return self._undo(app, job)

    @staticmethod
    def _refs(job: dict, *which: str) -> set[str]:
        return {f"{image}:{job[w]}" for image in job["images"] for w in which}

    @staticmethod
    def _runs(app: App, version: str) -> bool:
        seen = look(*app.newer)
        return len(seen) == len(app.newer) and all(split(c["Config"]["Image"])[1] == version for c in seen.values())

    def _put(self, app: App, job: dict, version: str, label: str) -> str:
        """This version, with the database as it was copied under this label. It can be done again from the start at any time. Says
        what's wrong, or nothing if it runs."""
        try:
            if app.data:
                app.off([n for n in app.own if n in look(*app.own)])   # one that couldn't be made is missing
                app.off([n for n in app.behind if n in app.data])
                if job["step"] == "going back":
                    app.copy(self.folder, "after")   # what the new version left. Nothing gets lost
                    self._save(job, step="bringing back")
                app.bring_back(self.folder, label)
                for name in app.behind:
                    docker("start", name)
            try:
                self.portainer.set_version(job["project"], self._refs(job, "from", "to"), version)
            except (Failed, Refused):
                if not self._runs(app, version):
                    raise
                job["note"] = f" Portainer had a problem, so please look whether it shows {version} for this app."
            app.on()   # also without Portainer, if it's still the container from before
            return app.wait("update") if self._runs(app, version) else f"{version} didn't start"
        except (Failed, Refused) as e:
            return str(e).rstrip(".")

    def _undo(self, app: App, job: dict) -> str:
        """An update that didn't work. Always raises."""
        new, old, wrong = job["to"], job["from"], job.get("wrong", "it didn't work")
        left = self._put(app, job, old, "before")
        if left:
            raise Failed(f"{new} didn't work ({wrong}). I tried to put {old} back, but that failed too: {left}. {app.name} needs you now.")
        raise Failed(f"{new} didn't work: {wrong}. So I put {old} back"
                     + (", with its database as it was before" if app.data else "") + f". {app.name} works again." + job.get("note", ""))

    # ---------- the version from before the last update, because the user wants it ----------
    def check_go_back(self, r: dict) -> dict:
        app = self._app(r)
        seen = app.seen()
        if any(n not in seen for n in [*app.own, *app.behind]):
            raise Refused(f"A part of {app.name} is missing, so I can't put its old version back.")
        if not (last := self.earlier(app, seen, self._jobs())):
            raise Refused(f"There's no earlier version of {app.name} that I could put back. I can only undo its last update, and only once.")
        if r.get("to", last["from"]) != last["from"] or r.get("from", last["to"]) != last["to"]:
            raise Refused(f"{app.name} runs {last['to']}, and I could only put {last['from']} back.")
        return {**self._in_portainer(app, seen, last["to"], last["from"]), "copied": last["at"]}

    def _go_back(self, app: App, job: dict) -> str:
        try:
            for image in sorted(self._refs(job, "to")):
                if not docker("image", "inspect", "-f", "{{.Id}}", image, ok=False):
                    self._space(docker("info", "-f", "{{.DockerRootDir}}").strip(), SPACE)
                    docker("pull", "-q", image, limit=PULL_S)
            self._space(self.folder, app.size() + SPACE)
        except Failed as e:
            raise Failed(f"{app.name} still runs {job['from']}, and nothing was changed. {e}") from None
        self._save(job, step="going back")
        return self._back(app, job)

    def _back(self, app: App, job: dict) -> str:
        """If the old version doesn't work any more, the one that ran until now comes back, with everything that was in it."""
        if job["step"] != "going forward":
            if not (wrong := self._put(app, job, job["to"], "before")):
                return f"{app.name} runs {job['to']} again" + (", with its database as it was before the update." if app.data else ".")
            if job["step"] == "going back" and app.data:   # what ran until now wasn't even copied, so its database wasn't touched
                self._as_before(app, job)
                raise Failed(f"I couldn't put {job['to']} back: {wrong}. So {app.name} runs {job['from']} as before.")
            self._save(job, step="going forward", wrong=wrong)
        if left := self._put(app, job, job["from"], "after"):
            raise Failed(f"{job['to']} didn't work any more ({job['wrong']}), and {job['from']} didn't come back either: {left}. {app.name} "
                         "needs you now.")
        raise Failed(f"{job['to']} doesn't work any more: {job['wrong']}. So {app.name} runs {job['from']} again, as before."
                     + job.get("note", ""))

    # ---------- what updates leave behind ----------
    def check_tidy(self, r: dict) -> dict:
        app = self._app(r)
        left = self.left_over(app, app.seen(), _unused())
        if not left["bytes"]:
            raise Refused(f"There's nothing left over from {app.name}'s updates.")
        return left

    def _tidy(self, app: App, job: dict) -> str:
        """Only what was found before the question, and never something that is in use: Docker refuses that by itself."""
        for image in set(job["old"]) & set(_unused()):
            docker("image", "rm", image)
        for file in app.copies(self.folder):
            file.unlink(missing_ok=True)
        _sync(self.folder)
        return f"{app.name}'s old versions and copies are gone. That frees up to {max(job['bytes'] / 1e9, 0.1):.1f} GB."

    def _as_before(self, app: App, job: dict) -> None:
        """Nothing was switched yet, so the old version only has to run again."""
        app.on()
        if wrong := app.wait("start"):
            raise Failed(f"{app.name} still has {job['from']} and was started again, but {wrong}. It needs you now.")

    # ---------- after an interruption ----------
    def result(self, key: str) -> dict:
        """How a change ended. If it was cut off in the middle, the app is first brought back to a good state."""
        self._file(key)
        if not self._alone(WAIT_S):
            return {"state": "busy", "text": ""}
        if not (job := self._read(key)):
            return {"state": "none", "text": ""}
        if job["state"] != "busy":
            return self._answer(job)
        app = self.apps.get(job["app"])
        if not app:
            raise Refused("This app isn't on my list any more.")
        return self._run(job, self._finish, app)

    def _finish(self, app: App, job: dict) -> str:
        if job["do"] == "stop":
            if any(running(c) for c in look(*app.own).values()):
                app.on()
                raise Undone
            return f"{app.name} is off."
        if job["do"] in ("restart", "start"):
            return self._start(app, job)
        if job["do"] == "tidy":
            return self._tidy(app, job)
        if job["do"] == "go_back" and job["step"] != "begun":
            return self._back(app, job)
        if job["step"] in ("begun", "copying"):
            self._as_before(app, job)
            raise Undone
        if job["step"] == "switching" and self._runs(app, job["to"]):
            app.on()
            if not (wrong := app.wait("update")):
                return f"{app.name} runs {job['to']} now, and it works."
            self._save(job, step="going back", wrong=wrong)
        elif job["step"] == "switching":
            self._save(job, step="going back", wrong="I was interrupted")
        return self._undo(app, job)


def main() -> None:
    try:
        r = json.loads(sys.stdin.readline(20_000))
        hands = Hands()
        hands.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.umask(0o077)
        if r.get("do") == "apps":
            answer = hands.show()
        elif r.get("do") == "result":
            answer = hands.result(str(r.get("key")))
        elif r.get("do") == "ready":
            answer = hands.ready()
        elif r.get("do") in CHECKS:
            answer = {"ok": True, **getattr(hands, r["do"])(r)}
        elif r.get("do") in CHANGES:
            answer = hands.change(r)
        else:
            raise Refused("I don't know this request.")
    except Refused as e:
        answer = {"error": str(e)}
    except (ValueError, AttributeError, KeyError, TypeError) as e:
        print(f"{type(e).__name__}: {e}", file=sys.stderr)
        answer = {"error": "Something is wrong with this request or with the list of apps."}
    try:
        print(json.dumps(answer), flush=True)
    except BrokenPipeError:   # the desk went away. It asks for the result when it's back
        os._exit(0)


if __name__ == "__main__":
    main()
