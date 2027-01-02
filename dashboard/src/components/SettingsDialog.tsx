import { useEffect, useState, type ReactNode } from "react";
import type { Settings } from "../kaira";
import { Dialog } from "./Dialog";

const ACCENTS: Record<string, string> = { en_US: "American", en_GB: "British" };

/** "en_US-ryan-medium" (a Piper voice) -> "Ryan · American" */
function voiceLabel(v: string): string {
  const [locale, name] = v.split("-");
  if (!name) return v;
  return `${name[0].toUpperCase() + name.slice(1)} · ${ACCENTS[locale] ?? locale}`;
}

interface Props {
  open: boolean;
  onClose: () => void;
  settings: Settings;
  voices: string[];
  onChange: (patch: Partial<Settings>) => void;
}

export function SettingsDialog({ open, onClose, settings, voices, onChange }: Props) {
  const [name, setName] = useState(settings.user_name);
  const [speed, setSpeed] = useState(settings.speed);

  useEffect(() => {
    if (open) return;
    setName(settings.user_name);
    setSpeed(settings.speed);
  }, [open, settings.user_name, settings.speed]);

  const save = () => {
    if (name.trim() !== settings.user_name) onChange({ user_name: name });
    if (speed !== settings.speed) onChange({ speed });
  };

  return (
    <Dialog title="Settings" open={open} onClose={() => { save(); onClose(); }}>
      <div className="max-h-[70dvh] space-y-5 overflow-y-auto px-5 py-5">
        <Field label="Your name" hint="She uses it from the next new chat on.">
          <input className="input" value={name} maxLength={40} placeholder="What should Kaira call you?" autoComplete="off"
            onChange={(e) => setName(e.target.value)} onBlur={save} />
        </Field>
        <Field label="Her voice">
          <select className="input" value={settings.voice} onChange={(e) => onChange({ voice: e.target.value })}>
            {[...new Set([settings.voice, ...voices])].map((v) => <option key={v} value={v}>{voiceLabel(v)}</option>)}
          </select>
        </Field>
        <Field label={`How fast she speaks · ${speed.toFixed(2)}×`}>
          <input type="range" min={0.7} max={1.4} step={0.05} value={speed} className="h-8 w-full accent-cyan-400"
            onChange={(e) => setSpeed(Number(e.target.value))} onPointerUp={save} onBlur={save} />
        </Field>
        <label className="flex cursor-pointer items-center justify-between gap-4">
          <span>
            <span className="block text-sm font-medium">I may interrupt her by talking</span>
            <span className="block text-xs text-slate-400">Turn this off if she keeps hearing her own voice.</span>
          </span>
          <input type="checkbox" checked={settings.barge_in} onChange={(e) => onChange({ barge_in: e.target.checked })}
            className="h-6 w-6 shrink-0 accent-cyan-400" />
        </label>
      </div>
    </Dialog>
  );
}

function Field({ label, hint, children }: { label: string; hint?: string; children: ReactNode }) {
  return (
    <label className="block">
      <span className="mb-1.5 block text-sm font-medium">{label}</span>
      {children}
      {hint && <span className="mt-1 block text-xs text-slate-400">{hint}</span>}
    </label>
  );
}
