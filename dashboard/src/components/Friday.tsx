import { useState } from "react";
import { ChevronDown } from "lucide-react";
import type { FridayInfo, FridayJob } from "../kaira";

const LABEL: Record<FridayJob["state"], string> = {
  queued: "is next",
  running: "Friday is at it",
  waiting: "waits for your Yes",
  finished: "done",
  failed: "didn't work",
  stopped: "stopped",
  unanswered: "nobody answered",
};
const OPEN = ["queued", "running", "waiting"];

/** The first line that fits wins. */
function howItIs(f: FridayInfo): [text: string, dot: string] {
  const [first, ...more] = f.troubles;
  if (more.length) return [`sees ${f.troubles.length} problems: ${first.replace(/\.$/, "")}, and more`, "bg-amber-400"];
  if (first) return [`sees a problem: ${first}`, "bg-amber-400"];
  if (f.jobs.some((j) => j.question && OPEN.includes(j.state))) return ["waits for your Yes on Telegram", "bg-violet-400"];
  if (f.stopped) return ["is stopped. /go on Telegram starts it again", "bg-slate-500"];
  if (!f.here) return ["isn't here right now", "bg-slate-500"];
  if (f.jobs.some((j) => OPEN.includes(j.state))) return ["is looking something up", "bg-cyan-400"];
  return ["all well", "bg-emerald-400"];
}

/** One line about Friday. A click opens the last three jobs. `known`: is Kaira's program there to say how it is? */
export function Friday({ friday, known }: { friday: FridayInfo; known: boolean }) {
  const [open, setOpen] = useState(false);
  const [text, dot] = known ? howItIs(friday) : ["can't be seen right now", "bg-slate-500"];
  const jobs = [...friday.jobs].sort((a, b) => b.id - a.id).slice(0, 3);
  return (
    <section className="shrink-0 rounded-xl border border-white/[0.07] bg-ink-900/70" aria-label="Friday">
      <button className="flex min-h-11 w-full items-center gap-2.5 rounded-xl px-3.5 py-2 text-left text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-300/60"
        onClick={() => setOpen(!open)} aria-expanded={open}>
        <span className={`h-2 w-2 shrink-0 rounded-full ${dot}`} aria-hidden="true" />
        <span className="min-w-0 flex-1 break-words text-slate-300" aria-live="polite">
          <span className="font-medium text-slate-100">Friday</span> {text}
        </span>
        <ChevronDown className={`h-4 w-4 shrink-0 text-slate-400 transition-transform ${open ? "rotate-180" : ""}`} aria-hidden="true" />
      </button>
      {open && (
        <ul className="max-h-[26dvh] space-y-2.5 overflow-y-auto border-t border-white/5 px-3.5 py-3 text-[13px]" tabIndex={0} aria-label="Friday's last jobs">
          {friday.troubles.length > 1 && friday.troubles.map((t) => <li key={t} className="break-words text-amber-200">{t}</li>)}
          {jobs.length === 0 && <li className="text-slate-400">No jobs yet. Ask Kaira how the server is doing.</li>}
          {jobs.map((j) => (
            <li key={j.id}>
              <p className="break-words text-slate-200">{j.text} <span className="text-slate-400">· {LABEL[j.state]}</span></p>
              {(j.question || j.answer) && <p className="mt-0.5 whitespace-pre-wrap break-words text-slate-400">{j.question || j.answer}</p>}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
