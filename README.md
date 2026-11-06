# Kaira

A personal voice assistant. You talk, Kaira answers out loud, and a dashboard shows what's going on.
Everything runs in Docker. The speech models are free and run locally. The "brain" is Claude, through the
Claude Code CLI with your Claude subscription (no per-token API billing).

```
Browser dashboard  ──WebSocket──▶  backend container                 ──HTTP──▶  models container
 mic (16 kHz)                      wake word (openWakeWord)                     Whisper small.en (STT)
 orb, transcript, widgets          voice activity (Silero)                      Kokoro (TTS)
 speaker (24 kHz)  ◀────────────   Claude Agent SDK + tools, SQLite
```

## Start

```bash
docker compose up -d --build
```

Open http://localhost:8765 and click **Start Kaira** (the browser asks for the mic).

### Log in to Claude (once)

The container has its own Claude Code, so it needs its own login. Pick one:

- **In the container:** run the command below, type `/login`, follow the link, then exit. Click **New chat** in the dashboard.
  ```bash
  docker compose exec -it backend claude
  ```
- **With a token:** run `claude setup-token` on Windows, copy `.env.example` to `.env`, paste the token into
  `CLAUDE_CODE_OAUTH_TOKEN`, then run `docker compose up -d`.

The login is stored in the `claude-config` Docker volume, so it survives restarts.

## Talking to Kaira

| Mode (settings) | How |
|---|---|
| Wake word (default) | Say **"Hey Jarvis"**, then your question. Kaira keeps listening for 6 s after replying, so you can follow up without the wake word. |
| Always | Kaira replies to any speech it hears. |
| Push to talk | Hold **Space** or the **Hold to talk** button. Works in every mode. |

- **Interrupt:** start talking while Kaira speaks, or click **Stop**.
- **Type:** use the box under the conversation.
- **New chat:** starts a fresh Claude session and reloads persona and memory.
- **Reminders with a time** ("wake me in 5 minutes", "remind me at 7 pm") chime, show a banner with
  **Done / Snooze 10 min**, and are spoken out loud when due. They only fire while a dashboard tab is open.
  Anything that came due while it was closed is announced as a missed reminder when you reopen it (up to 12 h late).
  If the tab is in the background, you also get a system notification (the browser asks once).
  Times are to the minute, so "in 30 seconds" fires within about a minute.

Try saying: "What's the weather tomorrow?", "Remind me to call Mom at 7 pm", "Remember that I prefer Celsius",
"How busy is the system?", "Search the web for today's cricket score".

## Customizing

| What | Where |
|---|---|
| Personality and rules | `workspace/CLAUDE.md` (click New chat after editing) |
| Long-term memory | `workspace/memory.md` (Kaira adds to it, and you can edit it) |
| Voice, speed, model, city, mode | Settings (gear icon) |
| Speech model, CPU threads, port, time zone | `.env` (copy from `.env.example`, then run `docker compose up -d --build`) |
| Tools | `backend/tools.py` |

Claude can only use Kaira's tools plus web search and fetch. Shell, file and edit tools are blocked, so a misheard
command can't touch your machine.

## Testing without a mic

```bash
docker compose cp backend/tests/e2e.py backend:/tmp/e2e.py
```
```bash
docker compose exec -T backend python /tmp/e2e.py "what is two plus two"
```

The test synthesizes "Hey Jarvis" plus your question, streams it in like a mic would, and prints every event
with timings. Use `--text "hello"` to skip audio, or `--mode handsfree` to skip the wake word.

## Useful commands

```bash
docker compose logs -f backend
```
```bash
docker compose down
```

`docker compose down -v` also deletes the volumes: your Claude login, settings, history and reminders.

## Notes

- System stats describe the Docker VM, not Windows itself.
- Everything runs on the CPU. If replies feel slow, set `WHISPER_MODEL=base.en` and pick Haiku.
- The dashboard only listens on `127.0.0.1`. Phone access over your network would need HTTPS for the mic.
- A custom "Hey Kaira" wake word needs a trained openWakeWord model. Put it in the image and set `KAIRA_WAKE_WORD`.
