import { Bot, ChevronDown, Send, Sparkles, User } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { Badge, Button, Card, Input } from "../../components/ui";
import { api, errorMessage } from "../../lib/api";
import { cx } from "../../lib/cx";
import type { Tone } from "../../lib/format";
import type { SupportAnswer } from "../../lib/types";

const QUICK_QUESTIONS = ["Where is my order?", "Why is it late?"];

const PROVIDER_LABEL: Record<SupportAnswer["provider"], string> = {
  rules: "Rules engine",
  anthropic: "Claude",
  openai: "LLM",
};

const OK_DELAY_CODES = new Set(["ON_TRACK", "DELIVERED_ON_TIME"]);

type Message =
  | { id: number; role: "user"; text: string }
  | { id: number; role: "assistant"; answer: SupportAnswer }
  | { id: number; role: "error"; text: string };

function delayTone(answer: SupportAnswer): Tone {
  if (answer.delay.is_late) return "red";
  return OK_DELAY_CODES.has(answer.delay.code) ? "green" : "amber";
}

function AnswerBubble({ answer }: { answer: SupportAnswer }) {
  const minutesLate = answer.delay.minutes_late;
  return (
    <div className="max-w-[92%] rounded-2xl rounded-tl-sm bg-slate-100 px-3.5 py-2.5">
      <p className="text-sm leading-relaxed text-slate-800">{answer.answer}</p>
      <div className="mt-2 flex flex-wrap items-center gap-1.5">
        <Badge tone="slate">
          <Sparkles className="size-3" />
          {PROVIDER_LABEL[answer.provider]}
        </Badge>
        <Badge tone={delayTone(answer)}>
          {answer.delay.label}
          {answer.delay.is_late && minutesLate != null ? ` · ${Math.round(minutesLate)} min late` : ""}
        </Badge>
      </div>
      <details className="group mt-2">
        <summary className="flex cursor-pointer list-none items-center gap-1 text-[11px] font-medium text-slate-500 hover:text-slate-700">
          <ChevronDown className="size-3 transition-transform group-open:rotate-180" />
          How this was answered
        </summary>
        <ul className="mt-1.5 space-y-1 border-l-2 border-slate-200 pl-2.5 text-[11px] text-slate-500">
          {answer.tool_calls.map((call, i) => (
            <li key={`${call.name}-${i}`}>
              <code className="text-slate-700">{call.name}</code> {call.by === "llm" ? "(called by the model)" : "(server)"}
            </li>
          ))}
          <li>
            Guardrail: <span className="text-slate-700">{answer.guardrail.replaceAll("_", " ")}</span>
            {answer.grounded ? " · grounded in live order data" : ""}
          </li>
        </ul>
      </details>
    </div>
  );
}

/** AI support for one order. Answers come from tool calls on real order data (POST /api/support/ask). */
export function SupportChat({ orderId, token }: { orderId: string; token: string }) {
  const [messages, setMessages] = useState<Message[]>([]);
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const nextId = useRef(1);
  const endRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }, [messages, sending]);

  const ask = async (question: string) => {
    const text = question.trim();
    if (!text || sending) return;
    setMessages((m) => [...m, { id: nextId.current++, role: "user", text }]);
    setDraft("");
    setSending(true);
    try {
      const answer = await api.ask(token, orderId, text);
      setMessages((m) => [...m, { id: nextId.current++, role: "assistant", answer }]);
    } catch (err) {
      setMessages((m) => [...m, { id: nextId.current++, role: "error", text: errorMessage(err) }]);
    } finally {
      setSending(false);
    }
  };

  const submit = (e: FormEvent) => {
    e.preventDefault();
    void ask(draft);
  };

  return (
    <Card title="Help with this order" subtitle="AI support, answered from live order data" icon={Bot}>
      <div className="max-h-96 space-y-3 overflow-y-auto pr-1" aria-live="polite">
        {messages.length === 0 && (
          <p className="rounded-lg bg-slate-50 px-3 py-2.5 text-xs leading-relaxed text-slate-500">
            Ask where your order is or why it is taking longer. Answers are built from the order&apos;s real status, rider location and
            timeline, never guessed.
          </p>
        )}
        {messages.map((m) =>
          m.role === "user" ? (
            <div key={m.id} className="flex justify-end gap-2">
              <p className="max-w-[85%] rounded-2xl rounded-tr-sm bg-brand-600 px-3.5 py-2 text-sm text-white">{m.text}</p>
              <User className="mt-1.5 size-4 shrink-0 text-slate-300" aria-hidden />
            </div>
          ) : m.role === "assistant" ? (
            <div key={m.id} className="flex gap-2">
              <Bot className="mt-1.5 size-4 shrink-0 text-brand-500" aria-hidden />
              <AnswerBubble answer={m.answer} />
            </div>
          ) : (
            <div key={m.id} role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">
              Could not get an answer: {m.text}
            </div>
          ),
        )}
        {sending && (
          <div className="flex items-center gap-2 pl-6 text-xs text-slate-500">
            <span className="flex gap-1" aria-hidden>
              {[0, 150, 300].map((delay) => (
                <span key={delay} className="size-1.5 animate-bounce rounded-full bg-slate-300" style={{ animationDelay: `${delay}ms` }} />
              ))}
            </span>
            Checking your order...
          </div>
        )}
        <div ref={endRef} />
      </div>

      <div className="mt-4 flex flex-wrap gap-2">
        {QUICK_QUESTIONS.map((q) => (
          <button
            key={q}
            type="button"
            disabled={sending}
            onClick={() => void ask(q)}
            className={cx(
              "rounded-full border border-slate-200 bg-white px-3 py-1 text-xs font-medium text-slate-700 transition-colors",
              "hover:border-brand-200 hover:bg-brand-50 hover:text-brand-700 disabled:opacity-50",
            )}
          >
            {q}
          </button>
        ))}
      </div>
      <form onSubmit={submit} className="mt-3 flex gap-2">
        <label htmlFor="support-question" className="sr-only">
          Ask about this order
        </label>
        <Input
          id="support-question"
          value={draft}
          maxLength={1000}
          placeholder="Ask about this order..."
          onChange={(e) => setDraft(e.target.value)}
          disabled={sending}
        />
        <Button type="submit" icon={Send} disabled={!draft.trim()} loading={sending} aria-label="Send question" />
      </form>
    </Card>
  );
}
