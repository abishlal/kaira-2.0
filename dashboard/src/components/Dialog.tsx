import { useEffect, useRef, type ReactNode } from "react";
import { X } from "lucide-react";

/** A window over the page. Escape, the cross and a click next to it close it. */
export function Dialog({ title, open, onClose, children }: { title: string; open: boolean; onClose: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);

  useEffect(() => {
    const d = ref.current;
    if (open && !d?.open) d?.showModal();
    else if (!open && d?.open) d.close();
  }, [open]);

  return (
    <dialog ref={ref} onClose={onClose} onClick={(e) => e.target === ref.current && onClose()} aria-label={title}
      className="w-[min(480px,calc(100vw-32px))] rounded-2xl border border-white/10 bg-ink-900 p-0 text-slate-200 shadow-2xl backdrop:bg-black/60 backdrop:backdrop-blur-sm">
      <div className="flex items-center justify-between border-b border-white/5 py-3 pl-5 pr-3">
        <h2 className="text-base font-semibold">{title}</h2>
        <button className="icon-btn h-10 w-10" onClick={onClose} aria-label={`Close ${title.toLowerCase()}`}><X className="h-4 w-4" /></button>
      </div>
      {open && children}
    </dialog>
  );
}
