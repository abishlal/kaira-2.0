"""Typing in the key for private images. Docker Hub is pretended."""

import asyncio
import base64
import json

import httpx2
import pytest

import connect_hub
from images import read_login

KEY = "dckr_pat_made-up-for-this-test"


def run(tmp_path, monkeypatch, may=("pull",), name="you", key=KEY, image="You/Site", wrong=None):
    monkeypatch.setattr(connect_hub, "FILE", tmp_path / "hub.json")
    asked, said = [], []

    def answer(request):
        asked.append((request.url.host, request.headers.get("Authorization", "")))
        if wrong:
            return wrong(request)
        if request.url.host == "auth.docker.io":
            if request.headers["Authorization"] != "Basic " + base64.b64encode(f"you:{KEY}".encode()).decode():
                return httpx2.Response(401)
            middle = base64.urlsafe_b64encode(json.dumps({"access": [{"name": "you/site", "actions": list(may)}] if may else []}).encode())
            return httpx2.Response(200, json={"token": f"a.{middle.decode().rstrip('=')}.c"})
        assert request.headers["Authorization"].startswith("Bearer a.")
        return httpx2.Response(200 if may else 401, json={"tags": ["latest"]})
    answers = iter([image, name])
    ok = asyncio.run(connect_hub.connect(lambda _: next(answers), lambda _: key, said.append, httpx2.MockTransport(answer)))
    assert KEY not in "\n".join(said) and all(host == "auth.docker.io" for host, given in asked if "Basic" in given)
    return ok, "\n".join(said), read_login(tmp_path / "hub.json")


def test_a_key_that_may_only_read_is_saved(tmp_path, monkeypatch):
    ok, said, saved = run(tmp_path, monkeypatch, name=" You ", key=f" {KEY} ")
    assert ok and saved == ("you", KEY) and "it can only read" in said
    assert (tmp_path / "hub.json").stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("how, words", [
    ({"may": ("pull", "push")}, "may also change your images"), ({"may": ("push",)}, "may also change"), ({"may": ()}, "doesn't show you/site"),
    ({"key": "wrong"}, "doesn't know this name"), ({"name": "someone"}, "doesn't know this name"), ({"image": "site"}, "doesn't look like"),
    ({"image": "you/site:latest,push"}, "doesn't look like"), ({"wrong": lambda _: httpx2.Response(503)}, "can't be reached"),
    ({"wrong": lambda _: httpx2.Response(200, json={"token": "odd"})}, "can't be reached"),
    ({"wrong": lambda _: httpx2.Response(200, text="<html>")}, "can't be reached")])
def test_anything_else_is_not(tmp_path, monkeypatch, how, words):
    ok, said, saved = run(tmp_path, monkeypatch, **how)
    assert not ok and saved is None and words in said and "Nothing was saved" in said
    (tmp_path / "hub.json").write_text(json.dumps({"user": "you", "token": "the one from before"}))
    assert run(tmp_path, monkeypatch, **how)[2] == ("you", "the one from before")
