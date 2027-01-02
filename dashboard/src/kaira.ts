import { useCallback, useEffect, useRef, useState } from "react";
import { Mic, Player } from "./audio";

/** What this page and Kaira's program say to each other is described in the README, under "Another client". */
export type KState = "idle" | "listening" | "thinking" | "speaking";
export type Mood = "unwell" | "petted" | "worried" | "asking" | "happy" | "curious" | "asleep" | "awake";
export type MicState = "off" | "starting" | "on";

export interface Msg {
  id: string;
  role: "user" | "assistant";
  text: string;
  final: boolean;
  interrupted?: boolean;
}

export interface Settings {
  user_name: string;
  voice: string;
  speed: number;
  barge_in: boolean;
}

export interface ClaudeStatus {
  ready: boolean;
  error: string | null;
  model: string;
}

/** Her small memory, and how many lines fit in. */
export interface Memory {
  facts: { id: number; text: string }[];
  most: number;
}

export interface FridayJob {
  id: number;
  text: string;
  state: "queued" | "running" | "waiting" | "finished" | "failed" | "stopped" | "unanswered";
  answer: string | null;
  question: string | null;
}

export interface FridayInfo {
  here: boolean;
  stopped: boolean;
  troubles: string[];
  jobs: FridayJob[];
}

/** A request whose error message can be shown to the user. */
async function request<T>(path: string, method: string, body?: object): Promise<T> {
  const r = await fetch(path, {
    method,
    headers: body && { "content-type": "application/json" },
    body: body && JSON.stringify(body),
  }).catch(() => {
    throw new Error("Kaira can't be reached.");
  });
  const answer = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof answer.detail === "string" ? answer.detail : "That didn't work.");
  return answer as T;
}

export const forget = (id: number) => request<object>(`/api/memory/${id}`, "DELETE");
export const forgetEverything = () => request<object>("/api/memory", "DELETE");

export function useKaira() {
  const [connected, setConnected] = useState<boolean | null>(null); // null = the first try is still going on
  const [state, setState] = useState<KState>("idle");
  const [mood, setMood] = useState<Mood>("awake");
  const [messages, setMessages] = useState<Msg[]>([]);
  const [settings, setSettings] = useState<Settings | null>(null);
  const [voices, setVoices] = useState<string[]>([]);
  const [claude, setClaude] = useState<ClaudeStatus | null>(null);
  const [speechOk, setSpeechOk] = useState(false);
  const [memory, setMemory] = useState<Memory>({ facts: [], most: 0 });
  const [friday, setFriday] = useState<FridayInfo | null>(null); // null = this Kaira was set up without Friday
  const [tool, setTool] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [micState, setMicState] = useState<MicState>("off");

  const ws = useRef<WebSocket | null>(null);
  const player = useRef(new Player());
  const mic = useRef<Mic | null>(null);
  const micStarting = useRef(false);

  const send = useCallback((msg: object) => {
    if (ws.current?.readyState === WebSocket.OPEN) ws.current.send(JSON.stringify(msg));
  }, []);

  useEffect(() => {
    player.current.onStarted = () => send({ type: "playback_started" }); // for the program's timing log
    player.current.onDrained = () => send({ type: "playback_done" });
  }, [send]);

  const stopMic = useCallback(() => {
    mic.current?.stop();
    mic.current = null;
    setMicState("off");
  }, []);

  // While nobody sees this page, Kaira tells how a job went on Telegram instead.
  useEffect(() => {
    const tell = () => send({ type: "visible", value: !document.hidden });
    document.addEventListener("visibilitychange", tell);
    return () => document.removeEventListener("visibilitychange", tell);
  }, [send]);

  useEffect(() => {
    let stopped = false;
    let retry: ReturnType<typeof setTimeout>;

    const upsert = (m: Msg) =>
      setMessages((prev) => {
        const i = prev.findIndex((p) => p.id === m.id);
        if (i === -1) return [...prev, m].slice(-200);
        const next = prev.slice();
        next[i] = m;
        return next;
      });

    const connect = () => {
      const proto = location.protocol === "https:" ? "wss" : "ws";
      const sock = new WebSocket(`${proto}://${location.host}/ws`);
      sock.binaryType = "arraybuffer";
      ws.current = sock;

      sock.onopen = () => {
        setConnected(true);
        setError(null);
        if (document.hidden) sock.send(JSON.stringify({ type: "visible", value: false }));
      };
      sock.onclose = () => {
        if (stopped) return;
        setConnected(false);
        setState("idle");
        setTool(null);
        player.current.stop();
        stopMic();
        retry = setTimeout(connect, 2000);
      };
      sock.onmessage = (ev) => {
        if (ev.data instanceof ArrayBuffer) {
          player.current.enqueue(ev.data);
          return;
        }
        const m = JSON.parse(ev.data as string);
        switch (m.type) {
          case "hello":
            setSettings(m.settings);
            setClaude(m.claude);
            setMessages(
              (m.history as { id: number; role: Msg["role"]; text: string }[])
                .map((h) => ({ id: `h${h.id}`, role: h.role, text: h.text, final: true })),
            );
            break;
          case "state":
            setState(m.value);
            if (m.value === "idle" || m.value === "listening") setTool(null);
            break;
          case "mood":
            setMood(m.value);
            break;
          case "transcript":
            upsert({ id: m.id, role: m.role, text: m.text, final: m.final, interrupted: m.interrupted });
            break;
          case "tool":
            setTool(m.label);
            break;
          case "speech":
            setSpeechOk(m.ok);
            setVoices(m.voices);
            break;
          case "mic_off": // this conversation is over
            stopMic();
            break;
          case "interrupt":
            player.current.stop();
            break;
          case "audio_end":
            player.current.markEnd();
            break;
          case "widget":
            if (m.name === "memory") setMemory(m.data);
            else if (m.name === "friday") setFriday(m.data);
            break;
          case "settings":
            setSettings(m.settings);
            break;
          case "claude":
            setClaude({ ready: m.ready, error: m.error, model: m.model });
            break;
          case "cleared":
            setMessages([]);
            break;
          case "error":
            setError(m.message);
            break;
        }
      };
    };

    connect();
    return () => {
      stopped = true;
      clearTimeout(retry);
      ws.current?.close();
    };
  }, [stopMic]);

  const startMic = useCallback(async (): Promise<boolean> => {
    const m = new Mic();
    micStarting.current = true;
    setMicState("starting");
    try {
      await m.start((pcm) => {
        if (ws.current?.readyState === WebSocket.OPEN) ws.current.send(pcm);
      });
      if (ws.current?.readyState !== WebSocket.OPEN) throw new Error("the connection to Kaira is gone.");
      mic.current = m;
      setMicState("on");
      return true;
    } catch (e) {
      m.stop();
      setMicState("off");
      setError(`Microphone unavailable: ${(e as Error).message}`);
      return false;
    } finally {
      micStarting.current = false;
    }
  }, []);

  const sendText = useCallback(
    (text: string) => {
      player.current.unlock();
      player.current.stop();
      send({ type: "text", text });
    },
    [send],
  );

  /** The Talk button: starts a question, or ends one without waiting for the pause. */
  const talk = useCallback(async () => {
    if (micStarting.current) return;
    player.current.unlock();
    if (state === "listening") {
      send({ type: "talk", on: false });
      return;
    }
    player.current.stop();
    if (mic.current || (await startMic())) send({ type: "talk", on: true });
  }, [send, startMic, state]);

  const cancel = useCallback(() => {
    player.current.stop();
    send({ type: "cancel" });
  }, [send]);

  const reset = useCallback(() => {
    player.current.stop();
    send({ type: "reset" });
  }, [send]);

  const touch = useCallback(() => send({ type: "touch" }), [send]);

  const updateSettings = useCallback(async (patch: Partial<Settings>) => {
    setSettings((s) => (s ? { ...s, ...patch } : s));
    try {
      setSettings(await request<Settings>("/api/settings", "PATCH", patch));
    } catch (e) {
      setError((e as Error).message);
    }
  }, []);

  const levels = useCallback(() => ({ mic: mic.current?.level ?? 0, out: player.current.level() }), []);

  return {
    connected, state, mood, messages, settings, voices, claude, speechOk, memory, friday, tool, error, micState,
    talk, sendText, cancel, reset, touch, updateSettings, levels,
    clearError: () => setError(null),
  };
}
