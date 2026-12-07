// Typed client for the FastAPI backend.
//
// In dev, VITE_API_BASE is unset -> relative URLs go through the Vite proxy.
// In production (GitHub Pages), set VITE_API_BASE to the backend's HTTPS URL.
const API_BASE = (import.meta.env.VITE_API_BASE ?? "").replace(/\/$/, "");
const url = (path: string) => `${API_BASE}${path}`;

export interface LoginResponse {
  access_token: string;
  token_type: string;
  role: string;
  username: string;
}

export interface ChartSpec {
  type: "bar" | "line" | "area" | "pie" | "none";
  x: string;
  series: string[];
  title?: string;
  drilldown?: string;
}

export interface ChatResponse {
  session_id: string;
  action: "answer" | "clarify" | "out_of_scope" | "error" | "chat";
  answer?: string | null;
  message?: string | null;
  sql?: string | null;
  columns: string[];
  rows: Record<string, unknown>[];
  chart?: ChartSpec | null;
  options?: string[];
  questions?: { question: string; options: string[] }[];
  analysis?: { summary?: string; insights?: string[]; trends?: string[] } | null;
  context_chips: Record<string, string>;
  /** Query-log id of this answer; the 👍/👎 refers to it. */
  query_id?: string;
  /** A list cut at the guardrail cap: more rows can be loaded a page at a time. */
  page?: { size: number; offset: number; has_more: boolean; max_rows: number; limit_reached?: boolean };
}

export async function login(username: string, password: string): Promise<LoginResponse> {
  const body = new URLSearchParams({ username, password });
  const res = await fetch(url("/auth/login"), {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body,
  });
  if (!res.ok) throw new Error("Invalid username or password");
  return res.json();
}

export interface Delta {
  prev: number;
  change: number;
  pct: number | null;
}
export interface WeeklyReport {
  period: { start: string; end: string };
  kpis: {
    abha_created: number;
    facilities_verified: number;
    hpr_verified: number;
    records_linked: number;
    scan_share_txns: number;
    scan_pay_txns: number;
    scan_pay_amount: number;
    active_facility_links: number;
    states_covered: number;
    wow: {
      abha_created: Delta;
      records_linked: Delta;
      scan_share_txns: Delta;
      scan_pay_txns: Delta;
    };
  };
  abha_by_state: { state: string; abha_created: number }[];
  scan_share_by_state: { state: string; transactions: number }[];
  linked_by_state: { state: string; records_linked: number }[];
  facilities_by_ownership: { ownership: string; facilities: number }[];
  facilities_by_type: { facility_type: string; facilities: number }[];
  hpr_by_type: { hpr_type: string; professionals: number }[];
  scan_pay_by_status: { payment_status: string; records: number; amount: number }[];
  links_by_bridge: { bridge_name: string; active_links: number }[];
  bridge_by_status: { status: string; bridges: number }[];
  analysis: { summary?: string; insights?: string[]; trends?: string[] } | null;
}

export async function fetchWeeklyReport(
  token: string,
  start: string,
  end: string
): Promise<WeeklyReport> {
  const res = await fetch(url(`/report/weekly?start=${start}&end=${end}`), {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!res.ok) throw new Error(`Report failed (${res.status}): ${await res.text()}`);
  return res.json();
}

/** The next page of a list answer cut at the guardrail cap ("Next 100 rows"). */
export interface PageResult {
  rows: Record<string, unknown>[];
  columns: string[];
  offset: number;
  has_more: boolean;
  limit_reached: boolean;
}

export async function fetchPage(token: string, queryId: string, offset: number): Promise<PageResult> {
  const res = await fetch(url("/chat/page"), {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
    body: JSON.stringify({ query_id: queryId, offset }),
  });
  if (!res.ok) throw new Error(`Could not load more rows (${res.status})`);
  return res.json();
}

/** Place names for suggestions (states; districts too for analyst and above). */
export interface Places {
  states: string[];
  districts: { name: string; state: string }[];
}
export const NO_PLACES: Places = { states: [], districts: [] };

export async function fetchPlaces(token: string): Promise<Places> {
  const res = await fetch(url("/meta/places"), { headers: { Authorization: `Bearer ${token}` } });
  if (!res.ok) return NO_PLACES; // suggestions are optional: never block the chat
  return res.json();
}

/** Previous-period comparison for a one-number answer (only when like-for-like). */
export interface Compare {
  available: boolean;
  previous_value?: number;
  previous_label?: string;
  change_pct?: number | null;
}

export async function fetchCompare(token: string, queryId: string): Promise<Compare> {
  const res = await fetch(url("/chat/compare"), {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
    body: JSON.stringify({ query_id: queryId }),
  });
  if (!res.ok) return { available: false };
  return res.json();
}

/** 👍/👎 on an answer (stored after the fact; never affects answers). */
export async function sendFeedback(token: string, queryId: string, rating: "up" | "down", reason?: string) {
  const res = await fetch(url("/feedback"), {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
    body: JSON.stringify({ query_id: queryId, rating, reason: reason ?? null }),
  });
  if (!res.ok) throw new Error(`Feedback failed (${res.status})`);
}

export interface ExplorerCard {
  title: string;
  question: string;
  why?: string;
  summary?: string;
  insights?: string[];
  chart?: ChartSpec | null;
  columns: string[];
  rows: Record<string, unknown>[];
  sql?: string | null;
}
export interface ExplorerData {
  generated_at: string;
  insights: ExplorerCard[];
}

export async function fetchExplorer(token: string, force = false): Promise<ExplorerData> {
  const res = await fetch(url(`/explorer?force=${force}`), {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!res.ok) throw new Error(`Explorer failed (${res.status}): ${await res.text()}`);
  return res.json();
}

// ---- Streaming chat (LangGraph pipeline, POST /chat/stream, Server-Sent Events) ----

/** One progress update for a pipeline step (same id = same step, updated). */
export interface StepEvent {
  type: "step";
  id: string;
  label: string;
  status: "running" | "done" | "error" | "waiting";
  detail?: string;
  items?: string[];
}

export interface Interpretation {
  metric?: string;
  geography?: string;
  period?: string;
  breakdown?: string;
  filters?: string;
  restatement?: string;
  /** How the user's words were matched to real data values ("north east" → 8 states). */
  mappings?: string;
  /** Words that were not found in the data (not used as filters). */
  notes?: string;
}

export interface ClarifyPayload {
  type: "clarify";
  message?: string;
  /** multi: the options combine (pick any), decided by the backend (graph/choice.py). */
  questions: { question: string; options: string[]; multi?: boolean }[];
  interpretation?: Interpretation;
}

export interface ConfirmPayload {
  type: "confirm";
  interpretation: Interpretation;
  restatement?: string;
}

export interface StreamResult extends ChatResponse {
  interpretation?: Interpretation;
  plan?: { tables?: string[]; steps?: string[] };
}

export type ClarifyAnswer = { answers: { question: string; answer: string }[]; note?: string };
export type ConfirmAnswer = { confirmed: boolean; correction?: string };

export type StreamEvent =
  | { event: "session"; data: { session_id: string } }
  | { event: "step"; data: StepEvent }
  | { event: "clarify"; data: ClarifyPayload }
  | { event: "confirm"; data: ConfirmPayload }
  | { event: "result"; data: StreamResult }
  | { event: "error"; data: { message: string; guard?: string } }
  | { event: "done"; data: Record<string, never> };

/** Start a turn ({message}) or answer a pause ({resume}); calls onEvent per SSE event. */
export async function streamChat(
  token: string,
  body: { message?: string; resume?: ClarifyAnswer | ConfirmAnswer; session_id: string | null },
  onEvent: (e: StreamEvent) => void,
  signal?: AbortSignal
): Promise<void> {
  const res = await fetch(url("/chat/stream"), {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${token}`,
      Accept: "text/event-stream",
    },
    body: JSON.stringify(body),
    signal,
  });
  if (!res.ok || !res.body) {
    throw new Error(`Request failed (${res.status}): ${await res.text()}`);
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");
    let sep: number;
    while ((sep = buffer.indexOf("\n\n")) !== -1) {
      const block = buffer.slice(0, sep);
      buffer = buffer.slice(sep + 2);
      const parsed = parseSseBlock(block);
      if (parsed) onEvent(parsed);
    }
  }
}

/** Parse one SSE block ("event: x\ndata: {...}"); null for comments/keep-alives. */
export function parseSseBlock(block: string): StreamEvent | null {
  let event = "message";
  const data: string[] = [];
  for (const line of block.split("\n")) {
    if (!line || line.startsWith(":")) continue;
    if (line.startsWith("event:")) event = line.slice(6).trim();
    else if (line.startsWith("data:")) data.push(line.slice(5).replace(/^ /, ""));
  }
  if (!data.length) return null;
  try {
    return { event, data: JSON.parse(data.join("\n")) } as StreamEvent;
  } catch {
    return null;
  }
}
