import { useCallback, useEffect, useRef, useState } from "react";
import { Mic, Player } from "./audio";

export type KState = "idle" | "listening" | "thinking" | "speaking";
export type Mode = "wake" | "handsfree" | "ptt";

export interface Msg {
  id: string;
  role: "user" | "assistant";
  text: string;
  final: boolean;
  interrupted?: boolean;
}

export interface Settings {
  mode: Mode;
  voice: string;
  speed: number;
  barge_in: boolean;
  city: string;
  model: "haiku" | "sonnet" | "opus";
  wake_threshold: number;
  user_name: string;
  briefing_enabled: boolean;
  briefing_time: string;
  briefing_days: number[];
}

export interface ClaudeStatus {
  ready: boolean;
  error: string | null;
  model: string;
}

export interface SystemStats {
  cpu: number;
  cores: number;
  mem_used_gb: number;
  mem_total_gb: number;
  mem_pct: number;
  disk_pct: number;
  uptime_h: number;
}

export interface WeatherDay {
  date: string;
  max: number;
  min: number;
  rain_chance: number;
  condition: string;
  code: number;
}

export interface Weather {
  place?: string;
  temp?: number;
  feels_like?: number;
  humidity?: number;
  wind_kmh?: number;
  condition?: string;
  code?: number;
  days?: WeatherDay[];
  error?: string;
}

export interface Reminder {
  id: number;
  text: string;
  due: string | null;
  done: number;
  repeat?: string | null;
  repeat_label?: string | null;
}

export interface Latency {
  stt_ms?: number;
  first_token_ms?: number;
  first_audio_ms?: number;
  brain_ms?: number;
  total_ms?: number;
}

export interface Fact {
  id: number;
  text: string;
  category: string;
  source: string;
  created: number;
  updated: number;
}

export interface Alert {
  id: number;
  text: string;
  due: string;
  late: boolean;
}

interface HistoryRow {
  id: number;
  role: "user" | "assistant";
  text: string;
}

/** Android only allows notifications through the service worker; desktop uses it too when it's there. */
async function notify(body: string, tag: string) {
  const options = { body, tag, icon: "/icon-192.png" };
  const reg = await navigator.serviceWorker?.getRegistration();
  if (reg?.active) await reg.showNotification("Kaira reminder", options);
  else new Notification("Kaira reminder", options);
}

export function useKaira() {
  const [connected, setConnected] = useState(false);
  const [state, setState] = useState<KState>("idle");
  const [messages, setMessages] = useState<Msg[]>([]);
  const [settings, setSettings] = useState<Settings | null>(null);
  const [voices, setVoices] = useState<string[]>([]);
  const [claude, setClaude] = useState<ClaudeStatus | null>(null);
  const [modelsOk, setModelsOk] = useState(false);
  const [wakeWord, setWakeWord] = useState("hey jarvis");
  const [wakeOk, setWakeOk] = useState(true);
  const [system, setSystem] = useState<SystemStats | null>(null);
  const [weather, setWeather] = useState<Weather | null>(null);
  const [reminders, setReminders] = useState<Reminder[]>([]);
  const [latency, setLatency] = useState<Latency[]>([]);
  const [tool, setTool] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [micOn, setMicOn] = useState(false);
  const [wakeFlash, setWakeFlash] = useState(0);
  const [alerts, setAlerts] = useState<Alert[]>([]);
  const [facts, setFacts] = useState<Fact[]>([]);

  const ws = useRef<WebSocket | null>(null);
  const player = useRef(new Player());
  const mic = useRef<Mic | null>(null);
  const alertIds = useRef(new Set<number>());

  const send = useCallback((msg: object) => {
    if (ws.current?.readyState === WebSocket.OPEN) ws.current.send(JSON.stringify(msg));
  }, []);

  useEffect(() => {
    player.current.onStarted = () => send({ type: "playback_started" }); // for the backend's timing log
    player.current.onDrained = () => send({ type: "playback_done" });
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
      };
      sock.onclose = () => {
        setConnected(false);
        setState("idle");
        player.current.stop();
        if (!stopped) retry = setTimeout(connect, 2000);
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
            setVoices(m.voices);
            setClaude(m.claude);
            setModelsOk(m.models);
            setWakeWord(m.wake_word);
            setWakeOk(m.wake_ok);
            setMessages(
              (m.history as HistoryRow[]).map((h) => ({ id: `h${h.id}`, role: h.role, text: h.text, final: true })),
            );
            break;
          case "state":
            setState(m.value);
            if (m.value === "idle" || m.value === "listening") setTool(null);
            break;
          case "transcript":
            upsert({ id: m.id, role: m.role, text: m.text, final: m.final, interrupted: m.interrupted });
            break;
          case "tool":
            setTool(m.label);
            break;
          case "wake":
            setWakeFlash(Date.now());
            break;
          case "interrupt":
            player.current.stop();
            break;
          case "audio_end":
            player.current.markEnd();
            break;
          case "latency":
            setLatency((prev) => [...prev, m as Latency].slice(-12));
            break;
          case "widget":
            if (m.name === "system") setSystem(m.data);
            else if (m.name === "weather") setWeather(m.data);
            else if (m.name === "reminders") setReminders(m.data);
            else if (m.name === "memory") setFacts(m.data);
            break;
          case "settings":
            setSettings(m.settings);
            break;
          case "claude":
            setClaude({ ready: m.ready, error: m.error, model: m.model });
            break;
          case "cleared":
            setMessages([]);
            setLatency([]);
            break;
          case "alert": {
            const a: Alert = { id: m.id, text: m.text, due: m.due, late: m.late };
            const isNew = !alertIds.current.has(a.id);
            alertIds.current.add(a.id);
            setAlerts((prev) => [...prev.filter((p) => p.id !== a.id), a]);
            // Tell the backend the alert reached the screen; until then it keeps resending.
            sock.send(JSON.stringify({ type: "alert_ack", id: a.id }));
            if (isNew) player.current.chime();
            if (document.hidden && "Notification" in window && Notification.permission === "granted") {
              notify(a.text, `kaira-${a.id}`).catch((e) => console.warn("notification failed", e));
            }
            break;
          }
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
  }, []);

  const startMic = useCallback(async () => {
    player.current.unlock();
    // Lets reminders show up as system notifications when this tab is in the background.
    if ("Notification" in window && Notification.permission === "default") void Notification.requestPermission();
    if (mic.current) return;
    const m = new Mic();
    try {
      await m.start((pcm) => {
        if (ws.current?.readyState === WebSocket.OPEN) ws.current.send(pcm);
      });
      mic.current = m;
      setMicOn(true);
    } catch (e) {
      setError(`Microphone unavailable: ${(e as Error).message}`);
    }
  }, []);

  const stopMic = useCallback(() => {
    mic.current?.stop();
    mic.current = null;
    setMicOn(false);
  }, []);

  const sendText = useCallback(
    (text: string) => {
      player.current.unlock();
      player.current.stop();
      send({ type: "text", text });
    },
    [send],
  );

  const pttDown = useCallback(() => {
    player.current.unlock();
    player.current.stop();
    send({ type: "ptt", down: true });
  }, [send]);
  const pttUp = useCallback(() => send({ type: "ptt", down: false }), [send]);

  const cancel = useCallback(() => {
    player.current.stop();
    send({ type: "cancel" });
  }, [send]);

  const reset = useCallback(() => {
    player.current.stop();
    send({ type: "reset" });
  }, [send]);

  const updateSettings = useCallback(async (patch: Partial<Settings>) => {
    setSettings((s) => (s ? { ...s, ...patch } : s));
    const r = await fetch("/api/settings", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(patch),
    });
    if (r.ok) setSettings(await r.json());
  }, []);

  const reminderAction = useCallback(async (id: number, action: "done" | "delete") => {
    await fetch(action === "done" ? `/api/reminders/${id}/done` : `/api/reminders/${id}`, {
      method: action === "done" ? "POST" : "DELETE",
    });
  }, []);

  const alertAction = useCallback(async (id: number, action: "done" | "snooze" | "dismiss", due?: string) => {
    setAlerts((prev) => prev.filter((a) => a.id !== id));
    // `occurrence` tells the backend which time this banner was for, so a repeating reminder isn't skipped twice.
    const occurrence = due ? `?occurrence=${encodeURIComponent(due)}` : "";
    if (action === "done") await fetch(`/api/reminders/${id}/done${occurrence}`, { method: "POST" });
    if (action === "snooze") await fetch(`/api/reminders/${id}/snooze?minutes=10`, { method: "POST" });
  }, []);

  const playBriefing = useCallback(async (): Promise<string | null> => {
    const r = await fetch("/api/briefing", { method: "POST" });
    if (r.ok) return null;
    const body = await r.json().catch(() => ({}));
    return body.detail ?? "Couldn't start the briefing.";
  }, []);

  const memory = {
    add: async (text: string, category: string) => {
      const r = await fetch("/api/memory", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ text, category }),
      });
      if (!r.ok) throw new Error("Couldn't save");
    },
    edit: async (id: number, patch: { text?: string; category?: string }) => {
      const r = await fetch(`/api/memory/${id}`, {
        method: "PATCH",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(patch),
      });
      if (!r.ok) throw new Error("Couldn't update");
    },
    remove: async (id: number) => {
      const r = await fetch(`/api/memory/${id}`, { method: "DELETE" });
      if (!r.ok) throw new Error("Couldn't delete");
    },
  };

  const levels = useCallback(() => ({ mic: mic.current?.level ?? 0, out: player.current.level() }), []);

  return {
    connected, state, messages, settings, voices, claude, modelsOk, wakeWord, wakeOk, system, weather,
    reminders, latency, tool, error, micOn, wakeFlash, alerts, facts, memory,
    startMic, stopMic, sendText, pttDown, pttUp, cancel, reset, updateSettings, reminderAction, alertAction, playBriefing, levels,
    clearError: () => setError(null),
  };
}

export type Kaira = ReturnType<typeof useKaira>;
