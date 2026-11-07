import { useEffect, useRef, useState, type ReactNode } from "react";
import { Sunrise, X } from "lucide-react";
import type { Settings } from "../kaira";

const ACCENTS: Record<string, string> = { a: "American", b: "British" };
const GENDER: Record<string, string> = { f: "female", m: "male" };

function voiceLabel(v: string): string {
  const [prefix, name] = v.split("_");
  const accent = ACCENTS[prefix?.[0]] ?? prefix?.[0]?.toUpperCase();
  const gender = GENDER[prefix?.[1]] ?? "";
  return `${name ? name[0].toUpperCase() + name.slice(1) : v} · ${accent} ${gender}`.trim();
}

export function SettingsDialog({
  open,
  onClose,
  settings,
  voices,
  onChange,
  wakeWord,
  onPlayBriefing,
}: {
  open: boolean;
  onClose: () => void;
  settings: Settings;
  voices: string[];
  onChange: (patch: Partial<Settings>) => void;
  wakeWord: string;
  onPlayBriefing: () => Promise<string | null>;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const [city, setCity] = useState(settings.city);
  const [name, setName] = useState(settings.user_name);
  const [briefingMsg, setBriefingMsg] = useState<string | null>(null);

  const toggleDay = (d: number) => {
    const days = settings.briefing_days.includes(d)
      ? settings.briefing_days.filter((x) => x !== d)
      : [...settings.briefing_days, d].sort();
    onChange({ briefing_days: days });
  };

  const playNow = async () => {
    const err = await onPlayBriefing();
    setBriefingMsg(err ?? "Playing now. Close this to listen.");
  };

  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    if (open && !d.open) {
      setCity(settings.city);
      setName(settings.user_name);
      setBriefingMsg(null);
      d.showModal();
    } else if (!open && d.open) d.close();
  }, [open, settings.city, settings.user_name]);

  const englishVoices = voices.filter((v) => v.startsWith("a") || v.startsWith("b"));

  return (
    <dialog
      ref={ref}
      onClose={onClose}
      onClick={(e) => e.target === ref.current && onClose()}
      className="w-[min(520px,calc(100vw-32px))] rounded-2xl border border-white/10 bg-ink-900 p-0 text-slate-200 shadow-2xl backdrop:bg-black/60 backdrop:backdrop-blur-sm"
    >
      <div className="flex items-center justify-between border-b border-white/5 px-5 py-4">
        <h2 className="text-base font-semibold">Settings</h2>
        <button className="icon-btn" onClick={onClose} aria-label="Close settings">
          <X className="h-4 w-4" />
        </button>
      </div>
      <div className="max-h-[70vh] space-y-5 overflow-y-auto px-5 py-5">
        <Field label="How Kaira listens">
          <div className="grid grid-cols-3 gap-2" role="radiogroup" aria-label="Listening mode">
            {([
              ["wake", "Wake word", `Say “${wakeWord}”`],
              ["handsfree", "Always", "Any speech"],
              ["ptt", "Push to talk", "Hold Space"],
            ] as const).map(([value, title, hint]) => (
              <button
                key={value}
                role="radio"
                aria-checked={settings.mode === value}
                onClick={() => onChange({ mode: value })}
                className={`rounded-xl border px-3 py-2.5 text-left transition ${
                  settings.mode === value ? "border-glow-cyan/70 bg-glow-cyan/10" : "border-white/10 hover:border-white/25"
                }`}
              >
                <span className="block text-sm font-medium">{title}</span>
                <span className="block text-[11px] text-slate-400">{hint}</span>
              </button>
            ))}
          </div>
        </Field>

        <Field label="Claude model" hint="Haiku answers fastest. Sonnet and Opus think harder.">
          <select className="input" value={settings.model}
            onChange={(e) => onChange({ model: e.target.value as Settings["model"] })}>
            <option value="haiku">Haiku (fastest)</option>
            <option value="sonnet">Sonnet</option>
            <option value="opus">Opus</option>
          </select>
        </Field>

        <Field label="Voice">
          <select className="input" value={settings.voice} onChange={(e) => onChange({ voice: e.target.value })}>
            {englishVoices.map((v) => (
              <option key={v} value={v}>{voiceLabel(v)}</option>
            ))}
          </select>
        </Field>

        <Field label={`Speaking speed · ${settings.speed.toFixed(2)}×`}>
          <input type="range" min={0.7} max={1.4} step={0.05} value={settings.speed} className="w-full accent-cyan-400"
            onChange={(e) => onChange({ speed: Number(e.target.value) })} aria-label="Speaking speed" />
        </Field>

        <Field label={`Wake word sensitivity · ${Math.round((1 - settings.wake_threshold) * 100)}%`}
          hint="Higher wakes more easily but may trigger by mistake.">
          <input type="range" min={0.2} max={0.9} step={0.05} value={1.1 - settings.wake_threshold}
            className="w-full accent-cyan-400" aria-label="Wake word sensitivity"
            onChange={(e) => onChange({ wake_threshold: Number((1.1 - Number(e.target.value)).toFixed(2)) })} />
        </Field>

        <label className="flex cursor-pointer items-center justify-between gap-4">
          <span>
            <span className="block text-sm font-medium">Let me interrupt</span>
            <span className="block text-[11px] text-slate-400">Talking while Kaira speaks stops the reply. Turn off if Kaira keeps hearing its own voice.</span>
          </span>
          <input type="checkbox" checked={settings.barge_in} onChange={(e) => onChange({ barge_in: e.target.checked })}
            className="h-5 w-5 accent-cyan-400" />
        </label>

        <Field label="Your city" hint="Used for weather.">
          <input className="input" value={city} placeholder="e.g. Chennai" onChange={(e) => setCity(e.target.value)}
            onBlur={() => city !== settings.city && onChange({ city })} />
        </Field>

        <Field label="Your name" hint="Takes effect when you start a new chat.">
          <input className="input" value={name} placeholder="What should Kaira call you?"
            onChange={(e) => setName(e.target.value)}
            onBlur={() => name !== settings.user_name && onChange({ user_name: name })} />
        </Field>

        <section className="space-y-3 rounded-xl border border-white/10 p-4" aria-labelledby="briefing-heading">
          <label className="flex cursor-pointer items-center justify-between gap-4">
            <span>
              <span id="briefing-heading" className="block text-sm font-medium">Morning briefing</span>
              <span className="block text-[11px] text-slate-400">
                Weather, today's reminders and anything overdue, spoken once a day. If the dashboard is closed at
                that time, it plays when you open it later that morning.
              </span>
            </span>
            <input type="checkbox" checked={settings.briefing_enabled} className="h-5 w-5 shrink-0 accent-cyan-400"
              onChange={(e) => onChange({ briefing_enabled: e.target.checked })} />
          </label>
          <div className={`flex flex-wrap items-center gap-3 ${settings.briefing_enabled ? "" : "opacity-50"}`}>
            <input type="time" className="input w-32" value={settings.briefing_time} aria-label="Briefing time"
              disabled={!settings.briefing_enabled}
              onChange={(e) => e.target.value && onChange({ briefing_time: e.target.value })} />
            <div className="flex gap-1" role="group" aria-label="Briefing days">
              {["M", "T", "W", "T", "F", "S", "S"].map((label, d) => {
                const on = settings.briefing_days.includes(d);
                return (
                  <button key={d} type="button" aria-pressed={on} disabled={!settings.briefing_enabled}
                    aria-label={["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"][d]}
                    onClick={() => toggleDay(d)}
                    className={`h-8 w-8 rounded-full border text-xs font-medium transition ${
                      on ? "border-glow-cyan/70 bg-glow-cyan/15 text-slate-100" : "border-white/10 text-slate-400 hover:border-white/25"
                    }`}>
                    {label}
                  </button>
                );
              })}
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <button type="button" className="btn-ghost py-1.5 text-sm" onClick={playNow}>
              <Sunrise className="h-4 w-4" /> Play now
            </button>
            {briefingMsg && <p className="text-[11px] text-slate-400" role="status">{briefingMsg}</p>}
          </div>
        </section>
      </div>
    </dialog>
  );
}

function Field({ label, hint, children }: { label: string; hint?: string; children: ReactNode }) {
  return (
    <div>
      <p className="mb-1.5 text-sm font-medium">{label}</p>
      {children}
      {hint && <p className="mt-1 text-[11px] text-slate-400">{hint}</p>}
    </div>
  );
}
