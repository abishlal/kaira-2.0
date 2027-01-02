# Kaira

A small pet that lives on your screen. You talk to her, she answers out loud, and her face shows how she feels. She remembers a few things
about you, and she passes on to **Friday** what is about your home server. That's all she does: no reminders, no notes, no mail, no web.

Everything runs in Docker. Her ears and her voice are free models that run on your computer. She thinks with Claude, through the Claude
Code CLI and your Claude subscription, so there is no bill per question.

```
her page (or another client) ──WebSocket──▶ backend: Kaira ──HTTP──▶ models: speech
                                              │ a socket file
Telegram ◀──your Yes──▶ desk: the rules, no AI ◀── Friday, a Claude with no other way out
                                              │ two socket files
                                        your server
```

## 1. Start

1. Download [silero_vad.onnx](https://github.com/dscripka/openWakeWord/releases/download/v0.5.1/silero_vad.onnx) (1.8 MB, it notices when
   someone talks) into `backend/vad/`.
2. Copy `.env.example` to `.env`.
3. Start her. The first time takes a while, because it downloads the speech models:

```bash
docker compose up -d --build
```

Then log in to Claude, once. She has her own Claude Code, so she needs her own login. Either type `/login` in there and follow the link:

```bash
docker compose exec -it backend claude
```

or run `claude setup-token` on your computer, put the token into `.env` as `CLAUDE_CODE_OAUTH_TOKEN`, and start her again.

Open http://localhost:8765 and press **New chat**, then **Talk**. The browser asks for the microphone.

## 2. Talking to her

- Press **Talk** or **Space** and ask. When you're done, stop talking, or press again. After her answer she listens for 6 more seconds, and
  then the microphone goes off. There is no wake word. You can also write.
- **Interrupt** her by talking, with **Talk** or with **Stop**.
- **Her memory** holds 60 short lines. Tell her "remember that I like tea" or "forget that". Under **Memory** you can delete a line or all of
  them. She refuses passwords, codes and card numbers. If the memory is full, she asks which line may go.
- **New chat** clears the conversation, but not her memory. The last 200 lines of a conversation are kept.
- **Click or stroke her.** She likes it.
- Her character is in `workspace/CLAUDE.md`. Change what you like, and press **New chat**.

Her program picks the first mood that fits. What the page sees by itself comes before that: out of reach, listening, thinking, speaking.

| Mood | When |
|---|---|
| `unwell` | Claude can't be reached |
| `petted` | you touched her, for 3 seconds |
| `worried` | Friday sees a problem on the server |
| `asking` | a question waits for your Yes on Telegram |
| `happy` | a job went well or a problem is over, for a minute |
| `curious` | Friday is working |
| `asleep` | nobody did anything for 10 minutes, or for 2 minutes between 23:00 and 7:00 |
| `awake` | everything else |

If your device asks for less motion, she only changes her look and doesn't move. In Windows that's **Settings, Accessibility, Visual effects,
Animation effects**.

## 3. Friday, and your Yes on Telegram

Friday looks after a home server. Ask Kaira "how is the server?", or just say what you want: "the start page is slow, do something about it". Friday
looks at what is wrong, makes a plan, and asks you once for all of it. It runs in a container of its own and can only ask the **desk**. The desk is a small program without any AI. It asks the server, and before every change it asks you on Telegram, with
**Yes**, **No** and **Change it or ask**.

- **Only the button counts, and only from your Telegram account.** Kaira, Friday or a spoken yes can't approve anything.
- **One Yes is for exactly what stands on the card, once.** That can be one change, or a plan with up to eight steps, also for later ("tonight at 11,
  and on again at 8"). If a detail changed since you were asked, the desk asks again. A question runs out after 30 minutes, and a risky one needs a
  second press.
- **Want it different?** Press "Change it or ask" and write it: "leave Imagio out", or "how long will that take?". You get a new plan or an answer.
- The desk does the steps one after the other, and checks before each one that things are still as you saw them (`desk/plans.py`). If one goes wrong,
  the rest doesn't begin: Friday looks again, and asks you again if something else can help.
- Every step is saved before it happens. After a power cut, the desk checks what is really true and never just repeats. What hadn't begun, doesn't.
- You can write to Kaira on Telegram as well. It's the same conversation. If you ask for a report or a list there, you get Friday's whole text.
- `/jobs` shows what Friday does, `/stop` stops it at once, and `/go` lets it work again.

**It learns what you want** (`desk/memory.py`). Say "no updates during the week", "the quiz app is for my nephew", or "my shop is Greenleaf", and
Friday goes by it from then on. It also learns from your No, from what you change in a plan, and from what helped and what didn't.

- You see each new line on Telegram, with **Undo**. "What has Friday learned about me?" shows them all, and "forget number 2" removes one.
- What you want only comes from your own words, and the desk checks that. Friday can't keep anything right after it read an app's messages.
- It has room for 60 lines. No line can replace your Yes or open something that is off limits, and passwords are never kept.

**It keeps watch, too** (`desk/watch.py`): every 15 minutes, with plain rules and no Claude. These things count as trouble:

- an app stops, is unhealthy, keeps restarting or is gone
- a disk is more than 90, 95 or 98 percent full, or is gone, or less than half a gigabyte of memory is free
- the server is hotter than 85 degrees
- someone logs in over SSH from a new place, a new port is open to your network, or many logins fail, over SSH or at an app such as a password manager
- one of your websites can't be reached from outside. You hear whether it's the app or the tunnel, and when your internet at home was off, you
  hear that instead, once it's back
- there's no good backup from last night, or the server gives no answer for an hour

A problem only counts if a second look a few minutes later still shows it. **What to make of it is up to Friday.** It looks for the reason first, as
far as it has to, and then you get one message: what is wrong, why, and, if something on its list can help, a question with a button. What came
up together comes together. You hear once more when it's fine again, and if that happens before you answered, the question closes.

- Something serious, such as a nearly full disk or a login from a new place, is told at once, and the reason follows.
- What isn't serious and begins at night waits until 8. If it's over by then, you find it only in the weekly report.
- If Friday isn't there, can't reach Claude or needs more than five minutes, you get the plain warning. So you hear of each problem in any case.

**What comes once a week is up to it, too.** You can say "send me the report on Friday evening", "shorter, please" or "no more update messages".

- **Saturday at 12: newer versions** (`desk/updates.py`). Friday reads what their makers write, and decides what is worth it for you: it asks for
  one plan, tells you about something that needs more thought, or keeps quiet. A No is about this version, so you hear of the next one. If
  Friday can't be reached, the desk asks by itself: two a week at most, and only for versions that were the newest for five days.
- **Sunday at 9: the report** about the week: what went wrong, what is new, gone or has another version, and how fast the disks fill up.
- **Sunday at 9: your own images** (`desk/images.py`), see below. Friday picks what is worth your time.

"Put Imagio back to the version from before" works after an update. The question says from when the database is, because what came after is
lost. "Clean up what the updates left behind" deletes the old versions and database copies of one app, after two presses.

**A second opinion about your own images**, also when you ask "what could be better about my Docker images?". The desk reads what Docker Hub
tells about each one and never downloads it. It looks for these things:

- a password or key that is built in. You hear the name of the setting, never what it is, and this is always told
- a newer image on Docker Hub than your server runs
- no version numbers, so there's no way back
- an image that is older than half a year, very big, runs as administrator, or has no health check

Each one comes with a text that you can give to Claude, which then repairs it with you. You hear of each thing once, and "that's fine as it is"
makes it quiet for good. For this, your account on Docker Hub has to stand on the server's list, as `"mine": ["your-name"]`. If some images are
private, make a key on Docker Hub that may only read, and type it in here:

```bash
docker compose exec -it desk python connect_hub.py
```

You can also ask what was wrong or changed during the last month, and when.

**A second server, if you have one** that is mostly off, for example with Jellyfin on it. "I want to watch a movie" or "turn on the second server"
wakes it after your Yes, and it stays on until you say that it may go off.

- On the question, you can press **Always allow**. From then on, it's turned on without asking, and the message has a button to take that back. Nothing
  else can be allowed that way: everything else needs your Yes each time.
- If somebody is watching, turning it off takes two presses. While a backup runs there, it can't be turned off at all.
- Late in the evening, you are told if the nightly backup will switch it off in the middle of your movie. Nothing is changed about the backup.

**A movie from a link.** Send Kaira a direct link to a movie file, with its name. After your Yes, it's loaded into Jellyfin on the second server:

- **What is behind the link** is looked at before you are asked. A web page, a program or a packed file is refused, whatever its name says, and so is
  every address inside your own network. Torrents don't work.
- **Loading** happens on the second server, in a closed box that can't reach your backups. The program looks there whether it's really a movie with
  picture and sound and whether its end is there, and makes a new file that holds only the picture, the sound and the subtitles, with their languages.
  The file from the internet is deleted.
- **When it's ready,** you are asked whether the second server should stay on or go off. Less than 40 minutes long? Then you are asked first whether you
  want it at all.
- **"Stop loading it"** stops at once and deletes what is there. If the line breaks, the server goes off or the movie disk
  doesn't answer, it goes on from there when you ask again.
- **The link itself** stays with the desk. Kaira, Friday and Claude only see a number, the site and the file's name, so a key inside the link never gets
  any further. It's deleted when the movie is there, or after a week.

**Try it first.** With the real Kaira running, this starts a second one with a pretend server and a pretend Telegram. Nothing of it is real:

```bash
bash server/pretend/start.sh
```
```bash
docker compose -f trial/docker-compose.yml up -d --build
```

Kaira is then at http://localhost:8766 and the pretend Telegram at http://localhost:8767.

**For your own server,** the two socket files `eyes.sock` and `hands.sock` have to be in one folder there:

1. **The eyes** are a script that you write for your server. It gets one line, `overview`, `usage`, `logs <container>`, `search
   <container> <hours> <text>`, `setup <container>`, `backup`, `updates`, `security`, `starts`, `images`, `logins` or `space`, answers in plain text and changes nothing. `server/pretend/eyes.py` is an example, and its form is what the watch can read.
2. **The hands** are `server/hands.py`. They restart, stop, start or update one app, and know nothing else. Without them, Friday can only look.
   They may restart, stop and start every app, except the way in from outside, the logins, Portainer, Kaira, the backup and a database alone. Your
   own words in `"never"` add to that. With `"changes_only": ["site"]`, only the apps named there can be changed, and with an empty list none at all,
   also no new one: that's a good way to begin. For updates, an app has to stand on a list that only an administrator can change
   (`server/pretend/apps.json` is an example). They need Portainer, and
   its key stays with them. An update goes from one exact version to another. The app's database is copied first, and if the new version
   doesn't work, the old one comes back by itself with its data. Nothing changes while the nightly backup runs.
   For the key, make a second user in Portainer without administrator rights, who may only use the apps that Friday may update. With such a
   key, nobody can change the others. `{"do": "ready"}` tells for each app whether an update would work, and changes nothing.
   For the look at your websites, put their addresses there, too: `"sites": [{"name": "Photos", "address": "https://photos.example.org",
   "container": "imagio_server"}]`, and the container of your tunnel as `"tunnel": "cloudflared"`. The desk asks for each page every 15 minutes, like a
   visitor who isn't logged in.
3. systemd can start both for each question. `server/pretend/serve.py` shows what is needed.
4. For a second server, `server/gate.py` runs on the first one behind a third socket, `second.sock`. It wakes the second one over the network, and asks
   `server/second.py` there over SSH, with a key that can start only that program. What can't be interrupted, such as a backup, is decided there.
   Both have a list that only an administrator can change: `server/pretend/gate.json` and `server/pretend/second.json` are examples. Movies are
   loaded there by `server/movie.py` (with `server/link.py` beside it, and ffmpeg), as a user of its own that systemd keeps away from everything else. Give Friday a folder
   of its own inside the movies and no rights to the others. Allow the loader only IPv4, because with IPv6 the things in a home often have public
   addresses, too. If the movies are on a USB disk, put a speed limit on a systemd slice, so that it counts for all loaders together. Then set
   `SECOND_SERVER=yes` in `.env`.
5. Set `COMPOSE_PROFILES=friday` and `SERVER_SOCKETS` in `.env`, and start Kaira again. Notes about your server can go into `data/knowledge/` as
   `.md` files. Git ignores that folder.
6. In Telegram, open **@BotFather**, send `/newbot` and pick a name. Run this in your own terminal, paste the key there, and send your bot the
   number that it shows. The key stays with the desk:

```bash
docker compose exec -it desk python connect.py
```

Your Telegram account can approve changes from then on, so turn on two-step verification and a passcode lock there.

## 4. Another client

Her page is only one way to show her. An app or a little robot can do the same: her program decides what she says and how she feels, and a client
only shows it. `backend/tests/another_client.py` is the smallest one:

```bash
docker compose exec -T backend python tests/another_client.py "hello, how are you?"
```

**The connection** is one WebSocket at `/ws`. Text messages are JSON with a `type`. Binary messages are sound:

- **your voice, to her:** 16,000 samples a second, one channel, 16-bit whole numbers, little-endian. Her page sends 80 ms (2560 bytes) at a time
- **her voice, to you:** the same with 24,000 samples a second, in pieces of up to 0.2 s

**From the client.** All of them can be left out.

| Message | Meaning |
|---|---|
| `{"type": "text", "text": "…"}` | the user wrote something |
| `{"type": "talk", "on": true}` | the user wants to talk. From here on, send sound until `mic_off`. `false` = the question is complete |
| `{"type": "cancel"}` | stop answering |
| `{"type": "reset"}` | a new chat |
| `{"type": "touch"}` | somebody touched her |
| `{"type": "visible", "value": false}` | nobody sees this client now. How a job went is then told on Telegram |
| `{"type": "playback_started"}`, `{"type": "playback_done"}` | her voice began to play, and is over. Without the second one she waits for as long as her voice takes, and 3 seconds more |

**From Kaira.** First comes `hello`, then `speech`, the two widgets and `mood`, and after that whatever is new. Leave out what you don't know.

| Message | Meaning |
|---|---|
| `hello` | `settings`, `history` (the last 40 lines, each with `id`, `ts`, `role`, `text`), `claude`, `audio_rate` |
| `mood` | `value`: one of the eight words from section 2. Only sent when it changes |
| `state` | `value`: `idle`, `listening`, `thinking` or `speaking` |
| `transcript` | `id`, `role` (`user` or `assistant`), `text`, `final`. The same `id` comes again with more text. `interrupted`: she was cut off. Complete lines go to all clients, so one that lost its connection has them when it's back |
| `tool` | `name`, and `label` to show, such as "Asking Friday" |
| `audio_end` | all of her voice for this answer was sent |
| `interrupt` | stop playing her voice now |
| `mic_off` | the conversation is over, so switch the microphone off |
| `speech` | `ok`: can she hear and speak? `voices` |
| `claude` | `ready`, `error`, `model` |
| `settings` | `settings`: `user_name`, `voice`, `speed`, `barge_in` |
| `widget` with `name: memory` | `data`: `{"facts": [{"id": 1, "text": "…"}], "most": 60}` |
| `widget` with `name: friday` | `data`: `{"here", "acts", "telegram", "stopped", "troubles": ["…"], "jobs": [{"id", "text", "state", "answer", "question"}]}`, or `null` without Friday |
| `cleared` | a new chat began |
| `error` | `message` for the user |

**Addresses:** `GET /api/health`, `GET` and `PATCH /api/settings`, `GET /api/memory`, `DELETE /api/memory/{number}`, `DELETE /api/memory` (all of it).

A browser is only let in from her own page's address, so that other websites can't listen in. A program that sends no `Origin` is let in. There's no
password: whoever reaches her port can talk to her.

## 5. How it's built, and the tests

| Folder | What's in it |
|---|---|
| `backend/` | Kaira. `session.py` is one conversation on a client, `chat.py` the one on Telegram, `brain.py` talks to Claude, `tools.py` holds her five tools, `mood.py` her moods, `desk.py` asks the desk, `db.py` is the storage |
| `dashboard/` | Her page. `Face.tsx` draws her, `kaira.ts` is the connection, `audio.ts` the microphone and the speaker |
| `workspace/` | `CLAUDE.md`, her character |
| `models/` | Speech: Parakeet listens, Piper speaks |
| `desk/` | The rules without AI: `core.py` for jobs and approvals, `bot.py` for Telegram, `server.py` looks, `acting.py` changes, `watch.py` keeps watch |
| `agents/` | Friday: `agent.toml` says what it may look at and ask for, `instructions.md` and `acting.md` are for its Claude, `runner.py` runs it |
| `server/` | What runs on the server itself, and a pretend server |
| `trial/` | A second Kaira for trying things out |

She has no tools but her five: remember, forget, ask Friday, look at Friday's jobs, stop one. Claude's own tools for files, commands and the
web are off, so a misheard sentence can't touch your computer.

The tests use a pretend Claude and a pretend Telegram, so they need no login. The desk's also stop the real program at every step, like a power cut:

```bash
docker build -f backend/Dockerfile --target test -t kaira-test . && docker run --rm kaira-test
```
```bash
docker build -f desk/Dockerfile --target test -t desk-test . && docker run --rm desk-test
```
```bash
docker run --rm -v ./models:/app:ro kaira-models python -m unittest test_server
```

This asks the real one out loud, without a microphone, and prints every message with its time:

```bash
docker compose exec -T backend python tests/e2e.py "what is two plus two"
```

## 6. Good to know

- **On your phone:** put both devices on the same Tailscale account, run `tailscale serve --bg http://127.0.0.1:8765`, and add the `https://….ts.net`
  address to `KAIRA_ALLOWED_ORIGINS` in `.env`. The browser's menu can install her as an app. Don't use Tailscale Funnel, because she has no password.
- **Her database** (memory, conversation, settings) is copied once a day to `/data/backups` in the volume `kaira-data`, and the last 3 copies are kept.
  `docker compose down -v` deletes all of it, and her Claude login.
- **If she is slow,** look at the times with `docker compose logs backend | grep turn`. `heard … ms` is the whole wait after your question. If all of
  them are long, the computer is probably short of memory.
- **An older Kaira's database** opens as it is. Its reminders, notes and apps stay in there, unused.
- She hears with NVIDIA's [Parakeet TDT 0.6B v2](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v2), English only, in the
  [ONNX version by istupakov](https://huggingface.co/istupakov/parakeet-tdt-0.6b-v2-onnx), licence CC-BY-4.0. It needs about 1 GB of memory.
- She does no work while nobody talks. Each new chat starts with one tiny warm-up message to Claude.
