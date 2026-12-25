"""One dashboard connection: audio in -> wake word / VAD -> STT -> Claude -> TTS -> audio out.

States: idle -> listening -> thinking -> speaking -> idle.
Barge-in: speech detected while thinking/speaking cancels the reply and starts listening.
"""

import asyncio
import itertools
import logging
import time
from collections import deque
from typing import TYPE_CHECKING

import numpy as np
from fastapi import WebSocket

import briefing
from config import get_settings
from listening import FRAME, VoiceActivity, WakeWord
from speech import SentenceSplitter, clean_for_speech, sounds_finished

if TYPE_CHECKING:
    from main import Context

log = logging.getLogger("kaira.session")
_SESSION_IDS = itertools.count(1)

FRAME_S = FRAME / 16000           # 0.08 s
EARLY_STT = 2                     # 0.16 s of silence: start transcribing already, in case the user is done
EARLY_STT_MAX = 16000 * 10        # ...but not for longer recordings: a wasted transcription would hold up the real one
FAINT_SPEECH = 0.25               # too quiet to count as speech, but it may still be a softly spoken last word
QUICK_END = 6                     # 0.48 s of silence ends a turn if the transcript is in and sounds finished
END_SILENCE = 9                   # 0.72 s of silence ends a turn regardless
START_SPEECH = 2                  # frames of speech to start listening in hands-free mode
BARGE_FRAMES = 4                  # 0.32 s of confident speech interrupts Kaira
NO_SPEECH_TIMEOUT = int(5 / FRAME_S)
MAX_UTTERANCE = int(30 / FRAME_S)
PTT_MAX = int(60 / FRAME_S)
FOLLOW_UP_S = 6.0                 # after a reply in wake mode, listen without the wake word
PREROLL = 5                       # 0.4 s kept before speech starts
TTS_RATE = 24000
AUDIO_CHUNK = TTS_RATE * 2 // 5   # send speech in 0.2 s pieces, so a phone can start playing before all of it is there
RESUME_MAX = 16000 * 20           # longest unanswered audio to keep when the user carries on talking


class Session:
    def __init__(self, ws: WebSocket, ctx: "Context"):
        self.ws, self.ctx = ws, ctx
        self.state = "idle"
        self.vad = VoiceActivity()
        self.wake = ctx.make_wake_word()
        self._send_lock = asyncio.Lock()
        self._pending = bytearray()
        self._preroll: deque[np.ndarray] = deque(maxlen=PREROLL)
        self._utt: list[np.ndarray] = []
        self._listening: str | None = None   # reason: wake | handsfree | followup | ptt | barge
        self._heard = False
        self._silence = 0
        self._listen_frames = 0
        self._speech_run = 0
        self._follow_up_until = 0.0
        self._early: asyncio.Task | None = None       # transcription started during a pause
        self._unanswered: np.ndarray | None = None    # the question being worked on, until Kaira answers or acts
        self._ended_by_pause = False                  # ...and it ended with silence, not by releasing the talk button
        self._speech_end: float | None = None         # when the user stopped talking (for timing)
        self._task: asyncio.Task | None = None
        self._playback_done = asyncio.Event()
        self._turn = 0
        self.closed = False
        self.connected_at = time.monotonic()
        self.sid = next(_SESSION_IDS)

    # ---------- things Kaira says on its own ----------
    async def _wait_until_free(self, max_wait: float) -> bool:
        """Wait until Kaira isn't listening, thinking or speaking. False if the dashboard closed or time ran out."""
        deadline = time.monotonic() + max_wait
        while self.state != "idle" or self._listening or (self._task and not self._task.done()):
            if self.closed or time.monotonic() > deadline:
                return False
            await asyncio.sleep(0.5)
        return not self.closed

    async def announce(self, text: str, max_wait: float = 120) -> bool:
        """Speak `text` once Kaira is free. Returns False if it never got a turn."""
        if not await self._wait_until_free(max_wait):
            return False
        self._task = asyncio.create_task(self._announce(text))
        return True

    async def briefing(self, max_wait: float = 300) -> bool:
        """Give the morning briefing (Claude words it from fresh data) once Kaira is free."""
        if not await self._wait_until_free(max_wait):
            return False
        data = await briefing.gather(self.ctx.db, get_settings()["city"])
        self._task = asyncio.create_task(self._run_turn(text=briefing.prompt(data), internal=True))
        return True

    async def _announce(self, text: str) -> None:
        s = get_settings()
        self._speech_end = None
        try:
            pcm = await self.ctx.speech.tts(clean_for_speech(text), s["voice"], s["speed"])
        except Exception as e:
            await self.send({"type": "error", "message": f"Couldn't speak the reminder: {e}"})
            return
        await self.set_state("speaking")
        self._playback_done.clear()
        await self.send_audio(pcm)
        await self.send({"type": "audio_end"})
        try:
            await asyncio.wait_for(self._playback_done.wait(), timeout=len(pcm) / 2 / TTS_RATE + 4)
        except asyncio.TimeoutError:
            pass
        await self.set_state("idle")

    # ---------- sending ----------
    async def send(self, msg: dict) -> None:
        if self.closed:
            return
        async with self._send_lock:
            try:
                await self.ws.send_json(msg)
            except Exception:
                self.closed = True

    async def send_audio(self, pcm: bytes) -> None:
        if self.closed:
            return
        for i in range(0, len(pcm), AUDIO_CHUNK):
            async with self._send_lock:
                try:
                    await self.ws.send_bytes(pcm[i:i + AUDIO_CHUNK])
                except Exception:
                    self.closed = True
                    return

    async def set_state(self, state: str) -> None:
        if state != self.state:
            self.state = state
            await self.send({"type": "state", "value": state})

    # ---------- incoming ----------
    async def on_audio(self, data: bytes) -> None:
        self._pending.extend(data)
        while len(self._pending) >= FRAME * 2:
            frame = np.frombuffer(bytes(self._pending[: FRAME * 2]), dtype=np.int16)
            del self._pending[: FRAME * 2]
            await self._on_frame(frame)

    async def on_message(self, msg: dict) -> None:
        kind = msg.get("type")
        if kind == "text":
            text = str(msg.get("text", "")).strip()
            if text:
                await self.barge_in(listen=False)
                self._task = asyncio.create_task(self._run_turn(text=text))
        elif kind == "ptt":
            if msg.get("down"):
                await self.barge_in(listen=False)
                await self._start_listening("ptt")
            elif self._listening == "ptt":
                await self._finish_listening()
        elif kind == "cancel":
            await self.barge_in(listen=False)
        elif kind == "playback_started":
            if self._speech_end is not None:
                ms = int((time.perf_counter() - self._speech_end) * 1000)
                log.info("turn %s.%s heard %d ms after the user stopped talking", self.sid, self._turn, ms)
                self._speech_end = None
        elif kind == "playback_done":
            self._playback_done.set()
        elif kind == "alert_ack":
            try:
                await self.ctx.hub.ack_alert(int(msg.get("id")))
            except (TypeError, ValueError):
                pass
        elif kind == "reset":
            await self.barge_in(listen=False)
            await self.ctx.brain.reset()
            self.ctx.db.clear_messages()
            await self.send({"type": "cleared"})
            await self.ctx.hub.broadcast_claude()

    # ---------- listening ----------
    async def _on_frame(self, frame: np.ndarray) -> None:
        s = get_settings()
        prob = self.vad.prob(frame)
        speech = prob > 0.5

        if self._listening:
            self._utt.append(frame)
            self._listen_frames += 1
            if self._listening == "ptt":
                if self._listen_frames >= PTT_MAX:
                    await self._finish_listening()
                return
            if speech:
                self._heard, self._silence = True, 0
                self._drop_early_stt()  # not done yet, so that transcript is incomplete
            elif self._heard:
                self._silence += 1
                if prob > FAINT_SPEECH:
                    self._drop_early_stt()  # it would miss a quiet last word
                elif self._early is None and self._silence >= EARLY_STT:
                    self._start_early_stt()
            if self._turn_over() or self._listen_frames >= MAX_UTTERANCE:
                await self._finish_listening()
            elif not self._heard and self._listen_frames >= NO_SPEECH_TIMEOUT:
                await self._stop_listening()
            return

        if self.state in ("thinking", "speaking"):
            self._preroll.append(frame)
            if s["barge_in"]:
                # Nothing is playing yet that the mic could pick up, so a short "at two" is enough to carry on.
                carry_on = self.state == "thinking" and self._unanswered is not None and self._ended_by_pause
                level, frames = (0.5, START_SPEECH) if carry_on else (0.75, BARGE_FRAMES)
                self._speech_run = self._speech_run + 1 if prob > level else 0
                if self._speech_run >= frames:
                    await self.barge_in(listen=True)
            return

        mode = s["mode"]
        if mode == "handsfree" or (mode == "wake" and time.monotonic() < self._follow_up_until):
            self._speech_run = self._speech_run + 1 if speech else 0
            if self._speech_run >= START_SPEECH:
                await self._start_listening("handsfree" if mode == "handsfree" else "followup", preroll=True)
                self._utt.append(frame)
                self._heard = True
                return
        elif mode == "wake" and self.wake is not None:
            score = self.wake.score(frame)
            if score >= s["wake_threshold"]:
                self.wake.reset()
                await self.send({"type": "wake", "score": round(score, 2)})
                await self._start_listening("wake")
                return
        self._preroll.append(frame)

    def _start_early_stt(self) -> None:
        if sum(map(len, self._utt)) > EARLY_STT_MAX:
            return
        self._early = asyncio.create_task(self.ctx.speech.stt(np.concatenate(self._utt)))
        self._early.add_done_callback(lambda t: t.cancelled() or t.exception())  # a dropped one may fail quietly

    def _drop_early_stt(self) -> None:
        early, self._early = self._early, None
        if early:
            early.cancel()

    def _turn_over(self) -> bool:
        """Has the user finished? A complete sentence needs less silence than one that stops halfway."""
        if not self._heard or self._silence < QUICK_END:
            return False
        if self._silence >= END_SILENCE:
            return True
        if not get_settings()["barge_in"]:  # then the user can't carry on once the turn has ended
            return False
        early = self._early
        return (early is not None and early.done() and not early.cancelled() and early.exception() is None
                and sounds_finished(early.result()[0]))

    async def _start_listening(self, reason: str, preroll: bool = False) -> None:
        self.ctx.speech.warm_soon()  # while the user is still talking
        self._drop_early_stt()
        self._listening = reason
        self._utt = list(self._preroll) if preroll else []
        self._preroll.clear()
        self._heard = False
        self._silence = 0
        self._listen_frames = 0
        self._speech_run = 0
        self._follow_up_until = 0.0
        await self.set_state("listening")

    async def _stop_listening(self) -> None:
        self._drop_early_stt()
        self._listening = None
        self._utt = []
        await self.set_state("idle")

    async def _finish_listening(self) -> None:
        audio = np.concatenate(self._utt) if self._utt else np.zeros(0, dtype=np.int16)
        reason = self._listening
        early, self._early = self._early, None
        self._listening = None
        self._utt = []
        if len(audio) < 16000 * 0.3 or (reason != "ptt" and not self._heard):
            await self.set_state("idle")
            return
        self._unanswered = audio
        self._ended_by_pause = reason != "ptt"
        self._speech_end = time.perf_counter() - self._silence * FRAME_S
        await self.set_state("thinking")
        self._task = asyncio.create_task(self._run_turn(audio=audio, early=early))

    # ---------- interrupting ----------
    async def barge_in(self, listen: bool) -> None:
        task, self._task = self._task, None
        busy = task is not None and not task.done()
        # Talking again before Kaira answers or acts means the user had only paused, so the first part still counts.
        resumed, self._unanswered = self._unanswered if self.state == "thinking" else None, None
        self._speech_end = None
        if busy:
            task.cancel()
            await self.ctx.brain.interrupt()
            await self.send({"type": "interrupt"})
        self._speech_run = 0
        if listen:
            await self._start_listening("barge", preroll=True)
            self._heard = True
            if busy and resumed is not None and len(resumed) <= RESUME_MAX:
                self._utt.insert(0, resumed)
        elif busy:
            await self.set_state("idle")

    # ---------- one turn ----------
    async def _transcribe(self, audio: np.ndarray, early: asyncio.Task | None) -> tuple[str, int]:
        if early is not None:
            try:
                return await early
            except Exception as e:
                log.warning("early transcription failed, trying again: %s", e or type(e).__name__)
        return await self.ctx.speech.stt(audio)

    async def _run_turn(self, audio: np.ndarray | None = None, text: str | None = None,
                        internal: bool = False, early: asyncio.Task | None = None) -> None:
        """One question and answer. `internal`: Kaira's own prompt (the briefing), not shown or saved as a user message.
        `early`: the transcription of `audio`, if it was started while waiting for the user to finish."""
        self._turn += 1
        turn = f"{self.sid}.{self._turn}"
        log.info("turn %s started (%s)", turn, "voice" if audio is not None else "briefing" if internal else "typed")
        t0 = time.perf_counter()
        timings: dict[str, int] = {}
        spoken: list[str] = []
        reply_id = f"a{turn}-{int(time.time() * 1000)}"
        if audio is None:
            self._unanswered = self._speech_end = None
        try:
            await self.set_state("thinking")
            if audio is not None:
                if self._speech_end is not None:
                    timings["silence_ms"] = int((t0 - self._speech_end) * 1000)
                try:
                    text, timings["stt_ms"] = await self._transcribe(audio, early)
                    timings["stt_wait_ms"] = int((time.perf_counter() - t0) * 1000)
                except Exception as e:
                    await self.send({"type": "error", "message": f"Speech recognition failed: {e}"})
                    await self.set_state("idle")
                    return
                if not text:
                    await self.set_state("idle")
                    self._arm_follow_up()
                    return
            assert text is not None
            if not internal:
                self.ctx.db.add_message("user", text)
                await self.send({"type": "transcript", "id": f"u{reply_id}", "role": "user", "text": text,
                                 "final": True})

            sentences: asyncio.Queue = asyncio.Queue()
            audio_info = {"secs": 0.0, "first_at": None}
            tts = asyncio.create_task(self._speak_worker(sentences, audio_info, timings, t0))
            splitter = SentenceSplitter()
            full = ""
            t_brain = time.perf_counter()
            try:
                async for ev in self.ctx.brain.ask(text):
                    if ev["type"] == "text":
                        if "first_token_ms" not in timings and ev["text"].strip():
                            timings["first_token_ms"] = int((time.perf_counter() - t_brain) * 1000)
                        full += ev["text"]
                        for sentence in splitter.feed(ev["text"]):
                            spoken.append(sentence)
                            sentences.put_nowait(sentence)
                        await self.send({"type": "transcript", "id": reply_id, "role": "assistant",
                                         "text": full.strip(), "final": False})
                    elif ev["type"] == "tool":
                        timings["tools"] = timings.get("tools", 0) + 1
                        self._unanswered = None  # asking this again could do the same thing twice
                        await self.send({"type": "tool", "name": ev["name"], "label": ev["label"]})
                    elif ev["type"] == "error":
                        await self.send({"type": "error", "message": ev["message"]})
                        await self.ctx.hub.broadcast_claude()
                        if not full.strip():
                            msg = ev["message"].lower()
                            if ev.get("timeout"):
                                full = "Sorry, that took too long. Please ask me again."
                            elif "login" in msg:
                                full = "I'm not logged in to Claude yet. The dashboard shows how to fix that."
                            elif "still finishing" in msg:
                                full = "One moment, I'm still finishing the last answer."
                            else:
                                full = "Sorry, I couldn't reach Claude. Check the dashboard for details."
                            sentences.put_nowait(full)
                    elif ev["type"] == "done":
                        timings["brain_ms"] = int(ev.get("duration_ms") or 0)
                for sentence in splitter.flush():
                    sentences.put_nowait(sentence)
                sentences.put_nowait(None)
                await tts
            finally:
                if not tts.done():
                    tts.cancel()

            reply = " ".join(full.split())
            if reply:
                self.ctx.db.add_message("assistant", reply)
            await self.send({"type": "transcript", "id": reply_id, "role": "assistant", "text": full.strip(),
                             "final": True})
            timings["total_ms"] = int((time.perf_counter() - t0) * 1000)
            log.info("turn %s done: %s", turn, " ".join(f"{k}={v}" for k, v in timings.items()))
            await self.send({"type": "latency", **timings})
            await self.send({"type": "audio_end"})

            if audio_info["first_at"] is not None:
                remaining = audio_info["first_at"] + audio_info["secs"] - time.perf_counter()
                self._playback_done.clear()
                try:
                    await asyncio.wait_for(self._playback_done.wait(), timeout=max(remaining, 0) + 3)
                except asyncio.TimeoutError:
                    pass
            await self.set_state("idle")
            self._arm_follow_up()
        except asyncio.CancelledError:
            log.info("turn %s interrupted", turn)
            partial = " ".join(spoken)
            if partial:
                self.ctx.db.add_message("assistant", partial + " …")
            await self.send({"type": "transcript", "id": reply_id, "role": "assistant",
                             "text": (partial + " …") if partial else "…", "final": True, "interrupted": True})
            raise
        except Exception as e:
            log.exception("turn failed")
            await self.send({"type": "error", "message": str(e)})
            await self.set_state("idle")

    def _arm_follow_up(self) -> None:
        if get_settings()["mode"] == "wake":
            self._follow_up_until = time.monotonic() + FOLLOW_UP_S

    async def _speak_worker(self, q: asyncio.Queue, info: dict, timings: dict, t0: float) -> None:
        s = get_settings()
        while True:
            sentence = await q.get()
            if sentence is None:
                return
            text = clean_for_speech(sentence)
            if not any(c.isalnum() for c in text):
                continue
            try:
                pcm = await self.ctx.speech.tts(text, s["voice"], s["speed"])
            except Exception as e:
                await self.send({"type": "error", "message": f"Text-to-speech failed: {e}"})
                continue
            if info["first_at"] is None:
                info["first_at"] = time.perf_counter()
                timings["first_audio_ms"] = int((info["first_at"] - t0) * 1000)
                await self.set_state("speaking")
            info["secs"] += len(pcm) / 2 / TTS_RATE
            await self.send_audio(pcm)

    async def close(self) -> None:
        self.closed = True
        self._drop_early_stt()
        if self._task and not self._task.done():
            self._task.cancel()
            await self.ctx.brain.interrupt()
