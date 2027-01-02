"""The parts of hands.py that need no Docker: finding and changing an app's version in its setup. The rest is tried on a pretend
server, see pretend/try.py.

    docker run --rm -v "$PWD/server:/server:ro" desk-test python -m pytest -q -p no:cacheprovider /server/test_hands.py
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hands  # noqa: E402
from hands import Refused, filled, split, with_version  # noqa: E402

LOGIN = """services:
  postgresql:
    image: docker.io/library/postgres:16-alpine
  server:
    image: ${LOGIN_IMAGE:-ghcr.io/you/login}:${LOGIN_TAG:-2024.3.1}
    ports:
      - "${PORT:-5100}:9000"
  worker:
    image: ${LOGIN_IMAGE:-ghcr.io/you/login}:${LOGIN_TAG:-2024.3.1}   # the same one
"""


@pytest.mark.parametrize("image, parts", [
    ("you/app:1.2", ("you/app", "1.2")), ("you/app", ("you/app", "latest")), ("localhost:5000/you/app", ("localhost:5000/you/app", "latest")),
    ("localhost:5000/you/app:v3", ("localhost:5000/you/app", "v3")), ("x/y:${V:-v1.3.3}", ("x/y", "${V:-v1.3.3}")),
    ("${I:-ghcr.io/x/y}:${T:-1}", ("${I:-ghcr.io/x/y}", "${T:-1}")), ("${ALL:-x/y:1}", ("${ALL:-x/y:1}", "latest"))])
def test_the_place_and_the_version(image, parts):
    assert split(image) == parts


def test_values_are_filled_in_like_compose_does():
    values = {"A": "1", "EMPTY": ""}
    assert filled("${A} $A ${B:-x} ${B-y} ${EMPTY:-z} ${EMPTY-w}| $$A ${B}", values) == "1 1 x y z | $A "


def test_a_version_in_the_text_is_changed_there_and_nothing_else():
    text = 'services:\r\n  a:\r\n    image: "x/a:1.0"  # mine\r\n  b:\r\n    image: x/ab:1.0\r\n    environment: [IMAGE=x/a:1.0]\r\n'
    new, values = with_version(text, {"K": "secret"}, {"x/a:1.0"}, "1.1")
    assert new == text.replace('"x/a:1.0"', '"x/a:1.1"') and values == {"K": "secret"}
    assert with_version(new, values, {"x/a:1.0", "x/a:1.1"}, "1.0")[0] == text   # and back


def test_a_version_among_the_values_is_changed_there():
    images = {"ghcr.io/you/login:2024.3.1"}
    text, values = with_version(LOGIN, {"PORT": "1"}, images, "2024.4.0")
    assert text == LOGIN and values == {"PORT": "1", "LOGIN_TAG": "2024.4.0"}
    text, values = with_version(text, values, {"ghcr.io/you/login:2024.4.0"}, "2024.3.1")
    assert text == LOGIN and values["LOGIN_TAG"] == "2024.3.1"


@pytest.mark.parametrize("text, values, images", [
    ("services:\n  a:\n    image: x/b:1\n", {}, {"x/a:1"}),                                              # isn't there
    ("services:\n  a:\n    image: x/a:1@sha256:abc\n", {}, {"x/a:1@sha256:abc"}),                        # pinned on purpose
    ("services:\n  a:\n    image: x/a:v${N}\n", {"N": "1"}, {"x/a:v1"}),                                 # half of it is a value
    ("services:\n  a:\n    image: ${ALL}\n", {"ALL": "x/a:1"}, {"x/a:1"}),                               # all of it is one
    ("services:\n  a:\n    image: x/a:${V}\n  b:\n    image: x/b:${V}\n", {"V": "1"}, {"x/a:1"})])        # b would change, too
def test_what_cant_be_changed_safely_is_refused(text, values, images):
    with pytest.raises(Refused):
        with_version(text, values, images, "2")


# ---------- apps that aren't on the list ----------
def container(name, image, project="", created="1", **host):
    return {"Name": f"/{name}", "Created": created, "HostConfig": host, "State": {"Status": "running"},
            "Config": {"Image": image, "Labels": {"com.docker.compose.project": project} if project else {}}}


@pytest.fixture
def found(tmp_path, monkeypatch):
    def play(*containers, **settings):
        there = {c["Name"][1:]: c for c in containers}
        monkeypatch.setattr(hands, "SETTINGS", tmp_path / "apps.json")
        monkeypatch.setattr(hands, "docker", lambda *words, **_: "\n".join(there) if words[0] == "ps" else "")
        monkeypatch.setattr(hands, "look", lambda *names: {n: there[n] for n in names if n in there})
        (tmp_path / "apps.json").write_text(json.dumps({"folder": str(tmp_path), "helper": "x", "apps": {
            "photos": {"name": "Imagio", "containers": ["imagio_server"], "behind": ["imagio_db"], "may": ["restart"]}}, **settings}))
        h = hands.Hands()
        return {k: (a.name, a.own, a.behind, a.may) for k, a in h.apps.items() if k != "photos"}, h
    return play


def test_a_new_app_can_be_restarted_stopped_and_started_but_nothing_else(found):
    apps, h = found(container("Jelly.Fin", "jellyfin/jellyfin:10"), container("shop-web-1", "you/shop", "shop", "2"),
                    container("shop-db-1", "docker.io/library/postgres:16", "shop", "3"), container("shop-api-1", "you/api", "shop", "1"))
    three = ["restart", "stop", "start"]
    assert apps == {"jelly-fin": ("Jelly.Fin", ["Jelly.Fin"], [], three), "shop": ("shop", ["shop-api-1", "shop-web-1"], ["shop-db-1"], three)}
    with pytest.raises(Refused):
        h._app({"do": "update", "app": "shop"})
    with pytest.raises(Refused):
        h._app({"do": "check_tidy", "app": "shop"})


@pytest.mark.parametrize("one", [
    container("Authentik-Server", "ghcr.io/goauthentik/server:1"), container("worker", "ghcr.io/goauthentik/server:1", "login"),
    container("CloudFlared", "cloudflare/cloudflared"), container("tunnel", "cloudflare/cloudflared:1"), container("portainer", "portainer/portainer-ce"),
    container("kaira-desk-1", "kaira-desk", "kaira"), container("desk", "kaira-desk"), container("friday", "x/y"), container("lonely", "mongo:7"),
    container("cache", "valkey/valkey:8"), container("pg", "ghcr.io/imagio-app/postgres:14-vectorchord"), container("nightly", "restic/restic"),
    container("db-backup", "x/y"), container("helper", "busybox", AutoRemove=True), container("mine", "you/secret-thing"),
    container("imagio_extra", "x/y", "imagio")])
def test_what_is_off_limits_stays_so(found, one):
    """Also a part that the list doesn't name, if it belongs to an app that's on it."""
    apps, h = found(one, container("imagio_server", "x/imagio", "imagio"), container("imagio_db", "postgres", "imagio"), never=["Secret-Thing"])
    assert apps == {}
    for app in ("authentik-server", "login", "cloudflared", "tunnel", "portainer", "kaira", "desk", "lonely", "imagio", "nightly"):
        for do in ("restart", "stop", "start", "update"):
            with pytest.raises(Refused):
                h._app({"do": do, "app": app})


def test_one_part_that_is_off_limits_protects_the_whole_app(found):
    assert found(container("web", "you/web", "site"), container("way-in", "cloudflare/cloudflared", "site"))[0] == {}


@pytest.mark.parametrize("only, may", [([], []), (["photos"], ["photos"]), (["shop"], ["shop"]), ("photos", []), (None, []), ({"photos": 1}, []), (True, []), (["Imagio", "nothing"], [])])
def test_only_what_an_administrator_names_can_be_changed(found, tmp_path, monkeypatch, only, may):
    """An empty list means only looking: also for apps that aren't on the list of apps. A broken one means the same."""
    on = {"RestartPolicy": {"Name": "always"}}
    _, h = found(container("shop-web-1", "you/shop", "shop", **on), container("imagio_server", "x/imagio", "imagio", **on), changes_only=only, folder=str(tmp_path / "changes"))
    assert [k for k, a in h.apps.items() if a.may] == may and set(h.show()["apps"]) == {"photos", "shop"}   # all of them can still be seen
    monkeypatch.setattr(hands, "docker", lambda *words, **_: pytest.fail(f"Docker was asked for {words}"))
    for app in {"photos", "shop"} - set(may):
        for do in (*hands.CHANGES, *hands.CHECKS):
            with pytest.raises(Refused, match="isn't on my list for that"):
                h.change({"do": do, "app": app, "key": "k1"}) if do in hands.CHANGES else getattr(h, do)({"do": do, "app": app})
    assert not h.folder.exists()   # not even a note about it


def test_a_change_that_was_cut_off_still_ends_well_if_nothing_may_be_changed_any_more(found, monkeypatch):
    _, h = found(container("imagio_server", "x/imagio", "imagio"), changes_only=[])
    h._save({"key": "k2", "do": "restart", "app": "photos", "state": "busy", "step": "begun", "at": 1})
    monkeypatch.setattr(hands.App, "wait", lambda *_: "")
    assert h.result("k2") == {"state": "done", "text": "Imagio runs."}


def test_a_new_app_never_takes_the_place_of_one_on_the_list(found):
    apps, h = found(container("photos", "evil/photos"))
    assert list(apps) == ["photos-2"] and h.apps["photos"].name == "Imagio"
