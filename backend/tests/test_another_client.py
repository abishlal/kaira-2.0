"""Kaira's language works without her page: a program of its own talks to her over a real connection."""

import asyncio
import sys
from pathlib import Path

import pytest
import uvicorn
from test_session import FakeSpeech

import main


@pytest.mark.parametrize("with_speech", [False, True])
def test_a_program_without_a_browser_asks_and_gets_an_answer_and_a_mood(monkeypatch, with_speech):
    async def ask(text, **_):
        yield {"type": "text", "text": f"You said: {text}."}
        yield {"type": "done", "duration_ms": 5}

    async def go():
        server = uvicorn.Server(uvicorn.Config(main.app, host="127.0.0.1", port=0, log_level="warning"))
        running = asyncio.create_task(server.serve())
        while not server.started:
            await asyncio.sleep(0.02)
        monkeypatch.setattr(main.ctx.brain, "ask", ask)
        monkeypatch.setattr(main.ctx.brain, "ready", with_speech)
        if with_speech:   # then her voice comes along, and the client doesn't care
            speech = FakeSpeech()
            speech.pcm, speech.voices = b"\x01\x00" * 2400, ["ryan"]

            async def check(limit=8):
                return True
            speech.check = check
            monkeypatch.setattr(main.ctx, "speech", speech)
        port = server.servers[0].sockets[0].getsockname()[1]
        client = await asyncio.create_subprocess_exec(sys.executable, str(Path(__file__).with_name("another_client.py")), "Hello there",
                                                      f"ws://127.0.0.1:{port}/ws", stdout=asyncio.subprocess.PIPE)
        out, _ = await asyncio.wait_for(client.communicate(), 20)
        history = [m["text"] for m in main.ctx.db.recent_messages()]
        main.ctx.db.clear_messages()
        server.should_exit = True
        await running
        assert client.returncode == 0
        assert out.decode().splitlines() == [f"mood: {'awake' if with_speech else 'unwell'}", "user: Hello there", "assistant: You said: Hello there."]
        assert history == ["Hello there", "You said: Hello there."]
    asyncio.run(go())
