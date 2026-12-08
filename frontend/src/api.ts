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

// ---- Report Builder (/reports/*, experimental: docs/report-builder.md) ----
export interface MetricMeta {
  id: string;
  category: string;
  title: string;
  explainer: string;
  shape: "value" | "trend" | "ranking" | "mix" | "list";
  unit: "count" | "rupees" | "percent";
  charts: string[];
  measure: string;
  min_role: string;
  period_bound: boolean;
  state_scoped: boolean;
  top_n: number | null;
  /** Values add up (totals and shares are shown only then). */
  additive?: boolean;
  /** A saved metric (built in chat): follows the report period only when redatable. */
  custom?: boolean;
  redatable?: boolean;
  built_for?: { period?: string | null; place?: string | null };
  question?: string | null;
  /** Header of the label column (saved rankings). */
  label_name?: string;
}

export interface ReportCatalogue {
  categories: { name: string; metrics: MetricMeta[] }[];
  data_window: { from: string; to: string };
  default_period: { start: string; end: string };
  periods: { monthly: { start: string; end: string }; weekly: { start: string; end: string } };
  states: { code: number; name: string }[];
  /** The user's saved metrics (built in chat). */
  my_metrics: MetricMeta[];
}

export interface ReportBlockData {
  metric: MetricMeta;
  error?: string;
  start?: string;
  end?: string;
  place?: string | null;
  period_label: string;
  coverage?: { status: string; note?: string };
  comparison_note?: string;
  columns?: string[];
  rows?: Record<string, unknown>[];
  facts?: Record<string, any>;
}

export interface BlockSpec {
  metric: string;
  start: string;
  end: string;
  state_code: number | null;
  chart?: string;
}

async function sendJson<T>(token: string, method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(url(path), {
    method,
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) {
    let detail = "";
    try { detail = (await res.json()).detail; } catch { /* not JSON */ }
    throw new Error(typeof detail === "string" && detail ? detail : `Request failed (${res.status})`);
  }
  return res.json();
}
const postJson = <T,>(token: string, path: string, body: unknown) => sendJson<T>(token, "POST", path, body);

export async function fetchReportCatalogue(token: string): Promise<ReportCatalogue> {
  const res = await fetch(url("/reports/catalogue"), { headers: { Authorization: `Bearer ${token}` } });
  if (!res.ok) throw new Error(`Could not load metrics (${res.status})`);
  return res.json();
}

export const fetchReportBlock = (token: string, b: BlockSpec) => postJson<ReportBlockData>(token, "/reports/block", b);
export const fetchReportAnalysis = (token: string, b: BlockSpec) =>
  postJson<{ text: string; source: "model" | "code" }>(token, "/reports/analysis", b);
export const fetchReportSummary = (token: string, blocks: BlockSpec[]) =>
  postJson<{ summary: string; highlights: string[]; source: string }>(token, "/reports/summary", { blocks });
export const fetchFixedReport = (token: string, kind: "weekly" | "monthly", start?: string, end?: string,
  state_code?: number | null) =>
  postJson<{ title: string; start: string; end: string; blocks: { metric: string; chart: string }[] }>(
    token, "/reports/fixed", { kind, start, end, state_code });

export async function exportReport(token: string, format: "pdf" | "docx", title: string, blocks: BlockSpec[],
  includeSummary: boolean): Promise<void> {
  const res = await fetch(url("/reports/export"), {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
    body: JSON.stringify({ format, title, blocks, include_summary: includeSummary }),
  });
  if (!res.ok) throw new Error(`Export failed (${res.status})`);
  const blob = await res.blob();
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `${title.replace(/[^\w -]/g, "").trim().replace(/\s+/g, "_") || "report"}.${format}`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
}

// ---- My metrics (saved from a chat answer) and saved reports ----
export const saveMetric = (token: string, body: { query_id: string; name: string; description?: string; meaning?: string }) =>
  postJson<MetricMeta>(token, "/reports/metrics", body);
export const deleteMetric = (token: string, id: string) =>
  sendJson<{ ok: boolean }>(token, "DELETE", `/reports/metrics/${encodeURIComponent(id.replace(/^custom:/, ""))}`);

export interface SavedReportSpec {
  title: string;
  start: string;
  end: string;
  state_code: number | null;
  blocks: { metric: string; chart?: string }[];
}
export const listSavedReports = (token: string) =>
  sendJson<{ reports: { id: number; title: string; updated: number }[] }>(token, "GET", "/reports/saved");
export const getSavedReport = (token: string, id: number) =>
  sendJson<{ id: number; title: string; spec: SavedReportSpec }>(token, "GET", `/reports/saved/${id}`);
export const saveReportSpec = (token: string, spec: SavedReportSpec & { id?: number | null }) =>
  postJson<{ id: number; title: string }>(token, "/reports/saved", spec);
export const deleteSavedReport = (token: string, id: number) =>
  sendJson<{ ok: boolean }>(token, "DELETE", `/reports/saved/${id}`);
