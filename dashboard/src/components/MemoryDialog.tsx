import { useEffect, useRef, useState, type FormEvent } from "react";
import { Check, Pencil, Plus, Trash2, X } from "lucide-react";
import type { Fact } from "../kaira";

const CATEGORIES = ["identity", "work", "preferences", "people", "routines", "other"];
const LABEL: Record<string, string> = {
  identity: "About you",
  work: "Work",
  preferences: "Preferences",
  people: "People",
  routines: "Routines",
  other: "Other",
};

interface Api {
  add: (text: string, category: string) => Promise<void>;
  edit: (id: number, patch: { text?: string; category?: string }) => Promise<void>;
  remove: (id: number) => Promise<void>;
}

export function MemoryDialog({ open, onClose, facts, api }: { open: boolean; onClose: () => void; facts: Fact[]; api: Api }) {
  const ref = useRef<HTMLDialogElement>(null);
  const [newText, setNewText] = useState("");
  const [newCat, setNewCat] = useState("other");
  const [editing, setEditing] = useState<number | null>(null);
  const [editText, setEditText] = useState("");
  const [confirmDelete, setConfirmDelete] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    if (open && !d.open) d.showModal();
    else if (!open && d.open) d.close();
  }, [open]);

  const run = async (fn: () => Promise<void>) => {
    setError(null);
    try {
      await fn();
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const add = (e: FormEvent) => {
    e.preventDefault();
    const text = newText.trim();
    if (!text) {
      setError("Write a fact first");
      return;
    }
    void run(async () => {
      await api.add(text, newCat);
      setNewText("");
    });
  };

  const grouped = CATEGORIES.map((c) => [c, facts.filter((f) => f.category === c)] as const).filter(([, l]) => l.length);

  return (
    <dialog
      ref={ref}
      onClose={onClose}
      onClick={(e) => e.target === ref.current && onClose()}
      className="w-[min(600px,calc(100vw-32px))] rounded-2xl border border-white/10 bg-ink-900 p-0 text-slate-200 shadow-2xl backdrop:bg-black/60 backdrop:backdrop-blur-sm"
    >
      <div className="flex items-center justify-between border-b border-white/5 px-5 py-4">
        <div>
          <h2 className="text-base font-semibold">Memory</h2>
          <p className="text-xs text-slate-400">What Kaira remembers about you. Kaira can change these too.</p>
        </div>
        <button className="icon-btn" onClick={onClose} aria-label="Close memory">
          <X className="h-4 w-4" />
        </button>
      </div>

      <div className="max-h-[60vh] space-y-5 overflow-y-auto px-5 py-4">
        {facts.length === 0 && (
          <p className="py-6 text-center text-sm text-slate-500">
            Nothing saved yet. Tell Kaira something like “remember I prefer tea”.
          </p>
        )}
        {grouped.map(([cat, list]) => (
          <section key={cat}>
            <h3 className="mb-2 text-[11px] font-medium uppercase tracking-[0.18em] text-slate-400">{LABEL[cat]}</h3>
            <ul className="space-y-1.5">
              {list.map((f) => (
                <li key={f.id} className="flex items-start gap-2 rounded-lg bg-white/[0.03] px-3 py-2">
                  {editing === f.id ? (
                    <form
                      className="flex flex-1 gap-2"
                      onSubmit={(e) => {
                        e.preventDefault();
                        const text = editText.trim();
                        if (!text) {
                          setError("A fact can't be empty");
                          return;
                        }
                        void run(async () => {
                          await api.edit(f.id, { text });
                          setEditing(null);
                        });
                      }}
                    >
                      <label htmlFor={`fact-${f.id}`} className="sr-only">Edit fact</label>
                      <input id={`fact-${f.id}`} className="input py-1.5" value={editText} autoFocus
                        onChange={(e) => { setEditText(e.target.value); setError(null); }} />
                      <button type="submit" className="icon-btn" aria-label="Save fact"><Check className="h-4 w-4" /></button>
                      <button type="button" className="icon-btn" onClick={() => setEditing(null)} aria-label="Cancel editing">
                        <X className="h-4 w-4" />
                      </button>
                    </form>
                  ) : (
                    <>
                      <div className="min-w-0 flex-1">
                        <p className="text-sm text-slate-200">{f.text}</p>
                        <p className="text-[11px] text-slate-500">
                          {f.source === "conversation" ? "Learned in conversation" : f.source === "import" ? "Imported" : "Added by you"}
                          {" · "}
                          {new Date(f.updated * 1000).toLocaleDateString([], { day: "numeric", month: "short", year: "numeric" })}
                        </p>
                      </div>
                      <label htmlFor={`cat-${f.id}`} className="sr-only">Category</label>
                      <select id={`cat-${f.id}`} value={f.category}
                        onChange={(e) => void run(() => api.edit(f.id, { category: e.target.value }))}
                        className="rounded-md border border-white/10 bg-ink-950/60 px-1.5 py-1 text-[11px] text-slate-300">
                        {CATEGORIES.map((c) => <option key={c} value={c}>{LABEL[c]}</option>)}
                      </select>
                      <button className="icon-btn" onClick={() => { setEditing(f.id); setEditText(f.text); }}
                        aria-label={`Edit "${f.text}"`}>
                        <Pencil className="h-4 w-4" />
                      </button>
                      {confirmDelete === f.id ? (
                        <button className="rounded-md bg-rose-500/20 px-2 py-1 text-xs text-rose-200"
                          onClick={() => void run(async () => { await api.remove(f.id); setConfirmDelete(null); })}>
                          Forget?
                        </button>
                      ) : (
                        <button className="icon-btn" onClick={() => setConfirmDelete(f.id)} aria-label={`Forget "${f.text}"`}>
                          <Trash2 className="h-4 w-4" />
                        </button>
                      )}
                    </>
                  )}
                </li>
              ))}
            </ul>
          </section>
        ))}
      </div>

      <form onSubmit={add} className="border-t border-white/5 px-5 py-4">
        <div className="flex gap-2">
          <label htmlFor="new-fact" className="sr-only">New fact</label>
          <input id="new-fact" className="input" placeholder="Add a fact, e.g. Prefers Celsius" value={newText}
            onChange={(e) => { setNewText(e.target.value); setError(null); }} />
          <label htmlFor="new-fact-cat" className="sr-only">Category</label>
          <select id="new-fact-cat" className="input w-36" value={newCat} onChange={(e) => setNewCat(e.target.value)}>
            {CATEGORIES.map((c) => <option key={c} value={c}>{LABEL[c]}</option>)}
          </select>
          <button type="submit" className="btn-primary" aria-label="Add fact"><Plus className="h-4 w-4" /></button>
        </div>
        {error && <p className="mt-2 text-[13px] text-rose-300" role="alert">{error}</p>}
      </form>
    </dialog>
  );
}
