/**
 * Follow-up suggestions after an answer, decided by code from the SHAPE of the
 * result (its columns and rows) — no model call, so no time added. A click
 * sends a complete question (the original one plus the change) through the
 * full pipeline, exactly like typing it: same checks, confirm card and
 * guardrails. Options the user's role can't use are not offered.
 */
export interface FollowUp {
  label: string;
  question: string;
}

const STATE_COL = /^(state|state_name|state_code|state_lgd_code)$/i;
const DISTRICT_COL = /^(district|district_name|district_code)$/i;
const TIME_COL = /(^|_)(month|date|day|week|year|quarter|period|created_dt|date_created)($|_)/i;
const ROLE_LEVEL: Record<string, number> = { viewer: 0, analyst: 1, senior_analyst: 2, admin: 3 };

const TREND_Q = /\b(trend|month[\s-]?by[\s-]?month|monthly|per\s+month|over\s+time|weekly|daily|growth)\b|har\s+mahin/i;
const BY_STATE_Q = /\b(by|per|each|every|across)\s+(the\s+)?states?\b|state[\s-]?wise|rajya/i;
const TOP_Q = /\b(top|bottom|highest|lowest|most|least|best|worst)\b/i;

function clean(q: string): string {
  return q.trim().replace(/[\s?.!]+$/, "");
}

export function followUps(
  question: string | undefined,
  columns: string[],
  rows: Record<string, unknown>[],
  role: string,
  chips: Record<string, string> = {}
): FollowUp[] {
  const q = clean(question ?? "");
  if (!q || !rows.length) return [];
  const level = ROLE_LEVEL[role] ?? 0;
  const has = (re: RegExp) => columns.some((c) => re.test(c));
  const hasState = has(STATE_COL);
  const hasDistrict = has(DISTRICT_COL);
  const hasTime = has(TIME_COL);
  const single = rows.length === 1;
  const placeChip = Object.entries(chips).find(([k]) => /geo|state|place|district/i.test(k))?.[1] ?? "";
  const inOneState = !!placeChip && !/india/i.test(placeChip);
  const out: FollowUp[] = [];

  // Finer geography, within what the role may see.
  if (level >= 1 && !hasDistrict && !/district|zila|जिल/i.test(q) && (hasState ? rows.length <= 3 : single && inOneState)) {
    out.push({ label: "Break down by district", question: `${q}, broken down by district` });
  }
  if (!hasState && !hasDistrict && single && !inOneState && !BY_STATE_Q.test(q)) {
    out.push({ label: "Break down by state", question: `${q}, broken down by state` });
  }
  // The same measure over time.
  if (!hasTime && !TREND_Q.test(q)) {
    out.push({ label: "Show the monthly trend", question: `${q}, month by month` });
  }
  // A long list: just the top of it.
  if (rows.length > 10 && !TOP_Q.test(q) && (hasState || hasDistrict || !hasTime)) {
    out.push({ label: "Top 10 only", question: `${q} — top 10 only` });
  }
  return out.slice(0, 3);
}
