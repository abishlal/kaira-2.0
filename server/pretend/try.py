"""Tries hands.py on the pretend server, with its real Docker and Portainer. Run inside of it, one part at a time:

    docker exec pretend-server python3 /pretend/try.py good|broken|later|cut|refused|onoff|back|tidy|away|rights

After each step it's checked from outside what really runs: the version that answers, what's in the database, and that no other
app was touched. Waiting times are shorter than in real life, except for `later`.
"""

import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
import urllib.request
import uuid
from pathlib import Path

sys.path.insert(0, "/usr/local/lib/kaira")
import hands  # noqa: E402

REAL = {**hands.STEADY_S}, {**hands.READY_S}
hands.STEADY_S.update(start=2, update=4)
hands.READY_S.update(start=40, update=30)
PORTS = {"site": 8080, "vault": 8081, "photos": 8083}
failed = 0


def sh(text: str) -> str:
    return subprocess.run(text, shell=True, capture_output=True, text=True).stdout.strip()


def check(what: str, right, more: object = "") -> None:
    global failed
    failed += not right
    print(f"  {'ok  ' if right else 'BAD '} {what}" + ("" if right else f"   {more}"), flush=True)


def ask(do: str, app: str = "", key: str = "", **more) -> dict:
    """In a process of its own, as on a real server. `die`: it's killed when it has just saved this step."""
    r = {"do": do, "app": app, "key": key or uuid.uuid4().hex, **more}
    die = r.pop("die", None)
    get, put = os.pipe()
    if not (child := os.fork()):
        os.close(get)
        if die:
            save = hands.Hands._save

            def save_and_die(self, job, **new):
                save(self, job, **new)
                if job["step"] == die or job["state"] == die:
                    os.kill(os.getpid(), signal.SIGKILL)
            hands.Hands._save = save_and_die
        os.dup2(put, 1)
        read, write = os.pipe()
        os.write(write, json.dumps(r).encode() + b"\n")
        os.dup2(read, 0)
        sys.stdin, sys.stdout = os.fdopen(0), os.fdopen(1, "w")
        hands.main()
        sys.stdout.flush()
        os._exit(0)
    os.close(put)
    began = time.time()
    with os.fdopen(get) as f:
        text = f.read()
    os.waitpid(child, 0)
    answer = json.loads(text) if text else {}
    print(f"{do} {app} {more.get('to', '')} -> {answer or 'cut off'} ({time.time() - began:.0f} s)", flush=True)
    return {**answer, "key": r["key"]}


def page(app: str) -> str:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORTS[app]}", timeout=3) as r:
            return r.read().decode().split()[1]
    except OSError:
        return "nothing"


def things(app: str) -> tuple:
    """What's in the database: the version it belongs to, its rows, and the tables that newer versions added."""
    if app == "vault":
        db = sqlite3.connect("/srv/apps/passwords/data/db.sqlite3")
        try:
            return (db.execute("SELECT max(n) FROM version").fetchone()[0], sorted(r[0] for r in db.execute("SELECT name FROM things")),
                    db.execute("SELECT count(*) FROM sqlite_master WHERE name LIKE 'new_in%'").fetchone()[0])
        finally:
            db.close()
    ask_db = "docker exec imagio_postgres psql -U photos -tAc "
    return (int(sh(ask_db + "'SELECT max(n) FROM version'") or 0), sorted(sh(ask_db + "'SELECT name FROM things'").splitlines()),
            int(sh(ask_db + "\"SELECT count(*) FROM pg_tables WHERE tablename LIKE 'new_in%'\"") or 0))


def add(app: str, name: str) -> None:
    """The user saves something."""
    if app == "vault":
        sh("docker exec passwords python -c \"import sqlite3; d = sqlite3.connect('/data/db.sqlite3'); "
           f"d.execute('INSERT INTO things VALUES (?)', ('{name}',)); d.commit()\"")
    else:
        sh(f"docker exec imagio_postgres psql -U photos -c \"INSERT INTO things VALUES ('{name}')\"")


def others(app: str) -> str:
    """Everything that must not change: each container of the other apps, with its start."""
    mine = hands.Hands().apps[app]
    names = [n for n in sh("docker ps -a --format '{{.Names}}'").split() if n not in (*mine.own, *mine.behind, hands.HELPER)]
    return sh(f"docker inspect -f '{{{{.Name}}}} {{{{.Id}}}} {{{{.State.StartedAt}}}} {{{{.State.Status}}}}' {' '.join(sorted(names))}")


def setup(app: str) -> tuple[str, dict]:
    h = hands.Hands()
    first = hands.look(h.apps[app].own[0])[h.apps[app].own[0]]
    _, text, values = h.portainer.setup(first["Config"]["Labels"]["com.docker.compose.project"])
    return text, values


def runs(app: str) -> str:
    return hands.Hands().show()["apps"][app]["version"]


def update(app: str, to: str, good: bool, **more) -> None:
    old, before, text, rest = runs(app), app in ("vault", "photos") and things(app), setup(app), others(app)
    if before:
        add(app, f"saved before {to}")
        before = things(app)
    answer = ask("update", app, **{"from": old, "to": to}, **more)
    if "state" not in answer:
        answer = ask("result", key=answer["key"])
    after(app, old, to, good, answer, before, text, rest)


def after(app, old, to, good, answer, before, text, rest) -> None:
    now = to if good else old
    check(f"says {'done' if good else 'failed, and that the old one is back'}",
          answer["state"] == "done" if good else answer["state"] in ("failed", "undone") and "needs you" not in answer["text"], answer)
    check(f"{now} runs", runs(app) == now, runs(app))
    if app in PORTS:
        check(f"{now} answers", page(app) == now, page(app))
    if before:
        number, rows, tables = things(app)
        check("nothing that was saved is lost", rows == before[1], (rows, before[1]))
        if not good:
            check("the database is exactly as before", (number, rows, tables) == before, ((number, rows, tables), before))
    new_text, new_values = setup(app)
    check("the setup differs only in the version", new_text.replace(now, old) == text[0]
          and {k: v for k, v in new_values.items() if k != "IMAGIO_VERSION"} == {k: v for k, v in text[1].items() if k != "IMAGIO_VERSION"},
          (text, new_text))
    check("no other app was touched", others(app) == rest)
    check("no helper is left", not sh(f"docker ps -aq --filter name={hands.HELPER}"))


def good() -> None:
    update("site", "1.1.0", True)
    update("vault", "2.5.2", True)
    update("photos", "v1.3.4", True)
    update("tunnel", "2024.4.0", True)
    update("photos", "v1.4.0", True)   # now the version stands among Portainer's values


def broken() -> None:
    update("site", "1.3.0", False)
    update("site", "1.4.0", False)
    update("vault", "2.6.1", False)
    update("vault", "2.6.2", False)
    update("photos", "v1.4.1", False)
    update("tunnel", "2024.4.1", False)
    update("site", "9.9.9", False)   # doesn't exist


def later() -> None:
    """This version works for 12 seconds and then breaks, again and again."""
    short = {**hands.STEADY_S}, {**hands.READY_S}
    hands.STEADY_S.update(REAL[0]), hands.READY_S.update(REAL[1])
    update("photos", "v1.4.2", False)
    hands.STEADY_S.update(short[0]), hands.READY_S.update(short[1])


def cut() -> None:
    for step in ("begun", "copying", "switching"):
        update("vault", "2.6.1", False, die=step)
    for step in ("going back", "bringing back"):
        update("vault", "2.6.1", False, die=step)
    update("photos", "v1.4.1", False, die="bringing back")
    update("vault", "2.6.0", False, die="switching")   # nothing was switched yet, so the old one stays
    for do in ("restart", "stop", "start"):
        a = ask(do, "site", die="begun")
        a = ask("result", key=a["key"])
        check(f"{do}: the app is on again", page("site") == runs("site") and a["state"] in ("done", "undone"), a)


def go_back(app: str, good: bool = True, was: tuple = (), **more) -> None:
    """The user wants the version from before the last update. `was`: its database just before that update."""
    old, had, text, rest = runs(app), app in ("vault", "photos") and things(app), setup(app), others(app)
    back = hands.Hands().show()["apps"][app].get("back")
    check("it knows what it could put back", bool(back), back)
    answer = ask("go_back", app, **{"from": old, "to": back["version"]}, **more)
    if "state" not in answer:
        answer = ask("result", key=answer["key"])
    if not good:
        check("says that it didn't work, and what runs now", answer["state"] == "failed" and "needs you" not in answer["text"], answer)
        check("the newer version runs with all that was in it", runs(app) == old and (app not in PORTS or page(app) == old)
              and (not had or things(app) == had), (runs(app), had))
    else:
        now = back["version"]
        check("says done", answer["state"] == "done", answer)
        check(f"{now} runs and answers", runs(app) == now and (app not in PORTS or page(app) == now), runs(app))
        if had:
            check("its database is the one from before the update", things(app) == was, (things(app), was))
            left = [f for f in hands.Hands().apps[app].copies(hands.Hands().folder) if "after" in f.name]
            check("what was in the newer one is kept", left and all(f.stat().st_size for f in left), left)
        check("there's nothing more to go back to", "back" not in hands.Hands().show()["apps"][app])
        same = lambda s: json.dumps(s, sort_keys=True).replace(old, "V").replace(now, "V")   # noqa: E731
        check("the setup differs only in the version", same(setup(app)) == same(text), setup(app)[0])
    check("no other app was touched", others(app) == rest)


def back() -> None:
    for app, to in (("site", "1.2.0"), ("vault", "2.6.0"), ("photos", "v1.5.0")):
        if app != "site":
            add(app, f"before {to}")
        was = app != "site" and things(app)
        ask("update", app, **{"from": runs(app), "to": to})
        if app != "site":
            add(app, "after the update")
        check(f"{to} runs", runs(app) == to)
        need, hands.SPACE = hands.SPACE, 2 ** 60
        rest, a = others("game"), ask("go_back", app)
        hands.SPACE = need
        check("too little space: nothing is changed", a["state"] == "failed" and "nothing was changed" in a["text"] and others("game") == rest, a)
        go_back(app, was=was)
        check("a check of what is ready touches nothing", ask("ready")["ready"][hands.Hands().apps[app].name].startswith("ready"))
        check("a second time is refused", "earlier version" in ask("go_back", app).get("error", ""))
    for step in ("begun", "going back", "bringing back"):   # a power cut in each step
        was = things("vault")
        ask("update", "vault", **{"from": runs("vault"), "to": "2.6.0"})
        add("vault", f"cut at {step}")
        if step == "begun":   # nothing had happened yet
            had = things("vault")
            a = ask("result", key=ask("go_back", "vault", die=step)["key"])
            check("nothing was changed", a["state"] == "undone" and runs("vault") == "2.6.0" and things("vault") == had, a)
            go_back("vault", was=was)
        else:
            go_back("vault", was=was, die=step)
    # the old version doesn't work any more: its image was replaced by a broken one in the meantime
    ask("update", "vault", **{"from": runs("vault"), "to": "2.6.0"})
    add("vault", "must stay")
    old = hands.Hands().show()["apps"]["vault"]["back"]["version"]
    place = "localhost:5000/you/vault"
    sh(f"docker pull -q {place}:2.6.1; docker tag {place}:{old} keep:1; docker tag {place}:2.6.1 {place}:{old}")
    go_back("vault", good=False)
    check("it can still be tried again", "back" in hands.Hands().show()["apps"]["vault"])
    go_back("vault", good=False, die="going forward")
    sh(f"docker tag keep:1 {place}:{old}; docker rmi keep:1")
    ask("update", "vault", **{"from": "2.6.0", "to": "2.6.1"})   # fails, and leaves a copy that belongs to 2.6.0
    check("after a later try there's no way back to the version before", "back" not in hands.Hands().show()["apps"]["vault"]
          and "earlier version" in ask("go_back", "vault").get("error", ""))


def tidy() -> None:
    for app in ("vault", "photos", "site"):
        before, rest, had = hands.Hands().show()["apps"][app], others(app), app != "site" and things(app)
        check("it says how much is left over", before["left_over"] > 0 and "tidy" in before["may"], before)
        a, now = ask("tidy", app), hands.Hands().show()["apps"][app]
        check("it's gone", a["state"] == "done" and not now["left_over"] and "tidy" not in now["may"], (a, now))
        check("the app and its database stay as they are", not hands.Hands().apps[app].trouble() and (not had or things(app) == had))
        check("no other app was touched, and each still has its image", others(app) == rest
              and not sh("for c in $(docker ps -aq); do docker image inspect $(docker inspect -f '{{.Image}}' $c) >/dev/null || echo $c; done"))
        check("a second time there's nothing to do", "nothing left over" in ask("tidy", app).get("error", ""))
    (hands.Hands().folder / "vault-0-before.tar").write_bytes(b"x" * 1000)   # as if there had been one more update
    a = ask("result", key=ask("tidy", "vault", die="begun")["key"])
    check("cut off in the middle, it's finished later", a["state"] == "done" and not hands.Hands().show()["apps"]["vault"]["left_over"], a)


def rights() -> None:
    """Is a second user of Portainer enough, who may only touch some of the apps? Then its key can't open the rest."""
    import secrets
    import urllib.error

    def call(method: str, path: str, sent=None, **head) -> dict:
        r = urllib.request.Request("http://127.0.0.1:9000/api" + path, method=method, data=json.dumps(sent).encode() if sent else None,
                                   headers={"Content-Type": "application/json", **head})
        try:
            return json.loads(urllib.request.urlopen(r, timeout=60).read() or b"{}")
        except urllib.error.HTTPError as e:
            return {"code": e.code, "said": e.read().decode()[:200]}
    admin, mine = {"X-API-Key": hands.KEY.read_text()}, ("Portfolio", "imagio")
    name, password = f"friday-{secrets.token_hex(2)}", secrets.token_urlsafe(24)
    user = call("POST", "/users", {"username": name, "password": password, "role": 2}, **admin)["Id"]
    place = call("GET", "/endpoints", **admin)[0]["Id"]
    call("PUT", f"/endpoints/{place}", {"UserAccessPolicies": {str(user): {"RoleId": 0}}}, **admin)
    for s in call("GET", "/stacks", **admin):
        if s["Name"].lower() in [m.lower() for m in mine]:
            who = {"AdministratorsOnly": False, "Public": False, "Users": [user], "Teams": []}
            if s.get("ResourceControl"):
                call("PUT", f"/resource_controls/{s['ResourceControl']['Id']}", who, **admin)
            else:
                call("POST", "/resource_controls", {**who, "ResourceID": f"{s['EndpointId']}_{s['Name']}", "Type": 6}, **admin)
    jwt = call("POST", "/auth", {"Username": name, "Password": password})["jwt"]
    key = call("POST", f"/users/{user}/tokens", {"password": password, "description": "friday"}, Authorization=f"Bearer {jwt}")["rawAPIKey"]
    was = hands.KEY.read_text()
    try:
        hands.KEY.write_text(key)
        seen = call("GET", "/stacks", **{"X-API-Key": key})
        print("  it sees:", [s["Name"] for s in seen] if isinstance(seen, list) else seen, flush=True)
        print("  ready:", ask("ready")["ready"], flush=True)
        for app, to in (("site", "1.2.0"), ("photos", "v1.5.0")):
            old = runs(app)
            a = ask("update", app, **{"from": old, "to": to})
            check(f"{app}: an update works with its key", a.get("state") == "done" and runs(app) == to, a)
            if a.get("state") == "done":
                a = ask("go_back", app, **{"from": to, "to": old})
                check(f"{app}: going back, too", a["state"] == "done" and runs(app) == old, a)
        check("another app is refused", "doesn't know this app" in ask("update", "vault", **{"from": runs("vault"), "to": "2.6.0"}).get("error", ""))
    finally:
        hands.KEY.write_text(was)
        call("DELETE", f"/users/{user}", **admin)


def away() -> None:
    """Portainer dies just when the version is switched. The app must come back anyway."""
    for app, to in (("vault", "2.6.0"), ("photos", "v1.4.0")):
        old, had = runs(app), things(app)
        update_ = hands.Portainer.set_version
        hands.Portainer.set_version = lambda *a: (sh("docker stop -t 1 portainer"), update_(*a))[1]
        a = ask("update", app, **{"from": old, "to": to})
        hands.Portainer.set_version = update_
        check("it says that the old one runs, and to look into Portainer", a["state"] == "failed" and "works again" in a["text"]
              and "Portainer had a problem" in a["text"], a)
        check("the old one runs with its data", runs(app) == old and page(app) == old and things(app) == had, (runs(app), things(app), had))
        sh("docker start portainer; sleep 6")
        check("Portainer's setup is as before", old in setup(app)[0] or old in setup(app)[1].values(), setup(app))


def refused() -> None:
    at = runs("site")
    for what, r in {"an app that isn't on the list": ("restart", "registry", {}), "Portainer itself": ("stop", "portainer", {}),
                    "a word that it doesn't know": ("remove", "site", {}), "'latest'": ("update", "site", {"from": at, "to": "latest"}),
                    "an app that runs as 'latest'": ("update", "game", {"from": "latest", "to": "1.0.0"}),
                    "a version with other signs": ("update", "site", {"from": at, "to": "1.1.0; reboot"}),
                    "a changed start": ("update", "site", {"from": "0.9.0", "to": "1.1.0"}),
                    "the same version": ("update", "site", {"from": at, "to": at}),
                    "going back without an update": ("go_back", "game", {}), "tidying an app that may only be restarted": ("tidy", "second", {}),
                    "a strange number": ("restart", "site", {"key": "../../etc/x"})}.items():
        everything, answer = others("game"), ask(r[0], r[1], **r[2])
        check(f"{what} is refused", "error" in answer and others("game") == everything, answer)
    first = ask("restart", "site", key="same-key")
    was = sh("docker inspect -f '{{.State.StartedAt}}' portfolio")
    check("the same request twice is done once", first["state"] == "done" and ask("restart", "site", key="same-key")["text"] == first["text"]
          and sh("docker inspect -f '{{.State.StartedAt}}' portfolio") == was)
    check("a request that never came is known as such", ask("result", key="never-came")["state"] == "none")
    Path("/pretend-backup.sh").write_text("sleep 20\n")
    backup = subprocess.Popen(["sh", "/pretend-backup.sh"])
    check("nothing changes during the backup", "backup" in ask("restart", "site").get("error", ""))
    backup.kill()
    subprocess.run(["pkill", "-f", "sleep 20"])
    need, hands.SPACE = hands.SPACE, 2 ** 60
    everything = others("game")
    a = ask("update", "site", **{"from": at, "to": "1.2.0"})
    hands.SPACE = need
    check("too little space: nothing is changed", a["state"] == "failed" and "nothing was changed" in a["text"] and others("game") == everything, a)
    key = hands.KEY.read_text()
    try:
        hands.KEY.write_text("")
        check("an empty key counts as none", not hands.Hands().show()["can_update"])
        hands.KEY.write_text("made-up")
        check("a wrong key for Portainer is refused before anything", "key" in ask(
            "update", "site", **{"from": at, "to": "1.2.0"}).get("error", ""))
    finally:
        hands.KEY.write_text(key)


def onoff() -> None:
    for app in ("photos", "tunnel", "vault"):
        rest = others(app)
        check("is off", ask("stop", app)["state"] == "done" and all("exited" in s for s in hands.Hands().show()["apps"][app]["containers"].values()))
        check("its database keeps running", all("running" in s for s in hands.Hands().show()["apps"][app]["behind"].values()))
        check("no other app was touched", others(app) == rest)
        if app == "vault":
            check("no update while it's off", "run well first" in ask("update", app, **{"from": runs(app), "to": "9.9.9"}).get("error", ""))
        check("is on again", ask("start", app)["state"] == "done" and not hands.Hands().apps[app].trouble())
    a = ask("restart", "second")
    check("an app that starts slowly gets its time", a["state"] == "done" and "away for" in a["text"], a)
    listed = hands.SETTINGS.read_text()
    try:
        hands.SETTINGS.write_text(listed.replace('"ready_s": 150', '"ready_s": 0'))
        a = ask("restart", "second")
        check("without it, that would count as a failure", a["state"] == "failed" and "health check" in a["text"], a)
    finally:
        hands.SETTINGS.write_text(listed)
    sh("docker stop imagio_postgres")
    check("a restart also starts a database that was off", ask("restart", "photos")["state"] == "done" and page("photos") == runs("photos"))
    sh("docker rename passwords gone")
    check("an app that is missing is a clear failure", ask("restart", "vault")["state"] == "failed")
    sh("docker rename gone passwords; docker start passwords")


if __name__ == "__main__":
    began = time.time()
    for part in sys.argv[1:]:
        globals()[part]()
    print(f"{' '.join(sys.argv[1:])}: {failed} bad, {time.time() - began:.0f} s")
    sys.exit(bool(failed))
