import { useEffect, useState, type ReactNode } from "react";
import {
  Bell, Check, Cloud, CloudDrizzle, CloudFog, CloudLightning, CloudRain, CloudSnow, CloudSun, Cpu, Gauge,
  HardDrive, MemoryStick, Repeat, Sun, Thermometer, Trash2,
} from "lucide-react";
import type { Latency, Reminder, SystemStats, Weather } from "../kaira";
import { Panel } from "./Panel";

export function Clock() {
  const [now, setNow] = useState(new Date());
  useEffect(() => {
    const id = setInterval(() => setNow(new Date()), 1000);
    return () => clearInterval(id);
  }, []);
  const hour = now.getHours();
  const greeting = hour < 5 ? "Good night" : hour < 12 ? "Good morning" : hour < 17 ? "Good afternoon" : "Good evening";
  return (
    <section className="panel px-5 py-4">
      <p className="text-xs uppercase tracking-[0.18em] text-slate-400">{greeting}</p>
      <p className="mt-1 font-mono text-5xl font-medium tabular-nums text-slate-100">
        {now.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}
        <span className="ml-1 text-xl text-slate-500">{String(now.getSeconds()).padStart(2, "0")}</span>
      </p>
      <p className="mt-1 text-sm text-slate-400">
        {now.toLocaleDateString([], { weekday: "long", day: "numeric", month: "long", year: "numeric" })}
      </p>
    </section>
  );
}

function WeatherIcon({ code, className }: { code?: number; className?: string }) {
  const c = code ?? 0;
  const Icon =
    c === 0 || c === 1 ? Sun
    : c === 2 ? CloudSun
    : c === 3 ? Cloud
    : c === 45 || c === 48 ? CloudFog
    : c >= 51 && c <= 57 ? CloudDrizzle
    : (c >= 61 && c <= 67) || (c >= 80 && c <= 82) ? CloudRain
    : (c >= 71 && c <= 77) || c === 85 || c === 86 ? CloudSnow
    : c >= 95 ? CloudLightning
    : Cloud;
  return <Icon className={className} aria-hidden="true" />;
}

export function WeatherCard({ weather }: { weather: Weather | null }) {
  return (
    <Panel title="Weather" icon={<Thermometer className="h-3.5 w-3.5" />}>
      {!weather ? (
        <p className="text-sm text-slate-500">Loading…</p>
      ) : weather.error ? (
        <p className="text-sm text-slate-400">{weather.error}</p>
      ) : (
        <div>
          <div className="flex items-center gap-4">
            <WeatherIcon code={weather.code} className="h-12 w-12 text-glow-amber" />
            <div>
              <p className="font-mono text-4xl text-slate-100">{weather.temp}°</p>
              <p className="text-sm capitalize text-slate-300">{weather.condition}</p>
            </div>
          </div>
          <p className="mt-2 text-xs text-slate-400">
            {weather.place} · feels {weather.feels_like}° · {weather.humidity}% humidity · {weather.wind_kmh} km/h
          </p>
          <div className="mt-3 grid grid-cols-3 gap-2">
            {weather.days?.map((d) => (
              <div key={d.date} className="rounded-lg bg-white/[0.03] px-2 py-2 text-center">
                <p className="text-[11px] text-slate-400">
                  {new Date(d.date + "T00:00").toLocaleDateString([], { weekday: "short" })}
                </p>
                <WeatherIcon code={d.code} className="mx-auto my-1 h-5 w-5 text-slate-300" />
                <p className="font-mono text-xs text-slate-200">
                  {d.max}° <span className="text-slate-500">{d.min}°</span>
                </p>
                <p className="text-[10px] text-sky-300/80">{d.rain_chance}% rain</p>
              </div>
            ))}
          </div>
        </div>
      )}
    </Panel>
  );
}

function Bar({ label, value, icon, detail }: { label: string; value: number; icon: ReactNode; detail: string }) {
  const tone = value > 85 ? "bg-rose-400" : value > 65 ? "bg-amber-300" : "bg-glow-cyan";
  return (
    <div>
      <div className="flex items-center justify-between text-xs">
        <span className="flex items-center gap-1.5 text-slate-300">
          {icon}
          {label}
        </span>
        <span className="font-mono text-slate-400">{detail}</span>
      </div>
      <div className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-white/5" role="meter" aria-label={label}
        aria-valuenow={Math.round(value)} aria-valuemin={0} aria-valuemax={100}>
        <div className={`h-full rounded-full ${tone} transition-[width] duration-700`} style={{ width: `${value}%` }} />
      </div>
    </div>
  );
}

export function SystemCard({ stats }: { stats: SystemStats | null }) {
  return (
    <Panel title="System" icon={<Cpu className="h-3.5 w-3.5" />}
      right={<span className="text-[10px] text-slate-500">Docker VM</span>}>
      {!stats ? (
        <p className="text-sm text-slate-500">Loading…</p>
      ) : (
        <div className="space-y-3">
          <Bar label="CPU" value={stats.cpu} icon={<Cpu className="h-3.5 w-3.5" />}
            detail={`${stats.cpu.toFixed(0)}% · ${stats.cores} cores`} />
          <Bar label="Memory" value={stats.mem_pct} icon={<MemoryStick className="h-3.5 w-3.5" />}
            detail={`${stats.mem_used_gb} / ${stats.mem_total_gb} GB`} />
          <Bar label="Disk" value={stats.disk_pct} icon={<HardDrive className="h-3.5 w-3.5" />}
            detail={`${stats.disk_pct.toFixed(0)}%`} />
          <p className="text-[11px] text-slate-500">Up {stats.uptime_h} h</p>
        </div>
      )}
    </Panel>
  );
}

function formatDue(due: string | null): string | null {
  if (!due) return null;
  const d = new Date(due);
  if (isNaN(d.getTime())) return due;
  const today = new Date();
  const sameDay = d.toDateString() === today.toDateString();
  const time = d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  return sameDay ? `Today ${time}` : `${d.toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" })} ${time}`;
}

export function RemindersCard({
  reminders,
  onAction,
}: {
  reminders: Reminder[];
  onAction: (id: number, action: "done" | "delete") => void;
}) {
  return (
    <Panel title="Reminders" icon={<Bell className="h-3.5 w-3.5" />}
      right={<span className="font-mono text-[11px] text-slate-500">{reminders.length}</span>}>
      {reminders.length === 0 ? (
        <p className="text-sm text-slate-500">Nothing yet. Try “remind me to call Mom at 7”.</p>
      ) : (
        <ul className="space-y-1.5">
          {reminders.map((r) => {
            const overdue = r.due && new Date(r.due) < new Date();
            return (
              <li key={r.id} className="group flex items-start gap-2 rounded-lg bg-white/[0.03] px-3 py-2">
                <div className="min-w-0 flex-1">
                  <p className="text-sm text-slate-200">{r.text}</p>
                  {r.due && (
                    <p className={`flex flex-wrap items-center gap-x-1.5 text-[11px] ${overdue ? "text-rose-300" : "text-slate-400"}`}>
                      {r.repeat_label && (
                        <span className="inline-flex items-center gap-1 text-glow-cyan/90">
                          <Repeat className="h-3 w-3" aria-hidden /> {r.repeat_label} ·
                        </span>
                      )}
                      <span>{r.repeat_label ? `next ${formatDue(r.due)}` : formatDue(r.due)}</span>
                    </p>
                  )}
                </div>
                <button className="icon-btn" onClick={() => onAction(r.id, "done")}
                  aria-label={r.repeat_label ? `Done for now: "${r.text}" (skips to the next time)` : `Mark "${r.text}" done`}
                  title={r.repeat_label ? "Done for now (skips to the next time)" : "Done"}>
                  <Check className="h-4 w-4" />
                </button>
                <button className="icon-btn" onClick={() => onAction(r.id, "delete")}
                  aria-label={r.repeat_label ? `Stop and delete "${r.text}"` : `Delete "${r.text}"`}
                  title={r.repeat_label ? "Stop repeating and delete" : "Delete"}>
                  <Trash2 className="h-4 w-4" />
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </Panel>
  );
}

export function LatencyCard({ latency }: { latency: Latency[] }) {
  const last = latency[latency.length - 1];
  const rows: [string, number | undefined][] = [
    ["Speech to text", last?.stt_ms],
    ["Claude first word", last?.first_token_ms],
    ["First audio", last?.first_audio_ms],
    ["Whole turn", last?.total_ms],
  ];
  const max = Math.max(1, ...latency.map((l) => l.first_audio_ms ?? 0));
  return (
    <Panel title="Response time" icon={<Gauge className="h-3.5 w-3.5" />}>
      {!last ? (
        <p className="text-sm text-slate-500">Talk to Kaira to see timings.</p>
      ) : (
        <>
          <dl className="grid grid-cols-2 gap-x-4 gap-y-1.5 text-xs">
            {rows.map(([k, v]) => (
              <div key={k} className="contents">
                <dt className="text-slate-400">{k}</dt>
                <dd className="text-right font-mono text-slate-200">{v != null ? `${(v / 1000).toFixed(2)} s` : "–"}</dd>
              </div>
            ))}
          </dl>
          <div className="mt-3 flex h-10 items-end gap-1" aria-label="Time to first audio, recent turns">
            {latency.map((l, i) => (
              <div key={i} className="flex-1 rounded-sm bg-glow-teal/60"
                style={{ height: `${Math.max(6, ((l.first_audio_ms ?? 0) / max) * 100)}%` }}
                title={`${((l.first_audio_ms ?? 0) / 1000).toFixed(2)} s`} />
            ))}
          </div>
        </>
      )}
    </Panel>
  );
}
