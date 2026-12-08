import { useEffect, useRef, useState } from "react";
import {
  fetchPage,
  fetchPlaces,
  NO_PLACES,
  saveMetric,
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
import OrbMark from "./OrbMark";
import nhaLogo from "../assets/logos/nha.svg";
import abdmLogo from "../assets/logos/abdm.png";
import { applySuggestion, suggest } from "../lib/suggest";
import Explorer from "./Explorer";
import MessageBubble, { type ChatMessage, type TurnState } from "./MessageBubble";
import { mergeStep } from "./ProgressPanel";
import ReportBuilder from "./reports/ReportBuilder";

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
  const [menuOpen, setMenuOpen] = useState(false);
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
  const [tab, setTab] = useState<Tab>("chat");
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
  /** Append the next page of a list answer (guardrail-capped) to message `index`. */
  async function loadMoreRows(index: number, queryId: string, offset: number) {
    const r = await fetchPage(token, queryId, offset);
    setMessages((ms) =>
      ms.map((m, i) =>
        i === index && m.data && m.data.page
          ? { ...m, data: { ...m.data, rows: [...m.data.rows, ...r.rows],
              page: { ...m.data.page, offset: r.offset, has_more: r.has_more, limit_reached: r.limit_reached } } }
          : m
      )
    );
  }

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
      <header className="border-b border-line bg-surface">
        {/* Wide screens: equal side columns keep the tabs on the window's centre line */}
        <div className="flex h-14 items-center gap-3 px-3.5 sm:h-16 sm:px-6 lg:grid lg:grid-cols-[1fr_auto_1fr]">
          <div className="flex min-w-0 items-center gap-2.5 sm:gap-3.5 lg:min-w-max lg:justify-self-start">
            <img src={nhaLogo} alt="National Health Authority" className="h-[26px] w-auto sm:h-[34px]" />
            <span className="h-6 w-px bg-line sm:h-8" aria-hidden />
            <img src={abdmLogo} alt="Ayushman Bharat Digital Mission" className="h-7 w-auto sm:h-9" />
            <div className="min-w-0 pl-0.5">
              <h1 className="truncate text-[13.5px] font-semibold leading-tight text-ink sm:text-[15px]">
                NHA Analytics Co-Pilot
              </h1>
              <p className="hidden text-[12px] leading-tight text-ink-faint sm:block">
                ABDM digital-adoption analytics
              </p>
            </div>
          </div>
          <TabSwitch tab={tab} onChange={setTab} className="mx-auto hidden md:flex lg:mx-0" />
          <div className="ml-auto flex items-center gap-2.5 md:ml-0 lg:justify-self-end">
            <span className="hidden rounded-full bg-surface-alt px-3 py-1 text-[12.5px] text-ink-muted lg:inline">
              {username} · {ROLE_LABEL[role] ?? role}
            </span>
            <button
              onClick={onLogout}
              className="hidden text-[13px] font-medium text-brand transition hover:text-brand-dark sm:inline"
            >
              Sign out
            </button>
            {/* Phones: the role and Sign out live in a small menu */}
            <div className="relative sm:hidden">
              <button
                type="button"
                onClick={() => setMenuOpen((o) => !o)}
                aria-label="Menu"
                aria-expanded={menuOpen}
                className="flex h-9 w-9 items-center justify-center rounded-lg text-ink-muted hover:bg-surface-alt"
              >
                <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
                  <path d="M4 7h16M4 12h16M4 17h16" />
                </svg>
              </button>
              {menuOpen && (
                <>
                  <div className="fixed inset-0 z-10" onClick={() => setMenuOpen(false)} />
                  <div className="absolute right-0 z-20 mt-2 w-56 rounded-lg border border-line bg-surface p-1.5 shadow-pop animate-in">
                    <div className="px-3 py-2 text-[12.5px] text-ink-muted">
                      {username} · {ROLE_LABEL[role] ?? role}
                    </div>
                    <button
                      onClick={onLogout}
                      className="w-full rounded-md px-3 py-2 text-left text-[13.5px] font-medium text-brand hover:bg-surface-alt"
                    >
                      Sign out
                    </button>
                  </div>
                </>
              )}
            </div>
          </div>
        </div>
        <div className="px-3.5 pb-2.5 md:hidden">
          <TabSwitch tab={tab} onChange={setTab} className="flex w-full" stretch />
        </div>
      </header>

      {tab === "reports" ? (
        <div className="min-h-0 flex-1">
          <ReportBuilder token={token} username={username} onBuildMetric={() => setTab("chat")} />
        </div>
      ) : tab === "explorer" ? (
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
      <main className="flex-1 space-y-5 overflow-y-auto px-3.5 py-5 sm:px-5">
        {messages.length === 0 && (
          <div className="mx-auto max-w-[620px] pt-10 text-center sm:pt-20">
            <OrbMark size={96} className="mx-auto mb-4 !h-20 !w-20 sm:!h-24 sm:!w-24" />
            <h2 className="text-[22px] font-semibold tracking-[-0.01em] text-ink sm:text-[26px]">
              Ask about ABDM adoption data
            </h2>
            <p className="mx-auto mt-1.5 max-w-[52ch] text-[14.5px] text-ink-muted">
              Plain English, हिंदी or Hinglish. The co-pilot picks the right data, asks when something is
              unclear, and shows the query it used.
            </p>
            <div className="mt-7 grid gap-2.5 text-left sm:grid-cols-2">
              {SUGGESTIONS.map((s) => (
                <button
                  key={s}
                  onClick={() => submit(s)}
                  className="group flex items-start justify-between gap-2 rounded-xl border border-line bg-surface px-3.5 py-3 text-left text-[14px] text-ink-muted transition hover:border-brand/50 hover:bg-brand-light/50 hover:text-ink"
                >
                  <span>{s}</span>
                  <svg className="mt-0.5 shrink-0 text-ink-faint transition group-hover:translate-x-0.5 group-hover:text-brand" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
                    <path d="M5 12h14M13 6l6 6-6 6" />
                  </svg>
                </button>
              ))}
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
            onMoreRows={(queryId, offset) => loadMoreRows(i, queryId, offset)}
            onSaveMetric={async (queryId, name, description, meaning) => {
              await saveMetric(token, { query_id: queryId, name, description, meaning });
            }}
            onOpenReports={() => setTab("reports")}
            onClarify={answerPause}
            onConfirm={answerPause}
          />
        ))}
        <div ref={endRef} />
      </main>

      {/* Composer */}
      <footer className="bg-surface px-3 pb-3 pt-2 sm:px-5">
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
          className="flex items-center gap-1.5 rounded-[26px] border border-line-strong bg-surface py-1.5 pl-1.5 pr-1.5 shadow-pop transition focus-within:border-brand focus-within:ring-2 focus-within:ring-brand/15"
        >
          {voiceSupported && (
            <button
              type="button"
              onClick={() => (listening ? stop() : start())}
              title={listening ? "Stop listening" : "Speak your question (English, हिंदी, or Hinglish)"}
              aria-label="Voice input"
              className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-full transition ${
                listening
                  ? "bg-danger text-white pulse-glow"
                  : "text-ink-muted hover:bg-surface-alt hover:text-brand"
              }`}
            >
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                <rect x="9" y="2" width="6" height="12" rx="3" />
                <path d="M5 10a7 7 0 0 0 14 0M12 17v4" />
              </svg>
            </button>
          )}
          <input
            className="min-w-0 flex-1 bg-transparent px-1.5 py-2 text-[14.5px] text-ink sm:px-2 sm:text-[15px] outline-none placeholder:text-ink-faint focus-visible:outline-none"
            aria-label="Your question"
            placeholder={listening ? "Listening… speak now" : "Ask in English, हिंदी or Hinglish"}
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
            className="flex shrink-0 items-center gap-1.5 rounded-full bg-brand px-4 py-2 text-sm font-semibold text-white transition-all duration-150 hover:bg-brand-dark active:scale-95 disabled:scale-100 disabled:opacity-40"
          >
            Send
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
              <path d="M5 12h14M13 6l6 6-6 6" />
            </svg>
          </button>
        </form>
        <p className="mt-2 text-center text-[11.5px] text-ink-muted" role="note">
          AI-generated responses may contain inaccuracies. Please verify the results before taking actions.
        </p>
      </footer>
        </div>
      )}
    </div>
  );
}


/** "Chat with Data / Data Explorer" as a segmented control. */
type Tab = "chat" | "explorer" | "reports";

function TabSwitch({
  tab,
  onChange,
  className = "",
  stretch = false,
}: {
  tab: Tab;
  onChange: (t: Tab) => void;
  className?: string;
  stretch?: boolean;
}) {
  return (
    <div className={`rounded-[10px] bg-surface-alt p-[3px] ${className}`} role="tablist" aria-label="Section">
      {([
        { key: "chat", label: "Chat with Data" },
        { key: "explorer", label: "Data Explorer" },
        { key: "reports", label: "Report Builder" },
      ] as const).map((t) => (
        <button
          key={t.key}
          role="tab"
          aria-selected={tab === t.key}
          onClick={() => onChange(t.key)}
          className={`rounded-lg px-4 py-1.5 text-[13.5px] font-medium transition ${stretch ? "flex-1" : ""} ${
            tab === t.key ? "bg-surface text-brand shadow-soft" : "text-ink-muted hover:text-ink"
          }`}
        >
          {t.label}
        </button>
      ))}
    </div>
  );
}
