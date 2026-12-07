import { useEffect, useRef, useState } from "react";
import {
  fetchPlaces,
  NO_PLACES,
  sendFeedback,
  streamChat,
  type Places,
  type ChatResponse,
  type ClarifyAnswer,
  type ConfirmAnswer,
  type StreamEvent,
} from "../api";
import { useSpeechRecognition } from "../hooks/useSpeechRecognition";
import Avatar from "./Avatar";
import UnitsToggle from "./UnitsToggle";
import { applySuggestion, suggest } from "../lib/suggest";
import Explorer from "./Explorer";
import MessageBubble, { type ChatMessage, type TurnState } from "./MessageBubble";
import { mergeStep } from "./ProgressPanel";
import WeeklyReport from "./WeeklyReport";

const SUGGESTIONS = [
  "How many facilities are registered by ownership type?",
  "Scan & Share transactions by state",
  "Top bridges by active facility links",
  "Bihar mein kitne ABHA banaye gaye?",
];

const ROLE_LABEL: Record<string, string> = {
  viewer: "Viewer",
  analyst: "Analyst",
  senior_analyst: "Senior Analyst",
  admin: "Admin",
};

export default function ChatWindow({
  token,
  role,
  username,
  onLogout,
}: {
  token: string;
  role: string;
  username: string;
  onLogout: () => void;
}) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  // Ref, not state: stream callbacks need the latest id between renders.
  const sessionIdRef = useRef<string | null>(null);
  const [busy, setBusy] = useState(false);
  // Place names for suggestions, loaded once (never blocks the chat if it fails).
  const [places, setPlaces] = useState<Places>(NO_PLACES);
  useEffect(() => {
    let live = true;
    fetchPlaces(token).then((p) => live && setPlaces(p)).catch(() => {});
    return () => {
      live = false;
    };
  }, [token]);
  const [editingIndex, setEditingIndex] = useState<number | null>(null);
  const [editingText, setEditingText] = useState("");
  const [tab, setTab] = useState<"chat" | "explorer">("chat");
  const endRef = useRef<HTMLDivElement>(null);
  // Speech-to-text still needs one language hint; auto-pick from the browser
  // locale (Hindi locale -> hi-IN, otherwise Indian English which also handles
  // Hinglish). The text model detects language on its own regardless.
  const voiceLang =
    typeof navigator !== "undefined" && navigator.language?.toLowerCase().startsWith("hi")
      ? "hi-IN"
      : "en-IN";
  const { supported: voiceSupported, listening, start, stop } = useSpeechRecognition(
    voiceLang,
    setInput
  );

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, busy]);

  function startEdit(i: number) {
    setEditingIndex(i);
    setEditingText(messages[i].text);
  }
  function cancelEdit() {
    setEditingIndex(null);
    setEditingText("");
  }
  function submitEdit() {
    if (editingIndex === null || !editingText.trim() || busy) return;
    const i = editingIndex;
    const text = editingText;
    // Drop the edited message and everything after it, then resend.
    setMessages((m) => m.slice(0, i));
    setEditingIndex(null);
    setEditingText("");
    submit(text);
  }

  function patch(id: string, fn: (m: ChatMessage) => ChatMessage) {
    setMessages((ms) => ms.map((m) => (m.id === id ? fn(m) : m)));
  }
  function patchTurn(id: string, fn: (t: TurnState) => Partial<TurnState>, extra: Partial<ChatMessage> = {}) {
    patch(id, (m) => (m.turn ? { ...m, ...extra, turn: { ...m.turn, ...fn(m.turn) } } : m));
  }

  /** Stream one turn (or a resume) into the assistant message `id`. */
  async function runStream(id: string, body: { message?: string; resume?: ClarifyAnswer | ConfirmAnswer }) {
    setBusy(true);
    let finished = false;
    const fail = (message: string) => {
      const data: ChatResponse = {
        session_id: sessionIdRef.current ?? "",
        action: "error",
        message,
        columns: [],
        rows: [],
        context_chips: {},
      };
      patchTurn(
        id,
        (t) => ({
          status: "error",
          steps: t.steps.map((s) => (s.status === "running" ? { ...s, status: "error" as const } : s)),
        }),
        { text: message, data }
      );
    };
    try {
      await streamChat(token, { ...body, session_id: sessionIdRef.current }, (e: StreamEvent) => {
        switch (e.event) {
          case "session":
            sessionIdRef.current = e.data.session_id;
            break;
          case "step":
            patchTurn(id, (t) => ({ steps: mergeStep(t.steps, e.data) }));
            break;
          case "clarify":
            finished = true;
            patchTurn(id, (t) => ({ status: "paused", pauses: [...t.pauses, { clarify: e.data }] }));
            break;
          case "confirm":
            finished = true;
            patchTurn(id, (t) => ({ status: "paused", pauses: [...t.pauses, { confirm: e.data }] }));
            break;
          case "result":
            finished = true;
            patchTurn(id, () => ({ status: "done" }), {
              text: e.data.answer ?? e.data.message ?? "(no response)",
              data: e.data,
            });
            break;
          case "error":
            finished = true;
            if (e.data.guard && body.resume) {
              // A reply refused by a guardrail: the question or card is still waiting — say why, keep it open.
              patchTurn(
                id,
                (t) => ({
                  status: t.pauses.length ? "paused" : "error",
                  // reopen the card that was just answered, so the user can reply again
                  pauses: t.pauses.map((p, i) => (i === t.pauses.length - 1 ? { ...p, answered: undefined } : p)),
                }),
                { text: e.data.message }
              );
            } else {
              fail(e.data.message);
            }
            break;
        }
      });
      if (!finished) fail("The connection ended before an answer arrived. Please try again.");
    } catch (err) {
      fail(`Error: ${(err as Error).message}`);
    } finally {
      setBusy(false);
    }
  }

  async function submit(text: string) {
    if (!text.trim() || busy) return;
    const id = `a-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
    setMessages((ms) => [
      // A new question abandons any question still waiting for an answer.
      ...ms.map((m) =>
        m.turn?.status === "paused"
          ? {
              ...m,
              turn: {
                ...m.turn,
                status: "done" as const,
                pauses: m.turn.pauses.map((p) =>
                  p.answered === undefined ? { ...p, answered: "— continued in your next message" } : p
                ),
              },
            }
          : m
      ),
      { sender: "user", text },
      { id, sender: "assistant", text: "", turn: { status: "running", steps: [], pauses: [] } },
    ]);
    setInput("");
    await runStream(id, { message: text });
  }

  /** Answer the open pause (clarify or confirm) of message `index`. */
  function answerPause(index: number, resume: ClarifyAnswer | ConfirmAnswer, summary: string) {
    const msg = messages[index];
    if (!msg?.id || busy) return;
    patchTurn(msg.id, (t) => ({
      status: "running",
      pauses: t.pauses.map((p) => (p.answered === undefined ? { ...p, answered: summary } : p)),
    }), { text: "" }); // clears an earlier guardrail note
    runStream(msg.id, { resume });
  }

  // Word completion for the question box (places + measures), from the place list loaded above.
  const hints = busy || listening ? [] : suggest(input, places);
  return (
    <div className="flex h-full flex-col">
      {/* Header */}
      <header className="flex items-center justify-between border-b border-line bg-surface px-5 py-3">
        <div className="flex items-center gap-2.5">
          <div className="flex h-8 w-8 items-center justify-center rounded bg-brand text-[11px] font-bold text-white">
            NHA
          </div>
          <div>
            <h1 className="text-sm font-semibold leading-tight text-ink">
              NHA Analytics Co-Pilot
            </h1>
            <p className="text-[11px] leading-tight text-ink-faint">
              ABDM digital-adoption analytics
            </p>
          </div>
        </div>
        <div className="flex overflow-hidden rounded-full border border-line text-[13px]">
          {([
            { key: "chat", label: "Chat with Data" },
            { key: "explorer", label: "Data Explorer" },
          ] as const).map((t) => (
            <button
              key={t.key}
              onClick={() => setTab(t.key)}
              className={`px-4 py-1.5 font-medium transition ${
                tab === t.key ? "bg-brand text-white" : "bg-surface text-ink-muted hover:bg-brand-light"
              }`}
            >
              {t.label}
            </button>
          ))}
        </div>
        <div className="flex items-center gap-3">
          <UnitsToggle />
          <WeeklyReport token={token} />
          <span className="hidden rounded-full border border-line bg-surface-alt px-2.5 py-0.5 text-[11px] font-medium text-ink-muted sm:inline">
            {username} · {ROLE_LABEL[role] ?? role}
          </span>
          <button
            onClick={onLogout}
            className="text-[12px] font-medium text-brand transition hover:text-brand-dark"
          >
            Sign out
          </button>
        </div>
      </header>

      {tab === "explorer" ? (
        <div className="flex-1 overflow-y-auto">
          <Explorer
            token={token}
            onExplore={(q) => {
              setTab("chat");
              submit(q);
            }}
          />
        </div>
      ) : (
        <div className="mx-auto flex w-full max-w-3xl flex-1 flex-col overflow-hidden">
      {/* Messages */}
      <main className="flex-1 space-y-4 overflow-y-auto px-5 py-5">
        {messages.length === 0 && (
          <div className="mx-auto max-w-lg pt-8">
            <div className="rounded-lg border border-line bg-surface p-5 shadow-soft">
              <h2 className="text-sm font-semibold text-ink">Ask a question</h2>
              <p className="mt-1 text-[13px] text-ink-muted">
                Plain English works — the co-pilot picks the right ABDM data
                (registrations, ABHA, linking, or transactions) and shows the SQL it used.
              </p>
              <div className="mt-4 grid gap-2">
                {SUGGESTIONS.map((s) => (
                  <button
                    key={s}
                    onClick={() => submit(s)}
                    className="group flex items-center justify-between rounded border border-line bg-surface px-3 py-2 text-left text-[13px] text-ink transition-all duration-150 hover:-translate-y-0.5 hover:border-brand hover:bg-brand-light/40 hover:shadow-soft active:translate-y-0"
                  >
                    <span>{s}</span>
                    <span className="text-ink-faint transition-transform duration-150 group-hover:translate-x-0.5 group-hover:text-brand">
                      →
                    </span>
                  </button>
                ))}
              </div>
            </div>
          </div>
        )}
        {messages.map((m, i) => (
          <MessageBubble
            key={i}
            index={i}
            msg={m}
            query={messages[i - 1]?.text}
            isEditing={editingIndex === i}
            editingText={editingText}
            onStartEdit={busy ? undefined : startEdit}
            onEditChange={setEditingText}
            onSubmitEdit={submitEdit}
            onCancelEdit={cancelEdit}
            onQuickReply={(text) => submit(text)}
            onFeedback={(queryId, rating, reason) => sendFeedback(token, queryId, rating, reason)}
            role={role}
            token={token}
            onClarify={answerPause}
            onConfirm={answerPause}
            onDrill={(value, dimension) => {
              // Compose a self-contained drill query using the question that
              // produced this chart (the preceding user message).
              const origin = messages[i - 1]?.text ?? "";
              submit(`${origin} — specifically for ${value}, broken down by ${dimension}`.trim());
            }}
          />
        ))}
        <div ref={endRef} />
      </main>

      {/* Composer */}
      <footer className="border-t border-line bg-surface px-5 py-3">
        {hints.length > 0 && (
          <div className="mb-2 flex flex-wrap items-center gap-1.5 text-[12px]" aria-label="Suggestions">
            {hints.map((h, i) => (
              <button
                key={h.label}
                type="button"
                onMouseDown={(e) => e.preventDefault() /* keep focus in the box */}
                onClick={() => setInput(applySuggestion(input, h))}
                className="rounded-full border border-line bg-surface-alt px-2.5 py-0.5 text-ink transition hover:border-brand hover:text-brand-dark"
              >
                {h.label}
                {i === 0 && <span className="ml-1.5 text-[10px] text-ink-faint">Tab</span>}
              </button>
            ))}
          </div>
        )}
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (listening) stop();
            submit(input);
          }}
          className="flex items-center gap-2"
        >
          {voiceSupported && (
            <button
              type="button"
              onClick={() => (listening ? stop() : start())}
              title={listening ? "Stop listening" : "Speak your question (English, हिंदी, or Hinglish)"}
              aria-label="Voice input"
              className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-full border transition ${
                listening
                  ? "border-danger bg-danger text-white pulse-glow"
                  : "border-line-strong bg-surface text-ink-muted hover:border-brand hover:text-brand"
              }`}
            >
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                <rect x="9" y="2" width="6" height="12" rx="3" />
                <path d="M5 10a7 7 0 0 0 14 0M12 17v4" />
              </svg>
            </button>
          )}
          <input
            className="flex-1 rounded-full border border-line-strong bg-surface px-4 py-2.5 text-sm outline-none transition focus:border-brand focus:ring-2 focus:ring-brand/20"
            placeholder={listening ? "Listening… speak now" : "Ask in English, हिंदी, or Hinglish — type or use the mic"}
            value={input}
            maxLength={1000}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Tab" && hints.length > 0) {
                e.preventDefault();
                setInput(applySuggestion(input, hints[0]));
              }
            }}
          />
          <button
            type="submit"
            disabled={busy || !input.trim()}
            className="rounded-full bg-brand px-5 py-2.5 text-sm font-semibold text-white shadow-soft transition-all duration-150 hover:bg-brand-dark hover:shadow-pop active:scale-95 disabled:scale-100 disabled:opacity-50"
          >
            Send
          </button>
        </form>
        <p className="mt-1.5 text-center text-[11px] text-ink-muted" role="note">
          AI-generated responses may contain inaccuracies. Please verify the results before taking actions.
        </p>
      </footer>
        </div>
      )}
    </div>
  );
}
