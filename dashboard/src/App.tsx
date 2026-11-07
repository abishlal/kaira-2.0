import { useEffect, useState } from "react";
import { AlarmClock, AlertTriangle, BellRing, Brain, Check, Mic, MicOff, RotateCcw, Settings as SettingsIcon, Sparkles, Square, X } from "lucide-react";
import { useKaira, type KState } from "./kaira";
import { Orb } from "./components/Orb";
import { Transcript } from "./components/Transcript";
import { Clock, LatencyCard, RemindersCard, SystemCard, WeatherCard } from "./components/Widgets";
import { SettingsDialog } from "./components/SettingsDialog";
import { MemoryDialog } from "./components/MemoryDialog";

const STATE_LABEL: Record<KState, string> = {
  idle: "Standing by",
  listening: "Listening",
  thinking: "Thinking",
  speaking: "Speaking",
};

function Pill({ ok, label, detail }: { ok: boolean | null; label: string; detail?: string }) {
  const dot = ok === null ? "bg-slate-500" : ok ? "bg-emerald-400" : "bg-rose-400";
  return (
    <span className="flex items-center gap-1.5 rounded-full border border-white/10 bg-white/[0.03] px-2.5 py-1 text-[11px] text-slate-300"
      title={detail}>
      <span className={`h-1.5 w-1.5 rounded-full ${dot}`} aria-hidden="true" />
      {label}
      <span className="sr-only">{ok ? "online" : "offline"}</span>
    </span>
  );
}

export default function App() {
  const k = useKaira();
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [memoryOpen, setMemoryOpen] = useState(false);
  const [holding, setHolding] = useState(false);
  const busy = k.state === "thinking" || k.state === "speaking";

  // Hold Space to talk (when not typing in a field).
  useEffect(() => {
    const isField = (t: EventTarget | null) =>
      t instanceof HTMLElement && /^(INPUT|TEXTAREA|SELECT|BUTTON)$/.test(t.tagName);
    const down = (e: KeyboardEvent) => {
      if (e.code !== "Space" || e.repeat || isField(e.target) || !k.micOn) return;
      e.preventDefault();
      setHolding(true);
      k.pttDown();
    };
    const up = (e: KeyboardEvent) => {
      if (e.code !== "Space" || isField(e.target) || !k.micOn) return;
      e.preventDefault();
      setHolding(false);
      k.pttUp();
    };
    window.addEventListener("keydown", down);
    window.addEventListener("keyup", up);
    return () => {
      window.removeEventListener("keydown", down);
      window.removeEventListener("keyup", up);
    };
  }, [k.micOn, k.pttDown, k.pttUp]);

  const lastAssistant = [...k.messages].reverse().find((m) => m.role === "assistant");
  const hint =
    !k.micOn ? "Turn on the mic to talk, or type below."
    : k.settings?.mode === "wake" ? `Say “${k.wakeWord}” to wake Kaira`
    : k.settings?.mode === "handsfree" ? "Just start talking"
    : "Hold Space or the talk button";
  const caption =
    k.state === "thinking" ? (k.tool ?? "Thinking…")
    : k.state === "speaking" ? lastAssistant?.text ?? ""
    : k.state === "listening" ? "I'm listening…"
    : hint;

  const claudeDown = k.claude && !k.claude.ready && k.claude.error;

  return (
    <div className="relative min-h-screen overflow-x-hidden bg-ink-950 text-slate-200">
      <div className="pointer-events-none absolute inset-0 bg-grid opacity-60" aria-hidden="true" />
      <div className="relative mx-auto flex min-h-screen max-w-[1600px] flex-col px-4 pb-4 lg:h-screen">
        <header className="flex flex-wrap items-center justify-between gap-3 py-4">
          <div className="flex items-center gap-3">
            <div className="grid h-9 w-9 place-items-center rounded-xl bg-glow-cyan/10 ring-1 ring-glow-cyan/30">
              <Sparkles className="h-4 w-4 text-glow-cyan" />
            </div>
            <div>
              <h1 className="text-lg font-semibold tracking-[0.3em] text-slate-100">KAIRA</h1>
              <p className="-mt-0.5 text-[11px] text-slate-500">Personal voice assistant</p>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Pill ok={k.connected} label="Server" />
            <Pill ok={k.connected ? k.modelsOk : null} label="Speech" />
            <Pill ok={k.claude ? k.claude.ready : null} label={`Claude${k.claude ? ` · ${k.claude.model}` : ""}`}
              detail={k.claude?.error ?? undefined} />
            <Pill ok={k.micOn} label={k.micOn ? "Mic on" : "Mic off"} />
            <button className="btn-ghost ml-1 px-2.5 py-1.5 text-xs" onClick={() => setMemoryOpen(true)}
              aria-label={`Memory, ${k.facts.length} facts`}>
              <Brain className="h-4 w-4" /> Memory
              <span className="font-mono text-slate-500">{k.facts.length}</span>
            </button>
            <button className="icon-btn" onClick={() => setSettingsOpen(true)} aria-label="Settings"
              disabled={!k.settings}>
              <SettingsIcon className="h-4 w-4" />
            </button>
          </div>
        </header>

        {(claudeDown || k.error) && (
          <div role="alert" className="mb-3 flex items-start gap-3 rounded-xl border border-amber-400/30 bg-amber-400/10 px-4 py-3 text-sm text-amber-100">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-300" />
            <div className="min-w-0 flex-1">
              {claudeDown ? (
                <>
                  <p className="font-medium">Claude isn't connected</p>
                  <p className="mt-0.5 text-amber-100/80">
                    Log in once: run <code className="rounded bg-black/30 px-1.5 py-0.5 font-mono text-xs">docker compose exec -it backend claude</code> and
                    type <code className="rounded bg-black/30 px-1.5 py-0.5 font-mono text-xs">/login</code>, or put a token from{" "}
                    <code className="rounded bg-black/30 px-1.5 py-0.5 font-mono text-xs">claude setup-token</code> in .env. Then click New chat.
                  </p>
                  <p className="mt-1 break-words font-mono text-[11px] text-amber-100/60">{k.claude?.error}</p>
                </>
              ) : (
                <p className="break-words">{k.error}</p>
              )}
            </div>
            {!claudeDown && (
              <button className="icon-btn" onClick={k.clearError} aria-label="Dismiss">
                <X className="h-4 w-4" />
              </button>
            )}
          </div>
        )}

        {k.alerts.length > 0 && (
          <div className="mb-3 space-y-2" role="alert" aria-live="assertive">
            {k.alerts.map((a) => (
              <div key={a.id} className="flex flex-wrap items-center gap-3 rounded-xl border border-glow-cyan/40 bg-glow-cyan/10 px-4 py-3 shadow-[0_0_30px_-10px_rgba(34,211,238,0.6)]">
                <BellRing className="h-5 w-5 shrink-0 animate-pulse text-glow-cyan" aria-hidden="true" />
                <div className="min-w-0 flex-1">
                  <p className="font-medium text-cyan-50">{a.text}</p>
                  <p className="text-xs text-cyan-100/70">
                    {a.late ? "Missed reminder · " : "Reminder · "}
                    {new Date(a.due).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}
                  </p>
                </div>
                <div className="flex gap-2">
                  <button className="btn-primary py-2 text-sm" onClick={() => k.alertAction(a.id, "done", a.due)}>
                    <Check className="h-4 w-4" /> Done
                  </button>
                  <button className="btn-ghost py-2" onClick={() => k.alertAction(a.id, "snooze")}>
                    <AlarmClock className="h-4 w-4" /> Snooze 10 min
                  </button>
                  <button className="icon-btn h-9 w-9" onClick={() => k.alertAction(a.id, "dismiss")}
                    aria-label={`Dismiss "${a.text}"`}>
                    <X className="h-4 w-4" />
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}

        <main className="grid flex-1 gap-4 lg:min-h-0 lg:grid-cols-[300px_minmax(0,1fr)_380px]">
          <aside className="order-2 flex flex-col gap-4 lg:order-1 lg:min-h-0 lg:overflow-y-auto">
            <Clock />
            <WeatherCard weather={k.weather} />
            <SystemCard stats={k.system} />
          </aside>

          <section className="panel order-1 flex min-h-[520px] flex-col items-center justify-between px-4 py-6 lg:order-2 lg:min-h-0">
            <div className="flex items-center gap-2 text-xs uppercase tracking-[0.25em] text-slate-400" aria-live="polite">
              <span className={`h-2 w-2 rounded-full ${k.state === "idle" ? "bg-slate-500" : "animate-pulse bg-glow-cyan"}`} />
              {STATE_LABEL[k.state]}
            </div>

            <div className="relative aspect-square w-full max-w-[460px] lg:aspect-auto lg:min-h-[180px] lg:flex-1">
              <Orb state={k.state} levels={k.levels} wakeFlash={k.wakeFlash} />
            </div>

            <p className="min-h-[3.5rem] max-w-xl shrink-0 text-center text-base leading-relaxed text-slate-300 line-clamp-3">
              {caption}
            </p>

            <div className="mt-4 flex shrink-0 flex-wrap items-center justify-center gap-3">
              {!k.micOn ? (
                <button className="btn-primary px-5 py-3 text-sm" onClick={k.startMic} disabled={!k.connected}>
                  <Mic className="h-4 w-4" /> Start Kaira
                </button>
              ) : (
                <>
                  <button className="btn-ghost" onClick={k.stopMic} aria-label="Turn microphone off">
                    <MicOff className="h-4 w-4" /> Mic off
                  </button>
                  <button
                    className={`btn-primary px-5 py-3 text-sm select-none ${holding ? "ring-4 ring-glow-cyan/30" : ""}`}
                    onPointerDown={(e) => { e.currentTarget.setPointerCapture(e.pointerId); setHolding(true); k.pttDown(); }}
                    onPointerUp={() => { setHolding(false); k.pttUp(); }}
                    onPointerCancel={() => { setHolding(false); k.pttUp(); }}
                  >
                    <Mic className="h-4 w-4" /> {holding ? "Release to send" : "Hold to talk"}
                  </button>
                </>
              )}
              {busy && (
                <button className="btn-ghost" onClick={k.cancel}>
                  <Square className="h-4 w-4" /> Stop
                </button>
              )}
              <button className="btn-ghost" onClick={k.reset} title="Start a new conversation">
                <RotateCcw className="h-4 w-4" /> New chat
              </button>
            </div>
            {k.micOn && k.settings?.mode === "wake" && !k.wakeOk && (
              <p className="mt-2 text-xs text-amber-300">Wake word failed to load. Use hold to talk.</p>
            )}
          </section>

          <aside className="order-3 flex flex-col gap-4 lg:min-h-0">
            <Transcript messages={k.messages} onSend={k.sendText} disabled={!k.connected} />
            <RemindersCard reminders={k.reminders} onAction={k.reminderAction} />
            <LatencyCard latency={k.latency} />
          </aside>
        </main>
      </div>

      <MemoryDialog open={memoryOpen} onClose={() => setMemoryOpen(false)} facts={k.facts} api={k.memory} />

      {k.settings && (
        <SettingsDialog open={settingsOpen} onClose={() => setSettingsOpen(false)} settings={k.settings}
          voices={k.voices} onChange={k.updateSettings} wakeWord={k.wakeWord} onPlayBriefing={k.playBriefing} />
      )}
    </div>
  );
}
