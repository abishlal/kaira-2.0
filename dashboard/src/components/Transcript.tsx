import { useEffect, useRef, useState, type FormEvent } from "react";
import { Send } from "lucide-react";
import type { Msg } from "../kaira";

export function Transcript({ messages, onSend, disabled }: { messages: Msg[]; onSend: (t: string) => void; disabled: boolean }) {
  const box = useRef<HTMLDivElement>(null);
  const [text, setText] = useState("");

  useEffect(() => {
    // Scroll only this box. scrollIntoView would also scroll the whole page on a phone.
    const el = box.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [messages]);

  // Stay on the newest message when the box changes size: phone keyboard, rotation, switching tabs.
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const ro = new ResizeObserver(() => { el.scrollTop = el.scrollHeight; });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    const t = text.trim();
    if (!t) return;
    onSend(t);
    setText("");
  };

  return (
    <section className="flex min-h-[110px] flex-1 flex-col" aria-label="Conversation">
      <div ref={box} className="-mr-2 min-h-0 flex-1 space-y-2.5 overflow-y-auto pr-2" aria-live="polite">
        {messages.length === 0 && (
          <p className="pt-4 text-center text-sm text-slate-400">What you two say shows up here.</p>
        )}
        {messages.map((m) => (
          <div key={m.id} className={m.role === "user" ? "flex justify-end" : "flex justify-start"}>
            <p
              className={`max-w-[88%] whitespace-pre-wrap break-words rounded-2xl px-3.5 py-2 text-sm leading-relaxed ${
                m.role === "user" ? "rounded-br-md bg-glow-cyan/15 text-cyan-50" : "rounded-bl-md bg-white/[0.05] text-slate-200"
              } ${m.interrupted ? "opacity-60" : ""}`}
            >
              {m.text}
              {!m.final && <span className="ml-0.5 inline-block h-3.5 w-1.5 animate-pulse bg-glow-teal align-middle" />}
            </p>
          </div>
        ))}
      </div>
      <form onSubmit={submit} className="mt-2.5 flex shrink-0 gap-2">
        <label htmlFor="composer" className="sr-only">Write to Kaira</label>
        <input
          id="composer"
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder="Write something…"
          autoComplete="off"
          disabled={disabled}
          className="input h-12 min-w-0 flex-1 text-base disabled:opacity-50"
        />
        <button type="submit" disabled={disabled || !text.trim()} className="btn-primary h-12 w-12 px-0" aria-label="Send">
          <Send className="h-4 w-4" />
        </button>
      </form>
    </section>
  );
}
