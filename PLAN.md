# Kaira: Build Plan

A personal voice assistant: talk to it, it answers out loud, and a dashboard shows what's happening.
Everything runs locally and free except the "brain", which uses your Claude subscription through Claude Code.

## Status (2026-11-06)

All six phases are built. **Change from the original plan:** everything runs in Docker instead of a host
Python venv. A `models` container runs Whisper and Kokoro. A `backend` container runs the pipeline, wake word, VAD,
tools and its own bundled Claude Code CLI, and it also serves the dashboard. Nothing is installed on Windows.
Phase 1's terminal mic loop became `backend/tests/e2e.py`, because Docker on Windows can't reach the sound card.
The browser is the mic and speaker. See README.md for how to run it.

Verified: the wake word fires on synthesized "Hey Jarvis" (score 0.77), Whisper transcribes in about 1 s,
TTS and playback work, real Claude replies and tools work, and the dashboard renders on desktop and phone.

**Hardening (2026-11-07), single user:** origin checks on the API and WebSocket; memory moved to a `facts` table
with categories, update/forget tools, a dashboard Memory panel, a block on saving web-sourced facts, and recent
context after restarts; Claude idle/turn time-outs with automatic session recovery; reminders resent until the
dashboard confirms them; settings in the database; daily backups (7 kept); pinned base images and model checksums;
33 automated tests in a `test` build stage. Multi-user accounts are deliberately left for later.

**Added (2026-11-07):** repeating reminders (daily, weekdays, weekends, chosen weekdays, monthly) and a
morning briefing (scheduled, catch-up until noon, "good morning" on request). 69 tests. Kept "Hey Jarvis" as
the wake word for now; options for "Hey Kaira" later: Whisper-based phrase matching (no training) or a
trained openWakeWord model. Storage stays SQLite; a hybrid with sqlite-vec comes if conversation or document
search is added.

## Your machine (checked 2026-11-06)

| Item | Found | Impact |
|---|---|---|
| OS | Windows 11 Pro | Everything below supports Windows |
| Python | 3.12.10 | Good for faster-whisper, kokoro-onnx, FastAPI |
| Node | 24.15 | Good for the React dashboard |
| Claude Code | 2.1.227, installed | The brain is ready |
| NVIDIA GPU | Not found | Speech models run on CPU, so we pick small, fast ones |

## Architecture

```
 Browser dashboard (React)                      Python backend (FastAPI)
 ┌─────────────────────────┐   WebSocket    ┌───────────────────────────────────┐
 │ Mic capture (16 kHz)    │ ─── audio ───▶ │ VAD (Silero): detects end of turn │
 │ Voice orb + transcript  │                │ STT: faster-whisper (CPU, int8)   │
 │ Widgets                 │ ◀── events ─── │ Brain: Claude Agent SDK session   │
 │ Audio playback          │ ◀── audio ──── │ TTS: Kokoro (ONNX, CPU)           │
 └─────────────────────────┘                │ Tools: MCP servers, SQLite memory │
                                            └───────────────────────────────────┘
```

**Why the browser owns the mic and speaker:** you get echo cancellation and noise suppression for free
from `getUserMedia`, the dashboard and the audio stay in sync, and later you can open it from your phone.

**Why the Agent SDK instead of `claude -p`:** `claude -p` starts a new process for every question,
which adds several seconds. The Python `claude-agent-sdk` drives the same Claude Code you already have
(same login, same subscription limits) but keeps one session open and streams the reply word by word.
We send each finished sentence to TTS right away, so Kaira starts speaking before Claude finishes writing.

## Tech choices

| Piece | Choice | Why | Fallback |
|---|---|---|---|
| Speech-to-text | faster-whisper `small.en`, int8 | Good with Indian English, about 1 s per sentence on CPU | `base.en` if too slow |
| Turn detection | Silero VAD | Knows when you stopped talking | Push-to-talk button |
| Brain | Claude Agent SDK, persistent session | Uses your subscription, has tools/MCP | `claude -p --continue` |
| Text-to-speech | Kokoro-82M via `kokoro-onnx` | Natural voice, fast on CPU | Piper |
| Wake word | openWakeWord | Free, local | Hotkey (Space) |
| Backend | FastAPI + WebSockets | Async, simple | none |
| Dashboard | React + Vite + TypeScript + Tailwind | Your stack | none |
| Memory | SQLite (history) + `CLAUDE.md` (persona and facts) | Plain, inspectable | none |

## Folder layout

```
kaira/
├── backend/
│   ├── main.py            # FastAPI app, WebSocket endpoint
│   ├── pipeline.py        # VAD → STT → brain → TTS orchestration, barge-in
│   ├── stt.py             # faster-whisper wrapper
│   ├── tts.py             # Kokoro wrapper, sentence chunking
│   ├── brain.py           # Claude Agent SDK session, streaming
│   ├── memory.py          # SQLite conversation log
│   ├── tools/             # Custom MCP tools (weather, system stats, reminders)
│   └── requirements.txt
├── workspace/
│   └── CLAUDE.md          # Kaira's persona, rules, and facts about you
├── dashboard/             # Vite + React app
│   └── src/
│       ├── audio/         # Mic worklet, playback queue
│       ├── components/    # Orb, Transcript, widgets
│       └── ws.ts          # WebSocket client
└── PLAN.md
```

`workspace/` is the folder the Claude session runs in. Keeping it separate means Kaira can't wander into your
other projects, and its `CLAUDE.md` defines its personality ("short spoken answers, no markdown, no bullet lists").

## WebSocket protocol

Binary frames carry audio (16 kHz mono PCM16 up, 24 kHz PCM16 down). JSON frames carry events:

| Direction | Event | Meaning |
|---|---|---|
| → backend | `{type:"start"}` / `{type:"stop"}` | Push-to-talk, or when the wake word fires |
| → backend | `{type:"text", text}` | Typed message (same pipeline, no STT) |
| ← dashboard | `{type:"state", value}` | `idle`, `listening`, `thinking`, `speaking` drives the orb |
| ← dashboard | `{type:"transcript", role, text, final}` | Live captions for you and Kaira |
| ← dashboard | `{type:"tool", name, status}` | "Checking weather…" chips |
| ← dashboard | `{type:"widget", name, data}` | Widget updates |
| ← dashboard | `{type:"interrupt"}` | Stop playback now (barge-in) |

## Phases

Each phase ends with something you can actually use.

### Phase 1: Voice loop in the terminal (1 evening)
- Install faster-whisper, kokoro-onnx, sounddevice, claude-agent-sdk.
- Script: press Enter, speak, it transcribes, asks Claude, speaks the answer.
- **Done when:** you ask "what's the capital of Japan" and hear the answer.
- Measure each step's time so we know where the delay is.

### Phase 2: Streaming backend (1–2 evenings)
- FastAPI WebSocket server; move the loop into `pipeline.py`.
- Silero VAD for end-of-speech, so no button is needed.
- Stream Claude's reply and speak it sentence by sentence.
- Keep one Agent SDK session alive so Kaira remembers the conversation.
- **Done when:** a test client can hold a back-and-forth with replies starting in about 2–3 s.

### Phase 3: Dashboard (2–3 evenings)
- Vite + React + Tailwind; mic capture via AudioWorklet; playback queue.
- Animated voice orb reacting to state and audio level (canvas or Three.js).
- Live transcript panel, text input box, push-to-talk on Space.
- **Done when:** you open `localhost:5173`, talk, and watch the orb and captions.

### Phase 4: Barge-in and polish (1 evening)
- If you start talking while Kaira speaks, stop playback and cancel the current reply.
- Filler sounds while thinking ("hmm") to mask latency, if needed.
- **Done when:** interrupting feels natural.

### Phase 5: Tools (ongoing, one at a time)
- Weather (Open-Meteo, free, no key), date/time, system stats (psutil).
- Reminders/notes stored in SQLite, shown as dashboard widgets.
- Google Calendar and Gmail through MCP servers, read-only at first.
- Allow only these tools in the Agent SDK session (no shell or file edits) so a misheard command can't do damage.
- **Done when:** "what's on my calendar tomorrow" works by voice.

### Phase 6: Wake word and memory (1–2 evenings)
- openWakeWord running on the incoming audio. Start with the built-in "hey jarvis" model;
  train a custom "Hey Kaira" model later with their training notebook.
- Long-term memory: Kaira saves facts you tell it ("remember I prefer Celsius") into `workspace/CLAUDE.md`.
- **Done when:** you say "Hey Kaira" from across the room and it wakes up.

### Later ideas
- Open the dashboard from your phone over your home network.
- Start the backend automatically when Windows boots.
- Optional "offline mode" using a local model through Ollama.

## Latency budget (CPU, rough)

| Step | Target |
|---|---|
| Silence detection after you stop | 0.5 s |
| Whisper `small.en` on a short sentence | 0.7–1.5 s |
| Claude first sentence (warm session) | 1–2 s |
| Kokoro first audio chunk | 0.3–0.5 s |
| **Total until Kaira starts talking** | **about 2.5–4.5 s** |

If this feels slow: drop to `base.en`, shorten the VAD silence window, and keep answers short via `CLAUDE.md`.

## Risks and how we handle them

| Risk | Mitigation |
|---|---|
| Whisper too slow on CPU | Smaller model; whisper.cpp; buy a GPU later |
| Subscription usage limits | Short answers, no needless tool calls, show usage on the dashboard |
| Kaira hears its own voice | Browser echo cancellation, and ignore mic input while speaking (until barge-in is tuned) |
| Claude replies with markdown/lists | Persona rules in `CLAUDE.md` plus stripping symbols before TTS |
| Misheard commands trigger tools | Read-only tools first; confirm anything that changes things |
| Terms of use | Personal use only; never expose it to other people as a service |

## Open questions

1. Voice: Kokoro has several English voices (American and British, male and female). Do you have a preference?
2. Should Kaira only run while the dashboard is open, or always be listening in the background?
3. Which tools matter most to you first: calendar, email, reminders, weather, or your home lab?
