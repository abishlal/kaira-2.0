# Kaira

A personal voice assistant. You talk, Kaira answers out loud, and a dashboard shows what's going on.
Everything runs in Docker. The speech models are free and run locally. The "brain" is Claude, through the
Claude Code CLI with your Claude subscription (no per-token API billing).

```
Browser dashboard  ──WebSocket──▶  backend container                 ──HTTP──▶  models container
 mic (16 kHz)                      wake word (openWakeWord)                     Whisper small.en (STT)
 orb, transcript, widgets          voice activity (Silero)                      Piper (TTS)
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
- **Pausing:** a sentence that sounds complete is answered after about half a second of silence, an unfinished one
  after 0.7 s (always 0.7 s if **Let me interrupt** is off in Settings). If you carry on before Kaira answers or
  starts using a tool, what you said first is kept.
- **Type:** use the box under the conversation.
- **New chat:** starts a fresh Claude session and reloads persona and memory. After a restart (not New chat),
  Kaira also gets your last 20 messages so it can pick up where you left off.
- **Memory** (brain icon in the header): everything Kaira remembers about you, grouped by category. Add, edit,
  recategorize or forget facts there, or just tell Kaira ("I moved to Bangalore", "forget that I like tea").
  Kaira updates an existing fact rather than piling up contradictions, and never saves things it read on the web.
- **Slow or stuck replies:** if Claude goes quiet for 45 s (or a turn passes 2 min), Kaira says so, starts a fresh
  Claude session with your recent context, and is ready for the next question.
- **Reminders with a time** ("wake me in 5 minutes", "remind me at 7 pm") chime, show a banner with
  **Done / Snooze 10 min**, and are spoken out loud when due. They only fire while a dashboard tab is open.
  Anything that came due while it was closed is announced as a missed reminder when you reopen it (up to 12 h late).
  If the tab is in the background, you also get a system notification (the browser asks once).
  A reminder only counts as delivered once the dashboard confirms it; otherwise the banner is resent every minute.
  Times are to the minute, so "in 30 seconds" fires within about a minute.
- **Repeating reminders:** "every day at 9 pm", "weekdays at 10", "every Monday and Thursday at 8",
  "on the 1st of every month". The list shows ↻ with the pattern and the next time. ✓ finishes just this
  occurrence (snoozing never shifts the series), the bin or "stop reminding me about…" ends it.
  If Kaira was off for days, it skips to the next time instead of replaying the missed ones.
- **Morning briefing:** weather, today's reminders and anything overdue, spoken at 07:30 by default.
  Change the time and days, or turn it off, in Settings, where **Play now** also tries it out. If no dashboard
  is open at that time, it plays when you open one later that morning (until noon), at most once a day.
  Say "good morning" or "what's on today?" for the same thing any time.

Try saying: "What's the weather tomorrow?", "Remind me to call Mom at 7 pm", "Remind me to take my tablets every
day at 9 pm", "Good morning", "Remember that I prefer Celsius",
"How busy is the system?", "Search the web for today's cricket score".

## Customizing

| What | Where |
|---|---|
| Personality and rules | `workspace/CLAUDE.md` (click New chat after editing) |
| Long-term memory | The **Memory** panel (stored in the database; the old `workspace/memory.md` was imported once and renamed to `memory.md.imported`) |
| Speaking speed, model, city, mode | Settings (gear icon) |
| Voice, speech model, CPU threads, port, time zone | `.env` (copy from `.env.example`, then run `docker compose up -d --build`) |
| Tools | `backend/tools.py` |

Claude can only use Kaira's tools plus web search and fetch. Shell, file and edit tools are blocked, so a misheard
command can't touch your machine.

## Tests

Automated tests (memory, reminders, time-outs and recovery, origin checks, backups, speech text handling) run in a
separate test image. They use a fake Claude, so they cost nothing and need no login or models:

```bash
docker build -f backend/Dockerfile --target test -t kaira-test .
```
```bash
docker run --rm kaira-test
```

The speech service has a few of its own, with fake models:

```bash
docker run --rm -v ./models:/app:ro kaira-models python -m unittest test_server
```

To try the real thing without a mic (this uses Claude and adds to your chat history):

```bash
docker compose exec -T backend python tests/e2e.py "what is two plus two"
```

It synthesizes "Hey Jarvis" plus your question, streams it in like a mic would, and prints every event
with timings. Use `--text "hello"` to skip audio, or `--mode handsfree` to skip the wake word.

## Safety and backups

- Only the dashboard itself can use Kaira's API and voice socket. Other websites open in your browser get
  `403` / a closed socket, so a random page can't listen in or change settings.
- The database (memory, reminders, history, settings) is backed up once a day into the `kaira-data` volume at
  `/data/backups`, keeping the last 7 days. To copy the backups out:
  `docker compose cp backend:/data/backups ./backups`

## Useful commands

```bash
docker compose logs -f backend
```
```bash
docker compose down
```

`docker compose down -v` also deletes the volumes: your Claude login, memory, settings, history, reminders
and the backups. Copy the backups out first.

## Notes

- System stats describe the Docker VM, not Windows itself.
- Everything runs on the CPU. If replies feel slow, look at the timings: `docker compose logs backend | grep turn`.
  `heard … ms` is the whole wait from the end of your question until the dashboard starts playing the answer.
  If every stage is slow, the PC is probably short of memory and Windows has moved the models to disk: close other
  programs. Otherwise pick Haiku, or set `WHISPER_MODEL=base.en`.
- While a dashboard is open, the speech models run briefly once a minute so they stay fast. Each new Claude session
  also starts with one tiny warm-up message.
- The dashboard only listens on `127.0.0.1`. To use it from your phone, put both devices on the same Tailscale
  account, run `tailscale serve --bg http://127.0.0.1:8765`, and add the `https://….ts.net` address to
  `KAIRA_ALLOWED_ORIGINS` in `.env` (keep the localhost entries). Don't use Tailscale Funnel: Kaira has no password.
- On a phone the dashboard has Talk and Today tabs, and Chrome's menu can install it as an app.
- A custom "Hey Kaira" wake word needs a trained openWakeWord model. Put it in the image and set `KAIRA_WAKE_WORD`.
