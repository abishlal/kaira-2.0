import { useState } from "react";
import { Trash2 } from "lucide-react";
import { forget, forgetEverything, type Memory } from "../kaira";
import { Dialog } from "./Dialog";

/** Her memory, to look at and to delete. To add or change something, the user tells her. */
export function MemoryDialog({ open, onClose, memory }: { open: boolean; onClose: () => void; memory: Memory }) {
  return (
    <Dialog title="Memory" open={open} onClose={onClose}>
      <Lines memory={memory} />
    </Dialog>
  );
}

function Lines({ memory: { facts, most } }: { memory: Memory }) {
  const [sure, setSure] = useState<number | "all" | null>(null);   // a second click deletes
  const [error, setError] = useState<string | null>(null);

  const run = (work: () => Promise<object>) => {
    setError(null);
    work().catch((e: Error) => setError(e.message)).finally(() => setSure(null));
  };

  return (
    <div className="space-y-3 px-5 py-4">
      <p className="text-[13px] text-slate-400">
        {facts.length} of {most} lines. Tell Kaira “remember …” or “forget …”, or delete a line here. In this chat she may still know it, until you start a new one.
      </p>
      <ul className="max-h-[50dvh] space-y-1.5 overflow-y-auto">
        {facts.length === 0 && <li className="py-6 text-center text-sm text-slate-400">Nothing yet. Tell her something like “remember that I like tea”.</li>}
        {facts.map((f) => (
          <li key={f.id} className="flex items-center gap-2 rounded-lg bg-white/[0.04] py-1 pl-3 pr-1">
            <p className="min-w-0 flex-1 break-words text-sm">{f.text}</p>
            {sure === f.id ? (
              <button className="btn-danger" onClick={() => run(() => forget(f.id))}>Forget?</button>
            ) : (
              <button className="icon-btn h-10 w-10" onClick={() => setSure(f.id)} aria-label={`Forget "${f.text}"`}>
                <Trash2 className="h-4 w-4" />
              </button>
            )}
          </li>
        ))}
      </ul>
      {error && <p className="text-[13px] text-rose-300" role="alert">{error}</p>}
      {facts.length > 0 && (
        sure === "all" ? (
          <button className="btn-danger" onClick={() => run(forgetEverything)}>Really forget all {facts.length} lines?</button>
        ) : (
          <button className="btn-ghost h-10" onClick={() => setSure("all")}>Forget everything</button>
        )
      )}
    </div>
  );
}
