import { useState } from "react";

const REASONS = ["Wrong number", "Misread my question", "Wrong place or period", "Hard to understand"];

/**
 * 👍 / 👎 on an answer. Sent after the answer is shown, on its own request —
 * it never affects how answers are made. A 👎 offers quick reasons (optional).
 */
export default function FeedbackBar({
  onSend,
}: {
  onSend: (rating: "up" | "down", reason?: string) => Promise<void>;
}) {
  const [rating, setRating] = useState<"up" | "down" | null>(null);
  const [asking, setAsking] = useState(false);
  const [note, setNote] = useState("");
  const [state, setState] = useState<"idle" | "sent" | "failed">("idle");

  async function send(r: "up" | "down", reason?: string) {
    setRating(r);
    try {
      await onSend(r, reason);
      setState("sent");
    } catch {
      setState("failed");
    }
  }

  const btn = (r: "up" | "down", label: string, path: string) => (
    <button
      type="button"
      aria-label={label}
      title={label}
      aria-pressed={rating === r}
      onClick={() => {
        if (r === "down") {
          setRating("down");
          setAsking(true);
          void send("down");
        } else {
          setAsking(false);
          void send("up");
        }
      }}
      className={`rounded p-1 transition ${
        rating === r ? "bg-brand-light text-brand-dark" : "text-ink-faint hover:bg-surface-alt hover:text-ink"
      }`}
    >
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
        <path d={path} />
      </svg>
    </button>
  );

  return (
    <div className="mt-2 text-[11.5px] text-ink-muted">
      <div className="flex items-center gap-1">
        <span className="mr-1 text-ink-faint">Was this helpful?</span>
        {btn("up", "Helpful", "M7 10v11M7 10l4-8a2 2 0 0 1 3 2l-1 5h5.5a2 2 0 0 1 2 2.4l-1.4 7A2 2 0 0 1 17.1 21H7M7 10H4v11h3")}
        {btn("down", "Not helpful", "M17 14V3M17 14l-4 8a2 2 0 0 1-3-2l1-5H5.5a2 2 0 0 1-2-2.4l1.4-7A2 2 0 0 1 6.9 3H17M17 14h3V3h-3")}
        {state === "sent" && !asking && <span className="ml-1 text-good-text">Thanks for the feedback</span>}
        {state === "failed" && <span className="ml-1 text-warn">Couldn't save that, please try again</span>}
      </div>
      {asking && (
        <div className="mt-1.5 flex flex-wrap items-center gap-1.5 animate-in">
          <span className="text-ink-faint">What went wrong?</span>
          {REASONS.map((r) => (
            <button
              key={r}
              type="button"
              onClick={() => {
                setAsking(false);
                void send("down", r);
              }}
              className="rounded-full border border-line bg-surface px-2.5 py-0.5 text-ink transition hover:border-brand hover:text-brand-dark"
            >
              {r}
            </button>
          ))}
          <form
            onSubmit={(e) => {
              e.preventDefault();
              setAsking(false);
              void send("down", note.trim() || undefined);
            }}
            className="flex items-center gap-1"
          >
            <input
              value={note}
              maxLength={500}
              onChange={(e) => setNote(e.target.value)}
              placeholder="Or tell us more"
              className="w-40 rounded-full border border-line bg-surface px-2.5 py-0.5 outline-none focus:border-brand"
            />
          </form>
        </div>
      )}
    </div>
  );
}
