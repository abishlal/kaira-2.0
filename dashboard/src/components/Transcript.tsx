import { useEffect, useRef, useState, type FormEvent } from "react";
import { MessageSquare, Send } from "lucide-react";
import type { Msg } from "../kaira";
import { Panel } from "./Panel";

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
    <Panel title="Conversation" icon={<MessageSquare className="h-3.5 w-3.5" />} className="min-h-0 flex-1">
      <div className="flex h-full flex-col">
        <div ref={box} className="-mr-2 min-h-0 flex-1 space-y-3 overflow-y-auto pr-2" aria-live="polite">
          {messages.length === 0 && (
            <p className="pt-6 text-center text-sm text-slate-500">Your conversation shows up here.</p>
          )}
          {messages.map((m) => (
            <div key={m.id} className={m.role === "user" ? "flex justify-end" : "flex justify-start"}>
              <p
                className={`max-w-[88%] whitespace-pre-wrap rounded-2xl px-3.5 py-2 text-sm leading-relaxed ${
                  m.role === "user"
                    ? "rounded-br-md bg-glow-cyan/15 text-cyan-50"
                    : "rounded-bl-md bg-white/[0.05] text-slate-200"
                } ${m.interrupted ? "opacity-60" : ""}`}
              >
                {m.text}
                {!m.final && <span className="ml-0.5 inline-block h-3.5 w-1.5 animate-pulse bg-glow-teal align-middle" />}
              </p>
            </div>
          ))}
        </div>
        <form onSubmit={submit} className="mt-3 flex gap-2">
          <label htmlFor="composer" className="sr-only">Message Kaira</label>
          <input
            id="composer"
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder="Type to Kaira…"
            autoComplete="off"
            disabled={disabled}
            className="min-w-0 flex-1 rounded-xl border border-white/10 bg-ink-950/60 px-3.5 py-2.5 text-base text-slate-100 lg:text-sm placeholder:text-slate-500 focus:border-glow-cyan/60 focus:outline-none disabled:opacity-50"
          />
          <button type="submit" disabled={disabled || !text.trim()} className="btn-primary" aria-label="Send">
            <Send className="h-4 w-4" />
          </button>
        </form>
      </div>
    </Panel>
  );
}
