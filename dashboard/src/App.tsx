import { useEffect, useState } from "react";
import { AlertTriangle, Brain, Check, Mic, RotateCcw, Settings as SettingsIcon, Square, X } from "lucide-react";
import { useKaira } from "./kaira";
import { Face, type Look } from "./components/Face";
import { Friday } from "./components/Friday";
import { MemoryDialog } from "./components/MemoryDialog";
import { SettingsDialog } from "./components/SettingsDialog";
import { Transcript } from "./components/Transcript";

// A touch screen has no Space key.
const TOUCH = window.matchMedia("(pointer: coarse)").matches;

export default function App() {
  const k = useKaira();
  const [memoryOpen, setMemoryOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const listening = k.state === "listening";
  const busy = k.state === "thinking" || k.state === "speaking";
  const canTalk = !!k.connected && k.speechOk && k.micState !== "starting";

  // Space works like the Talk button (when not typing in a field, and no dialog is open).
  useEffect(() => {
    const isField = (t: EventTarget | null) =>
      t instanceof HTMLElement && /^(INPUT|TEXTAREA|SELECT|BUTTON)$/.test(t.tagName);
    const down = (e: KeyboardEvent) => {
      if (e.code !== "Space" || isField(e.target) || document.querySelector("dialog[open]")) return;
      e.preventDefault();
      if (canTalk && !e.repeat) void k.talk();
    };
    window.addEventListener("keydown", down);
    return () => window.removeEventListener("keydown", down);
  }, [canTalk, k.talk]);

  // What this page sees by itself comes first. Everything else is the word from Kaira's program.
  const look: Look = k.connected === false ? "offline" : k.state !== "idle" ? k.state : k.mood;

  const claudeDown = !!k.claude && !k.claude.ready && !!k.claude.error;
  const wrong =
    k.connected === false ? "Kaira's program can't be reached. I keep trying."
    : claudeDown ? `Claude can't be reached: ${k.claude?.error}`
    : k.error;
  const lastAnswer = [...k.messages].reverse().find((m) => m.role === "assistant")?.text ?? "";
  const caption =
    k.connected === null ? "Connecting…"
    : k.state === "thinking" ? (k.tool ?? "Thinking…")
    : k.state === "speaking" ? lastAnswer
    : listening ? "I'm listening. Stop talking, or press again when you're done."
    : !k.connected ? ""
    : !k.speechOk ? "My speech is off. Write below, and I answer in writing."
    : k.micState === "on" ? "Go on if you like, or wait and the microphone goes off."
    : TOUCH ? "Tap Talk and ask" : "Press Talk or Space, and ask";

  return (
    <div className="h-dvh overflow-hidden bg-ink-950 text-slate-200">
      <div className="mx-auto flex h-full max-w-xl flex-col gap-2.5 px-4 pb-3 sm:pb-5">
        <header className="flex shrink-0 items-center justify-between pt-3">
          <h1 className="text-lg font-semibold tracking-[0.2em] text-slate-100">KAIRA</h1>
          <div className="flex items-center gap-1.5">
            <button className="btn-ghost h-10 px-3" onClick={() => setMemoryOpen(true)}
              aria-label={`Memory, ${k.memory.facts.length} of ${k.memory.most} lines`}>
              <Brain className="h-4 w-4" aria-hidden="true" /> Memory
              <span className="font-mono text-slate-400">{k.memory.facts.length}</span>
            </button>
            <button className="icon-btn h-10 w-10" onClick={() => setSettingsOpen(true)} aria-label="Settings" disabled={!k.settings}>
              <SettingsIcon className="h-[18px] w-[18px]" />
            </button>
          </div>
        </header>

        <div className="short-hide min-h-[110px] shrink basis-[34dvh]">
          <Face look={look} levels={k.levels} onTouch={k.touch} />
        </div>

        {wrong && (
          <div role="alert" className="flex shrink-0 items-start gap-2.5 rounded-xl border border-amber-400/30 bg-amber-400/10 px-3.5 py-2.5 text-sm text-amber-100">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-300" aria-hidden="true" />
            <p className="max-h-24 min-w-0 flex-1 overflow-y-auto break-words">{wrong}</p>
            {wrong === k.error && (
              <button className="icon-btn -my-1.5" onClick={k.clearError} aria-label="Dismiss"><X className="h-4 w-4" /></button>
            )}
          </div>
        )}

        <p className="short-hide line-clamp-2 min-h-[2lh] shrink-0 text-center leading-relaxed text-slate-200 sm:line-clamp-3">{caption}</p>

        <div className="flex shrink-0 items-center justify-center gap-2">
          <button className={`btn-primary h-12 min-w-[9.5rem] px-6 ${listening ? "ring-4 ring-glow-cyan/30" : ""}`}
            onClick={k.talk} disabled={!canTalk}>
            {listening ? <Check className="h-4 w-4" aria-hidden="true" /> : <Mic className="h-4 w-4" aria-hidden="true" />}
            {listening ? "Done" : k.micState === "starting" ? "One moment…" : "Talk"}
          </button>
          {busy ? (
            <button className="btn-ghost h-12" onClick={k.cancel}><Square className="h-4 w-4" aria-hidden="true" /> Stop</button>
          ) : (
            <button className="btn-ghost h-12" onClick={k.reset} disabled={!k.connected} title="Clears this conversation. Her memory stays.">
              <RotateCcw className="h-4 w-4" aria-hidden="true" /> New chat
            </button>
          )}
        </div>

        {k.friday && <Friday friday={k.friday} known={!!k.connected} />}

        <Transcript messages={k.messages} onSend={k.sendText} disabled={!k.connected} />
      </div>

      <MemoryDialog open={memoryOpen} onClose={() => setMemoryOpen(false)} memory={k.memory} />
      {k.settings && (
        <SettingsDialog open={settingsOpen} onClose={() => setSettingsOpen(false)} settings={k.settings} voices={k.voices}
          onChange={k.updateSettings} />
      )}
    </div>
  );
}
