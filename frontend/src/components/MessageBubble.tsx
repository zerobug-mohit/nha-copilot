import { useState } from "react";
import type {
  ChatResponse,
  ClarifyAnswer,
  ClarifyPayload,
  ConfirmAnswer,
  ConfirmPayload,
  StepEvent,
} from "../api";
import Avatar from "./Avatar";
import ChartView from "./ChartView";
import ConfirmCard from "./ConfirmCard";
import { followUps } from "../lib/followups";
import { joinChoices, togglePick } from "../lib/choices";
import FeedbackBar from "./FeedbackBar";
import HeadlineTile, { singleNumber } from "./HeadlineTile";
import ProgressPanel from "./ProgressPanel";
import ResultTable from "./ResultTable";
import SqlViewer from "./SqlViewer";
import SaveMetric from "./reports/SaveMetric";
import { metricName } from "../lib/reportFormat";

/** A pause in a streamed turn: clarifying questions or the confirm card. */
export interface TurnPause {
  clarify?: ClarifyPayload;
  confirm?: ConfirmPayload;
  answered?: string; // summary of the user's reply once answered/skipped
}

/** Live state of one streamed (LangGraph) turn. */
export interface TurnState {
  status: "running" | "paused" | "done" | "error";
  steps: StepEvent[];
  pauses: TurnPause[];
}

export interface ChatMessage {
  id?: string; // set on streamed assistant turns (updated in place)
  sender: "user" | "assistant";
  text: string;
  data?: ChatResponse;
  turn?: TurnState;
}

export default function MessageBubble({
  msg,
  index,
  query,
  onQuickReply,
  onClarify,
  onConfirm,
  onFeedback,
  role = "viewer",
  token,
  onMoreRows,
  onSaveMetric,
  onOpenReports,
  isEditing = false,
  editingText = "",
  onStartEdit,
  onEditChange,
  onSubmitEdit,
  onCancelEdit,
}: {
  msg: ChatMessage;
  index: number;
  query?: string;
  onQuickReply?: (text: string) => void;
  onClarify?: (index: number, answer: ClarifyAnswer, summary: string) => void;
  onConfirm?: (index: number, answer: ConfirmAnswer, summary: string) => void;
  onFeedback?: (queryId: string, rating: "up" | "down", reason?: string) => Promise<void>;
  /** The signed-in role: follow-ups it can't use are not offered. */
  role?: string;
  /** For the headline tile's after-the-answer comparison. */
  token?: string;
  /** Load the next page of a list cut at the guardrail cap; resolves when appended. */
  onMoreRows?: (queryId: string, offset: number) => Promise<void>;
  /** Keep this answer as one of the user's metrics (Report Builder). */
  onSaveMetric?: (queryId: string, name: string, description: string, meaning?: string) => Promise<void>;
  onOpenReports?: () => void;
  isEditing?: boolean;
  editingText?: string;
  onStartEdit?: (index: number) => void;
  onEditChange?: (text: string) => void;
  onSubmitEdit?: () => void;
  onCancelEdit?: () => void;
}) {
  const isUser = msg.sender === "user";
  const data = msg.data;
  // Rows shown in the table; "Next 100 rows" reveals loaded rows, then loads more (guardrail G3).
  const [shown, setShown] = useState(100);
  const [moreState, setMoreState] = useState<"idle" | "loading" | "error">("idle");

  if (isUser) {
    // Inline edit mode
    if (isEditing) {
      return (
        <div className="flex justify-end animate-in">
          <div className="w-full max-w-[80%]">
            <textarea
              autoFocus
              rows={2}
              value={editingText}
              onChange={(e) => onEditChange?.(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  onSubmitEdit?.();
                } else if (e.key === "Escape") {
                  onCancelEdit?.();
                }
              }}
              className="w-full resize-none rounded-lg border border-brand bg-surface px-3 py-2 text-sm text-ink outline-none focus:ring-2 focus:ring-brand/20"
            />
            <div className="mt-1 flex justify-end gap-2">
              <button
                onClick={onCancelEdit}
                className="rounded-full border border-line px-3 py-1 text-[12px] text-ink-muted hover:bg-surface-alt"
              >
                Cancel
              </button>
              <button
                onClick={onSubmitEdit}
                disabled={!editingText.trim()}
                className="rounded-full bg-brand px-3 py-1 text-[12px] font-semibold text-white hover:bg-brand-dark disabled:opacity-50"
              >
                Send
              </button>
            </div>
          </div>
        </div>
      );
    }
    // Normal user bubble with hover "edit" affordance
    return (
      <div className="group flex items-center justify-end gap-1.5 animate-in">
        {onStartEdit && (
          <button
            onClick={() => onStartEdit(index)}
            title="Edit & resend"
            aria-label="Edit message"
            className="opacity-0 transition group-hover:opacity-100 text-ink-faint hover:text-brand"
          >
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <path d="M12 20h9" />
              <path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z" />
            </svg>
          </button>
        )}
        <div className="max-w-[85%] whitespace-pre-wrap rounded-[18px] rounded-br-[4px] bg-surface-alt px-4 py-2.5 text-[15px] text-ink sm:max-w-[80%]">
          {msg.text}
        </div>
      </div>
    );
  }

  const turn = msg.turn;
  // A streamed turn that hasn't produced a final result yet: progress + pauses only.
  if (turn && !data) {
    return (
      <div className="flex justify-start gap-2 animate-in">
        <Avatar live={turn.status === "running" || turn.status === "paused"} />
        <div className="min-w-0 flex-1 pt-0.5">
          <ProgressPanel steps={turn.steps} active={turn.status === "running" || turn.status === "paused"}
            paused={turn.status === "paused"} />
          <TurnPauses
            pauses={turn.pauses}
            onClarify={onClarify ? (a, sm) => onClarify(index, a, sm) : undefined}
            onConfirm={onConfirm ? (a, sm) => onConfirm(index, a, sm) : undefined}
          />
          {msg.text && <div className="mt-1 whitespace-pre-wrap text-sm text-ink">{msg.text}</div>}
        </div>
      </div>
    );
  }

  const action = data?.action;
  const headline = action === "answer" ? singleNumber(data?.columns ?? [], data?.rows ?? []) : null;
  const tone =
    action === "error"
      ? "rounded-xl border border-danger-border bg-danger-bg px-4 py-3"
      : action === "out_of_scope" || action === "clarify"
      ? "rounded-xl border border-gold-border bg-gold-bg px-4 py-3"
      : "pt-0.5";

  const badge =
    action === "error"
      ? { label: "Could not answer", cls: "bg-danger/10 text-danger" }
      : action === "clarify"
      ? { label: "Needs clarification", cls: "bg-gold/10 text-gold" }
      : action === "out_of_scope"
      ? { label: "Out of scope", cls: "bg-gold/10 text-gold" }
      : null;

  // Example questions to offer for a "chat" or "out of scope" reply (incl. guardrail
  // refusals) — one click asks them, through the full pipeline like a typed question.
  const chatExamples =
    action === "chat" || action === "out_of_scope"
      ? (data?.options && data.options.length
          ? data.options
          : (data?.questions || []).map((q) => q.question)
        ).filter(Boolean).slice(0, 4)
      : [];

  return (
    <div className="flex justify-start gap-2 animate-in">
      <Avatar />
      <div className={`min-w-0 flex-1 ${tone}`}>
        {turn && <ProgressPanel steps={turn.steps} active={false} />}
        {turn && <TurnPauses pauses={turn.pauses} />}
        {badge && (
          <span className={`mb-1.5 inline-block rounded px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${badge.cls}`}>
            {badge.label}
          </span>
        )}
        <div className={`whitespace-pre-wrap text-[15px] text-ink ${turn?.pauses.length ? "mt-2.5" : ""}`}>{msg.text}</div>
        {data?.analysis && (
          <AnalysisBlock analysis={data.analysis} />
        )}
        {action === "clarify" && onQuickReply && (
          data?.questions && data.questions.length > 0 ? (
            <ClarifyForm questions={data.questions} onSubmit={(_a, text) => onQuickReply(text)} />
          ) : data?.options && data.options.length > 0 ? (
            <div className="mt-2 flex flex-wrap gap-1.5">
              {data.options.map((opt) => (
                <button
                  key={opt}
                  onClick={() => onQuickReply(opt)}
                  className="rounded-full border border-line-strong bg-surface px-3 py-1 text-[12.5px] font-medium text-ink-muted transition hover:border-brand hover:text-brand"
                >
                  {opt}
                </button>
              ))}
            </div>
          ) : null
        )}
        {(action === "chat" || action === "out_of_scope") && onQuickReply && chatExamples.length > 0 && (
          <div className="mt-2.5">
            <div className="mb-1 text-[11px] font-medium text-ink-faint">Try asking:</div>
            <div className="flex flex-wrap gap-1.5">
              {chatExamples.map((ex) => (
                <button
                  key={ex}
                  onClick={() => onQuickReply(ex)}
                  className="rounded-full border border-line-strong bg-surface px-3 py-1 text-left text-[12.5px] font-medium text-ink-muted transition hover:border-brand hover:text-brand"
                >
                  {ex}
                </button>
              ))}
            </div>
          </div>
        )}
        {action === "answer" && headline ? (
          <HeadlineTile label={headline.label} value={headline.value} queryId={data?.query_id} token={token} />
        ) : data?.chart && data.rows && data.rows.length > 1 ? (
          <ChartView spec={data.chart} rows={data.rows} columns={data.columns} query={query} />
        ) : (
          data?.columns && data.rows && data.rows.length > 0 && (
            <ResultTable columns={data.columns} rows={data.rows} query={query} shown={shown}
              moreOnServer={!!data.page?.has_more} />
          )
        )}
        {action === "answer" && (() => {
          const next = onQuickReply ? followUps(query, data?.columns ?? [], data?.rows ?? [], role, data?.context_chips ?? {}) : [];
          // "Next 100 rows": first the rows already loaded, then a page from the server (never past its ceiling).
          const rowsLoaded = data?.rows?.length ?? 0;
          const step = data?.page?.size ?? 100;
          const localMore = rowsLoaded > shown;
          const serverMore = !!(data?.page?.has_more && data.query_id && onMoreRows);
          const showMore = localMore || serverMore;
          const more = async () => {
            if (localMore) return setShown((n) => n + step);
            setMoreState("loading");
            try {
              await onMoreRows!(data!.query_id as string, rowsLoaded);
              setShown((n) => n + step);
              setMoreState("idle");
            } catch {
              setMoreState("error");
            }
          };
          const pill = "rounded-full border border-line-strong bg-surface px-3 py-1 text-[12.5px] font-medium text-ink-muted transition hover:border-brand hover:text-brand disabled:opacity-50";
          return (
            <>
              {(next.length > 0 || showMore) && (
                <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
                  <span className="text-[11px] font-medium text-ink-faint">Next:</span>
                  {showMore && (
                    <button type="button" onClick={more} disabled={moreState === "loading"} className={pill}>
                      {moreState === "loading" ? "Loading…" : `Next ${step} rows`}
                    </button>
                  )}
                  {next.map((f) => (
                    <button key={f.label} type="button" title={f.question} onClick={() => onQuickReply!(f.question)} className={pill}>
                      {f.label}
                    </button>
                  ))}
                </div>
              )}
              {moreState === "error" && (
                <p className="mt-1.5 text-[12px] text-warn">Couldn't load more rows. Please try again.</p>
              )}
              {data?.page?.limit_reached && !localMore && (
                <p className="mt-1.5 text-[12px] text-ink-muted">
                  This list stops at {data.page.max_rows.toLocaleString("en-IN")} rows, to keep bulk data out of the
                  tool. Narrow the question (for example to one district) to see others.
                </p>
              )}
            </>
          );
        })()}
        {data?.sql && <SqlViewer sql={data.sql} />}
        {action === "answer" && data?.query_id && data.sql && onSaveMetric && (() => {
          const confirmed = [...(turn?.pauses ?? [])].reverse().find((p) => p.confirm)?.confirm;
          const meaning = metricName(confirmed?.restatement || confirmed?.interpretation?.restatement || "") || undefined;
          return (
            <SaveMetric suggestName={(meaning || metricName(query || "")).slice(0, 80)} meaning={meaning}
              onSave={(name, desc) => onSaveMetric(data.query_id as string, name, desc, meaning)}
              onOpenReports={onOpenReports} />
          );
        })()}
        {action === "answer" && data?.query_id && onFeedback && (
          <FeedbackBar onSend={(r, reason) => onFeedback(data.query_id as string, r, reason)} />
        )}
      </div>
    </div>
  );
}

// Pauses inside a streamed turn: the open one is interactive, answered ones
// collapse to a one-line summary of what the user replied.
function TurnPauses({
  pauses,
  onClarify,
  onConfirm,
}: {
  pauses: TurnPause[];
  onClarify?: (answer: ClarifyAnswer, summary: string) => void;
  onConfirm?: (answer: ConfirmAnswer, summary: string) => void;
}) {
  if (!pauses.length) return null;
  return (
    <div className="space-y-2">
      {pauses.map((p, i) => {
        if (p.answered !== undefined) {
          return (
            <div key={i} className="flex items-start gap-1.5 text-[12px] text-ink-muted">
              <span className="font-medium text-ink-faint">{p.clarify ? "You answered:" : "You replied:"}</span>
              <span className="text-ink">{p.answered}</span>
            </div>
          );
        }
        if (p.clarify) {
          return (
            <div key={i} className="rounded-lg border border-gold-border bg-gold-bg p-3">
              <span className="mb-1 inline-block rounded bg-gold/10 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-gold">
                A few quick questions
              </span>
              {p.clarify.message && <div className="text-sm text-ink">{p.clarify.message}</div>}
              {onClarify && (
                <ClarifyForm
                  questions={p.clarify.questions}
                  onSubmit={(a) =>
                    onClarify(a, [...a.answers.map((x) => x.answer), a.note].filter(Boolean).join(" · "))
                  }
                />
              )}
            </div>
          );
        }
        if (p.confirm) {
          return onConfirm ? (
            <ConfirmCard
              key={i}
              interpretation={p.confirm.interpretation}
              restatement={p.confirm.restatement}
              onAnswer={onConfirm}
            />
          ) : null;
        }
        return null;
      })}
    </div>
  );
}

// Structured analysis: key insights + trends grounded in the fetched data.
function AnalysisBlock({
  analysis,
}: {
  analysis: { summary?: string; insights?: string[]; trends?: string[] };
}) {
  const insights = analysis.insights ?? [];
  const trends = analysis.trends ?? [];
  if (insights.length === 0 && trends.length === 0) return null;
  return (
    <div className="mt-3 space-y-2.5 rounded-xl bg-surface-alt px-4 py-3">
      {insights.length > 0 && (
        <div>
          <div className="mb-1 flex items-center gap-1.5 text-[12.5px] font-semibold text-brand">
            <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <path d="M9 18h6M10 22h4M12 2a7 7 0 0 0-4 12.7c.6.5 1 1.3 1 2.1h6c0-.8.4-1.6 1-2.1A7 7 0 0 0 12 2Z" />
            </svg>
            Key insights
          </div>
          <ul className="space-y-1">
            {insights.map((it, i) => (
              <li key={i} className="flex gap-2 text-[14px] text-ink-muted">
                <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-brand" />
                <span>{it}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {trends.length > 0 && (
        <div>
          <div className="mb-1 flex items-center gap-1.5 text-[12.5px] font-semibold text-brand">
            <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <path d="M3 17l6-6 4 4 8-8M21 7v5M21 7h-5" />
            </svg>
            Trends
          </div>
          <ul className="space-y-1">
            {trends.map((it, i) => (
              <li key={i} className="flex gap-2 text-[14px] text-ink-muted">
                <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-gold" />
                <span>{it}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

// A small "form" for a multi-question clarification: one option group per question
// plus an optional free-text detail, submitted together so the model gets
// everything it needs in one round.
function ClarifyForm({
  questions,
  onSubmit,
}: {
  questions: { question: string; options: string[]; multi?: boolean }[];
  onSubmit: (answer: ClarifyAnswer, text: string) => void;
}) {
  // Picks per question: one for single-select, any number for multi-select.
  const [answers, setAnswers] = useState<Record<number, string[]>>({});
  const [extra, setExtra] = useState("");

  const allAnswered = questions.every((_, i) => (answers[i] ?? []).length > 0);
  const canSubmit = allAnswered || extra.trim().length > 0;

  function pick(qi: number, opt: string) {
    const q = questions[qi];
    setAnswers((a) => ({ ...a, [qi]: q.multi ? togglePick(a[qi] ?? [], opt, q.options) : [opt] }));
  }

  function submit() {
    const structured: ClarifyAnswer = {
      answers: questions
        .map((q, i) => ((answers[i] ?? []).length ? { question: q.question, answer: joinChoices(answers[i]) } : null))
        .filter(Boolean) as { question: string; answer: string }[],
      note: extra.trim() || undefined,
    };
    const parts = structured.answers.map((a) => `${a.question} ${a.answer}`);
    if (extra.trim()) parts.push(extra.trim());
    const text = parts.join("; ");
    if (text) onSubmit(structured, text);
  }

  return (
    <div className="mt-2 space-y-3">
      {questions.map((q, qi) => (
        <div key={qi} role="group" aria-label={q.question}>
          <div className="text-[13px] font-medium text-ink">
            {q.question}
            {q.multi && <span className="ml-1.5 text-[12px] font-normal text-ink-faint">Pick one or more</span>}
          </div>
          <div className="mt-1.5 flex flex-wrap gap-1.5">
            {q.options.map((opt) => {
              const selected = (answers[qi] ?? []).includes(opt);
              return (
                <button
                  key={opt}
                  type="button"
                  onClick={() => pick(qi, opt)}
                  aria-pressed={selected}
                  className={`inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-[12.5px] font-medium transition ${
                    selected
                      ? "bg-brand text-white"
                      : "border border-line-strong bg-surface text-ink-muted hover:border-brand hover:text-brand"
                  }`}
                >
                  {q.multi && selected && (
                    <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
                      <path d="M5 12.5l4.5 4.5L19 7.5" />
                    </svg>
                  )}
                  {opt}
                </button>
              );
            })}
          </div>
        </div>
      ))}
      <div className="flex items-center gap-2">
        <input
          value={extra}
          onChange={(e) => setExtra(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && canSubmit) submit();
          }}
          placeholder="Add any other detail (optional)…"
          className="flex-1 rounded-full border border-line-strong bg-surface px-3 py-1.5 text-[12px] outline-none focus:border-brand focus:ring-2 focus:ring-brand/20"
        />
        <button
          onClick={submit}
          disabled={!canSubmit}
          className="shrink-0 rounded-full bg-brand px-4 py-1.5 text-[12px] font-semibold text-white transition hover:bg-brand-dark disabled:opacity-50"
        >
          Continue
        </button>
      </div>
    </div>
  );
}
